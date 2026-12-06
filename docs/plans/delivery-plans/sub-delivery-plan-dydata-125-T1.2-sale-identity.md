# T1.2 销售身份留存与当期资格

### T1.2 留存可验证身份并读取核销月月底归属

**PRD 双链·读**：
- `docs/prd/mainprd-dy-data.md`
- `docs/prd/foundation/foundation-schema-dy-data/account-qualification.md`
- `docs/prd/subprd/02-subprd-store-settlement.md`

**核心逻辑**：复用每日已有采集，保存抖音 ID、原始账号依据、观察时间和来源版本。使用可验证的同一账号映射处理改名，冻结名册取当期认证子机构资格和门店。无证据的身份保留可回查原因。

**核心文件**：
- `apps/worker/collectors/orders.py`
- `apps/worker/sale_identity.py`
- `apps/worker/browser_exports/backend_aweme.py`
- `apps/worker/account_qualification.py`
- `apps/worker/month_close.py`

**完成标准**：同 ID 改名、同名多号、冲突、直接 ID 缺失和已确认区域号门店各有证据与结果。相邻期与同月重跑对账，门店可查看、审阅和确认正式账单。

**Verification Method**：合成冲突与变更测试、真实源覆盖及月账单核验。

**Evidence**：[DYDATA-125](https://linear.app/keith-lim/issue/DYDATA-125) · [生产发布与 11 月核对](../../verification/20261207-dydata-125-131-joint-release.md)。

**Failure Handling**：结构化记录待核依据与实际影响。保持锁账版本。

**完成收尾：状态同步**：回填代码、运行、生产及业务验收状态。

**Owner**：本对话执行。

**前置**：T1.1 候选分流通过。

**状态**：进行中
