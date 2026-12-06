# DYDATA-125 月结生产发布记录

| 项目 | 记录 |
| --- | --- |
| 生产切换 | 2026-12-06 18:06:47，Asia/Shanghai |
| 实际应用源码 | `825f90ad35391a1dbd857c126db33acfdf46108f` |
| 前一生产源码 | `e96aa7e9b9e506f6dbdfa5eb51c392685d32ffc0` |
| 发布身份 | 采用完整源码 SHA 记录，产品编号待归档 |
| 数据库 | Alembic `20261126_0076` |
| 需求 | [DYDATA-125](https://linear.app/keith-lim/issue/DYDATA-125) |

本次发布接续 SKU 资格修复。月结先判断已确认的支付起算日和成交渠道，再读取订单销售身份、冻结名单及门店关系。每日名册保存可核验的昵称和抖音号，账期归属使用当期冻结名单。已有费用的撤核走既有调整流程，同月从未入账的撤核按原始事件凭据排除。

已执行完全相同应用代码的 PostgreSQL 财务月结回归 583 项、静态看板发布回归 146 项和财务 Chromium 回归 83 项。全量测试中 6,268 项通过，单项名册测试因 Linux 系统目录权限失败。生产候选的 Git 差异仅为该项测试的临时目录隔离。发布验证逐项核对原回执，在 Linux 复跑 46 项相关测试，重新构建四类镜像，并通过浏览器镜像兼容和恢复测试各 3 项。 [原验证](https://github.com/jojiuchen-blip/dy-data/actions/runs/47626420935) · [生产验证与部署](https://github.com/jojiuchen-blip/dy-data/actions/runs/47633109999)

发布前完成数据库备份和归档清单校验。抖音榜单预热约 381 秒，随后完成销售、线索、结算和财务预热。每个模块的单步预算为 600 秒，发布 Worker 在 API 切换前通过就绪检查。切换后首页返回 200，未登录鉴权返回 401。 [生产运行读回](https://github.com/jojiuchen-blip/dy-data/actions/runs/47636756688)

| 服务 | 实际镜像 ID | 状态 |
| --- | --- | --- |
| API | `sha256:de3370654ae5b5b5d98189f72fa196790e643d8e43da00399ade1b81f974ec11` | 健康 |
| Web | `sha256:ee3661ca834e5fe7a25a338c1044fcd1e3192f04c868b20b4204daad69fecab7` | 运行中 |
| Worker | `sha256:4293a305bc3bcbfcbe2b7762415a37289798608cc095a0c3fad16970f71b5acf` | 健康 |
| 发布 Worker | `sha256:4293a305bc3bcbfcbe2b7762415a37289798608cc095a0c3fad16970f71b5acf` | 健康 |
| 采集浏览器 | `sha256:8925ec5f9ab54b12b04f946fc1916b20570a1345139f2a8cfb1ebccfba18bcf9` | 健康 |

回退目标为前一生产源码及本次发布前保留的运行镜像。两版采用同一 Alembic revision。回退操作须按运行手册重新核验应用与发布版本。

账单、确认权限与尚需核对的券按受控需求记录验收。 [生产月结验收](https://linear.app/keith-lim/issue/DYDATA-125)

修复合并提交为 `3231c967b680c1b85693a688e27253c812ba83f6`。主线合入依据是验证通过的 PR。 [PR #109](https://github.com/jojiuchen-blip/dy-data/pull/109) · [PR 完整 CI](https://github.com/jojiuchen-blip/dy-data/actions/runs/47632880927)

## 十一月生产复算

2026-12-06 18:52:40 至 18:57:50，按已冻结输入和常规核算口径完成十一月月结重算。进程使用既有资源门禁与同一重任务领取协议。复算回执已提交，无归属门店影响范围的费用项仍触发正式发布保护，当前正式账单未增加。 [正式重算回执](https://github.com/jojiuchen-blip/dy-data/actions/runs/47639492402)

生产读回逐店核对正式账单、在用结算页面版本、确认状态和门店账号的实时权限。验收使用 Chromium 隔离用例覆盖两项确认。实际门店确认由有权限的门店账号操作。受控工单保存累计数据及剩余证据。 [生产读回](https://github.com/jojiuchen-blip/dy-data/actions/runs/47641058196) · [DYDATA-125](https://linear.app/keith-lim/issue/DYDATA-125)

## 22:03 补充发布

| 项目 | 记录 |
| --- | --- |
| 生产切换 | 2026-12-06 22:03:47，Asia/Shanghai |
| 实际应用源码 | `9433138164147b8057963b9fad844d6cf26d6bb6` |
| 前一生产源码 | `825f90ad35391a1dbd857c126db33acfdf46108f` |
| 数据库 | Alembic `20261126_0076` |

日批逐项领取线索处理租约。月结按原始记录校验反复撤核的事件链，完整核验的有效末次核销走正常分账。来客原始成交渠道明确为线下扫码时，两项费用按不参与分账处理，渠道规则进入开放账期的计算摘要。

第一轮候选因历史账期开票页面测试超时停在校验阶段，腾讯部署步骤跳过。合并候选的完整 CI 共 6,279 项通过，638 项按适用条件跳过，包含重新通过的历史账期页面用例。正式发布还在相同源码上运行 17 项腾讯 PostgreSQL 专项用例，全部通过。 [第一轮校验](https://github.com/jojiuchen-blip/dy-data/actions/runs/47645522444) · [精确源码 CI](https://github.com/jojiuchen-blip/dy-data/actions/runs/47647125280) · [发布](https://github.com/jojiuchen-blip/dy-data/actions/runs/47655243541)

发布在数据库备份和归档清单校验后，依次预热抖音榜单、销售、线索、结算和财务。榜单预热约 385 秒，在 600 秒预算内完成。切换后检查了实际运行镜像和七个 Worker 源码模块的哈希。 [发布日志](https://github.com/jojiuchen-blip/dy-data/actions/runs/47655243541) · [生产运行读回](https://github.com/jojiuchen-blip/dy-data/actions/runs/47658672046)

| 服务 | 实际镜像 ID | 状态 |
| --- | --- | --- |
| API | `sha256:ac8346d63e30898ee0985afc744338f38a8a3bc38458f1ca896a25a6ffb0cca3` | 健康 |
| Web | `sha256:0c46ac16286291f8d9ba2ee951fa48f05833c0d0e4f1011909381b69cc266f2d` | 运行中 |
| Worker 和发布 Worker | `sha256:4c481d9b1e7da26630f55e2ce0ae21832afda927b03ac8b4ce6dcc45c978beb2` | 健康 |
| 采集浏览器 | `sha256:7819c6f8aafc4023697acaf6710a6fa556bb11e3a628f4d83642c1df0d518084` | 健康 |

回退目标为前一生产源码和本次切换前归档的运行镜像。两版数据库 revision 相同，回退按运行手册核验模式、服务和发布版本。

日批与撤核修复合并为 `11b93a7bda8aee2e48baea9c970494c446aa9041`，成交渠道修复合并为 `4aeda0c594f67abe24e8df29bd6fa2f265a6f026`。两次合入都有独立的完整 CI。 [PR #110](https://github.com/jojiuchen-blip/dy-data/pull/110) · [PR #111](https://github.com/jojiuchen-blip/dy-data/pull/111)

### 补充发布后的十一月复算

生产常驻 Worker 从 2026-12-06 22:18:43 到 22:23:59 自动完成十一月复算。22:24:41 读回的账期结果与此次任务一致，核对了已排除渠道、月结保护状态、正式账单及门店账号的实时确认资格。仍需处理的归属以及财务补录流程记录在受控工单。 [任务启动](https://github.com/jojiuchen-blip/dy-data/actions/runs/47660199838) · [生产业务读回](https://github.com/jojiuchen-blip/dy-data/actions/runs/47660627785) · [DYDATA-125](https://linear.app/keith-lim/issue/DYDATA-125)
