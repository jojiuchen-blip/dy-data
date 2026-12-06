"""Read seller evidence in its original identity namespace."""
import hashlib
import logging
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from apps.api.dy_api.models import (
    AccountQualificationObservation, AccountQualificationSnapshot, RawDouyinClue, RawDouyinOrder,
)
from apps.worker.collectors.normalizers import get_path, text
from apps.worker.collectors.orders import ORDER_DOUYIN_ID_PATHS, ORDER_SALE_ROLE_PATHS, order_owner_account_source

OFFICIAL_ORDER_ID_PATHS = ORDER_DOUYIN_ID_PATHS[1:]
CLUE_DOUYIN_ID_PATH = "clue.author_douyin_id"
DAILY_DOUYIN_ID_PATH = "daily_roster.douyin_id"
ORDER_UID_PAIR_PATH = "order.transfer_uid.douyin_id"
TRANSFER_UID_PATHS = ("sale_info.transfer_uid", "order_sale_info.transfer_uid")
DAILY_ROSTER_SOURCE = "daily_sale_identity"
DAILY_ROSTER_PREFIX = "sale-identity-roster-"
LEGACY_DAILY_ROSTER_POLICY = "settlement-daily-sale-identity-v1"
DAILY_ROSTER_POLICY = "settlement-daily-sale-identity-v2"
ROSTER_NAME_FIELDS = ("douyin_id", "douyin_nickname")
ROSTER_CHANGE_FIELDS = (
    *ROSTER_NAME_FIELDS, "douyin_uid", "account_id", "poi_id", "store_id",
    "account_type", "binding_status", "qualification_status",
)
VERIFIED_ID_PATHS = (*OFFICIAL_ORDER_ID_PATHS, CLUE_DOUYIN_ID_PATH, DAILY_DOUYIN_ID_PATH, ORDER_UID_PAIR_PATH)
SHANGHAI = ZoneInfo("Asia/Shanghai")


class SaleIdentityError(ValueError):
    """The seller has conflicting or invalid source evidence."""

    def __init__(self, reason: str, *, douyin_ids: Iterable[str | None] = ()):
        super().__init__(reason)
        self.douyin_ids = frozenset(douyin_ids)


@dataclass(frozen=True)
class VerifiedSeller:
    douyin_id: str
    source_field: str
    source_ids: tuple[str, ...]


def uses_reviewed_craftsman_identity(order) -> bool:
    payload = getattr(order, "raw_payload", None) or {}
    return any(text(get_path(payload, path)) == "职人" for path in ORDER_SALE_ROLE_PATHS)


def order_seller(order) -> VerifiedSeller | None:
    payload = getattr(order, "raw_payload", None) or {}
    handles = [(path, handle) for path in OFFICIAL_ORDER_ID_PATHS if (handle := text(get_path(payload, path)))]
    if not handles:
        return None
    source, value = handles[0]
    if value != getattr(order, "owner_douyin_uid", None) or any(handle != value for _, handle in handles):
        raise SaleIdentityError("qualification_identity_source_conflict")
    return VerifiedSeller(value, source, (getattr(order, "order_id", ""),))


def _official_transfer_uid(order) -> str | None:
    payload = getattr(order, "raw_payload", None) or {}
    source, raw = order_owner_account_source(payload)
    if source not in TRANSFER_UID_PATHS:
        return None
    value = text(raw)
    values = {uid for path in TRANSFER_UID_PATHS if (uid := text(get_path(payload, path)))}
    if value is None or value != getattr(order, "owner_account_id", None) or values != {value}:
        raise SaleIdentityError("qualification_identity_source_conflict")
    return value


def paired_order_scope(cutoff_at: datetime):
    model = RawDouyinOrder
    return and_(model.owner_douyin_uid.is_not(None), model.source_run_id.is_not(None),
                func.coalesce(model.pay_time, model.sale_time) < cutoff_at)


