# 业务接口与发布契约

`POST /playback` 接收对象。`text` 为查询内容，`context` 包含业务参数，`limit` 限制返回条数。
`session` 与正整数 `turn` 必须一起出现。只有运营角色可以显式回放 `at`。时间为 UTC Unix 秒，区间左闭右开。
请求中的角色字段不参与授权。HTTP 角色由凭证分配，CLI 的 `--role` 由已获本地数据库访问权限的操作员传入。

`GET /healthz` 返回健康状态和当前发布游标。`GET /routes` 列出所有路由。
`POST /playback/batch` 接收最多 30 个无会话请求，返回逐条结果与汇总。
`POST /playback/inspect` 返回查询归一、来源、许可过滤、召回和排序的统计，需要运营角色。

## 展前核片清单

`POST /checklists`（别名 `POST /checklist`、`POST /playback/checklist`）把几部片的线索合成**一张**容量受限的展前核片清单。请求为对象：

- `order_no`（别名 `order_id`、`order`、`checklist_id`、`idempotency_key` 等）：核片单号；省略时由请求内容确定性生成。同一 `(凭证身份, order_no)` 的重试返回首次签发的原单文档，即使馆藏已发布新游标；不会新增核片单。
- `capacity`（别名 `limit`、`slots`，默认 6，范围 1–100）：清单名额上限。
- `at`：UTC Unix 秒查询时刻；非运营角色只能取服务当前时钟。
- `context`：与 `/playback` 相同的业务参数（`language`、`format`、`fps`、`max_drift_ms`、`device`、`duration` 等），作为所有线索的共享上下文。
- `policy`：`same_name_extra_cap`（每片在主名额之外最多保留的同名备选数，默认 1，0–10）、`same_name_first`（ spare 名额是否优先同名备选，默认 true）、`coverage_order`（`request` 默认或 `priority`）。
- `films`（别名 `clues`、`queries`、`items`，1–30 条）：每条线索含 `clue_id`（别名 `id`，缺省 `film-N`，不可重复）、`text`、可选 `archive_no`（别名 `archive_id`、`archive_ref`、`record_id` 等字幕档案号）、`priority`、`limit`（每线索候选上限 1–20，默认 8）与可选 `context`（覆盖共享上下文）。只有顶层 `text` 的 `/playback` 风格信封也会被当作单线索清单。

每条线索独立经过归一、版本选择、许可过滤、召回、排序与播放可行性筛选，互不共享统计。分配分三阶段：先按 `coverage_order` 为每个有合格候选的片锁定一个主名额；再把剩余名额按证据排序分配给与主项同名的候选（受每片上限约束）；最后分配不同名的额外候选。未入选候选全部进入 `alternates` 并带原因（`capacity`、`clue-out-of-capacity`、`same-name-per-clue-cap`、`operationally-screened:*`）。

响应包含 `order_no`、`status`（`release-checklist` 或 `manual-review`）、`cursor`/`generation`/`edition_digest`（首单绑定的来源版本）、`capacity`、`allocation`（名额决策与计数）、`checklist`（即 `entries`/`items`，每行含 `slot`、`clue_id`、`role`、`pinned`、`id`、`label`、`same_name`、评分、证据与播放包信息）、`films`（每片独立候选、门禁原因与档案号锁定状态）、`alternates`、`manual_reviews`、`warnings` 与 `audit`。

写明 `archive_no` 的线索把该档案项作为硬锁定主项：解析顺序为记录 `id` → `meta.archive_no` → `meta.asset_ref`。该项缺失、尚未生效、对当前角色不可见或被许可/操作门禁拦截时，该线索进入 `manual_reviews`（原因以 `pinned-archive-*` 开头），系统不得用其他包顶替。

`GET /checklists?order_no=...`（或 `GET /checklists/<order_no>`）按当前凭证身份取回已持久化的原单；不存在返回 404。CLI 使用 `python3 -m captionshelf.cli checklist FILE`，示例请求见 `sample_data/checklist_request.json`。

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
