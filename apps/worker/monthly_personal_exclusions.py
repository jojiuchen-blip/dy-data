"""Reviewed exclusions for exact coupons in one settlement month."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from hashlib import sha256
import re
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from apps.api.dy_api.models import (
    AccountQualificationObservation, AccountQualificationSnapshot, AccountQualificationVersion, DataQualityIssue,
    FinanceOperationAudit, JobRun, RawAwemeBinding, RawDouyinOrder, RawDouyinOrderCoupon,
    RawDouyinVerifyRecord, SettlementFeeAdjustment, SettlementFeeResult, SettlementFeeResultCurrent, SettlementMonthClose,
    SettlementStatementEntry,
)
from apps.worker.account_qualification import (
    ELIGIBLE_TYPES, FIRST_MONTH, SHANGHAI, AccountQualificationError, frozen_version, order_sale_name, qualified_records,
    qualified_sale_match,
)
from apps.worker.collectors.normalizers import text as source_text
from apps.worker.collectors.orders import order_owner_account_source

ISSUE_TYPE = "dual_fee_approved_monthly_personal_exclusion"
NON_SUBACCOUNT_ISSUE_TYPE = "dual_fee_approved_monthly_non_subaccount_exclusion"
DRIFT_ISSUE_TYPE = "dual_fee_monthly_personal_exclusion_source_changed"
OPERATION = "MONTHLY_PERSONAL_COUPON_EXCLUSION"
NON_SUBACCOUNT_OPERATION = "MONTHLY_NON_SUBACCOUNT_COUPON_EXCLUSION"
TARGET = "SETTLEMENT_MONTH"
_MONTH = re.compile(r"20\d{2}-(?:0[1-9]|1[0-2])")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_MANIFEST_FIELDS = {"business_month", "source_job_id", "approval_reference", "owner_account_sha256"}
_CERTIFICATE_FIELDS = {"source_close_input_sha256", "qualification_version_id", "store_evidence_version_id"}
_NON_SUBACCOUNT_HANDLE = "non_subaccount_handle_sha256"
_BINDING_PROOF = "non_subaccount_binding_proof"
_BINDING_PROOF_FIELDS = {"source_run_id", "observed_at", "poi_sha256", "bind_status", "cooperation_mode"}
_ACTIVE_CRAFTSMAN_BINDINGS = {"2", "105"}
_MERCHANT_CRAFTSMAN_MODE = 2  # 来客职人管理的商家职人号分栏


class PersonalCouponExclusionError(ValueError):
    """The approval or its exact verified source is no longer valid."""


@dataclass(frozen=True)
class PersonalCouponExclusion:
    order_id: str
    verify_id: str
    source_sha256: str
    owner_source_field: str
    owner_account_sha256: str
    audit_id: str
    approval_sha256: str
    non_subaccount_handle_sha256: str | None = None
    qualification_version_id: str | None = None

    @property
    def issue_type(self) -> str:
        return NON_SUBACCOUNT_ISSUE_TYPE if self.non_subaccount_handle_sha256 else ISSUE_TYPE

    @property
    def description(self) -> str:
        if self.non_subaccount_handle_sha256:
            return "已核对销售账号在该账期认证子机构名单外，仅从该账期排除。"
        return "已审核为个人经营号，仅从指定账期排除。"


def _ident(value: Any, *, limit: int = 128) -> bool:
    return isinstance(value, str) and 0 < len(value) <= limit and value.strip() == value


def _sha256_text(value: Any) -> bool:
    return isinstance(value, str) and _SHA256.fullmatch(value) is not None


def _valid_binding_proof(rows: Any) -> bool:
    if not isinstance(rows, list) or not rows:
        return False
    for row in rows:
        if (not isinstance(row, dict) or row.keys() != _BINDING_PROOF_FIELDS
                or not _ident(row["source_run_id"]) or not _ident(row["observed_at"], limit=64)
                or not _sha256_text(row["poi_sha256"]) or not _ident(row["bind_status"])
                or row["bind_status"] not in _ACTIVE_CRAFTSMAN_BINDINGS
                or type(row["cooperation_mode"]) is not int or row["cooperation_mode"] != _MERCHANT_CRAFTSMAN_MODE):
            return False
        try:
            if datetime.fromisoformat(row["observed_at"]).tzinfo is None:
                return False
        except ValueError:
            return False
    return True


def _manifest(value: Any, *, receipt: bool = False) -> dict:
    fields = _MANIFEST_FIELDS | {"coupons"}
    if isinstance(value, dict) and _NON_SUBACCOUNT_HANDLE in value:
        fields.add(_NON_SUBACCOUNT_HANDLE)
    coupon_fields = {"coupon_id", "order_id"}
    if receipt:
        fields.update(_CERTIFICATE_FIELDS | {"reviewed_by"})
        if _NON_SUBACCOUNT_HANDLE in fields:
            fields.add(_BINDING_PROOF)
        coupon_fields.update({"verify_id", "source_sha256", "owner_source_field", "supersedes_audit_id"})
    if (not isinstance(value, dict) or value.keys() != fields
            or not _ident(value["business_month"]) or not _MONTH.fullmatch(value["business_month"])
            or value["business_month"] < FIRST_MONTH
            or not _ident(value["source_job_id"]) or not _ident(value["approval_reference"], limit=500)
            or not _sha256_text(value["owner_account_sha256"])
            or (_NON_SUBACCOUNT_HANDLE in fields and not _sha256_text(value[_NON_SUBACCOUNT_HANDLE]))
            or (_BINDING_PROOF in fields and not _valid_binding_proof(value[_BINDING_PROOF]))
            or (receipt and (not _ident(value["reviewed_by"])
                or not _sha256_text(value["source_close_input_sha256"])
                or not all(_ident(value[key]) for key in _CERTIFICATE_FIELDS)))):
        raise PersonalCouponExclusionError("invalid_monthly_personal_exclusion_manifest")
    coupons = value["coupons"]
    if (not isinstance(coupons, list) or not 1 <= len(coupons) <= 500
            or any(not isinstance(row, dict) or row.keys() != coupon_fields
                   or not all(_ident(row[key]) for key in ("coupon_id", "order_id"))
                   or (receipt and (not _ident(row["verify_id"]) or not _sha256_text(row["source_sha256"])
                       or not _ident(row["owner_source_field"])
                       or (row["supersedes_audit_id"] is not None and not _ident(row["supersedes_audit_id"]))))
                   for row in coupons)
            or len({row["coupon_id"] for row in coupons}) != len(coupons)):
        raise PersonalCouponExclusionError("exact_distinct_coupon_and_order_ids_required")
    return {**value, "coupons": sorted(coupons, key=lambda row: row["coupon_id"])}


def _base_manifest(receipt: dict) -> dict:
    fields = _MANIFEST_FIELDS | ({_NON_SUBACCOUNT_HANDLE} if _NON_SUBACCOUNT_HANDLE in receipt else set())
    return {**{key: receipt[key] for key in fields},
            "coupons": [{"coupon_id": row["coupon_id"], "order_id": row["order_id"]} for row in receipt["coupons"]]}


def _audit_id(manifest: dict) -> str:
    from apps.worker.historical_fee_correction import evidence_sha256

    prefix = "monthly-non-subaccount-exclusion-" if _NON_SUBACCOUNT_HANDLE in manifest else "monthly-personal-exclusion-"
    return prefix + evidence_sha256(manifest)


def _operation(manifest: dict) -> str:
    return NON_SUBACCOUNT_OPERATION if _NON_SUBACCOUNT_HANDLE in manifest else OPERATION


def _checked_receipt(audit: FinanceOperationAudit, business_month: str) -> dict:
    from apps.worker.historical_fee_correction import evidence_sha256

    receipt = _manifest(audit.after_snapshot, receipt=True)
    if (audit.operation_type != _operation(receipt) or audit.target_type != TARGET or audit.result_status != 1
            or audit.target_id != business_month or receipt["business_month"] != business_month
            or audit.operator_id != receipt["reviewed_by"] or audit.operator_role != 1 or audit.request_id != audit.audit_id
            or audit.audit_id != _audit_id(_base_manifest(receipt))
            or audit.request_payload_sha256 != evidence_sha256(receipt)):
        raise PersonalCouponExclusionError("monthly_personal_exclusion_receipt_mismatch")
    return receipt


def load_reviewed_coupon_exclusions(session: Session, business_month: str) -> dict[str, PersonalCouponExclusion]:
    if business_month < FIRST_MONTH:
        return {}
    approvals: dict[str, PersonalCouponExclusion] = {}
    for audit in session.scalars(select(FinanceOperationAudit).where(
        FinanceOperationAudit.operation_type.in_((OPERATION, NON_SUBACCOUNT_OPERATION)),
        FinanceOperationAudit.target_type == TARGET,
        FinanceOperationAudit.target_id == business_month, FinanceOperationAudit.result_status == 1,
    ).order_by(FinanceOperationAudit.id)):
        receipt = _checked_receipt(audit, business_month)
        for row in receipt["coupons"]:
            coupon_id = row["coupon_id"]
            prior = approvals.get(coupon_id)
            if row["supersedes_audit_id"] != (prior.audit_id if prior is not None else None):
                raise PersonalCouponExclusionError("conflicting_monthly_personal_exclusion_receipts")
            approvals[coupon_id] = PersonalCouponExclusion(
                row["order_id"], row["verify_id"], row["source_sha256"], row["owner_source_field"],
                receipt["owner_account_sha256"],
                audit.audit_id, audit.request_payload_sha256, receipt.get(_NON_SUBACCOUNT_HANDLE),
                receipt["qualification_version_id"],
            )
    return approvals


def load_personal_coupon_exclusions(session: Session, business_month: str) -> dict[str, PersonalCouponExclusion]:
    return {
        coupon_id: approval for coupon_id, approval in load_reviewed_coupon_exclusions(session, business_month).items()
        if approval.issue_type == ISSUE_TYPE
    }


def _outside_subaccount_roster(
    session: Session, version: AccountQualificationVersion, order: RawDouyinOrder, handle_sha256: str,
) -> str | None:
    sale = (order.raw_payload or {}).get("order_sale_info")
    if not isinstance(sale, dict) or sale.get("sale_role") != "职人":
        return None
    handle = source_text(sale.get("transfer_douyin_uid"))
    account_id = source_text(sale.get("transfer_uid"))
    if (not handle or handle != order.owner_douyin_uid or not account_id or account_id != order.owner_account_id
            or sha256(handle.encode()).hexdigest() != handle_sha256):
        return None
    cache = session.info.setdefault("monthly_certified_subaccount_ids", {})
    if version.version_id not in cache:
        observation = session.get(AccountQualificationObservation, version.observation_id)
        snapshot = session.get(AccountQualificationSnapshot, version.content_sha256)
        if (observation is None or observation.state != "success" or not observation.complete
                or observation.ended_at is None or observation.content_sha256 != version.content_sha256
                or snapshot is None or not snapshot.records_json):
            return None
        qualified = [
            row for row in snapshot.records_json
            if row["account_type"] in ELIGIBLE_TYPES and row["binding_status"] == "认证成功"
        ]
        cache[version.version_id] = (
            {source_text(row.get("douyin_id")) for row in qualified},
            {source_text(row.get("account_id")) for row in qualified},
        )
    handles, accounts = cache[version.version_id]
    return handle if handle not in handles and account_id not in accounts else None


def _shanghai_date(value: datetime) -> date:
    return value.replace(tzinfo=value.tzinfo or UTC).astimezone(SHANGHAI).date()


def _merchant_craftsman_binding_proof(
    session: Session, version: AccountQualificationVersion, order: RawDouyinOrder, handle: str,
) -> list[dict]:
    from apps.worker.standalone_month_close import standalone_close_month

    observation = session.get(AccountQualificationObservation, version.observation_id)
    if observation is None or observation.ended_at is None:
        return []
    captured_on = _shanghai_date(observation.ended_at)
    accepts_refresh = standalone_close_month(session, version.version_id) == version.business_month
    bindings = session.scalars(select(RawAwemeBinding).join(JobRun, JobRun.job_id == RawAwemeBinding.source_run_id).where(
        JobRun.status == "success",
        or_(RawAwemeBinding.account_id == order.owner_account_id, RawAwemeBinding.douyin_id == handle),
        RawAwemeBinding.binding_status.in_(sorted(_ACTIVE_CRAFTSMAN_BINDINGS)),
    ))
    proof = []
    for binding in bindings:
        if binding.updated_at is None:
            continue
        observed_on = _shanghai_date(binding.updated_at)
        if observed_on < captured_on or (observed_on != captured_on and not accepts_refresh):
            continue
        source = binding.raw_payload or {}
        mode = source.get("cooperation_mode")
        if not (binding.douyin_id and source_text(source.get("aweme_short_id")) == binding.douyin_id
                and binding.account_id and source_text(source.get("craftsman_uid")) == binding.account_id
                and source_text(source.get("bind_status")) == binding.binding_status):
            continue
        if (binding.douyin_id != handle or binding.account_id != order.owner_account_id
                or type(mode) is not int or mode != _MERCHANT_CRAFTSMAN_MODE):
            return []
        if binding.poi_id in (None, "", "0", "-1") or source_text(source.get("poi_id")) != binding.poi_id:
            continue
        seen_at = binding.updated_at.replace(tzinfo=binding.updated_at.tzinfo or UTC).astimezone(UTC)
        proof.append({
            "source_run_id": binding.source_run_id, "observed_at": seen_at.isoformat(),
            "poi_sha256": sha256(binding.poi_id.encode()).hexdigest(),
            "bind_status": binding.binding_status, "cooperation_mode": mode,
        })
    return sorted(proof, key=lambda row: (row["source_run_id"], row["observed_at"], row["poi_sha256"], row["bind_status"]))


def _matches_order(order: RawDouyinOrder | None, order_id: str, owner_sha256: str) -> bool:
    if order is None or order.order_id != order_id or not order.owner_account_id:
        return False
    raw_owner = source_text(order_owner_account_source(order.raw_payload or {})[1])
    return raw_owner == order.owner_account_id and sha256(order.owner_account_id.encode()).hexdigest() == owner_sha256


def _source_sha256(order: RawDouyinOrder, verify: RawDouyinVerifyRecord, *, include_seller_identity: bool = False) -> str:
    from apps.worker.historical_fee_correction import evidence_sha256

    try:
        sale_name = order_sale_name(order)
    except AccountQualificationError as exc:
        raise PersonalCouponExclusionError("monthly_personal_exclusion_source_sale_name_changed") from exc
    owner_source = order_owner_account_source(order.raw_payload or {})
    fields = [sale_name, owner_source, verify.verify_id, verify.verify_time, verify.poi_id]
    if include_seller_identity:
        sale = (order.raw_payload or {}).get("order_sale_info")
        if not isinstance(sale, dict):
            sale = {}
        fields.extend((order.owner_douyin_uid, sale.get("transfer_douyin_uid"), sale.get("sale_role")))
    return evidence_sha256(fields)


def _has_fee_history(session: Session, coupon_ids: tuple[str, ...], *, through_month: str | None = None) -> bool:
    fees = select(SettlementFeeResult.id).where(SettlementFeeResult.coupon_id.in_(coupon_ids))
    adjustments = select(SettlementFeeAdjustment.id).where(SettlementFeeAdjustment.coupon_id.in_(coupon_ids))
    if through_month is not None:
        fees = fees.where(SettlementFeeResult.original_business_month <= through_month)
        adjustments = adjustments.where(or_(SettlementFeeAdjustment.original_business_month <= through_month,
                                            SettlementFeeAdjustment.adjustment_posting_month == through_month))
    return session.scalar(fees.limit(1)) is not None or session.scalar(adjustments.limit(1)) is not None


def validate_personal_coupon_exclusion(
    session: Session, approval: PersonalCouponExclusion, *, coupon: RawDouyinOrderCoupon,
    order: RawDouyinOrder, verify: RawDouyinVerifyRecord | None, business_month: str,
) -> bool:
    """Use the approval only for its original source, or allow a proven different seller."""
    from apps.worker.settlement import _business_month

    has_history = _has_fee_history(session, (coupon.coupon_id,), through_month=business_month)
    in_month = (verify is not None and verify.coupon_id == coupon.coupon_id
                and _business_month(verify.verify_time) == business_month)
    same_owner = _matches_order(order, approval.order_id, approval.owner_account_sha256)
    field, raw = order_owner_account_source(order.raw_payload or {})
    owner = source_text(raw)
    if (in_month and coupon.order_id == approval.order_id and order.order_id == approval.order_id
            and field == approval.owner_source_field and owner and owner == order.owner_account_id
            and sha256(owner.encode()).hexdigest() != approval.owner_account_sha256):
        try:
            qualified_sale_match(session, version=frozen_version(session, business_month), order=order)
        except AccountQualificationError:
            pass
        else:
            return False
    if has_history:
        raise PersonalCouponExclusionError("monthly_personal_exclusion_fee_history_changed")
    if (in_month and same_owner and coupon.order_id == approval.order_id and verify.verify_id == approval.verify_id
            and _source_sha256(order, verify, include_seller_identity=bool(approval.non_subaccount_handle_sha256))
            == approval.source_sha256):
        if approval.non_subaccount_handle_sha256:
            version = frozen_version(session, business_month)
            if (approval.qualification_version_id != version.version_id
                    or not _outside_subaccount_roster(session, version, order, approval.non_subaccount_handle_sha256)):
                raise PersonalCouponExclusionError("monthly_non_subaccount_not_proven")
            try:
                qualified_records(session, version=version, order=order)
            except AccountQualificationError as exc:
                if str(exc) != "qualification_sale_name_unmatched":
                    raise PersonalCouponExclusionError("monthly_non_subaccount_not_proven") from exc
            else:
                raise PersonalCouponExclusionError("monthly_non_subaccount_not_proven")
        return True
    raise PersonalCouponExclusionError("monthly_personal_exclusion_source_changed")


def _capture(session: Session, manifest: dict, *, reviewed_by: str, lock: bool) -> dict:
    from apps.worker.monthly_store_evidence import StoreEvidenceError, frozen_store_evidence
    from apps.worker.settlement import _business_month, _monthly_verify_for_close, _raw_order_for_coupon

    business_month = manifest["business_month"]
    order_ids = {row["coupon_id"]: row["order_id"] for row in manifest["coupons"]}
    coupon_ids = tuple(order_ids)
    query = select(RawDouyinOrderCoupon).where(
        RawDouyinOrderCoupon.coupon_id.in_(coupon_ids),
    ).order_by(RawDouyinOrderCoupon.coupon_id)
    coupons = list(session.scalars(query.with_for_update() if lock else query))
    close = session.get(SettlementMonthClose, business_month, with_for_update=lock)
    if close is None or close.is_complete or close.source_job_id != manifest["source_job_id"]:
        raise PersonalCouponExclusionError("monthly_personal_exclusion_source_close_changed")
    job = session.get(JobRun, close.source_job_id)
    metadata = (job.metadata_json or {}) if job is not None else {}
    try:
        version = frozen_version(session, business_month)
        evidence = frozen_store_evidence(session, qualification_version=version)
    except (AccountQualificationError, StoreEvidenceError) as exc:
        raise PersonalCouponExclusionError("monthly_personal_exclusion_source_certificate_missing") from exc
    if (job is None or job.status != "success" or close.source_input_sha256 != metadata.get("calculation_input_sha256")
            or close.qualification_version_id != version.version_id
            or evidence.version_id != metadata.get("store_evidence_version_id")):
        raise PersonalCouponExclusionError("monthly_personal_exclusion_source_certificate_changed")
    existing_approvals = load_reviewed_coupon_exclusions(session, business_month)
    if (_has_fee_history(session, coupon_ids)
            or session.scalar(select(SettlementFeeResultCurrent.coupon_id).where(
                SettlementFeeResultCurrent.coupon_id.in_(coupon_ids),
            ).limit(1)) is not None):
        raise PersonalCouponExclusionError("monthly_personal_exclusion_requires_no_fee_history")
    if session.scalar(select(SettlementStatementEntry.id).where(
        SettlementStatementEntry.coupon_id.in_(coupon_ids),
    ).limit(1)) is not None:
        raise PersonalCouponExclusionError("monthly_personal_exclusion_requires_no_statement_entries")
    issues = session.scalars(select(DataQualityIssue).where(
        DataQualityIssue.source_run_id == manifest["source_job_id"],
        DataQualityIssue.coupon_id.in_(coupon_ids), DataQualityIssue.severity == "error",
        DataQualityIssue.issue_type.in_(("dual_fee_monthend_account_qualification", DRIFT_ISSUE_TYPE)),
    ))
    pending = {(issue.coupon_id, issue.order_id, (issue.raw_context_json or {}).get("fee_direction"))
               for issue in issues if issue.issue_type == DRIFT_ISSUE_TYPE
               or (issue.raw_context_json or {}).get("reason_code") == "qualification_sale_name_unmatched"}
    if len(coupons) != len(coupon_ids) or not all(
        (coupon_id, order_id, direction) in pending
        for coupon_id, order_id in order_ids.items() for direction in (1, 2)
    ):
        raise PersonalCouponExclusionError("monthly_personal_exclusion_source_not_pending_in_both_directions")
    captured = []
    handle_sha256 = manifest.get(_NON_SUBACCOUNT_HANDLE)
    binding_proof = None
    for coupon in coupons:
        order_id = order_ids[coupon.coupon_id]
        order = _raw_order_for_coupon(session, coupon)
        verify, unproven = _monthly_verify_for_close(session, coupon.coupon_id, business_month)
        if (not _matches_order(order, order_id, manifest["owner_account_sha256"])
                or coupon.order_id != order_id or unproven is not None
                or verify is None or _business_month(verify.verify_time) != business_month):
            raise PersonalCouponExclusionError("monthly_personal_exclusion_source_not_matched")
        if handle_sha256:
            handle = _outside_subaccount_roster(session, version, order, handle_sha256)
            if handle is None:
                raise PersonalCouponExclusionError("monthly_non_subaccount_not_proven")
            if binding_proof is None:
                binding_proof = _merchant_craftsman_binding_proof(session, version, order, handle)
            if not _valid_binding_proof(binding_proof):
                raise PersonalCouponExclusionError("monthly_non_subaccount_not_proven")
        try:
            qualified_records(session, version=version, order=order)
        except AccountQualificationError as exc:
            if str(exc) != "qualification_sale_name_unmatched":
                raise PersonalCouponExclusionError("monthly_personal_exclusion_sale_qualification_changed") from exc
        else:
            raise PersonalCouponExclusionError("monthly_personal_exclusion_sale_qualification_changed")
        source_sha = _source_sha256(order, verify, include_seller_identity=bool(handle_sha256))
        prior = existing_approvals.get(coupon.coupon_id)
        if prior is not None and prior.order_id == order_id and prior.source_sha256 == source_sha:
            raise PersonalCouponExclusionError("coupon_already_has_matching_monthly_personal_exclusion")
        captured.append({"coupon_id": coupon.coupon_id, "order_id": order_id,
                         "verify_id": verify.verify_id, "source_sha256": source_sha,
                         "owner_source_field": order_owner_account_source(order.raw_payload or {})[0],
                         "supersedes_audit_id": prior.audit_id if prior is not None else None})
    return {**manifest, **({_BINDING_PROOF: binding_proof} if handle_sha256 else {}),
            "reviewed_by": reviewed_by, "coupons": captured,
            "source_close_input_sha256": close.source_input_sha256,
            "qualification_version_id": version.version_id, "store_evidence_version_id": evidence.version_id}


def _review_result(audit_id: str, preview_sha256: str, count: int, *, already_applied: bool) -> dict:
    return {"audit_id": audit_id, "preview_sha256": preview_sha256,
            "coupon_count": count, "already_applied": already_applied}


def preview_personal_coupon_exclusions(session: Session, manifest: dict, *, reviewed_by: str) -> dict:
    from apps.worker.historical_fee_correction import evidence_sha256

    manifest = _manifest(manifest)
    if not _ident(reviewed_by):
        raise PersonalCouponExclusionError("monthly_personal_exclusion_reviewer_required")
    receipt = _capture(session, manifest, reviewed_by=reviewed_by, lock=False)
    return _review_result(_audit_id(manifest), evidence_sha256(receipt), len(receipt["coupons"]),
                          already_applied=False)


def register_personal_coupon_exclusions(
    session: Session, manifest: dict, *, reviewed_by: str, expected_preview_sha256: str,
) -> dict:
    from apps.worker.historical_fee_correction import _request_lock, evidence_sha256

    manifest = _manifest(manifest)
    if not _ident(reviewed_by) or not _sha256_text(expected_preview_sha256):
        raise PersonalCouponExclusionError("exact_monthly_personal_exclusion_approval_required")
    business_month = manifest["business_month"]
    audit_id = _audit_id(manifest)
    _request_lock(session, f"monthly-personal-exclusion:{business_month}")
    audit = session.scalar(select(FinanceOperationAudit).where(FinanceOperationAudit.audit_id == audit_id))
    if audit is not None:
        _checked_receipt(audit, business_month)
        if audit.request_payload_sha256 != expected_preview_sha256 or audit.operator_id != reviewed_by:
            raise PersonalCouponExclusionError("monthly_personal_exclusion_replay_conflict")
        return _review_result(audit_id, expected_preview_sha256, len(manifest["coupons"]), already_applied=True)
    receipt = _capture(session, manifest, reviewed_by=reviewed_by, lock=True)
    if evidence_sha256(receipt) != expected_preview_sha256:
        raise PersonalCouponExclusionError("monthly_personal_exclusion_preview_changed")
    session.add(FinanceOperationAudit(
        audit_id=audit_id, operation_type=_operation(manifest), target_type=TARGET, target_id=business_month,
        operator_id=reviewed_by, operator_role=1, result_status=1, request_id=audit_id,
        request_payload_sha256=expected_preview_sha256, after_snapshot=receipt,
    ))
    session.flush()
    return _review_result(audit_id, expected_preview_sha256, len(manifest["coupons"]), already_applied=False)
