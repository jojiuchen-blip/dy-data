# T1.1 商品分配和复盘

### T1.1 商品分配和复盘

**PRD 双链·读**：
- `docs/prd/mainprd-clue-center.md`
- `docs/prd/foundation/foundation-api-clue-center/rules-and-store-groups.md`

**核心逻辑**：共同首派，单店留存或前两轮 48 小时转派，兜底持续负责。首选及时跟进，平分再看累计和距离。

**核心文件**：
- `apps/api/dy_api/clue_product_routing.py`
- `apps/worker/clue_allocation_engine.py`
- `apps/worker/clue_follow_up_state.py`
- `apps/worker/clue_trial_scores.py`
- `apps/worker/clue_product_reentry.py`
- `tests/test_clue_product_lifecycle_integration.py`

**完成标准**：新规则仅自动作用于新入池。已跟进的旧单沿用原规则。按[交接说明](../../devlog/20261224_product_follow_priority.md#reentry)单独重接符合条件的未跟进存量，保留历史路径。日常派单不增加逐单实验写入，前端构建和后端回归通过。

**完成收尾：验证**：执行专项、回归、构建并记录真实发布结果。

**完成收尾：状态同步**：记录验收与回退依据。

**Owner**：代码已合入，发布同事执行上线，业务负责人验收。

**前置**：DYDATA-150 已登记并授权。

**状态**：进行中
