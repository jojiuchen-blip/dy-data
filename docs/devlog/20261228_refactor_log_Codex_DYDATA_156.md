# 开发日志 — 2026-12-28

> 主题：DYDATA-156 全国成交与核销独立于销售门店归属
> 操作人：Codex
> 关联计划：docs/plans/delivery-plans/main-delivery-plan-dydata-149.md

---

## 一、执行概要

| # | 任务 | 关联 | 状态 |
|---|------|------|------|
| 1 | DYDATA-156 全国成交与核销独立于销售门店归属 | S4 | ✅ |

**本日关键结论**：不新增展示项目，不触发投递。

---

## 二、操作详情

### 任务 1：DYDATA-156 全国成交与核销独立于销售门店归属
- **目标**：全国统计全部成交，各级按销售归属统计。
- **操作**：校正企微滚动窗口和看板全国合计，保留现有模板、线索和店均口径。保留历史发送版本，新版只刷新当前日报。
- **结果**：本地专项 204 项通过，独立 PostgreSQL 测试 26 项通过，补充浏览器、邮件和线索检查 整组复跑 134 项通过（首次有两项浏览器等待超时），覆盖多券去重、退款与待核销、无归属、分层及受限范围。
- **涉及文件**：apps/api/dy_api/clue_daily_wecom.py、apps/api/dy_api/ranking_snapshots.py、apps/api/dy_api/dashboard_publications/ranking_read.py、apps/api/dy_api/dashboard_publications/sources.py、docs/verification/dydata-156-metrics.md

## 三、变更总览

| 位置 | 修改内容 |
|---|---|
| `clue_daily_wecom.py`、`dashboard_publications/sources.py` | 全部成交先进入全国状态分布，销售门店只选择下级统计。刷新当前企微汇总。 |
| `dashboard_publications/ranking_read.py`、`ranking_snapshots.py` | 全国合计读取去重订单的销售与有效核销数。组织筛选与门店平均销量保持原逻辑。 |
| 看板、日报和快照测试 | 覆盖无归属、多券、退款、待核销、分页，以及筛选前后合计。 |

[修复提交](https://github.com/jojiuchen-blip/dy-data/commit/3106a13dd7822feb6f07f47b5720198a34bcbf41) · [上线回执](https://github.com/jojiuchen-blip/dy-data/actions/runs/52295732698) · [线上只读复核](https://github.com/jojiuchen-blip/dy-data/actions/runs/52296840332)

## 四、发现的问题 / 缺陷

全国合计曾误用期初销售门店归属条件。原验收仅比较中心与归属口径下的全国数，无法发现双方同时漏计的订单。

## 五、复盘

- 全国合计直接对照同期冻结订单，并独立验证核销、退款、待核销三项之和。
- 已有报表可读不代表本次刷新成功。首次切换前核对失败，恢复原发布进程。再次发布时确认当日内容已对应新版计算后再进行交叉核验。
- 仅部署四个后端文件。保留前端、模板、消息配置和既往发送记录。

## 六、待跟进事项

- [x] 完成线上复核。未补发消息。
- [ ] 后续整包上线前合入已投产的代码并保留现有配置。
