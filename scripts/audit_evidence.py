#!/usr/bin/env python3
"""Offline source -> Kibana capture -> read-only API evidence audit.

No HTTP calls are made. Run only after all seven real UI captures, their full
editable transcripts, and api-result.json have been saved. PNG checks establish
file structure and distinct content, not independent proof of capture origin.
"""

import argparse
import hashlib
import json
from pathlib import Path
import re
import struct
import sys
from urllib.parse import parse_qs, urlsplit

from verify_lab import CASES, EXPECTED, PROJECT, comparable, require, validate_sources


STEMS = ["01-create-index", "02-bulk-dishes", *(name[:-5] for name, _ in CASES),
         "07-analyze"]


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def normalized_newlines(text):
    return text.replace("\r\n", "\n").replace("\r", "\n")


def target_parts(target):
    parsed = urlsplit("/" + target.lstrip("/"))
    require(not parsed.fragment, "Unexpected fragment in Elasticsearch request path")
    return parsed.path, parse_qs(parsed.query, keep_blank_values=True)


def check_proxy_request(stem, record, source):
    method, path, body = source
    require(record.get("status") == 200, f"{stem}: UI HTTP status is not 200")
    require(isinstance(record.get("request"), str),
            f"{stem}: request must be the original XHR postData string")
    url = urlsplit(record["url"])
    require(url.path.endswith("/api/console/proxy"),
            f"{stem}: URL is not the Kibana Console proxy")
    parameters = parse_qs(url.query, keep_blank_values=True)
    require(parameters.get("method") == [method],
            f"{stem}: Console proxy method differs from source")
    require(len(parameters.get("path", [])) == 1,
            f"{stem}: missing or ambiguous Console proxy path")
    require(target_parts(parameters["path"][0]) == target_parts(path),
            f"{stem}: Console proxy target/parameters differ from source")

    captured_body = normalized_newlines(record["request"])
    if stem == "02-bulk-dishes":
        require(captured_body.endswith("\n"), "UI bulk postData lost its final newline")
        source_lines = [json.loads(line) for line in body.splitlines() if line.strip()]
        captured_lines = [json.loads(line) for line in captured_body.splitlines() if line.strip()]
        require(captured_lines == source_lines and len(captured_lines) == 12,
                "UI bulk postData differs from all twelve source NDJSON records")
    else:
        require(json.loads(captured_body) == json.loads(body),
                f"{stem}: UI JSON postData differs from source")
    require(isinstance(record.get("response"), dict),
            f"{stem}: response must contain the real ES JSON object")


def json_object_present(text, expected):
    decoder = json.JSONDecoder()
    for match in re.finditer(r"[\{\[]", text):
        try:
            value, _ = decoder.raw_decode(text, match.start())
        except json.JSONDecodeError:
            continue
        if value == expected:
            return True
    return False


def check_capture_pair(stem, screenshots, record):
    candidates = [path for path in screenshots.rglob("*.png")
                  if path.stem in {stem, stem + "-ui"}]
    require(len(candidates) == 1,
            f"{stem}: expected exactly one named PNG under {screenshots}, got {len(candidates)}")
    png = candidates[0]
    transcript = png.with_suffix(".txt")
    require(transcript.is_file(), f"{stem}: missing same-name editable TXT: {transcript}")
    text = normalized_newlines(transcript.read_text(encoding="utf-8-sig"))
    source_text = normalized_newlines((PROJECT / "requests" / (stem + ".http")).read_text(
        encoding="utf-8-sig")).strip()
    require(source_text in text, f"{stem}: TXT does not contain the full source request")
    require(re.search(r"(?:HTTP(?:/[0-9.]+)?|status|状态)[^\n]{0,40}\b200\b", text,
                      flags=re.IGNORECASE), f"{stem}: TXT is missing its HTTP 200 status")
    require(json_object_present(text, record["response"]),
            f"{stem}: TXT does not contain the complete UI response JSON")

    raw = png.read_bytes()
    require(len(raw) >= 33 and raw[:8] == b"\x89PNG\r\n\x1a\n",
            f"{stem}: invalid PNG signature")
    require(raw[8:16] == b"\x00\x00\x00\rIHDR", f"{stem}: missing standard PNG IHDR")
    width, height = struct.unpack(">II", raw[16:24])
    require(width > 0 and height > 0, f"{stem}: invalid PNG dimensions")
    return {"png": str(png.relative_to(PROJECT)), "width": width, "height": height,
            "png_sha256": digest(png), "transcript": str(transcript.relative_to(PROJECT)),
            "transcript_sha256": digest(transcript)}


