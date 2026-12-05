# Elasticsearch 与 Kibana 检索作业

## 启动本地实验环境

本项目使用 Elasticsearch 8.17.0 与 Kibana 8.17.0 官方镜像。在项目根目录、可用 Docker Compose 的终端运行：

```bash
docker compose up -d
docker compose ps
```

等待 `elasticsearch` 和 `kibana` 两个服务的状态均显示 `healthy`；启动过程中可再次运行 `docker compose ps` 查看。随后在本机浏览器访问 [Kibana Dev Tools Console](http://127.0.0.1:15601/app/dev_tools#/console)。Elasticsearch API 地址为 `http://127.0.0.1:19200`，Windows 与本机 WSL 终端均使用该宿主端口；容器间仍使用内部的 `elasticsearch:9200`。

这是关闭 Elasticsearch 鉴权的本地临时实验配置。数据目录使用 `tmpfs`，不做磁盘持久化，容器停止、重启或执行 `docker compose down` 清理后，索引数据会丢失。作业提交保留请求文件、请求与响应截图及验证记录；运行时索引不作为长期保存内容。复现时应在 `dish` 尚不存在的新实验环境运行 01、02；已存在同名索引时先核实来源，不覆盖或删除未知数据。以下结果已于2026年12月5日通过真实Kibana操作与独立API核验。

## 请求与数据

索引名为 `dish`，显式 Mapping 为 `name: text`、`category: keyword`、`price: double`。`name` 没有配置自定义分析器，使用 Elasticsearch 默认 `standard`，本实验没有安装中文词典分词插件。单节点实验设置 1 个主分片、0 个副本。

| ID | name | category | price |
| --- | --- | --- | --- |
| 1 | 宫保鸡丁 | 川菜 | 28 |
| 2 | 辣子鸡 | 川菜 | 32 |
| 3 | 番茄炒蛋 | 家常菜 | 16 |
| 4 | 红烧牛肉 | 家常菜 | 36 |
| 5 | 鸡蛋炒饭 | 主食 | 12 |
| 6 | 牛肉炒面 | 主食 | 18 |

`.http` 文件采用 **Kibana → Dev Tools → Console** 的请求语法。按 01–06 顺序，把每份文件的完整内容复制到左栏，运行当前请求，右栏查看 Elasticsearch 的真实响应。07 为分词补充核验。它们不是带完整服务器 URL 的通用 REST Client 请求文件。

| 顺序 | 请求文件 | 操作 | 本次实测结果 |
| --- | --- | --- | --- |
| 01 | `requests/01-create-index.http` | 建立 Mapping | 创建 `dish` 成功 |
| 02 | `requests/02-bulk-dishes.http` | 一次 `_bulk` 写入 6 菜 | `errors: false`，首次写入 6 个 `201` |
| 03 | `requests/03-match-chicken.http` | `match name: 鸡` | 3 条：宫保鸡丁、辣子鸡、鸡蛋炒饭 |
| 04 | `requests/04-term-category.http` | `term category: 川菜` | 2 条：宫保鸡丁、辣子鸡 |
| 05 | `requests/05-term-text.http` | `term name: 宫保鸡丁` | 0 条 |
| 06 | `requests/06-match-name-and.http` | `match name: 宫保鸡丁`，`operator: and` | 1 条：宫保鸡丁 |
| 07 | `requests/07-analyze.http` | 按 `name` 字段分析“宫保鸡丁” | 词项：宫、保、鸡、丁 |

表内结果与7份Kibana原始响应、截图及独立API记录一致。查询结果的展示顺序按 Elasticsearch 的实际评分保留，不以列表顺序作为通过条件。搜索响应保留命中总数和每条文档的 `name/category/price`；`filter_path` 仅精简响应显示，不改变查询语义或命中数量。

02 使用 `refresh=wait_for`，等待本次写入对搜索可见，避免紧接查询时读到未刷新的结果。`dishes.ndjson` 与 02 的请求体逐字一致：每条动作行后接一条菜品行，文件最后保留换行。首次写入状态为 `201`，再次执行同 ID 的 `index` 动作会替换原文档并返回 `200`，不会新增重复 ID。01 应在独立实验的空索引空间运行；索引已存在时不要直接删除未知数据。

## 两类字段与查询的区别（约 100 字）

text字段写入时会分词，term查询却不分析输入，只按词项精确查找。若整串菜名不是索引词项，就可能返回空结果。match会分析查询内容；keyword保留完整值，适合term精确查询。可用分词验证。

补充说明：`and` 不要求这些词项连续出现或保持原顺序，不能把本组数据恰好命中 1 条解释为完整菜名精确匹配。真正需要对完整菜名做 `term` 查询时，可另设 `keyword` 字段；本次保持题目要求的 3 字段 Mapping。

## 可回放与校验

需要 Python 3.9 或更高版本，仅使用标准库。先通过 Kibana 运行 01、02，再运行只读校验：

```bash
python3 scripts/verify_lab.py --base-url http://127.0.0.1:19200 \
  --output 验证日志/api-result.json
```

脚本读取本次提交的 `.http` 请求并发送到真实 Elasticsearch，检查实际 Mapping、恰好 6 条原始数据、4 组查询的数量与全部菜品内容，以及 `_analyze` 的真实词项。失败时返回非零退出码。它默认不创建、不更新、不删除 Elasticsearch 数据。若环境使用不同监听端口，修改 `--base-url`，或设置 `ES_URL`。

也可让脚本完成首次准备和校验，**这与 Kibana 手工运行 01、02 二选一**：

```bash
python3 scripts/verify_lab.py --base-url http://127.0.0.1:19200 \
  --prepare --output 验证日志/api-result.json
```

`--prepare` 只在 `dish` 不存在时新建并写入；已有同名索引会直接报错，不覆盖或删除。不要先执行 `--prepare`，然后再把 Kibana 中创建索引的报错当成成功截图。

如只核对提交源文件，不访问服务：

```bash
python3 scripts/verify_lab.py --offline
```

该模式只校验 JSON/NDJSON 结构、6 菜数据和查询源文件一致性，不模拟分词或搜索，不产生“真实运行通过”的结论。

纯数据文件也能从命令行回放，需先创建好 `dish`：

```bash
curl -sS -X POST \
  'http://127.0.0.1:19200/dish/_bulk?refresh=wait_for' \
  -H 'Content-Type: application/x-ndjson' \
  --data-binary @requests/dishes.ndjson
```

## 官方依据

- [text 字段与默认分析器](https://www.elastic.co/docs/reference/elasticsearch/mapping-reference/text)
- [standard 分析器](https://www.elastic.co/docs/reference/text-analysis/analysis-standard-analyzer)
- [keyword 字段](https://www.elastic.co/docs/reference/elasticsearch/mapping-reference/keyword)
- [match 查询与 operator](https://www.elastic.co/docs/reference/query-languages/query-dsl/query-dsl-match-query)
- [term 查询不分析查询词](https://www.elastic.co/docs/reference/query-languages/query-dsl/query-dsl-term-query)
- [Bulk NDJSON 格式及末尾换行](https://www.elastic.co/docs/api/elasticsearch/operation/operation-bulk)
- [filter_path 精简响应](https://www.elastic.co/docs/reference/elasticsearch/rest-apis/common-options)

## 实际截图与提交材料

[整体Word实验报告](Elasticsearch与Kibana检索实验报告.docx)包含完整请求、结果、逐图文字与复现步骤。[截图文字汇总](截图文字汇总.txt)可直接复制；[提交说明](提交说明.txt)对应平台上传栏。

7张原图均由真实Kibana Console执行后直接截取，每张附同名TXT。原始UI响应在`验证日志/*-ui.json`；独立只读API结果在`验证日志/api-result.json`，离线审计全部通过，见`验证日志/evidence-audit.txt`。

### 01-create-index 建立dish索引及Mapping

![建立dish索引及Mapping](截图/题一_必交/01-create-index.png)

### 02-bulk-dishes 一次bulk导入6道菜

![一次bulk导入6道菜](截图/题一_必交/02-bulk-dishes.png)

### 03-match-chicken match检索鸡，命中3道菜

![match检索鸡，命中3道菜](截图/题一_必交/03-match-chicken.png)

### 04-term-category keyword分类term查询，命中2道菜

![keyword分类term查询，命中2道菜](截图/题二_对比查询/04-term-category.png)

### 05-term-text text整串term查询，命中0条

![text整串term查询，命中0条](截图/题二_对比查询/05-term-text.png)

### 06-match-name-and 同一text字段match AND，命中1条

![同一text字段match AND，命中1条](截图/题二_对比查询/06-match-name-and.png)

### 07-analyze 实际分析得到宫、保、鸡、丁四个词项

![实际分析得到宫、保、鸡、丁四个词项](截图/题二_对比查询/07-analyze.png)
