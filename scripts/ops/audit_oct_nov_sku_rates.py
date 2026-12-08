"""Check the reference SKU versions and replay the production fee calculator."""

from base64 import b64decode
from collections import defaultdict
from dataclasses import asdict
from datetime import UTC, date, datetime
from decimal import Decimal
from gzip import decompress
from hashlib import sha256
import json
import re
import signal
from unittest.mock import patch

from sqlalchemy import or_, select, text

from apps.api.dy_api.commission_classification import commission_product_type, maintained_type
from apps.api.dy_api.db import get_session_factory
from apps.api.dy_api.models import (
    DimSkuProductRule, JobRun, RawDouyinOrder, RawDouyinOrderCoupon, RawDouyinVerifyRecord,
    SettlementMonthClose, SkuFeeRule,
)
from apps.worker import settlement
from apps.worker.missing_fee_repair import NewFeeQuote, NewFeeQuoteError
from apps.worker.pipeline import build_douyin_client_from_env
from apps.worker.product_sync import (
    PLATFORM_FIELD_MAP, ProductSyncPayloadError, _normalize_douyin_online_rows,
    parse_normalized_product_page, product_response_data,
)


MONTHS = ("2026-10", "2026-11")
DIRECTIONS = (settlement.PROMOTION_FEE, settlement.MANAGEMENT_FEE)


def read_scope(encoded):
    body = decompress(b64decode(encoded, validate=True))
    if len(body) > 50_000:
        raise ValueError("Excessive SKU review scope")
    scope = json.loads(body)
    if not re.fullmatch(r"[0-9a-f]{64}", scope["source_sha256"]) or not 1 <= len(scope["skus"]) <= 100:
        raise ValueError("Invalid SKU review scope")
    for sku, spec in scope["skus"].items():
        if (not sku.isascii() or not sku.isdecimal() or not spec["product"].isascii() or not spec["product"].isdecimal()
                or not spec["months"] or set(spec["months"]) - set(MONTHS)):
            raise ValueError("Invalid SKU or reference month")
        for month, period in spec["months"].items():
            if (not 0 < Decimal(period["rate"]) <= 1 or not period["ref_days"]
                    or not all(date.fromisoformat(day).isoformat()[:7] == month for day in period["ref_days"])):
                raise ValueError("Invalid reference rate or date")
    return scope


def warehouse_configuration(session, scope):
    catalog = {row.sku_id: row for row in session.scalars(select(DimSkuProductRule).where(
        DimSkuProductRule.sku_id.in_(scope),
    ))}
    rules = defaultdict(list)
    for rule in session.scalars(select(SkuFeeRule).where(SkuFeeRule.sku_id.in_(scope)).order_by(
        SkuFeeRule.effective_date, SkuFeeRule.id,
    )):
        rules[rule.sku_id].append(rule)
    return catalog, rules


def available_rule(rules, day):
    return next((rule for rule in reversed(rules) if rule.effective_date <= day), None)


def packed_rule(row):
    if row is None:
        return None
    return {"version": row.rule_version, "from": row.effective_date.isoformat(), "status": row.rule_status,
            "promo": str(row.promotion_service_fee_rate), "mgmt": str(row.management_service_fee_rate)}


def report_configuration(scope, catalog, rules):
    rows = []
    for sku, spec in scope.items():
        product = catalog.get(sku)
        for month, period in spec["months"].items():
            for day in period["ref_days"]:
                row = available_rule(rules[sku], date.fromisoformat(day))
                rows.append({"sku": sku, "reference_product": spec["product"], "month": month, "date": day,
                    "reference_rate": period["rate"], "catalog_product": product.product_id if product else None,
                    "catalog_status": product.product_status_normalized if product else None, "rule": packed_rule(row)})
    return rows


