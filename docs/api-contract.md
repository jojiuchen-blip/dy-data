# dy-data API 契约索引

> 当前运行契约以 `apps/api/dy_api/routes/`、Pydantic schema、依赖和测试为准。双费率、商品同步和双费用结算契约见 [Foundation API 设计](prd/foundation/foundation-api-dy-data.md)；T3.1 已实现结算筛选、榜单、单店分账、订单费用明细与同口径导出，生产迁移和端到端发布验收仍以 T4.1 结果为准。

## 1. 基础约定

### 线索日报的商品与权限范围（DYDATA-149）

[DYDATA-155](https://linear.app/keith-lim/issue/DYDATA-155) 双图版复用原发送和机器人接口。全门店管理员读取日报时，`preview.mode=image` 表示中心、大区双图，`parts` 按发送顺序提供图名，`digest` 覆盖两图内容、目标、版次及内嵌资源。旧版仍返回文字段。企微预览在续发时可独立锁定原版，发送时使用 `preview.revision`，邮件始终使用 `report.revision`。

`GET /api/v1/admin/clue-daily/poster` 仅全门店范围管理员可用。必填 `report_date`、`target`、`revision`、`digest`、`part`（1 中心、2 大区）。返回禁止缓存的 JSON，`data.html` 为沙箱内展示的静态文档，带账号、日期、目标、版本、摘要及序号供核验。失效返回 409，越权返回 403。浏览不投递。发送回执按 `part` 区分，详见[核对和补发说明](api/clue-daily.md)。

`product_scope=jingcheng` 固定使用指标看板的商品分区。激活率按范围内所有有效门店统计。管理员及最高管理员可进入 D11。指定范围管理员仅读取自己所辖门店及重算的组织汇总、排名和负责人，返回中不含全国比较基线、推送正文、回执及机器人信息。名单、群配置与发送仅限全门店管理员。

`GET /api/v1/admin/clue-daily/recipients` 仅核对昨日有新分配的门店。`data.mail.ranking` 包含邮箱核对通过的门店 ID `store_id` 及本次名次 `rank`，无样本为 `null`。`data.mail.total` 为同范围的汇总。全部未匹配时排名为空，不生成正文。`issues` 只供核对，门店与管理人员邮箱只从核对通过的门店提取。区域激活按所有有效门店统计，展开的未激活门店不受邮箱和昨日下发筛选限制。组织跟进按精诚养车分区汇总，不因邮箱缺失而减少。邮件跟进榜及其合计、密送名单才使用核对后的门店范围。

新版日报提供 `snapshot_at`、`centers`、`districts`、`regions` 及门店级激活、昨日下发进度、跨日待办、同批跟进及有效轮次内自店核销数据。新增 `GET /api/v1/admin/clue-daily/owners`，同收件接口按发报日、版本和发布 ID 校验，返回大区督导及区域负责人姓名。收件接口 `mail.owners` 使用相同路径映射。姓名不进入持久化快照或企微正文。详见[线索日报说明](api/clue-daily.md)。

### 每日分佣预估（DYDATA-142）

`GET /api/v1/daily-commission/{view}` 只读静态结果。视图 `store/details/ranking` 分别校验 B02/B03/B01，`promotion/management/finance` 分别校验 FIN01/FIN02/FIN03，`status` 校验 D10。必填 `month`，单店必填 `storeId`。支持明细日期 `day`、方向 `direction`、商品类型 `productType`、搜索 `q`、`sort`、分页 `page/pageSize` 和固定版本 `publication_id`。每次按当前授权过滤，越权 403，失效版本 410。列表的日期筛选不改变当月汇总。金额均为分。

`status` 分为 `pending`、`estimate`、`formal`。预估返回 `through`、`rosterAt`、`totals` 及分页列表。以 `meta.publication` 标注版本、来源截至时间及发布时间。管理视图只返回进度和汇总。详见[日常预估](api/laike-month-close.md)。

### 正式账单账期与生成时间（DYDATA-104）

`GET /api/v1/store-settlements` 列表项和 `GET /api/v1/store-settlements/{statement_id}`
返回 `month` 与 `createdAt`，分别取正式账单保存的业务账期和创建时间。
页面将二者分别展示。`firstVisibleAt`、`confirmationDueAt` 和各费用方向的
`confirmedAt` 继续分别表示首次可见、最早自动确认及实际确认时间。
确认、开票、结算后，原账单金额、明细及创建时间仍按同一账单版本回查。

### 商品同步执行归属（DYDATA-104）

`POST /api/v1/admin/product-sync-runs` 在 `priority_daily` 模式提交原有排队任务，
由正式 worker 按重任务、资源及配额门禁消费，保留请求的任务 ID 与 FULL/INCREMENTAL 模式。
其他调度模式继续原 API 后台回调。现有鉴权、幂等键、冲突及 QUEUED 响应合同保持，
执行进度和最终结果通过对应任务查询接口读取。

### 商品同步失败取证（DYDATA-104）

现有 `GET /api/v1/admin/product-sync-runs/{sync_run_id}` 在 `data` 中增加
`lookupDiagnostics`。沿用现有管理员鉴权；没有诊断的旧任务、成功任务或非
Product ID查询失败返回 `null`，不增加新面板，也不回传整个metadata或原始响应。
新字段仅记录对应run的失败证据，不能用后续run恢复或代替旧run未保存的身份。

- `version=1`、`kind=product_id`；`batchProductIds`是首个失败批次的精确请求ID，
  `pendingProductIds`是本批最终未通过Product ID响应校验的ID，两者最多10项。
- `frozenProductCount`是全状态列表结束后冻结的缺口集合大小，`batchOffset`是
  本批在其排序集合中的零基偏移；`batchMissingCount`仅是本批未解析数量。
  任务结束时的 `unvisitedProductCount` 表示冻结清单中实际未遍历的商品数。
  `remainingProductLookupCount` 汇总所有已遍历批次的未解析商品和仍未遍历的商品。
  每批质量记录保留请求当时的准确 ID、响应摘要和该批结果。单批空 SKU 或部分返回耗尽重试后继续遍历，已核验的档案进入历史记录。整次仍有缺口时保持失败状态，现行主档与上一次完整成功时间保持原值。
- `attempts`最多3项，保留实际已有尝试：`attempt`、当次
  `requestedProductIds`、`responseReceived`、`returnedProductCount`、
  `productsShapeValid`，以及最多10个已请求产品的`products[{productId,skuCount}]`。
  SKU数量是响应行数摘要，不替代合法性校验；未知返回ID不作为自由文本输出。
  `errorCodes`只允许`response/data/extra/base`位置的整数错误码，缺失不冒充0。
  客户端未向适配器返回响应时`responseReceived=false`（包括传输、额度或客户端
  校验失败），这不证明平台未收到请求；不伪造平台响应、错误码或额外尝试。
- 同一白名单诊断保存在任务metadata的`lookup_diagnostics`及对应DQI的
  `raw_context_json.lookup_diagnostics`，不保存token、header、owner、价格、商品名、
  上游自由文本或完整payload。失败继续保留旧目录及历史；不放宽完整性、配额、
  重试或批大小。`affectedSkuSample`仍只来自已保存的SKU历史，不能当作失败请求ID。

### 管理员能力、范围与导出元数据（DYDATA-105，候选实现）

- 对外角色统一为 `admin` / `store`，旧 `highest_admin` 兼容读取并迁移为 `admin`。管理员固定拥有全部页面；数据范围继续由 `store_scope_mode`、门店集合和组织范围决定，角色合并不扩大数据范围。
- 当前身份返回 `can_manage_accounts` 与 `can_manage_global_settings`。全部门店范围管理员可管理全部账号、角色默认值和全局配置；受限管理员只能新增或变更完全属于自身范围的门店账号，不能管理管理员或扩大授权。账号无删除接口。旧 `is_highest_admin` 仅兼容表示全局管理能力。
- 账号变更在 PostgreSQL 事务锁后重新校验操作者和目标；最后一名有效的全部门店范围管理员不可被降级、停用或收窄为受限范围。迁移保留密码、状态、门店及组织绑定，审计旧角色和页面覆盖，递增会话版本并要求旧凭据重新认证。含账号历史的迁移不支持猜测式降级恢复。
- SKU、角色默认权限、商品可见性、同步与全局重算使用全局能力门禁；受限管理员可读取同步摘要，运维详细控制接口仍限定全局能力。规则发布成功与随后列表刷新失败分别反馈；业务错误保留错误码和请求编号。
- CSV 的 `X-Export-Filters` 仅为有界提示，不作为审计或权限依据：不返回内部 `scope_store_ids`、`organization_store_ids` 或分页；集合只返回数量；以 ASCII JSON 编码，最多 1024 字节，超出则返回省略标记。实际查询及导出仍重验完整授权条件。财务订单中文筛选可以导出；SAP 差异候选集超过上限返回 413 `EXPORT_LIMIT_EXCEEDED`，不返回截断文件。
- 管理费厂家结果再次上传相同内容，且原导入行对应的发票仍为当前有效版本时，返回 `NO_CHANGE`；权限、格式与变更内容校验继续执行。`NO_CHANGE` 批次不能再次提交生成发票。

### 完整月度与未完整累计分开读取（DYDATA-104，2026-10-21）

门店榜单与单店月度分账新增 `data.periodAvailability`（`monthlyReady/cumulativeReady/incompleteMonths`）。当月完整时可独立展示当月金额；历史前缀未完整时累计金额/计数为 `null`，页面显示暂不可用。累计查询、累计排序及财务累计导出仍失败关闭，不把缺数据解释为零。详情见[静态发布账期契约](api/dashboard-publications.md#完整当月与未完整累计分别展示dydata-1042026-10-21)。

### PDCA 只读事件快照（2026-09-28，本地实现，未部署）

新增 `GET /api/v1/admin/pdca-source-snapshots` 及同路径 `/{snapshot_id}` 分页，契约
`pdca-event-evidence-v2`。最高管理员、数据库只读事务、有限内存快照；原
`pdca-source-observation-v1` 保留。完整水位和通用实收语义未核准，
`publishable=false`。字段、schema、合成样例和达到正式验证的最小下一步见
[PDCA事件快照契约](api/pdca-event-snapshot.md)。

### 打榜源证据归属字段（2026-09-11）

打榜看板查询遇到数据库执行失败时返回HTTP503及`RANKING_QUERY_UNAVAILABLE`，提示稍后重试或缩短日期范围，不返回SQL、连接信息或参数；业务校验错误仍为422。

`GET /api/v1/admin/ranking-source-evidence` 的观察契约升级为
`ranking-source-observation-v2`，仍仅最高管理员可用，保留最长 7 日、最多
500 行、游标绑定查询上下文和只读约束。旧版本游标不可跨版本复用。

- `orders.owner_name_key`：原始订单归属账号名称的 SHA-256 匹配键，可空。
- `accounts.account_name_key`、`bindings.account_name_key`：账号昵称的同算法匹配键，可空。
- `bindings.source_account_name_key`：绑定表另一个账号名称 `account_name` 的同算法匹配键，可空；用于核验现有归属解析器的第二个精确名称，不改变归属规则。未包含此字段的旧导出不能视为完整名称归属核验。
- 名称按原文精确比较，不转换大小写、不模糊匹配；空值、空字符串和全空白返回 null。
  匹配键不是匿名化保证，也不证明门店归属；相同昵称跨门店、有失效绑定或冲突时不得自动归属。
- `bindings.source_bind_start_time`、`source_bind_end_time`：原始绑定起止值，未提供返回 null，
  保留 0；不擅自推断单位、开放区间或历史有效状态。
- 名称原文、完整 raw_payload、手机号和跟进正文不返回。接口不修改订单、绑定或结算逻辑。


### 财务已计算账单展示增量（DYDATA-87，2026-09-08 用户确认）

- `/admin/finance/invoices` 及导出以当前已生成账单为基础，推广与管理方向均保留尚未确认、尚未提交发票的行；不存在的发票字段返回空值，不创建确认或发票事实。
- 尚无 current 正式账单的门店账期，读取当前已发布月度投影补充展示；请求固定活动代次，遵守继承分区、删除标记与商品可见性，不回退到过时汇总。该行 `statementId`、发票字段为空，不自动锁账；有 current 正式账单时优先正式账单，避免重复统计。
- 没有活动发布代次时不展示裸旧汇总表中的未出账金额；已有正式账单仍正常展示，历史正式事实不受影响。
- 新增只读 `processingStatus`：`PENDING_STATEMENT`（待生成账单）、`PENDING_CONFIRMATION`（待确认）、`PENDING_SUBMISSION`（已确认待提交）、`SUBMITTED`（存在当前有效发票事实）。`status` 仍为原发票状态，不冒充办理状态。列表先展示待生成账单，再展示正式账单；两部分共用分页总数。
- `/admin/finance/summary` 与列表、导出保持相同账期、搜索和门店权限范围；未确认金额计入总额，不计入已确认、待开票或已开票金额。管理费“待开票”筛选仍要求真实确认。
- 发票历史、作废/替代、金额、确认、开票和厂家导入流程不变；自动展示并不自动执行业务动作。

- API 前缀：`/api/v1`。
- 会话：Web 请求携带会话 Cookie；业务接口默认需要登录。
- 授权：普通业务接口校验当前用户和门店范围；`/admin/*` 分别校验管理员身份、数据范围与全局管理能力。
- 响应：业务成功响应沿用 `{ data, definitions?, meta }`，具体字段由对应 schema 定义。
- 错误：使用 HTTP 状态和结构化详情表达认证、授权、输入和服务错误；前端不得只判断一个自定义成功码。
- 时间、金额、ID 和状态口径以 schema、模型和数据库字段为准，变更时必须同步测试和前端类型。

## 2. 认证

前缀：`/api/v1/auth`

- `POST /login`
- `GET /me`
- `POST /logout`
- `POST /change-password`
- `POST /activation-status`
- `POST /initialize`
- `POST /reset-password`

账号激活和忘记密码统一使用 `external_account_id`（账户所属 ID）与 `poi_id`（所属账户关联 POI ID）核验。`POST /activation-status` 保留状态 `invalid`、`ready` 或 `activated`，增加可空的 `reason_code` 和 `certification_status`。准入证据仍为双 ID 对应的门店映射，加认证成功的同记录子机构绑定，或该账户 API `active/status=1/account_type=10或20` 绑定。

`reason_code` 为 `identity_not_matched`、`store_disabled`、`account_disabled`、`account_type_unsupported`、`certification_not_successful` 或 `verification_unavailable`。双 ID 未匹配不透露门店存在性或正确 POI；匹配后才返回资格原因。认证失败展示相关子机构最新记录的受控中文状态，无可识别状态返回“未知”；历史失败记录不覆盖符合现行准入规则的成功证据。停用账号禁止通过自助激活恢复。

激活与密码重置最终提交重新执行同一核验，失败时 HTTP 401 的 `detail` 包含 `code=activation_verification_failed` 和上述状态字段。前端统一展示“当前子机构账号认证状态为‘{状态}’。认证状态刷新可能有延迟，若抖音来客显示‘已激活’，请半个小时后再尝试激活。”半小时为重试建议，不保证同步完成；未知原因不得被描述为 ID 错误。

`POST /initialize` 在双 ID 复核成功后设置账号名和密码；`POST /reset-password` 只允许已激活、状态正常的门店账号修改密码，并保留原账号名和门店范围。生产环境不得启用测试认证模式。

## 3. 经营与结算

前缀：`/api/v1`

- `GET /meta/filters`
- `GET /dashboard/store-ranking`
- `GET /commission-rules/summary`
- `GET /stores/{store_id}/monthly-settlement`
- `GET /order-fee-details`
- `GET /order-fee-details/export`
- `GET /dashboard/sales`
- `GET /order-details`
- `GET /order-details/export`

前三个结算页面入口使用 camelCase 业务字段、标准 `{ list, total, page, pageSize }` 分页和带 `requestId` 的响应元数据。榜单摘要基于完整过滤集合且名次不按页重置；单店和订单明细在服务端重验门店或账单范围；锁账查询只读冻结来源，预览只读当前指针。`/order-fee-details/export` 忽略分页、重新授权、返回带 UTF-8 BOM 的 CSV，空结果返回 409 `EXPORT_EMPTY`。

全国门店月度榜单可用 `includeCalculated=true` 读取同版已核算的当期推广费，权限、筛选及可空字段见[统一看板发布契约](api/dashboard-publications.md)。

旧 `/order-details*` 继续提供通用订单查询和导出，不混入双费用、账单冻结或调整记录语义。所有筛选、汇总与明细必须使用一致的时间、门店、产品维度和权限范围；导出不是公开端点，同样需要认证与范围控制。

## 4. 线索运营

前缀：`/api/v1`

- `GET /clues/filters`
- `GET /clues/overview`
- `GET /clues/assignment-rounds`
- `GET /clues/assignment-rounds/export`
- `POST /clues/assignment-rounds`
- `POST /clues/assignment-rounds/export`
- `POST /clues/filter-options/stores/resolve`
- `GET /clues/orders/{order_id}`
- `POST /clues/orders/{order_id}/follow-up`
- `DELETE /clues/follow-up-records/{follow_up_record_id}`
- `GET /clues/orders/{order_id}/phone`

详情、电话和跟进操作必须校验用户角色、订单归属和门店范围。

**DYDATA-115 商品流转与任务统计**

- 新线索首次入库时固定商品、归属和适用规则版本。已发布的门店名单在每次选店时读取。生产默认关闭，名单发布与商品开启是两个独立操作。
- `POST /api/v1/admin/clue-routing/products/batch` 的开启请求先预览，再按商品回传 `expected_list_versions` 和业务授权说明。提交时名单已换版的商品返回 `LIST_VERSION_CHANGED`，维持原开关，须重新预览并确认。本品首次开启时复制当前精诚共享基座，之后独立发布规则。
- Worker 每个上海日期扫描已授权抖音账号的商品目录，覆盖精诚养车和比亚迪本品。完整读取所有商品状态分页后，按商品校验 POI 映射并排除已停用或关闭的门店。缺失、异常或读取失败时保留各商品最近一次通过核验的名单。
- `GET /api/v1/admin/clue-routing/products` 返回当前有效名单来源 `store_list_source` 和独立的 `douyin_store_scope`，包含同步状态、最近检查时间、最近核验通过时间及门店数。有商品管理权限的人员可通过 `GET /api/v1/admin/clue-routing/products/{product_id}/douyin-store-scope` 查看最近一次核验通过的门店编码。
- 全国范围管理员可通过批量接口对两类商品提交 `request_auto_list`。预览显示可立即采用的名单时，提交应按商品回传 `expected_douyin_scope_checks`，值取自预览后的 `douyin_store_scope.checked_at`。候选名单或当前有效范围在提交前发生不兼容变化时返回 `DOUYIN_SCOPE_CHANGED`。仅登记接入时进入 `auto_pending`，此时仍可手动发布。有已发布名单的商品须先通过一致性检查。无已发布名单的商品可以核验通过的抖音名单作为第一版。
- `douyin` 生效后手动上传返回逐商品错误 `AUTO_STORE_LIST_ACTIVE`。`restore_manual_list` 恢复最近一次发布的手动版本并解除上传限制。可用名单更新从下一次选店起生效。开启或关闭流转仍通过单独的商品操作。
- `POST /api/v1/admin/clue-allocation/headquarters-pool/{entry_id}/resume` 由全部门店范围管理员操作，按原始门店地址资料重新检查订单和候选，返回处理结果、门店和任务 ID。原始直派商品资料补齐后派回原店。
- 新规则的跟进请求沿用现有地址。结果为 `appointment` 时提交带时区的 `appointment_at`。改约或切换状态按绑定规则重算截止时间，补备注沿用原截止。新模式通过 `routing_mode` 和 `can_delete_follow_up_records` 告知客户端操作权限，服务端在任务锁内复核。已提交的跟进记录按时间追加。
- 新版线索概览与指标榜单共用正式接收任务的跟进、核销明细。24 小时跟进率与累计跟进率共用分母。自店核销量按实际核销门店和订单去重，计入首次仍有效核销的上海业务日期，包含从未分配的订单。列表和详情提供核销摘要、实际门店与时间、有效轮次、补计轮次及该门店是否获得核销率分子。
- 概览 `product_scope=all|jingcheng|byd` 选择营销范围，`product_type` 在选定范围内按实际业务类型精确筛选。各组汇总按分子、分母合并后计算比率。

DYDATA-105 批量门店筛选：

- 解析请求为 `{raw_input: string}`，只读当前账户 ID（`DimAwemeAccount.account_id`）和 POI ID（`DimStorePoiMapping.poi_id`）映射；不把任意内部 `store_id` 当作粘贴 ID 回退匹配。NFKC 规范宽度，支持空格、分号、斜杠、换行与 tab，保留长 ID 和前导零。一对多匹配全部授权门店；命名空间冲突返回授权匹配并标注来源；不存在与无权统一计为未匹配。
- 返回 `stores`（含 `store_id/store_name/matches`）及输入、去重、匹配和未匹配数量。原始输入最多 128000 字符，单 ID 最多 128 字符，去重后最多 1000 个输入 ID，匹配和合并选择最多 1000 家门店；任一超限整次拒绝，不截断。
- POST 列表请求 `{filters, page, page_size}`，POST 导出请求 `{filters}`。公共 `filters.assigned_store_ids` 为规范门店 ID 字符串数组，`null`/省略表示无额外条件，`[]` 明确表示零结果。同一选择集取 OR，与其他条件及服务端授权取 AND；列表总数与导出使用同一条件。客户端不得提交内部授权字段，未知字段拒绝。旧 GET 保持兼容。
- 页面合并名称选择和 ID 匹配，展示选中项并可逐项移除；移除最后一项保持零结果，显式清空恢复无额外门店条件。大选择集经 JSON 请求体传输，避免 URL 过长。
- 对仍沿用历史规则的线索，管理员撤销跟进需在业务行锁后重新验证该轮次门店权限。越权与不存在统一返回 404。历史已撤销记录仅对有该门店权限的管理员可见。

DYDATA-88 修复后的运行约定：

- 历史发布版本的概览按唯一订单汇总。新版按上述 DYDATA-115 口径发布任务指标，并保留线索订单数和当前有效订单数。
- `store_scope_mode=all` 只授权管理员全店访问；`specified` 只授权列出的门店；`none`、空集合、未知或缺失范围拒绝操作。电话、跟进和 `can_operate_current_round` 使用同一范围判断，并复核当前正式轮次及主线索状态。
- 电话只接受完整中国手机号或合法格式化号码。密文先解密，掩码不作为明文。缓存必须匹配当前原始联系方式的来源指纹；没有来源、来源变化或解密失败时不返回旧明文。旧的无指纹缓存由当前源重新验证，不能直接视为可信。
- 列表电话按订单批量查询和解析；GET 不提交业务写事务。进程内解密缓存按数据库与来源隔离，上限 1024 项，成功 300 秒、失败 30 秒，不缓存授权结果。完整电话仍仅由授权电话端点或当前可操作轮次的导出提供。
- 同主线索的跟进、关闭和撤销在事务内锁后重新读取；关闭后的旧请求返回现有冲突响应，不重新打开历史轮次。真实模式的前端详情错误直接显示，不使用演示数据替代。

## 5. 反馈与任务

- `POST /api/v1/feedback`
- `GET /api/v1/jobs/recent`

任务状态用于运行观察，不向未授权用户暴露敏感错误和配置内容。

## 6. 后台管理

前缀：`/api/v1/admin`

- 账号：`/accounts*`、未激活门店、账号创建/更新和密码重置。
- 反馈：`/feedback*`。
- 商品与归属规则：`/sku-rules*`、`/non-commission-owner-accounts*`、`/product-type-visibility*`。
- 线索分配：`/clue-allocation/master-leads`、`decisions*`、`eligible-leads`、`headquarters-pool`、`cycles*`、`cycle-previews`、`trial-cycles`、`rebuild-cycles`、`audit-logs`、`store-scores*`、`rules*`、`rule-versions*`、`store-groups*`。
  - `GET /clue-routing/products` 返回当前人员有权管理的商品。`POST /clue-routing/products/batch` 预览并逐商品发布名单、规则或启停结果。正式开启要求有效名单和业务授权说明。后台与交互式管理 CLI 共用这些接口。
  - 全范围管理员通过 `GET/PUT /clue-routing/products/{product_id}/grants` 管理逐商品授权，通过 `GET/PUT /clue-routing/shared-rule/grants` 管理精诚共享规则维护人。只获共享规则维护权的项目组成员可以使用 `GET/PUT /clue-routing/shared-rule` 预览和发布基座，其可管理商品仍由逐商品授权决定。商品列表返回独立的 `can_manage_shared_rule` 和 `can_manage_grants`。
  - `POST /clue-allocation/headquarters-pool/{entry_id}/resume` 由总部管理员确认指定待处理记录。服务端在锁内复核待处理项、订单终态和当前商品名单，响应返回实际处理结果及新任务 ID。
  - `POST /clue-allocation/cycle-previews` 生成 10 分钟有效的短时预览，并绑定线索状态版本、规则版本和目标范围。
  - `POST /clue-allocation/trial-cycles` 与 `POST /clue-allocation/rebuild-cycles` 仅供最高管理员显式确认后执行，必须携带 `Idempotency-Key`；同键同请求重放原结果，同键不同请求返回冲突。
  - `GET /clue-allocation/cycles/{cycle_id}` 返回批次摘要和分页逐线索执行项；`GET /clue-allocation/decisions/{decision_id}` 返回结构化候选与评分证据。
  - 候选、批次、决策、审计、规则、评分列表接受 `page/page_size`，返回 `rows` 与 `pagination`；前端保留服务端总数，选择只在当前页生效，忽略过期分页响应。
  - 页面权限按 `D05` 规则配置、`D06` 试运行、`D07` 分配记录、`D08` 总部池拆分；批次列表和详情允许 `D06` 或 `D07`。
  - 试运行证据与正式轮次隔离，不改变线索池位置、门店责任和经营指标；旧同步页不再提供直接线索物化入口。
- 同步：`/sync`、`/sync/config`、`/sync/run`。线索正式重建不再通过同步页的直接物化入口触发。

完整 method、参数和 schema 以 `admin.py` 及自动生成的 OpenAPI 为准；新增管理端点必须显式选择管理员依赖。

## 7. 变更规则

1. 先修改 schema、实现和测试，再同步本文分组索引与前端类型。
2. 破坏性字段或语义变化必须写入 Linear 验收标准并提供迁移方案。
3. 新接口至少覆盖正常、非法输入、无认证、无权限和门店越权场景。
4. 详细目标字段契约由 Foundation API 文档维护；本文保留当前运行入口与兼容约定。目标契约进入实现后，必须同步更新 route、Pydantic schema、前端类型、测试和本索引。

## 昨日优先调度状态（DYDATA-90）

`GET /api/v1/admin/sync` 在部署配置 `WORKER_SCHEDULER_MODE=priority_daily` 时，`worker_status.mode` 返回 `priority_daily`；`schedule.auto_sync_enabled` 和 `worker_status.auto_sync_enabled` 表示新模式已启用。`config.auto_sync_enabled` 仍保留旧滚动调度设置，不用于控制新模式。管理页将相关旧控件禁用并解释区别。

`next_scheduled_sync_at` 是下次上海02:00日历触发点，不是当前任务预计完成时间。`latest_successful_sync_at` 和日窗完成覆盖以 `priority-daily-v1`、`target=all` 的已成功发布range任务为准，分域collect成功不计作已发布。状态栏纳入parent/date/finalize任务。历史范围仍由已有配置管理，新模式固定按完整日推进。

`GET /api/v1/admin/sync` 的 `data.resource_guard` 是可选的 worker 资源监控快照。它只读取 `component_heartbeats` 中实例 ID 以 `worker-resource-monitor-` 开头、类型为 `worker` 的最新心跳；API 不从自身进程重新采样资源。快照包含 `state`（`normal`、`constrained`、`protected`、`recovering`、`unknown`、`disabled`）、`reasons`、`allow_daily`、`allow_history`、`since`、`duration_seconds`、`recovery_condition`、`sampled_at`、`host_available_bytes`、`cgroup_used_ratio`（有限非负比值，短暂超过100%仍保留）和 `swap_used_bytes`，以及可选的 `swap_activity_bytes_per_second`（交换活动速率，单位 bytes/s）。没有心跳、心跳超过30秒、采样时间超过30秒或心跳内容缺失时返回 `unknown`，并将 `allow_daily` 与 `allow_history` 置为 `false`；旧 MemoryStore 或没有数据库会话时该字段可以为 `null`。

同一响应的可选 `data.sync_freshness` 由真实 `job_runs` 汇总。它包含最后成功批次的时间、任务编号、任务类型、业务日期或窗口，以及按成功 `date_sync` 统计的 `latest_completed_business_date`；“最后成功批次”可能是历史补拉范围，不能单独推断昨日已发布。在 `priority_daily` 模式下，`daily_batch` 还返回目标业务日、上海时间02:00调度时间、完成状态、实际完成时间、未完成任务类型和是否超过目标截止时间。初始目标截止时间为上海时间06:00，响应中的 `deadline_configurable` 为 `true`，可通过 `WORKER_DAILY_SYNC_DEADLINE_HOUR` 调整（有效范围03:00至23:00）。这部分只做后台展示，不发送外部通知。

## 指标看板排行导出（2026-09-14）

GET `/api/v1/dashboard/douyin-ranking/export`：沿用A03页面权限和账号门店范围。必填`periodStart`、`periodEnd`（北京时间、结束日包含，最多366天）；`levels`为逗号分隔的group/service_center/district/area/store，默认group；`metrics`为逗号分隔的order_average/follow_24h_rate/verification_rate，默认全部。继承groupName/serviceCenterName/districtName/areaName/storeId组织过滤。

返回Excel附件：每个指标一个工作表、每个层级一张独立排行附表；全部结果、同一快照、降序、同值并列、无样本不排名。订单总量及不限24小时跟进率仅作辅助。非法输入422，未登录401，无页面权限403，数据库查询故障503；没有结果时仍返回标注空数据的工作表。详见[开发记录](devlog/20260914_ranking_export.md)。


## 账号组织范围与批量开通（2026-09-15）

- `AccountUpsertRequest` / `AccountRow` 增加可空 `org_scope`：group需group_name；service_center需service_center_name；district需service_center_name+district_name；area需service_center_name+district_name+area_name。集团与服务中心互不隶属；旧服务层级绑定的额外group_name读取时忽略。仅admin+specified可绑定，由全部门店范围管理员创建。批量表格对不适用列报错并要求留空。
- `GET /api/v1/admin/account-store-catalog` 返回可分配门店及组织路径；账号管理鉴权。
- `GET /api/v1/admin/account-store-import/template` 下载门店名单xlsx；`POST .../preview` 接收multipart file，返回store_ids、stores、duplicate_count、errors（row/store_id/reason）；不写入账号。
- `GET /api/v1/admin/account-bulk-import/template` 下载账号开通xlsx；按当前管理能力提供可用类型与门店。受限管理员只可批量开通自身范围内门店账号。
- `POST /api/v1/admin/account-bulk-import/preview` 接收multipart file，返回rows、errors、digest；不创建账号。
- `POST /api/v1/admin/account-bulk-import/commit` 接收multipart file和digest；确认时重新校验，成功返回含初始密码的xlsx（Cache-Control: no-store），错误整批回滚。超过5MB/200账号或格式错误422，文件变化409，权限不足403。
- 所有有效登录账号对A03排行与导出固定允许，使用全量scope；其他业务端点继续校验所选范围。


## 线索商品范围与组织筛选（2026-09-24）

- 指标看板及Excel导出新增 `productScope=all|jingcheng|byd`，默认jingcheng兼容原有口径。响应包含productScope，导出标注商品范围；非法范围422。缓存、run ID校验及报表读取均区分范围。all计数为jingcheng与byd之和，比率仍按对应分子分母重算，名单分母沿用既有适用名单。
- `/clues/overview`、`/clues/assignment-rounds`、`/clues/assignment-rounds/export` 的 `product_type` 使用 `all` 或实际商品类型精确名称。DYDATA-115 为概览增加独立的 `product_scope` 营销范围参数。类型元数据受当前权限及可见性限制，分析读取冻结发布类型，当前工作队列使用当前目录精确解析。[商品类型与默认账期合同](api/product-type-classification.md)
- 三个线索接口新增 `org_level=all|group|service_center|district|area|store` 和 `org_key`。key是JSON字符串数组：集团[name]、中心[name]、大区[center,district]、区域[center,district,area]、门店[store_id]。空key表示不额外收窄；非法/不完整路径422，越权路径返回空数据。
- `GET /clues/filter-options/organizations?level=area&q=关键词&selected_key=...&limit=50` 返回 `{data:{options:[{value,label}]},meta}`。limit上限100；当前生效组织目录、仅授权门店、完整路径搜索；选中项在授权范围内时保留。集团与中心为独立维度。
- 指标看板沿用所有有效账号全局可见规则；线索选项、查询、数量和导出按账号权限与组织筛选取交集。

## 结算范围持续生效增量

DYDATA-104 的账号、渠道生效月延续及显式停用接口见 [结算范围规则](api/settlement-scope-rules.md)。旧请求缺省启用保持幂等兼容，历史已确认账单不追溯。实际发布状态以开发日志为准。
# 线索明细核销核对（2026-10-21）

线索明细展示既有 `verified_store_name`，缺失名称时回退 `verified_store_id`。
无核销信息显示“未核销”；已有核销时间或已核销状态但缺门店时显示“核销门店待同步”。
桌面列表、移动卡片与线索详情使用同一展示规则。

“仅看自店核销”使用既有查询参数 `verification_status=self_store_verified`，
服务端以本轮 `verified_at IS NOT NULL AND is_self_store_verified = true` 筛选，
自店指本轮获分配门店，不以当前登录账号名称或可见门店集合推断。
列表分页和 CSV 导出使用相同筛选与既有权限范围，取消或清空恢复原范围。
本次不改变指标看板计算、分析发布机制或数据库结构。

### DYDATA-104 十月三十日候选合同

财务模板默认中文XLSX，数据、虚构示例与说明隔离；中文/旧英文解析及整批原子提交、正式回读契约见[财务API](prd/foundation/foundation-api-dy-data/billing-invoice.md#2026-10-30-中文模板导入完整更新与逾期确认)。基础资料同SAP/空白保留及人工更正确认来源按准确版本链继承，不以资料更新时间冒充确认。

分佣展示productType与原财务snapshotProductType分离，新结算分析commission-product-type-v3须真实预热，旧版本不能只换标签；定义见[SKU API](prd/foundation/foundation-api-dy-data/sku-fee-admin.md#2026-10-30-分佣展示类型增量)。自动确认默认关闭，使用受控预演及正式服务，不新增公开写入口；部署、数据应用和业务验收分别记录，见[本轮证据](verification/dydata-104-oct30-delivery.md)。

单店分账的正式账单以及月度分账的当前账单头返回可空的 `first_visible_at` 和 `confirmation_due_at`。两者均为带时区时间，分别表示当前版本首次可供门店核对的结算发布时间及最早自动确认时点。截止时间取正常次月 7 日 00:00 与首次可核对日期之后第三日 00:00 的较晚者，按上海自然日计算。缺少首次可核对凭据时两项为空。门店仍按原权限核对和主动确认。
### 财务及订单分佣的中文下载

十月起，授权总部及财务用户可独立读取已计算的月度费用。内部试算的汇总、逐券明细与下载固定到同一发布版本，每次请求均按当前门店及页面权限校验。覆盖、待核范围和中文导出字段见[月度费用内部试算](api/monthly-fee-trial.md)。

网页发起用户下载时传 `locale=zh-CN`。响应通过 `Content-Disposition` 的 `filename*` 提供中文文件名。中文 CSV 对应业务表头、费用方向和当前状态，分值精确换算为标明单位的元，时间以 Asia/Shanghai 展示。待出账明细仍可有费用，已确认金额和发票字段按实际单据显示。未知状态保留原代码。旧机器下载和回导继续使用原有字段与单位。

## DYDATA-150 商品分配配置

商品规则批量发布沿用本人交互会话、商品授权、预览、幂等键与逐商品结果。可选 `rules.routing_profile` 为 `standard`（既有规则）、`single`（单店）或 `relay`（前两轮允许续派，末轮保留）。省略时保留原值。后两者限独立精诚商品，不写入共享基座。时限仍由 `first_follow_up_sla_hours` 控制，试验采用 48。24 小时看板口径独立。首派筛选规则相同。

轮次 CSV 在最后追加 `product_id`、`rule_version_id`、`assignment_source`、`first_valid_follow_at`。最后一项复用现有任务事实，按该轮最早获计的有效提交取时刻，未提交留空。重接来源为 `product_reentry`，各轮按业务轮次展示。任务编号是唯一键，重新接入不会复用原任务编号。按订单排除重接记录及对应旧轮次后再做新单对照。权限、看板核销计算与历史导出不变。
