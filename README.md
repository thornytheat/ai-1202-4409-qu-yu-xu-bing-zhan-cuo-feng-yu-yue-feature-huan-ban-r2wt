> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 区域蓄冰站错峰预约特征换版

园区冷站经理提交蓄冰站错峰放冷预约，服务返回兼容单位换版的供冷预约时段。每条建议带有效版本、检索来源和观测状态。已列入检修的放冷阀和铭牌容量过小的站点剔除。

## 本地运行

```sh
export PYTHONPATH=src
python3 -m icebank demo
python3 -m icebank demo --dirty
python3 -m unittest
pytest -q
```

`demo --dirty` 使用独立的临时库，先查询登记册，再签发含错误行的增量、变更限制与观测值，最后展示变化前后的结果与拒绝原因。

## 查询与发布

```sh
python3 -m icebank seed
python3 -m icebank supply '移峰出冷' --request-id local-example
python3 -m icebank versions
python3 -m icebank serve --seed
python3 -m icebank feedback feedback.json --actor reader
python3 -m icebank withdraw withdrawal.json --actor reader
```

`--input` 可以读取由 `working_register.json` 的 `query` 对象另存的请求。`load` 接收登记、签发、恢复、词典、限制和观测 JSON。履约反馈用 `kind: "fulfilled"` 记录；撤回用 `kind: "withdraw"`（或 `POST /api/supply/feedback/withdraw`）引用原反馈的 `action_id`，同一撤回标识可安全并发重试。复约裁决按当班可用时段与有效履约依据排序，回执的 `details.fulfillment_adjudication` 与 `selection.preferred_shift` 说明给定班次的原因；已签发回执永久保留签发时的履约依据快照。

## Compose

```sh
docker compose up --build -d
curl -fsS http://127.0.0.1:18208/healthz
curl -fsS http://127.0.0.1:18208/routes
docker compose exec app python3 -m icebank demo --dirty
docker compose exec app python3 -m unittest
docker compose down
```

使用 `POST /api/supply` 提交查询，`GET /api/supply/receipt?request_id=…` 回读判断，`POST /api/supply/feedback` 记履约反馈，`POST /api/supply/feedback/withdraw` 撤回反馈。变更接口需要 `SEARCH_OPERATOR_KEY`。通过 `SEARCH_READER_KEYS` 配置可读取授权条目的身份。两项均由环境注入。查询与管理的字段字典见 [接口与运行数据](docs/SPEC.md)。