def official_catalog(groups):
    client = build_douyin_client_from_env()
    records = {}
    requested = sorted(groups)
    for start in range(0, len(requested), 10):
        batch = requested[start:start + 10]
        data = product_response_data(client.query_online_products_by_id(batch), "Product ID")
        products = data.get("product_onlines")
        if not isinstance(products, list):
            raise ProductSyncPayloadError("Product lookup has no product list")
        for row in products:
            product_id = str((row.get("product") or {}).get("product_id"))
            if product_id not in batch or product_id in records:
                raise ProductSyncPayloadError("Product lookup returned an unexpected or duplicate ID")
            records[product_id] = row
    evidence, items, gaps = {}, {}, {}
    for product_id, sku_ids in sorted(groups.items()):
        row = records.get(product_id)
        if row is None:
            gaps.update(dict.fromkeys(sku_ids, "platform_product_not_returned"))
            continue
        response = client.query_product_skus(product_id, sorted(sku_ids))
        try:
            data = product_response_data(response, "SKU")
        except ProductSyncPayloadError:
            gaps.update(dict.fromkeys(sku_ids, "platform_sku_query_rejected"))
            continue
        found = {}
        raw_skus = data.get("skus")
        if not isinstance(raw_skus, list):
            gaps.update(dict.fromkeys(sku_ids, "platform_sku_list_missing"))
            continue
        for sku_row in raw_skus:
            sku_id = str(sku_row.get("sku_id"))
            if sku_id not in sku_ids or sku_id in found:
                raise ProductSyncPayloadError("SKU lookup returned an unexpected or duplicate ID")
            found[sku_id] = sku_row
        for sku_id in sorted(sku_ids):
            variant = found.get(sku_id)
            if variant is None or type(variant.get("status")) is not int or variant["status"] != 1:
                gaps[sku_id] = "platform_exact_sku_missing_or_not_online"
                continue
            normalized, skipped = _normalize_douyin_online_rows([{**row, "sku": {}, "skus": [variant]}])
            page = parse_normalized_product_page({"items": normalized, "skippedCount": skipped,
                                                   "hasMore": False, "nextCursor": None})
            if page.invalid_items or len(page.items) != 1:
                gaps[sku_id] = "platform_catalog_identity_incomplete"
                continue
            item = page.items[0]
            if (item.sync_status != "SUCCESS" or item.product_status_normalized not in {"ACTIVE", "INACTIVE"}
                    or item.product_id != product_id or item.sku_id != sku_id or not item.owner_account_id):
                gaps[sku_id] = "platform_catalog_status_or_owner_unproven"
                continue
            items[sku_id] = item
            evidence[sku_id] = {"product": row["product"], "online_status": row.get("online_status"),
                                "sku": variant, "observed_at": (response.get("extra") or {}).get("now")}
    return items, evidence, gaps


def make_product(item):
    product = DimSkuProductRule(sku_id=item.sku_id, product_scope="", product_type="", is_service_product=False,
                                is_active_product=item.product_status_normalized == "ACTIVE")
    for column, field in PLATFORM_FIELD_MAP.items():
        setattr(product, column, getattr(item, field))
    product.product_type = commission_product_type(maintained_type(product, product.product_type, {}), participates=True)
    return product


def quote_one(session, month, order, coupon, direction):
    try:
        quote = settlement._materialize_dual_fee_direction(
            session, order=order, coupon=coupon, direction=direction, calculation_run_id="oct-nov-sku-rate-preview",
            current=None, quote_only=True, accounting_month=month,
        )
    except NewFeeQuoteError as exc:
        return {"reason": str(exc)}
    if not isinstance(quote, NewFeeQuote):
        raise ValueError("Expected the normal calculator to return a fee quote or an explicit exclusion")
    return {"reason": "eligible", "fee_cent": quote.fee_amount_cent, "receipt_cent": quote.source_amount_cent,
        "base_cent": quote.fee_base_cent, "refund_cent": quote.refunded_amount_cent, "rate": str(quote.fee_rate),
        "sale_store_id": quote.sale_store_id, "verify_store_id": quote.verify_store_id,
        "verify_at": quote.qualifying_verify_time.isoformat(), "rule_version": quote.rule_version}


