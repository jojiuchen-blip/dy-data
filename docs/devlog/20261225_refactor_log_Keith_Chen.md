# 开发日志 — 2026-12-25

> 主题：DYDATA-153 邮件 02 跟进榜高度修复并发布
> 操作人：Keith Chen
> 关联计划：docs/plans/delivery-plans/sub-delivery-plan-dydata-149-T0.1-report.md

---

## 一、执行概要

| # | 任务 | 关联 | 状态 |
|---|------|------|------|
| 1 | DYDATA-153 邮件 02 跟进榜高度修复并发布 | S4 | 已上线，内网待验 |
| 2 | DYDATA-154 日报邮件 01 区域激活明细默认收起 | S4 | 已上线，内网待验 |

**本日关键结论**：本任务无 foundation 漂移。未迁移、未发信，内网客户端与业务验收待确认。

---

## 二、操作详情

### 任务 1：DYDATA-153 邮件 02 跟进榜高度修复并发布
- **目标**：保留生产 01 原文和发信流程，按交接说明修复 02 筛选后行高。
- **操作**：从线上 Web 对应源码隔离接入交接样式及行内回退。比较原版和候选的实际 EML、预览、富文本，模拟引用与草稿重开。只替换 Web，重载代理并核对公网。
- **结果**：73 项日报浏览器测试及 145 项相关测试通过。390 和 1280 像素各 83 组筛选，单中心表头 49 像素、行高 43 像素，空结果仅剩表头。生产 10:31 切换到 3e5c6e45，公网 7 个页面、5 个匿名访问限制、112 个静态文件通过。
- **涉及文件**：apps/web/src/utils/clueDailyOrganizationMail.ts、tests/test_clue_daily_browser.py、docs/api/clue-daily.md、CHANGELOG.md、docs/verification/20261225-dydata-153-release.md、docs/plans/execution-plan.md、project-profile.md、docs/plans/delivery-plans/main-delivery-plan-dydata-149.md、docs/plans/delivery-plans/task-kanban-dydata-149.md、docs/plans/delivery-plans/sub-delivery-plan-dydata-149-T0.1-report.md

## 三、变更总览

`3e5c6e45` 修复 02 的样式与行内回退，补充引用重开回归测试。实际发布源码、构建包、验证证据与回退标识见[发布核对](../verification/20261225-dydata-153-release.md)。后续记录提交不包含运行代码。

## 四、发现的问题与修复

筛选隐藏行后，引用时保留的表格高度会分配给少数可见行。用 553 家虚构参榜店复现。改为按内容决定高度，并保留原生表格布局和宽度。原生产模板与新版在同一输入下，01 逐字一致，02 数据、选项、排名及密送相同。

## 五、复盘

用实机构建包和模拟接口再导出一次，比只在固定文件名下找样式可靠。编辑器仍可能移除剪贴板样式，内网复验时需分别检查 EML 与粘贴结果。本例仅记录。

## 六、待跟进事项

- [ ] 内网办公客户端以虚构样本复验回复、组合筛选、保存重开和还原。

---

## 补充更新 1（11:30 · 窗口 1）

### 任务 2：DYDATA-154 日报邮件 01 区域激活明细默认收起
- **目标**：保留全国激活摘要与未激活门店的线索影响，允许一次收起全部明细，方便接着读 02。
- **操作**：后台使用现有按钮和表格，HTML 与 EML 使用原生折叠，在明细内滚动。修复富文本粘贴丢失折叠子项的问题。对比上一版，验证引用、保存重开、样式和交互标记被移除、复制后实际粘贴。
- **结果**：npm --prefix apps/web run build 通过，pytest 日报、UI 治理及契约 145 项和浏览器 76 项通过，单文件样件检查通过。使用 165 个区域、1226 条未激活门店、553 家参榜门店的虚构邮件，在 390、900、1280 像素宽度验证从长表中段收起后 02 标题可见。桌面和窄屏各 83 组筛选通过。区域表数据、02 正文和纯文本与上版一致。本任务无 foundation 漂移。未上线、未投递，待内网客户端复验及业务验收。
- **涉及文件**：apps/web/src/pages/ClueDailyMail.tsx、apps/web/src/utils/clueDailyBrand.ts、apps/web/src/utils/clueDailyOrganizationMail.ts、tests/test_clue_daily_browser.py、docs/api/clue-daily.md、CHANGELOG.md、docs/plans/execution-plan.md、docs/plans/delivery-plans/main-delivery-plan-dydata-149.md、docs/plans/delivery-plans/sub-delivery-plan-dydata-149-T0.1-report.md、docs/plans/delivery-plans/task-kanban-dydata-149.md、project-profile.md

## 补充更新 2（20:00 · 窗口 1）

[DYDATA-154 邮件 Web 上线](../verification/20261225-dydata-154-release.md)。整合现行生产覆盖层，重建基线并复验实际候选，保留全部旧静态资源。公网核对通过，未迁移、未发信，待内网复验。
