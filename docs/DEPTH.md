# 业务模块与运行边界

## 功能模块

| 模块 | 业务模块 | 功能 | 核心代码 | 单元测试 |
|---|---|---|---|---|
| M1 | frost_brief | 解析请求、约束与可检索词 | `src/orchardwatch/frost_brief/interpretation.py` | `tests/test_frost_brief.py` |
| M2 | telemetry_history | 按发布时钟选择当前版本 | `src/orchardwatch/telemetry_history/selection.py` | `tests/test_telemetry_history.py` |
| M3 | patrol_intervals | 编制候选与来源证据 | `src/orchardwatch/patrol_intervals/ranking_signals.py` | `tests/test_patrol_intervals.py` |
| M4 | sensor_fit | 过滤不符合执行约束的记录 | `src/orchardwatch/sensor_fit/restrictions.py` | `tests/test_sensor_fit.py` |
| M5 | frost_calibration | 择优与明确降级 | `src/orchardwatch/frost_calibration/ordering.py` | `tests/test_frost_calibration.py` |
| M6 | patrol_orders | 产出操作回执并汇总 | `src/orchardwatch/patrol_orders/outcome.py` | `tests/test_patrol_orders.py` |
| M7 | patrol_dispatch | 巡棚单派发、改派时机与接单终态 | `src/orchardwatch/patrol_dispatch/board.py` | `tests/test_patrol_dispatch.py` |

## 退化边界

| 边界 | 输入 | 风险 | 处理 | 代码位置 | 测试 |
|---|---|---|---|---|---|
| TRAP-45 | 组合字符、全角符号与 Emoji 混排 | 重写前后无法定位原文 | 保留原文 Unicode 区间 | `src/orchardwatch/frost_brief/service.py` | `tests/test_frost_brief.py::TestRequest::test_unicode_offsets` |
| TRAP-42 | 未来记录已到达但还未生效 | 提前参与结果 | 在读视图和候选来源按事件时间裁剪 | `src/orchardwatch/telemetry_history/selection.py` | `tests/test_telemetry_history.py::TestEdition::test_future_record_is_absent_at_query_time` |
| TRAP-26 | 旧游标与新游标竞争发布 | 覆盖当班变更 | 事务内对比游标并拒绝旧写入 | `src/orchardwatch/telemetry_history/service.py` | `tests/test_telemetry_history.py::TestEdition::test_stale_publication_is_rejected` |
| TRAP-54 | 规则或档案切换后复用旧检索结果 | 用旧来源生成新回执 | 当前来源摘要与可见列表共同标识，发布和回滚重算 | `src/orchardwatch/telemetry_history/selection.py` | `tests/test_telemetry_history.py::TestEdition::test_version_replay_restores_old_index` |
| TRAP-43 | 召回源空集 | 除零或误发一个兜底条目 | 明确零覆盖与空召回 | `src/orchardwatch/patrol_intervals/service.py` | `tests/test_patrol_intervals.py::TestCandidate::test_empty_corpus_remains_defined` |
| TRAP-23 | 临时限制结束时刻 | 相邻窗口被重复禁用 | 使用半开窗口 | `src/orchardwatch/sensor_fit/contracts.py` | `tests/test_sensor_fit.py::TestGate::test_half_open_control_window` |
| TRAP-19 | 全局和单记录限制同时命中 | 规则顺序改变处理结果 | 统一按阶段过滤并对结果归因 | `src/orchardwatch/sensor_fit/service.py` | `tests/test_sensor_fit.py::TestGate::test_overlapping_rules_are_order_independent` |
| TRAP-53 | 长短和空查询混合批请求 | 候选统计相互影响 | 独立计算候选和排序证据 | `src/orchardwatch/patrol_orders/service.py` | `tests/test_patrol_orders.py::TestWorkflow::test_online_and_separate_batch_agree` |
| TRAP-61 | 同一地块并发派单 | 一块地出现两张有效单 | `BEGIN IMMEDIATE` 串行写，部分唯一索引兜底，冲突重试收敛 | `src/orchardwatch/patrol_dispatch/board.py` | `tests/test_patrol_dispatch.py::TestReassignment::test_concurrent_dispatch_leaves_one_active_order_per_plot` |
| TRAP-62 | 同一派单请求重试 | 重复建单、回执漂移 | `request_id` 主键存首次响应，重试原样返回；换载荷复用拒绝 | `src/orchardwatch/patrol_dispatch/board.py` | `tests/test_patrol_dispatch.py::TestDispatchIssue::test_retry_returns_original_order_without_new_records` |
| TRAP-63 | 原队接单宽限与结霜截止冲突 | 等原队回话让候补错过到场 | 改派时点取 `min(accept_by, 截止-候补路程)`，候补赶不上则不改派 | `src/orchardwatch/patrol_dispatch/service.py` | `tests/test_patrol_dispatch.py::TestReassignment::test_switch_is_proactive_when_waiting_would_strand_alternate` |
| TRAP-64 | 被替换巡棚单的迟到接单 | 旧单被恢复为有效单 | 接单只做 `issued→accepted` 条件更新，迟到接单仅留审计并返回当前有效单 | `src/orchardwatch/patrol_dispatch/board.py` | `tests/test_patrol_dispatch.py::TestAcceptance::test_late_acceptance_never_revives_a_replaced_order` |

运营员可使用 inspect 查看切换前后的诊断。人工处理、禁售和权限缺失由服务使用同一套查询链路产生。
