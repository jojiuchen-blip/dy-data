# dy-data Foundation 变更请求

## S4-FCR-016：完整当月与不完整累计独立可用性

| 字段 | 内容 |
|---|---|
| ID | `S4-FCR-016` |
| 来源 Task | `DYDATA-104 / T3.1 静态首版发布与生产业务验收` |
| 分类 | `GAP` |
| 改动项 | 门店月榜与单店月度分账分别表达当月和累计就绪状态；完整当月正常读取，未完整累计为 null，累计排序/查询/导出继续要求完整前缀。 |
| 原因 | 九月已完整且账单已核验，但混合指标接口无条件依赖八月，导致完整当月也不可用；用户明确授权修复。 |
| 指向代码块 | `apps/api/dy_api/dashboard_publications/finance.py::read_store_ranking`、`read_monthly_settlement`；`period_readiness.py::require`。 |
| 目标 foundation 文件:章节 | `docs/prd/foundation/foundation-api-dy-data/settlement-reporting.md` 门店榜单/月度结算；`billing-invoice.md` 账单单月与累计指标。 |
| 严重度 | 建议；当前运行合同已在 `docs/api/dashboard-publications.md` 明确。 |
| 状态 | 待评审；业务修复已获用户授权，Foundation 正文由 foundation-builder 后续回捞。 |

## S4-FCR-013：有效核销共同前置、费用核销血缘与待确认账单衔接

| 字段 | 内容 |
|---|---|
| ID | `S4-FCR-013` |
| 来源 Task | `T5.7 / DYDATA-87` |
| 分类 | `DRIFT / GAP` |
| 改动项 | 两费用方向均须有效核销；未知/待核销/取消状态不放行；取消核销对两方向产生可追溯调整，费用结果记录核销 ID、时间及门店快照，重核销不得关联历史取消；锁账后恢复采用关联原冻结结果的追加差额。发布前冻结私有来源及空账期，发布与待确认账单生成同事务；待确认账单变化生成新版本，保留旧版本和已确认/开票事实，不在查询时写入、不自动确认或登记发票。来源漂移终止原任务并明确要求新建重算任务，不覆盖冻结审计。单店计算累计与正式确认金额分开命名。 |
| 原因 | 最新用户明确未核销不能计费，要求全链路修复。旧契约允许无核销计推广且取消只冲管理；运行系统存在已发布投影而正式账单生成无调用入口，无法进入确认及登记流程。 |
| 指向代码块 | `apps/worker/settlement.py::_materialize_dual_fee_direction`、`_materialize_direction_verify_cancellation`；`apps/api/dy_api/models.py::SettlementFeeResult`；`tests/test_data_settlement.py`；`apps/api/dy_api/routes/_data.py` |
| 目标 foundation 文件:章节 | `docs/prd/foundation/foundation-glossary-dy-data.md` 双费用；`docs/prd/foundation/foundation-schema-dy-data/settlement-reporting.md` 结果/私有来源包；`docs/prd/foundation/foundation-schema-dy-data/billing-invoice.md` 生成合同；`docs/prd/foundation/foundation-api-dy-data/settlement-reporting.md` 日期/基数；`docs/prd/foundation/foundation-api-dy-data/billing-invoice.md` 账单查询 |
| 严重度 | 阻断 |
| 状态 | 已改（2026-09-09 Foundation 正文已按【用户确认】统一核销月、核销日费率及共同实收，并回捞 0051 血缘、私有来源包、生成和财务保护合同；ai-project-manager 消费点确认）。仅表示文档回捞完成，最终全量/PG/部署/金额验收仍未完成。 |

## S4-FCR-012：财务列表展示已计算但未确认账单

| 字段 | 内容 |
|---|---|
| ID | `S4-FCR-012` |
| 来源 Task | `T5.7 / DYDATA-87` |
| 分类 | `DRIFT` |
| 改动项 | 财务推广、管理列表包含当前已生成但未确认/未提交的账单，以及当前已发布月度投影中尚无正式账单的门店；按门店账期去重，新增只读办理状态，与发票状态分离，不自动锁账。 |
| 原因 | 2026-09-08 用户明确确认分佣计算后财务即应展示门店和金额，不自动确认或开票；原“提交/确认后才展示”不满足新口径。 |
| 指向代码块 | `apps/api/dy_api/routes/dashboard.py::_promotion_finance_collection_query`、`_management_invoice_collection_query`；`tests/test_api_finance_g2.py::test_finance_shows_computed_unconfirmed_statements_without_creating_facts` |
| 目标 foundation 文件:章节 | `docs/prd/foundation/foundation-api-dy-data/billing-invoice.md` 财务列表、汇总与导出 |
| 严重度 | 建议 |
| 状态 | 待评审（业务变更已获用户确认，Foundation 正文待回捞） |

> 本文件记录 S4 实装从真实代码与迁移约束中发现的 Foundation 漂移。条目由 `coding-standards` 追加，由 `ai-project-manager` 裁决并交给 `foundation-builder` 修订；不得在此文件直接替代 Foundation 正文。

## S4-FCR-011：结算重建任务缺少原子抢占与可观测运行态合同

