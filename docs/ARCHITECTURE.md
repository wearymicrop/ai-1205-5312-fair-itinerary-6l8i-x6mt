# 架构与核心设计 · craft_fair_rank — 非遗市集摊位推荐精排与品类打散出摊时段重排引擎

- **运行栈**：Python 3.11 标准库（CLI + HTTP JSON API + SQLite WAL）
- **核心机制**：以 `booth_attr_bundler` 屏蔽填充槽位提取单批等价特征，经 `visit_score_calib` 执行 max-shifted LogSumExp/Softmax、温度缩放 ECE 校准与能量 OOD 拒识；通过 `fair_quota_registry` 的 SQLite WAL + CAS 乐观锁与 Hamilton 最大余额法持久化守恒门类配额，联动 `closing_window_boost` 临闭 Sigmoid 提权与规则优先级仲裁、`stroll_repeat_guard` 曝光疲劳与 IPS 纠偏，最终由 `craft_spacing_opt` 与 `market_rank_journal` 输出并核验滑动窗打散、配额守恒及单批/填充批等价的游览终排单。
- **业务场景**：文创市集游客查询实时推荐摊位游览路线，运营台按出摊时段推进手作门类配额版本并核验不变量。

## 子系统与模块边界

| 子系统 | 核心职责 | 核心源码 | 单元测试 |
| --- | --- | --- | --- |
| 摊位特征组装 (`booth_attr_bundler`) | 组装摊位理化与避雨邻近特征并严格屏蔽填充槽位 | `src/craft_fair_rank/booth_attr_bundler/contracts.py` `src/craft_fair_rank/booth_attr_bundler/feature_assembler.py` `src/craft_fair_rank/booth_attr_bundler/service.py` | `tests/test_booth_attr_bundler.py` |
| 温度校准拒识 (`visit_score_calib`) | 拟合温度缩放降 ECE、计算 max-shifted Softmax 并拒识 OOD 摊位 | `src/craft_fair_rank/visit_score_calib/contracts.py` `src/craft_fair_rank/visit_score_calib/logit_calibrator.py` `src/craft_fair_rank/visit_score_calib/service.py` | `tests/test_visit_score_calib.py` |
| 配额版本仓储 (`fair_quota_registry`) | 以 Hamilton 最大余额法分配整数槽位并在 WAL 内 CAS 推进版本 | `src/craft_fair_rank/fair_quota_registry/contracts.py` `src/craft_fair_rank/fair_quota_registry/quota_allocator.py` `src/craft_fair_rank/fair_quota_registry/service.py` | `tests/test_fair_quota_registry.py` |
| 临闭时段提权 (`closing_window_boost`) | 计算临闭倒计时 Sigmoid 紧迫度并按显式优先级仲裁可达与淘汰规则 | `src/craft_fair_rank/closing_window_boost/contracts.py` `src/craft_fair_rank/closing_window_boost/urgency_curve.py` `src/craft_fair_rank/closing_window_boost/service.py` | `tests/test_closing_window_boost.py` |
| 曝光疲劳抑制 (`stroll_repeat_guard`) | 同步游客曝光台账并计算 IPS 位置纠偏与指数重复曝光衰减 | `src/craft_fair_rank/stroll_repeat_guard/contracts.py` `src/craft_fair_rank/stroll_repeat_guard/fatigue_debiaser.py` `src/craft_fair_rank/stroll_repeat_guard/service.py` | `tests/test_stroll_repeat_guard.py` |
| 品类间隔重排 (`craft_spacing_opt`) | 执行滑动窗门类打散与配额上限约束重排并保持信号尺度不变 | `src/craft_fair_rank/craft_spacing_opt/contracts.py` `src/craft_fair_rank/craft_spacing_opt/window_reranker.py` `src/craft_fair_rank/craft_spacing_opt/service.py` | `tests/test_craft_spacing_opt.py` |
| 可走完路线编排 (`walk_route_planner`) | 按步行矩阵、停留与收摊时窗逐站编排可走完终排单，仲裁抵达余量与跨区代价 | `src/craft_fair_rank/walk_route_planner/contracts.py` `src/craft_fair_rank/walk_route_planner/walk_matrix.py` `src/craft_fair_rank/walk_route_planner/route_planner.py` `src/craft_fair_rank/walk_route_planner/service.py` | `tests/test_walk_route_planner.py` |
| 精排日志核验 (`market_rank_journal`) | 编排全链路重排、核验批不变性与空集安全指标并持久化至 WAL（含步行时序台账） | `src/craft_fair_rank/market_rank_journal/contracts.py` `src/craft_fair_rank/market_rank_journal/invariant_auditor.py` `src/craft_fair_rank/market_rank_journal/service.py` | `tests/test_market_rank_journal.py` |

