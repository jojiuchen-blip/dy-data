# T1.1 来客月结

### T1.1 来客月结

**PRD 双链·读**
- `docs/prd/mainprd-dy-data.md`
- `docs/prd/subprd/02-subprd-store-settlement.md`
- `docs/api/settlement-scope-rules.md`

**核心逻辑** 关账前留存账号、门店及商品规则，关账后导出并按券核对。有效券金额进入表和月结，接口独立复核，个别未决不阻塞。

**核心文件**
- `apps/worker/month_close.py`
- `apps/worker/settlement.py`
- `apps/worker/browser_exports/backend_aweme.py`
- `apps/worker/scheduler.py`

**完成标准** 来客有效来源全覆盖，逐店金额与逐券汇总一致，按期自动发布并保留门店确认。异常及来源缺失可追溯，不覆盖原单或重复计费。

**Verification Method** 使用真实 11 月导出回放，跨年、重试、渠道、退款与资格测试，生产检查。

**Evidence** [DYDATA-142](https://linear.app/keith-lim/issue/DYDATA-142) 保存验收范围和证据。

**Failure Handling** 未完整的来源不可发布。异常单券单列，原始版本可查。

**完成收尾：状态同步** 记录测试、发布与未决风险。

**Owner** 本对话执行。

**前置** 用户已明确导出、按店收付、异常隔离和自动发布边界。

**状态**：进行中

### 12 月 21 日追加的每日预估

按已确认的北京时间 08:00 调度，核对截至前一天的核销、订单、分账流水和退款。首次覆盖 12 月 1 日至 20 日。按日归集至本月，只发布完整版本，个别券单列。补跑及重试不得重复计费。每日预估与正式锁账分离，保留历史名册的实际采集时间。

核验单店、门店逐券明细、门店榜单、财务及同步监控。用真实授权范围核算能查看本店金额与逐券明细的门店数。月末整体重核，正式已出账的门店不再叠加同方向预估。未授权和失败路径不返回其他门店数据。

### 12 月 27 日来客报表下载修复

[DYDATA-157](https://linear.app/keith-lim/issue/DYDATA-157) 复用 T1.1 范围。先查核销和成交任务，按账号组、区间、任务时间及所在行确定下载操作。遇到平台满额时暂停新建并接入现有运维告警。按用户确认保留全部来客记录。不得放宽正式月结与日预估检查，也不得将历史重复文件导入账务。见[现场验证](../../verification/20261227-dydata-157-laike-export.md)。