| 字段 | 内容 |
|---|---|
| ID | `S4-FCR-011` |
| 来源 Task | `T5.7 / DYDATA-87 分佣规则发布后的结算重建生产闭环` |
| 分类 | `GAP` |
| 改动项 | 为 `settlement_rebuild` 定义持久化任务的 Worker-only 执行、规则与任务同事务提交、全局单执行槽、原子抢占、租约心跳、分区提交 fencing、失联恢复和终态发布语义：API 只写 `queued`；Worker 以独立短事务提交 `queued -> running` 并持有 fencing token；长任务按有界批次续租，租约过期后最多安全重试 3 次；所有 sparse 分区、ready 与活动指针提交都必须验证未过期 claim；只有活动结算投影发布成功后才写 `success`，发布后进程失联及旧版提前成功记录可由持久事实对账恢复。 |
| 原因 | 旧实现把 30 万级全量结算放进 768MB API 容器的临时 `BackgroundTasks`，进程重启或资源回收后只留下永久 `running`，Worker 又因检测到运行任务而永远跳过；此前仅有原子抢占，仍缺少执行器失联后的恢复和“发布完成才成功”的终态保证。 |
| 指向代码块 | `apps/api/dy_api/routes/fee_admin.py`；`apps/api/dy_api/routes/admin.py`；`apps/worker/settlement_rebuild.py::claim_settlement_rebuild_job`；`apps/worker/settlement_rebuild.py::_settlement_rebuild_claim_transaction`；`apps/worker/settlement.py::build_settlement_sparse_overlay`；`apps/worker/queued_jobs.py::process_queued_settlement_rebuilds`；`tests/test_worker_collection_pipeline.py` 和 `tests/test_settlement_rebuild_postgres.py` 的结算重建租约、并发、重试和恢复用例 |
| 目标 foundation 文件:章节 | `docs/prd/foundation/foundation-api-dy-data.md` 的后台重建任务生命周期；`docs/prd/foundation/foundation-schema-dy-data.md` 的 `job_runs` 状态与并发语义 |
| 严重度 | `高（数据重算可能永久卡住、重复执行或在活动投影发布前误报成功）` |
| 状态 | `待评审` |

## S4-FCR-009：财务页面模板下载与筛选导出缺少正式接口合同

| 字段 | 内容 |
|---|---|
| ID | `S4-FCR-009` |
| 来源 Task | `T5.7 G5 六页财务合同实现与生产放行` |
| 分类 | `GAP` |
| 改动项 | 为推广厂家、管理厂家、基础信息、SAP 确认四类模板以及基础信息、SAP 差异、账单异议导出补充正式下载路径、文件名、表头、鉴权、筛选继承和空结果规则。 |
| 原因 | 冻结页面合同已确认页头下载/导出动作，但 Foundation 只冻结上传/提交与部分 CSV 导出，没有覆盖全部入口；前端不得用浏览器内生成或原型示例行代替正式接口。 |
| 指向代码块 | `apps/api/dy_api/routes/dashboard.py:1107`；`apps/web/src/components/FinanceImportActionPanel.tsx:1`；`tests/test_frontend_finance_contracts.py:1`（G5 新增） |
| 目标 foundation 文件:章节 | `docs/prd/foundation/foundation-api-dy-data/billing-invoice.md §5～§6` |
| 严重度 | `高（阻断对应按钮验收与下载安全证明）` |
| 状态 | `待评审` |

## S4-FCR-008：财务订单列表与导出筛选/快照字段合同不完整

| 字段 | 内容 |
|---|---|
| ID | `S4-FCR-008` |
| 来源 Task | `T5.7 G5 六页财务合同实现与生产放行` |
| 分类 | `GAP` |
| 改动项 | 在管理员订单列表与导出统一补充全文搜索、独立发票状态、独立结算状态、发票提交日期范围、核销日期范围，并返回不可变 `productType` 及冻结合同表头所需正式字段。 |
| 原因 | 当前列表接口把部分管理费结算语义复用到 `invoiceStatus`，缺少 `q`、`settlementStatus` 与 `productType`；页面与导出无法在不复制规则的情况下做到同筛选、同口径。 |
| 指向代码块 | `apps/api/dy_api/routes/dashboard.py:3568`；`apps/api/dy_api/routes/dashboard.py:3619`；`apps/api/dy_api/models.py:1590` |
| 目标 foundation 文件:章节 | `docs/prd/foundation/foundation-api-dy-data/billing-invoice.md §3`；`docs/prd/foundation/foundation-schema-dy-data/billing-invoice.md` 的订单/账单快照章节 |
| 严重度 | `阻断（订单明细列表、汇总与导出不可一致）` |
| 状态 | `待评审` |

## S4-FCR-007：账单异议缺少可恢复的异步检测任务合同

| 字段 | 内容 |
|---|---|
| ID | `S4-FCR-007` |
| 来源 Task | `T5.7 G5 六页财务合同实现与生产放行` |
| 分类 | `GAP` |
| 改动项 | 定义异议检测任务的持久化模型与创建/查询/重试 API，包括 `jobId/status/progress/stage/result/failureReason/startedAt/completedAt/updatedAt/readVersion`；明确自动检测只输出正式事实一致性证据，不自动受理或驳回异议。 |
| 原因 | Owner 已确认“系统检测中 / 查看检测进度”必须是真实异步流程并在刷新后追溯；当前 `settlement_dispute` 只有业务状态和处理结果，没有任务、进度或失败事实。 |
| 指向代码块 | `apps/api/dy_api/models.py:1711`；`apps/api/dy_api/routes/dashboard.py:873`；`apps/web/src/pages/FinanceDisputesPage.tsx:1` |
| 目标 foundation 文件:章节 | `docs/prd/foundation/foundation-schema-dy-data/billing-invoice.md` 的异议章节；`docs/prd/foundation/foundation-api-dy-data/billing-invoice.md §3` |
| 严重度 | `阻断（禁止以前端计时器或不可恢复后台任务冒充正式检测）` |
| 状态 | `待评审` |

> `S4-FCR-006` 在并行主线中存在两个业务域来源，以下按业务域保留原始编号与完整内容，避免合并时丢失任何门禁记录。

