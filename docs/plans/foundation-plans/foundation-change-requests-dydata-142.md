# DYDATA-142 每日预估契约待评审

来源为 [T1.1](../delivery-plans/sub-delivery-plan-dydata-142-T1.1-laike.md)，S4，2026-12-21。

| 项目 | 待回写内容 |
|---|---|
| S4-FCR-001 / GAP | 在 `docs/prd/foundation/foundation-api-dy-data/settlement-reporting.md` 补充[每日分佣视图](../../api-contract.md)，定义预估与正式可见的切换、门店隔离、空态与不可确认边界。实现见 `apps/api/dy_api/dashboard_publications/daily.py` |
| S4-FCR-002 / GAP | 在 `docs/prd/foundation/foundation-schema-dy-data/settlement-reporting.md` 补充不可变日预估行、按账期切换发布头及五个新增变更跟踪来源。实现见 `alembic/versions/20261221_0079_daily_commission.py` |

两项均待基础设计评审。正式月结金额和门店确认继续按原权限及正式账单控制。
