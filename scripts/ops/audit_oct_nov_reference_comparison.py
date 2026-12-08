"""Read two months of signed bills and source evidence for the supplied reference orders."""

from base64 import b64decode
from datetime import UTC, date, datetime
from hashlib import sha256
import json
import signal
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select, text

from apps.api.dy_api.dashboard_publications import commission_monthly, finance
from apps.api.dy_api.dashboard_publications.schema import heads, runs
from apps.api.dy_api.db import get_session_factory
from apps.api.dy_api.models import (
    DataQualityIssue, DimSkuProductRule, DimStore, DimStorePoiMapping, RawDouyinOrder,
    RawDouyinOrderCoupon, RawDouyinVerifyRecord, SettlementFeeResult, SettlementFeeResultCurrent,
    SettlementMonthClose, SettlementStatement, SettlementStatementEntry, SkuFeeRule,
)
from apps.api.dy_api.routes.dashboard import _visible_billing_statement_condition
from apps.worker.collectors.normalizers import first, get_path
from apps.worker.collectors.orders import ORDER_SALE_CHANNEL_PATHS, first_order_sale_channel, normalize_sale_channel
from apps.worker.receipt_amounts import parse_receipt_amount_cent, SubOrderReceipts


PERIODS = {
    "oct-nov": ("2026-10", "2026-11"),
    "aug-sep": ("2026-08", "2026-09"),
}
ZONE = ZoneInfo("Asia/Shanghai")
CODE_PATHS = ("coupon_code", "certificate_code", "verify_code", "code", "certificate.code")


def key(value):
    return sha256(str(value).encode()).hexdigest()[:24] if value else None


def clock(value):
    return value.astimezone(ZONE).isoformat(timespec="seconds") if value else None


def codes(payload):
    return sorted({key(value) for path in CODE_PATHS if (value := get_path(payload or {}, path))
                   and len(str(value)) == 15 and str(value).isdigit()})


def order_amount_source(row):
    payload = row.raw_payload or {}
    suborders = SubOrderReceipts.from_payload(payload)
    return {"order_receipt": parse_receipt_amount_cent(payload.get("receipt_amount")),
        "suborder_receipt": suborders.complete_total, "paid": row.paid_amount_cent,
        "units": parse_receipt_amount_cent(payload.get("count")),
        "source_product": str(first(payload, "product_id", "sku.product_id", "sku_info.product_id",
            "spu_id", "sku.spu_id", "sku_info.spu_id") or "") or None}


def statements(session, publication, months):
    published = set(session.scalars(select(finance.monthly.c.statement["statement_id"].as_string()).where(
        finance.monthly.c.publication_id == publication, finance.monthly.c.month.in_(months),
        finance.monthly.c.product_scope == "all", finance.monthly.c.product_type == "all",
    )))
    statement = SettlementStatement
    rows = {row.statement_id: row for row in session.scalars(select(statement).where(
        statement.statement_month.in_(months), statement.is_current.is_(True), statement.statement_status.in_((2, 3, 4)),
        _visible_billing_statement_condition(),
    ))}
    entry, fee = SettlementStatementEntry, SettlementFeeResult
    detail = [{"month": row.statement_posting_month, "original_month": row.original_business_month,
        "direction": row.fee_direction, "source_type": row.source_type, "order": key(row.order_id),
        "coupon": key(row.coupon_id), "store": rows[row.statement_id].store_id, "verify_at": clock(row.verify_time_snapshot),
        "sku": row.sku_id_snapshot, "base": row.base_amount_cent, "receipt": row.received_amount_cent_snapshot,
        "rate": row.fee_rate_snapshot, "fee": row.fee_amount_cent, "channel": row.sale_channel_snapshot,
        "verify_id": key(verify_id), "page_visible": row.statement_id in published,
    } for row, verify_id in session.execute(select(entry, fee.qualifying_verify_id).outerjoin(
        fee, fee.fee_result_id == entry.original_fee_result_id,
    ).where(entry.statement_id.in_(rows)))]
    header = [{"month": row.statement_month, "store": row.store_id, "status": row.statement_status,
        "page_visible": identifier in published, "promotion": row.promotion_net_fee_cent,
        "management": row.management_net_fee_cent,
    } for identifier, row in rows.items()]
    return header, detail


