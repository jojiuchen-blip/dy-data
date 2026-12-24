# T1.1 财务登记

### T1.1 财务登记

**PRD 双链·读**
- `docs/prd/mainprd-dy-data.md`
- `docs/prd/subprd/05-subprd-finance-promotion.md`
- `docs/prd/subprd/06-subprd-finance-management.md`
- `docs/api/dashboard-publications.md`

**核心逻辑** 核对三个历史账期的门店汇总及券费。仅财务读数采用登记版，原凭证和后续账期保持独立。

**核心文件**
- `apps/api/dy_api/routes/dashboard.py`
- `apps/api/dy_api/dashboard_publications/finance.py`
- `apps/web/src/pages/FinanceFeePage.tsx`

**完成标准** 六项金额与财务原表一致。可追到门店和原表行，重复导入不叠加，权限隔离，10 月可查。验证原账及发票状态不变。

**Verification Method** pytest、前端构建、私密原表预演、登记后读取与验收。

**Evidence** [DYDATA-141](https://linear.app/keith-lim/issue/DYDATA-141) 记录环境与验收。

**Failure Handling** 导入不完整时不发布，保留原有版本，冲突不得覆盖。

**完成收尾：状态同步** 登记版本、验证结果和遗留风险。

**Owner** 当前执行窗口。

**前置** 用户已确认三个月两项费用按当月财务原表全额登记。

**状态**：进行中