def paired_order_seller(session: Session, order, *, cutoff_at: datetime) -> VerifiedSeller | None:
    transfer_uid = _official_transfer_uid(order)
    if transfer_uid is None:
        return None
    model = RawDouyinOrder
    rows = session.execute(select(model.order_id, model.owner_account_id, model.owner_douyin_uid, model.raw_payload)
                           .where(model.owner_account_id == transfer_uid, paired_order_scope(cutoff_at))
                           .order_by(model.order_id)).mappings()
    identities = {}
    for row in rows:
        source = SimpleNamespace(**row)
        if _official_transfer_uid(source) != transfer_uid:
            continue
        seller = order_seller(source)
        if seller is not None:
            # One real original source per identity is sufficient.
            identities.setdefault(seller.douyin_id, seller.source_ids[0])
    if len(identities) > 1:
        raise SaleIdentityError("qualification_identity_ambiguous", douyin_ids=identities)
    if identities:
        handle, order_id = next(iter(identities.items()))
        return VerifiedSeller(handle, ORDER_UID_PAIR_PATH, (order_id,))
    return None


def same_order_clue_seller(
    session: Session, order, *, sale_name: str, cutoff_at: datetime,
) -> VerifiedSeller | None:
    order_id = getattr(order, "order_id", None)
    if not order_id:
        return None
    clue = RawDouyinClue
    rows = session.execute(select(clue.clue_row_key, clue.raw_payload["order_id"].as_string(),
        clue.raw_payload["author_nickname"].as_string(), clue.raw_payload["author_douyin_id"].as_string(),
    ).where(clue.order_id == order_id, clue.author_nickname == sale_name,
        clue.source_run_id.is_not(None), clue.source_file.is_(None),
        clue.create_time_detail < cutoff_at, clue.raw_payload["author_douyin_id"].as_string().is_not(None),
    ).order_by(clue.clue_row_key))
    identities = {}
    for row_id, raw_order_id, raw_name, raw_handle in rows:
        handle = text(raw_handle)
        if text(raw_order_id) == order_id and text(raw_name) == sale_name and handle:
            identities.setdefault(handle, []).append(row_id)
    if len(identities) > 1:
        raise SaleIdentityError("qualification_identity_ambiguous", douyin_ids=identities)
    if identities:
        handle, source_ids = next(iter(identities.items()))
        return VerifiedSeller(handle, CLUE_DOUYIN_ID_PATH, tuple(source_ids))
    return None


def shanghai_day(value: datetime) -> date:
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(SHANGHAI).date()


def daily_roster_id(day: date) -> str:
    return DAILY_ROSTER_PREFIX + day.isoformat()


def _daily_roster_snapshot(session: Session, content_sha256: str) -> AccountQualificationSnapshot:
    from apps.worker.account_qualification import digest

    snapshot = session.get(AccountQualificationSnapshot, content_sha256)
    if (snapshot is None or snapshot.policy_version not in {DAILY_ROSTER_POLICY, LEGACY_DAILY_ROSTER_POLICY}
            or digest({"policy": snapshot.policy_version, "records": snapshot.records_json}) != content_sha256):
        raise SaleIdentityError("qualification_daily_roster_source_digest_mismatch")
    return snapshot


def _uids_by_handle(records: list[dict]) -> dict[str, set[str | None]]:
    results = {}
    for row in records:
        if handle := text(row.get("douyin_id")):
            results.setdefault(handle, set()).add(text(row.get("douyin_uid")))
    return results


def _roster_bindings(
    records: list[dict], fields: tuple[str, ...], *, compare_uids: bool, fallback_handles: set[str],
) -> dict[tuple[str, str], list[dict]]:
    entries = {}
    for row in records:
        handle = text(row.get("douyin_id"))
        uid = text(row.get("douyin_uid")) if compare_uids else None
        key = ("douyin_uid", uid) if uid and handle not in fallback_handles else ("douyin_id", handle)
        if key[1]:
            projected = tuple(row.get(field) for field in fields)
            entries.setdefault(key, set()).add(projected)
    return {
        key: [dict(zip(fields, values)) for values in sorted(bindings, key=lambda row: tuple("" if item is None else str(item) for item in row))]
        for key, bindings in entries.items()
    }


