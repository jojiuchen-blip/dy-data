# DYDATA-142 每日分佣预估生产验收

2026-12-21 16:44 +08:00 记录。已部署待业务验收。跟踪 [DYDATA-142](https://linear.app/keith-lim/issue/DYDATA-142)。

## 部署范围

- 以 1.8.0-rc.1 记录新增能力，未创建 tag 或 GitHub Release。实际部署来自分支 codex/dydata-142-laike-month-close 的[完整源码 9cb6849e34f785b12c27ff8fb14e26a18e008330](https://github.com/jojiuchen-blip/dy-data/commit/9cb6849e34f785b12c27ff8fb14e26a18e008330)，文档补录不改变该版本。未合并 main。
- 上一生产源码为 f46c5ce7c749a0bc09fb799394b06e3c37cf5140。保留原有页面与 CLI 兼容性，API 增加按当前门店权限读取预估数据的路径。来源规则和启用范围见[来客月结说明](../api/laike-month-close.md)。
- 生产使用仓库锁文件、Dockerfile、部署脚本和 Compose 在服务器重建。日预估和月末导出从 2026 年 12 月启用。未修改历史账单、账号范围、自动确认、发票或付款设置。
- [生产流程](https://github.com/jojiuchen-blip/dy-data/actions/runs/50746862508)的独立核查包含 PostgreSQL 看板 147 项、财务与月结 598 项、财务 Chromium 83 项，均通过。全量 pytest 6337 通过，639 跳过。前端、容器构建、浏览器恢复检查通过。补充验证包括本地 43 项日跑、月结、配置测试和门店页面模拟。

## 环境读回

[服务器部署](https://github.com/jojiuchen-blip/dy-data/actions/runs/50746862508/job/156621719597)于 2026-12-21 16:35:05 +08:00 完成。PostgreSQL 从 20261211_0078 迁至 20261221_0079。执行了迁移前容量检查、Compose 内 pg_restore 清单校验和备份保留检查，未执行灾备恢复演练。看板预热通过后切换服务，工作进程与代理检查通过。

以下是[启用时实际运行的镜像 ID](https://github.com/jojiuchen-blip/dy-data/actions/runs/50762033156)。

| 服务 | 镜像 ID |
|---|---|
| API | sha256:14bb22963da96f11ad16552c14aea50437a86f957cd434954306ec609f0a189e |
| Web | sha256:f88d48e48093714817bd2ee74ffa3b75d96583268a5f5fe5d7e05b8588ba6d40 |
| worker、publication-worker | sha256:50c325dfa0e807d597240df63b8fb6ecfd5bfd66a164e3238e14ab1d1a4ab3e9 |
| browser | sha256:b06e7b9f2cada1376d9b6bda011cc1e5e3d47ba8329542a5b235559a0bbbd6f3 |

## 数据与权限

- [服务器只读试算](https://github.com/jojiuchen-blip/dy-data/actions/runs/50745749020)核对导出范围、行数、商户和订单样本。[生产补跑](https://github.com/jojiuchen-blip/dy-data/actions/runs/50761514701)按当月最近完整名册覆盖 12 月 1 至 20 日。缺历史名册的日期没有伪造快照。重复执行未重复入账。各门店的日期、收付、排行、明细、跨店隔离和实际账号映射已核对。门店权限统计基于当前账号与授权，未代门店登录。营业数据保留在受控环境内。
- [独立读回](https://github.com/jojiuchen-blip/dy-data/actions/runs/50762411299)确认已持久启用、下载凭证可复核、来客登录仍有效，12 月未生成正式账单。公网单店分账页已提供新组件，未登录请求受保护。未绑定账号的门店需要通过正常的身份和权限流程开通。
- 后续验收包括下一次自然触发，以及月末名册冻结、跨月后的报表、正式发布和门店确认。浏览器登录失效或数据未齐可能延迟更新。异常券单列，保留已核对的上一版。

## 回退

优先暂停对应采集开关并核实工作进程。若需回退应用，按运行手册使用旧生产源码及部署前记录的 20261221T080828Z 镜像快照，核实服务、迁移兼容性和旧有看板。0079 为新增预估投影及跟踪，保留业务数据和独立证据。数据库回退须单独评估已写入数据，不随应用回退删除预估或账单。