## S4-FCR-006（财务）：有效 SAP 生效来源与单条财务矫正合同冲突

| 字段 | 内容 |
|---|---|
| ID | `S4-FCR-006` |
| 来源 Task | `T5.7 G5 六页财务合同实现与生产放行` |
| 分类 | `DRIFT` |
| 改动项 | 明确财务导入 SAP 值及后续单条财务矫正是当前有效 SAP 的唯一财务来源；读接口同时返回门店原值、财务值、当前有效值、操作人、时间、版本和审计；批量与单条写入均采用不可变新版本、乐观锁和幂等。 |
| 原因 | Owner 已书面确认财务导入值成功后直接生效，并允许财务处理单条差异；当前 SAP_CONFIRMATION 校验仍接收 `CONFIRMED/REJECTED` 枚举，而提交代码按 `sapCode` 写入，可能生成空有效 SAP，且门店列表只返回当前 profile type 2。 |
| 指向代码块 | `apps/api/dy_api/routes/dashboard.py:4302`；`apps/api/dy_api/routes/dashboard.py:5223`；`apps/api/dy_api/routes/dashboard.py:6101`；`apps/api/dy_api/models.py:2300` |
| 目标 foundation 文件:章节 | `docs/prd/foundation/foundation-schema-dy-data/billing-invoice.md` 的 `store_finance_profile`；`docs/prd/foundation/foundation-api-dy-data/billing-invoice.md §5` |
| 严重度 | `阻断（有效 SAP 可能为空、来源不唯一或历史不可追溯）` |
| 状态 | `待评审` |

## S4-FCR-010：推广费待开票金额需包含审核不通过金额

| 字段 | 内容 |
|---|---|
| ID | `S4-FCR-010` |
| 来源 Task | `T5.7 G5 六页财务合同实现与生产放行` |
| 分类 | `DRIFT` |
| 改动项 | 将推广费 5 卡固定为推广费总额、已确认金额、待开票金额、已开票金额、审核通过已结算金额，并明确 `待开票金额 = 审核未通过金额 + 账期未开票金额`。 |
| 原因 | Owner 书面裁决覆盖冻结原型旧的“审核未通过金额”独立卡；当前 carry-forward 投影把任一发票分配都视为占用账期，审核不通过后仍可能从待开票中排除。 |
| 指向代码块 | `apps/api/dy_api/routes/dashboard.py:4804`；`apps/web/src/types/dashboard.ts:1556`；`apps/web/src/pages/FinanceFeePage.tsx:1` |
| 目标 foundation 文件:章节 | `docs/prd/foundation/foundation-api-dy-data/billing-invoice.md` 的财务指标与发票投影章节 |
| 严重度 | `阻断（推广费指标与明细口径不一致）` |
| 状态 | `待评审` |

## S4-FCR-006（线索，DYDATA-34）：旧轮次原地转为正式轮次并保留历史身份
## S4-FCR-006：门店开票登记与状态查询契约补充

| 字段 | 内容 |
|---|---|
| ID | `S4-FCR-006` |
| 来源 Task | `T1.1 DYDATA-81 门店端财务页面` |
| 分类 | `DRIFT` |
| 改动项 | 门店开票登记增加服务端日期边界校验；发票列表增加号码精确查询条件并在服务端分页前执行；B02 写操作权限按既有页面权限与门店范围控制，不再额外限定仅门店角色。 |
| 原因 | 用户 2026-08-28 最新明确确认覆盖冲突旧讨论：开票日期不得早于账单确认/锁账日且不得晚于服务器北京时间当前日；发票号要求精确服务端查询；管理员不被角色硬编码禁止登记或处理替换。现有 Foundation 尚未完整冻结这些条件。 |
| 指向代码块 | `apps/api/dy_api/routes/dashboard.py` 的推广费发票列表、登记与生命周期端点；`apps/web/src/api/client.ts`；`apps/web/src/pages/StoreInvoicePage.tsx`；`apps/web/src/pages/StoreInvoiceStatusPage.tsx`；`tests/test_api_store_billing.py` |
| 目标 foundation 文件:章节 | `docs/prd/foundation/foundation-api-dy-data/billing-invoice.md §4`；对应权限与状态流转章节 |
| 严重度 | `高（日期越界、查询语义或角色硬限制会直接改变门店开票结果）` |
| 状态 | `待评审` |

### 已按最新确认实现的保护边界

- 列表查询使用发票号码精确等值条件，先筛选再计算总数与分页；不在浏览器做号码子串过滤。
- 开票日期下界取所覆盖账期的确认时间、账单确认时间和锁账时间中的最晚日期，上界取服务器北京时间当前日期。
- 页面访问与写操作继续经过 B02、门店数据范围和既有操作权限；不以 `role === store` 作为额外业务限制。
- 本条只记录 Foundation 漂移，不修改财务端页面、财务端接口、导航、权限或测试。

## S4-FCR-007：旧轮次原地转为正式轮次并保留历史身份

