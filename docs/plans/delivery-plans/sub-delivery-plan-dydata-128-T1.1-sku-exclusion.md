# T1.1 费用资格和门店出账

### T1.1 按核销日排除无生效费率的 SKU

**PRD 双链·读**：
- `docs/prd/mainprd-dy-data.md`
- `docs/prd/subprd/02-subprd-store-settlement.md`
- `docs/prd/foundation/foundation-schema-dy-data/product-rule-source.md`
- `docs/prd/foundation/foundation-schema-dy-data/settlement-reporting.md`

**核心逻辑**：先用有效核销日和可识别的订单 SKU 查后台费率。无有效版本的券留存排除依据，两方向均跳过并继续同店账单流程。SKU 不可确认或订单与核销 SKU 存在可能影响计费的矛盾时保留原有保护。

**核心文件**：
- `apps/worker/settlement.py`
- `apps/worker/monthly_close_scope.py`
- `docs/api/settlement-scope-rules.md`
- `tests/test_monthly_close_name_scope.py`

**完成标准**：无规则、仅未来规则及已停用规则均排除，同店合格券按基线费率出账。平台下架历史、零费率、真实数据缺失、保护链及冲销回归通过。

**Verification Method**：合成有效核销和实时状态的月结端到端测试，相关及全量 pytest，Web build，CI 真实 PostgreSQL 门禁和线上只读验证。

**Evidence**：[DYDATA-128](https://linear.app/keith-lim/issue/DYDATA-128/未启用或无生效费率的-sku-跳过分账并解除门店暂缓) 与本轮开发日志。

**Failure Handling**：数据矛盾保留现有费用和账单保护。验证失败时记录证据并处理受影响步骤。

**完成收尾：状态同步**：在 Linear 与开发日志记录结果、账单保护证据与发布状态，将用户验收作为关闭条件。

**Owner**：本 Codex 对话执行，业务负责人验收。

**前置**：DYDATA-128 已登记，用户已批准本次规则变更。

**状态**：进行中