def check_search(stem, response, expected_ids):
    require(response["hits"]["total"]["value"] == len(expected_ids),
            f"{stem}: expected {len(expected_ids)} total hits")
    documents = [hit["_source"] for hit in response["hits"].get("hits", [])]
    expected = [EXPECTED[doc_id] for doc_id in expected_ids]
    require(sorted(map(comparable, documents)) == sorted(map(comparable, expected)),
            f"{stem}: matching source documents differ")
    require(all(set(doc) == {"name", "category", "price"} for doc in documents),
            f"{stem}: unexpected or missing displayed source fields")


def check_readonly_api(api):
    require(api.get("status") == "passed", "API result is not marked passed")
    require(api.get("index") == "dish", "API result targets the wrong index")
    require(api.get("prepared") is False, "Expected a read-only API verification, not --prepare")
    for key in ["mapping", "all_documents", *(stem for stem in STEMS[2:])]:
        require(api[key]["http_status"] == 200, f"API {key}: HTTP status is not 200")
    properties = api["mapping"]["response"]["dish"]["mappings"]["properties"]
    require({name: spec.get("type") for name, spec in properties.items()} == {
        "name": "text", "category": "keyword", "price": "double"
    }, "API Mapping does not have exactly the required three field types")
    require(properties["name"].get("analyzer", "standard") == "standard",
            "API name field has an unexpected analyzer")
    all_response = api["all_documents"]["response"]
    require(all_response["hits"]["total"] == {"value": 6, "relation": "eq"},
            "API index does not contain exactly six dishes")
    hits = all_response["hits"]["hits"]
    require(len(hits) == 6, "API all_documents does not return six hits")
    require({hit["_id"]: hit["_source"] for hit in hits} == EXPECTED,
            "API IDs or all six source documents differ from submission")
    for filename, expected_ids in CASES:
        stem = filename[:-5]
        check_search(stem, api[stem]["response"], expected_ids)
    require(api["07-analyze"]["response"] == {
        "tokens": [{"token": "宫"}, {"token": "保"}, {"token": "鸡"}, {"token": "丁"}]
    }, "API analyze tokens are not the four expected individual characters")


def audit(args):
    requests = validate_sources()
    logs = Path(args.log_dir)
    screenshots = Path(args.screenshot_dir)
    api_path = logs / "api-result.json"
    api = read_json(api_path)
    check_readonly_api(api)
    result = {"status": "passed", "network_requests": 0,
              "api_result_sha256": digest(api_path), "captures": {}}
    hashes = set()
    for stem in STEMS:
        record_path = logs / (stem + "-ui.json")
        record = read_json(record_path)
        check_proxy_request(stem, record, requests[stem + ".http"])
        response = record["response"]
        if stem == "01-create-index":
            require(response == {"acknowledged": True, "shards_acknowledged": True, "index": "dish"},
                    "UI index creation was not fully acknowledged")
        elif stem == "02-bulk-dishes":
            require(response.get("errors") is False, "UI bulk response contains errors")
            require(len(response.get("items", [])) == 6,
                    "UI bulk response does not contain all six item statuses")
            require(all(item == {"index": {"status": 201}} for item in response["items"]),
                    "UI bulk response does not show six freshly created documents (201)")
        else:
            require(response == api[stem]["response"],
                    f"{stem}: UI response differs from the corresponding read-only API response")

        capture = check_capture_pair(stem, screenshots, record)
        require(capture["png_sha256"] not in hashes, f"{stem}: reused screenshot bytes")
        hashes.add(capture["png_sha256"])
        capture.update({"request_sha256": digest(PROJECT / "requests" / (stem + ".http")),
                        "ui_record_sha256": digest(record_path), "http_status": record["status"]})
        result["captures"][stem] = capture
        print(f"CHECKED {stem}: source/body/status/response/TXT/PNG")
    require(len(hashes) == 7, "Expected seven distinct PNG captures")
    if args.output:
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"Saved offline audit: {output}")
    print("PNG checks cover file structure and distinct bytes; review actual capture origin separately.")
    print("ALL EVIDENCE CHECKS PASSED")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log-dir", default=str(PROJECT / "验证日志"))
    parser.add_argument("--screenshot-dir", default=str(PROJECT / "截图"))
    parser.add_argument("--output", help="write the optional offline SHA256/size audit manifest")
    args = parser.parse_args()
    try:
        audit(args)
    except (ValueError, KeyError, TypeError, OSError) as error:
        print(f"EVIDENCE CHECK FAILED: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
