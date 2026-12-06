# 月结名册与全国门店月榜生产发布

本次候选包含 DYDATA-125 的每日名册及订单原始渠道规则，以及 DYDATA-131 的全国门店单月分佣榜单。上线执行使用同一个经过验证的候选。

| 项目 | 记录 |
| --- | --- |
| 目标环境 | 腾讯 Lighthouse 生产 |
| 候选源码 | `334d2c23b150f087eda656161a8a42aac6fd7c63` |
| 前一运行源码 | `9433138164147b8057963b9fad844d6cf26d6bb6` |
| 数据库迁移 | `20261126_0076` → `20261206_0077` |
| 主线集成 | [DYDATA-125 PR #112](https://github.com/jojiuchen-blip/dy-data/pull/112) · [DYDATA-131 PR #113](https://github.com/jojiuchen-blip/dy-data/pull/113) |

## 候选验证

全量回归 6,298 项通过，639 项按适用环境跳过。PostgreSQL 财务和月结 597 项、静态发布 147 项和财务 Chromium 83 项全部通过。镜像构建和浏览器镜像恢复回归通过。 [生产候选验证](https://github.com/jojiuchen-blip/dy-data/actions/runs/47675147963)

## 部署过程

- 第一次执行校验并保留了 `pre-migrate-20261206T180829Z.dump`，随后完成 0077 迁移。结算模块预热未能生成新合同版本时，发布门禁继续保留原 API 和业务 Worker，发布 Worker 恢复到原镜像。 [第一次执行](https://github.com/jojiuchen-blip/dy-data/actions/runs/47675147963/attempts/1)
- 第二次执行复用已成功的候选验证。源码暂存容量门禁拦截。现有服务保持健康。 [第二次执行](https://github.com/jojiuchen-blip/dy-data/actions/runs/47675147963/attempts/2)
- 在部署锁内按存储规则清理可重建的 dangling Docker 构建缓存。文件系统可用空间从 30.25 GiB 增至 42.42 GiB。 [容量恢复](https://github.com/jojiuchen-blip/dy-data/actions/runs/47686185576)
- 重新通过 `pg_restore --list` 核验 0077 前的有效备份，并固定该文件，供重新部署期间保留迁移前回滚点。 [回滚备份核验](https://github.com/jojiuchen-blip/dy-data/actions/runs/47687890498)
- 12 月 6 日的增量日批仍在处理来源数据，02:43 至 02:48 的生产读回记下待处理项从 5,224 降到 5,146。预热继续等待来源提交。 [日批观察](https://github.com/jojiuchen-blip/dy-data/actions/runs/47687501174)

## 预热重试候选

候选 `b8c0d70fe3c7e8a750c90e0912e8ea22d6dee05a` 在原发布预算内重试暂时的来源写入和共享锁占用。只有完整版本通过只读就绪检查后才允许切换 API。本地发布及部署回归 77 项通过，包括短时占用后成功、超时和构建失败。 [发布重试](https://github.com/jojiuchen-blip/dy-data/actions/runs/47687384476) · [预热变更 PR #114](https://github.com/jojiuchen-blip/dy-data/pull/114)

04:07 的生产读回显示 12 月 6 日日批三个阶段均已提交，暂无在途日批写入。全量校验中 6,301 项通过，639 项按环境跳过，一项历史开票页面在 5 秒内仍显示金额加载。该用例在同一源码的 83 项专项浏览器校验中通过，随后同一源码的独立开票及部署回归 86 项全部通过。独立验证继续构建四类镜像，再执行原有生产备份、预热及健康检查。 [日批读回](https://github.com/jojiuchen-blip/dy-data/actions/runs/47695553252) · [独立复验及生产发布](https://github.com/jojiuchen-blip/dy-data/actions/runs/47696216392)

## 生产切换与运行读回

2026-12-07 04:37:33（上海时间）在腾讯 Lighthouse 完成生产切换，运行源码为 `b8c0d70fe3c7e8a750c90e0912e8ea22d6dee05a`。本批以完整 SHA 识别，没有创建产品标签。0077 已在第一次部署尝试中完成；本次运行核对生产仍在 `20261206_0077`，通过新备份 `pre-migrate-20261206T202410Z.dump` 的写入与校验、五个模块的完整版本就绪门禁和生产冒烟后切换。结算模块短时等待后在 04:35 发布完整版本。 [生产发布](https://github.com/jojiuchen-blip/dy-data/actions/runs/47696216392) · [运行读回](https://github.com/jojiuchen-blip/dy-data/actions/runs/47698905299)

| 服务 | 生产镜像 ID | 读回 |
| --- | --- | --- |
| api | `sha256:a72a1c2213cdaee384330223a52e2cc3b2c60f2e19f65de7414dddfcddb51de9` | 运行，容器健康检查通过 |
| web | `sha256:c6851ae88837bd270702604d9c21d48b42ebd1d8da93dde7d340f7f47b0aa3bb` | 运行，部署 HTTP 冒烟通过 |
| worker | `sha256:495598f72b492f2dfd18e3a801c4f33b2f9361597f269bd757f3a5f7a082fe44` | 运行，容器健康检查通过 |
| publication-worker | `sha256:495598f72b492f2dfd18e3a801c4f33b2f9361597f269bd757f3a5f7a082fe44` | 运行，容器健康检查通过 |
| browser | `sha256:1c6b3e245bed4420cc77c35447f3d78358db9d931ccd113c0ee53a969aed6b35` | 运行，容器健康检查通过 |

应用回退目标是上一运行源码 `9433138164147b8057963b9fad844d6cf26d6bb6` 及其保留镜像。0077 为新增分析结构，第一次预热中止后，原应用已在该 revision 上继续运行。若需数据库级恢复，使用已核验并固定的迁移前备份，按运行手册独立评估账务写入范围。 [迁移前回退点核验](https://github.com/jojiuchen-blip/dy-data/actions/runs/47687890498)

## 2026 年 11 月生产月结复算

标准队列生成并领取了 11 月相同账期的新输入版本。任务于 04:51:45 开始，04:58:28 处理完 11,629 条候选。正式月结回执已更新到本次任务，记录仍有 35 家门店涉及已定位的保护及 22 项无法定界的费用，账期处于部分出账。35 是所有涉及保护的门店数，最终待出账门店数按有非零核算金额且无正式单据计算。 [排队回执](https://github.com/jojiuchen-blip/dy-data/actions/runs/47699114959) · [复算回执](https://github.com/jojiuchen-blip/dy-data/actions/runs/47700996281)

区域号 16 项已按 10、4、2 的分布整理为财务补录清单，财务填写 11 月实际销售门店编码或 POI ID。清单与券级原始数据留在受控工作区。来客日名册代码已切到生产，近期运行有登录校验失败，本次复算回执仍未读到首份完整日名册；11 月使用此前冻结的月底资格名册。 [生产导出状态](https://github.com/jojiuchen-blip/dy-data/actions/runs/47702082068)

### 正式账单与页面确认权限

05:00 的生产读回覆盖 506 家有非零核算金额的门店，144 家已有公开给对应门店的正式账单，362 家待正式出账。21 家有已定位且未解除的保护，341 家受账期未能确定全部影响范围的保护。待确认的已出账门店中，52 家登录账号有当前门店和确认页面权限，且两个费用方向均有可确认的正式金额。92 家尚无相应的门店账号授权范围。读回使用页面和确认接口共用的权限、账单可见性与金额检查。 [生产账单及权限读回](https://github.com/jojiuchen-blip/dy-data/actions/runs/47701087278)

按门店及账期保留已发布的原单据。区域号 16 项之外，剩余 6 项缺可唯一核实的带货账号证据。11,563 张当月源有效核销全部关联原订单，覆盖直播 3,707 张、短视频 726 张、其他渠道 7,130 张。其他渠道、支付起算范围外和没有启用且生效费率的 SKU 按现有规则排除。

### 单月榜单金额

月结复算后，05:03:34 发布新的全国门店月榜。05:07 在管理端已有财务权限范围内检查它的三个排序和所有分页，卡片合计与 506 家门店逐行相加一致。发布后来源继续更新。独立只读事务按原订单的直播、短视频及券级结算依据重新汇总，506 家及各家三项金额与在用发布版本逐项一致。11 月展示当前已知数据，10 月单独返回其当月状态。跨月抽查覆盖 167 张在 10 月支付、11 月有效核销的推广券，销售基数随支付归 10 月，核销基数和实际推广服务费随有效核销归 11 月。 [月榜生产读回](https://github.com/jojiuchen-blip/dy-data/actions/runs/47701908491) · [DYDATA-131 金额记录](https://linear.app/keith-lim/issue/DYDATA-131)

DYDATA-131 的生产技术验收已通过，待负责人业务验收。DYDATA-125 的月结复算及出账核对已完成，首份日名册和已知的归属证据缺口继续跟踪。 [DYDATA-125](https://linear.app/keith-lim/issue/DYDATA-125)
