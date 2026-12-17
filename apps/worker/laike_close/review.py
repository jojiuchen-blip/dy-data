"""Bridge one private verification export to the existing two-direction fee engine."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from datetime import timezone
from types import SimpleNamespace

from sqlalchemy import select

from apps.api.dy_api.models import (
    DataQualityIssue, DimStore, RawDouyinOrder, RawDouyinOrderCoupon, RawDouyinVerifyRecord,
    SettlementFeeResult, SettlementFeeResultCurrent,
    SettlementStatement, SettlementStatementEntry, SkuFeeRule, DimSkuProductRule,
)
from apps.worker.collectors.orders import normalize_sale_channel, order_sale_channel_source
from apps.worker.receipt_amounts import verified_ledger_basis_cent

from .batch import FILES, bounds, digest, folder, proof, order_rows
from .report import Adjustment, Line, Store, Table, commission, write_report, yuan
from .source import SH, CHANNELS, index_export, read_export, moment, text_id

REVIEW = "laike_month_review"
REASONS = {
    "sku_has_no_effective_fee_rule": "排除·核销日未启用或无生效费率",
    "account_id_absent_from_frozen_month": "排除·当月名册无此账号",
    "account_not_qualified_in_frozen_month": "排除·当月账号不具备分佣资格",
    "qualification_identity_source_conflict": "待核·销售账号证据冲突",
    "dual_fee_missing_scope_rule": "排除·门店或渠道配置停用",
    "dual_fee_non_commission_owner": "排除·该带货账号不参与分佣",
    "noncommission_craftsman_role": "排除·职人",
}


def local_stamp(value):
    if value is None:
        return ""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(SH).strftime("%Y-%m-%d %H:%M:%S")


def codes(payload):
    if not isinstance(payload, dict):
        return set()

    def api_code(value):
        # JSON integers are exact. Do not coerce floats or pad a missing leading zero.
        return str(value) if type(value) is int and value > 0 else text_id(value)

    values = {api_code(payload.get(key)) for key in ("code", "coupon_code", "certificate_code")}
    for field in ("certificate", "coupon", "certificate_info", "_certificate_query"):
        nested = payload.get(field)
        if isinstance(nested, dict):
            values.add(api_code(nested.get("code")))
    return values - {""}


class Review:
    def __init__(self, month, rows, checksum):
        self.month, self.rows, self.checksum = month, rows, checksum
        self.index, self.reasons = index_export(rows)
        self.matched = {}
        self.claims = defaultdict(set)
        self.api = {}
        self.rejected = {}
        self.eligible = set()
        self.responsible = {}
        self.sales = {}
        self.by_order = defaultdict(dict)
        for record in self.index.values():
            self.by_order[record.order][record.code] = record

    def compare_sale(self, row):
        """Use the sale once, regardless of how many vouchers or units the buyer received."""
        sale = self.sales.get(row.order)
        if not sale:
            return "跨月或下单表未覆盖，核对原单", None, ""
        if row.code not in sale.codes or len(set(sale.codes)) != len(sale.codes):
            return "券码未唯一对应", None, "待核·下单表券码不符"
        observed = self.by_order[row.order]
        if not set(observed).issubset(sale.codes):
            return "同单存在其他券码", None, "待核·下单表券码不全"
        if sale.receipt is None or any(r.receipt is None for r in observed.values()):
            return "实收待核", None, "待核·同单实收缺失"
        subtotal = sum(r.receipt for r in observed.values())
        # A sale may still show the original gross, but omit an unused refunded
        # voucher from its code list. Use units only as a control, never to price a voucher.
        if (len(observed) == len(sale.codes) == 1 and sale.status == "已完成"
                and sale.returned and sale.returned_at and sale.quantity == sale.returned + 1
                and row.status == "已核销" and row.quantity == str(sale.quantity)
                and 0 < subtotal < sale.receipt and subtotal * sale.quantity == sale.receipt):
            return "一张已核销，其余已退款，按单券实收及流水核实", subtotal, ""
        if subtotal > sale.receipt or (len(observed) == len(sale.codes) and subtotal != sale.receipt):
            return "实收不平", subtotal, "待核·同单券合计与订单实收不符"
        if len(observed) < len(sale.codes):
            if subtotal == sale.receipt and subtotal > 0:
                return "仅核销部分券却占整单实收", subtotal, "待核·部分核销重复使用整单实收"
            return "部分券当月核销，按已核实的单券计算", subtotal, ""
        return "全单实收核平", subtotal, ""

    def register(self, coupon, order, verify):
        key = coupon.coupon_id
        at = local_stamp(verify.verify_time)
        raw = order_sale_channel_source(order.raw_payload or {}) or order.sale_channel_raw or order.sale_channel
        channel = normalize_sale_channel(raw)
        amount = verified_ledger_basis_cent(verify, coupon_id=key, order_id=order.order_id)
        self.api[key] = (order.order_id, at, verify.verify_id, channel, amount)
        candidates = codes(verify.raw_payload) or codes(coupon.raw_payload)
        found = [self.index[order.order_id, code, at, verify.poi_id] for code in candidates
                 if (order.order_id, code, at, verify.poi_id) in self.index]
        if len(found) != 1 or len(candidates) != 1:
            self.rejected[key] = "待核·接口券码无法唯一匹配"
            return False
        row = self.matched[key] = found[0]
        self.claims[row.number].add(key)
        reason = row.check(channel)
        sale = self.sales.get(row.order)
        if not reason and sale and channel == "live" and sale.channel == "货架":
            reason = "待核·接口直播来客货架"
        if not reason:
            reason = self.compare_sale(row)[2]
        if not reason and channel not in CHANNELS.values():
            reason = "待核·接口渠道不在分佣范围"
        if not reason and (order.sale_role or "").strip() != row.role:
            reason = "待核·带货角色不一致"
        if not reason and amount != row.receipt:
            reason = "待核·券级应结与来客实收不符或缺失"
        if not reason and local_stamp(order.pay_time or order.sale_time) != moment(row.paid).strftime("%Y-%m-%d %H:%M:%S"):
            reason = "待核·支付时间不一致"
        if not reason and verify.sku_id and order.sku_id != verify.sku_id:
            reason = "待核·订单与核销SKU冲突"
        if not reason and row.status == "核销后退款" and not (
            coupon.latest_refund_at or coupon.coupon_refund_time
        ):
            reason = "待核·退款缺少发生时间"
        if reason:
            self.rejected[key] = self.reasons[row.number] = reason
            return False
        return True

    def order_for_identity(self, coupon, order):
        row = self.matched[coupon.coupon_id]
        if order.owner_account_name or row.seller in {"", "-", "商家"}:
            return order
        # Use only the source nickname as a candidate. Never treat a transfer UID
        # as a Douyin handle or mutate the ORM order, even if matching succeeds.
        from apps.worker.account_qualification import SALE_NAME_PATHS, get_path
        if any(get_path(order.raw_payload or {}, p) for p in SALE_NAME_PATHS):
            return order
        attrs = {col.key: getattr(order, col.key) for col in order.__table__.columns}
        attrs.update(owner_account_name=row.seller, raw_payload={**(order.raw_payload or {}),
                                                               "owner_account_name": row.seller})
        return SimpleNamespace(**attrs)

    def evidence(self, coupon_id):
        return {"sha256": self.checksum, "row": self.matched[coupon_id].number}

    def check_identity(self, session, version, coupon, order, match):
        """Two names can refer to the same handle. Do not override conflicting identities."""
        from apps.worker.account_qualification import AccountQualificationError, qualified_records
        nickname = self.matched[coupon.coupon_id].seller
        if nickname in {"", "-", "商家", match.account_name}:
            return
        alias = SimpleNamespace(raw_payload={"owner_account_name": nickname},
                                owner_account_name=nickname, sale_time=order.sale_time, pay_time=order.pay_time)
        if nickname in match.matched_roster_names and match.verified_seller:
            return
        records = qualified_records(session, version=version, order=alias)
        if {(r["account_id"], r["douyin_id"]) for r in records} != {(match.account_id, match.douyin_id)}:
            raise AccountQualificationError("qualification_identity_source_conflict")

    def filter_scope(self, session, scope, job_id, primary):
        from apps.worker.monthly_close_scope import monthly_fee_evidence_condition

        if scope.has_unlinked_issues or scope.held_order_ids:
            raise ValueError("unbounded settlement issue cannot be assigned to one coupon")
        held = {key for key, _ in scope.held_fee_keys}
        if held - set(primary):
            # A prior-month reversal cannot be dropped as a current-month exception.
            raise ValueError("unresolved prior-period event")
        for issue in session.scalars(select(DataQualityIssue).where(DataQualityIssue.source_run_id == job_id)):
            if issue.coupon_id in self.matched:
                reason = (issue.raw_context_json or {}).get("reason_code") or issue.issue_type
                self.rejected.setdefault(issue.coupon_id, REASONS.get(reason, f"待核·{reason}"))
        pairs = defaultdict(dict)
        for fee in session.scalars(select(SettlementFeeResult).join(
            SettlementFeeResultCurrent, SettlementFeeResultCurrent.fee_result_id == SettlementFeeResult.fee_result_id,
        ).where(SettlementFeeResult.original_business_month == self.month, monthly_fee_evidence_condition(
            scope.qualification_version_id, store_evidence_version_id=scope.store_evidence_version_id,
        ))):
            pairs[fee.coupon_id][fee.fee_direction] = fee
        for key, row in self.matched.items():
            pair = pairs[key]
            if len(self.claims[row.number]) != 1:
                self.rejected[key] = "待核·多个券ID对应同一行"
            elif key in held or set(pair) != {1, 2}:
                self.rejected.setdefault(key, "待核·双向费用凭证不完整")
            elif any(
                (f.sale_account_match_json or {}).get("laike") != self.evidence(key)
                or f.qualifying_verify_id != self.api[key][2] or f.order_id != row.order
                or f.fee_base_cent != row.receipt or f.fee_amount_cent != commission(row.receipt, f.fee_rate)
                for f in pair.values()
            ):
                self.rejected[key] = "待核·费用来源不符"
            if key not in self.rejected:
                self.eligible.add(key)
                self.responsible[key] = {pair[1].sale_store_id, pair[2].verify_store_id}
            else:
                self.reasons[row.number] = self.rejected[key]
        if not self.matched or (not self.eligible and any(not r.check() for r in self.rows)):
            raise ValueError("no reconciled Laike cohort, cannot publish a false zero")
        return replace(scope, laike_review=self, blocked_store_ids=frozenset(), unscoped_issue_count=0,
                       held_fee_keys=frozenset((key, 0) for key in (set(primary) | set(pairs)) - self.eligible))

    def withhold_blocked(self, stores):
        for key in tuple(self.eligible):
            if self.responsible[key] & stores:
                self.eligible.discard(key)
                self.rejected[key] = self.reasons[self.matched[key].number] = "待核·门店账务前置条件未满足"

    def missing_evidence(self, session):
        """Investigate export-only events against the full collected API data, including excluded orders."""
        rows = [row for row in self.index.values() if not row.check() and not self.claims[row.number]]
        orders = sorted({row.order for row in rows})
        results = defaultdict(list)
        order, coupon, verify = RawDouyinOrder, RawDouyinOrderCoupon, RawDouyinVerifyRecord
        start, end = bounds(self.month)
        for offset in range(0, len(orders), 500):
            query = select(order.order_id, order.sku_id, coupon.coupon_id, verify.verify_id,
                           verify.verify_time, verify.poi_id).select_from(order).outerjoin(
                coupon, (coupon.raw_order_id == order.id) & (coupon.order_id == order.order_id),
            ).outerjoin(verify, (verify.coupon_id == coupon.coupon_id) & (verify.verify_time >= start)
                        & (verify.verify_time < end)).where(order.order_id.in_(orders[offset:offset + 500]))
            for record in session.execute(query):
                results[record.order_id].append(record)
        table = Table(("来源行", "订单编号", "券码", "核销时间", "核销门店ID", "订单实收",
                       "接口订单 SKU", "订单券数", "本月核销记录数", "同时间门店记录数", "补查结论"), [], (6,))
        for row in rows:
            records = results[row.order]
            coupons = {r.coupon_id for r in records if r.coupon_id}
            events = [r for r in records if r.verify_id]
            same = [r for r in events if local_stamp(r.verify_time) == row.at and r.poi_id == row.poi]
            if not records:
                issue = "缺原订单"
            elif not coupons:
                issue = "订单缺关联券"
            elif not events:
                issue = "关联券缺本月核销记录"
            elif not same:
                issue = "核销时间或门店不符"
            else:
                issue = "待核券码、核销状态或多条记录"
            self.reasons[row.number] = "待核·" + issue
            table.data.append((row.number, row.order, row.code, row.at, row.poi, yuan(row.receipt),
                               records[0].sku_id if records else "", len(coupons), len(events), len(same), issue))
        return table

    def tables(self, session, billed):
        missing = self.missing_evidence(session)
        source = Table(("来源行", "订单编号", "券码", "核销时间", "核销门店", "带货昵称", "来客渠道", "带货角色",
                        "商品ID", "用户实付", "订单实收", "分流结论"), [], (10, 11))
        shadow = Table(("系统券ID", "订单编号", "核销时间", "核销ID", "接口渠道", "应结金额", "来客实收",
                        "渠道", "来源行", "核对结论", "同月下单表渠道"), [], (6, 7))
        by_order = Table(("订单编号", "下单表来源行", "成交渠道", "成交表列出券码数", "当月核销记录数",
                          "订单实收", "同单核销实收合计", "核对结论", "购买数量", "已退款券数",
                          "售后完成时间", "订单状态"), [], (6, 7))
        for order, events in self.by_order.items():
            sale = self.sales.get(order)
            note, subtotal, _ = self.compare_sale(next(iter(events.values())))
            by_order.data.append((order, sale.number if sale else None, sale.channel if sale else "",
                                  len(sale.codes) if sale else None, len(events),
                                  yuan(sale.receipt) if sale else None, yuan(subtotal), note,
                                  sale.quantity if sale else None, sale.returned if sale else None,
                                  sale.returned_at if sale else "", sale.status if sale else ""))
        rates = Table(("SKU ID", "商品ID", "商品名称", "生效日", "费率状态", "推广费率", "管理费率", "规则版本"),
                      [], (), (6, 7))
        for row in self.rows:
            result = self.reasons.get(row.number) or (
                "已计费" if self.claims[row.number] & billed else row.check() or "待核·原订单或核销证据不足")
            source.data.append((row.number, row.order, row.code, row.at, row.store, row.seller, row.channel,
                                row.role, row.product, yuan(row.user_paid), yuan(row.receipt), result))
        for key, (order, at, verify, channel, amount) in sorted(self.api.items()):
            row = self.matched.get(key)
            shadow.data.append((key, order, at, verify, channel, yuan(amount), yuan(row.receipt) if row else None,
                                row.channel if row else "", row.number if row else None,
                                "已计费" if key in billed else self.rejected.get(key, "未出账"),
                                self.sales[order].channel if order in self.sales else ""))
        rules = select(SkuFeeRule, DimSkuProductRule).outerjoin(
            DimSkuProductRule, DimSkuProductRule.sku_id == SkuFeeRule.sku_id
        ).where(SkuFeeRule.effective_date < bounds(self.month)[1].date()).order_by(
            SkuFeeRule.sku_id, SkuFeeRule.effective_date, SkuFeeRule.id)
        for rate, product in session.execute(rules):
            rates.data.append((rate.sku_id, product.product_id if product else "", rate.sku_name_snapshot,
                               str(rate.effective_date), rate.rule_status, rate.promotion_service_fee_rate,
                               rate.management_service_fee_rate, rate.rule_version))
        return {"异常及排除": Table(source.header, [r for r in source.data if r[-1] != "已计费"], source.money),
                "来客补查": missing, "接口核对": shadow, "按订单核对": by_order,
                "商品费率历史": rates, "全表分流": source}


def begin_review(session, month):
    receipt = proof(month)
    if receipt is None:
        return None
    meta, checksum = receipt
    file = folder(month) / (meta["files"][FILES[0]] + ".xlsx")
    rows = read_export(file, month)
    if len(rows) != meta["rows"] or {v.merchant for v in rows if v.merchant} != {meta["merchant"]}:
        raise ValueError("Laike evidence scope changed")
    session.info[REVIEW] = Review(month, rows, checksum)
    sales = order_rows(folder(month) / (meta["files"][FILES[1]] + ".xlsx"), month)
    session.info[REVIEW].sales = {sale.order: sale for sale in sales}
    if len(sales) != meta["orders"] or len(session.info[REVIEW].sales) != len(sales):
        raise ValueError("ambiguous Laike sales evidence")
    return session.info[REVIEW]


def verify_statements(session, review, input_hash):
    """Re-read the uncommitted statements. A failed comparison rolls back publication."""
    session.flush()
    statements = list(session.scalars(select(SettlementStatement).where(
        SettlementStatement.statement_month == review.month, SettlementStatement.is_current.is_(True),
    )))
    if not statements or any(s.monthly_close_input_sha256 != input_hash for s in statements):
        raise ValueError("missing statement or protected prior version")
    by_id = {s.statement_id: s for s in statements}
    expected = {}
    stores = {}
    for bill in statements:
        store = session.get(DimStore, bill.store_id)
        stores[bill.store_id] = Store(bill.store_id, bill.store_name_snapshot or store.store_name,
                                      store.service_store_code or "", bill.sap_code_snapshot or "")
        expected[bill.store_id] = [bill.promotion_net_fee_cent, bill.management_net_fee_cent]
    entries = session.execute(select(SettlementStatementEntry, SettlementFeeResult).outerjoin(
        SettlementFeeResult, SettlementFeeResult.fee_result_id == SettlementStatementEntry.original_fee_result_id,
    ).where(SettlementStatementEntry.statement_id.in_(by_id)).order_by(SettlementStatementEntry.statement_entry_id))
    pairs = defaultdict(dict)
    adjustments = []
    for entry, fee in entries:
        store = stores[by_id[entry.statement_id].store_id]
        if entry.source_type == 2:
            adjustments.append(Adjustment(store, entry.order_id, entry.coupon_id, entry.fee_direction,
                                          entry.fee_amount_cent, entry.original_business_month, entry.source_record_id))
            continue
        if (not fee or entry.coupon_id not in review.eligible or entry.fee_direction in pairs[entry.coupon_id]
                or entry.fee_direction != fee.fee_direction or fee.coupon_id != entry.coupon_id
                or entry.order_id != review.matched[entry.coupon_id].order
                or entry.base_amount_cent != review.matched[entry.coupon_id].receipt
                or entry.fee_amount_cent != commission(entry.base_amount_cent, fee.fee_rate)
                or store.key != (fee.sale_store_id if entry.fee_direction == 1 else fee.verify_store_id)):
            raise ValueError("statement detail did not reconcile to Laike")
        pairs[entry.coupon_id][entry.fee_direction] = fee, store
    if set(pairs) != review.eligible or any(set(pair) != {1, 2} for pair in pairs.values()):
        raise ValueError("coupon or fee direction missing from publication")
    lines = []
    for key in sorted(pairs):
        (promo, sale), (manage, verify) = pairs[key][1], pairs[key][2]
        if promo.sale_account_match_json != manage.sale_account_match_json or promo.sku_id != manage.sku_id:
            raise ValueError("inconsistent sales identity across fees")
        context = promo.sale_account_match_json
        channel = next(name for name, code in CHANNELS.items() if code == review.api[key][3])
        lines.append(Line(review.matched[key], key, context["douyin_id"], promo.sku_id, sale, verify,
                          promo.fee_rate, manage.fee_rate, context["qualification_version_id"], channel))
    # A ledger-only balance carried from the previous month has no new fee entries.
    active = {s.key for line in lines for s in (line.sale, line.verify)} | {a.store.key for a in adjustments}
    expected = {k: v for k, v in expected.items() if k in active or v != [0, 0]}
    path = folder(review.month) / f"fees-{input_hash}.xlsx"
    write_report(path, review.month, lines, adjustments, expected=expected, extra=review.tables(session, set(pairs)))
    return {"source_sha256": review.checksum, "report_sha256": digest(path), "rows": len(review.rows),
            "paired": len(lines), "fee_stores": len(expected), "adjustments": len(adjustments),
            "unmatched": sum(not r.check() and not review.claims[r.number] for r in review.index.values()),
            "promotion_cent": sum(v[0] for v in expected.values()),
            "management_cent": sum(v[1] for v in expected.values())}
