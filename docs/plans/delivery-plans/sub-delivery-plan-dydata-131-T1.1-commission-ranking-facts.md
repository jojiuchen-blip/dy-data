# T1.1 月度分佣发布与读取

### T1.1 月度分佣发布与读取

**PRD 双链·读**
- `docs/prd/mainprd-dy-data.md`
- `docs/prd/subprd/01-subprd-store-ranking.md`
- `docs/api/dashboard-publications.md`

**核心逻辑**
从既有受保护与当前费用权威读取金额，按原订单可证实的直播或短视频分流。销售基数按有效支付月和销售门店，核销基数按原有效核销月和核销门店。推广费沿用费用归属月；保留既有已入账调整。构建器发布月、门店和商品类型的窄聚合，只读路由对同版数据应用用户门店范围。已核算未正式出账的读数沿用 FIN01 与现有财务角色权限。

**固定响应合同**：`GET /api/v1/dashboard/store-ranking/commission`，参数 `periodKey`、`productType`、`q`、`rankingBasis`、`page`、`pageSize`、`publication_id`。排序键 `SALES_BASE_MONTH`、`VERIFIED_BASE_MONTH`、`PROMOTION_FEE_MONTH`，默认推广服务费降序。标准数据包返回 `periodKey`、`productType`、`rankingBasis`、`total`、`page`、`pageSize`、`scopeMode=AUTHORIZED`、`dataStatus=READY/PARTIAL`。`totals` 与 `list` 的金额字段为 `salesCommissionBaseCent`、`verifiedCommissionBaseCent`、`promotionMonthFeeCent`；行含 `rank`、`storeId`、`storeName`。该月无可用结果且来源未齐时返回 `PUBLICATION_PERIOD_NOT_READY`。原筛选结果可增加 `commissionRankingMonths` 与 `commissionRankingProductTypes`。

**核心文件**
- `apps/api/dy_api/dashboard_publications/commission_monthly.py`
- `apps/api/dy_api/dashboard_publications/finance.py`
- `apps/api/dy_api/dashboard_publications/commission_types.py`
- `apps/api/dy_api/routes/dashboard.py`
- `alembic/versions/`

**完成标准**
多券和调整不重复。10 月支付、11 月核销的基数、费用分别正确。11 月部分出账可取同版可用数据，10 月缺数时 11 月可用。跳过其他渠道，按权限隔离，分页前合计。

**Verification Method**
pytest 覆盖真实构建、跨月、退款／撤核、排序筛选、同版及授权；验证 PostgreSQL 迁移与依赖。

**Evidence**
[DYDATA-131](https://linear.app/keith-lim/issue/DYDATA-131) 与仓库发布记录。

**Failure Handling**
保留上一完整发布及对应账期、权限和真实原因。禁止将未知金额显示为正式零。

**完成收尾：状态同步**
把实际构建、验证、部署与业务差异回填工单。

**Owner**：本对话执行。

**前置**：DYDATA-125 原始渠道口径。

**状态**：待验收
