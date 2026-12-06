# DYDATA-128 生产补丁验证

| 项目 | 记录 |
| --- | --- |
| 生产切换 | 2026-12-06 14:11:27，Asia/Shanghai |
| 实际应用源码 | `e96aa7e9b9e506f6dbdfa5eb51c392685d32ffc0` |
| 前一生产源码 | `0c7c415a862bfae934476f3216a2ea8e3a3e7f59` |
| 产品编号与标签 | 以完整源码 SHA 记录生产补丁，产品版本编号待归档 |
| 数据库 | Alembic `20261126_0076`，本补丁沿用该结构 |
| 需求 | [DYDATA-128](https://linear.app/keith-lim/issue/DYDATA-128) |

按有效核销日读取最新生效 SKU 规则，排除无启用且生效费率的券。存在有效 0% 费率时，业务结果继续记录为零。已有正式账单与退款、撤核调整沿用各自的来源证据。

12 月 4 日，候选的 Verify 作业通过。部署在抖音榜单预热 240 秒超时时结束，线上继续服务的是前一版本。[首次候选 CI 与部署回执](https://github.com/jojiuchen-blip/dy-data/actions/runs/47298732509)

12 月 6 日，实际榜单构建历史的两次成功耗时为 355 秒和 387 秒。续跑使用部署脚本现有的 600 秒预热预算，以文件清单校验同一源码候选，经过备份检查和迁移步骤。榜单本次预热约 381 秒。抖音榜单、销售、线索、结算和财务按顺序验证，销售复用就绪版本。五模块通过统一就绪检查后切换 API 和 Worker，三个运行进程读回新规则标识，Worker 队列健康检查通过。[预热诊断](https://github.com/jojiuchen-blip/dy-data/actions/runs/47614717518) · [续跑发布回执](https://github.com/jojiuchen-blip/dy-data/actions/runs/47614903500)

验证作业包含本次候选完整测试及镜像构建、实际 PostgreSQL 月结/财务测试、实际 PostgreSQL 静态发布测试和隔离 Chrome 财务流程测试。线上只读回执对 11 月正式账单、发布可见性、现有门店确认权限和剩余异常复核，业务数据留于受控工单。历史月结与门店端业务验收另按账单流程记录。[核对记录](https://linear.app/keith-lim/issue/DYDATA-128#comment-a54fbdb0-9b68-4e25-a90a-dd28c47b4e55)

2026-12-06 14:37 读回运行镜像，以下为本机构建的完整标识。[加密核验回执](https://github.com/jojiuchen-blip/dy-data/actions/runs/47618748361)

| 服务 | 实际镜像 ID |
| --- | --- |
| API | `sha256:833f8edf03462d8c8202eeb441934520fc21f23fe04f13715b4b98b1d6e8544f` |
| Web | `sha256:86a0cc9abdfcd3ea57bf51862f556729c365c141a853e313be333f5ace831e25` |
| Worker 和发布 Worker | `sha256:29113e1c27385ba0d87b4b30d77ff0b0e33405d9f0bb8c897cb24d13f46952d1` |

运行回退基线为上一生产源码。两版本使用相同 Alembic revision，回退代码时可继续使用既有数据库与先前完整发布版本；实际产物和各模块就绪状态仍须按部署脚本复核。
