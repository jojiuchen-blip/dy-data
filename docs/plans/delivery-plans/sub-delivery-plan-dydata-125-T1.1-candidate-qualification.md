# T1.1 结算候选分流

### T1.1 在归属前排除已确认不参与的交易

**PRD 双链·读**：
- `docs/prd/mainprd-dy-data.md`
- `docs/prd/subprd/02-subprd-store-settlement.md`
- `docs/api/settlement-scope-rules.md`

**核心逻辑**：使用已确认的 2026-08-01 支付起算线、且成交渠道为直播或短视频。可以确认不参与的交易提前记录原因，缺证仍按相应证据流程处理。用有效核销月匹配既有 SKU 和月底门店规则。

**核心文件**：
- `apps/worker/settlement.py`
- `apps/worker/monthly_close_scope.py`
- `tests/test_monthly_close_name_scope.py`

**完成标准**：8 月前成交券和已知其他渠道券退出两个方向的费用与门店暂缓。续期核销、有效 SKU、零费率、退款和撤核保护回归通过。同店合格券进入账单。

**Verification Method**：测试旧行为会误拦店及改后门店继续出账。核对账期回执和上线后运行。

**Evidence**：[DYDATA-125](https://linear.app/keith-lim/issue/DYDATA-125) 与部署记录。

**Failure Handling**：来源不完整或冲突维持保护。按产生异常的模块定位。

**完成收尾：状态同步**：记录回归、CI、发布和待验收项。

**Owner**：本对话执行。

**前置**：用户已确认规则，DYDATA-128 已上线。

**状态**：待验收
