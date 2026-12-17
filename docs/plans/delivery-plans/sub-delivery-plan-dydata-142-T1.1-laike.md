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
