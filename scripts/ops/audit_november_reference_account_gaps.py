"""Trace the frozen November identity and store evidence of 25 reference coupons."""

from base64 import b64decode
from collections import Counter
from datetime import UTC, datetime
from hashlib import sha256
import json
import signal

from sqlalchemy import func, select, text

from apps.api.dy_api.db import get_session_factory
from apps.api.dy_api.models import JobRun, RawDouyinOrder, RawDouyinOrderCoupon, SettlementMonthClose
from apps.worker import account_qualification as qualification, settlement
from apps.worker.collectors.normalizers import get_path, text as source_text
from apps.worker.collectors.orders import order_owner_account_source


MONTH = "2026-11"
SCOPE_SHA = "0527aa01f1a38ab88b77c5635230f932d765811b1f19b93b946435efa58bc702"
SELLER_UID_PATHS = (
    "owner_douyin_uid", "order_sale_info.transfer_douyin_uid", "sale_info.transfer_douyin_uid",
    "order_sale_info.transfer_uid", "sale_info.transfer_uid", "transfer_douyin_uid", "transfer_uid",
)


def _key(value):
    return sha256(str(value).encode()).hexdigest()[:24] if value else None


def _scope(encoded):
    scope_bytes = b64decode(encoded, validate=True)
    if sha256(scope_bytes).hexdigest() != SCOPE_SHA:
        raise ValueError("November account review scope changed")
    rows = json.loads(scope_bytes)
    if len({row["coupon"] for row in rows}) != len(rows) or len(rows) != 25:
        raise ValueError("Expected 25 exact account review coupons")
    return rows


def _audit(session, targets):
    close = session.get(SettlementMonthClose, MONTH)
    job = session.get(JobRun, close.source_job_id)
    store_version_id = job.metadata_json["store_evidence_version_id"]
    session.info["monthly_store_evidence_version_id"] = store_version_id
    version = qualification.frozen_version(session, MONTH)
    if version.version_id != close.qualification_version_id:
        raise ValueError("The frozen November roster disagrees with the close")
    snapshot = session.get(qualification.Snapshot, version.content_sha256)
    evidence = qualification._store_evidence(session, version)
    observation = session.get(qualification.Observation, version.observation_id)
    roster = snapshot.records_json
    coupon = RawDouyinOrderCoupon
    coupon_key = func.left(func.encode(func.sha256(func.convert_to(coupon.coupon_id, "UTF8")), "hex"), 24)
    linked = {_key(item.coupon_id): (order, item) for order, item in session.execute(
        select(RawDouyinOrder, coupon).join(coupon, coupon.raw_order_id == RawDouyinOrder.id)
        .where(coupon_key.in_({target["coupon"] for target in targets})),
    )}
    result = []
    for target in targets:
        order, item = linked[target["coupon"]]
        verify, conflict = settlement._monthly_verify_for_close(session, item.coupon_id, MONTH)
        if (order.order_id != item.order_id or _key(order.order_id) != target["order"]
                or verify is None or _key(verify.verify_id) != target["verify"] or conflict is not None
                or verify.cancel_time is not None):
            raise ValueError("A reviewed order, coupon or verification anchor changed")

        name_field, name = qualification.order_sale_name(order)
        raw = order.raw_payload or {}
        owner_field, owner = order_owner_account_source(raw)
        candidate_details = []
        candidates = []
        try:
            candidates = qualification._frozen_name_candidates(session, version=version, order=order)
            match = qualification.qualified_sale_match(session, version=version, order=order)
        except qualification.AccountQualificationError as error:
            reason = str(error)
            matched_store = None
        else:
            reason = "matched"
            matched_store = _key(match.store_id)
        for record in candidates:
            poi = source_text(record.get("poi_id"))
            account = record["account_id"]
            store_by_account = evidence.account_store_ids(account)
            store_by_poi = evidence.poi_store_ids(poi) if poi else ()
            candidate_details.append({
                "identity": _key(f"{account}:{record.get('douyin_id')}"), "kind": record["account_type"],
                "status": record["binding_status"], "has_poi": bool(poi), "direct_store_matches": len(store_by_account),
                "roster_poi_matches": len(store_by_poi), "owner_field_matches_account": bool(owner and owner == account),
                "same_name_in_snapshot": name in qualification._roster_names(record),
            })
        seller_uids = {path: source_text(get_path(raw, path)) for path in SELLER_UID_PATHS}
        seller_uids = {path: value for path, value in seller_uids.items() if value}
        result.append({
            "target": target["coupon"], "order": target["order"], "reason": reason, "prior_reason": target["reason"],
            "matched_store": matched_store, "order_name_sha": _key(name), "name_field": name_field,
            "owner_field": owner_field, "owner_matches_roster": sum(bool(owner and r.get("account_id") == owner) for r in roster),
            "seller_uid_paths": sorted(seller_uids), "seller_uid_matches_roster": sum(
                bool(r.get("douyin_uid") and str(r["douyin_uid"]) in seller_uids.values()) for r in roster),
            "nickname_identities": len({r["identity"] for r in candidate_details}),
            "candidate_rows": candidate_details,
            "reference_poi_matches": len(evidence.poi_store_ids(target["ref_poi"])) if target["ref_poi"] else 0,
        })
    return {"at": datetime.now(UTC).isoformat(), "roster_rows": len(roster), "roster_sha256": version.content_sha256,
            "roster_file_sha256": (observation.proof_json or {}).get("workbook_sha256") if observation else None,
            "store_evidence_version": store_version_id, "summary": dict(Counter(row["reason"] for row in result)),
            "rows": result}


if __name__ == "__main__":
    signal.alarm(85)
    with get_session_factory()(autoflush=False) as session:
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        session.execute(text("SET LOCAL statement_timeout = '12s'"))
        print(json.dumps({"november_reference_accounts": _audit(session, _scope(account_gap_scope))}, ensure_ascii=True))