def _daily_roster_changes(previous: AccountQualificationSnapshot, current: list[dict], day: date) -> list[dict]:
    has_full_predecessor = previous.policy_version == DAILY_ROSTER_POLICY
    prior_rows = previous.records_json
    if not has_full_predecessor:
        prior_rows = [{"douyin_id": row["douyin_id"], "douyin_nickname": row["nickname"]} for row in prior_rows]
    fields = ROSTER_CHANGE_FIELDS if has_full_predecessor else ROSTER_NAME_FIELDS
    prior_uids, current_uids = _uids_by_handle(prior_rows), _uids_by_handle(current)
    fallback_handles = set()
    for handle in prior_uids.keys() & current_uids.keys():
        observed_uids = prior_uids[handle] | current_uids[handle]
        if None in observed_uids and len(observed_uids) <= 2:
            fallback_handles.add(handle)
    before = _roster_bindings(prior_rows, fields, compare_uids=has_full_predecessor, fallback_handles=fallback_handles)
    after = _roster_bindings(current, fields, compare_uids=has_full_predecessor, fallback_handles=fallback_handles)
    return [
        {"identity_field": key[0], "identity": key[1], "first_observed_on": day.isoformat(),
         "before": before.get(key, []), "after": after.get(key, [])}
        for key in sorted(before.keys() | after.keys()) if before.get(key) != after.get(key)
    ]


