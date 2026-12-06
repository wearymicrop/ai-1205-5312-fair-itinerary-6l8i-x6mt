# 系统设计文档 · 非遗市集摊位精排与品类打散出摊重排（`craft_fair_rank`）

## 1. 系统定位与架构概览

- 领域：AI/ML - 搜索与推荐
- 核心机制：以 `booth_attr_bundler` 屏蔽填充槽位提取单批等价特征，经 `visit_score_calib` 执行 max-shifted LogSumExp/Softmax、温度缩放 ECE 校准与能量 OOD 拒识；通过 `fair_quota_registry` 的 SQLite WAL + CAS 乐观锁与 Hamilton 最大余额法持久化守恒门类配额，联动 `closing_window_boost` 临闭 Sigmoid 提权与规则优先级仲裁、`stroll_repeat_guard` 曝光疲劳与 IPS 纠偏，最终由 `craft_spacing_opt` 与 `market_rank_journal` 输出并核验滑动窗打散、配额守恒及单批/填充批等价的游览终排单。
- 使用者与场景：文创市集游客查询实时推荐摊位游览路线，运营台按出摊时段推进手作门类配额版本并核验不变量。
- **业务对象与输出**：对象：游客文创市集候选摊位与手作门类间隔及快闪闭市时窗；结果：满足门类打散、临闭摊优先与去曝光疲劳的游览终排单
- **运行与存储基线**：零第三方运行时依赖；持久化采用本地 SQLite WAL 事务与原子 JSON 快照写入，支持只读目录挂载下自动回退临时运行目录。

## 2. 子系统职责与模块边界

各功能子系统采用物理子包隔离，仅通过公开契约（`contracts.py` / `service.py` / `__init__.py`）交互，模块依赖保持严格有向无环图（DAG）。

| 子系统 | 核心职责 | 调用入口 | 关键源码 | 对应测试 |
| --- | --- | --- | --- | --- |
| 摊位特征组装 (`booth_attr_bundler`) | 组装摊位理化与避雨邻近特征并严格屏蔽填充槽位 | `POST /api/calib/score` | `src/craft_fair_rank/booth_attr_bundler/contracts.py` `src/craft_fair_rank/booth_attr_bundler/feature_assembler.py` `src/craft_fair_rank/booth_attr_bundler/service.py` | `tests/test_booth_attr_bundler.py` |
| 温度校准拒识 (`visit_score_calib`) | 拟合温度缩放降 ECE、计算 max-shifted Softmax 并拒识 OOD 摊位 | `POST /api/calib/score` | `src/craft_fair_rank/visit_score_calib/contracts.py` `src/craft_fair_rank/visit_score_calib/logit_calibrator.py` `src/craft_fair_rank/visit_score_calib/service.py` | `tests/test_visit_score_calib.py` |
| 配额版本仓储 (`fair_quota_registry`) | 以 Hamilton 最大余额法分配整数槽位并在 WAL 内 CAS 推进版本 | `POST /api/quotas/promote` | `src/craft_fair_rank/fair_quota_registry/contracts.py` `src/craft_fair_rank/fair_quota_registry/quota_allocator.py` `src/craft_fair_rank/fair_quota_registry/service.py` | `tests/test_fair_quota_registry.py` |
| 临闭时段提权 (`closing_window_boost`) | 计算临闭倒计时 Sigmoid 紧迫度并按显式优先级仲裁可达与淘汰规则 | `POST /api/rank` | `src/craft_fair_rank/closing_window_boost/contracts.py` `src/craft_fair_rank/closing_window_boost/urgency_curve.py` `src/craft_fair_rank/closing_window_boost/service.py` | `tests/test_closing_window_boost.py` |
| 曝光疲劳抑制 (`stroll_repeat_guard`) | 同步游客曝光台账并计算 IPS 位置纠偏与指数重复曝光衰减 | `POST /api/rank` | `src/craft_fair_rank/stroll_repeat_guard/contracts.py` `src/craft_fair_rank/stroll_repeat_guard/fatigue_debiaser.py` `src/craft_fair_rank/stroll_repeat_guard/service.py` | `tests/test_stroll_repeat_guard.py` |
| 品类间隔重排 (`craft_spacing_opt`) | 执行滑动窗门类打散与配额上限约束重排并保持信号尺度不变 | `POST /api/rank` | `src/craft_fair_rank/craft_spacing_opt/contracts.py` `src/craft_fair_rank/craft_spacing_opt/window_reranker.py` `src/craft_fair_rank/craft_spacing_opt/service.py` | `tests/test_craft_spacing_opt.py` |
| 可走完路线编排 (`walk_route_planner`) | 基于步行矩阵与收摊时窗逐站叠加步行/停留，生成抵达不晚于收摊的终排单并仲裁跨区代价 | `POST /api/walk-route` | `src/craft_fair_rank/walk_route_planner/contracts.py` `src/craft_fair_rank/walk_route_planner/walk_matrix.py` `src/craft_fair_rank/walk_route_planner/route_planner.py` `src/craft_fair_rank/walk_route_planner/service.py` | `tests/test_walk_route_planner.py` |
| 精排日志核验 (`market_rank_journal`) | 编排全链路重排、核验批不变性与空集安全指标并持久化至 WAL（含步行时序台账） | `GET /api/journal/entries` | `src/craft_fair_rank/market_rank_journal/contracts.py` `src/craft_fair_rank/market_rank_journal/invariant_auditor.py` `src/craft_fair_rank/market_rank_journal/service.py` | `tests/test_market_rank_journal.py` |

