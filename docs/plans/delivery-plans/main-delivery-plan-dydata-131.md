# DYDATA-131 全国门店月榜按所选月展示

> **版本** v1
> **发布日期** 2026-12-06
> **适用范围** DYDATA-131
> **上游发现结论** canProceed=true, slug=dy-data

## 0. 本计划使用指南

以 [DYDATA-131](https://linear.app/keith-lim/issue/DYDATA-131) 的最新确认和仓库静态发布契约为依据。旧子 PRD 的累计说明供兼容现有其他接口使用。

### 0.1 PRD 加载约束

按子计划读当前月榜、结算权威源及相关前端规范。渠道使用 DYDATA-125 的订单原字段解析。

### 0.2 读前门禁和 AI 自检清单

独立工作树承接 DYDATA-125 已验证候选。通过套件、S4 路由、计划一致性和任务上下文后实施。

### 0.3 完成前验证门禁

固定同一发布版本，按上海账期核对金额、筛选、权限、部分出账和缺数提示。

## 环境依赖声明

| 依赖项 | 版本要求 | 检测命令 |
|---|---|---|
| Python | 3.12 | `python --version` |
| pytest | 已安装 | `python -m pytest --version` |
| Node | 22 或更高 | `node --version` |

## 1. 差距基线

现页使用累计字段和累计排序，正式读数可能按已出账门店割裂月内数据。生产只读样本中 11 月共 11,563 张源有效核销券，原始渠道分为直播 3,707、短视频 726、其他 7,130，包含两张旧派生渠道与原字段不一致的券。计费结果需沿用准确费用与冻结账单。

## 2. 分工与边界

费用与券基数由 settlement 发布构建器整理，月榜 API 按查询过滤已发布的分组结果。页面沿用现有身份、门店、筛选和确认入口。财务、发票和历史账单走各自既有规则。

## 3. 执行阶段

### Phase 1：月榜整体验收

| Task | 子开发计划 | 状态 |
|---|---|---|
| T1.1 | [月度分佣发布与读取](sub-delivery-plan-dydata-131-T1.1-commission-ranking-facts.md) | 待验收 |
| T1.2 | [月榜页面与旧链接](sub-delivery-plan-dydata-131-T1.2-commission-ranking-page.md) | 待验收 |
| T1.3 | [十一月上线与对平](sub-delivery-plan-dydata-131-T1.3-production-acceptance.md) | 进行中，待负责人验收 |

## 4. 任务看板

[任务看板](task-kanban-dydata-131.md)

## 5. 发布闸门

本地回归、PostgreSQL 构建、前端治理与构建、生产五模块预热和账期实数分别验证。发布后以同版卡片、全排行和费用明细对平。

## 6. 风险与应对

订单支付月与核销月可能不同。按同一券的实际分佣方向与基数归属，跟踪原字段、保护账单和退款调整。所选月缺证显示该月未就绪。

## 7. AI 执行示例

一张 10 月支付的短视频券在 11 月有效核销，销售门店的 10 月销售基数、核销门店的 11 月核销基数和销售门店的 11 月推广服务费分别入对应读数。

## 8. PRD → 任务反向索引

| PRD | Task | 子开发计划 |
|---|---|---|
| [DYDATA-131](https://linear.app/keith-lim/issue/DYDATA-131) 与全国榜单子 PRD | T1.1 | [月度分佣发布与读取](sub-delivery-plan-dydata-131-T1.1-commission-ranking-facts.md) |
| [DYDATA-131](https://linear.app/keith-lim/issue/DYDATA-131) 与全国榜单子 PRD | T1.2 | [月榜页面与旧链接](sub-delivery-plan-dydata-131-T1.2-commission-ranking-page.md) |
| [DYDATA-131](https://linear.app/keith-lim/issue/DYDATA-131) 与全国榜单子 PRD | T1.3 | [十一月上线与对平](sub-delivery-plan-dydata-131-T1.3-production-acceptance.md) |
