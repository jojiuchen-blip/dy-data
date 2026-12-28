# 开发日志 — 2026-12-28

> 线索日报、邮件、企微和来客导出修复合入主线 · Keith Chen · [日报交付计划](../plans/delivery-plans/main-delivery-plan-dydata-149.md)

## 合并范围

从 `main` 的 `ce89f6ff` 开始，按功能移植已上线的改动。部署分支包含其他结算和开票变更，直接整支合并会覆盖主线已有逻辑。此次保留主线的账单自动确认、开票、线索路由和跟进流程，未引入 DYDATA-141 和 DYDATA-151 的独立改动。

| 提交 | 需求 | 内容 |
| --- | --- | --- |
| `45854068` | DYDATA-134、142 | 补齐逐券流水、来客采集、月结核对及分佣预估依赖，接续数据库迁移 |
| `2aae244a` | DYDATA-149 | 精诚养车日报、激活率与线索统计、管理后台和邮件导出 |
| `77fce76d` | DYDATA-153、154 | 修复邮件筛选行高，激活明细默认收起 |
| `4d159c2f` | DYDATA-155 | 企微双图定时投递、出图隔离与快照一致性 |
| `06d55af5` | DYDATA-157 | 来客固定列下载、已有报表复用、满额退避及告警 |

日报、邮件、来客采集和巡检的核心文件已与部署分支 `a1ba391f` 对照。此次仅合并代码，未重新部署、补发企微或删除来客导出记录。此前的线上验证见[企微日报](../verification/20261227-dydata-155-delivery.md)和[来客导出](../verification/20261227-dydata-157-laike-export.md)。

## 验证

- `git diff --check` 和 `npm --prefix apps/web run build` 通过。
- 前端及浏览器 183 项、导航 4 项、后端专项 297 项通过。另在临时 PostgreSQL 16 实例补跑通过 2 项月结并发测试，以上共 486 项。
- `scripts/verify_postgres_release_gate.py` 及 `scripts/verify_postgres_populated_release_gate.py` 通过。空库并发升级和已有数据回填验证完成，迁移链的唯一终点为 `20261223_0080`。
- 本机同名 Python 包影响测试收集，使用工作区外的临时导入路径隔离。全量 `python -m pytest` 已收集 7,254 项，记录时仍在运行。推送后的完整验证结果以对应提交的 GitHub Actions 为准。