## 3. 边界条件与可靠性设计

下表汇总系统在数值计算、时间窗口、并发版本、数据隔离及状态同步等关键边界上的工程保护策略：

| 边界场景 | 异常风险与背景 | 工程实现方案 | 代码位置 | 验证测试 |
| --- | --- | --- | --- | --- |
| 规则优先级冲突仲裁 | 同一摊位同时触发售罄/不可达、国家级非遗与避雨提权多条规则；直觉处理易导致：按代码或列表顺序覆盖，调整规则先后即改判 | 按 `(priority, rule_id)` 确定性排序仲裁并记录全量命中规则 | `src/craft_fair_rank/closing_window_boost/urgency_curve.py:64` | `tests/test_closing_window_boost.py::TestClosingWindowBoost::test_shuffling_rule_order_yields_identical_decisions` |
| 离散配额舍入守恒分配 | 非整除门类权重切分整数展示槽位产生四舍五入尾差；直觉处理易导致：各自四舍五入后总槽位数多出或缺少 1 至 2 个 | Hamilton 最大余额法按余数及门类字典序分配剩余槽位并验守恒 | `src/craft_fair_rank/fair_quota_registry/quota_allocator.py:15` | `tests/test_fair_quota_registry.py::TestFairQuotaRegistry::test_hamilton_apportionment_conserves_exact_total_slots` |
| 并发更新乐观锁冲突拦截 | 多运营端同时切换日/夜场配额版本产生陈旧覆盖；直觉处理易导致：后提交无条件覆盖最新生效配额与滑动窗参数 | SQLite WAL 事务内校验 `expected_version` CAS 锁并抛 `QuotaVersionConflict` | `src/craft_fair_rank/fair_quota_registry/quota_allocator.py:175` | `tests/test_fair_quota_registry.py::TestFairQuotaRegistry::test_cas_optimistic_lock_rejects_stale_promotion` |
| 极端得分数值溢出稳定性 | 摊位精排 logits 落入 `±500` 极端区间；直觉处理易导致：`exp(x)` 溢出为 `inf/nan` 或全负下溢致 `0/0` | `logsumexp_shifted` 与 `softmax_shifted` 平移峰值 `max(z)` 再归一 | `src/craft_fair_rank/visit_score_calib/logit_calibrator.py:12` | `tests/test_visit_score_calib.py::TestVisitScoreCalib::test_extreme_logits_500_match_decimal_oracle_without_nan` |
| 空集与零正样本安全评测 | 游客无正反馈曝光记录或评测查询未标定相关摊位；直觉处理易导致：曝光转化率或 NDCG 分母为零引发 `ZeroDivisionError` | 显式输出 `EMPTY_RELEVANT_SET` / `ZERO_POSITIVE_CLICKS` 并走先验安全分支 | `src/craft_fair_rank/market_rank_journal/invariant_auditor.py:17` | `tests/test_market_rank_journal.py::TestMarketRankJournal::test_empty_relevant_booth_ids_emits_safe_metrics` |
| 置信度校准与分布外拒识 | 未校准过自信分数放行分布外噪声摊位；直觉处理易导致：对全零或扁平噪声特征给出接近 1.0 的高置信 | 网格拟合温度缩放降低 ECE 并以自由能阈值 `E(x) > cutoff` 拒识 OOD | `src/craft_fair_rank/visit_score_calib/logit_calibrator.py:113` | `tests/test_visit_score_calib.py::TestVisitScoreCalib::test_temperature_calibration_reduces_ece_and_rejects_ood` |
| 多路异构分数融合与位置纠偏 | 临闭提权、访问分与曝光疲劳异构尺度叠加且前门曝光倾斜；直觉处理易导致：某路分值放大百倍即垄断重排，深巷优质摊位被埋没 | `rank_normalize_map` 秩归一融合 + IPS 纠偏与指数曝光疲劳衰减 | `src/craft_fair_rank/craft_spacing_opt/window_reranker.py:15` | `tests/test_craft_spacing_opt.py::TestCraftSpacingOpt::test_urgency_scale_invariance_via_rank_normalization` |
| 单条与拼批推理结果一致性 (`batch=1` 逐条评估与填充至 `batch=16` 混批推理结果不一致) | 批统计或未屏蔽的填充位污染有效摊位特征与打分 | 单样本独立特征归一 + `valid_mask` 严格隔离填充位，误差 `< 1e-6` | `src/craft_fair_rank/booth_attr_bundler/feature_assembler.py:37` | `tests/test_booth_attr_bundler.py::TestBoothAttrBundler::test_batch_one_equals_padded_batch_outputs_within_1e6` |
| 远端临闭摊与近端宽裕摊的路线取舍 | 先赶远端再顺逛近端可增加覆盖却更绕；若只按单摊分值排位，会出现抵达晚于收摊或四区来回折返；直觉处理易导致：贪心选最近摊位，错过即将收摊的远端高价值摊 | 逐站累计前序步行+停留计算抵达余量，硬约束 `slack >= buffer`，并以分值秩、紧迫度/余量与显式跨区代价的确定性插入分仲裁，输出含总步行与逐站余量的时序台账 | `src/craft_fair_rank/walk_route_planner/route_planner.py:84` | `tests/test_walk_route_planner.py::TestWalkRoutePlanner::test_urgent_far_booth_prioritized_over_comfortable_near_booth` |

## 4. 核心不变式与一致性约束

- 配额守恒不变量：任意时刻活跃版本的各门类分配整数槽位之和严格等于 `total_slots`，且终排单中各门类入选数不超过配额上限。
- 滑动窗间隔不变量：任意连续 `sliding_window` 个已排摊位内同一手作门类出现次数不超过 `max_per_craft_in_window`。
- 批推理不变性：`batch=1` 与任意填充长度 `batch=N` 对同一非填充摊位的校准得分最大绝对偏差 `< 1e-6`。
- 可走完路线不变量：终排单每一站抵达时刻不晚于该摊收摊时刻扣除浏览余量（`arrival_slack_min >= browse_buffer_minutes`），`total_walk_minutes` 严格等于逐站 `walk_from_previous_min` 之和，且相同输入重算得到相同 `route_digest` 与逐站抵达余量。

## 5. 运行边界与非目标范围

- 当前游览路线重排基于静态分区与步行时间估算，不包含市集瞬时人流拥堵热力图与动态排队等待预测。
