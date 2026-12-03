# HTTP 接口

| 方法 | 路径 | 响应 |
| --- | --- | --- |
| GET | /health | 数据库就绪状态与 WAL 模式 |
| GET | /v1/actions | 可执行的业务动作名 |
| POST | /v1/actions/{action} | 执行 JSON 对象并返回 result 及 replayed |
| GET | /v1/audit?limit=25 | 最近已提交动作，limit 可取 1–100 |

POST 请求使用 application/json 和固定 Content-Length，最多 256 KiB。错误返回
`{"error":{"code":"…","message":"…"}}`。400 表示请求格式错误，404 表示路由或动作
不存在，409 表示状态冲突，422 表示业务参数非法，503 表示暂时不可用。

只有明确声明可重放的动作才使用 Idempotency-Key。业务读取始终重新读取状态或权限。
审计接口只返回动作、时间和输入摘要。

## 理赔结案动作

| 动作 | 输入要点 | 结果 |
| --- | --- | --- |
| `open-claim` | claim, desk, at, query | 初始需证项、签收项、推荐与摘要 |
| `recommend-claim-proof` | claim, desk, at | 现行状态、最少推荐、`recommendation_digest`、挂起原因 |
| `sign-claim-proof` | claim, desk, at, source, version, 可选 recommendation_digest | 签收后的状态；摘要已失效返回 409 |
| `close-claim` | claim, desk, at | `status`、结案用证 `closure`；未配齐返回 409 |
| `read-claim` | claim, desk, at | 现行状态、`receipts`、`closure`（含 `current`） |

签收按件生效：每份附件只占一个证明项，同一原件不能覆盖两项。晚到记录改变原件归属时，原签收照留，各项目按现行归属重配。