| 字段 | 内容 |
|---|---|
| ID | `S4-FCR-007` |
| 来源 Task | `DYDATA-34 / T1.1 旧分配引擎全面下线` |
| 分类 | `DRIFT` |
| 改动项 | 旧 `execution_mode=legacy` 轮次不删除、不生成替代 ID，而是在迁移门禁通过后原地改为 `formal`；保留轮次 ID、门店归属、轮次序号、状态、时间及跟进记录引用。现有活动轮次同时关闭自动过期，正式自动分配和自动再分配继续保持关闭。 |
| 原因 | 当前系统尚未正式投入门店生产使用，用户明确不存在需要保留为独立语义的“历史旧轮次”；原地转换可以恢复现有有效线索的可操作性，并避免重建造成归属和跟进历史断链。 |
| 指向代码块 | `alembic/versions/20260831_0046_retire_legacy_clue_rounds.py`；`apps/worker/clue_center.py`；`apps/worker/clue_operability_recovery.py`；`apps/api/dy_api/routes/_data.py` |
| 目标 foundation 文件:章节 | `foundation-delivery-clue-center.md` 交付边界；`foundation-api-clue-center/jobs-security-and-migration.md` 正式重建与迁移章节；`foundation-schema-clue-center/clue_assignment_round.md` |
| 严重度 | `高（直接影响既有线索是否可跟进及历史引用是否连续）` |
| 状态 | `产品裁决已确认；运行实现、可逆迁移与本地门禁已完成，待 Foundation 正文同步` |

### 实现与门禁

- 转换前阻断未知模式、正式命名空间冲突、活动轮次归属/指针异常、同一主档多个活动旧轮次及跟进记录跨表归属不一致。
- 迁移只改变命名空间和活动轮次自动过期开关；不重写主档指针、线索中心投影、门店归属、SLA 时间或跟进记录。
- 迁移保留精确回滚日志；降级只恢复本次转换的轮次及其原始自动过期开关，出现后续正式命名空间冲突时拒绝降级。
- 业务列表、指标、导出、联系方式和跟进只读取 `formal`；`trial` 继续作为隔离证据，不进入经营数据。

## S4-FCR-005：账单响应缺少服务端可确认金额

| 字段 | 内容 |
|---|---|
| ID | `S4-FCR-005` |
| 来源 Task | `T5.7 系统 UAT 与发布验收` |
| 分类 | `GAP` |
| 改动项 | 在门店账单列表与详情响应中补充 `promotionConfirmableAmountCent`、`managementConfirmableAmountCent`，并明确其为确认写接口校验的服务端权威金额。 |
| 原因 | 账单确认接口会扣除活动中异议的冻结金额，并对管理费结果执行不小于零的约束；现有 Foundation 仅返回原始方向净额，前端无法在不复制业务规则的情况下提交必然通过服务端校验的金额。 |
| 指向代码块 | `apps/api/dy_api/routes/dashboard.py` 的 `_statement_confirmable_amounts` 与 `_statement_header_item`；`apps/web/src/types/dashboard.ts` 的 `StoreBillingStatement`；`apps/web/src/pages/StoreSettlementPage.tsx`；`tests/test_api_store_billing.py`；`tests/test_frontend_store_settlement_confirmation.py` |
| 目标 foundation 文件:章节 | `docs/prd/foundation/foundation-api-dy-data/billing-invoice.md §2.1～§2.3` |
| 严重度 | `高（存在活动异议时，缺少该字段会使前端按原始净额确认并收到 422）` |
| 状态 | `待评审` |

### 建议契约

- 两个字段均由服务端按当前账单版本实时返回；前端只展示并原样提交，不自行复制异议状态或金额计算规则。
- 可确认金额等于对应方向净额减去活动中异议冻结金额；管理费结果最低为零。
- 确认写接口与账单读接口必须复用同一计算口径；活动异议、成功确认及无异议场景均需保留 API 回归测试。

## S4-FCR-004：财务导入四模板仍保留旧拆分口径

| 字段 | 内容 |
|---|---|
| ID | `S4-FCR-004` |
| 来源 Task | `T5.5 四类财务导入与更正` |
| 分类 | `DRIFT` |
| 改动项 | 将旧的“推广审核结果、推广结算结果、管理费发票明细、厂家扣款结果”替换为 Linear 正文冻结的“基础信息、推广服务费厂家结果、管理服务费厂家结果、SAP 确认”；管理费发票与扣款合并为同一模板。 |
| 原因 | 旧 SubPRD/Foundation 在正文收敛前形成，和 DYDATA-19 当前 Linear 权威正文冲突；若继续实施会缺失基础/SAP 版本事实并重复管理费导入。 |
| 指向代码块 | `apps/api/dy_api/routes/dashboard.py`；`apps/api/dy_api/models.py`；`alembic/versions/20260821_0034*`～`0036*`；`tests/test_api_finance_imports.py` |
| 目标 foundation 文件:章节 | `foundation-glossary-dy-data.md`；`foundation-schema-dy-data/billing-invoice.md §4～§7`；`foundation-api-dy-data/billing-invoice.md §5` |
| 严重度 | `阻断（旧模板不可作为发布契约）` |
| 状态 | `已改（2026-08-21；Linear 最终四模板、Schema、API、术语、迁移和测试已统一）` |

### 裁决与实现

- Linear 为需求权威，当前正文覆盖旧 SubPRD 和历史评论中的拆分模板。
- 基础信息与 SAP 确认写入 `store_finance_profile` 不可变版本；推广厂家结果按发票号码精确匹配；管理厂家结果按门店与账期原子登记发票及全额扣款。
- 上传和提交分别保留幂等键与规范化请求摘要；同键不同请求返回 409，同内容新键返回无变化。

## S4-FCR-003：推广费发票号码唯一范围与不可变版本冲突

