"""Companion to the two-month receipt; apply only its attested additive catalog and rate rows."""

from sqlalchemy.orm import Session
from time import monotonic, sleep

from apps.api.dy_api.models import AccountPermissionAuditLog, SettlementStatement, SettlementStatementEntry
from apps.worker.product_sync import ProductSyncItem, _update_current_snapshots, _write_history_snapshots
from scripts.settlement_rule_patch import PatchError, _fence, patch_rules


ACTOR = "ops:dydata-128-oct-nov-sku-rates"
PROPOSAL_FIELDS = ("sku_id", "product_id", "product_status_normalized", "owner_account_id", "payload_sha256")
CHANGE_REASON = "DYDATA-128 依据10月与11月原账单对应的平台规格补录双费率，执行范围为已核验SKU"
RETRYABLE_FENCE_ERRORS = {"shared heavy claim lock busy", "source writer running or awaiting retry"}


def digest_plain(value):
    return sha256(json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def attested_proposal(report):
    return digest_plain({"source": report["source_sha256"], "rates": report["proposed_rates"],
        "catalog": {sku: {field: item[field] for field in PROPOSAL_FIELDS}
                    for sku, item in report["catalog_items"].items()}})


def signed_billing(session):
    bill, entry = SettlementStatement, SettlementStatementEntry
    relevant = select(bill.statement_id).where(bill.statement_month.in_(MONTHS),
        bill.is_current.is_(True), bill.statement_status.in_((2, 3, 4)))
    headers = [tuple(row) for row in session.execute(select(bill.statement_id, bill.store_id,
        bill.statement_month, bill.version_no, bill.promotion_net_fee_cent, bill.management_net_fee_cent,
    ).where(bill.statement_id.in_(relevant)).order_by(bill.statement_id))]
    entries = [tuple(row) for row in session.execute(select(entry.statement_entry_id, entry.statement_id,
        entry.source_record_id, entry.fee_direction, entry.base_amount_cent, entry.fee_amount_cent,
    ).where(entry.statement_id.in_(relevant)).order_by(entry.statement_entry_id))]
    return {"statement_count": len(headers), "entry_count": len(entries), "digest": digest_plain([headers, entries])}


def quote_signature(rows):
    return digest_plain(sorted((row["month"], row["coupon"], direction,
        {key: format(Decimal(value).normalize(), "f") if key == "rate" else value
         for key, value in quote.items() if key != "rule_version"},
    ) for row in rows for direction, quote in row["directions"].items()))


def apply_configuration(factory, source, proposal, attestation):
    requested = {sku for sku, spec in source["skus"].items() if spec["fill_missing"]}
    if proposal["gaps"] or set(proposal["catalog_items"]) != requested or set(proposal["proposed_rates"]) != requested:
        raise ValueError("Some approved SKUs no longer have complete evidence")
    if attested_proposal(proposal) != attestation:
        raise ValueError("The live platform SKU and rate evidence differs from the verified preview")
    items = {sku: ProductSyncItem(**item) for sku, item in proposal["catalog_items"].items()}
    rated = [{"sku_id": sku, "product_id": item.product_id, "product_type": make_product(item).product_type,
        "promotion_rate": proposal["proposed_rates"][sku]["promo"],
        "management_rate": proposal["proposed_rates"][sku]["mgmt"],
        "effective_date": proposal["proposed_rates"][sku]["from"],
    } for sku, item in sorted(items.items())]
    key = "oct-nov-sku-rates-" + attestation
    audit_id = "catalog-" + key
    with factory(autoflush=False) as parent, parent.begin():
        _fence(parent)
        parent.execute(text("LOCK TABLE dim_sku_product_rules IN SHARE ROW EXCLUSIVE MODE"))
        catalog, rates = warehouse_configuration(parent, requested)
        if catalog or rates:
            raise ValueError("Catalog or SKU rate rows appeared after preview. Recheck before applying")
        protected = signed_billing(parent)
        history_id = "catalog-oct-nov-" + attestation[:40]
        for sku, item in items.items():
            observed_at = proposal["catalog_evidence"][sku]["observed_at"]
            if type(observed_at) is not int or not 946684800 <= observed_at <= 4102444800:
                raise ValueError("The catalog response has no valid platform observation timestamp")
            captured = datetime.fromtimestamp(observed_at, UTC)
            _write_history_snapshots(parent, job_id=history_id, items=[item], observed_at=captured)
            if _update_current_snapshots(parent, job_id=history_id, items=[item], observed_at=captured) != (1, 0, 0):
                raise ValueError("Catalog write was not a single insert")
        with Session(bind=parent.connection(), autoflush=False, join_transaction_mode="create_savepoint") as nested:
            options = {"source_digest": source["source_sha256"], "actor": ACTOR,
                       "change_reason": CHANGE_REASON, "idempotency_key": key}
            preview = patch_rules(nested, rated, **options)
            if not preview["can_apply"] or {row["rule_action"] for row in preview["diff"]} != {"CREATE"}:
                raise ValueError("The built-in SKU rate patch refused an additive-only batch")
            change = patch_rules(nested, rated, **options, apply=True, fingerprint=preview["fingerprint"])
        if not change["applied"] or len(change["diff"]) != len(items) or signed_billing(parent) != protected:
            raise ValueError("The transaction failed its signed statement or rate write checks")
        after = {"attestation": attestation, "sku_count": len(items), "bills": protected,
                 "versions": {row["sku_id"]: row["created_rule_version"] for row in change["diff"]},
                 "quote_signature": quote_signature(proposal["quotes"]), "catalog_run_id": history_id}
        parent.add(AccountPermissionAuditLog(audit_id=audit_id, action="SKU_CATALOG_EVIDENCE_SUPPLEMENT",
            result="success", actor_user_id=None, actor_username=ACTOR, actor_role="ops", target_user_id=None,
            target_username=None, before_json={"rows": [], "source_sha256": source["source_sha256"]},
            after_json={**after, "platform_evidence": proposal["catalog_evidence"]}, created_at=datetime.now(UTC)))
        parent.flush()
    return after


def readback(session, source, attestation):
    record = session.get(AccountPermissionAuditLog, "catalog-oct-nov-sku-rates-" + attestation)
    if record is None or record.after_json["attestation"] != attestation:
        raise ValueError("No committed catalog and rate supplement is available")
    scope = source["skus"]
    targets = {sku for sku, spec in scope.items() if spec["fill_missing"]}
    catalog, rules = warehouse_configuration(session, scope)
    configuration = report_configuration(scope, catalog, rules)
    actual = {row.sku_id: row for sku in targets for row in rules[sku]
              if row.rule_version == record.after_json["versions"].get(sku)}
    if set(actual) != targets or not targets.issubset(catalog):
        raise ValueError("The applied SKU rows did not reconcile to the operation receipt")
    if any(row["sku"] in targets and (row["rule"] is None or row["rule"]["status"] != 1
            or Decimal(row["rule"]["promo"]) != Decimal(row["reference_rate"])
            or Decimal(row["rule"]["mgmt"]) != Decimal(row["reference_rate"])) for row in configuration):
        raise ValueError("A reference verification date did not pick up the applied rates")
    quotes = quote_cohort(session, targets, {}, {})
    return {"read_at": datetime.now(UTC).isoformat(), "source_sha256": source["source_sha256"],
        "receipt": {k: v for k, v in record.after_json.items() if k != "platform_evidence"},
        "configuration": configuration, "quotes": quotes, "versions": {sku: packed_rule(row) for sku, row in actual.items()},
        "bills": signed_billing(session), "quotes_match_preview": quote_signature(quotes) == record.after_json["quote_signature"]}


if __name__ == "__main__" and globals().get("sku_rate_operation") in {"apply", "readback"}:
    signal.alarm(190)
    requested_scope = read_scope(sku_rate_scope)
    session_factory = get_session_factory()
    if sku_rate_operation == "apply":
        with session_factory(autoflush=False) as checked:
            checked.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
            checked.execute(text("SET LOCAL statement_timeout = '12s'"))
            replay = checked.get(AccountPermissionAuditLog, "catalog-oct-nov-sku-rates-" + sku_rate_attestation)
            proposal = audit(checked, requested_scope) if replay is None else None
        if proposal is not None:
            deadline = monotonic() + 110
            while True:
                try:
                    apply_configuration(session_factory, requested_scope, proposal, sku_rate_attestation)
                    break
                except PatchError as exc:
                    if str(exc) not in RETRYABLE_FENCE_ERRORS or monotonic() >= deadline:
                        raise
                sleep(5)
    with session_factory(autoflush=False) as verified:
        verified.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        verified.execute(text("SET LOCAL statement_timeout = '12s'"))
        print(json.dumps({"oct_nov_sku_rate_readback": readback(verified, requested_scope, sku_rate_attestation)},
                         ensure_ascii=True, default=str))
