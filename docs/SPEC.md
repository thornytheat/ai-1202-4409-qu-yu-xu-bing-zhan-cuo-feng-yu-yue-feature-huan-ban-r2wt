# 区域蓄冰站错峰预约特征换版接口约定

## 查询

请求使用 JSON 对象。`request_id` 在同一读者下唯一，完全相同的重试读取已签发回执。`subject` 关联同一次业务，`text` 是原始查询。`district`、`category` 可限制地区与合同温层，`demand_kw` 描述请求规格。`amount` 与 `limit` 为正整数。`from_request` 关联本读者同一业务的前序回执。

`at` 是 UTC Unix 秒，可省略。目录、词典和观测取当时版本。历史请求仍需通过现在的授权和禁令。目录条目、关闭令和有效期均使用 `[opens, closes)`。

## 目录与限制

一个目录条目由 `identifier`、`title`、`detail`、`source`、`district`、`category`、`tags`、`audience`、`opens`、`closes`、`capacity`、`demand_kw`、`quality`、`fallback`、`flags` 和 `partner` 给出。`sequence` 为来源端单调游标，`upsert` 替换条目，`withdraw` 保留游标并移出当前目录。`fallback` 的单位为 kW，在没有可用观测时使用。已列入检修的放冷阀和铭牌容量过小的站点剔除。

`POST /api/admin/stage` 使用 `draft, expected_generation, changes` 准备增量，`publish` 使用 `draft, effective_at` 签发，`restore` 使用 `target_generation, expected_generation, effective_at` 恢复旧内容并保留当前游标。相同编号和版本的相同操作可重试，提交到旧世代会得到 409。`restrictions` 用 `rules` 全量替换现行限制，包含 `kind, selector, subject, opens, closes, reason`。授权的 `subject` 为 `principal:role`，角色须出现在条目 `audience`。

## 检索与在线特征

主通道采用超额词频相对背景，只统计可见且通过准入的目录。第二候选来源为 `ordered_titles`。系统以 `weight / (rrf_floor + rank)` 合并两个通道，原始分数不跨通道直接比较。名次和平分按标识稳定打破。

`observations` 用 `rows` 追加 `surplus_kw`，包含 `identifier, field, sampled, received, schema, unit, value, origin`。`lexicon` 用 `entries` 提交 `source, target, priority, scope`。两者均带 `expected_generation` 与 `effective_at`。第 2 版使用 kW，第 1 版的 W 按 `legacy_factor` 转换。采样与交付两时刻都不晚于查询时才可用，并受 `feature_ttl` 约束。按采样时间及来源稳定选择最近快照。

## 签发与反馈

`cooling_schedule` 是最终列表，`selection` 是给园区冷站经理的业务摘要。`rejected` 给出过滤原因汇总，未授权条目不参与候选统计。`binding` 记录目录、词典、限制和观测版本。上游换版后旧回执返回 `edition_changed`，客户端以新请求编号重新查询。反馈字段为 `request_id, action_id, kind, item_id, note`，同一 `action_id` 可安全重试。

## 履约反馈与撤回裁决

`kind` 为 `fulfilled`（兼容 `completed/completion/performance/delivered` 及 `fulfil*` 前缀）的反馈是实际履约依据，必须引用本读者已签发回执中出现的 `item_id`；可选 `outcome`、`score/weight`（0..1）、`rating`（0..5）、`delivered_kw`、`shift_id`。履约链按 `principal + extra.subject` 归集，裁决时刻 `at` 只读取 `happened <= at` 的记录。

撤回有两个入口，处理结果一致：`POST /api/supply/feedback/withdraw`（兼容 `/api/supply/withdraw`、`/api/supply/withdrawal`）与 `POST /api/supply/feedback` 中 `kind` 为 `withdraw`（兼容 `withdrawal/retract/revoke` 及 `*_withdraw`）的报文。撤回字段为 `action_id`（本笔撤回的幂等标识，也接受 `withdraw_id/withdrawal_id/id`）、`target_action_id`（被撤回的履约反馈，也接受 `feedback_action_id/original_action_id/ref_action_id/feedback_id`）；只给 `item_id` 时撤回该站最后一条履约反馈。可选 `effective_at`（缺省为签发时刻）、`reason`、`note`、`request_id`、`subject`。撤回以自身 `action_id` 主键幂等：同标识同签名重试返回 `duplicate: true` 与原记录；同标识不同报文返回 `action_conflict`（409）；并发同笔撤回由写事务串行化，数据库只保留一条，效果一致。目标不存在返回 `withdrawal_target_missing`（404）。

撤回记录同时满足到达（`happened <= at`）与生效（`effective_at <= at`）才从新推荐的履约依据中剔除原反馈；晚到但尚未生效的撤回不影响更早裁决。已签发回执在签发时把当时证据写入 `details.fulfillment` 与每行 `cooling_schedule[].fulfillment`，之后的撤回不改写回执；`GET /api/supply/receipt` 仍可查到当时的 `active_action_ids`。

复约裁决在 M6 排序中启用：存在本主体履约/撤回历史时，先按当班可用班次类型（无 `peak` 标记的谷电班次优先，窗口仍须满足 `[opens, closes)`、容量与准入），再按有效履约信任度排序，最后沿用裕量、服务结束时刻、检索名次与标识稳定打破。证据状态为 `backed`（有有效反馈）、`evidence_withdrawn`（反馈已被生效撤回）或 `unobserved`。首选站最后一条反馈被撤回时，若其谷电时段仍可预约，裁决保留该班次但把依据标为 `evidence_withdrawn`，原因码 `valley_shift_retained_after_evidence_withdrawal`，并在 `details.fulfillment_adjudication` 与 `selection.preferred_shift` 中给出 `decision_code`、中文 `explanation` 与 `dilemma`（含仍有记录的高峰替代站）；不会把未知当成可靠，也不纯按剩余记录改推而错过仍来得及的谷电班次。无履约历史时完全沿用原能耗排序与输出。