def capture_daily_roster(session: Session, *, records: list[dict], source_run_id: str, captured_at: datetime) -> str | None:
    """Keep the first certified workbook and the changes observed each day."""
    from apps.worker.account_qualification import (
        MAX_SNAPSHOT_BYTES, _insert_once, canonical_bytes, canonical_records,
        digest, lock_observation_writes, utc,
    )
    from apps.worker.browser_exports.backend_aweme_proof import is_complete_export_task

    proof = getattr(records, "proof", {})
    task = proof.get("export_task")
    if (getattr(records, "source_type", None) != "backend_workbook"
            or proof.get("complete") is not True or proof.get("record_count") != len(records)
            or not records or not is_complete_export_task(task)):
        return None
    metadata = task["completed_task"]
    started = datetime.fromtimestamp(metadata["generate_start_time"], UTC)
    ended = datetime.fromtimestamp(metadata["generate_complete_time"], UTC)
    day = shanghai_day(ended)
    if shanghai_day(started) != day or shanghai_day(captured_at) != day or ended > utc(captured_at):
        return None
    observation_id = daily_roster_id(day)
    if session.get(AccountQualificationObservation, observation_id) is not None:
        return observation_id
    identities = canonical_records(records, allow_unverified_qualification=True)
    encoded = canonical_bytes({"policy": DAILY_ROSTER_POLICY, "records": identities})
    content = hashlib.sha256(encoded).hexdigest() if len(encoded) <= MAX_SNAPSHOT_BYTES else None

    lock_observation_writes(session)
    observation = AccountQualificationObservation
    if session.get(observation, observation_id) is not None:
        return observation_id
    previous = session.scalar(select(observation).where(
        observation.observation_id >= DAILY_ROSTER_PREFIX, observation.observation_id < observation_id,
        observation.source_type == DAILY_ROSTER_SOURCE, observation.state == "success",
        observation.complete.is_(True), observation.content_sha256.is_not(None),
    ).order_by(observation.observation_id.desc()).limit(1))
    evidence = {
        "export_task": task, "workbook_sha256": proof.get("workbook_sha256"), "record_count": len(records),
        "source_columns": proof.get("source_columns", {}), "full_content_sha256": content,
        "previous_observation_id": None, "changes": [],
    }
    if content is None:
        evidence["full_capture_error"] = "qualification_snapshot_size_limit"
        logging.getLogger(__name__).warning("daily_sale_identity_capture_rejected: qualification_snapshot_size_limit")
    if previous is not None and content is not None:
        evidence["previous_observation_id"] = previous.observation_id
        try:
            previous_content = previous.proof_json.get("full_content_sha256") or previous.content_sha256
            previous_snapshot = _daily_roster_snapshot(session, previous_content)
        except SaleIdentityError as exc:
            evidence["comparison_error"] = str(exc)
            logging.getLogger(__name__).warning("daily_sale_identity_comparison_failed: %s", exc)
        else:
            evidence["changes"] = _daily_roster_changes(previous_snapshot, identities, day)

    if content is not None:
        _insert_once(session, AccountQualificationSnapshot, dict(
            content_sha256=content, records_json=identities, record_count=len(identities),
            policy_version=DAILY_ROSTER_POLICY,
        ), "content_sha256")
    # Keep the immutable nickname index readable by the previous release.
    # The same observation also holds the checked digest of the full evidence.
    pairs = {(name, text(record.get("douyin_id"))) for record in records
             if (name := str(record.get("douyin_nickname") or "").strip())}
    names = [{"nickname": name, "douyin_id": handle}
             for name, handle in sorted(pairs, key=lambda pair: (pair[0], pair[1] or ""))]
    names_digest = digest({"policy": LEGACY_DAILY_ROSTER_POLICY, "records": names})
    _insert_once(session, AccountQualificationSnapshot, dict(
        content_sha256=names_digest, records_json=names, record_count=len(names),
        policy_version=LEGACY_DAILY_ROSTER_POLICY,
    ), "content_sha256")
    _insert_once(session, observation, dict(
        observation_id=observation_id, source_run_id=source_run_id, source_type=DAILY_ROSTER_SOURCE,
        started_at=started, ended_at=ended, state="success", complete=True, content_sha256=names_digest, proof_json=evidence,
    ), "observation_id")
    return observation_id


def daily_roster_names(session: Session, content_sha256: str) -> dict[str, set[str | None]]:
    cache = session.info.setdefault("daily_sale_identity_rosters", {})
    if content_sha256 not in cache:
        snapshot = _daily_roster_snapshot(session, content_sha256)
        name_field = "nickname" if snapshot.policy_version == LEGACY_DAILY_ROSTER_POLICY else "douyin_nickname"
        names = {}
        for row in snapshot.records_json:
            if name := row.get(name_field):
                names.setdefault(name, set()).add(text(row.get("douyin_id")))
        cache[content_sha256] = names
    return cache[content_sha256]


def daily_roster_seller(session: Session, order, *, sale_name: str, cutoff_at: datetime) -> VerifiedSeller | None:
    sale_at = getattr(order, "pay_time", None) or getattr(order, "sale_time", None)
    if sale_at is None:
        return None
    observation_id = daily_roster_id(shanghai_day(sale_at))
    observation = session.get(AccountQualificationObservation, observation_id)
    if (observation is None or observation.source_type != DAILY_ROSTER_SOURCE
            or observation.state != "success" or not observation.complete or observation.content_sha256 is None):
        return None
    ended = observation.ended_at
    if ended is None or (ended if ended.tzinfo else ended.replace(tzinfo=UTC)) >= cutoff_at:
        return None
    handles = daily_roster_names(session, observation.content_sha256).get(sale_name, ())
    if len(handles) > 1:
        raise SaleIdentityError("qualification_identity_ambiguous", douyin_ids=handles)
    handle = next(iter(handles), None)
    if handle:
        return VerifiedSeller(handle, DAILY_DOUYIN_ID_PATH, (observation_id, observation.content_sha256))
    return None
