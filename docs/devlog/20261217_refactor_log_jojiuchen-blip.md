# 开发日志 — 2026-12-17

> 主题：DYDATA-142 来客月结和门店明细
> 操作人：jojiuchen-blip
> 关联计划：docs/plans/delivery-plans/sub-delivery-plan-dydata-142-T1.1-laike.md

---

## 一、执行概要

| # | 任务 | 关联 | 状态 |
|---|------|------|------|
| 1 | DYDATA-142 来客月结和门店明细 | S4 | 本地验证通过，待生产验收 |

**本日关键结论**：本地样本和测试库通过，线上登录、正式导出与完整发布仍需验收。历史原件未随代码入库。

---

## 二、操作详情

### 任务 1：DYDATA-142 来客月结和门店明细
- **目标**：按核销月留存来客原始导出和身份依据，正常券逐店核平后自动出账并由门店自行确认。
- **操作**：增加可选月结采集、双向核对、异常补查、原表与账单回读，扩展授权明细的搜索和账号展示。用私有历史样本复验，检查逐券、逐店金额与跨年边界。
- **结果**：前端生产构建成功。页面及视觉治理 112 项通过，接口选测 45 项通过，月结回归 93 项通过和 11 项跳过。调度及月结配置 80 项通过，增加月结发现测试后 85 项通过和 2 项跳过，各组有重叠。未执行生产切换。
- **涉及文件**：apps/worker/laike_close/review.py、apps/worker/laike_close/collect.py、apps/worker/laike_close/report.py、apps/worker/month_close.py、apps/worker/settlement.py、apps/worker/settlement_rebuild.py、apps/worker/scheduler.py、apps/api/dy_api/routes/dashboard.py、apps/web/src/pages/OrderDetailsPage.tsx、apps/web/src/pages/FinanceOrderDetailsPage.tsx、deploy/compose.yaml、tests/test_laike_month_close.py、docs/api/laike-month-close.md

---

## 三、变更总览

| 操作 | 文件 | 说明 |
|------|------|------|
| 新建 | `apps/worker/laike_close/` | 授权导出、整月来源归档、核对、报表和状态检查 |
| 修改 | `apps/worker/` 和 `deploy/compose.yaml` | 受配置控制的月结调度、计费和发布检查 |
| 修改 | `apps/api/dy_api/routes/` 和 `apps/web/src/` | 账单归属和带货账号搜索 |
| 新建 | `tests/test_laike_month_close.py` 和 `docs/api/laike-month-close.md` | 月结验证和运维步骤 |
| 修改 | `docs/plans/` 和 `CHANGELOG.md` | 执行进度及未发布条目 |

### Git 提交记录

源码版本和验收记录在 [DYDATA-142](https://linear.app/keith-lim/issue/DYDATA-142) 关联。

---

## 四、发现的问题 / 缺陷

当前网络未能完成服务器连接。生产账号、全量费率和月结运行状态仍需回读。缺少生产侧全量凭证时，只能把历史结果作为样本。

---

## 五、复盘

### 做得好的

从核销全表出发，按原始凭证定位每张券。表格实际写入后重新打开，逐券核对两费并按门店复算。

### 遇到的问题

订单和核销导出的渠道可能不同。保留两个原始值，按已经确认的渠道规则核对，并把争议记录单列。

### 今日经验总结

原账、试算和财务汇总分列，分别保留来源和账期。来源不完整时不把待核金额当作正式零账。

---

## 六、待跟进事项

- [ ] 确认发布路径、验证服务器来客授权与受控试导，核实完整的名册及费率，按运行说明启用并核对门店可见范围。
