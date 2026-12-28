# 开发日志 — 2026-12-25

> 主题为日报邮件兼容性修复、区域激活明细折叠和企微双图发布
> 操作人：Keith Chen
> 关联计划：docs/plans/delivery-plans/sub-delivery-plan-dydata-149-T0.1-report.md

---

## 一、执行概要

| # | 任务 | 关联 | 状态 |
|---|------|------|------|
| 1 | DYDATA-153 邮件 02 跟进榜高度修复并发布 | S4 | 已上线，内网待验 |
| 2 | DYDATA-154 日报邮件 01 区域激活明细默认收起 | S4 | 已上线，内网待验 |
| 3 | DYDATA-155 企微日报双图 | S4 | 已部署，待实际群验收 |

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

## 补充更新 3（20:19 · 窗口 1）

### 任务 3 · DYDATA-155 企微日报中心与大区双图

按已确认的 V33 实现同一快照的 30 天跟进和订单归属、上次正式名次、后台分图预览及顺序发送。已有配置继续生效，未新增权限或迁移。旧版历史待办不会阻断未展示该指标的图片，近 30 天线索归属仍须完整。详见[双图核对记录](../verification/20261225-dydata-155-wecom.md)。

前端生产构建通过。隔离 PostgreSQL、日报、线索发布、跟进指标、设计规范和前端契约共 245 项通过，浏览器回归另有 79 项通过。T0.1 计划一致性和环境检查通过。测试使用一次性本地 PostgreSQL 16，结束后已停止数据库并清理测试数据。构建仍有既有的大包体积提示，测试有依赖弃用警告。

涉及日报发布与发送、管理后台、品牌资源、接口说明、测试和计划记录。本任务无 foundation 漂移。

用户授权上线后，核实昨日排名只读快照覆盖投递记录，补充读锁声明，相关 93 项检查通过。首次上线前采集浏览器连接超时，原发布服务已恢复，未切换业务服务。将连接超时限定在生成图片前等待重试，补测 42 项通过。企微请求结果未知仍禁止自动重发。

第二次预计算因业务同步占用而延期，恢复原发布进程后增加同步空闲检查。三项数据同步成功后重新计算。北京时间 21:04:23 已部署 `0f06c5e2`，21:04:46 复验通过。第 49 版快照含 9 个中心、48 个大区，正式服务与候选生成的两张图分别一致。正式域名 7 个路由、6 个匿名鉴权检查及 113 个资源校验通过。无数据库迁移、未启用定时、未实际推送。 详见[上线记录](../verification/20261225-dydata-155-release.md)。