| 字段 | 内容 |
|---|---|
| ID | `S4-FCR-003` |
| 来源 Task | `T5.5 四类财务导入与更正` |
| 分类 | `DRIFT` |
| 改动项 | 将 `promotion_invoice.invoice_number` 的“全历史唯一”改为“仅当前版本唯一”，允许同一张外部发票在状态导入或更正时使用原号码生成 Vn+1，同时通过 `supersedes_invoice_id` 保留版本链。 |
| 原因 | Foundation 同时要求推广费发票和四类财务导入采用不可变新版本，但 §4.1 又把发票号码定义为全局唯一；同号 V2 会直接违反唯一约束，导致外部审核结果无法按版本落库。 |
| 指向代码块 | `apps/api/dy_api/models.py` 的 `PromotionInvoice`；`alembic/versions/20260821_0033_promotion_invoice_version_number.py`；`tests/test_alembic_migrations.py`；`tests/test_api_store_billing.py` |
| 目标 foundation 文件:章节 | `docs/prd/foundation/foundation-schema-dy-data/billing-invoice.md §4.1` |
| 严重度 | `阻断（阻塞推广费审核/结算结果的不可变版本提交）` |
| 状态 | `已改（2026-08-21；Foundation Schema/Delivery、页面说明、模型、迁移与回归已统一为当前版本部分唯一）` |

### 建议裁决

- 发票号码继续标识同一外部发票事实，但只约束一个当前有效版本；历史版本允许重复该号码。
- 新版本仍使用新的 `invoice_id`，并以 `supersedes_invoice_id` 指向上一版本；任何时刻只允许一条同号 `is_current=true` 记录。
- 若后续需要区分“同号状态版本”与“换票版本”，应新增稳定发票链 ID，而不是恢复全历史号码唯一并覆盖旧记录。

## S4-FCR-002：推广费发票跨账期口径冲突

| 字段 | 内容 |
|---|---|
| ID | `S4-FCR-002` |
| 来源 Task | `T5.2 门店确认与推广费发票登记` |
| 分类 | `DRIFT` |
| 改动项 | 统一推广费发票是否可以覆盖多个完整账期，以及对应的数据模型、请求字段和查询展示方式。 |
| 原因 | DYDATA-19 当前正文规定“同一门店、同一开票主体的一张发票可覆盖多个完整账期，并按账期保存独立分配行”；但 Foundation API §4.2 与 T5.2 子计划仍规定 `statementId + statementMonth`、一门店一账期一张有效发票、不得跨账期。两种口径不能同时实现。 |
| 指向代码位 | `apps/api/dy_api/models.py` 的 `InvoiceRecord` 当前按 `store_id + statement_month + fee_direction` 建模；尚未开始 `POST /api/v1/promotion-invoices` 写入实现。 |
| 目标 foundation 文件:章节 | `docs/prd/foundation/foundation-api-dy-data/billing-invoice.md §4.1–4.2`，以及对应 Schema / SubPRD 发票分配规则。 |
| 严重度 | `阻塞（仅阻塞推广费发票接口 #29–#30；不阻塞账单读取与费用确认 #23–#25）` |
| 状态 | `已改（2026-08-21；Foundation Schema/API/Delivery 已按 DYDATA-19 当前正文收敛）` |

### 裁决与实现边界

- 采纳 Linear 当前正文的“可跨多个完整账期 + 账期分配行”。新增发票—账期分配实体；“一个账期不得拆分多张发票”解释为每个账期只能被一个当前有效分配覆盖。
- 推广费 `POST /api/v1/promotion-invoices` 以发票主记录和完整账期分配集合原子写入；每一行分配必须等于该账期当前有效推广费确认金额，全部分配严格等于发票金额。
- Foundation 正文的单账期 API 契约需由 `foundation-builder` 按本条更新；当前工作树已有未提交 Foundation 文档修改，T5.2 实现不直接覆盖这些修改。

## S4-FCR-001：补齐月度账单不可变版本模型

| 字段 | 内容 |
|---|---|
| ID | `S4-FCR-001` |
| 来源 Task | `T5.1 财务闭环 Schema 与领域地基` |
| 分类 | `GAP` |
| 改动项 | 在 `settlement_statement` 明确定义账单版本号、当前版本标识、版本来源/替代关系及“门店 + 账期仅一个当前版本”的部分唯一索引；移除“门店 + 账期全历史唯一”的旧约束；把账单来源项从全局唯一调整为“账单版本内唯一”，并同步迁移、API 字段和验收说明。 |
| 原因 | SubPRD 2 与 DYDATA-19 API 已要求 `versionNo/isCurrent`、历史版本查询以及异议成立后生成新账单版本；但当前 Foundation Schema §4 仍保留 `uk_settlement_statement_store_month (store_id, statement_month)` 且未定义版本字段，运行模型也因此无法同时保存 Vn 与 Vn+1。 |
| 指向代码块 | `apps/api/dy_api/models.py`；`alembic/versions/20260821_0029_version_settlement_statements.py`；`tests/test_data_schema.py`；`tests/test_alembic_migrations.py` |
| 目标 foundation 文件:章节 | `docs/prd/foundation/foundation-schema-dy-data/settlement-reporting.md §4`；`docs/prd/foundation/foundation-api-dy-data/billing-invoice.md §2.1～§2.3、§3.3` |
| 严重度 | `阻断` |
| 状态 | `已改（2026-08-21；兼容迁移、Schema/API 契约和专属回归均已完成）` |

### 验收口径

- 同一 `store_id + statement_month` 可永久保留多个账单版本，但只能有一个 `is_current=true`。
- `statement_id` 继续作为每个不可变版本的业务 ID；账单行、来源项、确认、异议和发票均精确引用该版本。
- 新版本原子切换当前指针，旧版本及旧确认不可删除；并发切换使用读取版本并返回 409。
- 迁移必须兼容既有账单：历史行回填 `version_no=1`、`is_current=true`，移除旧唯一约束后创建版本唯一约束和当前版本部分唯一索引。
- `settlement_statement_entry` 的来源唯一键包含 `statement_id`，允许 Vn+1 重新快照 Vn 的不可变来源，同时禁止同一版本内重复来源。

