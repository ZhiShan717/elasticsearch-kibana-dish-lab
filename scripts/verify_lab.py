#!/usr/bin/env python3
"""Validate the submitted requests locally and verify their real ES responses.

Default: only read an existing dish index. --prepare creates a NEW dish index
and loads the six submitted documents; it refuses an existing index. No deletes.
--offline checks submitted source files only and never claims runtime success.
"""

import argparse
import json
import os
from pathlib import Path
import sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


PROJECT = Path(__file__).resolve().parents[1]
REQUESTS = PROJECT / "requests"
EXPECTED = {
    "1": {"name": "宫保鸡丁", "category": "川菜", "price": 28},
    "2": {"name": "辣子鸡", "category": "川菜", "price": 32},
    "3": {"name": "番茄炒蛋", "category": "家常菜", "price": 16},
    "4": {"name": "红烧牛肉", "category": "家常菜", "price": 36},
    "5": {"name": "鸡蛋炒饭", "category": "主食", "price": 12},
    "6": {"name": "牛肉炒面", "category": "主食", "price": 18},
}
CASES = [
    ("03-match-chicken.http", ["1", "2", "5"]),
    ("04-term-category.http", ["1", "2"]),
    ("05-term-text.http", []),
    ("06-match-name-and.http", ["1"]),
]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read_request(filename):
    text = (REQUESTS / filename).read_text(encoding="utf-8")
    first, body = text.split("\n", 1)
    method, path = first.split(" ", 1)
    require(method in {"PUT", "POST", "GET"}, f"Unexpected method: {filename}")
    require(path.startswith("dish?") or path.startswith("dish/"),
            f"Request must be scoped to dish: {filename}")
    return method, "/" + path, body


def validate_sources():
    requests = {}
    for filename in ["01-create-index.http", "02-bulk-dishes.http",
                     *(case[0] for case in CASES), "07-analyze.http"]:
        requests[filename] = read_request(filename)
    mapping = json.loads(requests["01-create-index.http"][2])
    properties = mapping["mappings"]["properties"]
    require(properties == {
        "name": {"type": "text"},
        "category": {"type": "keyword"},
        "price": {"type": "double"},
    }, "Submitted mapping differs from the required three field types")
    require("analysis" not in mapping.get("settings", {}),
            "This lab must use the default standard analyzer")

    raw = (REQUESTS / "dishes.ndjson").read_bytes()
    require(raw.endswith(b"\n"), "Bulk NDJSON must end with a newline")
    bulk = raw.decode("utf-8")
    require(requests["02-bulk-dishes.http"][2] == bulk,
            "Bulk Console request and dishes.ndjson differ")
    lines = bulk.splitlines()
    require(len(lines) == 12 and all(lines), "Bulk must have exactly 12 nonempty lines")
    actual = {}
    for i in range(0, len(lines), 2):
        action = json.loads(lines[i])
        require(set(action) == {"index"}, "Expected an index action")
        metadata = action["index"]
        require(set(metadata) == {"_id"}, "Bulk must use its path's dish index")
        doc_id = metadata["_id"]
        require(doc_id not in actual, "Duplicate document ID")
        actual[doc_id] = json.loads(lines[i + 1])
    require(actual == EXPECTED, "Submitted six dishes differ from the assigned data")

    expected_queries = [
        {"match": {"name": "鸡"}},
        {"term": {"category": "川菜"}},
        {"term": {"name": "宫保鸡丁"}},
        {"match": {"name": {"query": "宫保鸡丁", "operator": "and"}}},
    ]
    for (filename, _), query in zip(CASES, expected_queries):
        body = json.loads(requests[filename][2])
        require(body["query"] == query, f"Unexpected query: {filename}")
        require(body["_source"] == ["name", "category", "price"],
                f"Missing source fields: {filename}")
        require(body["size"] >= 6 and body["track_total_hits"] is True,
                f"Search must return complete counts and dishes: {filename}")
    require(json.loads(requests["07-analyze.http"][2]) == {
        "field": "name", "text": "宫保鸡丁"
    }, "Analyze request must use the actual name field")
    return requests


def call_api(base_url, method, path, body=None, ndjson=False, allow_404=False):
    data = None if body is None else body.encode("utf-8")
    request = Request(base_url.rstrip("/") + path, data=data, method=method)
    request.add_header("Content-Type", "application/x-ndjson" if ndjson else "application/json")
    try:
        with urlopen(request, timeout=30) as response:
            text = response.read().decode("utf-8")
            return response.status, json.loads(text) if text else None
    except HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        if allow_404 and error.code == 404:
            return 404, None
        raise RuntimeError(f"HTTP {error.code} {method} {path}: {detail}") from error


