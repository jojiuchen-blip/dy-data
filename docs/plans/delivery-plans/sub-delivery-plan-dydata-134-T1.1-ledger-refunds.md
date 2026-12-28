# T1.1 分账和退款核验

### T1.1 分账和退款核验

**PRD 双链·读**
- `docs/prd/mainprd-dy-data.md`
- `docs/prd/subprd/02-subprd-store-settlement.md`
- `docs/api/settlement-scope-rules.md`

**核心逻辑** 以原单、券、核销和流水核对实收，退款按完成时间和同张券的消费者及平台退款核验。

**核心文件**
- `apps/worker/collectors/coupon_ledgers.py`
- `apps/worker/collectors/ledger_refunds.py`
- `apps/worker/collectors/refunds.py`
- `apps/worker/settlement.py`
- `tests/test_worker_refund_collector.py`
- `tests/test_receipt_commission_basis.py`

**完成标准** 补贴计入一次，同券多件与多券分别取数，足额退款仅一次冲清两费。迁移及真实样本读回通过。

**Verification Method** 比较原表、分账金额与两费，覆盖历史迁移、重复采集和跨期回归。

**Evidence** [DYDATA-134](https://linear.app/keith-lim/issue/DYDATA-134) 记录测试和发布结果。

**Failure Handling** 对证据不一致的券记录原因，保留受保护的凭证和前一版本。

**完成收尾：状态同步** 回填验证记录与风险。

**Owner** 本对话执行。

**前置** 用户已确认部署及核销范围。

**状态**：进行中