### 裁决与实现

- 2026-08-21：用户确认采纳。本次只新增 `20260821_0029` 前向兼容迁移，不修改任何历史迁移文件。
- 已实现 V1 回填默认值、版本唯一约束、当前版本部分唯一索引、版本来源关系与账单版本内来源唯一键；测试覆盖 V1 升级、Vn+1 追加、来源复用和第二个当前版本冲突。

## S4-FCR-014：退款上游枚举、金额语义与历史覆盖关系

| 字段 | 内容 |
|---|---|
| ID | `S4-FCR-014` |
| 来源 Task | `unified-dashboard-publications / T1.1` |
| 分类 | `DRIFT / GAP` |
| 改动项 | 区分官方退款发起来源和内部部分/全额范围；补齐退款金额单位、实收基数扣减及主单/子单/次卡粒度，定义原券累计退款与迟到事件的覆盖证据。 |
| 原因 | 2026-10-20 官方 schema 证明 refund_type 为发起来源；现实现误当 1=部分、2=全额。单位尚无该接口的明确契约。另已复现券快照先扣款、事件迟到后重复扣减，重放需阻断已有财务结果。 |
| 指向代码位 | `apps/worker/collectors/refunds.py`、`apps/worker/settlement.py::_materialize_refund_adjustments`、`apps/api/dy_api/models.py::DouyinRefundEvent` |
| 目标 foundation 文件:章节 | `foundation-schema-clue-center/raw_douyin_refund_record.md`、`foundation-schema-dy-data/product-rule-source.md §9`、`foundation-schema-dy-data/settlement-reporting.md §0`，以及退款采集 API 与双费用退款调整契约。 |
| 严重度 | 阻断未经验证的退款回填及完整业务基线验收。 |
| 状态 | 待补证及 foundation-builder 修订；S4 仅落实失败关闭与安全预演，不宣称金额或历史覆盖已核准。 |

证据与恢复边界见 [退款证据与受控恢复](../../api/refund-evidence-recovery.md)。不得用内部枚举反向解释上游字段、默认单位、改任务终态或批量重算来填补契约缺口。

## S4-FCR-015：结算账号与渠道范围持续生效

| 字段 | 内容 |
|---|---|
| ID | `S4-FCR-015` |
| 来源 Task | `DYDATA-104 / T1.1 自然月运行与结算链自动维护` |
| 分类 | `DRIFT / GAP` |
| 改动项 | 范围规则按账号、渠道独立构成生效月份时间线，沿用不晚于业务月的最新版本，支持从新生效月明确停用；不将旧启用规则复制到每个月。 |
| 原因 | 用户 2026-10-20 明确确认持续沿用，直到修改或停用，历史已确认账单不追溯；原代码只匹配指定月份，且写接口只能启用，无法承接后续月份。 |
| 指向代码块 | `apps/worker/settlement.py::_match_scope_rule`；`apps/api/dy_api/routes/fee_admin.py::create_settlement_scope_rules`；`apps/api/dy_api/schemas.py::SettlementScopeRuleCreateRequest`。 |
| 目标 foundation 文件:章节 | `foundation-schema-dy-data/product-rule-source.md` 范围规则；`foundation-api-dy-data/billing-invoice.md` 月结与账单保护；范围配置接口对应章节。 |
| 严重度 | 高；直接决定未来月份账号与渠道是否参与结算。 |
| 状态 | 用户已确认；S4 实现与验证中，Foundation 正文待同步。 |

裁决边界：先选择最新版本再判断启停，禁止跳过停用记录回退到旧启用。未提交渠道保持其独立时间线；同月唯一和不可变历史版本保持。缺省启用请求继续兼容既有幂等记录，显式停用参与请求指纹。账单确认、开票和付款仍由人工操作。无需结构迁移或规则逐月回填；读取语义随代码发布，回滚代码可恢复旧匹配方式，已生成账单和规则版本不得删除或覆盖。

## S4-FCR-017：参与分佣展示类型与历史财务类型分离

| 字段 | 内容 |
|---|---|
| ID | `S4-FCR-017` |
| 来源 Task | `DYDATA-104 / T3.1 静态首版发布与生产业务验收（2026-10-30 新增要求）` |
| 分类 | `DRIFT / GAP` |
| 改动项 | 按准确 SKU 及已发布生效的正费率历史规则确定参与集合，明确售后官方保留、其他参与项精诚养车；区分当前展示 `productType` 与不可变 `snapshotProductType`，统一结算元数据、聚合和明细/导出，保留独立打榜。 |
| 原因 | 用户已确认的参与集合不限于旧精诚 scope；只改商品档案或下拉名称无法修正旧快照及已发布分析，且会混淆展示分类与历史财务事实。 |
| 指向代码块 | `apps/api/dy_api/commission_classification.py:28`；`apps/api/dy_api/dashboard_publications/commission_types.py:45`；`apps/api/dy_api/dashboard_publications/sources.py:57`；`tests/test_commission_authority_query_postgres.py:165`。 |
| 目标 foundation 文件:章节 | `docs/prd/foundation/foundation-glossary-dy-data.md` 的 2026-10-30 增量；`docs/prd/foundation/foundation-schema-dy-data/product-rule-source.md §2026-10-30 参与SKU类型与原财务类型`；`docs/prd/foundation/foundation-api-dy-data/sku-fee-admin.md §2026-10-30 分佣展示类型增量`。 |
| 严重度 | 阻断；旧分类来源及发布版本不一致会使筛选、金额集合与明细不一致。 |
| 状态 | 已采纳（主入口依据 2026-10-30 用户确认接管增量，候选正文已回捞；最终集成检查、生产预热/部署与业务验收尚未完成）。 |