def audit(session, target_hashes, months):
    publication, cutoff = session.execute(select(heads.c.publication_id, runs.c.cutoff).join(
        runs, runs.c.id == heads.c.publication_id,
    ).where(heads.c.module == "settlement", runs.c.status == "success")).one()
    bill_headers, bill_entries = statements(session, publication, months)

    fee, current = SettlementFeeResult, SettlementFeeResultCurrent
    fee_rows = list(session.scalars(select(fee).join(current, current.fee_result_id == fee.fee_result_id).where(
        fee.original_business_month.in_(months), fee.result_status == 1,
    )))
    results = [{"month": row.original_business_month, "direction": row.fee_direction, "order": key(row.order_id),
        "coupon": key(row.coupon_id), "store": row.sale_store_id if row.fee_direction == 1 else row.verify_store_id,
        "sku": row.sku_id, "base": row.fee_base_cent, "receipt": row.source_amount_cent, "refund": row.refunded_amount_cent,
        "fee": row.fee_amount_cent, "rate": row.fee_rate, "verify_id": key(row.qualifying_verify_id),
        "verify_at": clock(row.qualifying_verify_time), "channel": row.sale_channel_normalized,
    } for row in fee_rows]

    order = RawDouyinOrder
    order_key = func.left(func.encode(func.sha256(func.convert_to(order.order_id, "UTF8")), "hex"), 24)
    known_orders = {row.order_id for row in fee_rows}
    orders = list(session.scalars(select(order).where(or_(order_key.in_(target_hashes), order.order_id.in_(known_orders)))))
    raw_orders = [{"order": key(row.order_id), "order_tail": row.order_id[-6:], "pay_at": clock(row.pay_time), "sku": row.sku_id,
        "status": row.order_status_normalized, "sale_role": row.sale_role, "sale_name": key(row.owner_account_name),
        "has_platform_seller_id": bool(row.owner_douyin_uid or row.owner_account_id),
        **order_amount_source(row),
        "channel": normalize_sale_channel(first_order_sale_channel([
            *(get_path(row.raw_payload or {}, path) for path in ORDER_SALE_CHANNEL_PATHS),
            row.sale_channel_raw, row.sale_channel,
        ])),
    } for row in orders]
    coupon, verify = RawDouyinOrderCoupon, RawDouyinVerifyRecord
    order_ids = {row.order_id for row in orders}
    coupons = list(session.scalars(select(coupon).where(coupon.order_id.in_(order_ids))))
    coupon_ids = {row.coupon_id for row in coupons}
    raw_coupons = [{"coupon": key(row.coupon_id), "order": key(row.order_id), "status": row.coupon_status_normalized,
        "refund": row.coupon_refunded_amount_cent, "refund_at": clock(row.latest_refund_at or row.coupon_refund_time),
        "receipt": parse_receipt_amount_cent((row.raw_payload or {}).get("receipt_amount")), "paid": row.coupon_paid_amount_cent,
        "codes": codes(row.raw_payload),
    } for row in coupons]
    verifies = list(session.scalars(select(verify).where(verify.coupon_id.in_(coupon_ids))))
    raw_verifies = [{"verify_id": key(row.verify_id), "coupon": key(row.coupon_id), "at": clock(row.verify_time),
        "poi": row.poi_id, "status": row.verify_status, "cancel_at": clock(row.cancel_time), "sku": row.sku_id,
        "paid": row.paid_amount_cent,
        "codes": codes(row.raw_payload),
    } for row in verifies]

    closes = list(session.scalars(select(SettlementMonthClose).where(SettlementMonthClose.business_month.in_(months))))
    job_months = {row.source_job_id: row.business_month for row in closes}
    issue = DataQualityIssue
    issue_rows = session.execute(select(issue.source_run_id, issue.order_id, issue.coupon_id, issue.issue_type,
        issue.severity, issue.raw_context_json["fee_direction"].as_integer(), issue.raw_context_json["reason_code"].as_string(),
    ).where(issue.source_run_id.in_(job_months), or_(issue.order_id.in_(order_ids), issue.coupon_id.in_(coupon_ids))))
    issues = [{"month": job_months[job], "order": key(order_id), "coupon": key(coupon_id),
        "issue": issue_type, "severity": severity, "direction": direction, "reason": reason,
    } for job, order_id, coupon_id, issue_type, severity, direction, reason in issue_rows]

    sku_ids = {row.sku_id for row in [*orders, *verifies, *fee_rows] if row.sku_id}
    product_ids = {row["source_product"] for row in raw_orders if row["source_product"]}
    master = DimSkuProductRule
    products = [{"sku": sku, "product": product} for sku, product in session.execute(select(
        master.sku_id, master.product_id,
    ).where(or_(master.sku_id.in_(sku_ids | product_ids), master.product_id.in_(product_ids))))]
    rule = SkuFeeRule
    rates = [{"sku": sku, "starts": starts, "status": status, "promotion": promotion, "management": management}
        for sku, starts, status, promotion, management in session.execute(select(
            rule.sku_id, rule.effective_date, rule.rule_status, rule.promotion_service_fee_rate, rule.management_service_fee_rate,
        ).where(rule.sku_id.in_(sku_ids | product_ids | {row["sku"] for row in products}),
                rule.effective_date < date(2026, 12, 1)))]
    stores = [{"id": store_id, "name": name, "code": code, "subject": subject}
        for store_id, name, code, subject in session.execute(select(
            DimStore.store_id, DimStore.store_name, DimStore.service_store_code, DimStore.certified_subject_name,
        ))]
    mappings = [{"poi": poi, "store": store} for poi, store in session.execute(select(
        DimStorePoiMapping.poi_id, DimStorePoiMapping.store_id,
    ).where(DimStorePoiMapping.poi_id.in_({row.poi_id for row in verifies if row.poi_id})))]

    ranking = commission_monthly.rows
    metrics = commission_monthly.METRICS
    ranking_totals = [{"month": month, **dict(zip(metrics, values, strict=True))}
        for month, *values in session.execute(select(ranking.c.month,
            *(func.sum(ranking.c[metric]) for metric in metrics),
        ).where(ranking.c.publication_id == publication, ranking.c.month.in_(months)).group_by(ranking.c.month))]
    return {"observed_at": datetime.now(UTC).isoformat(), "publication_cutoff": cutoff.isoformat(),
        "reference_order_count": len(target_hashes), "bill_headers": bill_headers, "bill_entries": bill_entries,
        "current_fee_results": results, "orders": raw_orders, "coupons": raw_coupons, "verifies": raw_verifies,
        "issues": issues, "products": products, "rates": rates, "stores": stores, "pois": mappings,
        "monthly_ranking": ranking_totals, "closes": [{"month": row.business_month, "job": row.source_job_id,
            "complete": row.is_complete, "blocked_stores": len(row.blocked_store_ids),
            "unscoped_issues": row.unscoped_issue_count, "updated_at": clock(row.updated_at),
        } for row in closes]}


if __name__ == "__main__":
    signal.alarm(100)
    period = globals().get("comparison_period", "oct-nov")
    months = PERIODS[period]
    packed = b64decode(comparison_order_hashes, validate=True)
    if not packed or len(packed) % 12 or len(packed) > 24_000:
        raise ValueError("Reference order fingerprint list is malformed or too large")
    targets = {packed[i:i + 12].hex() for i in range(0, len(packed), 12)}
    with get_session_factory()() as session:
        session.autoflush = False
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        session.execute(text("SET LOCAL statement_timeout = '12s'"))
        receipt = f"{period.replace('-', '_')}_reference"
        print(json.dumps({receipt: audit(session, targets, months)}, ensure_ascii=True, default=str))