## 关键工程约束与不变量

| 约束编号 | 边界场景与工程实现 | 实现位置 | 回归测试 |
| --- | --- | --- | --- |
| INV-01 | 同一摊位同时触发售罄/不可达、国家级非遗与避雨提权多条规则：按 `(priority, rule_id)` 确定性排序仲裁并记录全量命中规则 | `src/craft_fair_rank/closing_window_boost/urgency_curve.py:64` | `tests/test_closing_window_boost.py::TestClosingWindowBoost::test_shuffling_rule_order_yields_identical_decisions` |
| INV-02 | 非整除门类权重切分整数展示槽位产生四舍五入尾差：Hamilton 最大余额法按余数及门类字典序分配剩余槽位并验守恒 | `src/craft_fair_rank/fair_quota_registry/quota_allocator.py:15` | `tests/test_fair_quota_registry.py::TestFairQuotaRegistry::test_hamilton_apportionment_conserves_exact_total_slots` |
| INV-03 | 多运营端同时切换日/夜场配额版本产生陈旧覆盖：SQLite WAL 事务内校验 `expected_version` CAS 锁并抛 `QuotaVersionConflict` | `src/craft_fair_rank/fair_quota_registry/quota_allocator.py:175` | `tests/test_fair_quota_registry.py::TestFairQuotaRegistry::test_cas_optimistic_lock_rejects_stale_promotion` |
| INV-04 | 摊位精排 logits 落入 `±500` 极端区间：`logsumexp_shifted` 与 `softmax_shifted` 平移峰值 `max(z)` 再归一 | `src/craft_fair_rank/visit_score_calib/logit_calibrator.py:12` | `tests/test_visit_score_calib.py::TestVisitScoreCalib::test_extreme_logits_500_match_decimal_oracle_without_nan` |
| INV-05 | 游客无正反馈曝光记录或评测查询未标定相关摊位：显式输出 `EMPTY_RELEVANT_SET` / `ZERO_POSITIVE_CLICKS` 并走先验安全分支 | `src/craft_fair_rank/market_rank_journal/invariant_auditor.py:17` | `tests/test_market_rank_journal.py::TestMarketRankJournal::test_empty_relevant_booth_ids_emits_safe_metrics` |
| INV-06 | 未校准过自信分数放行分布外噪声摊位：网格拟合温度缩放降低 ECE 并以自由能阈值 `E(x) > cutoff` 拒识 OOD | `src/craft_fair_rank/visit_score_calib/logit_calibrator.py:113` | `tests/test_visit_score_calib.py::TestVisitScoreCalib::test_temperature_calibration_reduces_ece_and_rejects_ood` |
| INV-07 | 临闭提权、访问分与曝光疲劳异构尺度叠加且前门曝光倾斜：`rank_normalize_map` 秩归一融合 + IPS 纠偏与指数曝光疲劳衰减 | `src/craft_fair_rank/craft_spacing_opt/window_reranker.py:15` | `tests/test_craft_spacing_opt.py::TestCraftSpacingOpt::test_urgency_scale_invariance_via_rank_normalization` |
| INV-08 | `batch=1` 逐条评估与填充至 `batch=16` 混批推理结果不一致：单样本独立特征归一 + `valid_mask` 严格隔离填充位，误差 `< 1e-6` | `src/craft_fair_rank/booth_attr_bundler/feature_assembler.py:37` | `tests/test_booth_attr_bundler.py::TestBoothAttrBundler::test_batch_one_equals_padded_batch_outputs_within_1e6` |
| INV-09 | 远端临闭摊与近端宽裕摊的路线取舍，且需避免四区来回折返：逐站累计前序步行与停留，硬约束 `arrival_slack_min >= browse_buffer_minutes`，并以分值秩、抵达余量/紧迫度与显式跨区代价的确定性插入分裁决下一站，台账留存总步行与逐站抵达余量并以 `route_digest` 保证相同输入重算一致 | `src/craft_fair_rank/walk_route_planner/route_planner.py:84` | `tests/test_walk_route_planner.py::TestWalkRoutePlanner::test_every_stop_arrives_no_later_than_closing_with_buffer` |
