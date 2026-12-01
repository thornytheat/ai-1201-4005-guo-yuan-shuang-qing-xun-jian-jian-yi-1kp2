# 业务接口与发布契约

`POST /patrol` 接收对象。`text` 为查询内容，`context` 包含业务参数，`limit` 限制返回条数。
`session` 与正整数 `turn` 必须一起出现。只有运营角色可以显式回放 `at`。时间为 UTC Unix 秒，区间左闭右开。
请求中的角色字段不参与授权。HTTP 角色由凭证分配，CLI 的 `--role` 由已获本地数据库访问权限的操作员传入。

`GET /healthz` 返回健康状态和当前发布游标。`GET /routes` 列出所有路由。
`POST /patrol/batch` 接收最多 30 个无会话请求，返回逐条结果与汇总。
`POST /patrol/inspect` 返回查询归一、来源、许可过滤、召回和排序的统计，需要运营角色。

## 巡棚单派发

`POST /patrol/dispatch` 在 `/patrol` 同一条查询链路上按地块风险排序，为入选地块向队伍下发巡棚单。
请求体在巡检请求之外增加 `dispatch` 对象：`request_id`（幂等键，必填）、`accept_timeout`（接单宽限秒数，默认 300）、
`teams`（队伍列表，每项含 `id` 与 `travel`，后者是地块到路程秒数的映射）。
每块地的结霜前到场截止取 `meta.patrol_by`，缺省用作业窗口右端，再缺省用档案失效时刻。
新单派给最早到场的队伍；已接单或仍在宽限期内的原队保留原单，少改一次路线。
原队超过 `min(accept_by, 截止-候补路程)` 仍未接单、且候补仍能按时到场时改派候补，原单作废。
同一地块任何时候只有一张有效单；同一 `request_id` 重试返回首次响应，不新增巡棚单；
`request_id` 换载荷复用返回 400。响应给出每张单的 `decision`（`issued-new`/`kept-incumbent`/`reassigned`）、
`reason`、`switch_after`（改派生效时点）与 `alternate_team`。

`POST /patrol/orders/accept` 记录队伍接单，字段为 `order_id`、`team`、可选 `at`。
结果 `accepted`/`already-accepted`/`late-superseded`；迟到的接单只留审计记录，
不会把已被替换的巡棚单恢复为有效单，响应同时给出该地块当前有效单。
`GET /patrol/orders` 列出当前全部有效巡棚单。

## 发布与回滚

`POST /publications` 需要 `expected_cursor`、`effective` 和 `patch`。
`records` 用于全量档案，`changes` 接收包含 `action`、`id`、`at` 的记录级事件。`upsert` 另带 `record`。
档案记录需要 `id`、`label`，可带 `begin`、`until`、`updated`、`text`、`tags`、`roles` 与 `meta`。
发布游标单调递增。SQLite 事务并发比较当前游标。冲突返回 409，运营员可查看 `GET /versions` 后重提。
回滚请求提供 `expected_cursor`、`generation`、`effective`。回滚产生新游标，保留中间发布历史。
回执包含游标、来源摘要、原因码、匹配证据和实际业务行动。需要转人工时 `status` 为 `manual-review`。

## 身份与部署

`OPERATOR_KEY` 提供运营密钥。`READER_KEYS` 为 JSON 对象，键是读取密钥，值形如 `{"id":"reader-01","roles":["membership"]}`。
`--sample` 会加载演示角色和固定时钟，供本机操作。服务接收最大 512 KB 的请求体。持久化文件启用 SQLite WAL。
具体的档案字段、查询、变更与业务状态可以查看本工程自带的数据文件。