def comparable(doc):
    return (doc["name"], doc["category"], float(doc["price"]))


def verify_online(args, requests):
    evidence = {"base_url": args.base_url, "index": "dish", "prepared": args.prepare}
    if args.prepare:
        status, _ = call_api(args.base_url, "HEAD", "/dish", allow_404=True)
        require(status == 404, "dish already exists; --prepare refuses to overwrite it")
        method, path, body = requests["01-create-index.http"]
        status, response = call_api(args.base_url, method, path, body)
        require(response.get("acknowledged") is True, "Index creation not acknowledged")
        evidence["01-create-index"] = {"http_status": status, "response": response}
        method, path, body = requests["02-bulk-dishes.http"]
        status, response = call_api(args.base_url, method, path, body, ndjson=True)
        require(response.get("errors") is False, f"Bulk item failure: {response}")
        require(len(response.get("items", [])) == 6, "Bulk did not return six item results")
        require(all(item["index"]["status"] == 201 for item in response["items"]),
                f"Expected six freshly created documents: {response}")
        evidence["02-bulk-dishes"] = {"http_status": status, "response": response}
        print("PREPARE PASS: new dish index; 6 documents created")

    status, version = call_api(args.base_url, "GET", "/?filter_path=version.number")
    evidence["server"] = {"http_status": status, "response": version}
    status, mapping = call_api(args.base_url, "GET", "/dish/_mapping")
    properties = mapping["dish"]["mappings"]["properties"]
    require({key: value.get("type") for key, value in properties.items()} == {
        "name": "text", "category": "keyword", "price": "double"
    }, f"Live mapping differs: {properties}")
    require(properties["name"].get("analyzer", "standard") == "standard",
            "Live name field has an unexpected analyzer")
    evidence["mapping"] = {"http_status": status, "response": mapping}

    body = json.dumps({"size": 6, "track_total_hits": True,
                       "_source": ["name", "category", "price"],
                       "query": {"match_all": {}}})
    status, all_dishes = call_api(args.base_url, "GET", "/dish/_search", body)
    require(all_dishes["hits"]["total"] == {"value": 6, "relation": "eq"},
            "Live index must contain exactly six dishes")
    docs = {hit["_id"]: hit["_source"] for hit in all_dishes["hits"]["hits"]}
    require(docs == EXPECTED, f"Live documents differ: {docs}")
    evidence["all_documents"] = {"http_status": status, "response": all_dishes}
    print("MAPPING/DATA PASS: text, keyword, double; exact six submitted dishes")

    for filename, expected_ids in CASES:
        method, path, body = requests[filename]
        status, response = call_api(args.base_url, method, path, body)
        hits = response["hits"]
        require(hits["total"]["value"] == len(expected_ids),
                f"Unexpected total in {filename}: {response}")
        actual_sources = [hit["_source"] for hit in hits.get("hits", [])]
        expected_sources = [EXPECTED[doc_id] for doc_id in expected_ids]
        require(sorted(map(comparable, actual_sources)) == sorted(map(comparable, expected_sources)),
                f"Unexpected matching dishes in {filename}: {response}")
        evidence[filename.removesuffix(".http")] = {"http_status": status, "response": response}
        names = ", ".join(doc["name"] for doc in actual_sources) or "(none)"
        print(f"QUERY PASS {filename}: hits={len(actual_sources)}; {names}")

    method, path, body = requests["07-analyze.http"]
    status, response = call_api(args.base_url, method, path, body)
    tokens = [token["token"] for token in response["tokens"]]
    require(tokens == ["宫", "保", "鸡", "丁"], f"Unexpected live tokens: {tokens}")
    evidence["07-analyze"] = {"http_status": status, "response": response}
    print("ANALYZE PASS: " + " | ".join(tokens))
    evidence["status"] = "passed"
    if args.output:
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"Saved actual API evidence: {output}")
    print("ONLINE PASS: all assertions used real Elasticsearch responses")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default=os.environ.get("ES_URL", "http://127.0.0.1:19200"))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--offline", action="store_true", help="source validation only; no network")
    mode.add_argument("--prepare", action="store_true", help="create and populate a NEW dish index")
    parser.add_argument("--output", help="save actual API evidence JSON after online verification")
    args = parser.parse_args()
    try:
        requests = validate_sources()
        print("SOURCE PASS: 7 Console requests and 6-dish NDJSON are consistent")
        if args.offline:
            print("OFFLINE ONLY: no Elasticsearch connection; no runtime result claimed")
        else:
            verify_online(args, requests)
    except (ValueError, KeyError, TypeError, RuntimeError, URLError, OSError) as error:
        print(f"FAIL: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
