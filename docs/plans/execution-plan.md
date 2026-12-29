# 线索考核与最终核销状态分列（2026-12-29）

[DYDATA-156](https://linear.app/keith-lim/issue/DYDATA-156) / S4。看板和导出并列展示三项比例，邮件及各层级日报同时展示两项线索指标。企微去向按线索核销率（参考）排名。已按[统一口径](../verification/dydata-156-metrics.md)生成四类离线预览，待用户确认后才可上线，本次没有生产变更或消息投递。

# 线索指标与日报口径统一（2026-12-28）

[DYDATA-156](https://linear.app/keith-lim/issue/DYDATA-156) / S4。门店按轮次，管理层按辖区内订单去重。订单核销按销售归属。详见[口径和发布检查](../verification/dydata-156-metrics.md)。腾讯云已部署，全国与各中心销售汇总、跟进覆盖及线索核销核对通过。待业务验收。

# 来客核销及成交报表导出修复（2026-12-27）

[DYDATA-157](https://linear.app/keith-lim/issue/DYDATA-157) 已将固定列下载、有效报表复用和配额告警部署至腾讯云。按用户选择保留来客全部记录。分佣预估须经两份文件和流水校验后才能更新，正式月结保持原规则。详见[发布与数据回读](../verification/20261227-dydata-157-laike-export.md)。

# 企微日报定时发送修复（2026-12-27）

2026-12-27 [DYDATA-155](https://linear.app/keith-lim/issue/DYDATA-155) [定时漏发修复](../verification/20261227-dydata-155-delivery.md)已部署至腾讯云。测试群沿用每天北京时间 09:00 的独立定时器，正式群未开启。日报使用离线浏览器。两张定时图都未尝试投递时才可整体换版，已确认和部分受理的版本保持原有限制。12 月 27 日未补发，下一次真实接收待核对。

# 企微日报中心与大区双图（2026-12-25）

[DYDATA-155](https://linear.app/keith-lim/issue/DYDATA-155) 属于[日报 T0.1](delivery-plans/sub-delivery-plan-dydata-149-T0.1-report.md)。邮件独立上线后，用户确认发布企微双图。已在[腾讯云生成并核验双图](../verification/20261225-dydata-155-release.md)。保留正式群手动开关和原定时配置，未实际发群。见[核对记录](../verification/20261225-dydata-155-wecom.md)。

# 线索日报 01 区域激活明细（2026-12-25）

[DYDATA-154](https://linear.app/keith-lim/issue/DYDATA-154) 属于[日报 T0.1](delivery-plans/sub-delivery-plan-dydata-149-T0.1-report.md) 的邮件展示改进。基于已发布的 Web 模板实现默认收起，保留全国摘要，支持在长表内查看和整体收起。[已更新腾讯云 Web](../verification/20261225-dydata-154-release.md)，待内网复验，未投递。

# 线索日报 02 筛选行高（2026-12-25）

[DYDATA-153](https://linear.app/keith-lim/issue/DYDATA-153) 接入[日报 T0.1](delivery-plans/sub-delivery-plan-dydata-149-T0.1-report.md) 的邮件模板。生产 Web 已发布 `3e5c6e45`，01 原文及 02 数据不变。API、Worker 和数据库保持 12 月 24 日版本。待内网办公客户端复验。见[发布核对](../verification/20261225-dydata-153-release.md)和[执行记录](../devlog/20261225_refactor_log_Keith_Chen.md)。

# 线索日报生产发布（2026-12-23）

[DYDATA-149](https://linear.app/keith-lim/issue/DYDATA-149) 的 [T0.1](delivery-plans/sub-delivery-plan-dydata-149-T0.1-report.md) 已在腾讯云发布，待业务验收。管理员和最高管理员可查看授权范围。线索统一使用精诚养车分区，激活率仍按全部有效门店计算。门店榜和密送只纳入昨日有分配且邮箱核对通过的门店及对应管理人员。企微仅通报组织汇总，当前有 7 家门店缺少组织归属，发送受阻。无真实投递。见[本地验证](../devlog/20261223_clue_daily_report.md)和[上线记录](../verification/20261223-dydata-149-release.md)。

# 当前执行 DYDATA-142 来客月结与每日分佣预估（2026-12-21）

[主计划](delivery-plans/main-delivery-plan-dydata-142.md)、[任务看板](delivery-plans/task-kanban-dydata-142.md)、[子计划](delivery-plans/sub-delivery-plan-dydata-142-T1.1-laike.md)

S4 / T1.1 进行中。按核销月冻结来源，独立复核，逐店对平再发布。门店自行确认。[DYDATA-142](https://linear.app/keith-lim/issue/DYDATA-142)

日常预估按最近一次完整名册，月底按冻结版本。已完成本地月结、同版表格与门店明细联测。依[启用与回读](../api/laike-month-close.md)验证导出、定时任务、真实补跑及授权，部署证据与月末验收分开记录。

# DYDATA-150 商品派单同期对照

- 当前正式计划：[主计划](delivery-plans/main-delivery-plan-dydata-150.md) · [看板](delivery-plans/task-kanban-dydata-150.md) · [子计划](delivery-plans/sub-delivery-plan-dydata-150-T1.1-routing.md)

# 当前执行 DYDATA-125 月结候选与销售身份证据（2026-12-07）

- 当前正式计划：[主计划](delivery-plans/main-delivery-plan-dydata-125.md)、[任务看板](delivery-plans/task-kanban-dydata-125.md)及[子计划](delivery-plans/sub-delivery-plan-dydata-125-T1.2-sale-identity.md)。

S4 / T1.2 已切换生产。首份来客日名册、11 月正式账单和区域号财务补录按现场回执跟踪。[生产发布与核对](../verification/20261207-dydata-125-131-joint-release.md)[DYDATA-125](https://linear.app/keith-lim/issue/DYDATA-125)

# 当前执行 DYDATA-131 全国门店月榜（2026-12-07）

- 当前正式计划：[主计划](delivery-plans/main-delivery-plan-dydata-131.md)、[任务看板](delivery-plans/task-kanban-dydata-131.md)及[子计划](delivery-plans/sub-delivery-plan-dydata-131-T1.3-production-acceptance.md)。

S4 / T1.3 已上线，11 月生产月榜、正式账单和门店确认权限已核对，待负责人验收。[生产发布与核对](../verification/20261207-dydata-125-131-joint-release.md)[DYDATA-131](https://linear.app/keith-lim/issue/DYDATA-131)

# 当前执行 DYDATA-128 SKU 分账资格修复（2026-12-04）

- 当前正式计划：[主计划](delivery-plans/main-delivery-plan-dydata-128.md)、[任务看板](delivery-plans/task-kanban-dydata-128.md)及[子计划](delivery-plans/sub-delivery-plan-dydata-128-T1.1-sku-exclusion.md)。

S4 / T1.1 已部署，业务验收中。核销日无生效费率的券退出分账，同店合格券继续核算。[生产补丁验证](../verification/20261206-dydata-128-sku-release.md) · [DYDATA-128](https://linear.app/keith-lim/issue/DYDATA-128)

# 当前执行 DYDATA-104 十一月单月出账（2026-12-01）

S4 / T3.1。11 月 30 天日采已齐。用户确认使用 12 月 1 日完整来客名单，推广和管理服务费均从 0 元期初按单月计算。证据、待出账门店和发布核验回填 104。[本轮确认](https://linear.app/keith-lim/issue/DYDATA-104#comment-39f58b02-bddd-492a-bf21-9c9e092c37c7)

# 历史执行 DYDATA-104 十月试算与销售归属（2026-11-20）

- 当前正式计划：[十月结算主计划](delivery-plans/main-delivery-plan-dydata-104-followthrough.md)、[任务看板](delivery-plans/task-kanban-dydata-104-followthrough.md)及[生产验收子计划](delivery-plans/sub-delivery-plan-dydata-104-followthrough-T3.1-release-acceptance.md)。

S4 / T3.1。十月销售归属与内部试算已部署生产。对账使用已归档的生产原版、当月冻结的门店关系和复算版本。真实登录页面的两方向试算、中文下载、固定归档业务链接、已确认账单切月刷新及发票详情技术验收已完成，本轮补录验收文档。正式账单沿用门店核对、确认及开票流程，负责人业务验收待确认，逐店材料与待补依据在受控工单跟踪。[真实浏览器证据](https://linear.app/keith-lim/issue/DYDATA-104#comment-f8ee7c84-3a94-4696-9b71-a5863bbf84f9) · [发布验证](../verification/20261120-october-trial-release.md) · [执行与验收](delivery-plans/sub-delivery-plan-dydata-104-followthrough-T3.1-release-acceptance.md)

# 并行执行：DYDATA-115 线索引擎一期（2026-11-19）

- 当前正式计划：[主计划](delivery-plans/main-delivery-plan-dydata-115.md) / [任务看板](delivery-plans/task-kanban-dydata-115.md) / [当前子计划](delivery-plans/sub-delivery-plan-dydata-115-T1.1-engine.md)。

| 字段 | 内容 |
|---|---|
| 当前阶段 | S4 |
| 当前正式计划文件组 | [主计划](delivery-plans/main-delivery-plan-dydata-115.md) / [任务看板](delivery-plans/task-kanban-dydata-115.md) |
| 当前活跃 Phase / Task | Phase 1 / T1.1，进行中 |
| 当前子开发计划 | [完整实施与验收](delivery-plans/sub-delivery-plan-dydata-115-T1.1-engine.md) |
| 当前目标 | 商品级授权/启停/版本与名单、三轮流转、跟进保护期、两看板统一指标/评分及首次有效自店核销日、管理 UI/交互 CLI和存量迁移 |
| 进行中任务 | 已合入并发布生产，待负责人业务试点验收。[生产发布记录](../verification/20261119-clue-engine-release.md) |
| 下一步任务 | 业务负责人确认试点商品和已发布适用名单后，按授权流程验证正式开启 |
| 完成标准摘要 | 以 T1.1 规则边界、并发、存量和指标对账逐项验收；生产交付默认 OFF，名单发布/验收不自动开启 |
| 当前阻塞与前置依赖 | 生产已开启商品数为 0，正式启用等待试点商品、名单版本及负责人授权 |

> 以下保留其他需求原记录，各自范围与未完成状态继续有效；不得将历史“当前”段落视为 DYDATA-115 的验收证据。

---

# 历史执行：DYDATA-104 月结与财务验收（2026-11-18）

S4 / T3.1。十月按原始销售名称与冻结名单逐券复核。财务以实际下载及正式单据的实时状态验收。八、九月逐笔差异和首次确认须按清单核准。[本轮验证记录](../verification/20261118-monthly-finance-acceptance.md)

## 十一月十七日的部署基线

- S4 / T3.1 延续。依据 104 最新确认实施月度分佣、按店出账、补差和结转、晚账核对期。
- 18:03 已部署 PR #80 的 `678429d6`，数据库 `20261117_0068`、备份及八个服务回读通过。月结模式及无人值守确认保持关闭，业务验收继续。[发布记录](../verification/20261117-monthly-settlement-release.md)
- 10 月来源 31/31 天，月末名单冻结 3,112 条。11 月 17 日 14:01 只读核查仍有 523 张券、515 笔订单、115 个订单侧编号缺资格对应，正式账单为零。历史核准及采集登录继续在 104 跟踪。
- 本轮目标环境实施证据与范围见 [T3.1 本轮增量](delivery-plans/sub-delivery-plan-dydata-104-followthrough-T3.1-release-acceptance.md#2026-11-17-月度结算实施与验收)。

# 历史执行：DYDATA-104 五项交付与采集恢复（2026-11-12）

- 当前正式计划：[主计划](delivery-plans/main-delivery-plan-dydata-104-followthrough.md)、[看板](delivery-plans/task-kanban-dydata-104-followthrough.md)及[当前子计划](delivery-plans/sub-delivery-plan-dydata-104-followthrough-T3.1-release-acceptance.md)。
- 当前阶段：S4 / T3.1，进行中。
- 在当前主线上集成 PR73 已确认功能。重新验证商品分类、按账期开票、中文模板、门店基础信息及导入回读，复核报表合同切换和采集浏览器恢复后再发布。
- 10 月日数据完整、榜单可读。月结资格身份、历史归属、首次补确认暂停范围、SKU 与退款来源仍需协作者确认，见 [104 待裁决清单](https://linear.app/keith-lim/issue/DYDATA-104#comment-276d49af-17ec-4576-aafc-e2bda951a732)。
- 以实际 CI、应用切换、生产页面和只读对账分别记录交付结果。下方保留历次现场状态。

---

> **2026-11-04 发布记录（20:18）**：PR74与PR75均已合并部署；实际应用源码1f02204b于20:14完成三服务切换，无迁移。原维护第二次成功，11月1—3日采集及结算发布链路、当日账号与原失败导出均已恢复。固定快照发布修复通过精确完整CI（5,442 passed），五模块当前完整版本及最新尝试均success；抖音榜单、结算、财务产生新版本，核销与线索来源未变而复用。八服务正常，磁盘61.43 GiB可用。商品SKU、退款单位/范围缺证和完整业务截止时间未知仍保留，104继续进行中。详见[当日开发日志](../devlog/20261104_refactor_log_Keith_Chen.md)与[发布记录](../verification/20261104-november-recovery-release.md)。

# 历史执行：DYDATA-104 十一月数据恢复与静态发布（2026-11-04）

- 当前正式计划：[DYDATA-104](delivery-plans/main-delivery-plan-dydata-104-followthrough.md)；[任务看板](delivery-plans/task-kanban-dydata-104-followthrough.md)；[当前子计划](delivery-plans/sub-delivery-plan-dydata-104-followthrough-T3.1-release-acceptance.md)。
- 当前阶段：S4 / T3.1，进行中；沿用用户已授权的恢复、合入和部署范围。
- 当前技术工作：固定快照修复的代码、CI、部署及运行验收已完成；保留商品SKU、退款口径及104其他业务证据缺口，普通来源完整性和金额保护保持。
- 本轮已完成与未完成以顶部实时摘要和发布记录为准；以下保留其他需求与历史交付记录，不将旧状态当作当前验收结果。

# 历史执行：DYDATA-104 十月三十日新增五项

| 字段 | 内容 |
|---|---|
| 当前阶段 | S4 |
| 当前正式计划文件组 | [主计划](delivery-plans/main-delivery-plan-dydata-104-followthrough.md) / [看板](delivery-plans/task-kanban-dydata-104-followthrough.md) |
| 当前活跃 Phase / Task | Phase 2 / T3.1，进行中 |
| 当前子开发计划 | [T3.1](delivery-plans/sub-delivery-plan-dydata-104-followthrough-T3.1-release-acceptance.md) |
| 当前目标 | 分佣分类、逾期自动确认及开票金额、中文模板/示例、门店资料列调整、导入完整更新 |
| 进行中任务 | 五项及浏览器监督已集成；批准数据补费和8/9月仅发布已正式执行并独立回读，仍有补证事项；新应用尚未部署 |
| 下一步任务 | 复验修正后的完整CI及镜像；完成真实页面下载，容量恢复后正式部署，核对待决hold后再补确认 |
| 完成标准摘要 | 五项代码/数据/测试/目标部署/页面下载证据对应，旧未完成及保护项分别保留 |
| 当前阻塞与前置依赖 | 生产容量门禁未满足；历史依据与指定保护账务交协作者补证；新代码CI和部署分别验收，原Ops失败审计保留 |

证据见[本轮台账](../verification/dydata-104-oct30-delivery.md)。原授权数据修复和8/9月仅发布已取得实际回读，逐项统计与剩余补证见104受控回执；新增五项部署及全票业务验收仍未完成。下方其他任务和历次入口保留，不覆写其业务状态。

---

# 历史执行：DYDATA-106 线索明细筛选（2026-10-28）

- 当前阶段：S4 / Phase 1 / T1.1，进行中；用户已明确授权修复、合入main并部署。
- 当前正式计划：[DYDATA-106](delivery-plans/main-delivery-plan-dydata-106.md)；[任务看板](delivery-plans/task-kanban-dydata-106.md)；[当前子计划](delivery-plans/sub-delivery-plan-dydata-106-T1.1-clue-filters.md)。
- 下一步：最新主线127d已于2026-10-28 14:10实际部署，完整CI及独立运行版本核验通过；继续核对累计和单周明细与看板，不以部署代替业务验收。
- 完成标准摘要：保留考核原意，不泄露号码；列表/总数/分页/导出同口径；完整验证和生产证据据实回填，用户验收前不关闭需求。
- 下方保留其他需求历史入口，不覆盖本轮当前任务。

---
# 并行交付记录：DYDATA-104 全范围交付（2026-10-27）

| 字段 | 内容 |
|---|---|
| 当前阶段 | S4 |
| 当前正式计划文件组 | [主计划](delivery-plans/main-delivery-plan-dydata-104-followthrough.md) / [看板](delivery-plans/task-kanban-dydata-104-followthrough.md) |
| 当前活跃 Phase / Task | Phase 2 / T3.1，进行中 |
| 当前子开发计划 | [当前T3.1](delivery-plans/sub-delivery-plan-dydata-104-followthrough-T3.1-release-acceptance.md) |
| 当前目标 | 月末资格与版本、阜阳8券窄更正及票据、长期SKU自动链路、四类财务导入/全部导出、全票生产验收 |
| 进行中任务 | 最新主线127d已于14:10部署，完整CI5389通过及实际运行读回通过；精诚分类、阜阳8券已修复；373券、两月发布恢复及最终金额/下载仍待独立应用与验收 |
| 下一步任务 | 重新预演并应用373券固定八批，独立前后回读，再完成8/9月仅发布恢复及T3.1 A–E真实下载验收 |
| 完成标准摘要 | 全部有效条款有需求→改动/数据→测试→部署版本→生产证据→风险对应；保护账务与未来月末待发生项明确列出 |
| 当前阻塞与前置依赖 | 性能及运行修复已上线；373券尚未应用，真实票据/保护账务决定与其他补证交协作者处理。用户本次批准进程内12%且保留10GiB/150%完成发布；长期容量继续治理 |

## 1. 当前阶段

- S4 / DYDATA-104 T3.1，进行中；正式计划、看板、当前子计划一致。主线程Codex为唯一集成负责人，隔离worker仅负责限定写集，Keith审核必要业务决定与最终结果。

## 2. 当前目标

- 按104最新明确确认承接全票有效范围至生产验收；具体规则、当前矩阵和五个责任子集只在T3.1维护，本驾驶舱保留摘要。旧权限、管理员发布、线索批量门店筛选与运行可靠性同样需目标版本实证。

## 3. 进行中任务

- 2026-10-28 14:10增量：127d生产发布及源码/实际镜像/完整0066/8服务核验通过；实际页面读取手机号精准查询。首次预热因合法线索跟进更新来源而拒绝，复用有效备份与迁移从原warm尾段成功续接。完整记录见[发布证据](../verification/dydata-104-oct27-delivery.md#2026-10-28-最新主线127d生产发布)，下方旧状态按日期保留。

- 2026-10-28续作：344ba4cc实际部署和独立核验通过；精诚范围10条现均正确（实际1条变化），阜阳8券正式产生12条非零调整、7个账单新版本，两费各增加12.90元。373券首批未留下费用、历史或审计；数据库证明全历史看板行摘要触发5秒超时，正在用保留全部目标外保护的有界校验替换该扫描，预算不放宽。发布进程已恢复且5类现有结果可读。下方此前“未上线/未应用”为历史状态。
- 本次新增商品失败诊断保存与现有管理员详情白名单返回、CLI无git环境报告路径检查已集成；Root定向90项通过/0跳过，含真实PG。CI增加11项商品诊断PG必执行检查；新版本尚未提交/部署。无法还原的旧任务请求身份与其他待补来源已集中回填Linear评论，暂停22及未批准受保护金额继续排除。
- 09:34增量：漏费保护保留全部关系锁和核心账务摘要，大型派生关系改用事务写入计数及结构身份；预算保持SQL5秒/事务30秒。最终源码真实PG50券/50万派生行成功，apply5.906秒；最终回读相关24项分22+2通过，前版整套125项和原夹具失败记录分别保留。Root集成240项/0跳过及Web构建通过，见[专项证明](../verification/dydata-104-missing-fee-write-proof.md)。两发布流程显式执行完整新PG文件及关键收据，不以普通全仓跳过代替。生产373仍未写入；四个旧候选镜像及dangling缓存按精确计划清理后空闲17.849GB，仍不足15%门槛；原运行/回滚镜像和7份数据库备份保留。
- 2026-10-28补充：来源日任务与父任务自然成功，未取消、恢复或重置。PR69候选405c6efd完整CI实际5,267通过、1失败、434跳过；唯一失败发生在榜单首次加载时等待分页元素，相关接口均200。测试已改为先等待真实榜单响应并核验24条，再保留原分页、搜索和下钻断言；本地完整月度页面组9项通过，最终CI仍待新候选验证。生产应用仍为旧版本，本轮批准数据尚未应用。
- 2026-10-28：PR67集成与PR68测试时序修正均已合并；精确PR68 CI为5,204通过/423跳过，真实PG148、Chromium28及镜像兼容3均零跳过/失败。生产仅完成备份与0066迁移，尚未切换新版或执行本轮批准的数据修复，不以CI代替上线验收。
- 上线核查发现普通verify把上下文POI用于OR选券，扩大到该POI历史核销及意向订单券，不同impact页重复计算。已记录到104当前报告，沿用T3.1运行可靠性范围修复：普通事件保留准确旧新券/核销身份及发布维度，真正门店映射变更保留历史依赖；未知身份明确诊断，不扩全店兜底。详见[核查与验证](../verification/dydata-104-oct28-verify-impact.md)。
- 正常登录后的管理控制POST另出现Origin拒绝，候选已按服务器明确配置的公共HTTPS地址修复守卫，保留原鉴权与跨站控制；专项70项、主线程独立关键11项通过，仍待目标完整CI及上线验收。详见[控制入口记录](../verification/dydata-104-oct28-control-origin.md)。
- PR63/65各自CI passed，现已本地集成及合入PR64；不等于新增月末资格、新集成、数据应用或生产已通过。[证据台账](../verification/dydata-104-oct27-delivery.md)分别记录实现、数据、CI、部署与验收。
- 按T3.1 A–E推进；当前120候选/8未通过与历史费用对账分开，阜阳8券属于原106的9月交易，不在后22券。

## 4. 下一步任务

- 完成首次补费校验性能修复的真实PG反例及代表规模验证，集成最终回归与CI；生产容量不足先审阅精确候选，不删除业务事实或放宽备份门槛。
- 新版部署后重新预演373券八批及8/9月仅发布恢复，逐批核验实际写入；阜阳更正已完成不重复应用。真实票据等待来源，其他页面和下载继续独立验收；月底资格仍以真实月底完整采集验证。

## 5. 完成标准

- 以T3.1完成标准与发布闸门逐项验收，不以代码提交、页面能开、旧CI或指定券组修复代替全票交付。
- 不伪称10月27日是10月末；未来实际月末证据单列待发生。核心项未解决、目标版本未验或业务未接受时不关闭104。

## 6. 前置依赖

- 【用户确认，2026-10-27本轮追加】月末最后一次成功且完整采集作为当月冻结依据，保留实际采集时间；月底失败或不完整暂停月结。该规则已确认，不列待决，不用10月27日当前资料代替月末事实。

- 来源/实收/账号桥、受保护账单及票据事实、权限、资源/备份、最终集成CI与目标生产版本均需可核验；写入状态测试先隔离，生产只读验收与正式批准历史更正分别记录。

## 7. 待确认项

- 仅保护账务3.59元、488.88元、134.40元及后22券需先提交逐笔依据、方案与影响，再集中形成必要业务决定；后22券补录继续暂停。已确认月末规则、阜阳8券窄更正和SKU合同不重复提问。

---

## 8. 历史驾驶舱记录（2026-10-26及以前）

> 以下内容保留当时状态；历史“当前”字样不表示本轮有效入口，不恢复旧授权或自动结转验收。

> 2026-10-26 最新：用户授权完成 D1–D7 核查、修复通用缺陷并统一交接 Linear。当前 S4 / T3.1 保持进行中；本轮基于 6ac6e440，集成负责人为当前 Codex。归属诊断、精确职人 UID 与历史区间兜底、月结阻断计数修复已实现，真实来源只读核查及回放成果见 [验证记录](../verification/dydata-104-data-rootcause-oct26.md)。商品类型与上月默认另见 [PR63](https://github.com/jojiuchen-blip/dy-data/pull/63)。生产未部署、未补录暂停券组、未改确认账务；历史日期/编号桥及账单更正仍分别验收。下方旧状态按日期保留。

# 当前执行：DYDATA-104 商品类型与默认账期（2026-10-26）

| 字段 | 内容 |
|---|---|
| 当前阶段 | S4 |
| 正式计划 | [主计划](delivery-plans/main-delivery-plan-dydata-104-followthrough.md) / [看板](delivery-plans/task-kanban-dydata-104-followthrough.md) |
| 当前活跃 Phase / Task | T3.1，进行中 |
| 当前子开发计划 | [当前增量](delivery-plans/sub-delivery-plan-dydata-104-followthrough-T3.1-release-acceptance.md) |
| 当前目标 | 真实商品类型配置/筛选、精诚养车分类转换、订单分佣默认上海上一完整自然月 |
| 进行中任务 | 三项功能已集成；真实PG、接口与浏览器专项通过；完整pytest及最终CI收口 |
| 下一步任务 | 完整回归、PR及CI证据回填；发布和生产目录转换按运维步骤另记实际结果 |
| 完成标准摘要 | 两真实类型及全部、跨scope、旧链接缓存、跨年月份、权限与同版导出通过；独立打榜及历史账务事实保持 |
| 当前阻塞与前置依赖 | [验证证据](../verification/dydata-104-product-types.md)持续回填；尚未生产发布/转换；数据核查由协作者处理，不恢复暂停的账务写入 |

【用户确认】本轮授权已存在于对话及104；不重复征求开工。以下历史入口保留，不作为本次恢复旧操作的授权。

---

# 历史执行：DYDATA-104 10月23日新增范围

- 用户已批准开始；继续S4/T3.1，当前Codex负责集成，基于ca61eff。
- 当前正式计划：[dydata-104-followthrough](delivery-plans/main-delivery-plan-dydata-104-followthrough.md)；[当前子计划](delivery-plans/sub-delivery-plan-dydata-104-followthrough-T3.1-release-acceptance.md)。
- 当前动作：恢复入口、月榜/发票、商品查询、规则补丁及历史下架资格已集成，专项通过；[草稿PR62](https://github.com/jojiuchen-blip/dy-data/pull/62)提交 `8fd1564` 的[完整CI](https://github.com/jojiuchen-blip/dy-data/actions/runs/39904404108)已通过，未部署。补算前差异见[验证记录](../verification/dydata-104-oct23.md)。
- 生产修复：用户明确要求“那你把数据修复吧”。6个缺失SKU已由官方响应补档，新增14条缺失费率，附件23个规格的档案/费率齐全；895张账单、12条确认及发票明细指纹未变。106笔历史归属已完成精确来源核验，正实现独立历史裁决并准备发布补算。16条附件门店映射已找到精确UID链；81条异店相同UID链支持现系统归属；39条附件外费用已解释，不删除。历史下架按原需求有效规则和交易条件处理，不按附件金额改写原始实收。
- 【用户确认，2026-10-23】用户查看完整21行对应表后回复“21个账号归属应该没问题”，认可该表所列账期的候选业务归属（覆盖106笔阻断订单）。不再重复索要附件已有UID/销售POI或重复确认这21组归属；原始ID命名空间、现有认证/解绑记录、绑定有效时间及受控修复预演由执行者继续核验。本项不代表生产绑定或补算已完成，不扩大到81/39等其他差异。记录见[Linear评论](https://linear.app/keith-lim/issue/DYDATA-104#comment-15dcf478)。
- 保留历史确认/开票/锁账、权限及恢复预算；未实际确认账单、登记发票或付款。新增范围未完成。

# 当前执行：DYDATA-105 管理员统一、按钮验收与批量门店筛选（2026-10-22）

| 字段 | 内容 |
|---|---|
| 当前目标 | 按已确认方案统一管理员及账号新增/变更边界，修复导出响应头，支持批量账户/POI筛选并实测全部目标按钮 |
| 当前阶段 | S4；当前需求 DYDATA-105 In Review，Keith 负责，主 Codex 统一集成 |
| 当前正式计划 | [DYDATA-105 主计划](delivery-plans/main-delivery-plan-dydata-105.md) |
| 当前任务看板 | [DYDATA-105 看板](delivery-plans/task-kanban-dydata-105.md) |
| 当前活跃 Phase / Task | Phase 1 / T1.1，进行中 |
| 当前子开发计划 | [T1.1 全按钮、权限与文件结果验收](delivery-plans/sub-delivery-plan-dydata-105-T1.1-acceptance.md) |
| 下一步任务 | 审核草稿PR与最终CI；生产发布和业务接受单独承接 |
| 完成标准摘要 | 角色/范围/会话与账号边界回归，实际下载与真实代理验证，ID精确授权匹配和列表/总数/导出一致；完整pytest/Web build和未测项据实记录 |
| 当前阻塞与前置依赖 | 本地完整扫描后的34项失败已由69项复验闭环；真实PG/代理/浏览器通过；最终CI、发布与业务接受待完成 |
| 当前验证证据 | [集成验证](../verification/dydata-105-verification.md)、[按钮台账](../verification/dydata-105-buttons.md)、[开发日志](../devlog/20261022_refactor_log_Keith_Chen.md) |

【用户确认】“管理员可以有账号新增、变更权限，但不能删除；其他可以一致”。全国管理员可管理全部角色；受限管理员只管理自身范围内门店账号，不能管理管理员或扩大门店范围；全页面入口不授予全局写权限。全局SKU、角色默认、同步和全局重算仅全国管理员可写。批量筛选与名称选择合并，同批OR、其他条件AND。该范围沿用已经审阅的会话方案，不追加新业务决定。

本轮使用基于 `d4f8c5d4377b18acfff4bfc07d6912c6a4886a45` 的独立工作树，原工作区未提交修改保留。只读生产日志已确认导出 502 为过大响应头，候选修复已通过4项真实代理回归。T0.1于2026-10-22完成；管理员、财务与线索浏览器、真实PG及Nginx已验证，Web构建成功；完整扫描4167通过/34失败/295跳过，全部失败随后69项复验通过，T1.1转审核与交付收尾。以下各段均是其他需求的历史执行入口，不覆盖本节当前状态。

---

# 当前执行：DYDATA-104 自然月、九月恢复与静态发布验收（2026-10-20）

- 2026-10-21 12:49 最新：九月月榜/单店分账误用八月累计门禁的缺陷已修复；PR59 合并版本 `f66cdd5d` 于12:47上线，仅更新API/web。精确提交完整CI 4098通过/284跳过，真实PG静态发布61通过/4跳过；生产九月452店/452账单、两费各10,032.68元，九月→单店→八月保护→九月恢复实测通过。API峰值179.6MiB/768MiB，0重启/0 OOM；验收收据 `dydata104-monthly-browser-acceptance-20261021.json`。当前页面缺陷已解决，T3.1和104继续承接整体用户业务验收，八月不恢复。下方“尚未修复”等为历史记录。
- 用户已确认先合并 #50/#51，再在统一 main 执行 104；不新增 Linear，原工作区未提交改动保留。
- 当前阶段 S4，Linear DYDATA-104 为 In Progress，当前 Task T3.1：[生产业务验收](delivery-plans/sub-delivery-plan-dydata-104-followthrough-T3.1-release-acceptance.md) 进行中；T2.1 九月恢复及金额核验已技术完成，转待验收。
- 2026-10-21 用户恢复九月处理授权、排除八月缺日。固定 v2 全链成功，九月30/30；正常自动月结生成452张待确认账单，两费各10,032.68元，逐层金额差异0、保护指纹不变。月结自动复核0新增、452张 unchanged；实际财务页面和导出来源一致。八月缺日及累计门禁保留。详见[恢复核验记录](../ops/dydata-104-september-recovery-20261021.md)。当前会话为唯一显式恢复执行者。
- 2026-10-21 11:58 用户截图复核：全国门店九月月榜仍不可用，页面同时请求累计指标，八月30/31触发整页保护；九月仍30/30且金额有效。T3.1保留该页面验收缺陷，本轮只读定位，尚未修复；不能把补数/月结成功称为九月所有页面完成。
- 正式计划：[主计划](delivery-plans/main-delivery-plan-dydata-104-followthrough.md)、[看板](delivery-plans/task-kanban-dydata-104-followthrough.md)。
- 代码基线 `05a7e2455d3883d0587b3dcf8bd8f014cd7b579f`，两项 PR 已合并；#51 最终 CI 3,855 通过 / 248 跳过，PG、Web 与镜像通过。合并未部署。
- 门店账期默认值、SKU 下载反馈与月结维护按子计划并行独立推进；生产恢复先核验资源、有限重试预算及保护事实，未知退款契约不猜测。
- 当前证据与风险：[开发日志](../devlog/20261020_dydata-104-followthrough.md)。未完成来源、首版、部署及用户业务验收前，不关闭需求。
- 2026-10-20 用户确认账号、渠道范围从生效月持续适用，直到明确变更或停用；历史已确认账单不追溯。按账号、渠道独立追加月份版本，不复制每月规则；未配置和显式停用必须区分。
- 2026-10-20 用户要求历史任务“实在恢复不了不要纠结”：T2.1 暂缓。下一步补齐静态财务账期未完成状态及读取/导出保护、验证最终 CI 后按既有五模块首版门禁部署；未恢复九月不得显示正常零金额，也不得生成待确认账单。部署完成与 104 全量业务验收分别记录。
- 2026-10-20 15:40：PR54已合并；新备份及0063迁移完成，但首个静态版本构建期间来源变化，API未切换。原worker和配置已恢复、服务健康。T3.1继续修复批次核销查询的发布阻断，来源/完整性门禁保持，重新验证后发布。
- 2026-10-20 16:41：PR55已合并，精确提交完整CI为4079 passed / 274 skipped，PG、前端和四镜像通过；核销批次优化与构建后缓存清理开关已入main。生产仍保留旧版，恢复采集后新启动的7/24历史任务已提交53页但退款及后处理未完成，必须保留真实重试与首版门禁。实际磁盘可用18.72GiB（15.86%），服务健康；T3.1等待完整业务基线后继续发布，104不关闭。
- 2026-10-20 用户明确搁置7/24补采并要求继续发布。17:55在正常停止采集进程后，通过有审计、固定任务范围的SSH维护取消该日期任务的后续重试；保留全部事实、53页检查点及原错误，复核历史摘要一致，不将其标记成功。正式账期保护和来源指纹检查保持；按当前已知数据构建静态首版，来源完整时间显示未知。服务器源码已快进至`4e5626df`，实际切换和页面验收待部署结果。
- 2026-10-20 18:22：新版镜像及2.05GB部署前备份完成，迁移/异常门禁通过；榜单预热因240秒上限停止，旧API继续服务。生产EXPLAIN定位每500轮次重复全来源SKU成员哈希扫描，继续在隔离工作树做最小批次查询修复、专项和最终CI；不重复备份、不放宽来源门禁。历史采集进程维持正常退出，等待本轮发布完成后恢复。
- 2026-10-20 20:14：PR56已合并，五模块首版生产构建成功；API切换暴露镜像漏打包ops_agent，已恢复旧服务和采集、保留静态版本。PR57补入依赖及CI真实镜像启动检查，生产隔离候选启动也通过，等待最终完整CI后继续切换。磁盘约23.8GiB，来源完整时间未知及未完成账期保护保持，104不关闭。
- 2026-10-20 21:09：PR57完整CI及服务切换成功，但真实榜单页面因Decimal序列化成字符串而白屏，已只恢复原API/web并对齐pins，其余新后台服务健康运行。PR58仅修读取数值类型，五模块真实PG HTTP回归、完整本地页面及榜单Excel验证通过，生产候选数值探针通过。等待PR58最终CI后只更新API/web，复用现有五个成功静态版本，不重复迁移/物化或停止采集；上线后仍需真实页面、筛选、导出和磁盘验收。
- 2026-10-20 21:38最新状态：PR58最终CI全部成功，5da13df1已于21:26部署并完成正式页面验收；榜单刷新1.897秒、筛选0.727秒，核销月份0.607秒、线索状态0.335秒，三个榜单Excel表各1596条且版本一致。8服务正常、无OOM，API峰值197.1MiB/768MiB，磁盘23.25GiB/19.701%；422及异常为0，503均为未完成账期的明确保护。部署完成，T3.1只保留业务验收，T2.1暂缓及104不关闭；来源完整时间未知，未复活7/24任务。核销全年HTTP1.096秒，尚不承诺所有组合秒内。
- 2026-10-20 21:54关联需求收口：按用户授权，DYDATA-97原始实收/费用导出修复从In Review关闭为Done；扩大后的完整生产导出按钮、权限与金额验收明确由104 E/AC8继续承接。102九月补账暂缓、103真实完整月结闭环待验收、104业务遗留均保持In Progress，四票已追加可追溯评论；详见[记录与评论链接](../devlog/20261020_refactor_log_Keith_Chen.md)。本次仅整理需求与文档，未修改生产。

---
# 当前增量：统一静态看板（2026-10-19，独立工作树）

- 用户已确认开发、无需 Linear，并要求先对齐代码基线；原工作区未提交改动已备份且保留，当前分支基于实际已部署的 `fe02e2a8`。
- 当前正式计划：[统一静态看板](delivery-plans/main-delivery-plan-unified-dashboard-publications.md)；T0.1 已完成，当前 S4 / [T1.1 验收](delivery-plans/sub-delivery-plan-unified-dashboard-publications-T1.1-acceptance.md) 进行中。
- 五模块发布、固定版本 API/导出、前端时间展示、迁移和部署预热已集成；35 项浏览器及真实 PostgreSQL 定向验证通过，继续冻结代码全仓与最终规模验收。生产来源 retry_wait 和构建峰值容量缺口仍须在发布前闭合。
- 2026-10-20 用户继续授权按推荐方案处理退款解析与旧任务；已无冲突合入最新 main，保留原工作区修改。此前磁盘清理已执行，静态新版尚未部署；本次修复先完成只读核对及安全重放门禁，既有财务结果的重复扣减风险不得靠直接补事件绕过。PR #50 依赖保持独立。证据见 [开发日志](../devlog/20261019_unified_dashboard_publications.md)及[退款恢复契约](../api/refund-evidence-recovery.md)。

# 2026-10-16 继续执行：DYDATA-102/103

- 当前 S4 / T0.1，保持 In Progress。生产仍为 `b81c71b`；`5effd6e`完整CI唯一失败为1000分区读取查询次数超预算，部署在Verify阶段取消，未生产切换。
- 九月原始/物化核销数据非空，但费用和账单为0；只读核验发现范围规则仅配置八月。用户已明确确认九月账号与渠道范围沿用八月；费率和历史金额不变。先解除深度64阻断，再调用现有规则服务及受控重建，不直接写费用结果。
- DSH 在无Git隔离副本执行，Codex 审查与复测。新补丁冻结副本367项扩大回归通过、4项PG跳过；返修后14项定向测试通过，覆盖第四次压缩、深层篡改拒绝及105分区查询不逐条增长。会话调用顺序已整理并澄清正常路径缓存命中。已接入经哈希核对的5份补丁，尚待完整CI/PG；自动维护接线仍未实现。
- API 诊断 OOM 后已验证服务 healthy 与公开入口 HTTP200；后续诊断移至 worker。详细证据与剩余事项见[当前日志](../devlog/20261015_dydata-102-compaction-recovery.md)。
- 当前增量：单JOIN查询修复已独立复测116项；实际来源存在合法退款负金额，已独立复现首次压缩后读取误拒绝。DSH补充金额有符号、计数非负和非整数拒绝回归，控制者正在冻结副本复验。运维脚本须补真实PG原子提交/回滚验收；未经此验收不写生产。
- 本节为最新状态，下方历史执行记录不代表当前部署完成。

# 当前执行：DYDATA-102 2026-09 账期生成与对账修复（2026-10-08）

- 当前阶段：S4，用户已审阅通过，T0.1 进行中；已补成功结算后的幂等发布排队，并修复并列时间戳下自动发布任务抢占管理重建槽位的问题，尚未写生产账单。
- Linear：[DYDATA-102](https://linear.app/keith-lim/issue/DYDATA-102/核查并修复推广服务费账期总览与订单明细不一致)，In Progress。
- 正式计划：[主计划](delivery-plans/main-delivery-plan-dydata-102-september.md)、[T0.1](delivery-plans/sub-delivery-plan-dydata-102-september-T0.1-september-billing.md)。
- 目标：在 2026-10 形成按有效核销月归属的 2026-09 推广服务费待确认账单，并使来源、总览、明细和导出一致；不伪造金额、不覆盖已保护事实。
- 现状：常规同步此前只重算佣金，未排队调用发布待确认账单的结算重建流程；现已补幂等排队。生产 2026-09 总览仍为 ¥0 且无账单记录，但有效核销来源行数与金额、发布影响范围仍须核验。DSH 本地服务连接拒绝，用户要求继续后由 Codex 隔离开发、如实复核，未声称 DSH 执行。
- 验证：计划/环境/全局文件门禁通过；原账单与 worker 相关套件 192 通过、10 跳过，费用重建 115 通过；本次复核的采集管线、结算重建、账单发布锁保护 167 通过（含时间戳并列优先级与失败不排队回归），结算生成 API、门店账单 API、佣金基数、费用管理与账单生成 301 通过、2 跳过。当前无生产只读连接，2026-09 来源证据未完成。全仓 pytest 在慢速迁移初始化段约 7% 中止，不记为通过。无生产写入、部署或推送。

---

# 当前增量：磁盘管理与榜单生命周期（2026-10-09，本工作树）

- 用户已明确授权清理、开发和通用规则落地，并明确无需 Linear。
- 当前正式计划：[disk-ranking-retention](delivery-plans/main-delivery-plan-disk-ranking-retention.md)；当前 Task T0.1，已完成开发，正在整合发布。
- 原仓库其他协作者的未提交线索修复不属于本任务，不覆盖其执行上下文。
- 已完成：15 份普通旧备份及 1,090 个重复榜单清理，末次磁盘 98%→80%；变化检测、静态导出、两版保留、显式归档和通用备份规则已开发验证。详见 [验收记录](../devlog/20261009_disk_ranking_retention.md)。
- 完成标准：对应测试/迁移/构建通过，线上清理有证据，未发布的应用逻辑明确标注未上线。

# 已有增量：打榜跟进辅助指标与历史门店名称（2026-10-09）

- 用户明确授权跳过 Linear，直接推送并合并 Git；沿用 [T0.1](delivery-plans/sub-delivery-plan-clue-terminal-followup-T0.1.md) 的增量验收。
- 跟进率与 24 小时指标共享终态规则，取消时限；跟进动作率保留原人工记录口径。三者分母独立，页面和导出正常展示，附可交互口径说明。
- 两店历史名称纠正迁移 `20261008_0061` 已实现，保留审计及条件回滚。详见 [修正说明](../devlog/20261008_historical_store_name_correction.md)。
- 已经 [PR #45](https://github.com/jojiuchen-blip/dy-data/pull/45) 合并 main，业务版本 `ddb3bab8`；合并前与主分支 CI 均通过，云端完整回归 3372 通过、178 跳过。本地真实后端桌面/移动联调、组件契约、构建及独立审查通过。用户已授权服务器部署，[腾讯恢复发布](https://github.com/jojiuchen-blip/dy-data/actions/runs/37873921163) 已成功，备份、0061 迁移、服务健康及历史看板回读通过。见 [增量日志](../devlog/20261009_refactor_log_Your_Name.md)。

# 当前发布：线索终态与24小时规则（2026-10-08）

- 当前正式计划：[线索终态与跟进规则](delivery-plans/main-delivery-plan-clue-terminal-followup.md)。
- 当前 Task：T0.1，进行中（开发、合并、推送及部署验收完成；全量历史状态回填尚未执行）。
- 418e5402已于2026-10-08 12:57上线；全仓3332通过/178跳过、PostgreSQL线索并发13通过。三个反馈订单定向修复且历史跟进保留；剩余全量回填须先有界预演。详见[发布验收](../devlog/20261008_clue_terminal_followup.md)。

# 当前增量：线索终态与24小时跟进规则（2026-10-08）

- 用户要求两项一起开发完成；沿用跳过 Linear 授权。
- 当前阶段 S4；[主计划](delivery-plans/main-delivery-plan-clue-terminal-followup.md)、[T0.1](delivery-plans/sub-delivery-plan-clue-terminal-followup-T0.1.md)。
- 已实现终态独立刷新、跟进/分配入口保护、默认预演的历史修复工具，以及排行榜/门店评分共享的分配起算规则；T0.1 开发完成。最终专项254通过，全量3313通过/178跳过/2失败，失败修正后复验2通过；构建通过。[验收记录](../devlog/20261008_clue_terminal_followup.md)。
- 开发阶段仅测试；实际发布和三个订单定向修复已完成，见上方发布状态。全量历史回填未执行，新版排行榜/评分快照使用独立版本号。

# 当前增量：DYDATA-101 激活前指南提醒（2026-09-29）

- 用户已验收并授权发布；[主计划](delivery-plans/main-delivery-plan-activation-guide-reminder.md)，T0.1已完成。
- 已提交、推送并部署4662d6b2；公网手机/桌面弹窗、免登录指南及4页PDF验收通过。证据：[日志](../devlog/20260929_activation_guide_reminder.md)。
- DYDATA-100已独立部署8073c7ef，生产健康；本增量不在该发布中。

# 当前增量：只读券查询复用订单集合（2026-09-28）

用户先授权本地最小代码优化与测试，随后授权公开推送、草稿PR及隔离CI。见 [PDCA事件计划](delivery-plans/main-delivery-plan-pdca-events.md)。当前组合99通过、9个PG跳过；真实PG、实际有界性能及全仓CI未验，不宣称生产已修复。不修改原PDCA目录，不合并/部署/迁移/加索引/回填/扩大超时。

# 当前增量：PDCA 质量问题范围与查询修正（2026-09-28）

- 延续已获授权的独立只读 API 与客户端联调；Linear 豁免继续有效，用户已确认仅 API 发布。
- PR42 已合并并发布；认证实读暴露批次质量问题超出上限及主键扫描超时。本增量保留旧广范围，增加客户端显式 cohort 范围与完整性限制，不修改业务表、采集或指标。
- 当前：新增回归及查询修正，待审查、CI、API-only 候选验证和真实两日差异审计。详见[接口约束](../api/pdca-event-snapshot.md)及[开发日志](../devlog/20260928_refactor_log_Your_Name.md)。

# 当前执行：PDCA只读事件契约（2026-09-28）

- 当前阶段：S4，本任务独立隔离开发；用户本次明确免建票。
- 当前正式计划：[PDCA事件契约](delivery-plans/main-delivery-plan-pdca-events.md)。
- 当前 Task：T0.1，进行中；[子计划](delivery-plans/sub-delivery-plan-pdca-events-T0.1-contract.md)。
- 完成标准：独立只读投影、实际冻结分页、未知和失败语义、合成边界测试与客户端契约交接。
- 进度：本地专项88通过/6跳过；PostgreSQL隔离CI94通过/0跳过；全仓2905通过/517跳过，缺依赖的12项在补齐后连同相邻用例复跑19通过；Web build通过。[草稿PR #42](https://github.com/jojiuchen-blip/dy-data/pull/42)常规CI运行中；[契约与缺口](../api/pdca-event-snapshot.md)、[开发日志](../devlog/20260928_refactor_log_Your_Name.md)。
- 边界：不改采集/指标/业务数据、不回填/迁移/自动部署；原PDCA代码目录只读。
- 下一步：代码交付待审核；发布与真实API差异核查另行安排。保持publishable=false，不将源未知伪装为已证实缺失。

# 当前执行：商品范围与组织筛选（2026-09-24，其他任务历史入口）

- 当前阶段：S4。
- 当前正式计划：[商品范围与组织筛选](delivery-plans/main-delivery-plan-clue-product-scope.md)。
- 当前 Task：T0.1，进行中。
- 用户已授权实施、跳过Linear、同步主分支与服务器部署。
- 进度：四项业务变更已实现，独立审查两项重要问题已修复；专项测试、构建、治理与本地真实后端页面/Excel验收通过。全量测试与发布待完成。
- 证据：[开发日志](../devlog/20260924_clue_product_scope.md)。

# 当前执行：DYDATA-97 费用明细导出恢复与佣金按接口订单实收计算（2026-09-23）

- 当前阶段：S4。
- 当前正式计划文件组：[主计划](delivery-plans/main-delivery-plan-dydata-97-fee-fixes.md)、[任务看板](delivery-plans/task-kanban-dydata-97-fee-fixes.md)。
- 当前子开发计划：[T1.1 导出恢复与实收基数](delivery-plans/sub-delivery-plan-dydata-97-fee-fixes-T1.1-receipt-amount.md)。
- 当前 Task：T1.1，进行中；owner 为 dsh执行 / Codex技术验收 / 用户业务验收。
- 范围：订单分佣页与财务各页全部导出/下载模板/下载错误行按钮逐项检查（主范围 14 个 + 相关页面 11 个，共 25 个）；三类导出端点（`/admin/finance/invoices/export`、`/admin/finance/order-details/export`、`/order-fee-details/export`）先复现再最小修复；佣金与费用基数优先取接口订单/券明确 `receipt_amount`，保留 0 与缺失语义，实付字段原含义保留，legacy 佣金链分离基数；确定缺陷最小修复后按用户授权部署（由 Codex 执行验收与部署）。
- 边界：无数据库迁移；用户已授权修复后部署（Codex 执行）；不自动重算历史锁账与生产账单，已锁账快照只读不修改；不以增加列或按钮代替导出故障复现。
- 验证（2026-09-23 更新：绿测已通过，CI/部署未执行）：最终全量 `python -m pytest --tb=short -q` 为 3160 通过 / 169 跳过 / 1 失败（4444.29 秒），不得写全绿；169 跳过为专用 PostgreSQL 条件未配置（并发/恢复/发布数据库等），不计入通过；唯一失败为 `tests/test_legacy_projection_bootstrap.py::test_r2c2_external_writer_lock_is_transient_and_retryable` 的写锁时序敏感超时（当前分支 lock-fixed-1 失败 / lock-fixed-2 通过 15.76 秒；未修改 d36d991 基线 lock-baseline-1 通过 16.30 秒 / lock-baseline-2 失败 22.61 秒；同目录临时还原 HEAD 的 `settlement.py` 通过 16.62 秒并已 `finally` 恢复且字节一致），不改阈值、不修无关写锁模块。第二轮 199 通过 / 2 失败已返修（A-B-A 改走实收字段、双券第二券补实收、非 list 回退漏洞）。定向 `tests/test_receipt_commission_basis.py` + `tests/test_data_settlement_incremental.py` 99 通过（60.54 秒）；导出 API 20 通过 / 103 deselected；管理费 history 浏览器新代码通过、旧代码失败复现后恢复；既有 4 项导出浏览器用例通过；Web build 通过（22.98 秒）；`git diff --check`、治理锁、全局 0 errors / 0 warnings、路由 S4、计划结构一致性通过；索引 33 个已存在断链保持。新增批量查询回归：1001 券触及 SQLite 999 变量上限，旧实现红测 **1 failed / 54 deselected（5.92 秒）**（`logs/dydata97/receipt-batch-red.txt`，`too many SQL variables`）；dsh 已在 `apps/worker/settlement.py::_receipt_amounts_for_details` 按 `RECEIPT_COUPON_BATCH_SIZE = 500` 分批查询并保留整单归属计数，Codex 绿测 `logs/dydata97/receipt-batch-green.txt` 已完成：实收、结算、增量定向 **215 passed（135.06 秒，2026-09-24）**。佣金按实收（0/缺失/损坏/多券/退款/锁账/legacy 月度基数）与管理费导出 `includeHistory` 修复已实现；用户报告的整体导不出尚未复现，已再次请求页面与错误信息，不得声称两类导出全面恢复。2026-09-23 追加只读逐按钮全链路审计并落盘 `logs/dydata97/all-export-audit.md`（25 个按钮；确定缺陷 D1 管理费 includeHistory 已修复、D2 CORS 未 expose_headers、D3 账单异议导出反馈被详情抽屉吞掉、D4 错误行下载无异常处理；高置信候选 C1 同步 revokeObjectURL、C2 100000 行上限 413、C3 榜单导出 300s 超时），不改业务代码、不重跑全量 pytest；逐按钮真实浏览器+真实本地 API 矩阵（V1-V11）与候选定性待 Codex 执行。2026-09-23 追加：`logs/dydata97/all-export-red.txt` 真实本地 FastAPI+SQLite+真实 Vite+真实 Chromium 红测 30 项 = 15 通过 / 15 失败（无 fixture 失败），15 项失败全部为审计已定性的 D2（11：6 文件名 + 5 EMPTY 提示）、D3（2）、D4（2）；**该红测为本地隔离链路，不是生产复现**，生产同源下 D2 不显现。15 项通过对应 14 类按钮成功内容（模板表头、CSV 行数与列表 total 一致、`utf-8-sig` 可解码、门店越权与权限矩阵 403、D1 历史行集一致）已验；15 项失败对应缺陷待修复后验收。已按最小修复改 4 个生产文件（`main.py` CORS `expose_headers` 仅暴露 4 个下载元数据头、`FinanceDisputesPage.tsx` 独立 `exportMessage/exportIsError` 且置于 fixed 抽屉之上、`FinanceImportsPage.tsx` 与 `FinanceImportActionPanel.tsx` 错误行下载 async+busy+try/catch（ImportsPage 成功/失败分别转 `success`/`error`，无 finally）与 try/catch/finally（ActionPanel busy 复位）+失败 `alert`），未改测试断言、C1 共享 revoke 与 C2/C3 均未修改且不在本次部署变更内、未改上限/鉴权/金额；修复后绿测已通过：`tests/test_finance_export_browser.py` 30 项全部通过 119.61s（修复前 15 通过/15 失败 224.21s，逐 14 类实际按钮下载，真实 FastAPI+SQLite+Vite+Chromium，认证 test override，非线上登录验证），相关 API 子集 22 通过/106 deselected（46.91s）、前端契约 39 通过（1.91s）、Web build 23.87s、`git diff --check` 与计划一致性通过；既有 visual_smoke 财务回归34 passed / 228 deselected（197.81秒），CI 与部署尚未执行，不声称通过。主范围 14 类入口映射见测试模块顶部，未扩大到其他 11 个旁路按钮。T1.1 与 Issue 保持进行中 / 已通过绿测、待 CI/部署与用户验收；用户已授权修复后部署，由 Codex 执行验收与部署；无数据库迁移、不自动重算历史锁账，未获业务验收前不关闭。
- 下一步：绿测与 Web build 已完成（`tests/test_finance_export_browser.py` 30 项全部通过、相关回归 22+39 通过、build 23.87s）；既有 visual_smoke 财务回归已通过（`-k "finance or dydata_97"` 34 passed / 228 deselected，197.81 秒，`logs/dydata97/export-existing-browser.txt`）；由 Codex 执行 CI、授权部署与部署后 smoke；按 `logs/dydata97/all-export-audit.md` §6 对未覆盖的 11 个旁路按钮与候选 C1-C3 记录结论或明确未复现（本轮未改 C1/C2/C3，不在部署变更内，不得写成已修）。T1.1 保持进行中，已通过绿测、待 CI/部署与用户验收；不自动重算历史锁账。

# 当前执行：账号激活资料半小时刷新（2026-09-17）

- 用户明确授权跳过 Linear，直接修改。
- 调整门店 POI、账号绑定接口、后台绑定导出的刷新间隔为 30 分钟，并采用半小时任务标识。
- 调度专项 20 项通过；相关回归共 93 项通过（其中 1 项补充本机模块路径后单独复跑通过）。完整回归长时间无输出后停止，尚未提交或部署。
- 证据：[开发日志](../devlog/20260917_activation_half_hour.md)。

# 当前执行：账号组织目录修复（2026-09-17）

- 当前阶段：S4。
- 当前正式计划：[账号组织权限](delivery-plans/main-delivery-plan-account-org-scope.md)。
- 当前子开发计划：[T0.3](delivery-plans/sub-delivery-plan-account-org-scope-T0.3-current-org.md)。
- 当前 Task：T0.3，进行中（实施、部署与70个账号开户完成，待用户验收）。
- 用户已授权跳过Linear建票，直接修复部署并继续开户。
- 根因：账号权限只读取旧归属表，正式名单仅发布到组织历史表。
- 验证：新增3项用例先失败复现，修复后44项专项通过；完整CI与正式部署35176467356成功，生产70行预览无错误且全部创建成功，下载结果逐项核对一致。证据见[开发日志](../devlog/20260917_account_current_org.md)。

## 本轮账号改造（2026-09-15）

- 已完成计划：[账号组织权限与门店选择](delivery-plans/main-delivery-plan-account-org-scope.md)。
- 追加任务：T0.2，已完成（2026-09-15）；PR #34与部署34937054128成功，新批量账号初始密码123456，组织路径及模板同步修正。记录见[日志](../devlog/20260915_account_default_password.md)。

- 已完成计划：[账号组织权限与门店选择](delivery-plans/main-delivery-plan-account-org-scope.md)。
- 当前任务：T0.1，已完成。PR #33合并，生产eeca61e部署成功（运行34928814248），3079项测试通过；记录见[交付日志](../devlog/20260915_account_org_scope.md)。Linear 团队不可访问，本地需求与证据已保存。

# 当前执行：指标看板排序与分指标导出

- 当前阶段：S4。
- 当前正式计划：[排序与导出](delivery-plans/main-delivery-plan-ranking-export.md)。
- 当前子开发计划：[T0.1](delivery-plans/sub-delivery-plan-ranking-export-T0.1.md)。
- 当前 Task：T0.1，进行中。
- 用户确认：店均、24小时跟进、订单核销三个排行；每指标一工作表，所选层级各成附表；已授权同步main与服务器部署，并明确跳过Linear建票。
- 验证：90项专项测试、前端构建、122项套包测试、本地真实后端浏览器导出及窄屏验证通过。全量pytest运行中，尚未合并部署。
- 记录：[开发日志](../devlog/20260914_ranking_export.md)。
- 下一步：审查、完整验证、GitHub主分支同步及服务器部署验收。
# 历史及并行执行：DYDATA-96 分级内存保护与自动恢复

- 当前阶段：S4。
- 当前正式计划：[分级资源保护](delivery-plans/main-delivery-plan-dydata-96-memory.md)。
- 当前子开发计划：[T0.1](delivery-plans/sub-delivery-plan-dydata-96-memory-T0.1.md)。
- 当前 Task：T0.1，进行中（已部署、生产恢复验证通过，待用户验收）。
- 实施：独立采样、分级保护、持续恢复、安全检查点让出、非失败计数、后台资源与时效状态。
- 验证：全量3054通过169跳过；真实PostgreSQL发布门禁及17项专项通过；Web和容器构建成功。运行时关键代码哈希一致，服务健康。
- 发布与恢复：1de306c6于2026-09-14 01:01部署，[流水线34768370597](https://github.com/jojiuchen-blip/dy-data/actions/runs/34768370597)成功。08:50核验9月12—13日日批均发布成功，绑定更新至08:42；资源持续normal约7.6小时，残留swap未误停。历史补拉已发布8月18日，正在处理8月17日，尚未全部完成。
- 下一步：用户验收；本次恢复监控已达成目标并暂停，系统既有历史补拉继续。详情见[开发日志](../devlog/20260914_refactor_log_Keith_Chen.md)。

# 历史执行：DYDATA-95 虚拟浏览器连接可靠性

- 当前阶段：S4。
- 当前正式计划：[浏览器连接可靠性](delivery-plans/main-delivery-plan-dydata-95-browser.md)。
- 当前子开发计划：[T0.1](delivery-plans/sub-delivery-plan-dydata-95-browser-T0.1.md)。
- 当前 Task：T0.1，进行中（已部署，待用户验收）；81项相关回归通过，隔离Linux容器启动、三次VNC自动恢复、耗尽后不健康及Chromium会话保持验证通过。主CI3013通过/167跳过，3d5ac35a于9月12日15:53部署，运行时哈希和完整健康探针通过。
- 运行恢复：9月12日13:39绑定导出2956条成功；9月9—11日all日批成功。另发现host swap残留导致资源保护暂停领取新任务，在足够内存余量下回收并重新启用swap，阈值未变。
- 下一步：用户验收；部署后绑定导出2956条成功、失败0，服务健康。DYDATA-90继续承接交换内存保护的恢复条件和整体积压验收。

# 历史与并行：精诚养车抖音打榜看板生产接入

- 当前阶段：S4。
- 当前正式计划：[打榜看板生产接入](delivery-plans/main-delivery-plan-ranking-dashboard-production.md)。
- 当前子开发计划：[T0.1](delivery-plans/sub-delivery-plan-ranking-dashboard-production-T0.1-dashboard-integration.md)。
- 当前 Task：T0.1，进行中；本地指标、权限、迁移与真实名单导入核验通过，完整看板尚未部署。
- 用户已确认：适用名单以统计开始日固定；缺失组织层级单列“待补充归属”；更新保留历史快照。
- 下一步：完成真实订单归属核验、完整看板 CI 和已授权服务器部署。
- 下方保留其他任务历史与并行状态，不替代本轮计划。

# 历史及并行执行：DYDATA-94 登录失效提示

- 当前阶段：S4。
- 当前正式计划：[登录失效提示](delivery-plans/main-delivery-plan-dydata-94-login-error.md)。
- 当前子开发计划：[T0.1](delivery-plans/sub-delivery-plan-dydata-94-login-error-T0.1.md)。
- 当前 Task：T0.1，进行中（已部署，待用户验收）；`34a0f12f` 于2026-09-10 21:32:53部署，流水线34479348382成功，CI 2787 passed / 161 skipped，线上代码与文案核验通过。
- 下一步：用户验收后台“数据同步”的登录失效提示；已有生产登录态保持不变。

# 历史执行：DYDATA-90 T0.5 号码修复

- 当前阶段：S4。
- 当前正式计划：[号码恢复](delivery-plans/main-delivery-plan-dydata-90-phone-repair.md)。
- 当前子开发计划：[T0.5](delivery-plans/sub-delivery-plan-dydata-90-phone-repair-T0.5.md)。
- 当前 Task：T0.5，生产验证完成、等待用户验收；发布1ec89c0c，CI与部署34458749861成功，2204条有效可见线索号码缓存缺口219→0，页面完整号码读取通过。
- 下一步：用户验收；DYDATA-90整体历史积压与72小时观察继续。绑定采集已在用户恢复登录后于9月10日19:58补同步成功：1107条绑定记录，失败0；登录过期误报接口地址缺失的问题已由DYDATA-94修复并部署34a0f12f。下方保留历史记录。

# 当前执行计划

## 并行增量入口：DYDATA-93 管理员分账规则权限

- 2026-09-10 用户明确同意联合修复发布；已合入aa3373a的运行时与测试，补入bab2612/52500ae的PG门禁和来源保护测试。两处最新线索文件与df33f73内容一致；独立整合审查0 Critical/Important，允许进入CI。旧全量84588已停止，仅重跑整合专项3976和最终全量1709；报告分别为logs/dydata93-integrated-targeted.xml、logs/dydata93-integrated-full.xml。尚未部署，PG并发由CI显式步骤验证，不把skip当通过。

- 发布阻断（2026-09-10）：真实普通管理员浏览器验收已通过，全量pytest会话84588仍运行；生产1e91f4dc与主线df33f73缺少此前DYDATA-87的aa3373a采集分页/归属防覆盖修复，容器只读取证仍调用cursor分页。已回填DYDATA-87，未部署DYDATA-93；必须先协调保留旧修复再发布，不能回滚其他线索变更。

- 2026-09-10 用户确认普通管理员可设置、发布分账规则并授权开始；Linear 已进入 In Progress，当前 AI 在独立分支负责。
- [主计划](delivery-plans/main-delivery-plan-dydata-93-admin-rules.md)、[看板](delivery-plans/task-kanban-dydata-93-admin-rules.md)、[T0.1](delivery-plans/sub-delivery-plan-dydata-93-admin-rules-T0.1-permissions.md) 已生成并通过结构校验，初稿待审阅。
- 静态定位单条发布和导入提交使用最高管理员依赖；拟仅开放这两类发布，保留 D03 准入、重建与结算范围的最高管理员限制。
- 2026-09-10 用户回复“通过”，T0.1 三处状态已同步为进行中；一致性、环境与任务上下文检查通过。单条/文件发布的普通管理员真实登录红测均复现403，最小修复后首轮52项API/权限回归、12项前端契约通过；追加失效会话测试、构建和独立审查进行中。尚未部署。DYDATA-92 指引另行承接，DYDATA-87 补算不混入此分支。
- 下方其他业务入口保留原状，不代表本增量接管其任务。

> 本文件是当前执行驾驶舱，不复制 Linear Backlog，也不替代 S3 正式交付计划。

## 本轮当前入口：2026-09-10 线索任务交接

- 当前阶段：S4，1e91f4dc已部署并通过生产检查，待用户验收。
- 当前 Linear issue：DYDATA-91 In Review；DYDATA-90 In Progress。
- 当前正式计划：[DYDATA-91 日期可见范围](delivery-plans/main-delivery-plan-dydata-91-visibility.md)。
- 当前子开发计划：[T0.1 日期可见范围](delivery-plans/sub-delivery-plan-dydata-91-visibility-T0.1-clue-visibility.md)。
- 当前 Task：T0.1，生产验证完成、等待用户验收；[任务看板](delivery-plans/task-kanban-dydata-91-visibility.md)。
- 并行增量：[DYDATA-90 中心投影补漏](delivery-plans/main-delivery-plan-dydata-90-projection-gap.md)，[T0.4](delivery-plans/sub-delivery-plan-dydata-90-projection-gap-T0.4.md) 生产验证完成：215条有效遗漏已处理。
- 已确认规则：上海2026-09-01零点起按正式分配日期显示，8月产生9月分配保留；清空日期也保留下界。自动超期保持关闭；原始、财务和后台审计不改变。
- 验证：固定整合代码全仓2775 passed/144 skipped/0 failed；后补PG新路径用例1 passed；既有真实PG13项、真实PG日期边界及补漏到API跨路径检查、Web构建通过。
- 发布验收：CI 2762 passed/158 skipped，15:42部署成功；214条正式分配、1条无候选进入总部池，页面2204条、跨月482条保留、重复及新增自动超期0。下一步等待用户验收；5620条legacy_engine_retired历史轮次不自动重投，DYDATA-90的历史限流恢复和72小时观察继续。
- 以下财务及其他业务线内容是历史或并行快照，状态以各自Linear与独立计划为准，不作为本轮当前入口。


### 历史 0. 历史与并行增量：DYDATA-81 G5（不作为本轮调度入口）

- 用户已于 2026-08-30 明确授权：基于已确认《财务页面合同矩阵》、书面裁决、冻结原型和正式 API/Schema，完成六页实现、测试、隔离 UAT、受控生产部署与部署后验证；任一门禁失败即停止，不自行关闭 DYDATA-81。
- 当前隔离分支：`codex/dydata-81-finance-contract`；专用 worktree 与其他未提交工作树隔离，不复用旧冲突改动。
- 正式计划入口：[DYDATA-81 增量主交付计划](delivery-plans/main-delivery-plan-dy-data.md)；[任务看板](delivery-plans/task-kanban-dy-data.md)；当前子计划为 [T5.7 系统测试与用户验收](delivery-plans/sub-delivery-plan-dy-data-T5.7-system-uat.md)，控制器规格为 [DYDATA-81 财务合同 G5](2026-08-30-dydata-81-finance-contract-controller-spec.md)。
- G4 一级“财务”导航已由 `df617e7` 生产部署；G5 六页内部合同、推广费 5 卡口径、订单筛选/表头、SAP 财务值生效与版本审计、单条矫正、真实异步检测和三视口隔离 UAT 已完成本地实现与验证，当前停在生产发布硬门禁。
- 页面内部结构与业务交互以冻结原型逐项验收；视觉继续以 `docs/design-system/tokens.json`、`docs/design-system/README.md`、`apps/web/src/design-tokens.css` 和共享组件为权威。
- 2026-08-31 用户已裁决取消账单异议文件上传，改为填写具体原因；reason-only API/UI、三档 UAT 与截图证据已补齐。对象存储不再是 DYDATA-81 发布依赖。

## 0.1 并行增量入口：DYDATA-46

- DYDATA-46 的 production 入口升格由其独立计划与工作树继续管理，本驾驶舱当前不编辑其代码或状态，也不把它的未完成项混入 DYDATA-81 验收。
- 正式计划入口：[DYDATA-46 主交付计划](delivery-plans/main-delivery-plan-dydata-46-production-promotion.md)；Linear 仍是其范围、验收与状态权威。

## 0.2 历史增量交付：DYDATA-45

- 隔离 worktree `feat/dydata-45-agent-connect` 已完成腾讯云测试环境 Agent 一句话接入层；Linear `DYDATA-45` 已于 2026-08-27 在既有黑盒 UAT 证据和用户生产升格确认后进入 Done。该任务中的“未来企业内网 production”属于当时历史定义，当前生产决策已由 DYDATA-46 覆盖。
- 正式计划入口：[`main-delivery-plan-dydata-45-test-agent-connect.md`](delivery-plans/main-delivery-plan-dydata-45-test-agent-connect.md)，T1.1、T1.2、T2.1、T2.2、T3.1 均已完成，等待人类 Owner 最终审核。
- 运行时代码 `cab6aec` 已合入远端 `main` 并由 GitHub Actions run `29934737788` 成功部署腾讯云；最终安全复审为 `ALLOW`，Critical/Important/Minor 均为 0。全量 916 项通过、2 项 opt-in PostgreSQL 用例另在真实 PostgreSQL 连续 5 轮通过；Web production build、API/Web 镜像、空库迁移、Compose、两套 Nginx、锁定依赖审计、增量 Bandit 与公开 smoke 均通过。
- 独立 Agent 黑盒重试 verdict 为 `PASS`：CLI 0.3.0 与官方 Node MCP SDK 均完成用户浏览器授权；测试账号仅返回 3 家授权门店，默认/显式日期统计口径成立，未授权门店整单拒绝，两通道的门店数、行数和完整脱敏聚合一致。非阻断观察为顶层 `--help` / `--version` 不受支持，机器入口 `commands --json` / `version --json` 正常。
- 权威规格：[`2026-07-22-dydata-45-test-agent-connect-design.md`](../superpowers/specs/2026-07-22-dydata-45-test-agent-connect-design.md)。本增量仅覆盖当前腾讯云测试环境；未来企业内网生产版由 DYDATA-46 对入口、OAuth、keyring、部署、文档和 smoke 做彻底切换。
- 本增量不改变下文 DYDATA-41 线索中心 Foundation 的业务基线与依赖顺序；当前由 `DYDATA-46` 将腾讯云入口、OAuth、keyring、部署、文档和 smoke 切换为 production，禁止复用测试凭据。

## 0.3 生产缺陷修复入口：DYDATA-87

- 2026-09-09 安全收口修复：已核清 browser 三包12项High，构建阶段local覆盖 urllib3 2.7.0、msgpack 1.2.1、Pillow 12.3.0，并同时更新 idna 3.19、jwcrypto 1.5.7；保留apt文件，不改共享requirements或业务计算。契约红测后24项通过；隔离probe已通过实际导入路径/版本、pip check、非root包功能检查。probe不是最终发布候选，新提交CI和最终digest复审仍待完成，生产未切换。
- 2026-09-09 最新发布门禁：PR24 候选 `35eba47` CI `34322218989` 成功，全套2591 passed/141 skipped，真实PG账单并发26 passed及0051空库/已有数据升级通过；本机非visual最终2236 passed/141 skipped。候选安全审计确认 browser 实际使用的 Debian urllib3 仍受 High CVE-2025-66471 影响，当前 BLOCK，正补最小镜像依赖修复及复测；CI通过不等于已部署。旧生产仍运行，尚未迁移/重算，不替用户确认账单或开票。
- 2026-09-09 本轮最新确认：两费均按有效核销月计入、有效核销日匹配各自费率、同一核销实收基数计算，责任门店归属及订单账号排除不变；用户已明确授权部署。此前“待用户明确”仅为历史阶段记录。当前修复跨月迁移时原账单确认/开票保护缺口，Web build 已通过，最终回归、安全审查及发布尚在进行。生产核验仍为 `e979501` / schema `20260903_0050` / 正式账单 0；不得把本地通过当成上线成功。
- 2026-09-09 当前修复进展：用户授权全部排查修复部署及门店财务开票闭环；执行 [本轮控制规格](2026-09-09-dydata-87-settlement-invoice-controller-spec.md)。有效核销共同门槛、无效结果退出、两费取消冲回、重核销血缘及退款幂等已补修；0051 增加核销快照、锁账恢复关联和私有账单来源包。生产只读确认正式账单为 0，已补发布与待确认账单生成同事务入口、零账期新版本、来源漂移终止任务；不自动确认或开票。采集隔离回归 46 passed，结算/增量/来源/生成 API 一轮 260 passed，之后投影边界和表单重试仍在最终复核，不能当作最终树全量通过。确认/异议/开票锁与幂等目标绑定、SAP 快照已补修，真实 PG 并发门禁待 CI。跨月共同费率/基数及计入月待用户明确；本批未提交、未部署、金额未验收，旧发布记录不能替代本轮放行。
- 2026-09-09 规则审计纠正：用户明确推广服务费必须有效核销后计入，优先于旧 DYDATA-31/PRD 的相反条款，不再重复确认。PR23 的 `e979501` 已于 11:36 北京时间部署成功，但只证明查询展示恢复，不证明金额正确。审计发现无核销计推广、未知/待处理核销放行、撤销只冲管理、旧撤销冲减重新核销的新结果、默认费率一致未开启、单店/榜单累计来源不同六项缺陷；共同计费基数及跨月规则版本还需按既定业务口径对齐。8组内存样例已复现；140项既有回归通过却包含旧错误断言，不能作为业务验收。本轮未改计算代码或重算生产，修复与金额验收仍未完成，详见 Linear DYDATA-87 最新审计及当日开发日志。
- 2026-09-09 发布推进：单店及财务修复已提交 `4734b1c`，整合当前生产主线为 `2e2b95f`；最终清洁全量 `2497 passed / 139 skipped / 0 failed`，JUnit 0 errors，Web build、122 项治理测试与协议检查通过。独立审查无 Critical/Important；候选代码在生产只读事务核验财务 530 门店、推广 6716413 分，单店汇总与榜单一致，空权限为 0。增量安全报告见 `docs/security/dydata-87-finance-release-20260909.md`。现进入 PR/CI 与生产发布，尚未部署，不自动生成/确认/锁定账单。
- 2026-09-09 最新验收：已通过授权 SSH 查明结算范围表为空，按既有发布逻辑补齐 2026-08 商品来源的直播/短视频范围；单次重算于 2026-09-08 19:44 成功发布，当前费用结果 7069 条，线上榜单恢复 530 家门店、推广服务费 67164.13 元。订单归属排除不变，未生成/确认/锁定账单。单店明细有数据但汇总因 PostgreSQL 空参数类型推断失败返回 500；本地显式 CAST 最小修复及 118 项回归通过，目标数据库只读验证与榜单样本金额一致，尚未部署。
- 当前本地全量为 2472 passed / 139 skipped / 2 failed，两项采集测试受本机配置影响；隔离配置的完整采集模块 46 passed。独立审查后已修复无活动代次回退旧表及筛选丢失跨月负数抵扣；旧源码清洁全量已停止，须对最终源码重新收口。单店及财务提前展示增量未提交或部署，不能宣称三页面全部恢复；导出 SAP 逐行查询性能风险待处理。
- 用户确认财务应在分佣计算后即展示：本地补充未确认正式账单和无正式账单的已发布投影只读展示、权限筛选、分页、导出、总额以及办理状态，不自动确认、开票或锁账。相关138项回归和活动投影/删除标记2项测试通过；财务修改未部署，全量与生产验收尚未完成。
- 用户已授权修复、生产部署和重算现有规则；本窗口在 `codex/dydata-87-production-release-v2` 承接，关联 T5.7 生产验收，不修改其他窗口任务。
- 业务口径不变：分佣例外按订单归属账号判定，不按商品主数据归属账号替代；不虚构门店或金额。
- 当前实现将规则与重算任务原子入队，Worker 负责租约续期、失联恢复、提交围栏、过时任务合并和发布事实对账；发布必须先替换旧 API 执行器，再恢复 Worker。
- 2026-09-07 持久任务修复已由 `7eb0904` 通过 GitHub run `34076845161` 部署；遗留重算已完成，但发布结果为 0 行。只读取证确认订单归属 UID 与后台绑定账号 ID 不同，双费用链路直接等值查账号漏掉有效门店绑定。
- 当前增量修复复用订单名称精确匹配原始绑定，要求唯一、有效、真实门店，并校验账号有效期、归属冲突和候选绑定身份状态并存；待审核、明确失效 direct 不能被其他同名绑定绕过。最新核心结算与增量组合 123 项回归通过，最终独立审查 Ready，无 Critical/Important；完整回归与本次部署尚未收口，线上金额未验收。
- 2026-09-07 16:13 清洁配置全量收口：2463 passed、139 skipped，JUnit 0 failures / 0 errors；原始运行的两个调度失败已通过隔离本地配置及继承凭据消除，未禁用产品同步、未改生产配置。当前进入提交及受控发布，生产部署与重算验收仍待完成。
- 当前证据见 [2026-09-07 开发日志](../devlog/20260907_refactor_log_jojiuchen-blip.md)，需求与验收状态以 Linear DYDATA-87 为准；未获用户验收前不关闭。

## 0.4 并行增量入口：DYDATA-89

- 最新发布授权（2026-09-07）：用户明确要求“提交、推送、部署”。当前增量进入 PR CI、合并与腾讯云生产发布；以下“不涉及生产部署”为前序实现阶段记录。发布与 smoke 结果以 Linear DYDATA-89 最新记录为准。

- Linear `DYDATA-89`（线索中心增加逐步聚焦的新手引导）提交 In Review，等待用户验收；本入口与 DYDATA-81、DYDATA-46、DYDATA-45、DYDATA-58 的全局 cockpit 并行。
- 正式计划入口：[DYDATA-89 主开发计划](delivery-plans/main-delivery-plan-dydata-89-clue-onboarding.md)；[任务看板](delivery-plans/task-kanban-dydata-89-clue-onboarding.md)；当前子计划为 [T0.1 线索中心逐步聚焦引导](delivery-plans/sub-delivery-plan-dydata-89-clue-onboarding-T0.1-clue-onboarding.md)。
- T0.1 状态为 `进行中`（2026-09-07 实现与验证完成，待验收）：已接入 `/clues` 与 `/clues/details` 的七步真实页面引导、首次邀请/重播、当前筛选内可操作行优先、空/加载/只读 fallback、键盘与响应式协作。
- 验证结果：完整回归 2418 passed / 129 skipped；17 项引导专项、119 项相关回归、6 项既有浏览器回归、122 项套包测试通过；Web build、设计系统 build、`git diff --check` 通过。覆盖 1440/768/390、浅深色、reduced-motion、焦点与滚动/resize；完整证据见主计划 §5.1–5.2。功能代码已本地提交 `95dff72`，PR 与 CI 最新证据见 Linear DYDATA-89；本任务无 foundation 漂移，未改 API/Schema，不涉及生产部署，用户验收后再同步完成状态。

### 历史 1. 当前阶段

- 套包阶段：`S4 DYDATA-81 T5.7 G5 六页财务合同实现与生产放行进行中`。
- 当前 Linear issue：`DYDATA-81`，状态 `In Progress`；当前分支由本任务单一窗口负责，完成后等待 Owner 验收，不自行关闭。
- 历史正式分配修复记录：[正式分配修复](delivery-plans/main-delivery-plan-dydata-90-formal.md)
- 当前 DYDATA-81 增量计划文件组：[主交付计划](delivery-plans/main-delivery-plan-dy-data.md)、[任务看板](delivery-plans/task-kanban-dy-data.md)、[T5.7 子计划](delivery-plans/sub-delivery-plan-dy-data-T5.7-system-uat.md) 与 [G5 控制器规格](2026-08-30-dydata-81-finance-contract-controller-spec.md)。
- 当前子开发计划：[sub-delivery-plan-dy-data-T5.7-system-uat.md](delivery-plans/sub-delivery-plan-dy-data-T5.7-system-uat.md)。
- 当前 Task：G4 已部署；G5 进行中。任一合同、数据正确性、正式 API、迁移、权限、CI、备份、部署或 smoke 门禁失败必须停止发布并记录证据。

### 历史 2. 当前目标

- 在主系统一级“财务”下逐项交付推广服务费、管理服务费、订单明细、门店基础信息、SAP/账单异议和导入记录；内部合同对齐冻结原型，业务事实只来自 Linear 与正式 API/Schema。
- 以可审计版本实现财务 SAP 导入和单条矫正，以正式异步任务实现异议检测，并在 1440/768/390 隔离 UAT 与受控生产流程中验证。

### 历史 3. 进行中任务

- 本地实现、完整 pytest、Web build、独立审查和 1440/768/390 隔离 UAT 已完成；证据归档与 Linear 回填进行中。
- 当前生产发布仍被 GitHub/CI 鉴权、目标 PostgreSQL/备份/部署凭据门禁阻塞，禁止绕过；reason-only 异议改动的专项回归和 UAT 已通过。
- 门禁恢复后先执行 PR/CI、目标 PostgreSQL 升级/回滚与并发核查，再按既有受控流程部署并完成入口、六页、权限、导入、SAP 审计、筛选/跳转和 worker 线上 smoke。

### 历史 4. 下一步任务

- T5.5 已完成：四模板、六接口、五场景、全部错误行、原子写入、并发冲突、更正版本及受控大文件证据已闭合。
- T5.6 已完成：8 条生产路由、加载/空态/权限/冲突/提交回读、真实 FastAPI 联调与 `output/playwright/` 中 24 张三视口截图均已闭合。
- T5.7 G1a 已完成：0037 单头可逆迁移、固定购买方/6% 税率、北京时间 10/11 日结算批次及多账期同批次已通过 8 项核心契约、32 项 API/导入回归、迁移往返、前端契约、浏览器场景和独立代码审查；PostgreSQL 回填分支仍待目标数据库门禁。
- T5.7 G0 已完成：0038 不可变来源/应用、组合退款取消归零、发票事实不可变、跨锁期顺延、异议应用 Vn+1 和费用结果换版投影已通过专项 9 项、完整相关 90 项及二次独立审查；目标 PostgreSQL 两会话并发保留为发布前门禁。
- T5.7 G1b/G1c 已完成：0039/0040 可逆迁移、外部红冲/作废、多来源替换、完整关系追溯、全局号码禁用、负数账期结转与恢复入口已通过账单 API 49 项、Alembic 24 项、前端契约 11 项、Web build 和最终独立审查；目标 PostgreSQL 真实升级与并发仍为发布前门禁。
- T5.7 G2 已完成：0041/0042 单头迁移、管理费单店更正、SAP 建议/确认双版本、四类导入逐业务键撤销、管理费负数结转投影与不可变应用已通过最终相关回归 104 项、Web build、`git diff --check` 和三轮独立复审；真实 PostgreSQL 双事务压力测试保留为发布前门禁。
- T5.7 G3 已完成：0043 固化账单头与订单明细快照，历史缺失值进入异常清单，查询不再回退可变主数据，部署前强制异常归零；最终完整相关回归 `152 passed, 170 warnings`，Web build、Alembic 单头 `20260824_0043` 和 `git diff --check` 均通过，独立复审 Critical/Important/Minor 均为 0、`Ready: yes`。
- 发布前主线预检：当前隔离分支直接基于 `origin/main@ef547ab4` 建立，已避免旧分支硬合并与历史迁移链冲突。ahead/behind 是随本轮证据提交变化的运行时状态，不在计划中写死；发布前必须重新 `fetch` 并以 `git rev-list --left-right --count origin/main...HEAD` 的新鲜结果为准。后续仍须通过 PR/CI、目标 PostgreSQL 迁移与回滚门禁、部署后 smoke，才可进入生产发布。
- T5.7 本地全量回归已完成：视觉 229 passed；其余 1182 passed、2 skipped；合计 1411 passed、2 skipped、0 failed。此前视觉失败已确认由 v2-clean 标题基线漂移与 SPA/StrictMode 时序断言导致，并在测试层修正；结算页面另关闭上下文切换期间旧账单误确认与 409 冲突后旧版本残留两个 Important 缺口，线索演示模式恢复 D05-D08 管理分配验收路径且未扩展演示边界。最终独立复审 Critical/Important/Minor 均为 0，Ready: yes。迁移回滚契约仍为：空库可逆；已有不可变事实时拒绝有损降级，生产使用备份恢复或前向修复。PR/CI、目标 PostgreSQL 门禁、目标环境部署与 smoke 尚未完成。
- T5.7 G5 reason-only 增量：API/前端回归 `62 passed`；三档真实 FastAPI UAT `3 passed`；DYDATA-81 专项视觉/真实 API 回归 `10 passed`；全量视觉回归 `245 passed`。全量 pytest 已在清理后的环境重跑通过：`1480 passed, 2 skipped, 271 warnings`（36:12）；此前通用 ranking 768 视觉导航的 Windows `ERR_NO_BUFFER_SPACE` 未复现，技术门禁已收口。DYDATA-82 对象存储门禁已由 2026-08-31 用户裁决解除；PR/CI、目标 PostgreSQL、备份、生产部署与线上 smoke 仍未执行。

### 历史 5. 完成标准

- 8 张目标表、20 个接口与 8 条生产路由可追溯到 PRD、验证方法和证据。
- 系统不创建开票申请、不执行真实开票或厂端审核；只登记信息、导入结果、回传状态、查询、导出与审计。
- 四类导入全量校验且整批原子；发票、异议、账单和导入更正只生成新版本，不删除历史。
- 全量 pytest、Web build、真实浏览器、迁移、并发、权限、系统测试及用户验收通过。
- DYDATA-81 的六个财务页面、一级财务入口、导入入口、SAP 有效值/单条矫正/版本审计、账单异议异步检测、三档响应式 UAT 和部署后 smoke 均有可复现证据；任一生产数据、权限、备份、迁移或部署门禁未通过时不得发布。

### 历史 6. 状态与权威边界

- Issue 范围、优先级、负责人、状态和验收以 Linear 为准。
- 业务规则以 `docs/prd/` 与 Foundation 为准；页面文件不复制服务端财务计算或权限真相。
- 正式任务状态以主开发计划、任务看板和当前子计划三处一致为准；DYDATA-81 未经 Owner 验收不关闭。

### 历史 7. 本轮验证证据

- DYDATA-81 本地实现、真实 FastAPI 三档 UAT、页面截图、专项回归和 Web build 已完成；PR/CI、目标 PostgreSQL、备份、生产部署和线上 smoke 仍须以受控环境证据为准。
- 并行线索主线的历史验证事实保留在其正式交付计划和开发日志中，不作为 DYDATA-81 生产部署证据。

> 以下并行主线的历史交付事实保留在各自正式交付计划和开发日志中。

### 历史 8. 并行主线：DYDATA-58

- 套包阶段：`S4 线索平台收口`。
- 当前 Linear issue：`DYDATA-58`。
- 当前需求序列：`DYDATA-56 -> DYDATA-8 -> DYDATA-14 -> DYDATA-15 -> DYDATA-34 -> DYDATA-58 基础能力 -> DYDATA-70 -> DYDATA-58 剩余能力与最终门禁`。
- 历史正式分配修复记录：[正式分配修复](delivery-plans/main-delivery-plan-dydata-90-formal.md)
- 当前子开发计划：[T2.4 全量、等价性和 8GB 最终门禁](delivery-plans/sub-delivery-plan-dydata-clue-platform-completion-T2.4-final-verification.md)。

### 当前目标

- 完成 `DYDATA-56、8、14、15、34、70、58` 的代码、迁移、专项测试和用户视角验收证据收口。
- 保持当前产品决策：自动采集可以运行；自动正式分配与自动再分配保持关闭，现有有效正式轮次仍可由当前门店跟进。
- 将真实 PostgreSQL 和 4C/8GB Linux 三轮资源验证作为独立发布门禁，不用 SQLite、Windows 或合成数据替代。

### 进行中任务

- `T2.4 / DYDATA-58`：本地代码、真实 PostgreSQL 候选子任务和 4C/8GB 三轮资源门禁已完成，状态为 `LOCAL PG + 4C/8GB GREEN / SERVICE-PROBE RELEASE BLOCKED`。
- 本地证据包括全量 `2227 passed / 128 skipped`、Web production build、Alembic 单 head、真实 PostgreSQL 空库/带数据升级、日任务心跳/租约，以及 155,000 行在 4C/8GB Linux 下的三轮 shadow 与资源报告。
- 保护未跟踪规格文件、旧隔离 worktree 和 `stash@{0}`；不执行生产部署、重启或数据写入。

### 下一步任务

- 在已填充大量脱敏数据的真实 PostgreSQL 测试库完成原子领取、租约抢占、epoch fencing、崩溃恢复和跨日统计验证。
- 在三轮资源运行期间同步探测 HTTPS、SSH、API 和 PostgreSQL 可用性；已完成的本地文件级 4C/8GB benchmark 不替代该服务栈门禁。
- Linear OAuth 恢复后，将本地完成证据回写对应 issue；`DYDATA-58` 在外部发布门禁通过前不改为完成。

### 完成标准

- T0.1-T2.3 的代码、迁移、专项测试和文档证据全部闭合，运行时不再创建 `execution_mode=legacy` 轮次。
- 全量 pytest、Web production build、Alembic 单 head、Compose 配置和 `git diff --check` 全部通过。
- 真实 PostgreSQL 与 4C/8GB Linux 三轮资源门禁有可复现报告；在此之前 `DYDATA-58` 保持发布阻断，不宣称生产完成。

### 历史 6. DYDATA-81 门店端财务交付记录

- 当前正式计划文件组：`docs/plans/delivery-plans/main-delivery-plan-dydata-81-store-finance.md`、`task-kanban-dydata-81-store-finance.md` 与对应子开发计划。
- 当前子开发计划：`sub-delivery-plan-dydata-81-store-finance-T1.3-production-release.md`。
- 本记录仅保存 DYDATA-81 已合入主线的发布证据，不改变当前主线 Linear 交付序列；生产发布仍以本轮门禁和用户最终验收为准。
- 自动正式分配和自动再分配未被隐式开启，且未触碰腾讯云生产环境。

## DYDATA-90：采集前置修复

- 主开发计划：[DYDATA-90 采集修复](delivery-plans/main-delivery-plan-dydata-90-collector-fixes.md)。
- 任务看板：[DYDATA-90 看板](delivery-plans/task-kanban-dydata-90-collector-fixes.md)。
- 当前子计划：[T0.1 采集状态更新](delivery-plans/sub-delivery-plan-dydata-90-collector-fixes-T0.1-collector-fixes.md)。
- 当前任务：T0.1，进行中；用户已授权修复试验发现的三个前置问题。
- 下一步：收口代码复查与回归，再承接新调度与完整单日试跑；不以本地采集修复代替全域恢复验收。
- 2026-09-09：本地修复及94项专项通过；全仓2485通过/140跳过/1项结算页文案检查失败且可复现，验收记录已落盘，未部署。
- 2026-09-10：8a753e9f已提交main并生产部署；CI 2685通过/152跳过，备份、0052迁移、健康及7份运行源代码散列核验通过。auto_sync_enabled仍为false；DYDATA-90继续承接新调度和真实单日采集验收。

## DYDATA-90：2026-09-10 当前执行

2026-09-10：T0.2进行中；已完成新模式实现、完整回归、生产启用及9月9日任务启动验收。生产代码e35787ff、迁移0053；API/worker均为priority_daily，历史预留10次。02:26整日任务仍在collect且已提交67页；不将启动验收写成发布完成。下一步承接整日发布结果、72小时观察及状态回补覆盖，DYDATA-90保持进行中。历史其他任务内容保留，不由本任务关闭。

## DYDATA-90 正式分配修复
当前计划：[正式分配](delivery-plans/main-delivery-plan-dydata-90-formal.md)，T0.3已完成。用户2026-09-10明确确认BRD增补及代码修复；自动超期关闭、日期筛选不变、总部池不再投放。

- BRD V1.1 §3.6与台账已更新。隔离分支 `codex/dydata-90-formal` 已实现严格资格、提交后按批通知、每60秒独立补偿、每条事务与持久游标，旧正式/legacy轮次和总部池不重投。
- 最终代码组合验收110项、本地 PostgreSQL 事务/投影/跟进13项通过。全仓初测2725通过、156跳过、5失败：4项缺少TypeScript依赖，1项源码检查在编辑期间读取到整模块；补依赖、固定代码后全部失败项已包含在110项组合中通过。未把分次复测表述为一次全仓全绿。
- 2026-09-10发布验收完成：93ace560已合入main、推送并部署；CI 2752通过/157跳过。九月页面实测483条可跟进，10:59数据库累计579条；待首次分配7924降至7345，重复活动轮次0、新增自动超期0。T0.3完成；DYDATA-90整体继续承接积压处理及72小时观察。


2026-10-09【用户确认】跟进率分母复用24小时有效跟进率分母，仅取消分子的24小时时限；超过24小时退款/关闭且未跟进仍保留0/1。跟进动作衡量指标独立分母不变，主24小时指标及自店核销率不变。指标版本升级v5，历史业务查询重算，保留组织归属。已明确授权修改、合并Git并部署服务器。

### 2026-10-09 恢复10月7日前打榜看板跟进口径（最新用户确认）

用户撤销10月8日起跟进指标口径改造，明确订单量、店均订单量和自店核销率不作修改。仅恢复跟进相关计算：正式分配轮次全部计分母；同轮次同门店未删除人工记录为分子，24小时指标取assigned_at至assigned_at+24h（含边界），跟进率不限24小时。未接通、战败计入；核销不自动计分，退款及关闭不剔除分母。新增跟进动作衡量指标从看板与Excel撤下。保留两家门店名称映射纠正及0061历史名称修正，不改变冻结组织归属。

历史依据为7ab002ec4bc9716c6d8e5e7f88c76c2db79188d5的线上ranking_snapshots实现。使用隔离ranking_legacy_followup模块，保留共享线索生命周期/worker修复；指标版本升级使旧业务快照重算，旧快照不删除。此确认替代之前仅修改辅助指标及导出排行的本地方案。无需数据库新增Schema，无foundation漂移。

验证：相关后端134项、旧规则边界及桌面/移动真实API页面16项通过，前端类型检查和生产构建通过。发布差异限跟进计算/展示/导出及对应测试。服务器安全清理未引用且超过7天的项目镜像后剩余24G，运行服务健康，保留业务数据/卷/备份及回滚镜像。推送、合并、部署已获用户明确授权；发布仍需完整CI、备份、健康检查及线上读回。T0.1整体仍进行中。

本次磁盘治理整合保留 main 的 preoct7 人工跟进口径。口径切换本身不删除旧快照；历史关键版本先归档，普通版本随后按榜单生命周期规则管理。

2026-10-09 磁盘治理发布完成：PR #49 合入 main，08cd3212 已部署，完整 CI 3424 passed / 182 skipped。0062 保护 290 个历史榜单，静态导出验证不增量；备份轮换后磁盘 82%、可用 21.02 GiB。技术验收完成，详见 docs/devlog/20261009_disk_ranking_retention.md；T0.1 保持业务使用验收阶段。
