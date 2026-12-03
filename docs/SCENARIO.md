# 货损理赔证据包操作演示

在新数据库中运行 `python3 -m service --db state/demo.sqlite3 demo`。输出包含逐步的动作名和结构化结果。下表按顺序列出动作与每步预期响应。

| 步骤 | 动作 | 预期响应字段 |
| --- | --- | --- |
| 1 | `grant-desk` | desk, revision |
| 2 | `desk-access` | audiences |
| 3 | `publish-source` | version, enabled, source |
| 4 | `publish-source` | version, enabled, source |
| 5 | `publish-source` | HTTP 422 |
| 6 | `check-shipment-proof` | policy_revision, source_generation |
| 7 | `assemble-claim-dossier` | version, answer |
| 8 | `read-answer` | version, evidence_at |
| 9 | `queue-delivery` | state, channel |
| 10 | `preview-delivery` | status, answer_version |
| 11 | `explain-check-shipment-proof` | decision |
| 12 | `publish-source` | version, source |
| 13 | `explain-check-shipment-proof` | decision |
| 14 | `read-answer` | HTTP 410 |
| 15 | `reconcile-deliveries` | eligible, invalidated |
| 16 | `cancel-delivery` | state |
| 17 | `assemble-claim-dossier` | version |
| 18 | `answer-diff` | changed |
| 19 | `block-desk` | blocked |
| 20 | `read-answer` | HTTP 403 |

按件签收与结案的完整演示见 `fixtures/claims-example.json`。它依次开通理赔、发布两份附件、给出最少推荐、按摘要签收其中一份、结案失败、发布补报附件、再签收其余项并回读结案用证。

在新数据库中可用 `python3 -m service --db state/claims.sqlite3 demo --scenario fixtures/claims-example.json` 回放。
