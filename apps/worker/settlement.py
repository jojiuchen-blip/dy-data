from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from itertools import chain
from typing import Any, TYPE_CHECKING
from zoneinfo import ZoneInfo

if TYPE_CHECKING:
    from apps.worker.missing_fee_repair import NewFeeQuote

from sqlalchemy import (
    and_,
    case,
    delete,
    func,
    insert,
    literal,
    or_,
    select,
    text,
    true,
    union,
    union_all,
    update,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from apps.api.dy_api.models import (
    AggStoreMonthlySettlement,
    AggStoreRanking,
    DataQualityIssue,
    DimAwemeAccount,
    DimNonCommissionOwnerAccount,
    DimSkuProductRule,
    DimStore,
    DimStorePoiMapping,
    DouyinRefundEvent,
    FinanceOperationAudit,
    InvoiceRecord,
    JobImpact,
    JobRun,
    PromotionInvoiceAllocation,
    RawAwemeBinding,
    RawDouyinOrder,
    RawDouyinOrderCoupon,
    RawDouyinVerifyRecord,
    SettlementOrderDetail,
    SettlementCarryforwardApplication,
    SettlementCarryforwardSource,
    SettlementFeeAdjustment,
    SettlementFeeResult,
    SettlementFeeResultCurrent,
    SettlementMonthlyOverlay,
    SettlementProjectionActive,
    SettlementProjectionGeneration,
    SettlementProjectionPartitionManifest,
    SettlementRankingOverlay,
    SettlementScopeRule,
    SettlementStatement,
    SettlementStatementEntry,
    SettlementStatementLine,
    SkuFeeRule,
    StoreFinanceProfile,
    utcnow,
)
from apps.api.dy_api.rule_utils import normalize_owner_account_name
from apps.api.dy_api.settlement_scope import resolve_settlement_scope_rule
from apps.worker.collectors.ledger_refunds import ledger_refund_matches_verify
from apps.worker.collectors.orders import COMMISSION_SALE_CHANNELS, normalize_sale_channel, order_sale_channel_source
from apps.worker.projection_lineage import resolve_projection_partitions
from apps.worker.historical_sale_attribution import (
    HistoricalAttributionError,
    resolve_historical_sale_attribution,
)
from apps.worker.receipt_amounts import (
    load_order_attributions,
    resolve_coupon_receipt_cent,
    settlement_ledger_basis_required,
    verified_ledger_basis_cent,
)
from apps.worker.repositories import (
    finish_job_run,
    queue_job_run,
    start_job_run,
    upsert_data_quality_issue,
)
from apps.worker.standalone_month_close import APPROVAL_KEY as STANDALONE_CLOSE_SESSION_KEY


VALID_VERIFY_STATUSES = {"1", "valid", "verified", "success", "fulfilled", "used"}
CANCELLED_VERIFY_STATUSES = {"2", "cancelled", "canceled", "revoked", "reversed", "refunded"}
INACTIVE_BINDING_STATUSES = {
    "inactive",
    "unbound",
    "unbind",
    "failed",
    "rejected",
    "已解绑",
    "绑定失效",
    "审核失败",
    "绑定已拒绝",
}
REFUND_EXCLUDED_STATUSES = {
    "cancelled",
    "canceled",
    "closed",
    "refund",
    "refunded",
    "refunding",
    "reversed",
}
FORMAL_SETTLEMENT_START = date(2026, 8, 1)
PROMOTION_FEE = 1
MANAGEMENT_FEE = 2
ACTIVE_FEE_RULE = 1
MISSING_SKU_FEE_RULE_ISSUE = "dual_fee_missing_fee_rule"
SKU_HAS_NO_EFFECTIVE_FEE_RULE = "sku_has_no_effective_fee_rule"
SALE_BEFORE_START_ISSUE = "dual_fee_sale_before_formal_start"
UNKNOWN_OR_EXCLUDED_SALE_CHANNEL_ISSUE = "dual_fee_unknown_or_out_of_scope_channel"
SAME_MONTH_UNBOOKED_CANCELLATION_ISSUE = "dual_fee_unbooked_same_month_cancellation"
ACTIVE_FEE_RESULT = 1
SUPERSEDED_FEE_RESULT = 2
SUCCESSFUL_REFUND = 2
MONTHLY_DEFERRED_REFUND = "POST_DEFERRED_MONTHLY_REFUND"
MONTHLY_DEFERRED_CANCELLATION = "POST_DEFERRED_MONTHLY_CANCELLATION"
SHANGHAI = ZoneInfo("Asia/Shanghai")
# Keep each captured closure and SQL page bounded independently.
MAX_SETTLEMENT_CLOSURE_VALUES = 64
MAX_SETTLEMENT_IMPACT_BATCH_SIZE = 64
MAX_SETTLEMENT_COUPON_BATCH_SIZE = 100
# Keep each receipt prefetch IN list well under the SQLite 999-variable limit.
RECEIPT_COUPON_BATCH_SIZE = 500
MAX_SETTLEMENT_PAGE_CARDINALITY = 8192
SETTLEMENT_REBUILD_PROGRESS_INTERVAL = 1000
SETTLEMENT_SPARSE_PROTOCOL = "t343-settlement-sparse-v1"
MAX_SETTLEMENT_SPARSE_MONTHS = 120
_MONTH_KEY_RE = re.compile(r"\d{4}-\d{2}\Z")


@dataclass(frozen=True)
class SettlementStats:
    detail_count: int
    issue_count: int
    ranking_count: int
    monthly_count: int


@dataclass(frozen=True)
class OwnerAccountMatch:
    account_id: str
    store_id: str | None
    binding_status: str | None = None
    match_source: str = "raw_aweme_bindings"


@dataclass(frozen=True)
class DualFeeSaleAccountDiagnostic:
    """Ordinary sale attribution outcome with the exact evaluated rejection node."""

    match: OwnerAccountMatch | None
    reason_code: str
    failure_node: str | None
    failure_evidence: dict[str, Any] | None
    sale_date: date | None
    direct_account: dict[str, Any] | None
    raw_bindings: tuple[dict[str, Any], ...]
    candidates: tuple[dict[str, Any], ...]
    valid_store_ids: tuple[str, ...]
    openapi_bindings: tuple[dict[str, Any], ...] = ()

    def as_context(self) -> dict[str, Any]:
        """Return bounded JSON evidence without nicknames or original payloads."""
        limit = 50
        return {
            "reason_code": self.reason_code,
            "failure_node": self.failure_node,
            "failure_evidence": self.failure_evidence,
            "sale_date": self.sale_date.isoformat() if self.sale_date else None,
            "match": {
                "account_id": self.match.account_id,
                "store_id": self.match.store_id,
                "match_source": self.match.match_source,
            } if self.match else None,
            "direct_account": self.direct_account,
            "raw_bindings": list(self.raw_bindings[:limit]),
            "raw_binding_count": len(self.raw_bindings),
            "candidates": list(self.candidates[:limit]),
            "candidate_count": len(self.candidates),
            "valid_store_ids": list(self.valid_store_ids[:limit]),
            "valid_store_count": len(self.valid_store_ids),
            "openapi_bindings": list(self.openapi_bindings[:limit]),
            "openapi_binding_count": len(self.openapi_bindings),
            "evidence_truncated": any(len(items) > limit for items in (
                self.raw_bindings, self.candidates, self.valid_store_ids, self.openapi_bindings,
            )),
        }


@dataclass(frozen=True)
class DualFeeStats:
    result_count: int
    adjustment_count: int
    blocked_count: int


@dataclass(frozen=True)
class StatementProjectionStats:
    monthly_count: int
    ranking_count: int
    processed_count: int = 0
    skipped_count: int = 0
    failed_count: int = 0


@dataclass(frozen=True)
class ProjectionManifestSet:
    generation_id: str
    base_generation_id: str
    monthly_partitions: tuple[str, ...]
    ranking_partitions: tuple[str, ...]
    manifest_count: int
    row_count: int
    manifest_checksum: str
    resumed: bool


class LockedSettlementConflict(RuntimeError):
    """An immutable locked statement would be replaced by a sparse rebuild."""


@dataclass
class _SparsePartitionDigest:
    artifact: str
    partition_key: str
    row_count: int = 0
    amount_total_cent: int = 0
    status_counts: dict[str, int] | None = None
    digest: str = ""
    last_key: str | None = None

    @classmethod
    def fresh(cls, artifact: str, partition_key: str) -> "_SparsePartitionDigest":
        return cls(
            artifact=artifact,
            partition_key=partition_key,
            status_counts={},
            digest=hashlib.sha256(_sparse_json({"rows": []})).hexdigest(),
        )

    def add(
        self,
        envelope: Mapping[str, Any],
        *,
        amount: int,
        status: int | None = None,
        last_key: str,
    ) -> None:
        payload = _sparse_json(dict(envelope))
        self.digest = hashlib.sha256(bytes.fromhex(self.digest) + payload).hexdigest()
        self.row_count += 1
        self.amount_total_cent += int(amount)
        if status is not None:
            key = str(status)
            assert self.status_counts is not None
            self.status_counts[key] = self.status_counts.get(key, 0) + 1
        self.last_key = last_key


@dataclass(frozen=True)
class StatementSource:
    source_type: int
    source_record_id: str
    original_fee_result_id: str
    coupon_id: str
    order_id: str
    fee_direction: int
    original_business_month: str
    posting_month: str
    store_id: str
    product_scope: str
    product_type: str
    base_amount_cent: int
    fee_amount_cent: int
    source_amount_cent: int
    rule_version: str
    order_status: str | None = None
    coupon_status: str | None = None
    product_name: str | None = None
    sku_id: str | None = None
    sku_name: str | None = None
    sale_channel: str | None = None
    sale_store_id: str | None = None
    sale_store: str | None = None
    verify_store_id: str | None = None
    verify_store: str | None = None
    sale_time: datetime | None = None
    verify_time: datetime | None = None
    received_amount_cent: int | None = None
    fee_rate: Decimal | None = None
    refund_at: datetime | None = None
    adjustment_type: int | None = None


class LocalSettlementResult(dict[str, Any]):
    """Stable, deterministic result returned by the one-coupon kernel."""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:  # pragma: no cover - normal AttributeError contract
            raise AttributeError(name) from exc


def _sparse_json(value: Any) -> bytes:
    """Return stable UTF-8 JSON for sparse row and checkpoint identities."""

    def normalize(item: Any) -> Any:
        if isinstance(item, datetime):
            if item.tzinfo is not None and item.utcoffset() is not None:
                item = item.astimezone(timezone.utc)
                return item.isoformat().replace("+00:00", "Z")
            return item.isoformat()
        if isinstance(item, date):
            return item.isoformat()
        if isinstance(item, Decimal):
            rendered = format(item, "f")
            return "0" if not rendered or item == 0 else rendered
        if isinstance(item, Mapping):
            return {str(key): normalize(child) for key, child in item.items()}
        if isinstance(item, (list, tuple)):
            return [normalize(child) for child in item]
        return item

    try:
        return json.dumps(
            normalize(value),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("sparse projection metadata is not canonical JSON") from exc


def _sparse_identity(value: Any, *, label: str) -> str:
    if not isinstance(value, str) or not value or value.strip() != value:
        raise ValueError(f"{label} must be a non-empty canonical string")
    return value


def _sparse_month(value: Any, *, label: str = "month") -> str:
    if not isinstance(value, str) or _MONTH_KEY_RE.fullmatch(value) is None:
        raise ValueError(f"{label} must use YYYY-MM")
    try:
        parsed = date.fromisoformat(f"{value}-01")
    except ValueError as exc:
        raise ValueError(f"{label} must use YYYY-MM") from exc
    if parsed.strftime("%Y-%m") != value:
        raise ValueError(f"{label} must use canonical YYYY-MM")
    return value


def _sparse_month_range(start: str, end: str) -> tuple[str, ...]:
    start_value = date.fromisoformat(f"{_sparse_month(start)}-01")
    end_value = date.fromisoformat(f"{_sparse_month(end)}-01")
    if start_value > end_value:
        return ()
    values: list[str] = []
    current = start_value
    while current <= end_value:
        values.append(current.strftime("%Y-%m"))
        if len(values) > MAX_SETTLEMENT_SPARSE_MONTHS:
            raise ValueError("settlement sparse cumulative suffix is too large")
        current = date(
            current.year + (1 if current.month == 12 else 0),
            1 if current.month == 12 else current.month + 1,
            1,
        )
    return tuple(values)


def _sparse_cursor(artifact: str, partition_key: str, values: Mapping[str, Any]) -> str:
    return _sparse_json(
        {
            "artifact": artifact,
            "partition_key": partition_key,
            "cursor": dict(values),
        }
    ).decode("utf-8")


def _sparse_generation_manifest_checksum(
    manifests: list[Mapping[str, Any]],
) -> str:
    # Manifest checksums are a shared protocol across legacy roots, sparse
    # generations, and compact heads.  Import lazily so settlement's normal
    # worker import path does not load the bootstrap coordinator.
    from apps.worker.legacy_projection_bootstrap import _manifest_checksum

    return _manifest_checksum(manifests)


def _sparse_base_chain(
    session: Session, base_generation_id: str
) -> tuple[SettlementProjectionGeneration, tuple[str, ...]]:
    base = session.get(SettlementProjectionGeneration, base_generation_id)
    if base is None:
        raise ValueError("base settlement generation does not exist")
    if base.projection_name != "settlement" or base.state != "published":
        raise ValueError("base settlement generation is not published")
    try:
        depth = int(base.lineage_depth)
    except (TypeError, ValueError) as exc:
        raise ValueError("base settlement lineage depth is invalid") from exc
    if depth < 0 or depth >= 64:
        raise ValueError("base settlement lineage depth exceeds the sparse limit")

    generation_ids: list[str] = []
    visited: set[str] = set()
    current: SettlementProjectionGeneration | None = base
    while current is not None:
        if current.generation_id in visited:
            raise ValueError("base settlement lineage contains a cycle")
        visited.add(current.generation_id)
        generation_ids.append(current.generation_id)
        if len(generation_ids) > 65:
            raise ValueError("base settlement lineage exceeds the sparse limit")
        if current.generation_kind == "compact":
            # A compact generation may anchor a lineage chain (as the pinned
            # base) or terminate it as a verified ancestor after later daily
            # finalizes rebuilt on top of it.  Either way the compact node must
            # be terminal and carry its compaction provenance; the storage
            # CHECK makes any other shape unrepresentable, so this is the
            # fail-closed backstop.
            if current.base_generation_id is not None or int(
                current.lineage_depth or 0
            ) != 0:
                raise ValueError("compact base settlement metadata is malformed")
            if current.compaction_base_generation_id is None:
                raise ValueError("compact base settlement provenance is missing")
            break
        next_id = current.base_generation_id
        if next_id is None:
            break
        current = session.get(SettlementProjectionGeneration, next_id)
        if current is None:
            raise ValueError("base settlement lineage references a missing generation")
        if current.state not in {"published", "superseded"}:
            raise ValueError("base settlement lineage contains an unpublished generation")
    if current is None or current.base_generation_id is not None:
        raise ValueError("base settlement lineage is incomplete")
    if base.generation_kind != "compact" and len(generation_ids) != depth + 1:
        raise ValueError("base settlement lineage depth is inconsistent")
    return base, tuple(generation_ids)


def _sparse_expand_affected_months(
    session: Session, affected_months: Iterable[str]
) -> tuple[str, ...]:
    from apps.worker.protected_billing_authority import protected_entries_relation

    values = {_sparse_month(value, label="affected month") for value in affected_months}
    if not values:
        raise ValueError("affected_months must not be empty")
    if len(values) > MAX_SETTLEMENT_SPARSE_MONTHS:
        raise ValueError("too many affected settlement months")
    while True:
        rows = session.execute(
            select(
                SettlementFeeAdjustment.original_business_month,
                SettlementFeeAdjustment.adjustment_posting_month,
            )
            .where(
                or_(
                    SettlementFeeAdjustment.original_business_month.in_(values),
                    SettlementFeeAdjustment.adjustment_posting_month.in_(values),
                )
            )
            .distinct()
            .limit(MAX_SETTLEMENT_SPARSE_MONTHS + 1)
        ).all()
        expanded = set(values)
        frozen = protected_entries_relation()
        moved_chains = session.execute(select(
            frozen.c.authority_month, SettlementFeeResult.original_business_month,
        ).join(SettlementFeeResult, and_(
            frozen.c.source_type == 1,
            frozen.c.coupon_id == SettlementFeeResult.coupon_id,
            frozen.c.fee_direction == SettlementFeeResult.fee_direction,
        )).join(SettlementFeeResultCurrent,
            SettlementFeeResultCurrent.fee_result_id == SettlementFeeResult.fee_result_id,
        ).where(or_(frozen.c.authority_month.in_(values),
                    SettlementFeeResult.original_business_month.in_(values))).distinct())
        for frozen_month, current_month in moved_chains:
            expanded.update((frozen_month, current_month))
        for original_month, posting_month in rows:
            expanded.add(
                _sparse_month(original_month, label="adjustment original month")
            )
            expanded.add(
                _sparse_month(posting_month, label="adjustment posting month")
            )
        if len(expanded) > MAX_SETTLEMENT_SPARSE_MONTHS:
            raise ValueError("adjustment month closure exceeds sparse limit")
        if expanded == values:
            return tuple(sorted(values))
        values = expanded


def _sparse_latest_authoritative_month(
    session: Session,
    *,
    affected_months: tuple[str, ...],
    base_lineage_ids: tuple[str, ...],
) -> str:
    candidates = set(affected_months)
    scalar_queries = (
        select(func.max(SettlementFeeResult.original_business_month)).join(
            SettlementFeeResultCurrent,
            SettlementFeeResultCurrent.fee_result_id
            == SettlementFeeResult.fee_result_id,
        ),
        select(func.max(SettlementFeeAdjustment.original_business_month)),
        select(func.max(SettlementFeeAdjustment.adjustment_posting_month)),
        select(func.max(SettlementStatement.statement_month)),
        select(func.max(AggStoreMonthlySettlement.month)),
        select(func.max(AggStoreRanking.period_key)),
    )
    for statement in scalar_queries:
        value = session.scalar(statement)
        if value is not None:
            candidates.add(_sparse_month(value, label="authoritative month"))
    manifest_keys = session.scalars(
        select(SettlementProjectionPartitionManifest.partition_key).where(
            SettlementProjectionPartitionManifest.generation_id.in_(base_lineage_ids),
            SettlementProjectionPartitionManifest.artifact.in_(("monthly", "ranking")),
        )
    )
    for partition_key in manifest_keys:
        value = str(partition_key)
        if value.startswith("monthly:") or value.startswith("cumulative:"):
            value = value.split(":", 1)[1]
        candidates.add(_sparse_month(value, label="base manifest month"))
    return max(candidates)


def _sparse_preflight(
    session: Session,
    *,
    generation_id: str,
    base_generation_id: str,
    affected_months: Iterable[str],
    batch_size: int,
    input_fingerprint: str,
) -> tuple[
    SettlementProjectionGeneration,
    tuple[str, ...],
    tuple[str, ...],
    SettlementProjectionGeneration | None,
]:
    generation_id = _sparse_identity(generation_id, label="generation_id")
    base_generation_id = _sparse_identity(
        base_generation_id, label="base_generation_id"
    )
    if generation_id == base_generation_id:
        raise ValueError("sparse generation cannot reference itself as base")
    if isinstance(batch_size, bool) or not isinstance(batch_size, int) or not 1 <= batch_size <= 400:
        raise ValueError("batch_size must be an integer between 1 and 400")
    if (
        not isinstance(input_fingerprint, str)
        or re.fullmatch(r"[0-9a-f]{64}", input_fingerprint) is None
    ):
        raise ValueError("input_fingerprint must be 64 lowercase hexadecimal characters")
    active = session.get(SettlementProjectionActive, "settlement")
    if active is None or active.generation_id != base_generation_id:
        raise ValueError("active settlement pointer does not match sparse base")
    base, lineage_ids = _sparse_base_chain(session, base_generation_id)
    expanded = _sparse_expand_affected_months(session, affected_months)
    from apps.worker.protected_billing_authority import validate_protected_authority
    validate_protected_authority(session, expanded)
    locked = session.scalar(
        select(SettlementStatement.statement_id)
        .where(
            SettlementStatement.statement_status == 4,
            SettlementStatement.statement_month.in_(expanded),
        )
        .order_by(SettlementStatement.statement_month, SettlementStatement.statement_id)
        .limit(1)
    )
    if locked is not None:
        raise LockedSettlementConflict(
            f"affected settlement month contains locked statement: {locked}"
        )
    latest = _sparse_latest_authoritative_month(
        session,
        affected_months=expanded,
        base_lineage_ids=lineage_ids,
    )
    cumulative_start = max(min(expanded), FORMAL_SETTLEMENT_START.strftime("%Y-%m"))
    cumulative_months = _sparse_month_range(cumulative_start, max(latest, cumulative_start))
    existing = session.get(SettlementProjectionGeneration, generation_id)
    duplicate_fingerprint = session.scalar(
        select(SettlementProjectionGeneration.generation_id).where(
            SettlementProjectionGeneration.input_fingerprint == input_fingerprint,
            SettlementProjectionGeneration.generation_id != generation_id,
        )
    )
    if duplicate_fingerprint is not None:
        raise ValueError("input_fingerprint already belongs to another generation")
    if existing is not None:
        if (
            existing.projection_name != "settlement"
            or existing.generation_kind != "lineage"
            or existing.base_generation_id != base_generation_id
            or existing.input_fingerprint != input_fingerprint
            or existing.lineage_depth != int(base.lineage_depth) + 1
            or existing.state not in {"staging", "ready", "published"}
        ):
            raise ValueError("existing sparse generation metadata conflicts")
    return base, expanded, cumulative_months, existing


def _active_adjustment_condition() -> Any:
    """Keep only ordinary adjustments and the current carryforward version."""

    is_versioned = select(SettlementCarryforwardApplication.id).where(
        SettlementCarryforwardApplication.target_adjustment_id
        == SettlementFeeAdjustment.adjustment_id
    ).exists()
    is_current = select(SettlementCarryforwardApplication.id).where(
        SettlementCarryforwardApplication.target_adjustment_id
        == SettlementFeeAdjustment.adjustment_id,
        SettlementCarryforwardApplication.is_current.is_(True),
    ).exists()
    return or_(~is_versioned, is_current)


def _sparse_authority_source(
    months: tuple[str, ...], *, protected_statements=None, protected_entries=None, monthly_scope=None,
) -> Any:
    """Return exact economic rows before reporting dimension expansion.

    Optional relations must contain all protected current bills/entries, across
    all months. Reporting can reuse them in one SELECT without changing the
    default financial query or narrowing frozen-chain suppression.
    """
    from apps.worker.protected_billing_authority import (
        frozen_authority_rows, frozen_primary_chain_condition,
        protected_entries_relation, protected_slot_condition,
    )
    from apps.worker.monthly_fee_corrections import reviewed_fee_basis_condition

    result_store = case(
        (SettlementFeeResult.fee_direction == PROMOTION_FEE, SettlementFeeResult.sale_store_id),
        else_=SettlementFeeResult.verify_store_id,
    )
    result_rows = (
        select(
            literal("result").label("source_kind"),
            SettlementFeeResult.fee_result_id.label("source_id"),
            SettlementFeeResult.original_business_month.label("month"),
            result_store.label("store_id"),
            func.coalesce(func.nullif(SettlementFeeResult.product_scope, ""), "all").label(
                "source_product_scope"
            ),
            func.coalesce(func.nullif(SettlementFeeResult.product_type, ""), "all").label(
                "source_product_type"
            ),
            SettlementFeeResult.fee_direction.label("fee_direction"),
            SettlementFeeResult.order_id.label("order_id"),
            SettlementFeeResult.source_amount_cent.label("source_amount_cent"),
            SettlementFeeResult.fee_base_cent.label("base_amount_cent"),
            SettlementFeeResult.fee_amount_cent.label("fee_amount_cent"),
            literal(None).label("frozen_entry_id"), literal(None).label("basis_entry_id"),
            SettlementFeeResult.fee_rate.label("source_fee_rate"), SettlementFeeResult.rule_version.label("source_rule_version"),
        )
        .join(
            SettlementFeeResultCurrent,
            SettlementFeeResultCurrent.fee_result_id
            == SettlementFeeResult.fee_result_id,
        )
        .where(
            SettlementFeeResult.original_business_month.in_(months),
            ~protected_slot_condition(result_store, SettlementFeeResult.original_business_month, statements=protected_statements),
            ~frozen_primary_chain_condition(entries=protected_entries),
        )
    )
    if monthly_scope is not None:
        from apps.worker.monthly_close_scope import monthly_fee_evidence_condition

        result_rows = result_rows.where(
            monthly_fee_evidence_condition(
                monthly_scope.qualification_version_id,
                store_evidence_version_id=monthly_scope.store_evidence_version_id,
            ),
        )
    original_store = case(
        (SettlementFeeAdjustment.fee_direction == PROMOTION_FEE, SettlementFeeResult.sale_store_id),
        else_=SettlementFeeResult.verify_store_id,
    )
    basis = protected_entries_relation() if protected_entries is None else protected_entries.alias("frozen_basis")
    adjustment_store = func.coalesce(basis.c.authority_store_id, original_store)
    frozen_adjustment = protected_entries_relation() if protected_entries is None else protected_entries.alias("frozen_adjustment")
    frozen_anchor = protected_entries_relation() if protected_entries is None else protected_entries.alias("frozen_anchor")
    adjustment_rows = (
        select(
            literal("adjustment").label("source_kind"),
            SettlementFeeAdjustment.adjustment_id.label("source_id"),
            SettlementFeeAdjustment.adjustment_posting_month.label("month"),
            adjustment_store.label("store_id"),
            func.coalesce(func.nullif(basis.c.product_scope, ""), func.nullif(SettlementFeeResult.product_scope, ""), "all").label(
                "source_product_scope"
            ),
            func.coalesce(func.nullif(basis.c.product_type, ""), func.nullif(SettlementFeeResult.product_type, ""), "all").label(
                "source_product_type"
            ),
            SettlementFeeAdjustment.fee_direction.label("fee_direction"),
            SettlementFeeAdjustment.order_id.label("order_id"),
            literal(0).label("source_amount_cent"),
            SettlementFeeAdjustment.adjustment_base_cent.label("base_amount_cent"),
            SettlementFeeAdjustment.adjustment_fee_cent.label("fee_amount_cent"),
            literal(None).label("frozen_entry_id"), basis.c.statement_entry_id.label("basis_entry_id"),
            case((basis.c.statement_entry_id.is_not(None), basis.c.fee_rate_snapshot), else_=SettlementFeeResult.fee_rate).label("source_fee_rate"),
            case((basis.c.statement_entry_id.is_not(None), basis.c.rule_version), else_=SettlementFeeResult.rule_version).label("source_rule_version"),
        )
        .join(
            SettlementFeeResult,
            SettlementFeeResult.fee_result_id
            == SettlementFeeAdjustment.original_fee_result_id,
        )
        .outerjoin(basis, and_(
            basis.c.source_type == 1,
            basis.c.original_fee_result_id == SettlementFeeAdjustment.original_fee_result_id,
        ))
        .where(
            SettlementFeeAdjustment.adjustment_posting_month.in_(months),
            _active_adjustment_condition(),
            ~protected_slot_condition(adjustment_store, SettlementFeeAdjustment.adjustment_posting_month, statements=protected_statements),
            ~select(frozen_adjustment.c.statement_entry_id).where(
                frozen_adjustment.c.source_type == 2,
                frozen_adjustment.c.source_record_id == SettlementFeeAdjustment.adjustment_id,
            ).exists(),
            or_(
                select(SettlementFeeResultCurrent.id).where(or_(
                    SettlementFeeResultCurrent.fee_result_id == SettlementFeeResult.fee_result_id,
                    SettlementFeeResultCurrent.fee_result_id == SettlementFeeResult.reverification_anchor_id,
                )).exists(),
                basis.c.statement_entry_id.is_not(None),
                select(frozen_anchor.c.statement_entry_id).where(
                    frozen_anchor.c.source_type == 1,
                    frozen_anchor.c.original_fee_result_id == SettlementFeeResult.reverification_anchor_id,
                ).exists(),
                reviewed_fee_basis_condition(SettlementFeeAdjustment.original_fee_result_id),
            ),
        )
    )
    if monthly_scope is not None and monthly_scope.blocked_store_ids:
        blocked_stores = sorted(monthly_scope.blocked_store_ids)
        result_rows = result_rows.where(result_store.not_in(blocked_stores))
        adjustment_rows = adjustment_rows.where(adjustment_store.not_in(blocked_stores))
    if monthly_scope is not None and monthly_scope.laike_review is not None:
        # Whitelist matched, paired primary fees. Reversals of prior months retain
        # their original evidence and are never removed by this month's export.
        approved = sorted(monthly_scope.laike_review.eligible)
        result_rows = result_rows.where(SettlementFeeResult.coupon_id.in_(approved))
        adjustment_rows = adjustment_rows.where(or_(
            SettlementFeeResult.original_business_month != monthly_scope.month,
            SettlementFeeAdjustment.coupon_id.in_(approved),
        ))
    if monthly_scope is not None and monthly_scope.verified_amounts_approval_id:
        from apps.worker.monthly_close_scope import verified_amount_fee_condition

        result_rows = result_rows.where(verified_amount_fee_condition(
            monthly_scope, SettlementFeeResult.coupon_id, SettlementFeeResult.fee_direction, SettlementFeeResult.order_id,
        ))
        adjustment_rows = adjustment_rows.where(verified_amount_fee_condition(
            monthly_scope, SettlementFeeAdjustment.coupon_id, SettlementFeeAdjustment.fee_direction, SettlementFeeAdjustment.order_id,
        ))
    return union_all(result_rows, adjustment_rows, frozen_authority_rows(months, entries=protected_entries)).subquery("sparse_authority")


def _sparse_authority_relation(months: tuple[str, ...], *, monthly_scope=None) -> Any:
    if monthly_scope is not None and months != (monthly_scope.month,):
        raise ValueError("monthly close billing authority must cover exactly its own month")
    source = _sparse_authority_source(months, monthly_scope=monthly_scope)

    common = (
        source.c.source_kind,
        source.c.source_id,
        source.c.month,
        source.c.store_id,
        source.c.fee_direction,
        source.c.order_id,
        source.c.source_amount_cent,
        source.c.base_amount_cent,
        source.c.fee_amount_cent,
        source.c.frozen_entry_id, source.c.basis_entry_id,
        source.c.source_product_scope, source.c.source_product_type,
        source.c.source_fee_rate, source.c.source_rule_version,
    )
    expanded = union(
        select(*common, literal("all").label("product_scope"), literal("all").label("product_type")),
        select(
            *common,
            literal("all").label("product_scope"),
            source.c.source_product_type.label("product_type"),
        ),
        select(
            *common,
            source.c.source_product_scope.label("product_scope"),
            literal("all").label("product_type"),
        ),
        select(
            *common,
            source.c.source_product_scope.label("product_scope"),
            source.c.source_product_type.label("product_type"),
        ),
    ).subquery("sparse_authority_dimensions")
    return expanded


def _sparse_monthly_query(month: str, *, monthly_scope=None) -> Any:
    source = _sparse_authority_relation((month,), monthly_scope=monthly_scope)
    original_promotion = and_(
        source.c.source_kind == "result", source.c.fee_direction == PROMOTION_FEE
    )
    original_management = and_(
        source.c.source_kind == "result", source.c.fee_direction == MANAGEMENT_FEE
    )
    adjustment_promotion = and_(
        source.c.source_kind == "adjustment",
        source.c.fee_direction == PROMOTION_FEE,
    )
    adjustment_management = and_(
        source.c.source_kind == "adjustment",
        source.c.fee_direction == MANAGEMENT_FEE,
    )
    statement_status = func.coalesce(
        select(SettlementStatement.statement_status)
        .where(
            SettlementStatement.store_id == source.c.store_id,
            SettlementStatement.statement_month == source.c.month,
        )
        .limit(1)
        .scalar_subquery(),
        1,
    )
    return (
        select(
            source.c.month,
            source.c.store_id,
            source.c.product_scope,
            source.c.product_type,
            func.count(
                func.distinct(case((original_promotion, source.c.order_id), else_=None))
            ).label("sales_order_count"),
            func.coalesce(
                func.sum(case((original_promotion, source.c.source_amount_cent), else_=0)),
                0,
            ).label("sales_amount_cent"),
            func.count(
                func.distinct(case((original_management, source.c.order_id), else_=None))
            ).label("verified_order_count"),
            func.coalesce(
                func.sum(case((original_management, source.c.source_amount_cent), else_=0)),
                0,
            ).label("verified_amount_cent"),
            func.coalesce(
                func.sum(
                    case(
                        (source.c.fee_direction == PROMOTION_FEE, source.c.base_amount_cent),
                        else_=0,
                    )
                ),
                0,
            ).label("promotion_base_cent"),
            func.coalesce(
                func.sum(case((original_promotion, source.c.fee_amount_cent), else_=0)),
                0,
            ).label("promotion_original_fee_cent"),
            func.coalesce(
                func.sum(case((adjustment_promotion, source.c.fee_amount_cent), else_=0)),
                0,
            ).label("promotion_adjustment_fee_cent"),
            func.coalesce(
                func.sum(
                    case(
                        (source.c.fee_direction == MANAGEMENT_FEE, source.c.base_amount_cent),
                        else_=0,
                    )
                ),
                0,
            ).label("management_base_cent"),
            func.coalesce(
                func.sum(case((original_management, source.c.fee_amount_cent), else_=0)),
                0,
            ).label("management_original_fee_cent"),
            func.coalesce(
                func.sum(case((adjustment_management, source.c.fee_amount_cent), else_=0)),
                0,
            ).label("management_adjustment_fee_cent"),
            statement_status.label("statement_status"),
        )
        .group_by(
            source.c.month,
            source.c.store_id,
            source.c.product_scope,
            source.c.product_type,
        )
        .order_by(
            source.c.store_id,
            source.c.product_scope,
            source.c.product_type,
        )
    )


def _sparse_monthly_values(
    row: Mapping[str, Any], *, generation_id: str, base_generation_id: str
) -> dict[str, Any]:
    month = _sparse_month(row.get("month"), label="monthly source month")
    store_id = _sparse_identity(row.get("store_id"), label="monthly source store_id")
    product_scope = _sparse_identity(
        row.get("product_scope"), label="monthly product_scope"
    )
    product_type = _sparse_identity(
        row.get("product_type"), label="monthly product_type"
    )
    status = int(row.get("statement_status") or 1)
    if status not in {1, 2, 3, 4}:
        raise ValueError("monthly statement status is invalid")
    promotion_original = int(row.get("promotion_original_fee_cent") or 0)
    promotion_adjustment = int(row.get("promotion_adjustment_fee_cent") or 0)
    management_original = int(row.get("management_original_fee_cent") or 0)
    management_adjustment = int(row.get("management_adjustment_fee_cent") or 0)
    values: dict[str, Any] = {
        "generation_id": generation_id,
        "base_generation_id": base_generation_id,
        "month": month,
        "store_id": store_id,
        "product_scope": product_scope,
        "product_type": product_type,
        "partition_key": month,
        "sales_order_count": int(row.get("sales_order_count") or 0),
        "sales_amount_cent": int(row.get("sales_amount_cent") or 0),
        "verified_order_count": int(row.get("verified_order_count") or 0),
        "verified_amount_cent": int(row.get("verified_amount_cent") or 0),
        "promotion_base_cent": int(row.get("promotion_base_cent") or 0),
        "promotion_original_fee_cent": promotion_original,
        "promotion_adjustment_fee_cent": promotion_adjustment,
        "promotion_net_fee_cent": promotion_original + promotion_adjustment,
        "management_base_cent": int(row.get("management_base_cent") or 0),
        "management_original_fee_cent": management_original,
        "management_adjustment_fee_cent": management_adjustment,
        "management_net_fee_cent": management_original + management_adjustment,
        "statement_status": status,
        "projection_run_id": generation_id,
        "estimated_receivable_commission_cent": promotion_original
        + promotion_adjustment,
        "commissionable_total_cent": int(row.get("promotion_base_cent") or 0),
        "estimated_payable_commission_cent": management_original
        + management_adjustment,
        "tombstone": False,
    }
    values["checksum"] = hashlib.sha256(_sparse_json(values)).hexdigest()
    return values


def _sparse_monthly_envelope(values: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: values[key]
        for key in (
            "month",
            "store_id",
            "product_scope",
            "product_type",
            "sales_order_count",
            "sales_amount_cent",
            "verified_order_count",
            "verified_amount_cent",
            "promotion_base_cent",
            "promotion_original_fee_cent",
            "promotion_adjustment_fee_cent",
            "promotion_net_fee_cent",
            "management_base_cent",
            "management_original_fee_cent",
            "management_adjustment_fee_cent",
            "management_net_fee_cent",
            "statement_status",
            "projection_run_id",
        )
    }


def _sparse_manifest_values(
    *,
    generation_id: str,
    base_generation_id: str,
    artifact: str,
    partition_key: str,
    digest: _SparsePartitionDigest,
) -> dict[str, Any]:
    owned = digest.row_count > 0
    return {
        "generation_id": generation_id,
        "artifact": artifact,
        "partition_key": partition_key,
        "owner_state": "owned" if owned else "tombstone",
        "source_kind": "overlay" if owned else "tombstone",
        "data_generation_id": generation_id if owned else None,
        "reference_head_generation_id": None,
        "base_generation_id": base_generation_id,
        "row_count": digest.row_count,
        "amount_total_cent": digest.amount_total_cent,
        "status_counts_json": {
            key: digest.status_counts[key]
            for key in sorted(digest.status_counts or {})
        },
        "checksum": digest.digest,
        "last_key": digest.last_key,
    }


def _sparse_assert_writable(
    session: Session, *, generation_id: str, base_generation_id: str
) -> SettlementProjectionGeneration:
    generation = session.get(SettlementProjectionGeneration, generation_id)
    if generation is None or generation.state != "staging":
        raise ValueError("sparse settlement generation is not writable")
    active = session.get(SettlementProjectionActive, "settlement")
    if active is None or active.generation_id != base_generation_id:
        raise ValueError("active settlement pointer changed during sparse build")
    return generation


def _sparse_write_monthly_partition(
    session_factory: Callable[[], Session],
    *,
    generation_id: str,
    base_generation_id: str,
    month: str,
    batch_size: int,
    commit_guard: Callable[[Session], None] | None = None,
    monthly_scope=None,
) -> None:
    with session_factory() as session:
        _sparse_assert_writable(
            session,
            generation_id=generation_id,
            base_generation_id=base_generation_id,
        )
        session.execute(
            delete(SettlementMonthlyOverlay).where(
                SettlementMonthlyOverlay.generation_id == generation_id,
                SettlementMonthlyOverlay.partition_key == month,
            )
        )
        session.execute(
            delete(SettlementProjectionPartitionManifest).where(
                SettlementProjectionPartitionManifest.generation_id == generation_id,
                SettlementProjectionPartitionManifest.artifact == "monthly",
                SettlementProjectionPartitionManifest.partition_key == month,
            )
        )
        digest = _SparsePartitionDigest.fresh("monthly", month)
        pending: list[dict[str, Any]] = []
        result = session.execute(
            _sparse_monthly_query(month, monthly_scope=monthly_scope).execution_options(yield_per=batch_size)
        ).mappings()
        for raw in result:
            values = _sparse_monthly_values(
                raw,
                generation_id=generation_id,
                base_generation_id=base_generation_id,
            )
            cursor = _sparse_cursor(
                "monthly",
                month,
                {
                    "month": month,
                    "store_id": values["store_id"],
                    "product_scope": values["product_scope"],
                    "product_type": values["product_type"],
                },
            )
            digest.add(
                _sparse_monthly_envelope(values),
                amount=int(values["promotion_net_fee_cent"])
                - int(values["management_net_fee_cent"]),
                status=int(values["statement_status"]),
                last_key=cursor,
            )
            if digest.row_count > MAX_SETTLEMENT_PAGE_CARDINALITY:
                raise ValueError("monthly sparse partition exceeds row limit")
            pending.append(values)
            if len(pending) == batch_size:
                session.execute(insert(SettlementMonthlyOverlay), pending)
                pending.clear()
        if pending:
            session.execute(insert(SettlementMonthlyOverlay), pending)
        session.execute(
            insert(SettlementProjectionPartitionManifest),
            [_sparse_manifest_values(
                generation_id=generation_id,
                base_generation_id=base_generation_id,
                artifact="monthly",
                partition_key=month,
                digest=digest,
            )],
        )
        if commit_guard is not None:
            commit_guard(session)
        session.commit()


def _sparse_monthly_ranking_query(generation_id: str, month: str) -> Any:
    return (
        select(
            SettlementMonthlyOverlay.store_id,
            func.coalesce(DimStore.store_name, SettlementMonthlyOverlay.store_id).label(
                "store_name"
            ),
            SettlementMonthlyOverlay.product_scope,
            SettlementMonthlyOverlay.product_type,
            SettlementMonthlyOverlay.sales_order_count,
            SettlementMonthlyOverlay.sales_amount_cent,
            SettlementMonthlyOverlay.verified_order_count,
            SettlementMonthlyOverlay.verified_amount_cent,
            SettlementMonthlyOverlay.promotion_net_fee_cent,
            SettlementMonthlyOverlay.management_net_fee_cent,
        )
        .outerjoin(DimStore, DimStore.store_id == SettlementMonthlyOverlay.store_id)
        .where(
            SettlementMonthlyOverlay.generation_id == generation_id,
            SettlementMonthlyOverlay.partition_key == month,
            or_(
                SettlementMonthlyOverlay.tombstone.is_(False),
                SettlementMonthlyOverlay.tombstone.is_(None),
            ),
        )
        .order_by(
            SettlementMonthlyOverlay.store_id,
            SettlementMonthlyOverlay.product_scope,
            SettlementMonthlyOverlay.product_type,
        )
    )


def _sparse_effective_monthly_relation(
    session: Session,
    *,
    generation_id: str,
    base_generation_id: str,
    affected_months: tuple[str, ...],
    months: tuple[str, ...],
) -> Any | None:
    requested = set(months)
    affected = sorted(requested.intersection(affected_months))
    inherited = sorted(requested.difference(affected_months))
    statements: list[Any] = []

    def overlay_select(source_generation_id: str, source_months: list[str]) -> Any:
        return select(
            SettlementMonthlyOverlay.month.label("month"),
            SettlementMonthlyOverlay.store_id.label("store_id"),
            SettlementMonthlyOverlay.product_scope.label("product_scope"),
            SettlementMonthlyOverlay.product_type.label("product_type"),
            SettlementMonthlyOverlay.sales_order_count.label("sales_order_count"),
            SettlementMonthlyOverlay.sales_amount_cent.label("sales_amount_cent"),
            SettlementMonthlyOverlay.verified_order_count.label("verified_order_count"),
            SettlementMonthlyOverlay.verified_amount_cent.label("verified_amount_cent"),
            SettlementMonthlyOverlay.promotion_net_fee_cent.label(
                "promotion_net_fee_cent"
            ),
            SettlementMonthlyOverlay.management_net_fee_cent.label(
                "management_net_fee_cent"
            ),
        ).where(
            SettlementMonthlyOverlay.generation_id == source_generation_id,
            SettlementMonthlyOverlay.partition_key.in_(source_months),
            or_(
                SettlementMonthlyOverlay.tombstone.is_(False),
                SettlementMonthlyOverlay.tombstone.is_(None),
            ),
        )

    def legacy_select(source_months: list[str]) -> Any:
        return select(
            AggStoreMonthlySettlement.month.label("month"),
            AggStoreMonthlySettlement.store_id.label("store_id"),
            AggStoreMonthlySettlement.product_scope.label("product_scope"),
            AggStoreMonthlySettlement.product_type.label("product_type"),
            AggStoreMonthlySettlement.sales_order_count.label("sales_order_count"),
            AggStoreMonthlySettlement.sales_amount_cent.label("sales_amount_cent"),
            AggStoreMonthlySettlement.verified_order_count.label("verified_order_count"),
            AggStoreMonthlySettlement.verified_amount_cent.label("verified_amount_cent"),
            AggStoreMonthlySettlement.promotion_net_fee_cent.label(
                "promotion_net_fee_cent"
            ),
            AggStoreMonthlySettlement.management_net_fee_cent.label(
                "management_net_fee_cent"
            ),
        ).where(AggStoreMonthlySettlement.month.in_(source_months))

    if affected:
        statements.append(overlay_select(generation_id, affected))
    if inherited:
        resolutions = resolve_projection_partitions(
            session,
            artifact="monthly",
            partition_keys=inherited,
            pinned_generation_id=base_generation_id,
        )
        overlay_groups: dict[str, list[str]] = defaultdict(list)
        legacy_months: list[str] = []
        for month in inherited:
            resolution = resolutions[month]
            if resolution.source_kind == "tombstone":
                continue
            if resolution.source_kind == "legacy_root":
                legacy_months.append(month)
                continue
            if not resolution.actual_data_generation_id:
                raise ValueError("base monthly overlay has no data generation")
            overlay_groups[resolution.actual_data_generation_id].append(month)
        if legacy_months:
            statements.append(legacy_select(legacy_months))
        for source_generation_id, source_months in sorted(overlay_groups.items()):
            statements.append(overlay_select(source_generation_id, source_months))
    if not statements:
        return None
    return union_all(*statements).subquery("effective_sparse_monthly")


def _sparse_cumulative_ranking_query(
    session: Session,
    *,
    generation_id: str,
    base_generation_id: str,
    affected_months: tuple[str, ...],
    cutoff: str,
) -> Any | None:
    formal_month = FORMAL_SETTLEMENT_START.strftime("%Y-%m")
    months = _sparse_month_range(formal_month, cutoff)
    source = _sparse_effective_monthly_relation(
        session,
        generation_id=generation_id,
        base_generation_id=base_generation_id,
        affected_months=affected_months,
        months=months,
    )
    if source is None:
        return None
    return (
        select(
            source.c.store_id,
            func.coalesce(func.max(DimStore.store_name), source.c.store_id).label(
                "store_name"
            ),
            source.c.product_scope,
            source.c.product_type,
            func.sum(source.c.sales_order_count).label("sales_order_count"),
            func.sum(source.c.sales_amount_cent).label("sales_amount_cent"),
            func.sum(source.c.verified_order_count).label("verified_order_count"),
            func.sum(source.c.verified_amount_cent).label("verified_amount_cent"),
            func.sum(source.c.promotion_net_fee_cent).label(
                "promotion_net_fee_cent"
            ),
            func.sum(source.c.management_net_fee_cent).label(
                "management_net_fee_cent"
            ),
        )
        .outerjoin(DimStore, DimStore.store_id == source.c.store_id)
        .group_by(source.c.store_id, source.c.product_scope, source.c.product_type)
        .order_by(source.c.store_id, source.c.product_scope, source.c.product_type)
    )


def _sparse_ranking_values(
    row: Mapping[str, Any],
    *,
    generation_id: str,
    base_generation_id: str,
    period_type: int,
    period_key: str,
) -> dict[str, Any]:
    if period_type not in {1, 2}:
        raise ValueError("ranking period type is invalid")
    period_key = _sparse_month(period_key, label="ranking period key")
    store_id = _sparse_identity(row.get("store_id"), label="ranking store_id")
    product_scope = _sparse_identity(
        row.get("product_scope"), label="ranking product_scope"
    )
    product_type = _sparse_identity(
        row.get("product_type"), label="ranking product_type"
    )
    promotion = int(row.get("promotion_net_fee_cent") or 0)
    management = int(row.get("management_net_fee_cent") or 0)
    prefix = "monthly" if period_type == 1 else "cumulative"
    values: dict[str, Any] = {
        "generation_id": generation_id,
        "base_generation_id": base_generation_id,
        "period_type": period_type,
        "period_key": period_key,
        "store_id": store_id,
        "store_name": str(row.get("store_name") or store_id),
        "product_scope": product_scope,
        "product_type": product_type,
        "partition_key": f"{prefix}:{period_key}",
        "sales_order_count": int(row.get("sales_order_count") or 0),
        "sales_amount_cent": int(row.get("sales_amount_cent") or 0),
        "verified_order_count": int(row.get("verified_order_count") or 0),
        "verified_amount_cent": int(row.get("verified_amount_cent") or 0),
        "promotion_net_fee_cent": promotion,
        "management_net_fee_cent": management,
        "net_settlement_reference_cent": promotion - management,
        "projection_run_id": generation_id,
        "month": period_key,
        "self_sold_self_verified_count": 0,
        "self_sold_other_verified_count": 0,
        "other_sold_self_verified_count": 0,
        "self_verify_income_cent": int(row.get("verified_amount_cent") or 0),
        "effective_commission_income_cent": promotion,
        "tombstone": False,
    }
    values["checksum"] = hashlib.sha256(_sparse_json(values)).hexdigest()
    return values


def _sparse_ranking_envelope(values: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: values[key]
        for key in (
            "period_type",
            "period_key",
            "store_id",
            "store_name",
            "product_scope",
            "product_type",
            "sales_order_count",
            "sales_amount_cent",
            "verified_order_count",
            "verified_amount_cent",
            "promotion_net_fee_cent",
            "management_net_fee_cent",
            "net_settlement_reference_cent",
            "projection_run_id",
            "month",
        )
    }


def _sparse_write_ranking_partition(
    session_factory: Callable[[], Session],
    *,
    generation_id: str,
    base_generation_id: str,
    affected_months: tuple[str, ...],
    period_type: int,
    period_key: str,
    batch_size: int,
    commit_guard: Callable[[Session], None] | None = None,
) -> None:
    prefix = "monthly" if period_type == 1 else "cumulative"
    partition_key = f"{prefix}:{period_key}"
    with session_factory() as session:
        _sparse_assert_writable(
            session,
            generation_id=generation_id,
            base_generation_id=base_generation_id,
        )
        session.execute(
            delete(SettlementRankingOverlay).where(
                SettlementRankingOverlay.generation_id == generation_id,
                SettlementRankingOverlay.partition_key == partition_key,
            )
        )
        session.execute(
            delete(SettlementProjectionPartitionManifest).where(
                SettlementProjectionPartitionManifest.generation_id == generation_id,
                SettlementProjectionPartitionManifest.artifact == "ranking",
                SettlementProjectionPartitionManifest.partition_key == partition_key,
            )
        )
        query = (
            _sparse_monthly_ranking_query(generation_id, period_key)
            if period_type == 1
            else _sparse_cumulative_ranking_query(
                session,
                generation_id=generation_id,
                base_generation_id=base_generation_id,
                affected_months=affected_months,
                cutoff=period_key,
            )
        )
        digest = _SparsePartitionDigest.fresh("ranking", partition_key)
        pending: list[dict[str, Any]] = []
        rows = () if query is None else session.execute(
            query.execution_options(yield_per=batch_size)
        ).mappings()
        for raw in rows:
            values = _sparse_ranking_values(
                raw,
                generation_id=generation_id,
                base_generation_id=base_generation_id,
                period_type=period_type,
                period_key=period_key,
            )
            cursor = _sparse_cursor(
                "ranking",
                partition_key,
                {
                    "period_type": period_type,
                    "period_key": period_key,
                    "store_id": values["store_id"],
                    "product_scope": values["product_scope"],
                    "product_type": values["product_type"],
                },
            )
            digest.add(
                _sparse_ranking_envelope(values),
                amount=int(values["net_settlement_reference_cent"]),
                last_key=cursor,
            )
            if digest.row_count > MAX_SETTLEMENT_PAGE_CARDINALITY:
                raise ValueError("ranking sparse partition exceeds row limit")
            pending.append(values)
            if len(pending) == batch_size:
                session.execute(insert(SettlementRankingOverlay), pending)
                pending.clear()
        if pending:
            session.execute(insert(SettlementRankingOverlay), pending)
        session.execute(
            insert(SettlementProjectionPartitionManifest),
            [_sparse_manifest_values(
                generation_id=generation_id,
                base_generation_id=base_generation_id,
                artifact="ranking",
                partition_key=partition_key,
                digest=digest,
            )],
        )
        if commit_guard is not None:
            commit_guard(session)
        session.commit()


def _sparse_source_input(
    *,
    base_generation_id: str,
    affected_months: tuple[str, ...],
    cumulative_months: tuple[str, ...],
    batch_size: int,
) -> dict[str, Any]:
    return {
        "protocol": SETTLEMENT_SPARSE_PROTOCOL,
        "projection": "settlement",
        "operation": "build_settlement_sparse_overlay",
        "base_generation_id": base_generation_id,
        "affected_months": list(affected_months),
        "cumulative_months": list(cumulative_months),
        "batch_size": batch_size,
    }


def _sparse_result(
    session: Session,
    *,
    generation_id: str,
    base_generation_id: str,
    resumed: bool,
) -> ProjectionManifestSet:
    generation = session.get(SettlementProjectionGeneration, generation_id)
    if generation is None:
        raise ValueError("sparse settlement generation disappeared")
    manifests = list(
        session.scalars(
            select(SettlementProjectionPartitionManifest)
            .where(
                SettlementProjectionPartitionManifest.generation_id == generation_id,
                SettlementProjectionPartitionManifest.artifact.in_(("monthly", "ranking")),
            )
            .order_by(
                SettlementProjectionPartitionManifest.artifact,
                SettlementProjectionPartitionManifest.partition_key,
            )
        )
    )
    monthly = tuple(
        row.partition_key for row in manifests if row.artifact == "monthly"
    )
    ranking = tuple(
        sorted(
            (row.partition_key for row in manifests if row.artifact == "ranking"),
            key=lambda value: (
                0 if value.startswith("monthly:") else 1,
                value.split(":", 1)[1],
            ),
        )
    )
    checksum = generation.manifest_checksum
    if not isinstance(checksum, str) or re.fullmatch(r"[0-9a-f]{64}", checksum) is None:
        raise ValueError("sparse settlement generation has no canonical manifest checksum")
    return ProjectionManifestSet(
        generation_id=generation_id,
        base_generation_id=base_generation_id,
        monthly_partitions=monthly,
        ranking_partitions=ranking,
        manifest_count=len(manifests),
        row_count=sum(int(row.row_count) for row in manifests),
        manifest_checksum=checksum,
        resumed=resumed,
    )


def _sparse_finalize_generation(
    session_factory: Callable[[], Session],
    *,
    generation_id: str,
    base_generation_id: str,
    affected_months: tuple[str, ...],
    cumulative_months: tuple[str, ...],
    batch_size: int,
    resumed: bool,
    commit_guard: Callable[[Session], None] | None = None,
) -> ProjectionManifestSet:
    with session_factory() as session:
        generation = _sparse_assert_writable(
            session,
            generation_id=generation_id,
            base_generation_id=base_generation_id,
        )
        manifest_rows = [
            dict(row)
            for row in session.execute(
                select(
                    SettlementProjectionPartitionManifest.artifact,
                    SettlementProjectionPartitionManifest.partition_key,
                    SettlementProjectionPartitionManifest.owner_state,
                    SettlementProjectionPartitionManifest.source_kind,
                    SettlementProjectionPartitionManifest.data_generation_id,
                    SettlementProjectionPartitionManifest.base_generation_id,
                    SettlementProjectionPartitionManifest.row_count,
                    SettlementProjectionPartitionManifest.amount_total_cent,
                    SettlementProjectionPartitionManifest.status_counts_json,
                    SettlementProjectionPartitionManifest.checksum,
                )
                .where(
                    SettlementProjectionPartitionManifest.generation_id == generation_id
                )
                .order_by(
                    SettlementProjectionPartitionManifest.artifact,
                    SettlementProjectionPartitionManifest.partition_key,
                )
            ).mappings()
        ]
        manifest_checksum = _sparse_generation_manifest_checksum(manifest_rows)
        manifest_count = len(manifest_rows)
        data_rows = sum(int(row["row_count"]) for row in manifest_rows)
        write_rows = 1 + manifest_count + data_rows
        write_bytes = 16_384 + 4_096 * (manifest_count + data_rows)
        wal_bytes = 2 * write_bytes
        terminal = (
            _sparse_cursor(
                str(manifest_rows[-1]["artifact"]),
                str(manifest_rows[-1]["partition_key"]),
                {"partition_key": str(manifest_rows[-1]["partition_key"])},
            )
            if manifest_rows
            else None
        )
        source_input = _sparse_source_input(
            base_generation_id=base_generation_id,
            affected_months=affected_months,
            cumulative_months=cumulative_months,
            batch_size=batch_size,
        )
        generation.estimated_write_rows = write_rows
        generation.estimated_write_bytes = write_bytes
        generation.estimated_wal_bytes = wal_bytes
        generation.estimated_disk_headroom_bytes = 0
        generation.checkpoint_json = {
            **source_input,
            "phase": "settlement_ready",
            "expected_active_pointer": base_generation_id,
            "manifest_count": manifest_count,
            "row_count": data_rows,
            "last_key": terminal,
        }
        generation.last_key = terminal
        generation.manifest_checksum = manifest_checksum
        generation.source_input_json = source_input
        if commit_guard is not None:
            commit_guard(session)
        session.commit()
        return _sparse_result(
            session,
            generation_id=generation_id,
            base_generation_id=base_generation_id,
            resumed=resumed,
        )


def mark_settlement_sparse_overlay_ready(
    session_factory: Callable[[], Session],
    *,
    generation_id: str,
    base_generation_id: str,
    input_fingerprint: str,
    commit_guard: Callable[[Session], None] | None = None,
) -> ProjectionManifestSet:
    """Certify a settlement-only sparse build before pointer publication.

    The shared sparse builder intentionally leaves a generation in ``staging``
    because the finalize state machine may append score partitions before the
    complete generation becomes ready.  Admin settlement rebuilds contain no
    score artifact, so they use this smaller certification step explicitly.
    """

    with session_factory() as session:
        statement = (
            select(SettlementProjectionGeneration)
            .where(SettlementProjectionGeneration.generation_id == generation_id)
        )
        if session.get_bind().dialect.name == "postgresql":
            statement = statement.with_for_update()
        generation = session.scalar(statement)
        if generation is None:
            raise ValueError("sparse settlement generation disappeared before ready")
        if (
            generation.projection_name != "settlement"
            or generation.generation_kind != "lineage"
            or generation.base_generation_id != base_generation_id
            or generation.input_fingerprint != input_fingerprint
            or generation.state not in {"staging", "ready", "published"}
        ):
            raise ValueError("sparse settlement generation metadata conflicts before ready")
        active = session.get(SettlementProjectionActive, "settlement")
        if active is None or active.generation_id != base_generation_id:
            raise ValueError("active settlement pointer changed before sparse ready")

        if generation.state in {"ready", "published"}:
            if commit_guard is not None:
                commit_guard(session)
            return _sparse_result(
                session,
                generation_id=generation_id,
                base_generation_id=base_generation_id,
                resumed=True,
            )

        manifest_rows = [
            dict(row)
            for row in session.execute(
                select(
                    SettlementProjectionPartitionManifest.artifact,
                    SettlementProjectionPartitionManifest.partition_key,
                    SettlementProjectionPartitionManifest.owner_state,
                    SettlementProjectionPartitionManifest.source_kind,
                    SettlementProjectionPartitionManifest.data_generation_id,
                    SettlementProjectionPartitionManifest.base_generation_id,
                    SettlementProjectionPartitionManifest.row_count,
                    SettlementProjectionPartitionManifest.amount_total_cent,
                    SettlementProjectionPartitionManifest.status_counts_json,
                    SettlementProjectionPartitionManifest.checksum,
                    SettlementProjectionPartitionManifest.last_key,
                )
                .where(
                    SettlementProjectionPartitionManifest.generation_id
                    == generation_id,
                    SettlementProjectionPartitionManifest.artifact.in_(
                        ("monthly", "ranking")
                    ),
                )
                .order_by(
                    SettlementProjectionPartitionManifest.artifact,
                    SettlementProjectionPartitionManifest.partition_key,
                )
            ).mappings()
        ]
        manifest_checksum = _sparse_generation_manifest_checksum(manifest_rows)
        row_count = sum(int(row["row_count"]) for row in manifest_rows)
        write_rows = 1 + len(manifest_rows) + row_count
        write_bytes = 16_384 + 4_096 * (len(manifest_rows) + row_count)
        generation.state = "ready"
        generation.manifest_checksum = manifest_checksum
        generation.last_key = manifest_rows[-1]["last_key"] if manifest_rows else None
        generation.estimated_write_rows = write_rows
        generation.estimated_write_bytes = write_bytes
        generation.estimated_wal_bytes = 2 * write_bytes
        generation.estimated_disk_headroom_bytes = 0
        generation.checkpoint_json = {
            **(generation.checkpoint_json or {}),
            "phase": "settlement_ready",
            "expected_active_pointer": base_generation_id,
            "manifest_count": len(manifest_rows),
            "row_count": row_count,
            "last_key": generation.last_key,
        }
        if commit_guard is not None:
            commit_guard(session)
        session.commit()
        return _sparse_result(
            session,
            generation_id=generation_id,
            base_generation_id=base_generation_id,
            resumed=False,
        )


def build_settlement_sparse_overlay(
    session_factory: Callable[[], Session],
    *,
    generation_id: str,
    base_generation_id: str,
    affected_months: Iterable[str],
    batch_size: int,
    input_fingerprint: str,
    source_job_id: str | None = None,
    commit_guard: Callable[[Session], None] | None = None,
    progress_callback: Callable[[str, int, int | None], None] | None = None,
    monthly_scope=None,
) -> ProjectionManifestSet:
    """Build only claimed monthly/ranking partitions over a pinned base.

    Each partition is committed independently to keep transactions and memory
    bounded.  A retry rebuilds only this generation's claimed partitions; the
    legacy aggregate and active pointer are never mutated here.
    """

    if not callable(session_factory):
        raise TypeError("session_factory must be callable")
    with session_factory() as preflight_session:
        base, affected, cumulative_months, existing = _sparse_preflight(
            preflight_session,
            generation_id=generation_id,
            base_generation_id=base_generation_id,
            affected_months=affected_months,
            batch_size=batch_size,
            input_fingerprint=input_fingerprint,
        )
        base_depth = int(base.lineage_depth)
        has_existing_generation = existing is not None
        resumed = bool(
            existing is not None
            and preflight_session.scalar(
                select(func.count())
                .select_from(SettlementProjectionPartitionManifest)
                .where(
                    SettlementProjectionPartitionManifest.generation_id
                    == generation_id
                )
            )
        )
        existing_state = existing.state if existing is not None else None

    partition_total = len(affected) * 2 + len(cumulative_months)
    if progress_callback is not None:
        progress_callback("build_sparse_projection", 0, partition_total)

    if existing_state in {"ready", "published"}:
        with session_factory() as session:
            if commit_guard is not None:
                commit_guard(session)
            result = _sparse_result(
                session,
                generation_id=generation_id,
                base_generation_id=base_generation_id,
                resumed=True,
            )
        if progress_callback is not None:
            progress_callback(
                "build_sparse_projection", partition_total, partition_total
            )
        return result

    source_input = _sparse_source_input(
        base_generation_id=base_generation_id,
        affected_months=affected,
        cumulative_months=cumulative_months,
        batch_size=batch_size,
    )
    if not has_existing_generation:
        with session_factory() as session:
            active = session.get(SettlementProjectionActive, "settlement")
            if active is None or active.generation_id != base_generation_id:
                raise ValueError("active settlement pointer changed before sparse claim")
            session.add(
                SettlementProjectionGeneration(
                    generation_id=generation_id,
                    base_generation_id=base_generation_id,
                    generation_kind="lineage",
                    compaction_base_generation_id=None,
                    projection_name="settlement",
                    state="staging",
                    input_fingerprint=input_fingerprint,
                    lineage_depth=base_depth + 1,
                    estimated_write_rows=0,
                    estimated_write_bytes=0,
                    estimated_wal_bytes=0,
                    estimated_disk_headroom_bytes=0,
                    checkpoint_json={
                        **source_input,
                        "phase": "settlement_build",
                        "expected_active_pointer": base_generation_id,
                        "manifest_count": 0,
                        "row_count": 0,
                        "last_key": None,
                    },
                    last_key=None,
                    manifest_checksum=None,
                    source_job_id=source_job_id,
                    source_input_json=source_input,
                )
            )
            try:
                if commit_guard is not None:
                    commit_guard(session)
                session.commit()
            except IntegrityError:
                session.rollback()
                peer = session.get(SettlementProjectionGeneration, generation_id)
                if (
                    peer is None
                    or peer.base_generation_id != base_generation_id
                    or peer.input_fingerprint != input_fingerprint
                    or peer.state != "staging"
                ):
                    raise
                resumed = True

    completed_partitions = 0
    for month in affected:
        _sparse_write_monthly_partition(
            session_factory,
            generation_id=generation_id,
            base_generation_id=base_generation_id,
            month=month,
            batch_size=batch_size,
            commit_guard=commit_guard,
            **({"monthly_scope": monthly_scope} if monthly_scope is not None else {}),
        )
        completed_partitions += 1
        if progress_callback is not None:
            progress_callback(
                "build_sparse_projection",
                completed_partitions,
                partition_total,
            )
    for month in affected:
        _sparse_write_ranking_partition(
            session_factory,
            generation_id=generation_id,
            base_generation_id=base_generation_id,
            affected_months=affected,
            period_type=1,
            period_key=month,
            batch_size=batch_size,
            commit_guard=commit_guard,
        )
        completed_partitions += 1
        if progress_callback is not None:
            progress_callback(
                "build_sparse_projection",
                completed_partitions,
                partition_total,
            )
    for month in cumulative_months:
        _sparse_write_ranking_partition(
            session_factory,
            generation_id=generation_id,
            base_generation_id=base_generation_id,
            affected_months=affected,
            period_type=2,
            period_key=month,
            batch_size=batch_size,
            commit_guard=commit_guard,
        )
        completed_partitions += 1
        if progress_callback is not None:
            progress_callback(
                "build_sparse_projection",
                completed_partitions,
                partition_total,
            )
    result = _sparse_finalize_generation(
        session_factory,
        generation_id=generation_id,
        base_generation_id=base_generation_id,
        affected_months=affected,
        cumulative_months=cumulative_months,
        batch_size=batch_size,
        resumed=resumed,
        commit_guard=commit_guard,
    )
    if progress_callback is not None:
        progress_callback(
            "build_sparse_projection", partition_total, partition_total
        )
    return result


def settle_coupon_local(
    session: Session,
    coupon: RawDouyinOrderCoupon | str,
    calculation_run_id: str,
    *,
    detail_only: bool = False,
) -> LocalSettlementResult:
    """Lock and rebuild one coupon's local settlement facts.

    This is intentionally a coupon-level primitive.  It never discovers or
    iterates other coupons, monthly/ranking projections, or a global DQI set;
    the caller owns batching and impact closure in a later slice.
    """

    coupon_id = coupon.coupon_id if isinstance(coupon, RawDouyinOrderCoupon) else str(coupon)
    locked_coupon = session.scalar(
        select(RawDouyinOrderCoupon)
        .where(RawDouyinOrderCoupon.coupon_id == coupon_id)
        .with_for_update()
    )
    if locked_coupon is None:
        raise ValueError(f"unknown settlement coupon: {coupon_id}")

    previous = _capture_local_coupon_state(session, coupon_id, detail_only=detail_only)
    months: set[str] = set()
    stores: set[str] = set()
    _collect_local_affected_checkpoint(previous, months, stores)
    session.info["incremental_dqi_identity"] = True
    invalid = False
    locked = False
    try:
        order = _raw_order_for_coupon(session, locked_coupon)
        invalid = _is_invalid_or_closed_coupon(locked_coupon, order)
        if invalid:
            locked = not detail_only and _local_coupon_settlement_locked(session, previous)
            session.execute(
                delete(SettlementOrderDetail).where(
                    SettlementOrderDetail.coupon_id == coupon_id
                )
            )
            if not detail_only and not locked:
                session.execute(
                    delete(SettlementFeeResultCurrent).where(
                        SettlementFeeResultCurrent.coupon_id == coupon_id
                    )
                )
            _record_issue(
                session,
                issue_type="incremental_invalid_coupon",
                message="券已失效或关闭，已更新订单明细。" if detail_only else "券已失效或关闭，局部结算事实已按锁账状态处理。",
                order_id=locked_coupon.order_id,
                coupon_id=coupon_id,
                source_run_id=calculation_run_id,
                severity="warning",
                raw_context={
                    "coupon_status": locked_coupon.coupon_status_normalized
                    or locked_coupon.coupon_status,
                    **({"fee_processing": "monthly"} if detail_only else {"locked": locked}),
                },
                identity_suffix="invalid-or-closed",
            )
        else:
            session.execute(
                delete(SettlementOrderDetail).where(
                    SettlementOrderDetail.coupon_id == coupon_id
                )
            )
            if detail_only:
                _materialize_coupon(session, locked_coupon, source_run_id=calculation_run_id,
                                    calculate_commission=False, previous_detail=previous["detail"])
            else:
                _materialize_coupon(session, locked_coupon, source_run_id=calculation_run_id)
                rebuild_dual_fee_results(
                    session,
                    calculation_run_id=calculation_run_id,
                    coupon_ids=(coupon_id,),
                )
        session.flush()
    finally:
        session.info.pop("incremental_dqi_identity", None)

    current = _capture_local_coupon_state(session, coupon_id, detail_only=detail_only)
    _collect_local_affected_checkpoint(current, months, stores)
    return LocalSettlementResult(
        coupon_id=coupon_id,
        invalid=invalid,
        locked=locked,
        detail_count=int(current["detail"] is not None),
        result_count=max(0, len(current["results"]) - len(previous["results"])),
        adjustment_count=max(
            0, len(current["adjustments"]) - len(previous["adjustments"])
        ),
        affected_months=sorted(months),
        affected_store_ids=sorted(stores),
        completed=True,
    )


# Names retained for the next slice's integration adapter without making that
# adapter part of this local-kernel task.
settle_coupon_incremental = settle_coupon_local
settle_one_coupon = settle_coupon_local


def settle_impacted_coupons(
    session_factory: Any,
    source_run_id: str,
    page_fence: Any,
    impact_batch_size: int,
    coupon_batch_size: int,
    *,
    detail_only: bool = False,
) -> dict[str, Any]:
    """Settle only coupons selected by one source run's impact stream.

    Impacts are consumed with an ``id`` keyset page (never ``offset`` or an
    unbounded ``all()``).  Each selected coupon page is settled in an
    independent short transaction.  The fence is checked immediately before
    that transaction commits; a false fence rolls back only the current page
    and returns ``completed=False`` while preserving earlier commits.  A
    caller may safely retry from the impact stream head: the coupon kernel's
    input fingerprint and revision fences turn already committed coupons into
    no-ops.

    ``impact_count`` counts impact rows consumed (including safe-to-skip rows),
    ``coupon_count`` counts coupon rows handed to the kernel, and the three
    projection counts sum the corresponding kernel deltas after a successful
    commit.  ``last_impact_id`` advances only after an entire impact page has
    been consumed.  ``affected_months`` and ``affected_store_ids`` are sorted
    de-duplicated checkpoint dimensions gathered from both impact closures and
    committed coupon results. ``unresolved_verify_impact_count`` counts verify
    impacts with no exact identity linked to a current coupon. ``completed``
    means the impact stream was consumed, not that these orphan records had
    calculable fees; their original impacts remain the diagnostic evidence.
    """

    if not callable(session_factory):
        raise TypeError("session_factory must be callable")
    if page_fence is not None and not callable(page_fence):
        raise TypeError("page_fence must be callable or None")
    safe_impact_batch_size = min(
        _positive_batch_size(impact_batch_size, "impact_batch_size"),
        MAX_SETTLEMENT_IMPACT_BATCH_SIZE,
    )
    safe_coupon_batch_size = min(
        _positive_batch_size(coupon_batch_size, "coupon_batch_size"),
        MAX_SETTLEMENT_COUPON_BATCH_SIZE,
    )

    summary: dict[str, Any] = {
        "impact_count": 0,
        "coupon_count": 0,
        "detail_count": 0,
        "result_count": 0,
        "adjustment_count": 0,
        "unresolved_verify_impact_count": 0,
        "last_impact_id": 0,
        "affected_months": [],
        "affected_store_ids": [],
        "completed": False,
    }
    affected_months: set[str] = set()
    affected_store_ids: set[str] = set()
    last_impact_id = 0

    while True:
        impact_page = _read_settlement_impact_page(
            session_factory,
            source_run_id=str(source_run_id),
            after_impact_id=last_impact_id,
            limit=safe_impact_batch_size,
        )
        if not impact_page:
            if not _settlement_fence_only(session_factory, page_fence):
                summary["last_impact_id"] = last_impact_id
                summary["affected_months"] = sorted(affected_months)
                summary["affected_store_ids"] = sorted(affected_store_ids)
                return summary
            summary["last_impact_id"] = last_impact_id
            summary["affected_months"] = sorted(affected_months)
            summary["affected_store_ids"] = sorted(affected_store_ids)
            summary["completed"] = True
            return summary

        summary["impact_count"] += len(impact_page)
        page_months: set[str] = set()
        page_store_ids: set[str] = set()
        page_coupon_ids: set[str] = set()
        page_order_ids: set[str] = set()
        page_verify_ids: set[str] = set()
        page_poi_ids: set[str] = set()
        page_selector_store_ids: set[str] = set()
        page_verify_selectors: list[_SettlementCouponSelectors] = []
        for impact in impact_page:
            selectors = _settlement_coupon_selectors(impact)
            is_verify = impact["entity_type"] in {
                "verify", "verify_record", "douyin_verify_record"
            }
            if is_verify:
                page_verify_selectors.append(selectors)
            if not selectors.has_sources and not is_verify:
                continue
            _collect_settlement_impact_dimensions(
                impact,
                affected_months=page_months,
                affected_store_ids=page_store_ids,
            )
            page_coupon_ids.update(selectors.direct_coupon_ids)
            page_order_ids.update(selectors.order_ids)
            page_verify_ids.update(selectors.verify_ids)
            page_poi_ids.update(selectors.poi_ids)
            page_selector_store_ids.update(selectors.store_ids)
            _enforce_settlement_page_cardinality(
                page_coupon_ids=page_coupon_ids,
                page_order_ids=page_order_ids,
                page_verify_ids=page_verify_ids,
                page_poi_ids=page_poi_ids,
                page_selector_store_ids=page_selector_store_ids,
                page_months=page_months,
                page_store_ids=page_store_ids,
            )
        summary["unresolved_verify_impact_count"] += (
            _count_unresolved_settlement_verify_impacts(
                session_factory, page_verify_selectors
            )
        )
        selectors = _SettlementCouponSelectors(
            direct_coupon_ids=tuple(sorted(page_coupon_ids)),
            order_ids=tuple(sorted(page_order_ids)),
            verify_ids=tuple(sorted(page_verify_ids)),
            poi_ids=tuple(sorted(page_poi_ids)),
            store_ids=tuple(sorted(page_selector_store_ids)),
        )
        coupon_cursor: str | None = None
        committed_any = False
        while selectors.has_sources:
            coupon_ids = _read_settlement_coupon_page(
                session_factory,
                selectors,
                after_coupon_id=coupon_cursor,
                limit=safe_coupon_batch_size,
            )
            if not coupon_ids:
                break
            batch_result = _settle_coupon_batch(
                session_factory,
                coupon_ids=coupon_ids,
                source_run_id=str(source_run_id),
                page_fence=page_fence,
                **({"detail_only": True} if detail_only else {}),
            )
            if batch_result is None:
                # Once any batch from this impact page committed, report the
                # page's closure dimensions conservatively even though the
                # current batch was fenced out.  Do not expose rolled-back
                # page dimensions when the first batch itself failed.
                if committed_any:
                    affected_months.update(page_months)
                    affected_store_ids.update(page_store_ids)
                summary["last_impact_id"] = last_impact_id
                summary["affected_months"] = sorted(affected_months)
                summary["affected_store_ids"] = sorted(affected_store_ids)
                return summary
            committed_any = True
            summary["coupon_count"] += len(coupon_ids)
            summary["detail_count"] += batch_result["detail_count"]
            summary["result_count"] += batch_result["result_count"]
            summary["adjustment_count"] += batch_result["adjustment_count"]
            affected_months.update(batch_result["affected_months"])
            affected_store_ids.update(batch_result["affected_store_ids"])
            coupon_cursor = coupon_ids[-1]
        if not selectors.has_sources:
            # Unknown/irrelevant impacts are intentionally skipped, but a
            # short fenced transaction still proves ownership before the
            # impact page can advance.
            if not _settlement_fence_only(session_factory, page_fence):
                summary["last_impact_id"] = last_impact_id
                summary["affected_months"] = sorted(affected_months)
                summary["affected_store_ids"] = sorted(affected_store_ids)
                return summary
        elif not committed_any:
            # A valid selector can point at a row deleted between capture and
            # settlement. Keep this page bounded and fence the no-op.
            if not _settlement_fence_only(session_factory, page_fence):
                summary["last_impact_id"] = last_impact_id
                summary["affected_months"] = sorted(affected_months)
                summary["affected_store_ids"] = sorted(affected_store_ids)
                return summary
        # The successful page fence also covers unresolved verify impacts
        # without exact selectors. Their publication dimensions still matter.
        affected_months.update(page_months)
        affected_store_ids.update(page_store_ids)

        last_impact_id = int(impact_page[-1]["id"])
        summary["last_impact_id"] = last_impact_id


def _positive_batch_size(value: int, name: str) -> int:
    try:
        bounded = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a positive integer") from exc
    if bounded <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return bounded


def _enforce_settlement_page_cardinality(
    *,
    page_coupon_ids: set[str],
    page_order_ids: set[str],
    page_verify_ids: set[str],
    page_poi_ids: set[str],
    page_selector_store_ids: set[str],
    page_months: set[str],
    page_store_ids: set[str],
) -> None:
    cardinality = sum(
        len(values)
        for values in (
            page_coupon_ids,
            page_order_ids,
            page_verify_ids,
            page_poi_ids,
            page_selector_store_ids,
            page_months,
            page_store_ids,
        )
    )
    if cardinality > MAX_SETTLEMENT_PAGE_CARDINALITY:
        raise ValueError("settlement impact page exceeds maximum cardinality")


def _read_settlement_impact_page(
    session_factory: Any,
    *,
    source_run_id: str,
    after_impact_id: int,
    limit: int,
) -> list[dict[str, Any]]:
    session = session_factory()
    try:
        session.begin()
        rows = list(
            session.scalars(
                select(JobImpact)
                .where(
                    JobImpact.source_run_id == source_run_id,
                    JobImpact.id > int(after_impact_id),
                )
                .order_by(JobImpact.id)
                .limit(limit)
            )
        )
        return [_snapshot_settlement_impact(row) for row in rows]
    finally:
        try:
            session.rollback()
        finally:
            session.close()


def _snapshot_settlement_impact(impact: JobImpact) -> dict[str, Any]:
    return {
        "id": int(impact.id),
        "entity_type": str(impact.entity_type or "").strip().lower(),
        "entity_key": str(impact.entity_key or ""),
        "old_values_json": dict(impact.old_values_json or {}),
        "new_values_json": dict(impact.new_values_json or {}),
        "affected_closure_json": dict(impact.affected_closure_json or {}),
    }


@dataclass(frozen=True)
class _SettlementCouponSelectors:
    direct_coupon_ids: tuple[str, ...] = ()
    order_ids: tuple[str, ...] = ()
    verify_ids: tuple[str, ...] = ()
    poi_ids: tuple[str, ...] = ()
    store_ids: tuple[str, ...] = ()

    @property
    def has_sources(self) -> bool:
        return bool(
            self.direct_coupon_ids
            or self.order_ids
            or self.verify_ids
            or self.poi_ids
            or self.store_ids
        )


def _settlement_values(payload: Mapping[str, Any] | None, key: str) -> tuple[str, ...]:
    if not isinstance(payload, Mapping) or not payload:
        return ()
    value = payload.get(key)
    if value in (None, ""):
        return ()
    if isinstance(value, (list, tuple, set)) and len(value) > MAX_SETTLEMENT_CLOSURE_VALUES:
        raise ValueError(
            "settlement impact closure field exceeds maximum cardinality"
        )
    values = value if isinstance(value, (list, tuple, set)) else (value,)
    return tuple(str(item) for item in values if item not in (None, ""))


def _settlement_values_with_old_new(
    payload: Mapping[str, Any] | None, key: str
) -> tuple[str, ...]:
    values = set(_settlement_values(payload, key))
    values.update(_settlement_values(payload, f"old_{key}"))
    values.update(_settlement_values(payload, f"new_{key}"))
    return tuple(sorted(values))


def _settlement_payloads(impact: Mapping[str, Any]) -> tuple[Mapping[str, Any], ...]:
    closure = impact.get("affected_closure_json") or {}
    payloads: list[Mapping[str, Any]] = [closure]
    for key in (
        "old",
        "new",
        "old_values",
        "new_values",
        "old_values_json",
        "new_values_json",
    ):
        nested = closure.get(key) if isinstance(closure, Mapping) else None
        if isinstance(nested, Mapping):
            payloads.append(nested)
    payloads.extend(
        (
            impact.get("old_values_json") or {},
            impact.get("new_values_json") or {},
        )
    )
    return tuple(payloads)


def _collect_settlement_impact_dimensions(
    impact: Mapping[str, Any],
    *,
    affected_months: set[str],
    affected_store_ids: set[str],
) -> None:
    for payload in _settlement_payloads(impact):
        for field_name in (
            "affected_months",
            "sale_months",
            "verify_months",
            "refund_months",
            "clue_months",
            "months",
            "original_business_month",
            "posting_month",
            "adjustment_posting_month",
        ):
            affected_months.update(
                _settlement_values_with_old_new(payload, field_name)
            )
        affected_store_ids.update(
            _settlement_values_with_old_new(payload, "store_ids")
        )
        affected_store_ids.update(
            _settlement_values_with_old_new(payload, "affected_store_ids")
        )
        for field_name in ("sale_store_ids", "verify_store_ids"):
            affected_store_ids.update(
                _settlement_values_with_old_new(payload, field_name)
            )
        for field_name in (
            "sale_store_id",
            "verify_store_id",
            "old_store_id",
            "new_store_id",
        ):
            affected_store_ids.update(
                _settlement_values_with_old_new(payload, field_name)
            )
        for field_name in (
            "sale_time",
            "pay_time",
            "create_order_time",
            "verify_time",
            "cancel_time",
            "occurred_at",
            "coupon_refund_time",
            "latest_refund_at",
            "create_time_detail",
            "month",
        ):
            for value in _settlement_values_with_old_new(payload, field_name):
                affected_months.update(_settlement_months(value))


def _settlement_month(value: str) -> str | None:
    raw = str(value).strip()
    if len(raw) >= 7 and raw[4] == "-":
        candidate = raw[:7]
        if candidate[:4].isdigit() and candidate[5:7].isdigit():
            return candidate
    return None


def _settlement_months(value: Any) -> set[str]:
    """Return raw and Shanghai business months for timestamp-like values.

    Aware timestamps are interpreted in their own timezone; naive datetime
    objects and timestamp strings follow the project convention of UTC before
    Shanghai business-month conversion.  Both forms retain the raw ``YYYY-MM``
    prefix and add the derived Shanghai month.  Date-only values and plain
    ``YYYY-MM`` values remain raw-month-only.
    """

    raw = str(value).strip()
    months: set[str] = set()
    raw_month = _settlement_month(raw)
    if raw_month:
        months.add(raw_month)
    parsed: datetime | None = None
    if isinstance(value, datetime):
        parsed = value
    elif "T" in raw or " " in raw:
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            parsed = None
    if parsed is not None:
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        months.add(parsed.astimezone(SHANGHAI).strftime("%Y-%m"))
    return months


def _settlement_coupon_selectors(impact: Mapping[str, Any]) -> _SettlementCouponSelectors:
    entity_type = str(impact.get("entity_type") or "").strip().lower()
    entity_key = str(impact.get("entity_key") or "").strip()
    coupon_types = {"coupon"}
    order_types = {"order"}
    refund_types = {"refund", "refund_event", "douyin_refund_event", "refund_record"}
    verify_types = {"verify", "verify_record", "douyin_verify_record"}
    mapping_types = {"store_poi_mapping", "store-poi-mapping", "poi_mapping"}
    if entity_type not in coupon_types | order_types | refund_types | verify_types | mapping_types:
        return _SettlementCouponSelectors()

    def typed_values(
        payload: Mapping[str, Any] | None,
        plural_names: tuple[str, ...],
        scalar_names: tuple[str, ...],
    ) -> set[str]:
        values: set[str] = set()
        for name in plural_names:
            values.update(_settlement_values_with_old_new(payload, name))
        for name in scalar_names:
            values.update(_settlement_values_with_old_new(payload, name))
        return values

    payloads = _settlement_payloads(impact)
    coupon_ids: set[str] = set()
    order_ids: set[str] = set()
    verify_ids: set[str] = set()
    poi_ids: set[str] = set()
    store_ids: set[str] = set()
    if entity_type in coupon_types:
        for payload in payloads:
            coupon_ids.update(
                typed_values(payload, ("coupon_ids",), ("coupon_id",))
            )
        if entity_key:
            coupon_ids.add(entity_key)
    elif entity_type in order_types:
        for payload in payloads:
            order_ids.update(
                typed_values(payload, ("order_ids",), ("order_id",))
            )
        if entity_key:
            order_ids.add(entity_key)
    elif entity_type in verify_types:
        for payload in payloads:
            coupon_ids.update(
                typed_values(payload, ("coupon_ids",), ("coupon_id",))
            )
            verify_ids.update(
                typed_values(payload, ("verify_ids",), ("verify_id",))
            )
            # POIs describe publication dimensions for an ordinary verify
            # event; only a mapping change authorizes historical POI fanout.
        if entity_key:
            verify_ids.add(entity_key)
    elif entity_type in mapping_types:
        for payload in payloads:
            for field_names in (
                ("poi_ids",),
                ("verify_poi_ids",),
                ("intention_poi_ids",),
            ):
                poi_ids.update(typed_values(payload, field_names, ()))
            poi_ids.update(typed_values(payload, (), ("poi_id",)))
            store_ids.update(
                typed_values(payload, ("store_ids",), ("store_id",))
            )
            store_ids.update(
                typed_values(payload, ("sale_store_ids",), ()))
            store_ids.update(
                typed_values(payload, ("verify_store_ids",), ()))
        # Capture entity_key is the POI.  Never guess it is a store id.
        if entity_key:
            poi_ids.add(entity_key)
    else:  # refund_types
        old_values = impact.get("old_values_json")
        new_values = impact.get("new_values_json")
        typed_side = False
        for payload in (old_values, new_values):
            side_coupons = typed_values(payload, ("coupon_ids",), ("coupon_id",))
            side_orders = typed_values(payload, ("order_ids",), ("order_id",))
            if side_coupons:
                coupon_ids.update(side_coupons)
                typed_side = True
            elif side_orders:
                order_ids.update(side_orders)
                typed_side = True
        if not typed_side:
            closure = impact.get("affected_closure_json")
            closure_coupons = typed_values(
                closure, ("coupon_ids",), ("coupon_id",)
            )
            closure_orders = typed_values(closure, ("order_ids",), ("order_id",))
            if closure_coupons:
                coupon_ids.update(closure_coupons)
            else:
                order_ids.update(closure_orders)
    return _SettlementCouponSelectors(
        direct_coupon_ids=tuple(sorted(coupon_ids)),
        order_ids=tuple(sorted(order_ids)),
        verify_ids=tuple(sorted(verify_ids)),
        poi_ids=tuple(sorted(poi_ids)),
        store_ids=tuple(sorted(store_ids)),
    )


def _read_settlement_coupon_page(
    session_factory: Any,
    selectors: _SettlementCouponSelectors,
    *,
    after_coupon_id: str | None,
    limit: int,
) -> list[str]:
    session = session_factory()
    try:
        session.begin()
        predicates = []
        if selectors.direct_coupon_ids:
            predicates.append(
                RawDouyinOrderCoupon.coupon_id.in_(selectors.direct_coupon_ids)
            )
        if selectors.order_ids:
            predicates.append(RawDouyinOrderCoupon.order_id.in_(selectors.order_ids))
        if selectors.verify_ids:
            predicates.append(
                RawDouyinOrderCoupon.coupon_id.in_(
                    select(RawDouyinVerifyRecord.coupon_id).where(
                        RawDouyinVerifyRecord.verify_id.in_(selectors.verify_ids),
                        RawDouyinVerifyRecord.coupon_id.is_not(None),
                    )
                )
            )
            # A changed/deleted raw coupon link can still have an exact
            # historical detail link. Never infer siblings from its order.
            predicates.append(
                RawDouyinOrderCoupon.coupon_id.in_(
                    select(SettlementOrderDetail.coupon_id).where(
                        SettlementOrderDetail.verify_id.in_(selectors.verify_ids)
                    )
                )
            )
        if selectors.poi_ids:
            predicates.append(
                RawDouyinOrderCoupon.coupon_id.in_(
                    select(RawDouyinVerifyRecord.coupon_id).where(
                        RawDouyinVerifyRecord.poi_id.in_(selectors.poi_ids),
                        RawDouyinVerifyRecord.coupon_id.is_not(None),
                    )
                )
            )
            predicates.append(
                RawDouyinOrderCoupon.order_id.in_(
                    select(RawDouyinOrder.order_id).where(
                        RawDouyinOrder.intention_poi_id.in_(selectors.poi_ids)
                    )
                )
            )
        if selectors.store_ids:
            mapping_pois = select(DimStorePoiMapping.poi_id).where(
                DimStorePoiMapping.store_id.in_(selectors.store_ids)
            )
            predicates.append(
                RawDouyinOrderCoupon.coupon_id.in_(
                    select(RawDouyinVerifyRecord.coupon_id).where(
                        RawDouyinVerifyRecord.poi_id.in_(mapping_pois),
                        RawDouyinVerifyRecord.coupon_id.is_not(None),
                    )
                )
            )
            predicates.append(
                RawDouyinOrderCoupon.order_id.in_(
                    select(RawDouyinOrder.order_id).where(
                        RawDouyinOrder.intention_poi_id.in_(mapping_pois)
                    )
                )
            )
        if not predicates:
            return []
        statement = select(RawDouyinOrderCoupon.coupon_id).where(or_(*predicates))
        if after_coupon_id is not None:
            statement = statement.where(RawDouyinOrderCoupon.coupon_id > after_coupon_id)
        statement = statement.order_by(RawDouyinOrderCoupon.coupon_id).limit(limit)
        return [str(value) for value in session.scalars(statement)]
    finally:
        try:
            session.rollback()
        finally:
            session.close()


def _count_unresolved_settlement_verify_impacts(
    session_factory: Any,
    selectors: list[_SettlementCouponSelectors],
) -> int:
    """Resolve a bounded impact page using exact current or historical links."""
    if not selectors:
        return 0
    coupon_ids = {value for item in selectors for value in item.direct_coupon_ids}
    verify_ids = {value for item in selectors for value in item.verify_ids}
    statements = []
    if coupon_ids:
        statements.append(
            select(literal("coupon"), RawDouyinOrderCoupon.coupon_id).where(
                RawDouyinOrderCoupon.coupon_id.in_(coupon_ids)
            )
        )
    if verify_ids:
        for model in (RawDouyinVerifyRecord, SettlementOrderDetail):
            statements.append(
                select(literal("verify"), model.verify_id)
                .join(
                    RawDouyinOrderCoupon,
                    RawDouyinOrderCoupon.coupon_id == model.coupon_id,
                )
                .where(model.verify_id.in_(verify_ids))
            )
    if not statements:
        return len(selectors)
    # UNION returns at most one row per supplied identity, even if historical
    # details share a verify id. Both sets are bounded by the impact page gate.
    statement = union(*statements).limit(len(coupon_ids) + len(verify_ids))
    session = session_factory()
    try:
        session.begin()
        resolved = set(session.execute(statement))
        return sum(
            not any(("coupon", value) in resolved for value in item.direct_coupon_ids)
            and not any(("verify", value) in resolved for value in item.verify_ids)
            for item in selectors
        )
    finally:
        try:
            session.rollback()
        finally:
            session.close()


def _settle_coupon_batch(
    session_factory: Any,
    *,
    coupon_ids: list[str],
    source_run_id: str,
    page_fence: Any,
    detail_only: bool = False,
) -> dict[str, Any] | None:
    session = session_factory()
    batch_totals = {
        "detail_count": 0,
        "result_count": 0,
        "adjustment_count": 0,
        "affected_months": set(),
        "affected_store_ids": set(),
    }
    try:
        session.begin()
        for coupon_id in coupon_ids:
            result = settle_coupon_local(
                session, coupon_id, source_run_id,
                **({"detail_only": True} if detail_only else {}),
            )
            batch_totals["detail_count"] += int(result.get("detail_count", 0) or 0)
            batch_totals["result_count"] += int(result.get("result_count", 0) or 0)
            batch_totals["adjustment_count"] += int(result.get("adjustment_count", 0) or 0)
            batch_totals["affected_months"].update(
                str(value)
                for value in result.get("affected_months", []) or []
                if value not in (None, "")
            )
            batch_totals["affected_store_ids"].update(
                str(value)
                for value in result.get("affected_store_ids", []) or []
                if value not in (None, "")
            )
        if page_fence is not None and not bool(page_fence(session)):
            session.rollback()
            return None
        session.commit()
        return {
            "detail_count": int(batch_totals["detail_count"]),
            "result_count": int(batch_totals["result_count"]),
            "adjustment_count": int(batch_totals["adjustment_count"]),
            "affected_months": sorted(batch_totals["affected_months"]),
            "affected_store_ids": sorted(batch_totals["affected_store_ids"]),
        }
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()


def _settlement_fence_only(session_factory: Any, page_fence: Any) -> bool:
    session = session_factory()
    try:
        session.begin()
        if page_fence is not None and not bool(page_fence(session)):
            session.rollback()
            return False
        session.commit()
        return True
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()


def _capture_local_coupon_state(
    session: Session, coupon_id: str, *, detail_only: bool = False,
) -> dict[str, Any]:
    detail = session.scalar(
        select(SettlementOrderDetail).where(
            SettlementOrderDetail.coupon_id == coupon_id
        )
    )
    results = list(
        session.scalars(
            select(SettlementFeeResult)
            .where(SettlementFeeResult.coupon_id == coupon_id)
            .order_by(SettlementFeeResult.fee_direction, SettlementFeeResult.result_version)
        )
    )
    # Existing fee rows can identify a previously affected store even when
    # today's raw fact does not resolve that store. Keep that score scope.
    if detail_only:
        return {"detail": detail, "current": [], "results": results, "adjustments": []}
    current = list(
        session.scalars(
            select(SettlementFeeResultCurrent)
            .where(SettlementFeeResultCurrent.coupon_id == coupon_id)
            .order_by(SettlementFeeResultCurrent.fee_direction)
        )
    )
    adjustments = list(
        session.scalars(
            select(SettlementFeeAdjustment)
            .where(SettlementFeeAdjustment.coupon_id == coupon_id)
            .order_by(
                SettlementFeeAdjustment.occurred_at,
                SettlementFeeAdjustment.adjustment_id,
            )
        )
    )
    return {
        "detail": detail,
        "current": current,
        "results": results,
        "adjustments": adjustments,
    }


def _collect_local_affected_checkpoint(
    state: dict[str, Any], months: set[str], stores: set[str]
) -> None:
    detail = state.get("detail")
    if detail is not None:
        for value in (detail.sale_time, detail.verify_time):
            month = _month(value)
            if month:
                months.add(month)
            month = _local_business_month(value)
            if month:
                months.add(month)
        for value in (detail.sale_store_id, detail.verify_store_id):
            if value:
                stores.add(str(value))
    results = state.get("results", [])
    for result in results:
        if result.original_business_month:
            months.add(str(result.original_business_month))
        for value in (result.sale_store_id, result.verify_store_id):
            if value:
                stores.add(str(value))
    for adjustment in state.get("adjustments", []):
        for value in (
            adjustment.original_business_month,
            adjustment.adjustment_posting_month,
        ):
            if value:
                months.add(str(value))
        original = next(
            (
                result
                for result in results
                if result.fee_result_id == adjustment.original_fee_result_id
            ),
            None,
        )
        if original is not None:
            store_id = (
                original.sale_store_id
                if adjustment.fee_direction == PROMOTION_FEE
                else original.verify_store_id
            )
            if store_id:
                stores.add(str(store_id))


def _is_invalid_or_closed_coupon(
    coupon: RawDouyinOrderCoupon, order: RawDouyinOrder | None
) -> bool:
    status = _normalized(coupon.coupon_status_normalized or coupon.coupon_status)
    return status in {
        "invalid",
        "closed",
        "cancelled",
        "canceled",
        "void",
        "unavailable",
    } or (order is not None and _dual_order_status(order) == "closed")


def _local_coupon_settlement_locked(
    session: Session, state: dict[str, Any]
) -> bool:
    results = {
        result.fee_result_id: result for result in state.get("results", [])
    }
    for current in state.get("current", []):
        result = results.get(current.fee_result_id)
        if result is None:
            continue
        store_id = (
            result.sale_store_id
            if current.fee_direction == PROMOTION_FEE
            else result.verify_store_id
        )
        if store_id and _is_fee_result_locked(
            session,
            store_id=store_id,
            month=result.original_business_month,
            current_fee_result_id=current.fee_result_id,
        ):
            return True
    detail = state.get("detail")
    if detail is not None:
        for store_id, value in (
            (detail.sale_store_id, detail.sale_time),
            (detail.verify_store_id, detail.verify_time),
        ):
            month = _local_business_month(value)
            if store_id and month and _is_fee_result_locked(
                session, store_id=str(store_id), month=month
            ):
                return True
    return False



def run_settlement_job(session: Session, *, job_id: str, source_run_id: str) -> SettlementStats:
    from src.dy_data.settlement_schedule import monthly_settlement_enabled

    if monthly_settlement_enabled():
        raise RuntimeError("unscoped settlement rebuild is disabled in monthly mode")
    start_job_run(session, job_id, "settlement_rebuild", metadata_json={"source_run_id": source_run_id})
    try:
        stats = rebuild_settlement(session, source_run_id=source_run_id)
    except Exception as exc:
        finish_job_run(session, job_id, status="failed", failed_count=1, error_message=str(exc))
        raise
    finish_job_run(session, job_id, status="success", success_count=stats.detail_count)
    queue_settlement_publication_job(
        session,
        source_run_id=source_run_id,
        trigger_id=job_id,
        trigger_source="settlement_job_completed",
    )
    return stats


def queue_settlement_publication_job(
    session: Session,
    *,
    source_run_id: str,
    trigger_id: str,
    trigger_source: str,
) -> None:
    """Queue durable billing publication after successful fee materialization."""
    publication_job_id = f"settlement-publication-after-{trigger_id}"
    existing = session.get(JobRun, publication_job_id)
    if existing is not None:
        return
    queue_job_run(
        session,
        publication_job_id,
        "settlement_rebuild",
        metadata_json={
            "source_run_id": source_run_id,
            "trigger_source": trigger_source,
        },
    )


def rebuild_settlement(
    session: Session,
    *,
    source_run_id: str,
    progress_callback: Callable[[str, int, int | None], None] | None = None,
    detail_only: bool = False,
) -> SettlementStats:
    def report(stage: str, current: int = 0, total: int | None = None) -> None:
        if progress_callback is not None:
            progress_callback(stage, current, total)

    if detail_only:
        report("refresh_shared_order_details")
        session.execute(delete(SettlementOrderDetail).where(~select(RawDouyinOrderCoupon.coupon_id)
            .where(RawDouyinOrderCoupon.coupon_id == SettlementOrderDetail.coupon_id).exists()))
        coupons = session.scalars(select(RawDouyinOrderCoupon).order_by(RawDouyinOrderCoupon.coupon_id))
        for coupon in coupons:
            detail = session.get(SettlementOrderDetail, coupon.coupon_id)
            _materialize_coupon(session, coupon, source_run_id=source_run_id,
                                calculate_commission=False, previous_detail=detail)
        session.flush()
        return SettlementStats(
            detail_count=_model_count(session, SettlementOrderDetail),
            issue_count=session.scalar(select(func.count()).select_from(DataQualityIssue)
                                       .where(DataQualityIssue.source_run_id == source_run_id)) or 0,
            ranking_count=_model_count(session, AggStoreRanking),
            monthly_count=_model_count(session, AggStoreMonthlySettlement),
        )

    report("clear_legacy_projection")
    session.execute(delete(SettlementOrderDetail))
    session.execute(delete(AggStoreRanking))
    session.execute(delete(AggStoreMonthlySettlement))
    session.execute(delete(DataQualityIssue))
    session.flush()

    report("load_coupons")
    coupons = session.scalars(
        select(RawDouyinOrderCoupon).order_by(RawDouyinOrderCoupon.coupon_id)
    ).all()
    coupon_count = len(coupons)
    report("materialize_coupons", 0, coupon_count)
    for index, coupon in enumerate(coupons, start=1):
        _materialize_coupon(session, coupon, source_run_id=source_run_id)
        if (
            index % SETTLEMENT_REBUILD_PROGRESS_INTERVAL == 0
            or index == coupon_count
        ):
            report("materialize_coupons", index, coupon_count)
    session.flush()

    report("load_settlement_details", coupon_count, coupon_count)
    details = session.scalars(select(SettlementOrderDetail)).all()
    report("rebuild_store_ranking", coupon_count, coupon_count)
    ranking_count = _rebuild_store_ranking(
        session, details, source_run_id=source_run_id
    )
    report("rebuild_monthly_settlement", coupon_count, coupon_count)
    monthly_count = _rebuild_monthly_settlement(
        session, details, source_run_id=source_run_id
    )
    report("rebuild_dual_fee_results", 0, coupon_count)
    rebuild_dual_fee_results(
        session,
        calculation_run_id=source_run_id,
        progress_callback=progress_callback,
    )
    report("rebuild_dual_fee_projections", 0, None)
    rebuild_dual_fee_projections(
        session,
        projection_run_id=source_run_id,
        progress_callback=progress_callback,
    )
    ranking_count = _model_count(session, AggStoreRanking)
    monthly_count = _model_count(session, AggStoreMonthlySettlement)
    issue_count = session.scalar(
        select(func.count()).select_from(DataQualityIssue).where(DataQualityIssue.source_run_id == source_run_id)
    )
    if issue_count is None:
        issue_count = 0
    report("legacy_projection_ready", coupon_count, coupon_count)
    return SettlementStats(
        detail_count=len(details),
        issue_count=issue_count,
        ranking_count=ranking_count,
        monthly_count=monthly_count,
    )


def _materialize_coupon(
    session: Session, coupon: RawDouyinOrderCoupon, *, source_run_id: str,
    calculate_commission: bool = True, previous_detail: SettlementOrderDetail | None = None,
) -> None:
    order = _raw_order_for_coupon(session, coupon)
    if order is None:
        if previous_detail is not None and previous_detail in session:
            session.delete(previous_detail)
        _record_issue(
            session,
            issue_type="raw_order_internal_reference_mismatch",
            message="券的内部订单引用不存在，或与平台订单 ID 不一致。",
            order_id=coupon.order_id,
            coupon_id=coupon.coupon_id,
            source_run_id=source_run_id,
            severity="error",
            raw_context={
                "raw_order_id": coupon.raw_order_id,
                "referenced_order_id": _referenced_order_business_id(session, coupon),
            },
        )
        return

    verify = _select_valid_verify_record(session, coupon.coupon_id)
    owner_account = _match_owner(session, order, coupon, source_run_id=source_run_id)
    sale_store = session.get(DimStore, owner_account.store_id) if owner_account and owner_account.store_id else None
    if owner_account and owner_account.store_id and sale_store is None:
        _record_issue(
            session,
            issue_type="unmatched_owner",
            message="Owner matched an account without a valid store.",
            order_id=order.order_id,
            coupon_id=coupon.coupon_id,
            source_run_id=source_run_id,
            raw_context={"owner_account_id": owner_account.account_id, "store_id": owner_account.store_id},
        )

    sku_id = _first_text(order.sku_id, verify.sku_id if verify else None)
    sku_rule = (
        session.scalar(
            select(DimSkuProductRule).where(DimSkuProductRule.sku_id == sku_id)
        )
        if sku_id
        else None
    )
    if sku_rule is None:
        _record_issue(
            session,
            issue_type="unmatched_sku",
            message="No SKU product rule matched the order or verify record.",
            order_id=order.order_id,
            coupon_id=coupon.coupon_id,
            source_run_id=source_run_id,
            raw_context={
                "sku_id": sku_id,
                "order_sku_id": order.sku_id,
                "verify_sku_id": verify.sku_id if verify else None,
            },
        )

    verify_store = None
    poi_mapping = None
    if verify is not None:
        poi_mapping = _find_poi_mapping(session, verify.poi_id)
        if poi_mapping is None:
            _record_issue(
                session,
                issue_type="unmatched_poi",
                message="Verified coupon has no POI to store mapping.",
                order_id=order.order_id,
                coupon_id=coupon.coupon_id,
                source_run_id=source_run_id,
                raw_context={"poi_id": verify.poi_id, "verify_id": verify.verify_id},
            )
        else:
            verify_store = session.get(DimStore, poi_mapping.store_id)

    relation_type = _relation_type(sale_store, verify_store, verify is not None)
    refund_excluded = _is_refund_excluded(order, coupon)
    paid_amount_cent = _paid_amount_cent(order, verify)
    if calculate_commission:
        # DYDATA-97: commission uses a separate receipt basis. The paid amount above
        # stays a verbatim fact on the detail and is never the fee basis.
        receipt_amount_cent = _direction_source_amount(session, order, coupon, verify)
        configured_commission_rate = (
            Decimal(sku_rule.commission_rate) if sku_rule else Decimal("0")
        )
        is_service_product = bool(sku_rule.is_service_product) if sku_rule else False
        forced_non_commission = _is_non_commission_owner_account(
            session, order.owner_account_name
        )
        commission_eligible = (
            relation_type == "cross_store"
            and not refund_excluded
            and not forced_non_commission
            and is_service_product
            and sku_rule is not None
            and sale_store is not None
            and verify_store is not None
        )
        is_commissionable = commission_eligible and receipt_amount_cent is not None
        if commission_eligible and receipt_amount_cent is None:
            # DYDATA-97: never fall back to paid for the legacy commission chain.
            # Record the unprovable receipt as a data-quality fact instead of
            # silently turning commission off.
            _record_issue(
                session,
                issue_type="legacy_missing_receipt_amount",
                message="订单/券缺少可证明的实收金额，legacy 佣金按 0 处理；实付不作为基数。",
                order_id=order.order_id,
                coupon_id=coupon.coupon_id,
                source_run_id=source_run_id,
                severity="error",
                raw_context={"basis": "receipt_amount", "coupon_id": coupon.coupon_id},
            )
        commission_rate = (
            configured_commission_rate if is_commissionable else Decimal("0")
        )
        commission_cent = (
            _commission_cent(receipt_amount_cent, commission_rate)
            if is_commissionable and receipt_amount_cent is not None
            else 0
        )
        receivable_commission_cent = commission_cent
        payable_commission_cent = commission_cent
    elif previous_detail is not None:
        is_commissionable = previous_detail.is_commissionable
        commission_rate = previous_detail.commission_rate
        receivable_commission_cent = previous_detail.receivable_commission_cent
        payable_commission_cent = previous_detail.payable_commission_cent
    else:
        is_commissionable = False
        commission_rate = Decimal(0)
        receivable_commission_cent = 0
        payable_commission_cent = 0

    detail = SettlementOrderDetail(
        coupon_id=coupon.coupon_id,
        order_id=order.order_id,
        verify_id=verify.verify_id if verify else None,
        sku_id=sku_id,
        owner_account_id=order.owner_account_id,
        owner_account_name=order.owner_account_name,
        product_type=sku_rule.product_type if sku_rule else "unknown",
        sale_store_id=sale_store.store_id if sale_store else None,
        sale_store_name=sale_store.store_name if sale_store else None,
        sale_time=order.pay_time or order.create_order_time,
        is_verified=verify is not None,
        verify_store_id=verify_store.store_id if verify_store else None,
        verify_store_name=(
            verify_store.store_name
            if verify_store
            else (verify.verify_store_name_raw if verify else None)
        ),
        verify_time=verify.verify_time if verify else None,
        relation_type=relation_type,
        is_commissionable=is_commissionable,
        is_refund_excluded=refund_excluded,
        paid_amount_cent=paid_amount_cent,
        commission_rate=commission_rate,
        receivable_commission_cent=receivable_commission_cent,
        payable_commission_cent=payable_commission_cent,
        source_run_id=source_run_id,
    )
    session.merge(detail)


def rebuild_dual_fee_results(
    session: Session,
    *,
    calculation_run_id: str,
    force_recalculate: bool = False,
    coupon_ids: Iterable[str] | None = None,
    progress_callback: Callable[[str, int, int | None], None] | None = None,
    accounting_month: str | None = None,
) -> DualFeeStats:
    """Materialize immutable promotion/management results and later adjustments.

    Expected data-quality failures are isolated per coupon and direction. Existing
    current results are left untouched during an ordinary repeat run; an explicit
    recalculation creates a new version and switches only an unlocked pointer.
    """
    from apps.worker.monthly_personal_exclusions import (
        DRIFT_ISSUE_TYPE, PersonalCouponExclusionError, load_reviewed_coupon_exclusions,
        validate_personal_coupon_exclusion,
    )

    bounded_coupon_ids: tuple[str, ...] | None = None
    if coupon_ids is not None:
        bounded_coupon_ids = tuple(sorted({str(value) for value in coupon_ids}))
        if not bounded_coupon_ids:
            return DualFeeStats(result_count=0, adjustment_count=0, blocked_count=0)
    if bounded_coupon_ids is None:
        before_results = _model_count(session, SettlementFeeResult)
        before_adjustments = _model_count(session, SettlementFeeAdjustment)
    else:
        before_results = _scoped_model_count(
            session, SettlementFeeResult, bounded_coupon_ids
        )
        before_adjustments = _scoped_model_count(
            session, SettlementFeeAdjustment, bounded_coupon_ids
        )
    blocked_count = 0
    coupon_query = select(RawDouyinOrderCoupon).order_by(RawDouyinOrderCoupon.coupon_id)
    if bounded_coupon_ids is not None:
        coupon_query = coupon_query.where(
            RawDouyinOrderCoupon.coupon_id.in_(bounded_coupon_ids)
        )
    coupons = list(session.scalars(coupon_query))
    frozen_directions = defaultdict(set)
    reviewed_exclusions = {}
    if accounting_month is not None:
        session.info.pop("monthly_moved_verification_history", None)
        reviewed_exclusions = load_reviewed_coupon_exclusions(session, accounting_month)
        for coupon_id, fee_direction in session.execute(select(
            SettlementStatementEntry.coupon_id, SettlementStatementEntry.fee_direction,
        ).join(SettlementStatement, SettlementStatement.statement_id == SettlementStatementEntry.statement_id)
          .where(SettlementStatement.statement_month == accounting_month,
                 SettlementStatement.is_current.is_(True),
                 SettlementStatement.monthly_close_input_sha256.is_not(None),
                 SettlementStatementEntry.source_type == 1)):
            frozen_directions[coupon_id].add(fee_direction)
    coupon_count = len(coupons)
    if progress_callback is not None:
        progress_callback("rebuild_dual_fee_results", 0, coupon_count)
    for index, coupon in enumerate(coupons, start=1):
        if progress_callback is not None and (
            index % SETTLEMENT_REBUILD_PROGRESS_INTERVAL == 0
            or index == coupon_count
        ):
            progress_callback("rebuild_dual_fee_results", index, coupon_count)
        # The coupon row is the stable serialization key for both fee directions.
        # PostgreSQL therefore cannot race on max(version)+1/current-pointer updates.
        locked_coupon = session.scalar(
            select(RawDouyinOrderCoupon)
            .where(RawDouyinOrderCoupon.coupon_id == coupon.coupon_id)
            .with_for_update()
        )
        if locked_coupon is not None:
            coupon = locked_coupon
        directions = tuple(direction for direction in (PROMOTION_FEE, MANAGEMENT_FEE)
                           if direction not in frozen_directions[coupon.coupon_id])
        order = _raw_order_for_coupon(session, coupon)
        if order is None:
            blocked_count += _block_dual_fee(
                session,
                calculation_run_id,
                coupon,
                None,
                "raw_order_internal_reference_mismatch",
                "券的内部订单引用不存在，或与平台订单 ID 不一致。",
                directions=directions,
                context={
                    "raw_order_id": coupon.raw_order_id,
                    "referenced_order_id": _referenced_order_business_id(
                        session, coupon
                    ),
                },
            )
            continue
        monthly_verify = None
        if accounting_month is not None:
            verify, unproven_verify = _monthly_verify_for_close(session, coupon.coupon_id, accounting_month)
            approval = reviewed_exclusions.get(coupon.coupon_id)
            observation = verify or unproven_verify
            if (approval is not None and observation is not None
                    and _business_month(observation.verify_time) == accounting_month):
                context = {"business_month": accounting_month, "approval_id": approval.audit_id,
                           "verify_id": observation.verify_id}
                try:
                    still_excluded = validate_personal_coupon_exclusion(
                        session, approval, coupon=coupon, order=order,
                        verify=verify, business_month=accounting_month,
                    )
                except PersonalCouponExclusionError as exc:
                    blocked_count += _block_dual_fee(
                        session, calculation_run_id, coupon, order, DRIFT_ISSUE_TYPE,
                        "排除依据或财务记录已变化，待重新审核。",
                        directions=directions, context={**context, "reason_code": str(exc)},
                    )
                    continue
                if still_excluded:
                    blocked_count += _block_dual_fee(
                        session, calculation_run_id, coupon, order, approval.issue_type, approval.description,
                        directions=directions, context=context,
                    )
                    continue
            if observation is not None and _unbooked_same_month_cancellation(session, observation, accounting_month):
                _record_unbooked_cancellation(session, calculation_run_id, coupon, observation, directions)
                continue
            if unproven_verify is not None and _business_month(unproven_verify.verify_time) == accounting_month:
                blocked_count += _block_dual_fee(
                    session, calculation_run_id, coupon, order, "dual_fee_cancelled_verify_basis_unproven",
                    "撤销核销记录缺少原核销状态或撤销时间的权威证据，暂不冻结该门店金额。",
                    directions=(PROMOTION_FEE, MANAGEMENT_FEE),
                    context={"verify_id": unproven_verify.verify_id, "verify_poi_id": unproven_verify.poi_id},
                )
                continue
            if verify is None or _business_month(verify.verify_time) != accounting_month:
                # A prior coupon included for an event must not be repriced.
                blocked_count += _materialize_refund_adjustments(
                    session, coupon=coupon, calculation_run_id=calculation_run_id,
                    accounting_month=accounting_month,
                )
                blocked_count += _materialize_verify_cancellation_adjustment(
                    session, coupon=coupon, calculation_run_id=calculation_run_id, accounting_month=accounting_month,
                )
                continue
            monthly_verify = verify
            review = session.info.get("laike_month_review")
            if review is not None and not review.register(coupon, order, verify):
                continue
        order_status = _dual_order_status(order)
        if order_status == "closed":
            manual_directions = []
            for direction in directions:
                current = _current_fee_result(session, coupon.coupon_id, direction)
                if current is not None:
                    if _has_historical_fee_correction(session, current.fee_result_id) or (
                        current.reverification_anchor_id is not None
                        and _has_historical_fee_correction(session, current.reverification_anchor_id)
                    ):
                        manual_directions.append(direction)
                    _retire_unqualified_fee_result(session, current)
            if manual_directions:
                # An approved manual basis cannot be retired on a raw status
                # alone, but exact successful events must still reverse it.
                blocked_count += _materialize_refund_adjustments(
                    session, coupon=coupon, calculation_run_id=calculation_run_id,
                    directions=tuple(manual_directions), accounting_month=accounting_month,
                )
                for direction in manual_directions:
                    blocked_count += _materialize_direction_verify_cancellation(
                        session, coupon=coupon, calculation_run_id=calculation_run_id,
                        direction=direction, accounting_month=accounting_month,
                    )
            continue
        if order_status == "unknown":
            blocked_count += _block_dual_fee(
                session,
                calculation_run_id,
                coupon,
                order,
                "dual_fee_unknown_order_status",
                "订单状态无法标准化，双费用方向均已阻断。",
                directions=directions,
            )
            continue

        for direction in directions:
            current = _current_fee_result(session, coupon.coupon_id, direction)
            run_result = _calculation_run_result(
                session, coupon.coupon_id, direction, calculation_run_id
            )
            if run_result is not None:
                if current is None and run_result.result_status == ACTIVE_FEE_RESULT:
                    _reattach_active_calculation_result(session, run_result)
                continue
            blocked_count += int(
                not _materialize_dual_fee_direction(
                    session,
                    order=order,
                    coupon=coupon,
                    direction=direction,
                    calculation_run_id=calculation_run_id,
                    current=current,
                    force_recalculate=force_recalculate,
                    accounting_month=accounting_month,
                    monthly_verify=monthly_verify,
                )
            )

        blocked_count += _materialize_refund_adjustments(
            session,
            coupon=coupon,
            calculation_run_id=calculation_run_id,
            accounting_month=accounting_month,
        )
        blocked_count += _materialize_verify_cancellation_adjustment(
            session,
            coupon=coupon,
            calculation_run_id=calculation_run_id,
            accounting_month=accounting_month,
        )
    session.flush()
    if bounded_coupon_ids is None:
        result_count = _model_count(session, SettlementFeeResult) - before_results
        adjustment_count = _model_count(session, SettlementFeeAdjustment) - before_adjustments
    else:
        result_count = (
            _scoped_model_count(session, SettlementFeeResult, bounded_coupon_ids)
            - before_results
        )
        adjustment_count = (
            _scoped_model_count(session, SettlementFeeAdjustment, bounded_coupon_ids)
            - before_adjustments
        )
    return DualFeeStats(
        result_count=result_count,
        adjustment_count=adjustment_count,
        blocked_count=blocked_count,
    )


def _excluded_craftsman_role(order: RawDouyinOrder) -> bool:
    from apps.worker.sale_identity import uses_reviewed_craftsman_identity

    return uses_reviewed_craftsman_identity(order) or (order.sale_role or "").strip() == "职人"


def _materialize_dual_fee_direction(
    session: Session,
    *,
    order: RawDouyinOrder,
    coupon: RawDouyinOrderCoupon,
    direction: int,
    calculation_run_id: str,
    current: SettlementFeeResult | None,
    force_recalculate: bool = False,
    quote_only: bool = False,
    accounting_month: str | None = None,
    monthly_verify: RawDouyinVerifyRecord | None = None,
) -> bool | NewFeeQuote:
    # Import lazily to keep the existing worker initialization graph unchanged.
    from apps.worker.missing_fee_repair import NewFeeQuote, NewFeeQuoteError

    if quote_only:
        if session.autoflush or session.new or session.dirty or session.deleted:
            raise NewFeeQuoteError("quote requires clean session with autoflush disabled")
        fee_scope = [SettlementFeeResult.coupon_id == coupon.coupon_id]
        pointer_scope = [SettlementFeeResultCurrent.coupon_id == coupon.coupon_id]
        if accounting_month is not None:
            fee_scope.append(SettlementFeeResult.fee_direction == direction)
            pointer_scope.append(SettlementFeeResultCurrent.fee_direction == direction)
        if current is not None or session.scalar(select(SettlementFeeResult.id).where(*fee_scope).limit(1)) is not None:
            raise NewFeeQuoteError("quote requires no fee history in any month/direction/status")
        if session.scalar(select(SettlementFeeResultCurrent.coupon_id).where(
            *pointer_scope).limit(1)) is not None:
            raise NewFeeQuoteError("quote requires no current pointer")
        if direction not in (PROMOTION_FEE, MANAGEMENT_FEE):
            raise NewFeeQuoteError("invalid fee direction")

    def reject_or_block(*args: Any, **kwargs: Any) -> int:
        if quote_only:
            raise NewFeeQuoteError(str(args[4]))
        return _block_dual_fee(*args, **kwargs)

    direction_name = "promotion" if direction == PROMOTION_FEE else "management"
    if quote_only and accounting_month is not None:
        monthly_verify, unproven_verify = _monthly_verify_for_close(session, coupon.coupon_id, accounting_month)
        if unproven_verify is not None:
            raise NewFeeQuoteError("correction quote has unproven verification evidence")
        if monthly_verify is not None and _unbooked_same_month_cancellation(session, monthly_verify, accounting_month):
            raise NewFeeQuoteError("correction quote cannot use an unbooked same-month cancellation")
    verify = monthly_verify if accounting_month is not None else _select_valid_verify_record(session, coupon.coupon_id)
    verify_month = _business_month(verify.verify_time) if verify is not None and verify.verify_time is not None else None
    if verify_month is not None and verify_month >= "2026-10" and (quote_only or accounting_month is None):
        from apps.worker.monthly_personal_exclusions import (
            DRIFT_ISSUE_TYPE, PersonalCouponExclusionError, load_reviewed_coupon_exclusions,
            validate_personal_coupon_exclusion,
        )

        if quote_only:
            approvals = load_reviewed_coupon_exclusions(session, verify_month)
        else:
            cache = session.info.setdefault("reviewed_coupon_exclusions_for_legacy_fees", {})
            if verify_month not in cache:
                cache[verify_month] = load_reviewed_coupon_exclusions(session, verify_month)
            approvals = cache[verify_month]
        approval = approvals.get(coupon.coupon_id)
        if approval is not None:
            context = {"business_month": verify_month, "approval_id": approval.audit_id}
            try:
                still_excluded = validate_personal_coupon_exclusion(
                    session, approval, coupon=coupon, order=order, verify=verify, business_month=verify_month,
                )
            except PersonalCouponExclusionError as exc:
                reject_or_block(
                    session, calculation_run_id, coupon, order, DRIFT_ISSUE_TYPE,
                    "排除依据或财务记录已变化，待重新审核。",
                    directions=(direction,), context={**context, "reason_code": str(exc)},
                )
                return False
            if still_excluded:
                reject_or_block(
                    session, calculation_run_id, coupon, order, approval.issue_type, approval.description,
                    directions=(direction,), context=context,
                )
                return False

    sale_business_date = _business_date(_first_datetime(order.pay_time, order.sale_time))
    if sale_business_date is not None and sale_business_date < FORMAL_SETTLEMENT_START:
        if quote_only:
            raise NewFeeQuoteError("sale before formal settlement window")
        reject_or_block(
            session, calculation_run_id, coupon, order, SALE_BEFORE_START_ISSUE,
            "订单在正式起算日前支付，两项费用均不参与分账。",
            directions=(direction,), severity="info", context={
                "direction": direction_name,
                "reason_code": "payment_before_start",
                "sale_business_date": sale_business_date.isoformat(),
            },
        )
        return True
    if _excluded_craftsman_role(order):
        reject_or_block(
            session, calculation_run_id, coupon, order, "dual_fee_non_commission_owner",
            "原订单带货角色为职人，两项费用均不参与分账。",
            directions=(direction,), severity="info",
            context={"direction": direction_name, "reason_code": "noncommission_craftsman_role"},
        )
        return True
    raw_channel = order_sale_channel_source(order.raw_payload or {}) or _first_text(
        order.sale_channel_raw, order.sale_channel,
    )
    channel = normalize_sale_channel(raw_channel)
    if channel == "other":
        reject_or_block(
            session, calculation_run_id, coupon, order, UNKNOWN_OR_EXCLUDED_SALE_CHANNEL_ISSUE,
            "已确认成交渠道不参与分账。",
            directions=(direction,), severity="info", context={
                "direction": direction_name,
                "reason_code": "noncommission_channel",
                "sale_channel": raw_channel,
            },
        )
        return True

    product = (
        session.scalar(select(DimSkuProductRule).where(DimSkuProductRule.sku_id == order.sku_id))
        if order.sku_id else None
    )
    product_owner_account_id = _first_text(product.owner_account_id) if product is not None else None
    non_commission_owner = _is_non_commission_owner_account(session, order.owner_account_name)
    if verify_month is not None and verify_month >= "2026-10":
        if non_commission_owner:
            reject_or_block(
                session, calculation_run_id, coupon, order, "dual_fee_non_commission_owner",
                "订单归属账号配置为不参与分佣，费用方向已阻断。",
                directions=(direction,), context={
                    "direction": direction_name, "order_owner_account_id": order.owner_account_id,
                    "order_owner_account_name": order.owner_account_name,
                },
            )
            return False
        explicit_scope = (resolve_settlement_scope_rule(
            session, business_month=verify_month,
            owner_account_id=product_owner_account_id, channel=channel,
        ) if product_owner_account_id else None)
        if explicit_scope is not None and not explicit_scope.is_active:
            reject_or_block(
                session, calculation_run_id, coupon, order, "dual_fee_missing_scope_rule",
                "该归属账号与渠道的结算范围已从生效月份起停用，费用方向已阻断。",
                directions=(direction,), context={
                    "direction": direction_name, "business_month": verify_month,
                    "scope_state": "disabled", "owner_account_id": product_owner_account_id,
                    "sale_channel": channel,
                },
            )
            return False
    business_date = _business_date(verify.verify_time if verify is not None else None)
    fee_rule = None
    if (
        order.sku_id and order.sku_id.strip() and verify is not None
        and business_date is not None and business_date >= FORMAL_SETTLEMENT_START
    ):
        fee_rule = _match_fee_rule(session, order.sku_id, business_date)
        verify_sku_id = verify.sku_id
        # A different, eligible redemption SKU makes the exclusion uncertain.
        if fee_rule is None and (
            not verify_sku_id or verify_sku_id == order.sku_id
            or _match_fee_rule(session, verify_sku_id, business_date) is None
        ):
            reject_or_block(
                session, calculation_run_id, coupon, order, MISSING_SKU_FEE_RULE_ISSUE,
                "该 SKU 在有效核销日无启用且生效的费率，券不参与分账。",
                directions=(direction,),
                severity="info",
                context={
                    "direction": direction_name,
                    "reason_code": SKU_HAS_NO_EFFECTIVE_FEE_RULE,
                    "sku_id": order.sku_id,
                    "verify_id": verify.verify_id,
                    "verify_sku_id": verify_sku_id,
                    "rule_match_date": business_date.isoformat(),
                },
            )
            return True

    # A proven platform delisting preserves eligibility under the historical
    # fee rule. The remaining identity, scope and receipt checks still apply.
    if product is None or not (
        product.is_active_product
        or (
            product.product_status_normalized == "INACTIVE"
            and product.sync_status == "SUCCESS"
        )
    ):
        reject_or_block(
            session,
            calculation_run_id,
            coupon,
            order,
            "dual_fee_inactive_or_unknown_sku",
            "SKU 不存在或不是有效商品，费用方向已阻断。",
            directions=(direction,),
            context={"direction": direction_name, "sku_id": order.sku_id},
        )
        return False

    if not product_owner_account_id:
        reject_or_block(
            session,
            calculation_run_id,
            coupon,
            order,
            "dual_fee_unstable_owner_account",
            "商品主数据缺少稳定归属账号 ID，费用方向已阻断。",
            directions=(direction,),
            context={
                "direction": direction_name,
                "product_owner_account_id": product.owner_account_id,
            },
        )
        return False

    if non_commission_owner:
        reject_or_block(
            session,
            calculation_run_id,
            coupon,
            order,
            "dual_fee_non_commission_owner",
            "订单归属账号配置为不参与分佣，费用方向已阻断。",
            directions=(direction,),
            context={
                "direction": direction_name,
                "order_owner_account_id": order.owner_account_id,
                "order_owner_account_name": order.owner_account_name,
            },
        )
        return False

    sale_owner_account_id = _first_text(order.owner_account_id)
    try:
        # An existing exact historical approval still fences its coupon when a
        # later verification moves into the name-based monthly policy. New
        # October orders without a decision continue to the frozen-name path.
        attribution_decision = resolve_historical_sale_attribution(
            session, order=order, coupon=coupon, verify=verify, current_result=current,
        )
    except HistoricalAttributionError:
        reject_or_block(
            session, calculation_run_id, coupon, order,
            "historical_sale_attribution_source_drift",
            "历史销售归属裁决的精确来源已变化，费用方向已阻断。",
            directions=(direction,), context={"direction": direction_name},
        )
        return False
    sale_diagnostic = None
    qualification_version_id = None
    frozen_sale = None
    sale_account_match_json = None
    if quote_only and accounting_month is not None and verify_month != accounting_month:
        raise NewFeeQuoteError("correction quote does not match reviewed verification month")
    if quote_only and accounting_month is None and verify_month is not None and verify_month >= "2026-10":
        raise NewFeeQuoteError("quote does not freeze October-or-later account qualification")
    if verify_month is not None and verify_month >= "2026-10":
        from apps.worker.account_qualification import (
            frozen_version, qualification_version, qualified_sale_match,
            AccountQualificationError, SELLER_ABSENT_FROM_FROZEN_MONTH,
            digest as qualification_digest,
        )
        try:
            qualification = frozen_version(session, verify_month) if quote_only else qualification_version(
                session, month=verify_month,
                pinned_version_id=(current.account_qualification_version_id
                                   if current is not None and current.original_business_month == verify_month else None),
            )
            qualification_version_id = qualification.version_id
            review = session.info.get("laike_month_review") if accounting_month and not quote_only else None
            frozen_sale = qualified_sale_match(
                session, version=qualification,
                order=review.order_for_identity(coupon, order) if review else order,
                pinned_context=(current.sale_account_match_json if current is not None else None),
            )
            sale_account_match_json = frozen_sale.as_context()
            if review:
                review.check_identity(session, qualification, coupon, order, frozen_sale)
                sale_account_match_json["laike"] = review.evidence(coupon.coupon_id)
        except AccountQualificationError as exc:
            reason_code = str(exc)
            seller_outside_roster = reason_code == SELLER_ABSENT_FROM_FROZEN_MONTH and exc.verified_seller is not None
            message = ("账期账号缺少可核验的身份关联。"
                       if reason_code == "qualification_identity_unresolved" else
                       "账期账号身份来源存在冲突。" if reason_code in {
                           "qualification_identity_ambiguous", "qualification_identity_source_conflict"} else
                       "账期月末账号资格未就绪或不合格。")
            seller_context = {}
            if seller_outside_roster:
                seller = exc.verified_seller
                message = "已核实的销售抖音号未出现在核销月冻结名单，该券不参与分账。"
                seller_context = {
                    "qualification_version_id": qualification_version_id,
                    "seller_source_field": seller.source_field,
                    "seller_source_sha256": qualification_digest((seller.douyin_id, seller.source_field, seller.source_ids)),
                }
            reject_or_block(
                session, calculation_run_id, coupon, order,
                "dual_fee_monthend_account_qualification", message,
                severity="info" if seller_outside_roster else "error",
                directions=(direction,), context={
                    "business_month": verify_month, "reason_code": reason_code,
                    "candidate_store_ids": (sorted(exc.candidate_store_ids)
                                            if exc.candidate_store_ids is not None else None),
                    **seller_context,
                },
            )
            return seller_outside_roster
    if frozen_sale is not None:
        sale_account = OwnerAccountMatch(
            account_id=frozen_sale.account_id, store_id=frozen_sale.store_id,
            match_source="frozen_monthend_sales_id" if frozen_sale.verified_seller else "frozen_monthend_sales_name",
        )
        attribution_decision = None
    elif attribution_decision is not None:
        sale_account = OwnerAccountMatch(
            account_id=attribution_decision.source_account_id,
            store_id=attribution_decision.store_id,
            match_source="historical_sale_attribution",
        )
    else:
        sale_diagnostic = _diagnose_dual_fee_sale_account(session, order)
        sale_account = (_exact_monthly_sale_match(session, order, sale_diagnostic)
                        if accounting_month is not None else sale_diagnostic.match)
    if sale_account is None:
        reject_or_block(
            session,
            calculation_run_id,
            coupon,
            order,
            "dual_fee_missing_sale_store",
            "订单归属账号未唯一映射到有效销售门店，费用方向已阻断。",
            directions=(direction,),
            context={
                "direction": direction_name,
                "sale_owner_account_id": sale_owner_account_id,
                "sale_owner_account_name": order.owner_account_name,
                "sale_attribution_diagnostic": (
                    sale_diagnostic.as_context() if sale_diagnostic else None
                ),
            },
        )
        return False

    if channel not in COMMISSION_SALE_CHANNELS:
        reject_or_block(
            session,
            calculation_run_id,
            coupon,
            order,
            UNKNOWN_OR_EXCLUDED_SALE_CHANNEL_ISSUE,
            "销售渠道不是已确认的直播或短视频，费用方向已阻断。",
            directions=(direction,),
            context={"direction": direction_name, "sale_channel": channel},
        )
        return False

    if sale_business_date is None:
        reject_or_block(
            session,
            calculation_run_id,
            coupon,
            order,
            "dual_fee_missing_business_time",
            "订单缺少销售业务时间，费用方向已阻断。",
            directions=(direction,),
            context={"direction": direction_name},
        )
        return False
    if verify is None or verify.verify_time is None:
        if current is not None:
            cancelled = _matching_verify_cancellation(session, current)
            # A dated cancellation keeps the original and adds an event-month
            # reversal. Invalid/missing evidence must not leave an unlocked
            # historical false positive in the current published population.
            if cancelled is None:
                _retire_unqualified_fee_result(session, current)
        reject_or_block(
            session,
            calculation_run_id,
            coupon,
            order,
            "dual_fee_missing_valid_verify",
            "费用计入必须有有效核销记录，费用方向已阻断。",
            directions=(direction,),
            context={"direction": direction_name},
        )
        return False
    verify_store_id: str | None = None
    # Both fees accrue on the qualifying redemption; responsibility remains directional.
    business_time = verify.verify_time
    if direction == PROMOTION_FEE:
        responsible_store_id = sale_account.store_id
    else:
        poi_mapping = _find_poi_mapping(session, verify.poi_id)
        if poi_mapping is None or session.get(DimStore, poi_mapping.store_id) is None:
            reject_or_block(
                session,
                calculation_run_id,
                coupon,
                order,
                "dual_fee_missing_verify_store",
                "管理服务费核销 POI 未映射到有效门店，费用方向已阻断。",
                directions=(direction,),
                context={"direction": direction_name, "verify_id": verify.verify_id},
            )
            return False
        verify_store_id = poi_mapping.store_id
        responsible_store_id = verify_store_id

    if business_date is None or business_date < FORMAL_SETTLEMENT_START:
        if business_date is None:
            reject_or_block(
                session,
                calculation_run_id,
                coupon,
                order,
                "dual_fee_missing_business_time",
                "费用方向缺少业务时间，已阻断。",
                directions=(direction,),
                context={"direction": direction_name},
            )
            return False
        if quote_only:
            raise NewFeeQuoteError("verification before formal settlement window")
        return True
    business_month = business_date.strftime("%Y-%m")


    scope_rule = resolve_settlement_scope_rule(
        session,
        business_month=business_month,
        owner_account_id=product_owner_account_id,
        channel=channel,
    )
    if scope_rule is None or not scope_rule.is_active:
        scope_state = "disabled" if scope_rule is not None else "unconfigured"
        reject_or_block(
            session,
            calculation_run_id,
            coupon,
            order,
            "dual_fee_missing_scope_rule",
            "该归属账号与渠道的结算范围已从生效月份起停用，费用方向已阻断。"
            if scope_rule is not None else
            "该业务月份之前未配置归属账号与渠道的结算范围，费用方向已阻断。",
            directions=(direction,),
            context={
                "direction": direction_name, "business_month": business_month,
                "scope_state": scope_state, "owner_account_id": product_owner_account_id,
                "sale_channel": channel,
                "scope_rule_version": scope_rule.scope_rule_version if scope_rule else None,
            },
        )
        return False

    if fee_rule is None:
        reject_or_block(
            session,
            calculation_run_id,
            coupon,
            order,
            MISSING_SKU_FEE_RULE_ISSUE,
            "业务日未命中有效 SKU 双费率版本，费用方向已阻断。",
            directions=(direction,),
            context={"direction": direction_name, "rule_match_date": str(business_date)},
        )
        return False

    source_amount = _direction_source_amount(session, order, coupon, verify)
    if accounting_month and not quote_only and (review := session.info.get("laike_month_review")):
        receipt = review.matched[coupon.coupon_id].receipt
        source_amount = receipt if receipt == source_amount else None
    if source_amount is None:
        reject_or_block(
            session,
            calculation_run_id,
            coupon,
            order,
            "dual_fee_missing_coupon_amount",
            "订单/券缺少可证明的实收金额，禁止回退实付或重复使用整单金额。",
            directions=(direction,),
            context={"direction": direction_name},
        )
        return False
    if current is None and accounting_month is not None:
        refund_events = [
            event for event in _resolved_refund_events(session, coupon=coupon)
            if ledger_refund_matches_verify(event, verify.verify_id, verify.verify_time)
        ]
        verified_total = _verified_refund_total(refund_events, source_amount)
        full_refund_flag = _dual_order_status(order) == "refunded" or _normalized(
            coupon.coupon_status_normalized or coupon.coupon_status
        ) == "refunded"
        if _coupon_refunded_amount(coupon) > verified_total or (full_refund_flag and not refund_events):
            reject_or_block(
                session, calculation_run_id, coupon, order,
                "dual_fee_refund_event_evidence_missing",
                "退款汇总缺少券级发生时间或金额依据，不能冻结当期金额。",
                directions=(direction,), context={"direction": direction_name},
            )
            return False
        # Refunds from this month onward are distinct adjustments. A future
        # event already seen at calculation time must never reduce this basis.
        refunded_amount = _verified_refund_total(
            (event for event in refund_events if _business_month(event.occurred_at) < business_month),
            source_amount,
        )
    elif current is None:
        event_refunded_amount = 0
        for refund_event in _resolved_refund_events(session, coupon=coupon):
            if not ledger_refund_matches_verify(refund_event, verify.verify_id, verify.verify_time):
                continue
            if refund_event.refund_type == 2:
                event_refunded_amount = source_amount
                break
            event_refunded_amount = min(
                source_amount,
                event_refunded_amount + refund_event.refund_amount_cent,
            )
        refunded_amount = min(
            source_amount,
            max(_coupon_refunded_amount(coupon), event_refunded_amount),
        )
        if _dual_order_status(order) == "refunded" or _normalized(
            coupon.coupon_status_normalized or coupon.coupon_status
        ) == "refunded":
            refunded_amount = source_amount
    else:
        # Recalculation changes rules/version, never the historical refund cutoff.
        # Events observed after the prior result remain event-month adjustments.
        refunded_amount = min(source_amount, current.refunded_amount_cent)
    fee_base = max(source_amount - refunded_amount, 0)
    fee_rate = Decimal(
        fee_rule.promotion_service_fee_rate
        if direction == PROMOTION_FEE
        else fee_rule.management_service_fee_rate
    )
    fee_amount = _commission_cent(fee_base, fee_rate)

    input_fingerprint = _fee_result_input_fingerprint(
        coupon_id=coupon.coupon_id,
        order_id=order.order_id,
        fee_direction=direction,
        original_business_month=business_month,
        rule_match_date=business_date,
        sale_store_id=sale_account.store_id,
        verify_store_id=verify_store_id,
        sku_id=product.sku_id,
        product_scope=product.product_scope,
        product_type=product.product_type,
        sale_channel_normalized=channel,
        source_amount_cent=source_amount,
        refunded_amount_cent=refunded_amount,
        fee_base_cent=fee_base,
        fee_rate=fee_rate,
        fee_amount_cent=fee_amount,
        rule_version=fee_rule.rule_version,
        scope_rule_version=scope_rule.scope_rule_version,
        result_status=ACTIVE_FEE_RESULT,
        qualifying_verify_id=verify.verify_id,
        qualifying_verify_time=verify.verify_time,
        sale_attribution_decision_id=attribution_decision.decision_id if attribution_decision else None,
        sale_attribution_evidence_sha256=attribution_decision.evidence_sha256 if attribution_decision else None,
        account_qualification_version_id=qualification_version_id,
        sale_account_match_json=sale_account_match_json,
    )
    if (
        current is not None
        and current.input_fingerprint == input_fingerprint
        and not force_recalculate
    ):
        return True

    if quote_only:
        qualifying_mapping = _find_poi_mapping(session, verify.poi_id)
        qualifying_store = session.get(DimStore, qualifying_mapping.store_id) if qualifying_mapping else None
        if qualifying_store is None:
            raise NewFeeQuoteError("qualifying verification store snapshot unavailable")
        return NewFeeQuote(
            coupon_id=coupon.coupon_id, order_id=order.order_id, fee_direction=direction,
            original_business_month=business_month, rule_match_date=business_date,
            sale_store_id=sale_account.store_id, verify_store_id=verify_store_id,
            sku_id=product.sku_id, product_scope=product.product_scope,
            product_type=product.product_type, sale_channel_normalized=channel,
            source_amount_cent=source_amount, refunded_amount_cent=refunded_amount,
            fee_base_cent=fee_base, fee_rate=fee_rate, fee_amount_cent=fee_amount,
            rule_version=fee_rule.rule_version, scope_rule_version=scope_rule.scope_rule_version,
            result_status=ACTIVE_FEE_RESULT, input_fingerprint=input_fingerprint,
            qualifying_verify_id=verify.verify_id, qualifying_verify_time=verify.verify_time,
            qualifying_verify_store_id=qualifying_store.store_id,
            qualifying_verify_store_name=qualifying_store.store_name,
            sale_attribution_decision_id=attribution_decision.decision_id if attribution_decision else None,
            account_qualification_version_id=qualification_version_id,
            sale_account_match_json=sale_account_match_json,
        )

    target_slot = (responsible_store_id, business_month)
    prior_store_id = (
        current.sale_store_id if direction == PROMOTION_FEE else current.verify_store_id
    ) if current is not None else None
    prior_slot = (prior_store_id, current.original_business_month) if prior_store_id else None
    # A month/store move must serialize with both slots, not just its destination.
    for slot_store_id, slot_month in sorted({target_slot} | ({prior_slot} if prior_slot else set())):
        _lock_settlement_slot(session, slot_store_id, slot_month)
    prior_slot_locked = prior_slot is not None and prior_slot != target_slot and (
        _outside_standalone_month(session, prior_slot[1])
        or _is_fee_result_locked(
            session, store_id=prior_slot[0], month=prior_slot[1], current_fee_result_id=current.fee_result_id,
        )
    )
    adjustment_only = False
    if prior_slot_locked or (current is not None and current.reverification_anchor_id is not None) or _is_fee_result_locked(
        session,
        store_id=responsible_store_id,
        month=business_month,
        current_fee_result_id=current.fee_result_id if current else None,
    ):
        # Frozen originals stay current. A new redemption gets a separate basis
        # and an additive posting only after the previous redemption was zeroed.
        if current is not None and _same_qualifying_verification(current, verify):
            if current.reverification_anchor_id is not None:
                return True
        elif current is not None and current.qualifying_verify_id is not None:
            _materialize_direction_verify_cancellation(
                session, coupon=coupon, calculation_run_id=calculation_run_id,
                direction=direction, accounting_month=accounting_month,
            )
            _, prior_delta = _effective_adjustment_totals(
                session, original_fee_result_id=current.fee_result_id,
            )
            adjustment_only = (
                _has_verify_cancellation(session, current)
                and current.fee_amount_cent + prior_delta == 0
            )
        issue_type = (
            "dual_fee_locked_recalculation"
            if current is not None
            else "dual_fee_locked_slot_materialization"
        )
        message = (
            "账单已锁定，禁止重算切换当前费用结果。"
            if current is not None
            else "账期已锁定，迟到券不得新增到已冻结账单之外。"
        )
        if current is not None and _has_historical_fee_correction(session, current.fee_result_id):
            issue_type = "dual_fee_historical_correction_basis_pinned"
            message = "历史人工纠错已固定本券费用依据，禁止重算替换原结果。"
        if not adjustment_only:
            reject_or_block(
                session, calculation_run_id, coupon, order, issue_type, message,
                directions=(direction,),
                context={"direction": direction_name, "business_month": business_month},
            )
            return False

    version = _next_fee_result_version(session, coupon.coupon_id, direction)
    fee_result_id = _stable_business_id(
        "fee-result", coupon.coupon_id, str(direction), str(version)
    )
    if current is None:
        # An invalid-unlocked pass may have removed the pointer while leaving
        # historical ACTIVE rows.  Collapse every such anomaly before the new
        # pointer is created; the predicate also makes convergence deterministic
        # if multiple ACTIVE rows predate this repair.
        session.execute(
            update(SettlementFeeResult)
            .where(
                SettlementFeeResult.coupon_id == coupon.coupon_id,
                SettlementFeeResult.fee_direction == direction,
                SettlementFeeResult.result_status == ACTIVE_FEE_RESULT,
            )
            .values(result_status=SUPERSEDED_FEE_RESULT)
        )
    qualifying_mapping = _find_poi_mapping(session, verify.poi_id)
    qualifying_store = session.get(DimStore, qualifying_mapping.store_id) if qualifying_mapping else None
    result = SettlementFeeResult(
        fee_result_id=fee_result_id,
        coupon_id=coupon.coupon_id,
        order_id=order.order_id,
        fee_direction=direction,
        result_version=version,
        original_business_month=business_month,
        rule_match_date=business_date,
        sale_store_id=sale_account.store_id,
        verify_store_id=verify_store_id,
        sku_id=product.sku_id,
        product_scope=product.product_scope,
        product_type=product.product_type,
        sale_channel_normalized=channel,
        source_amount_cent=source_amount,
        refunded_amount_cent=refunded_amount,
        fee_base_cent=fee_base,
        fee_rate=fee_rate,
        fee_amount_cent=fee_amount,
        rule_version=fee_rule.rule_version,
        scope_rule_version=scope_rule.scope_rule_version,
        result_status=SUPERSEDED_FEE_RESULT if adjustment_only else ACTIVE_FEE_RESULT,
        calculation_run_id=calculation_run_id,
        input_fingerprint=input_fingerprint,
        qualifying_verify_id=verify.verify_id,
        qualifying_verify_time=verify.verify_time,
        qualifying_verify_store_id=qualifying_store.store_id if qualifying_store else None,
        qualifying_verify_store_name=qualifying_store.store_name if qualifying_store else None,
        sale_attribution_decision_id=attribution_decision.decision_id if attribution_decision else None,
        account_qualification_version_id=qualification_version_id,
        sale_account_match_json=sale_account_match_json,
        reverification_anchor_id=(current.reverification_anchor_id or current.fee_result_id) if adjustment_only else None,
        calculated_at=utcnow(),
    )
    session.add(result)
    session.flush()
    if adjustment_only:
        _post_reverification_restoration(session, result, calculation_run_id)
        return True
    if current is None:
        session.add(
            SettlementFeeResultCurrent(
                coupon_id=coupon.coupon_id,
                fee_direction=direction,
                fee_result_id=fee_result_id,
            )
        )
    else:
        current.result_status = SUPERSEDED_FEE_RESULT
        pointer = session.scalar(
            select(SettlementFeeResultCurrent).where(
                SettlementFeeResultCurrent.coupon_id == coupon.coupon_id,
                SettlementFeeResultCurrent.fee_direction == direction,
            )
        )
        assert pointer is not None
        pointer.fee_result_id = fee_result_id
    session.flush()
    return True


def _materialize_refund_adjustments(
    session: Session,
    *,
    coupon: RawDouyinOrderCoupon,
    calculation_run_id: str,
    directions: tuple[int, ...] = (PROMOTION_FEE, MANAGEMENT_FEE),
    accounting_month: str | None = None,
) -> int:
    events = _resolved_refund_events(
        session,
        coupon=coupon,
        calculation_run_id=calculation_run_id,
        record_ambiguous=True,
        through_month=accounting_month,
    )
    if not events:
        return 0
    manual_review_count = 0
    for direction in directions:
        original = _current_fee_result(session, coupon.coupon_id, direction)
        reviewed_missed_basis = False
        if original is None and accounting_month is not None:
            from apps.worker.monthly_fee_corrections import missed_coupon_correction_basis

            original = missed_coupon_correction_basis(session, coupon_id=coupon.coupon_id, direction=direction)
            reviewed_missed_basis = original is not None
        if original is None:
            continue
        if _has_verify_cancellation(session, original):
            # Cancellation already zeroed this direction. A later refund
            # must not append another reduction and make the net amount negative.
            continue
        cancellation = _matching_verify_cancellation(session, original) if accounting_month is not None else None
        manual_basis = _has_historical_fee_correction(session, original.fee_result_id)
        if accounting_month is not None and not manual_basis and not reviewed_missed_basis:
            from apps.worker.monthly_fee_corrections import has_processing_month_correction

            manual_basis = has_processing_month_correction(session, original.fee_result_id)
        manual_amount_override = manual_basis and _has_historical_fee_amount_override(
            session, original.fee_result_id,
        )
        cumulative_refund = original.refunded_amount_cent
        event_refund_total = 0
        applied_base_adjustment = 0
        applied_fee_adjustment = 0
        for event in events:
            if not ledger_refund_matches_verify(event, original.qualifying_verify_id, original.qualifying_verify_time):
                continue
            if cancellation is not None and cancellation.cancel_time is not None and (
                _as_utc(event.occurred_at) > _as_utc(cancellation.cancel_time)
            ):
                # Revocation reverses the remaining charge. A later refund
                # cannot reduce the same basis once again.
                continue
            if event.refund_type == 2:
                event_refund_total = original.source_amount_cent
            else:
                event_refund_total = min(
                    original.source_amount_cent,
                    event_refund_total + event.refund_amount_cent,
                )
            snapshot_covers_event = (
                _refund_event_observed_at(event)
                <= _as_utc(original.calculated_at)
                and original.refunded_amount_cent >= event_refund_total
            )
            if snapshot_covers_event:
                # Timestamp equality is possible on coarse clocks; the amount
                # snapshot proves whether this event was actually included.
                continue
            posting_month = _business_month(event.occurred_at)
            outside_close = _outside_standalone_month(session, posting_month)
            if manual_amount_override and event.refund_type != 2:
                if outside_close:
                    continue
                _, effective_fee = _effective_adjustment_totals(
                    session, original_fee_result_id=original.fee_result_id,
                )
                if original.fee_amount_cent + effective_fee == 0 or any(
                    later.refund_type == 2 and _as_utc(later.occurred_at) >= _as_utc(event.occurred_at)
                    for later in events
                ):
                    # A known full reversal closes the basis without assigning
                    # a guessed proportion to this partial refund.
                    continue
                _record_issue(
                    session,
                    issue_type="dual_fee_manual_correction_partial_refund_review",
                    message="历史手工定额费用发生部分退款，缺少已批准的比例规则；保留原金额，等待人工核对。",
                    order_id=original.order_id, coupon_id=original.coupon_id,
                    source_run_id=calculation_run_id, severity="error",
                    raw_context={"fee_result_id": original.fee_result_id,
                                 "fee_direction": direction, "refund_event_id": event.refund_event_id,
                                 "refund_amount_cent": event.refund_amount_cent,
                                 "effective_fee_cent": original.fee_amount_cent + effective_fee,
                                 "resolution": "MANUAL_REVIEW_REQUIRED", "adjustment_created": False},
                    identity_suffix=f"{event.refund_event_id}:{direction}",
                )
                manual_review_count += 1
                continue
            source_event_key = f"refund:{event.refund_event_id}"
            existing_source = _carryforward_source(
                session,
                source_event_key=source_event_key,
                original_fee_result_id=original.fee_result_id,
                fee_direction=direction,
            )
            if existing_source is not None:
                if event.refund_type == 2:
                    cumulative_refund = original.source_amount_cent
                else:
                    cumulative_refund = min(
                        original.source_amount_cent,
                        cumulative_refund + event.refund_amount_cent,
                    )
                applied_base_adjustment += existing_source.adjustment_base_cent
                applied_fee_adjustment += existing_source.adjustment_fee_cent
                _record_issue(
                    session,
                    issue_type="dual_fee_carryforward_source_idempotent",
                    message="顺延来源已存在，重复任务幂等命中。",
                    order_id=original.order_id,
                    coupon_id=original.coupon_id,
                    source_run_id=calculation_run_id,
                    raw_context={
                        "carryforward_source_id": existing_source.carryforward_source_id,
                        "fee_direction": direction,
                    },
                    identity_suffix=existing_source.carryforward_source_id,
                )
                continue
            adjustment_id = _stable_business_id(
                "refund-adjustment",
                event.refund_event_id,
                original.fee_result_id,
                str(direction),
            )
            existing = session.scalar(
                select(SettlementFeeAdjustment).where(
                    SettlementFeeAdjustment.adjustment_id == adjustment_id
                )
            )
            if existing is not None:
                if event.refund_type == 2:
                    cumulative_refund = original.source_amount_cent
                else:
                    cumulative_refund = min(
                        original.source_amount_cent,
                        cumulative_refund + event.refund_amount_cent,
                    )
                applied_base_adjustment += existing.adjustment_base_cent
                applied_fee_adjustment += existing.adjustment_fee_cent
                continue
            if outside_close:
                continue
            responsible_store_id = (
                original.sale_store_id
                if direction == PROMOTION_FEE
                else original.verify_store_id
            )
            if not responsible_store_id:
                raise ValueError(
                    f"refund adjustment has no responsible store: {original.fee_result_id}"
                )
            if event.refund_type == 2:
                cumulative_refund = original.source_amount_cent
            else:
                cumulative_refund = min(
                    original.source_amount_cent,
                    cumulative_refund + event.refund_amount_cent,
                )
            target_base = max(original.source_amount_cent - cumulative_refund, 0)
            target_fee = _commission_cent(target_base, Decimal(original.fee_rate))
            adjustment_base = (
                target_base - original.fee_base_cent - applied_base_adjustment
            )
            adjustment_fee = (
                target_fee - original.fee_amount_cent - applied_fee_adjustment
            )
            if manual_basis and event.refund_type == 2:
                # The existing helper counts manual deltas and pending/applied
                # carryforwards once. Refund-only accumulation omits the fixed
                # historical correction and would leave a positive remainder.
                effective_base, effective_fee = _effective_adjustment_totals(
                    session, original_fee_result_id=original.fee_result_id,
                )
                adjustment_base = -original.fee_base_cent - effective_base
                adjustment_fee = -original.fee_amount_cent - effective_fee
            adjustment_reason = (
                "全额退款，按原规则版本将费用净额调整为零。"
                if event.refund_type == 2
                else "部分退款，按退款后净额和原规则版本同比例调减费用。"
            )
            _lock_settlement_slot(session, responsible_store_id, posting_month)
            if _is_fee_result_locked(
                session,
                store_id=responsible_store_id,
                month=posting_month,
            ):
                source = _create_carryforward_source(
                    session,
                    source_event_type=1,
                    source_event_key=source_event_key,
                    original=original,
                    refund_event_id=event.refund_event_id,
                    verify_id=None,
                    store_id=responsible_store_id,
                    event_month=posting_month,
                    adjustment_type=event.refund_type,
                    adjustment_base_cent=adjustment_base,
                    adjustment_fee_cent=adjustment_fee,
                    carryforward_reason=adjustment_reason,
                    occurred_at=event.occurred_at,
                    calculation_run_id=calculation_run_id,
                )
                _record_issue(
                    session,
                    issue_type="dual_fee_locked_adjustment_posting_month",
                    message="调整事件月已锁定，退款差额已保存并等待顺延。",
                    order_id=original.order_id,
                    coupon_id=original.coupon_id,
                    source_run_id=calculation_run_id,
                    raw_context={
                        "fee_direction": direction,
                        "refund_event_id": event.refund_event_id,
                        "store_id": responsible_store_id,
                        "posting_month": posting_month,
                        "carryforward_source_id": source.carryforward_source_id,
                    },
                    identity_suffix=f"{event.refund_event_id}:{direction}",
                )
                applied_base_adjustment += source.adjustment_base_cent
                applied_fee_adjustment += source.adjustment_fee_cent
                continue
            session.add(
                SettlementFeeAdjustment(
                    adjustment_id=adjustment_id,
                    original_fee_result_id=original.fee_result_id,
                    refund_event_id=event.refund_event_id,
                    coupon_id=original.coupon_id,
                    order_id=original.order_id,
                    fee_direction=direction,
                    original_business_month=original.original_business_month,
                    adjustment_posting_month=_business_month(event.occurred_at),
                    adjustment_type=event.refund_type,
                    adjustment_base_cent=adjustment_base,
                    adjustment_fee_cent=adjustment_fee,
                    rule_version=original.rule_version,
                    adjustment_reason=adjustment_reason,
                    occurred_at=event.occurred_at,
                    created_by=f"settlement:{calculation_run_id}",
                )
            )
            session.flush()
            applied_base_adjustment += adjustment_base
            applied_fee_adjustment += adjustment_fee
    return manual_review_count


def _persist_adjustment_idempotently(
    session: Session, adjustment: SettlementFeeAdjustment
) -> tuple[SettlementFeeAdjustment, bool]:
    """Insert one append-only adjustment and converge on a unique race."""

    try:
        with session.begin_nested():
            session.add(adjustment)
            session.flush()
    except IntegrityError:
        if adjustment.refund_event_id is None:
            existing = session.scalar(
                select(SettlementFeeAdjustment).where(
                    SettlementFeeAdjustment.adjustment_id == adjustment.adjustment_id
                )
            )
        else:
            existing = session.scalar(
                select(SettlementFeeAdjustment).where(
                    SettlementFeeAdjustment.refund_event_id
                    == adjustment.refund_event_id,
                    SettlementFeeAdjustment.original_fee_result_id
                    == adjustment.original_fee_result_id,
                    SettlementFeeAdjustment.fee_direction == adjustment.fee_direction,
                )
            )
        if existing is None:
            raise
        return existing, False
    return adjustment, True


def _verified_refund_total(events: Iterable[DouyinRefundEvent], source_amount: int) -> int:
    total = 0
    for event in events:
        if event.refund_amount_cent == 0:
            continue
        if event.refund_type == 2:
            return source_amount
        total = min(source_amount, total + event.refund_amount_cent)
    return total


def _resolved_refund_events(
    session: Session,
    *,
    coupon: RawDouyinOrderCoupon,
    calculation_run_id: str | None = None,
    record_ambiguous: bool = False,
    through_month: str | None = None,
) -> list[DouyinRefundEvent]:
    conditions = [
        DouyinRefundEvent.order_id == coupon.order_id,
        DouyinRefundEvent.refund_status == SUCCESSFUL_REFUND,
    ]
    if through_month is not None:
        end = datetime.fromisoformat(f"{_next_month_key(through_month)}-01").replace(tzinfo=SHANGHAI)
        conditions.extend((
            DouyinRefundEvent.occurred_at < end.astimezone(timezone.utc),
            DouyinRefundEvent.refund_amount_cent > 0,
        ))
    direct_events = list(
        session.scalars(
            select(DouyinRefundEvent).where(
                DouyinRefundEvent.coupon_id == coupon.coupon_id,
                *conditions,
            )
        )
    )
    order_events = list(
        session.scalars(
            select(DouyinRefundEvent).where(
                DouyinRefundEvent.coupon_id.is_(None),
                *conditions,
            )
        )
    )
    if order_events:
        coupon_count = int(
            session.scalar(
                select(func.count())
                .select_from(RawDouyinOrderCoupon)
                .where(RawDouyinOrderCoupon.raw_order_id == coupon.raw_order_id)
            )
            or 0
        )
        if coupon_count == 1:
            direct_events.extend(order_events)
        elif record_ambiguous and calculation_run_id:
            for event in order_events:
                if _outside_standalone_month(session, _business_month(event.occurred_at)):
                    continue
                _record_issue(
                    session,
                    issue_type="dual_fee_ambiguous_order_level_refund",
                    message="多券订单的退款事件缺少券 ID，禁止猜测分摊到具体券。",
                    order_id=coupon.order_id,
                    coupon_id=None,
                    source_run_id=calculation_run_id,
                    severity="error",
                    raw_context={
                        "refund_event_id": event.refund_event_id,
                        "coupon_count": coupon_count,
                    },
                    identity_suffix=event.refund_event_id,
                )
    return sorted(
        direct_events,
        key=lambda event: (_as_utc(event.occurred_at), event.refund_event_id),
    )


def _refund_event_observed_at(event: DouyinRefundEvent) -> datetime:
    observed_at = event.successful_observed_at or event.created_at
    return _as_utc(observed_at or event.occurred_at)


def _materialize_verify_cancellation_adjustment(
    session: Session,
    *,
    coupon: RawDouyinOrderCoupon,
    calculation_run_id: str,
    accounting_month: str | None = None,
) -> int:
    return sum(
        _materialize_direction_verify_cancellation(
            session, coupon=coupon, calculation_run_id=calculation_run_id,
            direction=direction, accounting_month=accounting_month,
        ) for direction in (PROMOTION_FEE, MANAGEMENT_FEE)
    )


def _same_qualifying_verification(result: SettlementFeeResult, verify: RawDouyinVerifyRecord) -> bool:
    return (
        result.qualifying_verify_id == verify.verify_id
        and result.qualifying_verify_time is not None
        and verify.verify_time is not None
        and _as_utc(result.qualifying_verify_time) == _as_utc(verify.verify_time)
    )


def _has_verify_cancellation(session: Session, original: SettlementFeeResult) -> bool:
    """A pending or applied cancellation occupies the same economic reduction."""
    return session.scalar(select(SettlementFeeAdjustment.id).where(
        SettlementFeeAdjustment.original_fee_result_id == original.fee_result_id,
        SettlementFeeAdjustment.adjustment_type == 3,
    ).limit(1)) is not None or session.scalar(select(SettlementCarryforwardSource.id).where(
        SettlementCarryforwardSource.original_fee_result_id == original.fee_result_id,
        SettlementCarryforwardSource.source_event_type == 2,
        SettlementCarryforwardSource.adjustment_type == 3,
    ).limit(1)) is not None


def _matching_verify_cancellation(session: Session, original: SettlementFeeResult) -> RawDouyinVerifyRecord | None:
    """Never let an unrelated cancellation preserve or reverse a newer basis."""
    query = select(RawDouyinVerifyRecord).where(
        RawDouyinVerifyRecord.coupon_id == original.coupon_id,
        RawDouyinVerifyRecord.cancel_time.is_not(None),
    )
    if original.qualifying_verify_id:
        query = query.where(RawDouyinVerifyRecord.verify_id == original.qualifying_verify_id)
        if original.qualifying_verify_time is not None:
            query = query.where(RawDouyinVerifyRecord.verify_time == original.qualifying_verify_time)
    elif _select_valid_verify_record(session, original.coupon_id) is not None:
        return None
    return session.scalar(query.order_by(RawDouyinVerifyRecord.cancel_time.desc()).limit(1))


def _post_reverification_restoration(session: Session, result: SettlementFeeResult, run_id: str) -> None:
    """Post the new basis once without changing the frozen original or pointer."""
    store_id = result.sale_store_id if result.fee_direction == PROMOTION_FEE else result.verify_store_id
    assert store_id is not None and result.qualifying_verify_time is not None
    event_month = _business_month(result.qualifying_verify_time)
    _lock_settlement_slot(session, store_id, event_month)
    reason = "有效重核销恢复计费，保留锁定历史并追加新核销差额。"
    if _is_fee_result_locked(session, store_id=store_id, month=event_month):
        _create_carryforward_source(
            session, source_event_type=2,
            source_event_key=f"reverification:{result.fee_result_id}", original=result,
            refund_event_id=None, verify_id=result.qualifying_verify_id, store_id=store_id,
            event_month=event_month, adjustment_type=4,
            adjustment_base_cent=result.fee_base_cent, adjustment_fee_cent=result.fee_amount_cent,
            carryforward_reason=reason, occurred_at=result.qualifying_verify_time,
            calculation_run_id=run_id,
        )
    else:
        session.add(SettlementFeeAdjustment(
            adjustment_id=_stable_business_id("reverification", result.fee_result_id),
            original_fee_result_id=result.fee_result_id, coupon_id=result.coupon_id,
            order_id=result.order_id, fee_direction=result.fee_direction,
            original_business_month=result.original_business_month, adjustment_posting_month=event_month,
            adjustment_type=4, adjustment_base_cent=result.fee_base_cent,
            adjustment_fee_cent=result.fee_amount_cent, rule_version=result.rule_version,
            adjustment_reason=reason, occurred_at=result.qualifying_verify_time,
            created_by=f"settlement:{run_id}",
        ))
        session.flush()


def _materialize_direction_verify_cancellation(
    session: Session,
    *,
    coupon: RawDouyinOrderCoupon,
    calculation_run_id: str,
    direction: int,
    accounting_month: str | None = None,
) -> int:
    original = _current_fee_result(session, coupon.coupon_id, direction)
    if original is None and accounting_month is not None:
        from apps.worker.monthly_fee_corrections import missed_coupon_correction_basis

        original = missed_coupon_correction_basis(session, coupon_id=coupon.coupon_id, direction=direction)
    cancelled = _matching_verify_cancellation(session, original) if original is not None else None
    if accounting_month is not None:
        if cancelled is None:
            query = select(RawDouyinVerifyRecord).where(
                RawDouyinVerifyRecord.coupon_id == coupon.coupon_id,
                _monthly_cancellation_condition(
                    accounting_month, standalone=session.info.get(STANDALONE_CLOSE_SESSION_KEY) == accounting_month,
                ),
            )
            if original is not None and original.qualifying_verify_id:
                query = query.where(RawDouyinVerifyRecord.verify_id == original.qualifying_verify_id)
            cancelled = session.scalar(query.order_by(RawDouyinVerifyRecord.verify_time.desc()).limit(1))
        if cancelled is not None:
            if cancelled.cancel_time:
                event_month = _business_month(cancelled.cancel_time)
                if event_month > accounting_month or _outside_standalone_month(session, event_month):
                    return 0
            if original is None:
                retained, _ = _monthly_verify_for_close(session, coupon.coupon_id, accounting_month)
                if _unbooked_same_month_cancellation(session, cancelled, accounting_month, retained_verify=retained):
                    _record_unbooked_cancellation(
                        session, calculation_run_id, coupon, cancelled, (direction,), retained_verify=retained,
                    )
                    return 0
            if (original is None or not _same_qualifying_verification(original, cancelled)
                    or cancelled.cancel_time is None or cancelled.verify_time is None
                    or _as_utc(cancelled.cancel_time) < _as_utc(cancelled.verify_time)):
                return _block_dual_fee(
                    session, calculation_run_id, coupon, None, "dual_fee_cancelled_verify_event_unproven",
                    "撤销核销记录缺少可核验的原费用依据或撤销日期，无法入账。",
                    directions=(direction,),
                    context={"verify_id": cancelled.verify_id, "verify_poi_id": cancelled.poi_id},
                )
    if original is None:
        return 0
    if cancelled is None or cancelled.cancel_time is None:
        return 0
    responsible_store_id = original.sale_store_id if direction == PROMOTION_FEE else original.verify_store_id
    if not responsible_store_id:
        raise ValueError(
            f"verification cancellation has no responsible store: {original.fee_result_id}"
        )
    adjustment_id = _stable_business_id(
        "verify-cancellation",
        cancelled.verify_id,
        _as_utc(cancelled.cancel_time).isoformat(timespec="microseconds"),
        original.fee_result_id,
    )
    if session.scalar(
        select(SettlementFeeAdjustment).where(
            SettlementFeeAdjustment.adjustment_id == adjustment_id
        )
    ):
        return 0
    source_event_key = (
        "verify-cancellation:"
        f"{cancelled.verify_id}:"
        f"{_as_utc(cancelled.cancel_time).isoformat(timespec='microseconds')}"
    )
    existing_source = _carryforward_source(
        session,
        source_event_key=source_event_key,
        original_fee_result_id=original.fee_result_id,
        fee_direction=direction,
    )
    if existing_source is not None:
        _record_issue(
            session,
            issue_type="dual_fee_carryforward_source_idempotent",
            message="顺延来源已存在，重复任务幂等命中。",
            order_id=original.order_id,
            coupon_id=original.coupon_id,
            source_run_id=calculation_run_id,
            raw_context={
                "carryforward_source_id": existing_source.carryforward_source_id,
                "fee_direction": direction,
            },
            identity_suffix=existing_source.carryforward_source_id,
        )
        return 0
    existing_base, existing_fee = _effective_adjustment_totals(
        session,
        original_fee_result_id=original.fee_result_id,
    )
    adjustment_base = -original.fee_base_cent - existing_base
    adjustment_fee = -original.fee_amount_cent - existing_fee
    adjustment_reason = "取消核销，将本费用方向按原规则版本调整为零。"
    posting_month = _business_month(cancelled.cancel_time)
    _lock_settlement_slot(session, responsible_store_id, posting_month)
    if _is_fee_result_locked(
        session,
        store_id=responsible_store_id,
        month=posting_month,
    ):
        source = _create_carryforward_source(
            session,
            source_event_type=2,
            source_event_key=source_event_key,
            original=original,
            refund_event_id=None,
            verify_id=cancelled.verify_id,
            store_id=responsible_store_id,
            event_month=posting_month,
            adjustment_type=3,
            adjustment_base_cent=adjustment_base,
            adjustment_fee_cent=adjustment_fee,
            carryforward_reason=adjustment_reason,
            occurred_at=cancelled.cancel_time,
            calculation_run_id=calculation_run_id,
        )
        _record_issue(
            session,
            issue_type="dual_fee_locked_adjustment_posting_month",
            message="调整事件月已锁定，取消核销差额已保存并等待顺延。",
            order_id=original.order_id,
            coupon_id=original.coupon_id,
            source_run_id=calculation_run_id,
            raw_context={
                "fee_direction": direction,
                "verify_id": cancelled.verify_id,
                "store_id": responsible_store_id,
                "posting_month": posting_month,
                "carryforward_source_id": source.carryforward_source_id,
            },
            identity_suffix=f"{cancelled.verify_id}:{direction}",
        )
        return 0
    session.add(
        SettlementFeeAdjustment(
            adjustment_id=adjustment_id,
            original_fee_result_id=original.fee_result_id,
            refund_event_id=None,
            coupon_id=original.coupon_id,
            order_id=original.order_id,
            fee_direction=direction,
            original_business_month=original.original_business_month,
            adjustment_posting_month=_business_month(cancelled.cancel_time),
            adjustment_type=3,
            adjustment_base_cent=adjustment_base,
            adjustment_fee_cent=adjustment_fee,
            rule_version=original.rule_version,
            adjustment_reason=adjustment_reason,
            occurred_at=cancelled.cancel_time,
            created_by=f"settlement:{calculation_run_id}",
        )
    )
    session.flush()
    return 0


def _carryforward_source(
    session: Session,
    *,
    source_event_key: str,
    original_fee_result_id: str,
    fee_direction: int,
) -> SettlementCarryforwardSource | None:
    return session.scalar(
        select(SettlementCarryforwardSource).where(
            SettlementCarryforwardSource.source_event_key == source_event_key,
            SettlementCarryforwardSource.original_fee_result_id
            == original_fee_result_id,
            SettlementCarryforwardSource.fee_direction == fee_direction,
        )
    )

def _effective_adjustment_totals(
    session: Session,
    *,
    original_fee_result_id: str,
) -> tuple[int, int]:
    """Count every business delta once, whether pending or already applied."""

    # Restoration postings materialize an adjustment-only basis, not a second
    # economic delta against it. Subsequent refunds/cancellations use its face value.
    initial_posting_ids = {
        _stable_business_id("reverification", original_fee_result_id),
        _stable_business_id("missed-coupon-posting", original_fee_result_id),
    }
    sources = list(
        session.scalars(
            select(SettlementCarryforwardSource).where(
                SettlementCarryforwardSource.original_fee_result_id
                == original_fee_result_id,
            )
        )
    )
    source_ids = {source.carryforward_source_id for source in sources}
    materialized_adjustment_ids = (
        set(
            session.scalars(
                select(SettlementCarryforwardApplication.target_adjustment_id).where(
                    SettlementCarryforwardApplication.carryforward_source_id.in_(
                        source_ids
                    )
                )
            )
        )
        if source_ids
        else set()
    )
    materialized_adjustment_ids.update(_monthly_deferral_identity(source)[0] for source in sources)
    ordinary_adjustments = [
        adjustment
        for adjustment in session.scalars(
            select(SettlementFeeAdjustment).where(
                SettlementFeeAdjustment.original_fee_result_id
                == original_fee_result_id
            )
        )
        if adjustment.adjustment_id not in materialized_adjustment_ids
        and adjustment.adjustment_id not in initial_posting_ids
    ]
    sources = [source for source in sources
               if source.source_event_key != f"reverification:{original_fee_result_id}"]
    return (
        sum(row.adjustment_base_cent for row in sources)
        + sum(row.adjustment_base_cent for row in ordinary_adjustments),
        sum(row.adjustment_fee_cent for row in sources)
        + sum(row.adjustment_fee_cent for row in ordinary_adjustments),
    )

def _create_carryforward_source(
    session: Session,
    *,
    source_event_type: int,
    source_event_key: str,
    original: SettlementFeeResult,
    refund_event_id: str | None,
    verify_id: str | None,
    store_id: str,
    event_month: str,
    adjustment_type: int,
    adjustment_base_cent: int,
    adjustment_fee_cent: int,
    carryforward_reason: str,
    occurred_at: datetime,
    calculation_run_id: str,
) -> SettlementCarryforwardSource:
    existing = _carryforward_source(
        session,
        source_event_key=source_event_key,
        original_fee_result_id=original.fee_result_id,
        fee_direction=original.fee_direction,
    )
    if existing is not None:
        return existing
    source = SettlementCarryforwardSource(
        carryforward_source_id=_stable_business_id(
            "carryforward-source",
            source_event_key,
            original.fee_result_id,
            str(original.fee_direction),
        ),
        source_event_type=source_event_type,
        source_event_key=source_event_key,
        original_fee_result_id=original.fee_result_id,
        refund_event_id=refund_event_id,
        verify_id=verify_id,
        coupon_id=original.coupon_id,
        order_id=original.order_id,
        store_id=store_id,
        fee_direction=original.fee_direction,
        original_business_month=original.original_business_month,
        event_month=event_month,
        adjustment_type=adjustment_type,
        adjustment_base_cent=adjustment_base_cent,
        adjustment_fee_cent=adjustment_fee_cent,
        rule_version=original.rule_version,
        carryforward_reason=carryforward_reason,
        occurred_at=occurred_at,
        created_by=f"settlement:{calculation_run_id}",
    )
    session.add(source)
    session.flush()
    return source


def _match_scope_rule(
    session: Session,
    *,
    business_month: str,
    owner_account_id: str,
    channel: str,
) -> SettlementScopeRule | None:
    latest = resolve_settlement_scope_rule(
        session, business_month=business_month,
        owner_account_id=owner_account_id, channel=channel,
    )
    return latest if latest is not None and latest.is_active else None


def _match_fee_rule(
    session: Session, sku_id: str, business_date: date
) -> SkuFeeRule | None:
    latest_rule = session.scalar(
        select(SkuFeeRule)
        .where(
            SkuFeeRule.sku_id == sku_id,
            SkuFeeRule.effective_date <= business_date,
        )
        .order_by(SkuFeeRule.effective_date.desc(), SkuFeeRule.id.desc())
        .limit(1)
    )
    if latest_rule is None or latest_rule.rule_status != ACTIVE_FEE_RULE:
        return None
    return latest_rule


def _direction_source_amount(
    session: Session,
    order: RawDouyinOrder,
    coupon: RawDouyinOrderCoupon,
    verify: RawDouyinVerifyRecord | None,
) -> int | None:
    """Resolve the configured coupon basis for both fee directions."""
    if settlement_ledger_basis_required():
        return verified_ledger_basis_cent(verify, coupon_id=coupon.coupon_id, order_id=order.order_id)
    return resolve_coupon_receipt_cent(session, order, coupon)


def _coupon_refunded_amount(coupon: RawDouyinOrderCoupon) -> int:
    amount = coupon.coupon_refunded_amount_cent
    if amount == 0 and coupon.coupon_refunded_cent is not None:
        amount = coupon.coupon_refunded_cent
    return max(amount, 0)


def _raw_order_for_coupon(
    session: Session, coupon: RawDouyinOrderCoupon
) -> RawDouyinOrder | None:
    """Resolve the internal order link without guessing from a business ID."""

    order = session.get(RawDouyinOrder, coupon.raw_order_id)
    if order is None or order.order_id != coupon.order_id:
        return None
    return order


def _referenced_order_business_id(
    session: Session, coupon: RawDouyinOrderCoupon
) -> str | None:
    """Return the business ID behind a coupon's internal order reference."""

    order = session.get(RawDouyinOrder, coupon.raw_order_id)
    return order.order_id if order is not None else None


def _retire_unqualified_fee_result(session: Session, current: SettlementFeeResult) -> None:
    """Remove only an unlocked current pointer, preserving historical amounts."""
    if current.reverification_anchor_id is not None or _outside_standalone_month(session, current.original_business_month):
        return
    store_id = current.sale_store_id if current.fee_direction == PROMOTION_FEE else current.verify_store_id
    if not store_id:
        return
    _lock_settlement_slot(session, store_id, current.original_business_month)
    if _is_fee_result_locked(
        session, store_id=store_id, month=current.original_business_month,
        current_fee_result_id=current.fee_result_id,
    ):
        return
    session.execute(delete(SettlementFeeResultCurrent).where(
        SettlementFeeResultCurrent.fee_result_id == current.fee_result_id,
    ))
    current.result_status = SUPERSEDED_FEE_RESULT
    session.flush()


def _current_fee_result(
    session: Session, coupon_id: str, direction: int
) -> SettlementFeeResult | None:
    """Return the economic basis; a frozen ledger pointer itself never moves."""
    pointer = session.scalar(
        select(SettlementFeeResultCurrent).where(
            SettlementFeeResultCurrent.coupon_id == coupon_id,
            SettlementFeeResultCurrent.fee_direction == direction,
        )
    )
    if pointer is None:
        return None
    return session.scalar(
        select(SettlementFeeResult).where(or_(
            SettlementFeeResult.fee_result_id == pointer.fee_result_id,
            SettlementFeeResult.reverification_anchor_id == pointer.fee_result_id,
        )).order_by(SettlementFeeResult.result_version.desc()).limit(1)
    )


def _calculation_run_result(
    session: Session, coupon_id: str, direction: int, calculation_run_id: str
) -> SettlementFeeResult | None:
    return session.scalar(
        select(SettlementFeeResult).where(
            SettlementFeeResult.coupon_id == coupon_id,
            SettlementFeeResult.fee_direction == direction,
            SettlementFeeResult.calculation_run_id == calculation_run_id,
        )
    )


def _reattach_active_calculation_result(
    session: Session, result: SettlementFeeResult
) -> None:
    pointer = session.scalar(
        select(SettlementFeeResultCurrent).where(
            SettlementFeeResultCurrent.coupon_id == result.coupon_id,
            SettlementFeeResultCurrent.fee_direction == result.fee_direction,
        )
    )
    if pointer is None:
        session.add(
            SettlementFeeResultCurrent(
                coupon_id=result.coupon_id,
                fee_direction=result.fee_direction,
                fee_result_id=result.fee_result_id,
            )
        )
        session.flush()


def _has_calculation_result(
    session: Session, coupon_id: str, direction: int, calculation_run_id: str
) -> bool:
    return _calculation_run_result(
        session, coupon_id, direction, calculation_run_id
    ) is not None


def _next_fee_result_version(
    session: Session, coupon_id: str, direction: int
) -> int:
    latest = session.scalar(
        select(func.max(SettlementFeeResult.result_version)).where(
            SettlementFeeResult.coupon_id == coupon_id,
            SettlementFeeResult.fee_direction == direction,
        )
    )
    return int(latest or 0) + 1


def _has_historical_fee_correction(session: Session, fee_result_id: str) -> bool:
    """Pin only the exact approved fee basis, including zero-delta audits."""
    return session.scalar(select(FinanceOperationAudit.id).where(
        FinanceOperationAudit.operation_type == "HISTORICAL_ATTACHMENT_CORRECTION",
        FinanceOperationAudit.target_type == "SETTLEMENT_FEE_RESULT",
        FinanceOperationAudit.target_id == fee_result_id,
        FinanceOperationAudit.result_status == 1,
    ).limit(1)) is not None


def _has_historical_fee_amount_override(session: Session, fee_result_id: str) -> bool:
    """Separate a changed fixed amount from a zero-delta source-pin audit."""
    audits = session.scalars(select(FinanceOperationAudit).where(
        FinanceOperationAudit.operation_type == "HISTORICAL_ATTACHMENT_CORRECTION",
        FinanceOperationAudit.target_type == "SETTLEMENT_FEE_RESULT",
        FinanceOperationAudit.target_id == fee_result_id,
        FinanceOperationAudit.result_status == 1,
    ))
    for audit in audits:
        snapshot = audit.after_snapshot
        if not isinstance(snapshot, dict):
            return True  # Incomplete evidence cannot grant proportional refunds.
        old = snapshot.get("old_fee_cent")
        target = snapshot.get("target_fee_cent")
        if (type(old) is not int or type(target) is not int or old != target
                or snapshot.get("delta_cent") != 0):
            return True
    for model in (SettlementFeeAdjustment, SettlementCarryforwardSource):
        if session.scalar(select(model.id).where(
            model.original_fee_result_id == fee_result_id,
            model.adjustment_type == 4,
            or_(model.adjustment_fee_cent != 0, model.adjustment_base_cent != 0),
        ).limit(1)) is not None:
            return True
    return False


def _is_fee_result_locked(
    session: Session,
    *,
    store_id: str,
    month: str,
    current_fee_result_id: str | None = None,
) -> bool:
    if current_fee_result_id and _has_historical_fee_correction(session, current_fee_result_id):
        return True
    if _is_settlement_period_immutable(session, store_id=store_id, month=month):
        return True
    # Local import avoids the module initialization cycle. Use the generator's
    # exact financial-fact contract so it cannot retain an old bill while we
    # move its economic source into a second pending bill.
    from apps.worker.billing_statements import _protected

    slot_condition = and_(
        SettlementStatement.store_id == store_id,
        SettlementStatement.statement_month == month,
        SettlementStatement.is_current.is_(True),
    )
    if current_fee_result_id:
        source_statements = select(SettlementStatementEntry.statement_id).where(
            SettlementStatementEntry.source_type == 1,
            SettlementStatementEntry.source_record_id == current_fee_result_id,
        )
        slot_condition = or_(slot_condition, SettlementStatement.statement_id.in_(source_statements))
    # This predicate is also called by invalid-coupon inspection before any
    # slot lock. Never acquire statement locks here: a later coupon in the
    # same transaction may need a slot held by a publisher waiting on that row.
    statements = session.scalars(select(SettlementStatement).where(slot_condition)
                                 .execution_options(populate_existing=True))
    return any(_protected(session, statement) for statement in statements)


def _block_dual_fee(
    session: Session,
    calculation_run_id: str,
    coupon: RawDouyinOrderCoupon,
    order: RawDouyinOrder | None,
    issue_type: str,
    message: str,
    *,
    directions: tuple[int, ...],
    context: dict[str, Any] | None = None,
    severity: str = "error",
) -> int:
    for direction in directions:
        if issue_type in {
            "raw_order_internal_reference_mismatch",
            "dual_fee_unknown_order_status",
            "dual_fee_inactive_or_unknown_sku",
            "dual_fee_unstable_owner_account",
            "dual_fee_non_commission_owner",
            "dual_fee_monthend_account_qualification",
            "dual_fee_missing_sale_store",
            UNKNOWN_OR_EXCLUDED_SALE_CHANNEL_ISSUE,
            SALE_BEFORE_START_ISSUE,
            "dual_fee_missing_business_time",
            "dual_fee_missing_verify_store",
            "dual_fee_missing_scope_rule",
            MISSING_SKU_FEE_RULE_ISSUE,
            "dual_fee_missing_coupon_amount",
        }:
            current = _current_fee_result(session, coupon.coupon_id, direction)
            if (current is not None
                    and (issue_type != "dual_fee_monthend_account_qualification"
                         or current.original_business_month >= "2026-10")):
                _retire_unqualified_fee_result(session, current)
        _record_issue(
            session,
            issue_type=issue_type,
            message=message,
            order_id=order.order_id if order else coupon.order_id,
            coupon_id=coupon.coupon_id,
            source_run_id=calculation_run_id,
            severity=severity,
            raw_context={"fee_direction": direction, **(context or {})},
            identity_suffix=f"fee_direction:{direction}",
        )
    return len(directions)


def _dual_order_status(order: RawDouyinOrder) -> str:
    status = _normalized(order.order_status_normalized or order.order_status)
    if status in {"closed", "cancelled", "canceled", "unpaid_closed"}:
        return "closed"
    if status in {"paid", "success", "completed", "fulfilled"}:
        return "paid"
    if status in {"refunded", "refund", "fully_refunded"}:
        return "refunded"
    return "unknown"


def _business_date(value: datetime | None) -> date | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(SHANGHAI).date()


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _business_month(value: datetime) -> str:
    business_date = _business_date(value)
    assert business_date is not None
    return business_date.strftime("%Y-%m")


def _first_datetime(*values: datetime | None) -> datetime | None:
    for value in values:
        if value is not None:
            return value
    return None


def _stable_business_id(prefix: str, *parts: str) -> str:
    payload = "\x1f".join((prefix, *parts))
    return f"{prefix}-{hashlib.sha256(payload.encode('utf-8')).hexdigest()[:40]}"


def _fee_result_input_fingerprint(
    *,
    coupon_id: str,
    order_id: str,
    fee_direction: int,
    original_business_month: str | None,
    rule_match_date: date | None,
    sale_store_id: str | None,
    verify_store_id: str | None,
    sku_id: str | None,
    product_scope: str | None,
    product_type: str | None,
    sale_channel_normalized: str | None,
    source_amount_cent: int,
    refunded_amount_cent: int,
    fee_base_cent: int,
    fee_rate: Decimal,
    fee_amount_cent: int,
    rule_version: str | None,
    scope_rule_version: str | None,
    result_status: int,
    qualifying_verify_id: str | None = None,
    qualifying_verify_time: datetime | None = None,
    sale_attribution_decision_id: str | None = None,
    sale_attribution_evidence_sha256: str | None = None,
    account_qualification_version_id: str | None = None,
    sale_account_match_json: dict | None = None,
) -> str:
    """Return a deterministic SHA-256 over business inputs and result fields."""

    payload = {
        "coupon_id": coupon_id,
        "order_id": order_id,
        "fee_direction": fee_direction,
        "original_business_month": original_business_month,
        "rule_match_date": rule_match_date,
        "sale_store_id": sale_store_id,
        "verify_store_id": verify_store_id,
        "sku_id": sku_id,
        "product_scope": product_scope,
        "product_type": product_type,
        "sale_channel_normalized": sale_channel_normalized,
        "source_amount_cent": source_amount_cent,
        "refunded_amount_cent": refunded_amount_cent,
        "fee_base_cent": fee_base_cent,
        "fee_rate": fee_rate,
        "fee_amount_cent": fee_amount_cent,
        "rule_version": rule_version,
        "scope_rule_version": scope_rule_version,
        "result_status": result_status,
        "qualifying_verify_id": qualifying_verify_id,
        "qualifying_verify_time": qualifying_verify_time,
    }
    if sale_attribution_decision_id is not None:
        payload["sale_attribution_decision_id"] = sale_attribution_decision_id
        payload["sale_attribution_evidence_sha256"] = sale_attribution_evidence_sha256
    if account_qualification_version_id is not None:
        payload["account_qualification_version_id"] = account_qualification_version_id
    if sale_account_match_json is not None:
        payload["sale_account_match_json"] = json.dumps(sale_account_match_json, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    normalized = {
        key: _canonical_fingerprint_value(value)
        for key, value in payload.items()
    }
    encoded = json.dumps(
        normalized,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _canonical_fingerprint_value(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, Decimal):
        normalized = value.normalize()
        return "0" if normalized == 0 else format(normalized, "f")
    if isinstance(value, datetime):
        return _as_utc(value).isoformat(timespec="microseconds")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, str)):
        return value
    return str(value)


def _lock_settlement_slot(
    session: Session, store_id: str, statement_month: str
) -> None:
    """Serialize calculation/adjustment and statement capture on one slot."""

    bind = session.get_bind()
    if bind.dialect.name == "postgresql":
        lock_key = f"settlement-slot:{store_id}:{statement_month}"
        session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
            {"lock_key": lock_key},
        )
        return
    session.scalar(
        select(DimStore.store_id)
        .where(DimStore.store_id == store_id)
        .with_for_update()
    )


def _model_count(session: Session, model: type[Any]) -> int:
    return int(session.scalar(select(func.count()).select_from(model)) or 0)


def _scoped_model_count(
    session: Session, model: type[Any], coupon_ids: tuple[str, ...]
) -> int:
    return int(
        session.scalar(
            select(func.count())
            .select_from(model)
            .where(model.coupon_id.in_(coupon_ids))
        )
        or 0
    )


def lock_settlement_statement(
    session: Session,
    *,
    store_id: str,
    statement_month: str,
    lock_run_id: str,
) -> SettlementStatement:
    if statement_month < "2026-08":
        raise ValueError("formal settlement statements start at 2026-08")
    store = session.get(DimStore, store_id)
    if store is None:
        raise ValueError(f"unknown settlement store: {store_id}")

    statement: SettlementStatement | None = None
    statement_id = _stable_business_id("statement", store_id, statement_month)
    try:
        with session.begin_nested():
            # Shared with result/adjustment writers, including the absent statement case.
            _lock_settlement_slot(session, store_id, statement_month)
            statement = session.scalar(
                select(SettlementStatement)
                .where(
                    SettlementStatement.store_id == store_id,
                    SettlementStatement.statement_month == statement_month,
                    SettlementStatement.is_current.is_(True),
                )
                .with_for_update()
            )
            if statement is not None and statement.statement_status == 4:
                return statement
            if statement is None:
                basic_profile = session.scalar(
                    select(StoreFinanceProfile)
                    .where(
                        StoreFinanceProfile.store_id == store_id,
                        StoreFinanceProfile.profile_type == 1,
                        StoreFinanceProfile.is_current.is_(True),
                        StoreFinanceProfile.is_tombstone.is_(False),
                    )
                    .order_by(
                        StoreFinanceProfile.version_no.desc(),
                        StoreFinanceProfile.profile_id.desc(),
                    )
                    .limit(1)
                )
                statement = SettlementStatement(
                    statement_id=statement_id,
                    store_id=store_id,
                    statement_month=statement_month,
                    statement_status=1,
                    store_name_snapshot=store.store_name,
                    sap_code_snapshot=(
                        basic_profile.sap_code if basic_profile is not None else None
                    ),
                    store_snapshot_status="LIVE_CAPTURED",
                    store_snapshot_profile_id=(
                        basic_profile.profile_id if basic_profile is not None else None
                    ),
                )
                session.add(statement)
                session.flush()
            else:
                statement.statement_status = 1
                statement.locked_by = None
                statement.locked_at = None
                statement.lock_version = None
                session.execute(
                    delete(SettlementStatementEntry).where(
                        SettlementStatementEntry.statement_id == statement.statement_id
                    )
                )
                session.execute(
                    delete(SettlementStatementLine).where(
                        SettlementStatementLine.statement_id == statement.statement_id
                    )
                )
                session.flush()

            _apply_carryforward_sources(
                session,
                statement=statement,
                application_run_id=lock_run_id,
            )
            sources = _statement_sources(
                session, store_id=store_id, statement_month=statement_month
            )
            _assert_sources_unassigned(session, statement.statement_id, sources)
            grouped: dict[tuple[int, str, str], list[StatementSource]] = defaultdict(list)
            for source in sources:
                grouped[
                    (source.fee_direction, source.product_scope, source.product_type)
                ].append(source)

            for (direction, product_scope, product_type), line_sources in sorted(
                grouped.items()
            ):
                line_id = _stable_business_id(
                    "statement-line",
                    statement.statement_id,
                    str(direction),
                    product_scope,
                    product_type,
                )
                original_sources = [row for row in line_sources if row.source_type == 1]
                adjustment_sources = [row for row in line_sources if row.source_type == 2]
                original_base = sum(row.base_amount_cent for row in original_sources)
                adjustment_base = sum(
                    row.base_amount_cent for row in adjustment_sources
                )
                original_fee = sum(row.fee_amount_cent for row in original_sources)
                adjustment_fee = sum(
                    row.fee_amount_cent for row in adjustment_sources
                )
                session.add(
                    SettlementStatementLine(
                        statement_line_id=line_id,
                        statement_id=statement.statement_id,
                        fee_direction=direction,
                        product_scope=product_scope,
                        product_type=product_type,
                        original_entry_count=len(original_sources),
                        adjustment_entry_count=len(adjustment_sources),
                        original_base_cent=original_base,
                        adjustment_base_cent=adjustment_base,
                        net_base_cent=original_base + adjustment_base,
                        original_fee_cent=original_fee,
                        adjustment_fee_cent=adjustment_fee,
                        net_fee_cent=original_fee + adjustment_fee,
                    )
                )
                for source in line_sources:
                    session.add(
                        SettlementStatementEntry(
                            statement_entry_id=_stable_business_id(
                                "statement-entry",
                                str(source.source_type),
                                source.source_record_id,
                            ),
                            statement_id=statement.statement_id,
                            statement_line_id=line_id,
                            source_type=source.source_type,
                            source_record_id=source.source_record_id,
                            original_fee_result_id=source.original_fee_result_id,
                            coupon_id=source.coupon_id,
                            order_id=source.order_id,
                            fee_direction=source.fee_direction,
                            original_business_month=source.original_business_month,
                            statement_posting_month=source.posting_month,
                            product_scope=source.product_scope,
                            product_type=source.product_type,
                            base_amount_cent=source.base_amount_cent,
                            fee_amount_cent=source.fee_amount_cent,
                            rule_version=source.rule_version,
                            order_status_snapshot=source.order_status,
                            coupon_status_snapshot=source.coupon_status,
                            product_name_snapshot=source.product_name,
                            sku_id_snapshot=source.sku_id,
                            sku_name_snapshot=source.sku_name,
                            sale_channel_snapshot=source.sale_channel,
                            sale_store_id_snapshot=source.sale_store_id,
                            sale_store_snapshot=source.sale_store,
                            verify_store_id_snapshot=source.verify_store_id,
                            verify_store_snapshot=source.verify_store,
                            sale_time_snapshot=source.sale_time,
                            verify_time_snapshot=source.verify_time,
                            received_amount_cent_snapshot=source.received_amount_cent,
                            fee_rate_snapshot=source.fee_rate,
                            refund_at_snapshot=source.refund_at,
                            adjustment_type_snapshot=source.adjustment_type,
                        )
                    )
            session.flush()
            _apply_and_validate_statement_totals(session, statement)
            source_fingerprint = json.dumps(
                [
                    statement.statement_id,
                    [
                        [
                            row.source_type,
                            row.source_record_id,
                            row.base_amount_cent,
                            row.fee_amount_cent,
                        ]
                        for row in sources
                    ]
                ],
                ensure_ascii=False,
                separators=(",", ":"),
            )
            statement.statement_status = 4
            statement.locked_by = lock_run_id
            statement.locked_at = utcnow()
            statement.lock_version = (
                "lock-" + hashlib.sha256(source_fingerprint.encode("utf-8")).hexdigest()[:40]
            )
            session.flush()
    except Exception:
        _record_failure_issue(
            session,
            issue_type="settlement_statement_lock_failed",
            message="账单来源、汇总行与账单头一致性校验失败，未进入锁账状态。",
            order_id=None,
            coupon_id=None,
            source_run_id=lock_run_id,
            severity="error",
            raw_context={"store_id": store_id, "statement_month": statement_month},
        )
        raise
    assert statement is not None
    return statement


def _monthly_deferral_identity(source: SettlementCarryforwardSource) -> tuple[str, str, str]:
    if source.source_event_type == 1:
        prefix, operation = "deferred-monthly-refund", MONTHLY_DEFERRED_REFUND
    else:
        prefix, operation = "deferred-monthly-cancellation", MONTHLY_DEFERRED_CANCELLATION
    return (
        _stable_business_id(prefix, source.carryforward_source_id),
        _stable_business_id(f"{prefix}-audit", source.carryforward_source_id),
        operation,
    )


def _apply_carryforward_sources(
    session: Session,
    *,
    statement: SettlementStatement,
    application_run_id: str,
) -> None:
    candidates = list(
        session.scalars(
            select(SettlementCarryforwardSource)
            .where(
                SettlementCarryforwardSource.store_id == statement.store_id,
                SettlementCarryforwardSource.event_month < statement.statement_month,
            )
            .order_by(
                SettlementCarryforwardSource.occurred_at,
                SettlementCarryforwardSource.carryforward_source_id,
            )
            .with_for_update()
        )
    )
    for source in candidates:
        _, audit_id, operation = _monthly_deferral_identity(source)
        if session.scalar(select(FinanceOperationAudit.id).where(
            FinanceOperationAudit.audit_id == audit_id,
            FinanceOperationAudit.operation_type == operation,
            FinanceOperationAudit.result_status == 1,
        )) is not None:
            continue
        current_application = session.scalar(
            select(SettlementCarryforwardApplication).where(
                SettlementCarryforwardApplication.carryforward_source_id
                == source.carryforward_source_id,
                SettlementCarryforwardApplication.is_current.is_(True),
            )
        )
        if current_application is not None:
            _record_issue(
                session,
                issue_type="dual_fee_carryforward_application_idempotent",
                message="顺延来源已有当前有效应用，重复任务未再次入账。",
                order_id=source.order_id,
                coupon_id=source.coupon_id,
                source_run_id=application_run_id,
                raw_context={
                    "carryforward_source_id": source.carryforward_source_id,
                    "carryforward_application_id": (
                        current_application.carryforward_application_id
                    ),
                },
                identity_suffix=source.carryforward_source_id,
            )
            continue
        earlier_month = _first_unlocked_month_between(
            session,
            store_id=source.store_id,
            event_month=source.event_month,
            target_month=statement.statement_month,
        )
        if earlier_month is not None:
            _record_issue(
                session,
                issue_type="dual_fee_carryforward_waiting",
                message="顺延来源仍等待更早的可处理账期。",
                order_id=source.order_id,
                coupon_id=source.coupon_id,
                source_run_id=application_run_id,
                raw_context={
                    "carryforward_source_id": source.carryforward_source_id,
                    "earlier_unlocked_month": earlier_month,
                    "requested_month": statement.statement_month,
                },
                identity_suffix=source.carryforward_source_id,
            )
            continue
        original = session.scalar(
            select(SettlementFeeResult).where(
                SettlementFeeResult.fee_result_id == source.original_fee_result_id
            )
        )
        if original is None:
            _record_failure_issue(
                session,
                issue_type="dual_fee_carryforward_application_conflict",
                message="顺延来源缺少原始费用结果，禁止应用。",
                order_id=source.order_id,
                coupon_id=source.coupon_id,
                source_run_id=application_run_id,
                severity="error",
                raw_context={
                    "carryforward_source_id": source.carryforward_source_id,
                    "original_fee_result_id": source.original_fee_result_id,
                },
                identity_suffix=source.carryforward_source_id,
            )
            raise ValueError(
                "carryforward source has no original fee result: "
                f"{source.carryforward_source_id}"
            )
        latest_version = int(
            session.scalar(
                select(
                    func.coalesce(
                        func.max(
                            SettlementCarryforwardApplication.application_version
                        ),
                        0,
                    )
                ).where(
                    SettlementCarryforwardApplication.carryforward_source_id
                    == source.carryforward_source_id
                )
            )
            or 0
        )
        application_version = latest_version + 1
        adjustment_id = _stable_business_id(
            "carryforward-adjustment",
            source.carryforward_source_id,
            str(application_version),
        )
        session.add(
            SettlementFeeAdjustment(
                adjustment_id=adjustment_id,
                original_fee_result_id=source.original_fee_result_id,
                refund_event_id=source.refund_event_id,
                coupon_id=source.coupon_id,
                order_id=source.order_id,
                fee_direction=source.fee_direction,
                original_business_month=source.original_business_month,
                adjustment_posting_month=statement.statement_month,
                adjustment_type=source.adjustment_type,
                adjustment_base_cent=source.adjustment_base_cent,
                adjustment_fee_cent=source.adjustment_fee_cent,
                rule_version=source.rule_version,
                adjustment_reason=source.carryforward_reason,
                occurred_at=source.occurred_at,
                created_by=f"settlement:{application_run_id}",
            )
        )
        session.flush()
        application = SettlementCarryforwardApplication(
            carryforward_application_id=_stable_business_id(
                "carryforward-application",
                source.carryforward_source_id,
                str(application_version),
            ),
            carryforward_source_id=source.carryforward_source_id,
            target_statement_id=statement.statement_id,
            target_statement_version=statement.version_no,
            target_adjustment_id=adjustment_id,
            target_posting_month=statement.statement_month,
            application_version=application_version,
            is_current=True,
            applied_by=f"settlement:{application_run_id}",
            applied_at=utcnow(),
        )
        session.add(application)
        session.flush()
        _record_issue(
            session,
            issue_type="dual_fee_carryforward_applied",
            message="顺延来源已完整应用到下一可处理账期。",
            order_id=source.order_id,
            coupon_id=source.coupon_id,
            source_run_id=application_run_id,
            raw_context={
                "carryforward_source_id": source.carryforward_source_id,
                "carryforward_application_id": application.carryforward_application_id,
                "target_statement_id": statement.statement_id,
                "target_posting_month": statement.statement_month,
            },
            identity_suffix=source.carryforward_source_id,
        )


def materialize_deferred_monthly_adjustments(
    session: Session, *, month: str, store_ids: Iterable[str] | None = None,
) -> set[str]:
    """Apply verified refunds and cancellations to the next open month.

    A store awaiting an earlier open month remains unresolved. The source keeps
    the actual event month and the adjustment/audit identify the posting month.
    Only sources without a prior financial application may be posted.
    """
    if store_ids is not None:
        store_ids = tuple(sorted(set(store_ids)))
        if not store_ids:
            return set()
    source_model = SettlementCarryforwardSource
    applied = select(SettlementCarryforwardApplication.id).where(
        SettlementCarryforwardApplication.carryforward_source_id == source_model.carryforward_source_id,
        SettlementCarryforwardApplication.is_current.is_(True),
    ).exists()
    conditions = [
        source_model.event_month < month, ~applied,
        or_(source_model.source_event_type == 1,
            and_(source_model.source_event_type == 2, source_model.adjustment_type == 3)),
    ]
    if store_ids is not None:
        conditions.append(source_model.store_id.in_(store_ids))
    candidates = list(session.scalars(select(source_model).where(*conditions).order_by(
        source_model.store_id, source_model.event_month, source_model.carryforward_source_id,
    )))
    unresolved = set()
    for source in candidates:
        _lock_settlement_slot(session, source.store_id, month)
        session.scalar(select(source_model.id).where(source_model.id == source.id).with_for_update())
        adjustment_id, audit_id, operation = _monthly_deferral_identity(source)
        if session.scalar(select(FinanceOperationAudit.id).where(FinanceOperationAudit.audit_id == audit_id)) is not None:
            continue
        if session.scalar(select(SettlementCarryforwardApplication.id).where(
            SettlementCarryforwardApplication.carryforward_source_id == source.carryforward_source_id,
            SettlementCarryforwardApplication.is_current.is_(True),
        )) is not None:
            continue
        if (_is_fee_result_locked(session, store_id=source.store_id, month=month)
                or _first_unlocked_month_between(
                    session, store_id=source.store_id, event_month=source.event_month, target_month=month,
                )):
            unresolved.add(source.store_id)
            continue
        session.add(SettlementFeeAdjustment(
            adjustment_id=adjustment_id, original_fee_result_id=source.original_fee_result_id,
            refund_event_id=source.refund_event_id, coupon_id=source.coupon_id, order_id=source.order_id,
            fee_direction=source.fee_direction, original_business_month=source.original_business_month,
            adjustment_posting_month=month, adjustment_type=source.adjustment_type,
            adjustment_base_cent=source.adjustment_base_cent, adjustment_fee_cent=source.adjustment_fee_cent,
            rule_version=source.rule_version, adjustment_reason=source.carryforward_reason,
            occurred_at=source.occurred_at, created_by="settlement-worker",
        ))
        session.add(FinanceOperationAudit(
            audit_id=audit_id, operation_type=operation,
            target_type="SETTLEMENT_FEE_ADJUSTMENT", target_id=adjustment_id,
            operator_id="settlement-worker", operator_role=1,
            result_status=1, request_id=source.carryforward_source_id,
            after_snapshot={"source_id": source.carryforward_source_id,
                            "event_month": source.event_month, "posting_month": month,
                            "original_fee_result_id": source.original_fee_result_id},
        ))
        session.flush()
    return unresolved


def _first_unlocked_month_between(
    session: Session,
    *,
    store_id: str,
    event_month: str,
    target_month: str,
) -> str | None:
    month = _next_month_key(event_month)
    while month < target_month:
        if not _is_settlement_period_immutable(
            session,
            store_id=store_id,
            month=month,
        ):
            return month
        month = _next_month_key(month)
    return None


def _next_month_key(month: str) -> str:
    year, month_number = (int(part) for part in month.split("-", 1))
    if month_number == 12:
        return f"{year + 1:04d}-01"
    return f"{year:04d}-{month_number + 1:02d}"


def rebuild_dual_fee_projections(
    session: Session,
    *,
    projection_run_id: str,
    batch_size: int = 1000,
    progress_callback: Callable[[str, int, int | None], None] | None = None,
) -> StatementProjectionStats:
    if batch_size < 1 or batch_size > 10000:
        raise ValueError("batch_size must be between 1 and 10000")
    source_counts = {"processed": 0, "skipped": 0, "failed": 0}
    try:
        with session.begin_nested():
            return _rebuild_dual_fee_projections(
                session,
                projection_run_id=projection_run_id,
                batch_size=batch_size,
                source_counts=source_counts,
                progress_callback=progress_callback,
            )
    except Exception:
        source_counts["failed"] += 1
        _record_failure_issue(
            session,
            issue_type="dual_fee_projection_rebuild_failed",
            message="双费用投影重建失败，正式账期投影已回滚。",
            order_id=None,
            coupon_id=None,
            source_run_id=projection_run_id,
            severity="error",
            raw_context={"batch_size": batch_size, **source_counts},
        )
        raise


def _rebuild_dual_fee_projections(
    session: Session,
    *,
    projection_run_id: str,
    batch_size: int,
    source_counts: dict[str, int],
    progress_callback: Callable[[str, int, int | None], None] | None,
) -> StatementProjectionStats:
    projection_months = _projection_months(session)
    monthly_count = 0
    ranking_count = 0
    cumulative: dict[tuple[str, str, str], dict[str, int]] = defaultdict(
        lambda: {
            "sales_order_count": 0,
            "sales_amount_cent": 0,
            "verified_order_count": 0,
            "verified_amount_cent": 0,
            "promotion_net_fee_cent": 0,
            "management_net_fee_cent": 0,
        }
    )
    for month in projection_months:
        # Delete and rebuild one indexed month at a time. The nested transaction
        # keeps the public projection atomic while bounding locks and memory.
        session.execute(
            delete(AggStoreMonthlySettlement).where(
                AggStoreMonthlySettlement.month == month
            )
        )
        session.execute(
            delete(AggStoreRanking).where(AggStoreRanking.period_key == month)
        )
        monthly_rows: dict[tuple[str, str, str], dict[str, Any]] = {}
        for source in _projection_sources(
            session,
            posting_month=month,
            batch_size=batch_size,
            source_counts=source_counts,
            progress_callback=progress_callback,
        ):
            for product_scope, product_type in _projection_dimensions(
                source.product_scope, source.product_type
            ):
                key = (source.store_id, product_scope, product_type)
                row = monthly_rows.setdefault(key, _empty_monthly_projection())
                if source.source_type == 1 and source.fee_direction == PROMOTION_FEE:
                    row["sales_order_ids"].add(source.order_id)
                    row["sales_amount_cent"] += source.source_amount_cent
                    row["promotion_original_fee_cent"] += source.fee_amount_cent
                elif source.source_type == 1:
                    row["verified_order_ids"].add(source.order_id)
                    row["verified_amount_cent"] += source.source_amount_cent
                    row["management_original_fee_cent"] += source.fee_amount_cent
                elif source.fee_direction == PROMOTION_FEE:
                    row["promotion_adjustment_fee_cent"] += source.fee_amount_cent
                else:
                    row["management_adjustment_fee_cent"] += source.fee_amount_cent
                if source.fee_direction == PROMOTION_FEE:
                    row["promotion_base_cent"] += source.base_amount_cent
                else:
                    row["management_base_cent"] += source.base_amount_cent

        created_rows: list[AggStoreMonthlySettlement] = []
        for (store_id, product_scope, product_type), values in sorted(
            monthly_rows.items()
        ):
            statement = _locked_statement(session, store_id, month)
            promotion_original = values["promotion_original_fee_cent"]
            promotion_adjustment = values["promotion_adjustment_fee_cent"]
            management_original = values["management_original_fee_cent"]
            management_adjustment = values["management_adjustment_fee_cent"]
            row = AggStoreMonthlySettlement(
                month=month,
                store_id=store_id,
                product_scope=product_scope,
                product_type=product_type,
                sales_order_count=len(values["sales_order_ids"]),
                sales_amount_cent=values["sales_amount_cent"],
                verified_order_count=len(values["verified_order_ids"]),
                verified_amount_cent=values["verified_amount_cent"],
                promotion_base_cent=values["promotion_base_cent"],
                promotion_original_fee_cent=promotion_original,
                promotion_adjustment_fee_cent=promotion_adjustment,
                promotion_net_fee_cent=promotion_original + promotion_adjustment,
                management_base_cent=values["management_base_cent"],
                management_original_fee_cent=management_original,
                management_adjustment_fee_cent=management_adjustment,
                management_net_fee_cent=management_original + management_adjustment,
                statement_status=statement.statement_status if statement else 1,
                projection_run_id=projection_run_id,
                estimated_receivable_commission_cent=(
                    promotion_original + promotion_adjustment
                ),
                commissionable_total_cent=values["promotion_base_cent"],
                estimated_payable_commission_cent=(
                    management_original + management_adjustment
                ),
            )
            session.add(row)
            created_rows.append(row)
        session.flush()
        monthly_count += len(created_rows)
        if not created_rows:
            continue
        for row in created_rows:
            _add_target_ranking_row(
                session,
                period_type=1,
                period_key=month,
                store_id=row.store_id,
                product_scope=row.product_scope,
                product_type=row.product_type,
                sales_order_count=row.sales_order_count,
                sales_amount_cent=row.sales_amount_cent,
                verified_order_count=row.verified_order_count,
                verified_amount_cent=row.verified_amount_cent,
                promotion_net_fee_cent=row.promotion_net_fee_cent,
                management_net_fee_cent=row.management_net_fee_cent,
                projection_run_id=projection_run_id,
            )
            ranking_count += 1
            values = cumulative[(row.store_id, row.product_scope, row.product_type)]
            for field_name in values:
                values[field_name] += int(getattr(row, field_name))
        for (store_id, product_scope, product_type), values in sorted(
            cumulative.items()
        ):
            _add_target_ranking_row(
                session,
                period_type=2,
                period_key=month,
                store_id=store_id,
                product_scope=product_scope,
                product_type=product_type,
                projection_run_id=projection_run_id,
                **values,
            )
            ranking_count += 1
        session.flush()
    return StatementProjectionStats(
        monthly_count=monthly_count,
        ranking_count=ranking_count,
        processed_count=source_counts["processed"],
        skipped_count=source_counts["skipped"],
        failed_count=source_counts["failed"],
    )


def _projection_months(session: Session) -> list[str]:
    months: set[str] = set()
    month_queries = (
        select(SettlementStatement.statement_month).where(
            SettlementStatement.statement_status == 4
        ),
        select(SettlementFeeResult.original_business_month)
        .join(
            SettlementFeeResultCurrent,
            SettlementFeeResultCurrent.fee_result_id
            == SettlementFeeResult.fee_result_id,
        ),
        select(AggStoreMonthlySettlement.month),
        select(AggStoreRanking.period_key),
    )
    for query in month_queries:
        months.update(str(value) for value in session.scalars(query.distinct()))
    months.update(
        adjustment.adjustment_posting_month
        for adjustment in _active_fee_adjustments(session)
    )
    return sorted(month for month in months if month >= "2026-08")


def _active_fee_adjustments(
    session: Session,
    *,
    posting_month: str | None = None,
) -> list[SettlementFeeAdjustment]:
    """Return ordinary adjustments plus only the current version per carryforward."""

    applications = list(session.scalars(select(SettlementCarryforwardApplication)))
    versioned_adjustment_ids = {
        row.target_adjustment_id for row in applications
    }
    current_adjustment_ids = {
        row.target_adjustment_id for row in applications if row.is_current
    }
    query = select(SettlementFeeAdjustment)
    if posting_month is not None:
        query = query.where(
            SettlementFeeAdjustment.adjustment_posting_month == posting_month
        )
    return [
        adjustment
        for adjustment in session.scalars(query)
        if adjustment.adjustment_id not in versioned_adjustment_ids
        or adjustment.adjustment_id in current_adjustment_ids
    ]


def _statement_sources(
    session: Session, *, store_id: str, statement_month: str
) -> list[StatementSource]:
    sources: list[StatementSource] = []
    current_results = list(
        session.scalars(
            select(SettlementFeeResult)
            .join(
                SettlementFeeResultCurrent,
                SettlementFeeResultCurrent.fee_result_id
                == SettlementFeeResult.fee_result_id,
            )
            .where(
                SettlementFeeResult.original_business_month == statement_month
            )
        )
    )
    for result in current_results:
        result_store = (
            result.sale_store_id
            if result.fee_direction == PROMOTION_FEE
            else result.verify_store_id
        )
        if result_store == store_id:
            sources.append(_result_statement_source(session, result))
    adjustments = _active_fee_adjustments(
        session,
        posting_month=statement_month,
    )
    for adjustment in adjustments:
        original = session.scalar(
            select(SettlementFeeResult).where(
                SettlementFeeResult.fee_result_id
                == adjustment.original_fee_result_id
            )
        )
        if original is None:
            raise ValueError(
                f"adjustment has no original result: {adjustment.adjustment_id}"
            )
        result_store = (
            original.sale_store_id
            if adjustment.fee_direction == PROMOTION_FEE
            else original.verify_store_id
        )
        if result_store == store_id:
            sources.append(_adjustment_statement_source(session, adjustment, original))
    sources.sort(key=lambda row: (row.source_type, row.source_record_id))
    return sources


def _assert_sources_unassigned(
    session: Session, statement_id: str, sources: list[StatementSource]
) -> None:
    for source in sources:
        existing = session.scalar(
            select(SettlementStatementEntry).where(
                SettlementStatementEntry.source_type == source.source_type,
                SettlementStatementEntry.source_record_id == source.source_record_id,
            )
        )
        if existing is not None and existing.statement_id != statement_id:
            raise ValueError(
                "settlement source already belongs to another statement: "
                f"{source.source_type}/{source.source_record_id}"
            )


def _apply_and_validate_statement_totals(
    session: Session, statement: SettlementStatement
) -> None:
    lines = list(
        session.scalars(
            select(SettlementStatementLine).where(
                SettlementStatementLine.statement_id == statement.statement_id
            )
        )
    )
    entries = list(
        session.scalars(
            select(SettlementStatementEntry).where(
                SettlementStatementEntry.statement_id == statement.statement_id
            )
        )
    )
    line_by_id = {line.statement_line_id: line for line in lines}
    for line in lines:
        line_entries = [
            entry for entry in entries if entry.statement_line_id == line.statement_line_id
        ]
        original_entries = [entry for entry in line_entries if entry.source_type == 1]
        adjustment_entries = [entry for entry in line_entries if entry.source_type == 2]
        expected = (
            len(original_entries),
            len(adjustment_entries),
            sum(entry.base_amount_cent for entry in original_entries),
            sum(entry.base_amount_cent for entry in adjustment_entries),
            sum(entry.fee_amount_cent for entry in original_entries),
            sum(entry.fee_amount_cent for entry in adjustment_entries),
        )
        actual = (
            line.original_entry_count,
            line.adjustment_entry_count,
            line.original_base_cent,
            line.adjustment_base_cent,
            line.original_fee_cent,
            line.adjustment_fee_cent,
        )
        if actual != expected:
            raise ValueError(f"statement line source totals mismatch: {line.statement_line_id}")
        if line.net_base_cent != line.original_base_cent + line.adjustment_base_cent:
            raise ValueError(f"statement line base equation mismatch: {line.statement_line_id}")
        if line.net_fee_cent != line.original_fee_cent + line.adjustment_fee_cent:
            raise ValueError(f"statement line fee equation mismatch: {line.statement_line_id}")
    if any(entry.statement_line_id not in line_by_id for entry in entries):
        raise ValueError("statement entry has no matching line")

    promotion_lines = [line for line in lines if line.fee_direction == PROMOTION_FEE]
    management_lines = [line for line in lines if line.fee_direction == MANAGEMENT_FEE]
    statement.promotion_original_fee_cent = sum(
        line.original_fee_cent for line in promotion_lines
    )
    statement.promotion_adjustment_fee_cent = sum(
        line.adjustment_fee_cent for line in promotion_lines
    )
    statement.promotion_net_fee_cent = sum(line.net_fee_cent for line in promotion_lines)
    statement.management_original_fee_cent = sum(
        line.original_fee_cent for line in management_lines
    )
    statement.management_adjustment_fee_cent = sum(
        line.adjustment_fee_cent for line in management_lines
    )
    statement.management_net_fee_cent = sum(line.net_fee_cent for line in management_lines)
    if (
        statement.promotion_net_fee_cent
        != statement.promotion_original_fee_cent
        + statement.promotion_adjustment_fee_cent
        or statement.management_net_fee_cent
        != statement.management_original_fee_cent
        + statement.management_adjustment_fee_cent
    ):
        raise ValueError("statement head fee equation mismatch")


def _projection_sources(
    session: Session,
    *,
    posting_month: str,
    batch_size: int,
    source_counts: dict[str, int],
    progress_callback: Callable[[str, int, int | None], None] | None = None,
) -> Iterator[StatementSource]:
    def report_progress() -> None:
        current = source_counts["processed"] + source_counts["skipped"]
        if (
            progress_callback is not None
            and current % SETTLEMENT_REBUILD_PROGRESS_INTERVAL == 0
        ):
            progress_callback("rebuild_dual_fee_projections", current, None)

    locked_entries = session.execute(
        select(
            SettlementStatementEntry,
            SettlementStatement.store_id,
            SettlementFeeResult.source_amount_cent,
        )
        .join(
            SettlementStatement,
            SettlementStatement.statement_id
            == SettlementStatementEntry.statement_id,
        )
        .join(
            SettlementFeeResult,
            SettlementFeeResult.fee_result_id
            == SettlementStatementEntry.original_fee_result_id,
        )
        .where(
            SettlementStatement.statement_status == 4,
            SettlementStatement.is_current.is_(True),
            SettlementStatement.statement_month == posting_month,
        )
        .execution_options(yield_per=batch_size)
    )
    for entry, store_id, source_amount_cent in locked_entries:
        source_counts["processed"] += 1
        report_progress()
        yield StatementSource(
            source_type=entry.source_type,
            source_record_id=entry.source_record_id,
            original_fee_result_id=entry.original_fee_result_id,
            coupon_id=entry.coupon_id,
            order_id=entry.order_id,
            fee_direction=entry.fee_direction,
            original_business_month=entry.original_business_month,
            posting_month=entry.statement_posting_month,
            store_id=store_id,
            product_scope=entry.product_scope,
            product_type=entry.product_type,
            base_amount_cent=entry.base_amount_cent,
            fee_amount_cent=entry.fee_amount_cent,
            source_amount_cent=source_amount_cent,
            rule_version=entry.rule_version,
            order_status=entry.order_status_snapshot,
            coupon_status=entry.coupon_status_snapshot,
            product_name=entry.product_name_snapshot,
            sku_id=entry.sku_id_snapshot,
            sku_name=entry.sku_name_snapshot,
            sale_channel=entry.sale_channel_snapshot,
            sale_store_id=entry.sale_store_id_snapshot,
            sale_store=entry.sale_store_snapshot,
            verify_store_id=entry.verify_store_id_snapshot,
            verify_store=entry.verify_store_snapshot,
            sale_time=entry.sale_time_snapshot,
            verify_time=entry.verify_time_snapshot,
            received_amount_cent=entry.received_amount_cent_snapshot,
            fee_rate=entry.fee_rate_snapshot,
            refund_at=entry.refund_at_snapshot,
            adjustment_type=entry.adjustment_type_snapshot,
        )

    current_results = session.scalars(
        select(SettlementFeeResult)
        .join(
                SettlementFeeResultCurrent,
                SettlementFeeResultCurrent.fee_result_id
                == SettlementFeeResult.fee_result_id,
            )
        .where(SettlementFeeResult.original_business_month == posting_month)
        .execution_options(yield_per=batch_size)
    )
    locked_slot_cache: dict[str, bool] = {}
    for result in current_results:
        source = _result_statement_source(session, result)
        if source.store_id not in locked_slot_cache:
            locked_slot_cache[source.store_id] = (
                _locked_statement(session, source.store_id, posting_month) is not None
            )
        is_locked = locked_slot_cache[source.store_id]
        if is_locked:
            source_counts["skipped"] += 1
            report_progress()
            continue
        source_counts["processed"] += 1
        report_progress()
        yield source
    adjustments = session.execute(
        select(SettlementFeeAdjustment, SettlementFeeResult)
        .join(
            SettlementFeeResult,
            SettlementFeeResult.fee_result_id
            == SettlementFeeAdjustment.original_fee_result_id,
        )
        .join(
            SettlementFeeResultCurrent,
            or_(
                SettlementFeeResultCurrent.fee_result_id == SettlementFeeResult.fee_result_id,
                # An adjustment-only basis never replaces its frozen pointer.
                # Its postings remain authoritative while that anchor is current.
                SettlementFeeResultCurrent.fee_result_id == SettlementFeeResult.reverification_anchor_id,
            ),
        )
        .where(
            SettlementFeeAdjustment.adjustment_posting_month == posting_month,
            _active_adjustment_condition(),
        )
        .execution_options(yield_per=batch_size)
    )
    for adjustment, original in adjustments:
        source = _adjustment_statement_source(session, adjustment, original)
        if source.store_id not in locked_slot_cache:
            locked_slot_cache[source.store_id] = (
                _locked_statement(session, source.store_id, posting_month) is not None
            )
        is_locked = locked_slot_cache[source.store_id]
        if is_locked:
            source_counts["skipped"] += 1
            report_progress()
            continue
        source_counts["processed"] += 1
        report_progress()
        yield source


def _result_statement_source(session: Session, result: SettlementFeeResult) -> StatementSource:
    store_id = (
        result.sale_store_id
        if result.fee_direction == PROMOTION_FEE
        else result.verify_store_id
    )
    if not store_id:
        raise ValueError(f"fee result has no responsible store: {result.fee_result_id}")
    return StatementSource(
        source_type=1,
        source_record_id=result.fee_result_id,
        original_fee_result_id=result.fee_result_id,
        coupon_id=result.coupon_id,
        order_id=result.order_id,
        fee_direction=result.fee_direction,
        original_business_month=result.original_business_month,
        posting_month=result.original_business_month,
        store_id=store_id,
        product_scope=result.product_scope,
        product_type=result.product_type,
        base_amount_cent=result.fee_base_cent,
        fee_amount_cent=result.fee_amount_cent,
        source_amount_cent=result.source_amount_cent,
        rule_version=result.rule_version,
        **_statement_source_snapshots(session, result=result),
    )


def _adjustment_statement_source(
    session: Session, adjustment: SettlementFeeAdjustment, original: SettlementFeeResult
) -> StatementSource:
    store_id = (
        original.sale_store_id
        if adjustment.fee_direction == PROMOTION_FEE
        else original.verify_store_id
    )
    if not store_id:
        raise ValueError(
            f"adjustment original result has no responsible store: {adjustment.adjustment_id}"
        )
    return StatementSource(
        source_type=2,
        source_record_id=adjustment.adjustment_id,
        original_fee_result_id=adjustment.original_fee_result_id,
        coupon_id=adjustment.coupon_id,
        order_id=adjustment.order_id,
        fee_direction=adjustment.fee_direction,
        original_business_month=adjustment.original_business_month,
        posting_month=adjustment.adjustment_posting_month,
        store_id=store_id,
        product_scope=original.product_scope,
        product_type=original.product_type,
        base_amount_cent=adjustment.adjustment_base_cent,
        fee_amount_cent=adjustment.adjustment_fee_cent,
        source_amount_cent=0,
        rule_version=adjustment.rule_version,
        **_statement_source_snapshots(
            session,
            result=original,
            adjustment=adjustment,
        ),
    )


def _statement_source_snapshots(
    session: Session,
    *,
    result: SettlementFeeResult,
    adjustment: SettlementFeeAdjustment | None = None,
) -> dict[str, Any]:
    """Capture display facts once while assembling an immutable statement entry."""
    order = session.scalar(
        select(RawDouyinOrder).where(RawDouyinOrder.order_id == result.order_id)
    )
    product = session.scalar(
        select(DimSkuProductRule).where(DimSkuProductRule.sku_id == result.sku_id)
    )
    verify = (
        session.get(RawDouyinVerifyRecord, result.qualifying_verify_id)
        if result.qualifying_verify_id
        else None
    )
    if verify is not None and not _same_qualifying_verification(result, verify):
        verify = None
    coupon = session.scalar(
        select(RawDouyinOrderCoupon).where(
            RawDouyinOrderCoupon.coupon_id == result.coupon_id
        )
    )
    sale_store = (
        session.get(DimStore, result.sale_store_id)
        if result.sale_store_id is not None
        else None
    )
    verify_mapping = (
        _find_poi_mapping(session, verify.poi_id) if verify is not None else None
    )
    verify_store_id = result.qualifying_verify_store_id or result.verify_store_id or (
        verify_mapping.store_id if verify_mapping is not None else None
    )
    verify_store = (
        session.get(DimStore, verify_store_id)
        if verify_store_id is not None
        else None
    )
    return {
        "order_status": order.order_status_normalized if order is not None else None,
        "coupon_status": (
            coupon.coupon_status_normalized
            if coupon is not None
            else None
        ),
        "product_name": (
            product.product_name
            if product is not None
            else (order.product_name if order is not None else None)
        ),
        "sku_id": result.sku_id,
        "sku_name": product.sku_name if product is not None else None,
        "sale_channel": result.sale_channel_normalized,
        "sale_store_id": result.sale_store_id,
        "sale_store": sale_store.store_name if sale_store is not None else None,
        "verify_store_id": verify_store_id,
        "verify_store": result.qualifying_verify_store_name or (verify_store.store_name if verify_store is not None else None),
        "sale_time": order.sale_time if order is not None else None,
        "verify_time": result.qualifying_verify_time or (verify.verify_time if verify is not None else None),
        "received_amount_cent": result.source_amount_cent,
        "fee_rate": result.fee_rate,
        "refund_at": (
            (None if adjustment.adjustment_type == 4 else adjustment.occurred_at)
            if adjustment is not None
            else (coupon.coupon_refund_time if coupon is not None else None)
        ),
        "adjustment_type": adjustment.adjustment_type if adjustment is not None else None,
    }


def _locked_statement(
    session: Session, store_id: str, month: str
) -> SettlementStatement | None:
    return session.scalar(
        select(SettlementStatement).where(
            SettlementStatement.store_id == store_id,
            SettlementStatement.statement_month == month,
            SettlementStatement.statement_status == 4,
            SettlementStatement.is_current.is_(True),
        )
    )


def _is_settlement_period_immutable(
    session: Session,
    *,
    store_id: str,
    month: str,
) -> bool:
    if _locked_statement(session, store_id, month) is not None:
        return True
    promotion_invoice_fact = session.scalar(
        select(PromotionInvoiceAllocation.id).where(
            PromotionInvoiceAllocation.store_id == store_id,
            PromotionInvoiceAllocation.statement_month == month,
            PromotionInvoiceAllocation.is_current.is_(True),
        )
    )
    if promotion_invoice_fact is not None:
        return True
    management_invoice_fact = session.scalar(
        select(InvoiceRecord.id).where(
            InvoiceRecord.store_id == store_id,
            InvoiceRecord.statement_month == month,
            InvoiceRecord.is_current.is_(True),
        )
    )
    return management_invoice_fact is not None


def _projection_dimensions(
    product_scope: str, product_type: str
) -> tuple[tuple[str, str], ...]:
    return tuple(
        sorted(
            {
                ("all", "all"),
                ("all", product_type or "all"),
                (product_scope or "all", "all"),
                (product_scope or "all", product_type or "all"),
            }
        )
    )


def _empty_monthly_projection() -> dict[str, Any]:
    return {
        "sales_order_ids": set(),
        "sales_amount_cent": 0,
        "verified_order_ids": set(),
        "verified_amount_cent": 0,
        "promotion_base_cent": 0,
        "promotion_original_fee_cent": 0,
        "promotion_adjustment_fee_cent": 0,
        "management_base_cent": 0,
        "management_original_fee_cent": 0,
        "management_adjustment_fee_cent": 0,
    }


def _materialize_target_rankings(
    session: Session,
    monthly_rows: list[AggStoreMonthlySettlement],
    *,
    projection_run_id: str,
) -> int:
    ranking_count = 0
    for row in monthly_rows:
        _add_target_ranking_row(
            session,
            period_type=1,
            period_key=row.month,
            store_id=row.store_id,
            product_scope=row.product_scope,
            product_type=row.product_type,
            sales_order_count=row.sales_order_count,
            sales_amount_cent=row.sales_amount_cent,
            verified_order_count=row.verified_order_count,
            verified_amount_cent=row.verified_amount_cent,
            promotion_net_fee_cent=row.promotion_net_fee_cent,
            management_net_fee_cent=row.management_net_fee_cent,
            projection_run_id=projection_run_id,
        )
        ranking_count += 1

    cutoffs = sorted({row.month for row in monthly_rows if row.month >= "2026-08"})
    for cutoff in cutoffs:
        grouped: dict[tuple[str, str, str], dict[str, int]] = defaultdict(
            lambda: {
                "sales_order_count": 0,
                "sales_amount_cent": 0,
                "verified_order_count": 0,
                "verified_amount_cent": 0,
                "promotion_net_fee_cent": 0,
                "management_net_fee_cent": 0,
            }
        )
        for row in monthly_rows:
            if row.month < "2026-08" or row.month > cutoff:
                continue
            values = grouped[(row.store_id, row.product_scope, row.product_type)]
            for field_name in values:
                values[field_name] += int(getattr(row, field_name))
        for (store_id, product_scope, product_type), values in sorted(grouped.items()):
            _add_target_ranking_row(
                session,
                period_type=2,
                period_key=cutoff,
                store_id=store_id,
                product_scope=product_scope,
                product_type=product_type,
                projection_run_id=projection_run_id,
                **values,
            )
            ranking_count += 1
    session.flush()
    return ranking_count


def _add_target_ranking_row(
    session: Session,
    *,
    period_type: int,
    period_key: str,
    store_id: str,
    product_scope: str,
    product_type: str,
    sales_order_count: int,
    sales_amount_cent: int,
    verified_order_count: int,
    verified_amount_cent: int,
    promotion_net_fee_cent: int,
    management_net_fee_cent: int,
    projection_run_id: str,
) -> None:
    store = session.get(DimStore, store_id)
    session.add(
        AggStoreRanking(
            period_type=period_type,
            period_key=period_key,
            store_id=store_id,
            store_name=store.store_name if store else store_id,
            product_scope=product_scope,
            product_type=product_type,
            sales_order_count=sales_order_count,
            sales_amount_cent=sales_amount_cent,
            verified_order_count=verified_order_count,
            verified_amount_cent=verified_amount_cent,
            promotion_net_fee_cent=promotion_net_fee_cent,
            management_net_fee_cent=management_net_fee_cent,
            net_settlement_reference_cent=(
                promotion_net_fee_cent - management_net_fee_cent
            ),
            projection_run_id=projection_run_id,
            month=period_key,
            self_verify_income_cent=verified_amount_cent,
            effective_commission_income_cent=promotion_net_fee_cent,
        )
    )


def _match_owner(
    session: Session,
    order: RawDouyinOrder,
    coupon: RawDouyinOrderCoupon,
    *,
    source_run_id: str,
) -> OwnerAccountMatch | None:
    id_match = session.get(DimAwemeAccount, order.owner_account_id) if order.owner_account_id else None
    nickname_matches = _nickname_matches(session, order.owner_account_name)

    nickname_store_ids = sorted({account.store_id for account in nickname_matches if account.store_id})
    if len(nickname_store_ids) == 1:
        for account in nickname_matches:
            if account.store_id == nickname_store_ids[0]:
                return account

    if len(nickname_store_ids) > 1:
        _record_issue(
            session,
            issue_type="conflicting_owner_match",
            message="Owner nickname matched multiple accounts.",
            order_id=order.order_id,
            coupon_id=coupon.coupon_id,
            source_run_id=source_run_id,
            raw_context={
                "owner_account_name": order.owner_account_name,
                "account_ids": [account.account_id for account in nickname_matches],
                "store_ids": nickname_store_ids,
                "match_sources": sorted({account.match_source for account in nickname_matches}),
            },
        )
    else:
        _record_issue(
            session,
            issue_type="unmatched_owner",
            message="No owner account matched by owner nickname.",
            order_id=order.order_id,
            coupon_id=coupon.coupon_id,
            source_run_id=source_run_id,
            raw_context={
                "owner_account_id": order.owner_account_id,
                "owner_account_name": order.owner_account_name,
                "id_store_id": id_match.store_id if id_match else None,
            },
        )
    return None


def _nickname_matches(
    session: Session,
    nickname: str | None,
    *,
    raw_bindings: list[RawAwemeBinding] | None = None,
) -> list[OwnerAccountMatch]:
    if not nickname:
        return []
    matches: dict[tuple[str, str | None], OwnerAccountMatch] = {}
    if raw_bindings is None:
        raw_bindings = list(
            session.scalars(select(RawAwemeBinding).where(RawAwemeBinding.douyin_nickname == nickname))
        )
    for binding in raw_bindings:
        if not binding.account_id or not _is_active_binding_status(binding.binding_status):
            continue
        matches[(binding.account_id, binding.account_id)] = OwnerAccountMatch(
            account_id=binding.account_id,
            store_id=binding.account_id,
            binding_status=binding.binding_status,
        )
    return list(matches.values())


def _resolve_dual_fee_sale_account(
    session: Session, order: RawDouyinOrder
) -> OwnerAccountMatch | None:
    # Business reads retain the caller's autoflush policy for pending sources.
    return _diagnose_dual_fee_sale_account(session, order).match


def diagnose_dual_fee_sale_account(
    session: Session, order: RawDouyinOrder,
) -> DualFeeSaleAccountDiagnostic:
    """Read the ordinary resolver's result and evaluated evidence without writes.

    This does not apply coupon-specific historical decisions or grant fee
    eligibility. Existing hard guards precede the exact OpenAPI UID/interval
    fallback. It never changes current account bindings. The caller
    must supply the intended source observation for an offline historical audit.
    """
    with session.no_autoflush:
        return _diagnose_dual_fee_sale_account(session, order)


def _diagnose_dual_fee_sale_account(
    session: Session, order: RawDouyinOrder,
    *, ignore_proven_personal_aliases: bool = False,
) -> DualFeeSaleAccountDiagnostic:
    """Resolve order identity across UID and backend binding ID namespaces.

    Reuse the legacy exact-nickname binding evidence, never product ownership.
    A known invalid account or conflicting store evidence must not be bypassed
    by falling back to a nickname. Binding date bounds apply to the sale date
    for both fee directions, not the later verification date.
    """
    sale_date = _business_date(_first_datetime(order.sale_time, order.pay_time))
    direct_evidence: dict[str, Any] | None = None
    binding_evidence: list[dict[str, Any]] = []
    candidate_evidence: list[dict[str, Any]] = []
    valid_matches: dict[str, OwnerAccountMatch] = {}

    def outcome(
        reason_code: str, failure_node: str | None,
        match: OwnerAccountMatch | None = None,
        failure_evidence: dict[str, Any] | None = None,
    ) -> DualFeeSaleAccountDiagnostic:
        return DualFeeSaleAccountDiagnostic(
            match=match, reason_code=reason_code, failure_node=failure_node,
            failure_evidence=failure_evidence,
            sale_date=sale_date, direct_account=direct_evidence,
            raw_bindings=tuple(binding_evidence), candidates=tuple(candidate_evidence),
            valid_store_ids=tuple(sorted(valid_matches)),
        )

    def account_failure(account: DimAwemeAccount) -> str | None:
        if not _is_active_dual_fee_binding_status(account.binding_status):
            return "binding_inactive"
        if account.valid_from is not None:
            if sale_date is None:
                return "sale_date_missing"
            if account.valid_from > sale_date:
                return "binding_before_valid_from"
        if account.valid_to is not None:
            if sale_date is None:
                return "sale_date_missing"
            if sale_date > account.valid_to:
                return "binding_after_valid_to"
        return None

    def account_evidence(account: DimAwemeAccount) -> dict[str, Any]:
        return {
            "account_id": account.account_id,
            "store_id": account.store_id,
            "binding_status": account.binding_status,
            "valid_from": account.valid_from.isoformat() if account.valid_from else None,
            "valid_to": account.valid_to.isoformat() if account.valid_to else None,
        }

    owner_id = _first_text(order.owner_account_id)
    direct = session.get(DimAwemeAccount, owner_id) if owner_id else None
    if direct is not None:
        direct_evidence = account_evidence(direct)
        failure = account_failure(direct)
        if failure is not None:
            return outcome(f"direct_{failure}", "direct_account_validity")
    if direct is not None and direct.store_id:
        direct_store = session.get(DimStore, direct.store_id)
        if direct_store is None or not direct_store.is_active:
            return outcome(
                "direct_store_missing" if direct_store is None else "direct_store_inactive",
                "direct_store",
            )

    raw_bindings = list(session.scalars(
        select(RawAwemeBinding).where(
            RawAwemeBinding.douyin_nickname == order.owner_account_name
        )
    )) if order.owner_account_name else []
    exact_personal_guard_match = None
    if ignore_proven_personal_aliases:
        # Only an independently validated exact UID + sale-time interval may
        # exclude a different personal-account nickname alias. Unknown types,
        # same-ID contradictions and real multi-store conflicts remain guards.
        exact = _diagnose_openapi_interval_sale_account(
            session, order, legacy=outcome("no_valid_store", "unique_valid_store"),
        )
        if exact.match is not None:
            exact_personal_guard_match = exact.match
            raw_bindings = [binding for binding in raw_bindings if not (
                binding.account_id != owner_id
                and str((binding.raw_payload or {}).get("账号类型")
                        or (binding.raw_payload or {}).get("account_type") or "").strip()
                    in {"个人号", "个人账号"}
            )]
    # Backend exports include status in the row key and retain earlier rows.
    # Do not let a retained ACTIVE row resurrect the same unbound identity.
    # POI, Douyin ID and account type distinguish unrelated binding records.
    statuses: dict[tuple[str, str | None, str | None, str | None], set[bool]] = {}
    for binding in raw_bindings:
        if not binding.account_id:
            continue
        payload = binding.raw_payload or {}
        account_type = _first_text(*(
            str(value) if value is not None else None
            for value in (payload.get("账号类型"), payload.get("account_type"))
        ))
        identity = (
            binding.account_id, binding.douyin_id, binding.poi_id,
            account_type,
        )
        binding_evidence.append({
            "binding_key": binding.binding_key,
            "account_id": binding.account_id,
            "douyin_id": binding.douyin_id,
            "poi_id": binding.poi_id,
            "account_type": account_type,
            "binding_status": binding.binding_status,
            "is_active": _is_active_dual_fee_binding_status(binding.binding_status),
        })
        statuses.setdefault(identity, set()).add(
            _is_active_dual_fee_binding_status(binding.binding_status)
        )
    for identity, values in statuses.items():
        identity_evidence = {
            "account_id": identity[0], "douyin_id": identity[1],
            "poi_id": identity[2], "account_type": identity[3],
            "active_values": sorted(values),
        }
        if direct is not None and identity[0] == direct.account_id and False in values:
            return outcome(
                "direct_identity_has_inactive_binding", "binding_identity_statuses",
                failure_evidence=identity_evidence,
            )
        if len(values) > 1:
            conflict_store = session.get(DimStore, identity[0])
            if conflict_store is not None and conflict_store.is_active:
                return outcome(
                    "binding_identity_status_conflict", "binding_identity_statuses",
                    failure_evidence=identity_evidence,
                )
    if direct is not None:
        direct_statuses = {
            status for identity, values in statuses.items()
            if identity[0] == direct.store_id
            for status in values
        }
        if direct_statuses == {False}:
            return outcome(
                "direct_store_bindings_inactive", "direct_store_binding_statuses",
                failure_evidence={"store_id": direct.store_id, "active_values": [False]},
            )

    candidates = _nickname_matches(
        session, order.owner_account_name,
        raw_bindings=[binding for binding in raw_bindings
                      if _is_active_dual_fee_binding_status(binding.binding_status)],
    )
    if exact_personal_guard_match is not None:
        # Removing a proven personal alias must not hide another remaining
        # unknown-type or genuinely conflicting store candidate.
        candidates.append(exact_personal_guard_match)
    if direct is not None and direct.store_id:
        candidates.append(OwnerAccountMatch(
            account_id=direct.account_id,
            store_id=direct.store_id,
            binding_status=direct.binding_status,
            match_source="dim_aweme_accounts",
        ))

    for candidate in candidates:
        evidence: dict[str, Any] = {
            "account_id": candidate.account_id,
            "store_id": candidate.store_id,
            "binding_status": candidate.binding_status,
            "match_source": candidate.match_source,
        }
        candidate_evidence.append(evidence)
        if not candidate.store_id:
            evidence["reason_code"] = "candidate_store_id_missing"
            continue
        store = session.get(DimStore, candidate.store_id)
        if store is None or not store.is_active:
            evidence["reason_code"] = (
                "candidate_store_missing" if store is None else "candidate_store_inactive"
            )
            continue
        account = session.get(DimAwemeAccount, candidate.account_id)
        if account is not None:
            evidence["account"] = account_evidence(account)
            failure = account_failure(account)
            if failure is not None:
                evidence["reason_code"] = f"candidate_{failure}"
                return outcome(f"candidate_{failure}", "candidate_account_validity")
            if account.store_id and account.store_id != candidate.store_id:
                evidence["reason_code"] = "candidate_store_conflict"
                return outcome("candidate_store_conflict", "candidate_store_consistency")
        evidence["reason_code"] = "valid_candidate"
        valid_matches[candidate.store_id] = candidate

    if len(valid_matches) == 1:
        return outcome("resolved", None, next(iter(valid_matches.values())))
    if valid_matches:
        return outcome("multiple_valid_stores", "unique_valid_store")
    return _diagnose_openapi_interval_sale_account(
        session, order, legacy=outcome("no_valid_store", "unique_valid_store"),
    )


def _openapi_source_identifier(value: Any) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    return str(value).strip() or None


def _exact_monthly_sale_match(
    session: Session, order: RawDouyinOrder, diagnostic: DualFeeSaleAccountDiagnostic,
) -> OwnerAccountMatch | None:
    """A selected nickname can corroborate an exact ID or interval, never replace it."""
    match = diagnostic.match
    if match is None:
        return None
    if match.match_source == "dim_aweme_accounts" and match.account_id == order.owner_account_id:
        payload = order.raw_payload or {}
        for field in ("sale_info", "order_sale_info"):
            sale = payload.get(field)
            if isinstance(sale, dict) and sale.get("transfer_uid") and not payload.get("owner_account_id"):
                return None
        return match
    exact = _diagnose_openapi_interval_sale_account(session, order, legacy=diagnostic).match
    if (exact is not None and exact.match_source == "openapi_binding_interval"
            and exact.store_id == match.store_id):
        return exact
    return None


def _openapi_binding_epoch(value: Any) -> datetime | None:
    """Parse complete positive epoch seconds/milliseconds without float rounding."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        raw = value
    elif (isinstance(value, str) and len(value) <= 20
          and value.isascii() and value.isdigit()):
        raw = int(value)
    else:
        return None
    if raw <= 0:
        return None
    seconds, milliseconds = divmod(raw, 1000) if raw >= 100_000_000_000 else (raw, 0)
    try:
        return datetime.fromtimestamp(seconds, tz=timezone.utc) + timedelta(milliseconds=milliseconds)
    except (OverflowError, OSError, ValueError):
        return None


def _diagnose_openapi_interval_sale_account(
    session: Session, order: RawDouyinOrder, *, legacy: DualFeeSaleAccountDiagnostic,
) -> DualFeeSaleAccountDiagnostic:
    """Use one exact craftsman source interval only after legacy candidates fail.

    Collector identity and payload fields distinguish craftsman OpenAPI records
    from backend account IDs. Status 2/105 is successful; status 5 is historical
    only with a complete covering interval. Status 106 and all others fail.
    No current bindings, permissions, dates or fee facts are changed here.
    """
    owner_id = _first_text(order.owner_account_id)
    if owner_id is None:
        return legacy
    exact_bindings = list(session.scalars(select(RawAwemeBinding).where(
        RawAwemeBinding.account_id == owner_id,
    )))
    bindings = [binding for binding in exact_bindings if (
        isinstance(binding.raw_payload, Mapping) and "craftsman_uid" in binding.raw_payload
    )]
    if not bindings:
        return legacy

    evidence: list[dict[str, Any]] = []
    matches: list[OwnerAccountMatch] = []
    facts: dict[tuple[str, str, str, datetime, datetime, str], OwnerAccountMatch] = {}
    first_failure: dict[str, Any] | None = None
    sale_time = _first_datetime(order.sale_time, order.pay_time)
    at = _as_utc(sale_time) if sale_time is not None else None
    for binding in bindings:
        payload = binding.raw_payload
        status = _openapi_source_identifier(payload.get("bind_status"))
        source_poi = _openapi_source_identifier(payload.get("poi_id"))
        source_uid = _openapi_source_identifier(payload.get("craftsman_uid"))
        row: dict[str, Any] = {
            "binding_key": binding.binding_key, "account_id": binding.account_id,
            "craftsman_uid": source_uid, "poi_id": binding.poi_id,
            "binding_status": binding.binding_status, "source_bind_status": status,
            "match_source": "craftsman_openapi_exact_uid",
        }
        evidence.append(row)

        def reject(reason: str) -> None:
            nonlocal first_failure
            row["reason_code"] = reason
            if first_failure is None:
                first_failure = dict(row)

        expected_key = ":".join(part or "-" for part in (
            binding.account_id, binding.douyin_id, binding.poi_id,
        ))
        if binding.binding_key != expected_key or "bind_status" not in payload:
            reject("openapi_source_unverified")
            continue
        settlement_id = _openapi_source_identifier(payload.get("account_id_for_settlement"))
        if (source_uid != owner_id or binding.account_id != owner_id
                or source_poi is None or source_poi in {"0", "-1"}
                or source_poi != binding.poi_id
                or (settlement_id is not None and settlement_id != owner_id)):
            reject("openapi_source_identity_mismatch")
            continue
        if status != _openapi_source_identifier(binding.binding_status):
            reject("openapi_source_status_mismatch")
            continue
        if status not in {"2", "105", "5"}:
            reject("openapi_binding_status_ineligible")
            continue
        if at is None:
            reject("openapi_sale_time_missing")
            continue
        raw_start, raw_end = payload.get("bind_start_time"), payload.get("bind_end_time")
        if raw_start in (None, "") or raw_end in (None, ""):
            reject("openapi_interval_missing")
            continue
        start, end = _openapi_binding_epoch(raw_start), _openapi_binding_epoch(raw_end)
        if start is None or end is None or start > end:
            reject("openapi_interval_invalid")
            continue
        row.update({"interval_start": start.isoformat(), "interval_end": end.isoformat()})
        if not start <= at <= end:
            reject("openapi_sale_outside_interval")
            continue
        stores = sorted(set(session.scalars(select(DimStorePoiMapping.store_id).where(
            DimStorePoiMapping.poi_id == source_poi,
        ))))
        row["mapped_store_ids"] = stores
        if len(stores) != 1:
            reject("openapi_poi_mapping_ambiguous" if stores else "openapi_poi_mapping_missing")
            continue
        store = session.get(DimStore, stores[0])
        if store is None or not store.is_active:
            reject("openapi_store_inactive")
            continue
        row["reason_code"] = "valid_openapi_candidate"
        match = OwnerAccountMatch(
            account_id=owner_id, store_id=store.store_id, binding_status=binding.binding_status,
            match_source="openapi_binding_interval",
        )
        # The collector retains old Douyin aliases as different row keys. Only
        # fully validated, identical canonical facts may share one resolution.
        # Different status, interval or POI stays a separate competing fact.
        fact = (owner_id, source_poi, status, start, end, store.store_id)
        row["canonical_fact_sha256"] = hashlib.sha256(json.dumps(
            (owner_id, source_poi, status, start.isoformat(), end.isoformat(), store.store_id),
            ensure_ascii=False, separators=(",", ":"),
        ).encode("utf-8")).hexdigest()
        matches.append(match)
        facts.setdefault(fact, match)

    store_ids = tuple(sorted({match.store_id for match in matches if match.store_id}))
    if first_failure is not None:
        reason, failure_evidence = first_failure["reason_code"], first_failure
    elif len(store_ids) > 1:
        reason, failure_evidence = "openapi_multiple_stores", {"store_ids": list(store_ids)}
    elif len(facts) != 1:
        reason, failure_evidence = "openapi_multiple_bindings", {
            "binding_count": len(matches), "distinct_fact_count": len(facts),
        }
    else:
        return replace(
            legacy, match=next(iter(facts.values())), reason_code="resolved_openapi_binding_interval",
            failure_node=None, failure_evidence=None, openapi_bindings=tuple(evidence),
            valid_store_ids=store_ids,
        )
    return replace(
        legacy, reason_code=reason, failure_node="openapi_exact_uid_interval",
        failure_evidence=failure_evidence, openapi_bindings=tuple(evidence), valid_store_ids=store_ids,
    )


def _is_active_dual_fee_binding_status(status: str | None) -> bool:
    # Keep legacy matching unchanged; dual fees also honor the exporter's
    # explicit pending/reviewing exclusion.
    return _is_active_binding_status(status) and _normalized(status) not in {
        "pending", "reviewing",
    }


def _is_active_binding_status(status: str | None) -> bool:
    return _normalized(status) not in INACTIVE_BINDING_STATUSES


def _is_non_commission_owner_account(session: Session, owner_account_name: str | None) -> bool:
    normalized = normalize_owner_account_name(owner_account_name)
    if not normalized:
        return False
    rule = session.get(DimNonCommissionOwnerAccount, normalized)
    return bool(rule and rule.is_active)


def _select_valid_verify_record(
    session: Session, coupon_id: str, *, refresh_source: bool = False,
) -> RawDouyinVerifyRecord | None:
    records = list(
        session.scalars(
            select(RawDouyinVerifyRecord)
            .where(RawDouyinVerifyRecord.coupon_id == coupon_id)
            .execution_options(populate_existing=refresh_source)
        )
    )
    records.sort(
        key=lambda record: (
            _as_utc(record.verify_time) if record.verify_time else datetime.min.replace(tzinfo=timezone.utc),
            record.verify_id,
        ),
        reverse=True,
    )
    valid_records = [
        record
        for record in records
        if _normalized(record.verify_status) in VALID_VERIFY_STATUSES
        and record.cancel_time is None
        and record.verify_time is not None
    ]
    if valid_records:
        return valid_records[0]
    return None


def _accounting_month_bounds(month: str) -> tuple[datetime, datetime]:
    return tuple(
        datetime.fromisoformat(f"{key}-01").replace(tzinfo=SHANGHAI).astimezone(timezone.utc)
        for key in (month, _next_month_key(month))
    )


def _verification_status_expression():
    return func.lower(func.trim(func.coalesce(RawDouyinVerifyRecord.verify_status, "")))


def _outside_standalone_month(session: Session, month: str) -> bool:
    approved_month = session.info.get(STANDALONE_CLOSE_SESSION_KEY)
    return approved_month is not None and month != approved_month


def _monthly_cancellation_condition(month: str, *, standalone: bool = False):
    """Known occurrence or a recently observed prior cancellation."""
    start, end = _accounting_month_bounds(month)
    record = RawDouyinVerifyRecord
    observed_change = select(JobImpact.entity_key).where(
        JobImpact.entity_type == "verify", JobImpact.created_at >= start,
        JobImpact.new_values_json["verify_status_normalized"].as_string() == "cancelled",
    )
    recent = or_(record.source_observed_at >= start, record.verify_id.in_(observed_change))
    occurrence_start = record.cancel_time >= start
    if not standalone:
        occurrence_start = or_(occurrence_start, recent)
    return or_(
        and_(record.cancel_time < end, occurrence_start),
        and_(record.cancel_time.is_(None), _verification_status_expression().in_(sorted(CANCELLED_VERIFY_STATUSES)),
             record.verify_time < end, recent),
    )


def select_coupon_ids_for_monthly_cancellations(session: Session, month: str) -> tuple[str, ...]:
    standalone = session.info.get(STANDALONE_CLOSE_SESSION_KEY) == month
    return tuple(session.scalars(select(RawDouyinVerifyRecord.coupon_id).where(
        RawDouyinVerifyRecord.coupon_id.is_not(None), _monthly_cancellation_condition(month, standalone=standalone),
    ).distinct().order_by(RawDouyinVerifyRecord.coupon_id)))


def _cancelled_record_has_verified_basis(session: Session, record: RawDouyinVerifyRecord) -> bool:
    if record.verify_time is None or record.cancel_time is None or (
        _as_utc(record.cancel_time) < _as_utc(record.verify_time)
    ):
        return False
    if _normalized(record.verify_status) in VALID_VERIFY_STATUSES:
        return True
    # The current raw record may replace its prior state. Exact source impact
    # snapshots prove the same coupon, POI and timestamp was already verified.
    impacts = session.execute(select(JobImpact.old_values_json, JobImpact.new_values_json).where(
        JobImpact.entity_type == "verify", JobImpact.entity_key == record.verify_id,
        or_(JobImpact.old_values_json["verify_status_normalized"].as_string() == "verified",
            JobImpact.new_values_json["verify_status_normalized"].as_string() == "verified"),
    ).order_by(JobImpact.id.desc()).limit(64))
    for old, new in impacts:
        for snapshot in (old, new):
            if (snapshot.get("verify_status_normalized") != "verified" or snapshot.get("cancel_time") is not None
                    or snapshot.get("coupon_id") != record.coupon_id or snapshot.get("poi_id") != record.poi_id):
                continue
            value = snapshot.get("verify_time")
            if not isinstance(value, str):
                continue
            try:
                observed_verify = _as_utc(datetime.fromisoformat(value))
            except ValueError:
                continue
            if observed_verify == _as_utc(record.verify_time):
                return True
    return False


def _cancellation_source_matches(
    record: RawDouyinVerifyRecord, start: datetime, end: datetime,
) -> bool:
    """Match a cancellation to the exact source event and allowed time window."""
    from apps.worker.collectors.normalizers import first, source_datetime, text as source_text

    if record.verify_time is None or record.cancel_time is None or not record.source_run_id:
        return False
    verify_time, cancel_time = _as_utc(record.verify_time), _as_utc(record.cancel_time)
    if not start <= verify_time <= cancel_time < end:
        return False
    raw = record.raw_payload or {}
    return (
        source_text(first(raw, "verify_id", "id")) == record.verify_id
        and source_text(first(raw, "coupon_id", "certificate_id", "code")) == record.coupon_id
        and source_datetime(raw.get("verify_time")) == verify_time
        and source_datetime(raw.get("cancel_time")) == cancel_time
    )


def _possibly_before_cutoff(verify_time: datetime | None, cancel_time: datetime | None, end: datetime) -> bool:
    return verify_time is None or verify_time < end or (cancel_time is not None and cancel_time < end)


def _moved_verification_impact_condition(start: datetime, end: datetime):
    """Find prior coupon links for the month's unbooked cancellation candidates."""
    raw = RawDouyinVerifyRecord
    cancelled_coupons = select(raw.coupon_id).where(
        raw.coupon_id.is_not(None), raw.verify_time >= start,
        raw.verify_time <= raw.cancel_time, raw.cancel_time < end,
    ).distinct()
    old_coupon = JobImpact.old_values_json["coupon_id"].as_string()
    new_coupon = JobImpact.new_values_json["coupon_id"].as_string()
    return and_(
        JobImpact.entity_type == "verify", old_coupon.in_(cancelled_coupons),
        old_coupon.is_distinct_from(new_coupon),
    )


def _moved_verification_history(session: Session, coupon_id: str, start: datetime, end: datetime):
    cache_key = (session.get_transaction(), start, end)
    cached = session.info.get("monthly_moved_verification_history")
    if cached is None or cached[0] != cache_key:
        impacts_by_coupon = defaultdict(list)
        for verify_id, snapshot in session.execute(select(JobImpact.entity_key, JobImpact.old_values_json).where(
            _moved_verification_impact_condition(start, end),
        )):
            impacts_by_coupon[snapshot["coupon_id"]].append((verify_id, snapshot))
        cached = (cache_key, impacts_by_coupon)
        session.info["monthly_moved_verification_history"] = cached
    return cached[1].get(coupon_id, ())


def _has_overwritten_verification(
    session: Session, coupon_id: str, current_events: list[RawDouyinVerifyRecord],
    start: datetime, end: datetime,
) -> bool:
    from apps.worker.collectors.normalizers import source_datetime

    current_times = {
        event.verify_id: _as_utc(event.verify_time) if event.verify_time is not None else None
        for event in current_events
    }
    changes = session.execute(select(JobImpact.entity_key, JobImpact.old_values_json, JobImpact.new_values_json).where(
        JobImpact.entity_type == "verify", JobImpact.entity_key.in_(current_times),
    ))
    in_place = ((verify_id, snapshot) for verify_id, previous, current in changes for snapshot in (previous, current))
    for verify_id, snapshot in chain(in_place, _moved_verification_history(session, coupon_id, start, end)):
        if not snapshot or snapshot.get("coupon_id") != coupon_id:
            continue
        verify_time = source_datetime(snapshot.get("verify_time"))
        if verify_time is not None and verify_time == current_times.get(verify_id):
            continue
        cancel_time = source_datetime(snapshot.get("cancel_time"))
        if _possibly_before_cutoff(verify_time, cancel_time, end):
            return True
    return False


def _unbooked_same_month_cancellation(
    session: Session, record: RawDouyinVerifyRecord, month: str, *, retained_verify: RawDouyinVerifyRecord | None = None,
) -> bool:
    """Certify every unbooked cancellation, preserving a proven later redemption."""
    start, end = _accounting_month_bounds(month)
    if not record.coupon_id or not _cancellation_source_matches(record, start, end):
        return False
    fee_history = select(SettlementFeeResult.fee_result_id).where(
        SettlementFeeResult.coupon_id == record.coupon_id,
    )
    retained_id = None
    latest_allowed_cancellation = end
    if (retained_verify is not None and retained_verify.coupon_id == record.coupon_id
            and retained_verify.verify_time is not None and retained_verify.cancel_time is None
            and record.cancel_time is not None
            and _normalized(retained_verify.verify_status) in VALID_VERIFY_STATUSES
            and _as_utc(record.cancel_time) < _as_utc(retained_verify.verify_time) < end):
        retained_id = retained_verify.verify_id
        latest_allowed_cancellation = _as_utc(retained_verify.verify_time)
        fee_history = fee_history.where(or_(
            SettlementFeeResult.qualifying_verify_id.is_distinct_from(retained_verify.verify_id),
            SettlementFeeResult.qualifying_verify_time.is_distinct_from(retained_verify.verify_time),
        ))
    fee_adjustment = select(SettlementFeeAdjustment.adjustment_id).where(
        SettlementFeeAdjustment.coupon_id == record.coupon_id,
    ).exists()
    if session.scalar(select(or_(fee_history.exists(), fee_adjustment))):
        return False
    events = list(session.scalars(select(RawDouyinVerifyRecord).where(
        RawDouyinVerifyRecord.coupon_id == record.coupon_id,
    )))
    ignored_ids = {record.verify_id, retained_id}
    alternates = [
        event for event in events if event.verify_id not in ignored_ids and _possibly_before_cutoff(
            _as_utc(event.verify_time) if event.verify_time is not None else None,
            _as_utc(event.cancel_time) if event.cancel_time is not None else None,
            end,
        )
    ]
    if not all(_cancellation_source_matches(event, start, latest_allowed_cancellation) for event in alternates):
        return False
    return not _has_overwritten_verification(session, record.coupon_id, events, start, end)


def _record_unbooked_cancellation(
    session: Session, run_id: str, coupon: RawDouyinOrderCoupon, record: RawDouyinVerifyRecord,
    directions: tuple[int, ...], *, retained_verify: RawDouyinVerifyRecord | None = None,
) -> None:
    context = {
        "verify_id": record.verify_id, "verify_poi_id": record.poi_id,
        "verify_time": _as_utc(record.verify_time).isoformat(),
        "cancel_time": _as_utc(record.cancel_time).isoformat(),
    }
    if retained_verify is not None and retained_verify.verify_id != record.verify_id:
        context["retained_verify_id"] = retained_verify.verify_id
    _block_dual_fee(
        session, run_id, coupon, None, SAME_MONTH_UNBOOKED_CANCELLATION_ISSUE,
        "核销和撤核发生在同一账期且该次核销从未入账，该次核销不计费用。",
        directions=directions, severity="info", context=context,
    )


def _monthly_verify_for_close(
    session: Session, coupon_id: str, month: str,
) -> tuple[RawDouyinVerifyRecord | None, RawDouyinVerifyRecord | None]:
    """Read a dated qualifying verify and any later closure evidence separately."""
    _, end = _accounting_month_bounds(month)
    record = RawDouyinVerifyRecord
    for candidate in session.scalars(select(record).where(
        record.coupon_id == coupon_id, record.verify_time < end,
    ).order_by(record.verify_time.desc(), record.verify_id.desc())):
        status = _normalized(candidate.verify_status)
        if candidate.cancel_time is None and status in VALID_VERIFY_STATUSES:
            return candidate, None
        if candidate.cancel_time is not None or status in CANCELLED_VERIFY_STATUSES:
            if _cancelled_record_has_verified_basis(session, candidate):
                return candidate, None
            return None, candidate
    return None, None


def select_coupon_ids_by_verify_business_month(
    session: Session, business_month: str, *, monthly: bool = False,
) -> tuple[str, ...]:
    """Coupons whose latest valid verify lands in one Shanghai business month.

    Mirrors ``_select_valid_verify_record`` exactly: the newest non-cancelled
    record in ``VALID_VERIFY_STATUSES`` with a known ``verify_time`` wins per
    coupon, and the month is derived *after* that selection.  Used by the
    month-scoped rebuild so a coupon verified in another month is never
    recomputed.
    """

    status = _verification_status_expression()
    conditions = [
        status.in_(sorted(VALID_VERIFY_STATUSES)),
        RawDouyinVerifyRecord.cancel_time.is_(None),
        RawDouyinVerifyRecord.verify_time.is_not(None),
    ]
    if monthly:
        _, end = _accounting_month_bounds(business_month)
        records = RawDouyinVerifyRecord
        # Include ambiguities as candidates. An unresolved cancellation can
        # never certify zero primary fees by disappearing from the work set.
        conditions = [
            records.verify_time < end,
            or_(status.in_(sorted(VALID_VERIFY_STATUSES | CANCELLED_VERIFY_STATUSES)),
                records.cancel_time.is_not(None)),
        ]
    ranked = (
        select(
            RawDouyinVerifyRecord.coupon_id.label("coupon_id"),
            RawDouyinVerifyRecord.verify_time.label("verify_time"),
            func.row_number()
            .over(
                partition_by=RawDouyinVerifyRecord.coupon_id,
                order_by=(
                    RawDouyinVerifyRecord.verify_time.desc(),
                    RawDouyinVerifyRecord.verify_id.desc(),
                ),
            )
            .label("recency"),
        )
        .where(*conditions)
        .subquery("ranked_verify_month")
    )
    if session.get_bind().dialect.name == "postgresql":
        month = func.to_char(
            func.timezone("Asia/Shanghai", ranked.c.verify_time), "YYYY-MM"
        )
    else:
        month = func.strftime("%Y-%m", ranked.c.verify_time, "+8 hours")
    return tuple(
        session.scalars(
            select(ranked.c.coupon_id)
            .where(ranked.c.recency == 1, month == business_month)
            .order_by(ranked.c.coupon_id)
        )
    )


def select_coupon_ids_for_monthly_refunds(session: Session, month: str) -> tuple[str, ...]:
    """Collect coupon candidates for this month's and newly observed prior refunds."""
    start, end = _accounting_month_bounds(month)
    event = DouyinRefundEvent
    occurrence_start = event.occurred_at >= start
    if session.info.get(STANDALONE_CLOSE_SESSION_KEY) != month:
        occurrence_start = or_(occurrence_start, event.successful_observed_at >= start)
    return tuple(session.scalars(
        select(RawDouyinOrderCoupon.coupon_id)
        .join(event, and_(
            event.order_id == RawDouyinOrderCoupon.order_id,
            or_(event.coupon_id == RawDouyinOrderCoupon.coupon_id, event.coupon_id.is_(None)),
        ))
        .where(
            event.refund_status == SUCCESSFUL_REFUND,
            event.occurred_at < end,
            occurrence_start,
        )
        .distinct().order_by(RawDouyinOrderCoupon.coupon_id)
    ))


def count_current_fee_results_for_month(session: Session, business_month: str) -> int:
    """Current commission results attributable to one business month.

    Used as the month-close source-readiness gate: a month with no current
    result is not billable, so a close must fail loudly instead of reporting a
    successful no-op.
    """

    return int(
        session.scalar(
            select(func.count())
            .select_from(SettlementFeeResult)
            .join(
                SettlementFeeResultCurrent,
                SettlementFeeResultCurrent.fee_result_id
                == SettlementFeeResult.fee_result_id,
            )
            .where(SettlementFeeResult.original_business_month == business_month)
        )
        or 0
    )


def _find_poi_mapping(session: Session, poi_id: str | None) -> DimStorePoiMapping | None:
    if not poi_id:
        return None
    return session.scalar(select(DimStorePoiMapping).where(DimStorePoiMapping.poi_id == poi_id).limit(1))


def _relation_type(sale_store: DimStore | None, verify_store: DimStore | None, is_verified: bool) -> str:
    if not is_verified:
        return "unverified"
    if sale_store is None or verify_store is None:
        return "unknown"
    if sale_store.store_id == verify_store.store_id:
        return "same_store"
    return "cross_store"


def _is_refund_excluded(order: RawDouyinOrder, coupon: RawDouyinOrderCoupon) -> bool:
    if coupon.coupon_refunded_cent and coupon.coupon_refunded_cent > 0:
        return True
    if coupon.coupon_refund_time is not None:
        return True
    return (
        _normalized(order.order_status) in REFUND_EXCLUDED_STATUSES
        or _normalized(coupon.coupon_status) in REFUND_EXCLUDED_STATUSES
    )


def _paid_amount_cent(order: RawDouyinOrder, verify: RawDouyinVerifyRecord | None) -> int:
    if verify and verify.paid_amount_cent is not None:
        return verify.paid_amount_cent
    return order.paid_amount_cent or 0


def _commission_cent(paid_amount_cent: int, commission_rate: Decimal) -> int:
    amount = Decimal(paid_amount_cent) * Decimal(commission_rate)
    return int(amount.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _rebuild_store_ranking(
    session: Session,
    details: list[SettlementOrderDetail],
    *,
    source_run_id: str,
) -> int:
    rows: dict[tuple[str, str, str], dict[str, Any]] = {}
    sales_orders: dict[tuple[str, str, str], set[str]] = defaultdict(set)

    for detail in details:
        if detail.is_refund_excluded:
            continue
        sale_month = _month(detail.sale_time)
        if not sale_month:
            continue

        product_types = _product_groups(detail.product_type)
        for product_type in product_types:
            if detail.sale_store_id:
                key = (sale_month, product_type, detail.sale_store_id)
                row = _ranking_row(rows, key, detail.sale_store_name)
                sales_orders[key].add(detail.order_id)
                if detail.is_verified and detail.relation_type == "same_store":
                    row["self_sold_self_verified_count"] += 1
                if detail.is_verified and detail.relation_type == "cross_store":
                    row["self_sold_other_verified_count"] += 1
                    row["effective_commission_income_cent"] += detail.receivable_commission_cent

            if detail.is_verified and detail.verify_store_id:
                key = (sale_month, product_type, detail.verify_store_id)
                row = _ranking_row(rows, key, detail.verify_store_name)
                row["self_verify_income_cent"] += detail.paid_amount_cent
                if detail.relation_type == "cross_store":
                    row["other_sold_self_verified_count"] += 1

    for key, row in rows.items():
        row["sales_order_count"] = len(sales_orders.get(key, set()))
        month, product_type, store_id = key
        session.add(
            AggStoreRanking(
                period_type=1,
                period_key=month,
                month=month,
                product_scope="all",
                product_type=product_type,
                store_id=store_id,
                projection_run_id=source_run_id,
                **row,
            )
        )
    session.flush()
    return len(rows)


def _ranking_row(
    rows: dict[tuple[str, str, str], dict[str, Any]],
    key: tuple[str, str, str],
    store_name: str | None,
) -> dict[str, Any]:
    if key not in rows:
        rows[key] = {
            "store_name": store_name,
            "sales_order_count": 0,
            "self_sold_self_verified_count": 0,
            "self_sold_other_verified_count": 0,
            "other_sold_self_verified_count": 0,
            "self_verify_income_cent": 0,
            "effective_commission_income_cent": 0,
        }
    elif not rows[key]["store_name"] and store_name:
        rows[key]["store_name"] = store_name
    return rows[key]


def _receipt_amounts_for_details(
    session: Session, details: list[SettlementOrderDetail]
) -> dict[str, int | None]:
    """Resolve receipt bases for a local detail batch without a query per coupon.

    Coupon lookups are chunked so a large detail batch never builds an ``IN``
    list beyond the database's bound-variable limit. Orders and attribution
    counts are prefetched once per chunk and reused through the helper's
    optional context; nothing is cached across runs.
    """

    if settlement_ledger_basis_required():
        ids = sorted({detail.verify_id for detail in details if detail.verify_id})
        verifies = {}
        for start in range(0, len(ids), RECEIPT_COUPON_BATCH_SIZE):
            rows = session.scalars(select(RawDouyinVerifyRecord).where(
                RawDouyinVerifyRecord.verify_id.in_(ids[start : start + RECEIPT_COUPON_BATCH_SIZE])
            ))
            verifies.update({row.verify_id: row for row in rows})
        return {
            detail.coupon_id: verified_ledger_basis_cent(
                verifies.get(detail.verify_id), coupon_id=detail.coupon_id, order_id=detail.order_id,
            )
            for detail in details
        }
    coupon_ids = sorted({detail.coupon_id for detail in details})
    if not coupon_ids:
        return {}
    receipts: dict[str, int | None] = {}
    for start in range(0, len(coupon_ids), RECEIPT_COUPON_BATCH_SIZE):
        batch_coupon_ids = coupon_ids[start : start + RECEIPT_COUPON_BATCH_SIZE]
        coupons = {
            coupon.coupon_id: coupon
            for coupon in session.scalars(
                select(RawDouyinOrderCoupon).where(
                    RawDouyinOrderCoupon.coupon_id.in_(batch_coupon_ids)
                )
            )
        }
        order_ids = sorted({coupon.raw_order_id for coupon in coupons.values()})
        orders = {
            order.id: order
            for order in session.scalars(
                select(RawDouyinOrder).where(RawDouyinOrder.id.in_(order_ids))
            )
        }
        # Attribution is counted by ``raw_order_id`` across every coupon of the
        # order, so the whole-order counts stay correct even when an order's
        # coupons are split across chunks.
        attributions = load_order_attributions(session, order_ids)
        for coupon_id, coupon in coupons.items():
            order = orders.get(coupon.raw_order_id)
            receipts[coupon_id] = (
                None
                if order is None
                else resolve_coupon_receipt_cent(
                    session, order, coupon, attribution=attributions.get(order.id)
                )
            )
    return receipts


def _rebuild_monthly_settlement(
    session: Session,
    details: list[SettlementOrderDetail],
    *,
    source_run_id: str,
) -> int:
    rows: dict[tuple[str, str, str], dict[str, int]] = defaultdict(
        lambda: {
            "estimated_receivable_commission_cent": 0,
            "commissionable_total_cent": 0,
            "estimated_payable_commission_cent": 0,
        }
    )
    # DYDATA-97: the commissionable base is the proven receipt, in the same
    # basis as the commission itself. `paid_amount_cent` stays a paid fact and
    # is still used by the store-ranking sales statistics.
    receipts = _receipt_amounts_for_details(session, details)

    for detail in details:
        if detail.is_refund_excluded or not detail.is_commissionable:
            continue
        verify_month = _month(detail.verify_time)
        if not verify_month:
            continue
        receipt_amount_cent = receipts.get(detail.coupon_id)
        if receipt_amount_cent is None:
            # Never rebuild the basis from paid when the receipt is unprovable;
            # the detail should not have been commissionable in the first place.
            continue

        for product_type in _product_groups(detail.product_type):
            if detail.sale_store_id:
                key = (verify_month, detail.sale_store_id, product_type)
                rows[key]["estimated_receivable_commission_cent"] += detail.receivable_commission_cent
                rows[key]["commissionable_total_cent"] += receipt_amount_cent
            if detail.verify_store_id:
                key = (verify_month, detail.verify_store_id, product_type)
                rows[key]["estimated_payable_commission_cent"] += detail.payable_commission_cent

    for key, values in rows.items():
        month, store_id, product_type = key
        session.add(
            AggStoreMonthlySettlement(
                month=month,
                store_id=store_id,
                product_scope="all",
                product_type=product_type,
                projection_run_id=source_run_id,
                **values,
            )
        )
    session.flush()
    return len(rows)


def _record_issue(
    session: Session,
    *,
    issue_type: str,
    message: str,
    order_id: str | None,
    coupon_id: str | None,
    source_run_id: str,
    severity: str = "warning",
    raw_context: dict[str, Any] | None = None,
    identity_suffix: str | None = None,
) -> None:
    issue_id = _issue_id(
        issue_type,
        order_id,
        coupon_id,
        source_run_id,
        identity_suffix=identity_suffix,
        include_source_run=not session.info.get("incremental_dqi_identity", False),
    )
    upsert_data_quality_issue(
        session,
        issue_id,
        issue_type=issue_type,
        order_id=order_id,
        coupon_id=coupon_id,
        severity=severity,
        message=message,
        raw_context_json=raw_context or {},
        source_run_id=source_run_id,
    )


def _record_failure_issue(session: Session, **issue: Any) -> None:
    """Record now and register a replay after a production session rollback."""

    issue_snapshot = dict(issue)

    def replay(audit_session: Session) -> None:
        _record_issue(audit_session, **issue_snapshot)
        audit_session.flush()

    session.info.setdefault("post_rollback_callbacks", []).append(replay)
    _record_issue(session, **issue_snapshot)
    session.flush()


def _issue_id(
    issue_type: str,
    order_id: str | None,
    coupon_id: str | None,
    source_run_id: str,
    *,
    identity_suffix: str | None = None,
    include_source_run: bool = True,
) -> str:
    identity = {
        "issue_type": issue_type,
        "order_id": order_id,
        "coupon_id": coupon_id,
    }
    if include_source_run:
        identity["source_run_id"] = source_run_id
    if identity_suffix is not None:
        identity["identity_suffix"] = identity_suffix
    payload = json.dumps(identity, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _normalized(value: str | None) -> str:
    return (value or "").strip().lower()


def _first_text(*values: str | None) -> str | None:
    for value in values:
        if value:
            stripped = value.strip()
            if stripped:
                return stripped
    return None


def _month(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.strftime("%Y-%m")


def _local_business_month(value: datetime | None) -> str | None:
    if value is None:
        return None
    return _business_month(value)


def _product_groups(product_type: str | None) -> tuple[str, str]:
    if product_type and product_type != "all":
        return ("all", product_type)
    return ("all",)