无正式参与证据的商品单列，不以类型改名纳入分佣。新版分析使用 `commission-product-type-v3`；原金额、账单/发票快照与独立打榜不回写。性能优化只复用同一权威来源，旧默认财务查询 SQL 逐字符保持；该事实及生产只读查询结果见[性能验证](../../verification/dydata-104-oct30-authority-query-performance.md)，不能替代生产发布。

## S4-FCR-018：中文财务模板、正式更新计数与 SAP 确认来源

| 字段 | 内容 |
|---|---|
| ID | `S4-FCR-018` |
| 来源 Task | `DYDATA-104 / T3.1 静态首版发布与生产业务验收（2026-10-30 新增要求）` |
| 分类 | `DRIFT / GAP` |
| 改动项 | 四类模板默认中文 XLSX，数据、虚构示例与说明分表并明确解析规则；兼容旧英文列与旧基础资料状态列。补充整批变更/写入计数、提交后正式记录回读及同 SAP 基础资料版本的准确确认来源继承。 |
| 原因 | 用户要求模板与模块中文化、移除基础资料 SAP 确认状态列且导入完整生效；原基础资料同 SAP 导入会清空确认元信息，新行未 flush 时状态更新遗漏，旧单条 SAP 更正的证据也不能伪造为厂家确认字段。 |
| 指向代码块 | `apps/api/dy_api/finance_import_templates.py:80`；`apps/api/dy_api/finance_import_templates.py:110`；`apps/api/dy_api/routes/dashboard.py:2199`；`apps/api/dy_api/routes/dashboard.py:7976`；`apps/api/dy_api/routes/dashboard.py:10705`；`tests/test_finance_sap_resolution_lineage.py:98`。 |
| 目标 foundation 文件:章节 | `docs/prd/foundation/foundation-glossary-dy-data.md` 的 2026-10-30 增量；`docs/prd/foundation/foundation-schema-dy-data/billing-invoice.md §2026-10-30 资料来源、处理计数与自动确认增量`；`docs/prd/foundation/foundation-api-dy-data/billing-invoice.md §2026-10-30 中文模板、导入完整更新与逾期确认`。 |
| 严重度 | 阻断；误导入样例、丢失确认依据或虚报处理成功会改变财务资格或掩盖未写入记录。 |
| 状态 | 已采纳（主入口依据 2026-10-30 用户确认接管增量，候选正文已回捞；最终集成检查、实际生产下载及业务验收尚未完成）。 |

新增/更新/不变/失败/预览不可用互斥合计 `totalRows`；`writtenRowCount/pendingRowCount` 为另一处理维度，不将上传有效行当正式写入。来源回溯仅沿成功行 `_previewProfileId` 或撤销 `previous_target_record_id`，限定同店、同类型、同 SAP、版本下降且非 tombstone；确认时间取原正式来源而非后来资料导入时间。独立 SAP 确认与历史消费保护保留，不新增表或列。专项证据见[财务导入验证](../../verification/dydata-104-oct30-finance-imports.md)。

## S4-FCR-019：逾期自动确认、显式暂停与开票金额分配组

| 字段 | 内容 |
|---|---|
| ID | `S4-FCR-019` |
| 来源 Task | `DYDATA-104 / T3.1 静态首版发布与生产业务验收（2026-10-30 新增要求）` |
| 分类 | `DRIFT / GAP` |
| 改动项 | 补充上海次月 7 日 00:00 起的常规逾期自动确认及晚生成补偿；以当前版本、完整来源、费用方向和精确预演 hash 判定。通过追加审计保存方向暂停/解除及幂等收据；开票页使用显式账期与正式 `promotionInvoiceSummary/requiredStatementIds` 分配组。 |
| 原因 | 原实现缺常规逾期扫描；开票页忽略 URL 账期且无关历史月失败会牵连当前组金额。仅有未确认账单数量不能证明可补执行资格，亦不能将自动确认扩为登记发票或付款。 |
| 指向代码块 | `apps/worker/billing_auto_confirmation.py:71`；`apps/worker/billing_auto_confirmation.py:328`；`apps/worker/billing_auto_confirmation.py:435`；`apps/worker/billing_auto_confirmation.py:507`；`apps/web/src/pages/StoreInvoicePage.tsx:167`；`apps/web/src/pages/StoreInvoicePage.tsx:247`。 |
| 目标 foundation 文件:章节 | `docs/prd/foundation/foundation-glossary-dy-data.md` 的 2026-10-30 增量；`docs/prd/foundation/foundation-schema-dy-data/billing-invoice.md §2026-10-30 资料来源、处理计数与自动确认增量`；`docs/prd/foundation/foundation-api-dy-data/billing-invoice.md §2026-10-30 中文模板、导入完整更新与逾期确认`。 |
| 严重度 | 阻断；关系当前账单确认资格、待决保护及开票金额，不得以时间逾期绕过来源/版本校验。 |
| 状态 | 已采纳（主入口依据 2026-10-30 用户确认接管增量，候选正文已回捞；最终集成检查、正式逐账单预演/补执行及生产页面验收尚未完成）。 |

本条按最新用户确认补充早期“账单确认均人工”的历史描述，仅适用于满足本条条件的逾期方向。`BILLING_AUTO_CONFIRM_ENABLED` 默认 false，初次启用前核对未补费及保护清单并登记必要 hold；人工已确认、争议、锁账、来源不齐、版本变化和显式暂停均继续保护。重放主动回滚且零写入；正式提交保留 SQL/总事务预算、延迟约束检查及最终 seal。不得补录暂停 22 券或将三组受保护金额视为已批准更正，不自动登记发票/付款。执行与回滚入口见[运行合同](../../ops/billing-auto-confirmation.md)；373 券与 8/9 月发布收尾仍独立未完成。