def quote_cohort(session, skus, scenario, products):
    order, coupon, verify = RawDouyinOrder, RawDouyinOrderCoupon, RawDouyinVerifyRecord
    live_scalar, live_matcher = session.scalar, settlement._match_fee_rule

    def match_rule(db, sku, day):
        current = live_matcher(db, sku, day)
        if current is None and day.strftime("%Y-%m") in MONTHS:
            return scenario.get(sku)
        return current

    def scalar(statement, *args, **kwargs):
        descriptions = getattr(statement, "column_descriptions", ())
        if len(descriptions) == 1 and descriptions[0].get("entity") is DimSkuProductRule:
            params = statement.compile().params
            if len(params) == 1 and (sku := next(iter(params.values()))) in products:
                return products[sku]
        return live_scalar(statement, *args, **kwargs)

    report = []
    for month in MONTHS:
        start, end = settlement._accounting_month_bounds(month)
        candidates = session.execute(select(order, coupon).join(
            coupon, coupon.raw_order_id == order.id,
        ).join(verify, verify.coupon_id == coupon.coupon_id).where(
            verify.verify_time >= start, verify.verify_time < end,
            or_(order.sku_id.in_(skus), verify.sku_id.in_(skus)),
        )).unique().all()
        close = session.get(SettlementMonthClose, month)
        if close is None:
            raise ValueError("No certified month-end calculation evidence for a requested month")
        job = session.get(JobRun, close.source_job_id)
        version = (job.metadata_json or {}).get("store_evidence_version_id") if job else None
        if version:
            session.info["monthly_store_evidence_version_id"] = version
        for raw_order, raw_coupon in candidates:
            actual, uncertain = settlement._monthly_verify_for_close(session, raw_coupon.coupon_id, month)
            record = actual or uncertain
            if record is None or record.verify_time is None or not start <= record.verify_time < end:
                continue
            row = {"month": month, "sku": raw_order.sku_id, "verify_sku": record.sku_id,
                "order_id": raw_order.order_id, "coupon": sha256(raw_coupon.coupon_id.encode()).hexdigest()[:24],
                "verify_at": record.verify_time.isoformat(), "poi": record.poi_id, "directions": {}}
            if raw_order.sku_id not in skus or record.sku_id != raw_order.sku_id:
                row["directions"] = {d: {"reason": "order_verify_sku_conflict"} for d in DIRECTIONS}
            else:
                with patch.object(settlement, "_match_fee_rule", side_effect=match_rule), patch.object(session, "scalar", side_effect=scalar):
                    row["directions"] = {d: quote_one(session, month, raw_order, raw_coupon, d) for d in DIRECTIONS}
            report.append(row)
        session.info.pop("monthly_store_evidence_version_id", None)
    return report


def audit(session, source):
    scope = source["skus"]
    catalog, rules = warehouse_configuration(session, scope)
    candidates = {sku: spec for sku, spec in scope.items() if spec["fill_missing"]}
    groups = defaultdict(set)
    for sku, spec in candidates.items():
        if sku not in catalog:
            groups[spec["product"]].add(sku)
    items, evidence, gaps = official_catalog(groups) if groups else ({}, {}, {})
    transient = {sku: make_product(item) for sku, item in items.items()}
    scenario = {}
    for sku, spec in candidates.items():
        product = catalog.get(sku) or transient.get(sku)
        if product is None:
            continue
        rates = {Decimal(period["rate"]) for period in spec["months"].values()}
        if product.product_id != spec["product"] or len(rates) != 1:
            gaps[sku] = "catalog_or_rate_identity_conflict"
            continue
        if any(rule.effective_date <= date(2026, 11, 30) for rule in rules[sku]):
            gaps[sku] = "historical_rule_already_exists"
            continue
        rate = rates.pop()
        effective_date = date(2026, 10, 1)
        scenario[sku] = SkuFeeRule(sku_id=sku, rule_version="preview-oct-nov-" + sku,
            sku_name_snapshot=product.sku_name, product_scope_snapshot=product.product_scope,
            product_type_snapshot=product.product_type, effective_date=effective_date,
            promotion_service_fee_rate=rate, management_service_fee_rate=rate, rule_status=1)

    return {"observed_at": datetime.now(UTC).isoformat(), "source_sha256": source["source_sha256"],
        "configuration": report_configuration(scope, catalog, rules), "rule_history": {
            sku: [packed_rule(rule) for rule in versions] for sku, versions in rules.items() if versions},
        "catalog_evidence": evidence, "catalog_items": {sku: asdict(item) for sku, item in items.items()},
        "gaps": gaps, "proposed_rates": {sku: packed_rule(rule) for sku, rule in scenario.items()},
        "quotes": quote_cohort(session, candidates, scenario, transient)}


if __name__ == "__main__" and globals().get("sku_rate_operation", "preview") == "preview":
    signal.alarm(160)
    with get_session_factory()() as session:
        session.autoflush = False
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        session.execute(text("SET LOCAL statement_timeout = '12s'"))
        print(json.dumps({"oct_nov_sku_rates": audit(session, read_scope(sku_rate_scope))},
                         ensure_ascii=True, default=str))