## S4-FCR-020：仅发布CLI完整资源观察预算

| 字段 | 内容 |
|---|---|
| ID | `S4-FCR-020` |
| 来源 Task | `DYDATA-104 / T3.1 8/9月仅发布收尾（2026-10-31实际入口拒绝）` |
| 分类 | `DRIFT / GAP` |
| 改动项 | 将CLI默认观察预算推导为覆盖正式recovery+stable及采样裕量、至少900秒；显式范围0..1800，超上限配置明确拒绝；短预算仍可安全拒绝。 |
| 原因 | 新monitor按既有策略从protected开始，默认180+600秒后才ALLOW，旧CLI默认90/最大600秒不足以覆盖完整观察；重新启动不能跳过保护。 |
| 指向代码块 | `scripts/ops/publish_settlement_authority.py::_default_admission_wait_seconds/main`；`tests/test_settlement_publication_cli_resource_wait.py`。 |
| 目标 foundation 文件:章节 | `docs/prd/foundation/foundation-api-dy-data/settlement-authority.md §3`；`docs/prd/foundation/foundation-delivery-dy-data.md` 本次增量一致性记录。 |
| 严重度 | 阻断既有正式运维发布入口的正常资源入场。 |
| 状态 | 已采纳（主入口在104已授权修复范围接收技术预算缺口，候选参数合同已同步；不新增业务规则或数据库结构，生产仍独立验收）。 |

不更改资源策略、初态、恢复/稳定阈值、采样、心跳归属、正式服务或源hash，不关闭guard或增加自动重试。短预算和持续不健康必须0服务调用。真实策略配受控测试时钟证明完整780秒后才准入；测试时钟不用于生产。证据见[CLI入场验证](../../verification/dydata-104-oct31-publication-cli-admission.md)。

## S4-FCR-021 十一月资格与期初依据

| 字段 | 内容 |
|---|---|
| ID | `S4-FCR-021` |
| 来源 Task | `DYDATA-104 / T3.1` |
| 分类 | GAP |
| 改动项 | 记录已审批账期采用次日完整账号导出和零期初的受控入口及审计。 |
| 原因 | 11 月末采集失败后，用户确认以当前完整名单处理 11 月，并按单月计算。 |
| 指向代码块 | `apps/worker/standalone_month_close.py::register_standalone_month_close`、`apps/worker/monthly_statement_balances.py::freeze_statement_balances` |
| 目标 foundation 文件及章节 | `foundation-api-dy-data/settlement-authority.md` §1、`foundation-schema-dy-data/account-qualification.md` §6 |
| 严重度 | 建议 |
| 状态 | 待评审 |

## S4-FCR-022 日名册完整留档与订单渠道依据

| 字段 | 内容 |
|---|---|
| ID | `S4-FCR-022` |
| 来源 Task | `DYDATA-125 / T1.1、T1.2` |
| 分类 | DRIFT |
| 改动项 | 一份成功观察同时关联兼容昵称索引和完整名册证据。凭据记录完整名册摘要、相邻成功观察、可核实的变更及发现日期。月结取原始成交渠道，同时把原字段纳入复算指纹。 |
| 原因 | 当前基础文档只描述两列日快照。实际实现已有完整名册留档、变更和原始渠道依据。 |
| 指向代码块 | `apps/worker/sale_identity.py::capture_daily_roster`、`apps/worker/month_close.py::_calculation_inputs_digest`、`apps/worker/settlement.py::_materialize_dual_fee_direction` |
| 目标 foundation 文件及章节 | `docs/prd/foundation/foundation-schema-dy-data/account-qualification.md` §5、§6 |
| 严重度 | 建议 |
| 状态 | 待评审 |

## S4-FCR-023 全国门店月榜单月分佣读数

| 字段 | 内容 |
|---|---|
| ID | `S4-FCR-023` |
| 来源 Task | `DYDATA-131 / T1.1、T1.2` |
| 分类 | DRIFT |
| 改动项 | 将月榜的月度分佣发布、接口字段、渠道、金额日期和展示独立性增补到基础接口与 Schema。 |
| 原因 | 旧基线用累计金额和旧排序。当前月榜使用已经核验的券级基数与单月实际推广费。 |
| 指向代码块 | `apps/api/dy_api/dashboard_publications/commission_monthly.py`、`apps/api/dy_api/routes/dashboard.py::store_commission_ranking` |
| 目标 foundation 文件及章节 | `docs/prd/foundation/foundation-api-dy-data/settlement-reporting.md` §1、`docs/prd/foundation/foundation-schema-dy-data/settlement-reporting.md` |
| 严重度 | 建议 |
| 状态 | 待评审 |

## S4-FCR-024 历史财务登记

| 字段 | 内容 |
|---|---|
| ID | `S4-FCR-024` |
| 来源 Task | `DYDATA-141 / T1.1` |
| 分类 | DRIFT |
| 改动项 | 记录历史财务登记表、全门店权限及读写接口。 |
| 原因 | 当月登记金额与开票流程分开，保留历史原表依据。 |
| 指向代码块 | `apps/api/dy_api/finance_registration.py`、`apps/api/dy_api/routes/dashboard.py::register_finance_fees` |
| 目标 foundation 文件及章节 | 财务模块 API 与 Schema，见 `docs/api-contract.md` 的历史财务登记章节。 |
| 严重度 | 建议 |
| 状态 | 待评审 |
