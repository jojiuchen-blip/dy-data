from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from threading import Event, Lock, Thread
from uuid import uuid4

from sqlalchemy import case, func, select, text, update
from sqlalchemy.orm import Session, sessionmaker

from apps.api.dy_api.db import session_scope
from apps.api.dy_api.models import (
    JobEvent,
    JobRun,
    SettlementProjectionActive,
    SettlementProjectionGeneration,
    SettlementProjectionPartitionManifest,
    SettlementStatement,
    SettlementMonthClose,
    SettlementFeeResult, SettlementFeeResultCurrent,
    utcnow,
)
from apps.worker.projection_publish import (
    publish_settlement_rebuild,
    settlement_rebuild_publish_once_key,
)
from apps.worker.pipeline import sanitize_error_message
from apps.worker.repositories import (
    HEAVY_SYNC_CLAIM_LOCK_KEY,
    heavy_sync_rate_limit_cooldown_active,
    no_other_running_heavy_job,
    resource_admission_allows_job,
)
from apps.worker.resource_monitor import current_resource_decision
from apps.worker.billing_source_capture import (
    BillingSourceDriftError, collect_billing_sources, freeze_billing_sources, load_billing_sources, load_billing_slots,
)
from apps.worker.billing_statements import generate_pending_statements
from apps.worker.settlement import (
    FORMAL_SETTLEMENT_START,
    SettlementStats,
    _projection_months,
    _sparse_base_chain,
    _sparse_expand_affected_months,
    _sparse_authority_relation,
    build_settlement_sparse_overlay,
    mark_settlement_sparse_overlay_ready,
    rebuild_dual_fee_results,
    rebuild_settlement,
    count_current_fee_results_for_month,
    select_coupon_ids_by_verify_business_month,
)


SETTLEMENT_REBUILD_SPARSE_BATCH_SIZE = 200
SETTLEMENT_REBUILD_JOB_NAME = "settlement_rebuild"
DEFAULT_SETTLEMENT_REBUILD_LEASE = timedelta(minutes=15)
DEFAULT_SETTLEMENT_REBUILD_MAX_ATTEMPTS = 3
SETTLEMENT_REBUILD_CLAIM_LOCK_KEY = 0x4459444154410087
_SETTLEMENT_REBUILD_CLAIM_PROCESS_LOCK = Lock()


_MONTH_KEY_PATTERN = re.compile(r"\d{4}-\d{2}\Z")
# Marks a rebuild job that is bounded to one business month instead of the
# whole formal window.  Stored on JobRun.metadata_json so the queue processor
# can dispatch it without changing the claim protocol.
SETTLEMENT_SCOPE_KEY = "settlement_scope"
SETTLEMENT_SCOPE_BUSINESS_MONTH = "business_month"
SETTLEMENT_SCOPE_MONTH_KEY = "business_month"


class SettlementRebuildLeaseLost(RuntimeError):
    """The rebuild may no longer mutate state after losing its durable claim."""


class SettlementMonthLockedError(RuntimeError):
    """A requested business month holds a locked statement and must not change."""


class SettlementSourceNotReady(RuntimeError):
    """A month has no billable source and must fail instead of silently passing."""


@dataclass(frozen=True)
class _LineageRefreshPlan:
    job_id: str
    generation_id: str
    base_generation_id: str
    affected_months: tuple[str, ...]
    input_fingerprint: str


def _database_utcnow(session: Session) -> datetime:
    if session.get_bind().dialect.name == "sqlite":
        value = session.scalar(select(func.strftime("%Y-%m-%d %H:%M:%f", "now")))
        return _as_utc(datetime.fromisoformat(value))
    clock = (
        func.clock_timestamp()
        if session.get_bind().dialect.name == "postgresql"
        else func.current_timestamp()
    )
    value = session.scalar(select(clock))
    return _as_utc(value) if isinstance(value, datetime) else _as_utc(utcnow())


def _assert_active_settlement_rebuild_claim(
    session: Session,
    *,
    job_id: str,
    claim_id: str,
) -> JobRun:
    statement = select(JobRun).where(JobRun.job_id == job_id)
    if session.get_bind().dialect.name == "postgresql":
        statement = statement.with_for_update()
    job = session.scalar(statement.execution_options(populate_existing=True))
    now = _database_utcnow(session)
    lease_expires_at = (
        _as_utc(job.lease_expires_at)
        if job is not None and job.lease_expires_at is not None
        else None
    )
    if (
        job is None
        or job.job_name != SETTLEMENT_REBUILD_JOB_NAME
        or job.status != "running"
        or job.claim_token != claim_id
        or lease_expires_at is None
        or lease_expires_at <= now
    ):
        raise SettlementRebuildLeaseLost(
            "settlement rebuild claim is no longer active"
        )
    return job


@contextmanager
def _settlement_rebuild_claim_transaction(
    factory: sessionmaker,
) -> Iterator[Session | None]:
    """Serialize only recovery selection and claim, never the long rebuild."""

    with factory() as probe:
        dialect_name = probe.get_bind().dialect.name

    process_lock_acquired = False
    if dialect_name != "postgresql":
        process_lock_acquired = _SETTLEMENT_REBUILD_CLAIM_PROCESS_LOCK.acquire(
            blocking=False
        )
        if not process_lock_acquired:
            yield None
            return

    try:
        with session_scope(factory) as session:
            if dialect_name == "postgresql":
                # Every heavy claimant takes the shared lock first. Retain the
                # rebuild lock for its existing latest/supersede protocol.
                acquired = bool(
                    session.scalar(
                        select(func.pg_try_advisory_xact_lock(HEAVY_SYNC_CLAIM_LOCK_KEY))
                    )
                )
                if not acquired:
                    yield None
                    return
                acquired = bool(
                    session.scalar(
                        text("SELECT pg_try_advisory_xact_lock(:lock_key)"),
                        {"lock_key": SETTLEMENT_REBUILD_CLAIM_LOCK_KEY},
                    )
                )
                if not acquired:
                    yield None
                    return
            yield session
    finally:
        if process_lock_acquired:
            _SETTLEMENT_REBUILD_CLAIM_PROCESS_LOCK.release()


def _claim_settlement_rebuild_in_session(
    session: Session,
    *,
    job_id: str,
    claim_time: datetime,
    lease_duration: timedelta,
) -> str | None:
    claim_id = f"settlement-rebuild-{uuid4().hex}"
    job = session.get(JobRun, job_id)
    if (
        job is None
        or job.job_name != SETTLEMENT_REBUILD_JOB_NAME
        or job.status != "queued"
    ):
        return None
    if heavy_sync_rate_limit_cooldown_active(session):
        return None
    if not resource_admission_allows_job(job, current_resource_decision()):
        return None

    observed_attempt_count = job.attempt_count
    attempt_count = max(0, int(observed_attempt_count or 0)) + 1
    max_attempts = max(
        1,
        min(
            DEFAULT_SETTLEMENT_REBUILD_MAX_ATTEMPTS,
            int(job.max_attempts or DEFAULT_SETTLEMENT_REBUILD_MAX_ATTEMPTS),
        ),
    )
    if attempt_count > max_attempts:
        return None

    metadata = dict(job.metadata_json or {})
    metadata.update(
        {
            "attemptCount": attempt_count,
            "claimId": claim_id,
            "claimedAt": claim_time.isoformat(),
            "executor": "worker",
            "stage": "CLAIMED",
        }
    )
    result = session.execute(
        update(JobRun)
        .where(
            JobRun.job_id == job_id,
            JobRun.job_name == SETTLEMENT_REBUILD_JOB_NAME,
            JobRun.status == "queued",
            no_other_running_heavy_job(),
            (
                JobRun.attempt_count.is_(None)
                if observed_attempt_count is None
                else JobRun.attempt_count == observed_attempt_count
            ),
        )
        .values(
            status="running",
            execution_slot="heavy_sync",
            started_at=claim_time,
            finished_at=None,
            success_count=0,
            failed_count=0,
            error_message=None,
            claim_token=claim_id,
            lease_expires_at=claim_time + lease_duration,
            heartbeat_at=claim_time,
            next_retry_at=None,
            state_updated_at=claim_time,
            attempt_count=attempt_count,
            max_attempts=max_attempts,
            lease_owner="settlement_rebuild_worker",
            current_stage="settle",
            progress_current=0,
            progress_total=None,
            rows_read=0,
            rows_written=0,
            error_code=None,
            error_summary=None,
            metadata_json=metadata,
        )
        .execution_options(synchronize_session=False)
    )
    return claim_id if result.rowcount == 1 else None


def claim_latest_settlement_rebuild_job(
    factory: sessionmaker,
    *,
    claimed_at: datetime | None = None,
    lease_duration: timedelta = DEFAULT_SETTLEMENT_REBUILD_LEASE,
    allow_automatic_month_close: bool = True,
) -> tuple[str, str, tuple[str, ...]] | None:
    """Claim the newest queued snapshot, superseding older pending retries too."""

    if lease_duration <= timedelta(0):
        raise ValueError("lease_duration must be greater than zero")
    with _settlement_rebuild_claim_transaction(factory) as session:
        if session is None:
            return None
        running = session.scalar(
            select(JobRun.job_id)
            .where(
                JobRun.job_name == SETTLEMENT_REBUILD_JOB_NAME,
                JobRun.status == "running",
            )
            .limit(1)
        )
        if running is not None:
            return None

        statement = (
            select(JobRun)
            .where(
                JobRun.job_name == SETTLEMENT_REBUILD_JOB_NAME,
                JobRun.status.in_(("queued", "retry_wait")),
            )
            .order_by(
                JobRun.started_at,
                case(
                    (JobRun.job_id.like("settlement-publication-after-%"), 0),
                    else_=1,
                ),
                JobRun.job_id,
            )
        )
        if not allow_automatic_month_close:
            statement = statement.where(
                func.coalesce(JobRun.metadata_json["trigger"].as_string(), "") != "month_close",
            )
        if session.get_bind().dialect.name == "postgresql":
            statement = statement.with_for_update()
        pending_jobs = list(session.scalars(statement))
        queued_jobs = [job for job in pending_jobs if job.status == "queued"]
        if not queued_jobs:
            return None

        claim_time = (
            _as_utc(claimed_at)
            if claimed_at is not None
            else _database_utcnow(session)
        )
        selected = queued_jobs[-1]
        claim_id = _claim_settlement_rebuild_in_session(
            session,
            job_id=selected.job_id,
            claim_time=claim_time,
            lease_duration=lease_duration,
        )
        if claim_id is None:
            return None

        superseded_ids: list[str] = []
        for obsolete in pending_jobs[:pending_jobs.index(selected)]:
            metadata = dict(obsolete.metadata_json or {})
            metadata.update(
                {
                    "stage": "SUPERSEDED",
                    "claimId": None,
                    "superseded_by": selected.job_id,
                    "settlement_projection": {
                        "status": "superseded",
                        "superseded_by": selected.job_id,
                    },
                }
            )
            obsolete.status = "success"
            obsolete.success_count = 0
            obsolete.failed_count = 0
            obsolete.error_message = None
            obsolete.finished_at = claim_time
            obsolete.claim_token = None
            obsolete.lease_expires_at = None
            obsolete.heartbeat_at = claim_time
            obsolete.next_retry_at = None
            obsolete.state_updated_at = claim_time
            obsolete.lease_owner = None
            obsolete.current_stage = None
            obsolete.error_code = None
            obsolete.error_summary = None
            obsolete.metadata_json = metadata
            superseded_ids.append(obsolete.job_id)

        return selected.job_id, claim_id, tuple(superseded_ids)


def _lineage_refresh_plan(
    factory: sessionmaker, *, job_id: str, months: tuple[str, ...] | None = None, monthly_scope=None,
) -> _LineageRefreshPlan | None:
    with session_scope(factory) as session:
        active = session.get(SettlementProjectionActive, "settlement")
        if active is None or active.generation_id is None:
            # A nullable pointer means the legacy root is authoritative. The
            # full rebuild already refreshed that root, so no overlay is needed.
            return None

        published_for_job = session.scalar(
            select(SettlementProjectionGeneration).where(
                SettlementProjectionGeneration.generation_id
                == active.generation_id,
                SettlementProjectionGeneration.state == "published",
                SettlementProjectionGeneration.source_job_id == job_id,
            )
        )
        if published_for_job is not None:
            # The rebuild can be retried after the worker has already
            # published its overlay.  Treat the durable published generation
            # as the idempotency record and do not use it as its own base.
            return None

        base_generation_id = active.generation_id
        _base, lineage_ids = _sparse_base_chain(session, base_generation_id)
        candidate_months = set(_projection_months(session))
        manifest_keys = session.scalars(
            select(SettlementProjectionPartitionManifest.partition_key).where(
                SettlementProjectionPartitionManifest.generation_id.in_(lineage_ids),
                SettlementProjectionPartitionManifest.artifact == "monthly",
            )
        )
        formal_start = FORMAL_SETTLEMENT_START.strftime("%Y-%m")
        for partition_key in manifest_keys:
            value = str(partition_key)
            if value >= formal_start:
                candidate_months.add(value)

        locked_months = set(
            session.scalars(
                select(SettlementStatement.statement_month).where(
                    SettlementStatement.statement_status == 4
                )
            )
        )
        if months is not None:
            # Month-scoped rebuild: only the requested business months may be
            # recomputed, projected or billed.  A locked month is refused
            # outright instead of being silently dropped from the window.
            requested = tuple(sorted(set(months)))
            if not requested:
                raise ValueError("business month scope must not be empty")
            for month in requested:
                if not _MONTH_KEY_PATTERN.match(month) or month < formal_start:
                    raise ValueError(
                        "business month is outside the formal settlement window: "
                        f"{month}"
                    )
            blocked = [month for month in requested if month in locked_months] if monthly_scope is None else []
            if blocked:
                raise SettlementMonthLockedError(
                    "requested business month is locked: " + ",".join(blocked)
                )
            candidate_months = set(requested)

        affected_months = tuple(
            sorted(month for month in candidate_months if monthly_scope is not None or month not in locked_months)
        )
        if not affected_months:
            return None
        # Capture, aggregation and the input fingerprint must consume one
        # closure. A conflicting frozen chain can move to another month.
        if monthly_scope is None:
            affected_months = _sparse_expand_affected_months(session, affected_months)
            blocked = sorted(set(affected_months) & locked_months)
            if blocked:
                raise SettlementMonthLockedError(
                    "settlement month closure is locked: " + ",".join(blocked)
                )

        fingerprint_payload = {
            "protocol": "settlement-admin-rebuild-lineage-v1",
            "job_id": job_id,
            "base_generation_id": base_generation_id,
            "affected_months": list(affected_months),
        }
        if monthly_scope is not None:
            fingerprint_payload["blocked_stores"] = sorted(monthly_scope.blocked_store_ids)
            if monthly_scope.laike_review is not None:
                fingerprint_payload["laike_source"] = monthly_scope.laike_review.checksum
                fingerprint_payload["laike_eligible"] = sorted(monthly_scope.laike_review.eligible)
        input_fingerprint = hashlib.sha256(
            json.dumps(
                fingerprint_payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        generation_id = (
            f"settlement-admin-rebuild:{job_id}:{input_fingerprint[:16]}"
        )
        return _LineageRefreshPlan(
            job_id=job_id,
            generation_id=generation_id,
            base_generation_id=base_generation_id,
            affected_months=affected_months,
            input_fingerprint=input_fingerprint,
        )


def _fence_settlement_rebuild_commit(
    session: Session,
    *,
    job_id: str,
    claim_id: str,
    stage: str,
    lease_duration: timedelta = DEFAULT_SETTLEMENT_REBUILD_LEASE,
) -> None:
    """Fence a data commit with the live claim in the same transaction."""

    del stage, lease_duration
    # Flush may wait for data-row locks; heartbeat renewal remains independent
    # until all pending data has been written and the final claim lock is taken.
    session.flush()
    _assert_active_settlement_rebuild_claim(
        session,
        job_id=job_id,
        claim_id=claim_id,
    )


def _supersede_obsolete_settlement_generations(
    factory: sessionmaker,
    *,
    job_id: str,
    claim_id: str,
    generation_id: str,
    lease_duration: timedelta = DEFAULT_SETTLEMENT_REBUILD_LEASE,
) -> None:
    """Retire incomplete generations left by an earlier attempt of this job."""

    with session_scope(factory) as session:
        if session.get_bind().dialect.name == "postgresql":
            session.execute(text("SET LOCAL lock_timeout = '5s'"))
        obsolete = list(
            session.scalars(
                select(SettlementProjectionGeneration).where(
                    SettlementProjectionGeneration.source_job_id == job_id,
                    SettlementProjectionGeneration.generation_id != generation_id,
                    SettlementProjectionGeneration.state.in_(("staging", "ready")),
                )
            )
        )
        for generation in obsolete:
            generation.state = "superseded"
            generation.failure_code = "SUPERSEDED_BY_RETRY"
            generation.failure_reason = (
                f"Superseded by settlement projection generation {generation_id}."
            )
        _fence_settlement_rebuild_commit(
            session,
            job_id=job_id,
            claim_id=claim_id,
            stage="supersede_obsolete_projection",
            lease_duration=lease_duration,
        )


def _lock_billing_publication_base(session: Session, base_generation_id: str) -> None:
    """Keep publication lock order job -> active pointer -> settlement slots."""
    active = session.scalar(select(SettlementProjectionActive).where(
        SettlementProjectionActive.projection_name == "settlement",
    ).with_for_update().execution_options(populate_existing=True))
    if active is None or active.generation_id != base_generation_id:
        raise RuntimeError("settlement active pointer changed before billing capture")


def _require_publication_qualification(session: Session, months: tuple[str, ...]) -> None:
    from apps.worker.month_close import require_current_month_qualification
    from apps.worker.account_qualification import FIRST_MONTH, AccountQualificationError

    for month in months:
        try:
            require_current_month_qualification(session, month)
        except AccountQualificationError as exc:
            raise SettlementSourceNotReady(f"{month} month-end qualification publication blocked: {exc}") from exc
        if month >= FIRST_MONTH:
            certification = session.get(SettlementMonthClose, month)
            if certification is None or not certification.is_complete:
                raise SettlementSourceNotReady(
                    f"{month} month-end qualification publication blocked: requires a certified store-scoped monthly close"
                )


def _verify_month_calculation_input(session: Session, business_month: str, job: JobRun | None) -> None:
    from apps.worker.month_close import (
        CALCULATION_INPUT_PROTOCOL, MONTHLY_CLOSE_POLICY, _calculation_inputs_digest, published_days_revisions,
    )
    from apps.worker.standalone_month_close import VERIFIED_AMOUNTS_APPROVAL_KEY, verify_amounts_close_approval

    metadata = (job.metadata_json or {}) if job else {}
    if VERIFIED_AMOUNTS_APPROVAL_KEY in metadata:
        if (metadata.get("calculation_input_protocol") != CALCULATION_INPUT_PROTOCOL
                or metadata.get("monthly_close_policy") != MONTHLY_CLOSE_POLICY):
            raise SettlementSourceNotReady("approved verified amounts require a versioned monthly close")
        verify_amounts_close_approval(session, business_month, job)
    if "calculation_input_protocol" not in metadata:
        return
    revisions = published_days_revisions(session, business_month)
    monthly = metadata.get("monthly_close_policy") == MONTHLY_CLOSE_POLICY
    if monthly:
        from apps.worker.account_qualification import frozen_version
        from apps.worker.monthly_store_evidence import StoreEvidenceError, frozen_store_evidence

        version_id = metadata.get("store_evidence_version_id")
        if not version_id:
            raise BillingSourceDriftError("monthly close predates frozen store evidence; queue a new versioned job")
        try:
            evidence = frozen_store_evidence(
                session, qualification_version=frozen_version(session, business_month), version_id=version_id,
            )
        except StoreEvidenceError as exc:
            raise BillingSourceDriftError("monthly close cannot verify its frozen store evidence") from exc
        if evidence.content_sha256 != metadata.get("store_evidence_sha256"):
            raise BillingSourceDriftError("monthly close store evidence checksum changed")
        session.info["monthly_store_evidence_version_id"] = evidence.version_id
    if (metadata.get("calculation_input_protocol") != CALCULATION_INPUT_PROTOCOL or revisions is None
            or _calculation_inputs_digest(session, business_month, revisions, monthly=monthly)
            != metadata.get("calculation_input_sha256")):
        raise SettlementSourceNotReady("month calculation input changed; await a new source-versioned close job")


def refresh_active_settlement_lineage(
    factory: sessionmaker,
    *,
    job_id: str,
    claim_id: str,
    progress_callback: Callable[[str, int, int | None], None] | None = None,
    lease_duration: timedelta = DEFAULT_SETTLEMENT_REBUILD_LEASE,
    months: tuple[str, ...] | None = None,
    source_guard: Callable[[Session], None] | None = None,
    monthly_scope=None,
    carryforward_stores: tuple[str, ...] = (),
) -> dict[str, object] | None:
    """Build and publish the active settlement overlay after a full rebuild.

    ``months`` bounds the whole publication to those business months; when it
    is ``None`` the historical behaviour (every projected formal month) is kept.
    """

    # Keep the historical unscoped call signature exact: only a month-scoped
    # run passes ``months``, so existing callers and fakes are unaffected.
    if monthly_scope is not None:
        if not monthly_scope.can_publish:
            raise SettlementSourceNotReady("monthly close has an unbounded store impact")
        plan = _lineage_refresh_plan(factory, job_id=job_id, months=months, monthly_scope=monthly_scope)
        if plan is None:
            raise SettlementSourceNotReady("monthly close requires a published settlement base")
    else:
        plan = (_lineage_refresh_plan(factory, job_id=job_id) if months is None
                else _lineage_refresh_plan(factory, job_id=job_id, months=months))
    if plan is None:
        _record_settlement_projection_noop(
            factory,
            job_id=job_id,
            claim_id=claim_id,
        )
        return None

    _supersede_obsolete_settlement_generations(
        factory,
        job_id=job_id,
        claim_id=claim_id,
        generation_id=plan.generation_id,
        lease_duration=lease_duration,
    )
    commit_guard = lambda session: _fence_settlement_rebuild_commit(
        session,
        job_id=job_id,
        claim_id=claim_id,
        stage="build_sparse_projection",
        lease_duration=lease_duration,
    )

    with session_scope(factory) as session:
        commit_guard(session)
        _lock_billing_publication_base(session, plan.base_generation_id)
        billing_slots = list(session.execute(select(
            SettlementStatement.store_id, SettlementStatement.statement_month,
        ).where(
            SettlementStatement.is_current.is_(True),
            SettlementStatement.statement_month.in_(plan.affected_months),
        )))
        if monthly_scope is not None:
            billing_slots = [slot for slot in billing_slots if slot.store_id not in monthly_scope.blocked_store_ids]
            if monthly_scope.verified_amounts_approval_id and monthly_scope.unscoped_issue_count:
                billing_slots = []
            billing_slots.extend((store_id, monthly_scope.month) for store_id in carryforward_stores)
        _validate_publication_scope(session, plan.affected_months, monthly_scope)
        frozen_sources = _collect_publication_sources(session, plan, billing_slots, monthly_scope)
        _validate_publication_scope(session, plan.affected_months, monthly_scope)
        if source_guard is not None:
            source_guard(session)
        freeze_billing_sources(
            session, generation_id=plan.generation_id, job_id=job_id, sources=frozen_sources,
            slots=billing_slots,
        )
        commit_guard(session)

    build_settlement_sparse_overlay(
        factory,
        generation_id=plan.generation_id,
        base_generation_id=plan.base_generation_id,
        affected_months=plan.affected_months,
        batch_size=SETTLEMENT_REBUILD_SPARSE_BATCH_SIZE,
        input_fingerprint=plan.input_fingerprint,
        source_job_id=job_id,
        commit_guard=commit_guard,
        progress_callback=progress_callback,
        **({"monthly_scope": monthly_scope} if monthly_scope is not None else {}),
    )
    manifest = mark_settlement_sparse_overlay_ready(
        factory,
        generation_id=plan.generation_id,
        base_generation_id=plan.base_generation_id,
        input_fingerprint=plan.input_fingerprint,
        commit_guard=commit_guard,
    )
    if progress_callback is not None:
        progress_callback("certify_sparse_projection", 1, 1)
    with session_scope(factory) as session:
        # Validate that the captured source set still matches what was aggregated.
        # Detailed source data stays in a private table, not an operational log.
        commit_guard(session)
        _lock_billing_publication_base(session, plan.base_generation_id)
        _validate_publication_scope(session, plan.affected_months, monthly_scope)
        current_sources = _collect_publication_sources(session, plan, billing_slots, monthly_scope)
        _validate_publication_scope(session, plan.affected_months, monthly_scope)
        if source_guard is not None:
            source_guard(session)
        freeze_billing_sources(
            session, generation_id=plan.generation_id, job_id=job_id,
            sources=current_sources,
            slots=billing_slots,
        )
        publication = publish_settlement_rebuild(
            session,
            job_id=job_id,
            claim_id=claim_id,
            generation_id=plan.generation_id,
            base_generation_id=plan.base_generation_id,
            input_fingerprint=plan.input_fingerprint,
            manifest_checksum=manifest.manifest_checksum,
        )
        job = session.get(JobRun, job_id)
        if job is None:  # pragma: no cover - guarded by publication validation
            raise RuntimeError("settlement rebuild job disappeared before metadata update")
        metadata = dict(job.metadata_json or {})
        billing = generate_pending_statements(
            session, generation_id=plan.generation_id, source_job_id=job_id,
            sources=load_billing_sources(session, generation_id=plan.generation_id, job_id=job_id),
            slots=load_billing_slots(session, generation_id=plan.generation_id, job_id=job_id),
            **({"monthly_input_sha256": metadata["calculation_input_sha256"],
                "qualification_version_id": monthly_scope.qualification_version_id}
               if monthly_scope is not None else {}),
        )
        if billing["blocked"]:
            raise RuntimeError("pending billing generation blocked; publication was not committed")
        if monthly_scope is not None:
            from apps.worker.monthly_close_scope import record_month_close
            if monthly_scope.laike_review is not None:
                from apps.worker.laike_close.review import verify_statements
                metadata["laike_export"] = verify_statements(
                    session, monthly_scope.laike_review, metadata["calculation_input_sha256"],
                )
            record_month_close(session, monthly_scope, job_id=job_id, input_sha256=metadata["calculation_input_sha256"])
            if monthly_scope.verified_amounts_approval_id:
                metadata["monthly_close_outcome"] = {
                    **metadata["monthly_close_outcome"],
                    "verified_amounts_published": billing["created"] > 0,
                    "verified_amounts_statement_count": billing["created"],
                }
        metadata["billing_generation"] = billing
        metadata["settlement_projection"] = {
            "status": "published",
            "generation_id": plan.generation_id,
            "base_generation_id": plan.base_generation_id,
            "input_fingerprint": plan.input_fingerprint,
            "manifest_checksum": manifest.manifest_checksum,
            "affected_months": list(plan.affected_months),
            "manifest_count": manifest.manifest_count,
            "row_count": manifest.row_count,
        }
        job.metadata_json = metadata
        return publication


def _collect_publication_sources(session, plan, billing_slots, monthly_scope):
    if monthly_scope is not None:
        return collect_billing_sources(session, months=plan.affected_months, slots=billing_slots, monthly_scope=monthly_scope)
    return collect_billing_sources(session, months=plan.affected_months, slots=billing_slots)


def _validate_publication_scope(session, months, monthly_scope):
    if monthly_scope is None:
        _require_publication_qualification(session, months)
        return
    from apps.worker.account_qualification import frozen_version

    qualification = frozen_version(session, monthly_scope.month)
    if months != (monthly_scope.month,) or qualification.version_id != monthly_scope.qualification_version_id:
        raise SettlementSourceNotReady("monthly close qualification or scope changed")


def _record_settlement_projection_noop(
    factory: sessionmaker,
    *,
    job_id: str,
    claim_id: str,
) -> None:
    with session_scope(factory) as session:
        job = _assert_active_settlement_rebuild_claim(
            session,
            job_id=job_id,
            claim_id=claim_id,
        )

        active = session.get(SettlementProjectionActive, "settlement")
        generation = (
            session.get(SettlementProjectionGeneration, active.generation_id)
            if active is not None and active.generation_id is not None
            else None
        )
        if (
            generation is not None
            and generation.state == "published"
            and generation.source_job_id == job_id
        ):
            marker: dict[str, object] = {
                "status": "published",
                "generation_id": generation.generation_id,
                "manifest_checksum": generation.manifest_checksum,
            }
        elif active is None or active.generation_id is None:
            marker = {"status": "legacy_root"}
        else:
            marker = {
                "status": "no_affected_months",
                "active_generation_id": active.generation_id,
            }
        metadata = dict(job.metadata_json or {})
        metadata["settlement_projection"] = marker
        job.metadata_json = metadata


def reconcile_published_settlement_rebuild(
    session: Session,
    *,
    job: JobRun,
    reconciled_at: datetime,
    recovery_state: str = "RECONCILED_PUBLISHED",
) -> bool:
    """Close a published job even after a later publication advances the head."""

    observed_owner = (job.status, job.claim_token, job.lease_expires_at, job.state_updated_at)
    statement = select(JobRun).where(JobRun.job_id == job.job_id)
    if session.get_bind().dialect.name == "postgresql":
        statement = statement.with_for_update()
    job = session.scalar(statement.execution_options(populate_existing=True))
    if job is None or observed_owner != (
        job.status, job.claim_token, job.lease_expires_at, job.state_updated_at,
    ):
        return False

    # The append-only event is committed atomically with pointer promotion.
    # Unlike the current head, it survives later overlays and compaction.
    publication = None
    events = session.scalars(select(JobEvent).where(
        JobEvent.job_id == job.job_id,
        JobEvent.event_type == "settlement_projection_published",
        JobEvent.stage_run_id.is_(None),
    ).order_by(JobEvent.occurred_at.desc(), JobEvent.event_id))
    for event in events:
        payload = event.payload_json or {}
        if not all(isinstance(payload.get(key), str) and payload[key] for key in (
            "generation_id", "base_generation_id", "input_fingerprint", "manifest_checksum",
        )):
            continue
        try:
            once_key = settlement_rebuild_publish_once_key(job.job_id, payload["input_fingerprint"])
        except ValueError:
            continue
        if event.idempotency_key != once_key:
            continue
        published = session.get(SettlementProjectionGeneration, payload["generation_id"])
        if published is not None and (
            published.source_job_id != job.job_id
            or published.state not in {"published", "superseded"}
            or published.base_generation_id != payload["base_generation_id"]
            or published.input_fingerprint != payload["input_fingerprint"]
            or published.manifest_checksum != payload["manifest_checksum"]
        ):
            continue
        publication = {"status": "published", **payload}
        break

    active = session.get(SettlementProjectionActive, "settlement")
    generation = (
        session.get(SettlementProjectionGeneration, active.generation_id)
        if active is not None and active.generation_id is not None
        else None
    )
    legacy_generation_id = f"settlement-admin-rebuild:{job.job_id}"
    if publication is None and (
        generation is None
        or generation.state != "published"
        or not (
            generation.source_job_id == job.job_id
            or (
                generation.source_job_id is None
                and generation.generation_id == legacy_generation_id
            )
        )
    ):
        return False

    if publication is None:
        publication = {
            "status": "published",
            "generation_id": generation.generation_id,
            "base_generation_id": generation.base_generation_id,
            "input_fingerprint": generation.input_fingerprint,
            "manifest_checksum": generation.manifest_checksum,
        }
    completed_at = _as_utc(reconciled_at)
    metadata = dict(job.metadata_json or {})
    metadata.update(
        {
            "stage": "SUCCEEDED",
            "claimId": None,
            "completedAt": completed_at.isoformat(),
            "recoveryState": recovery_state,
            "settlement_projection": publication,
        }
    )
    job.status = "success"
    job.success_count = max(0, int(job.progress_current or job.success_count or 0))
    job.failed_count = 0
    job.error_message = None
    job.finished_at = completed_at
    job.claim_token = None
    job.lease_expires_at = None
    job.heartbeat_at = completed_at
    job.state_updated_at = completed_at
    job.lease_owner = None
    job.current_stage = None
    job.error_code = None
    job.error_summary = None
    job.metadata_json = metadata
    return True


def claim_settlement_rebuild_job(
    factory: sessionmaker,
    *,
    job_id: str,
    claimed_at: datetime | None = None,
    lease_duration: timedelta = DEFAULT_SETTLEMENT_REBUILD_LEASE,
) -> str | None:
    """Atomically claim one queued rebuild and return its fencing token."""

    if lease_duration <= timedelta(0):
        raise ValueError("lease_duration must be greater than zero")
    with _settlement_rebuild_claim_transaction(factory) as session:
        if session is None:
            return None
        running = session.scalar(
            select(JobRun.job_id)
            .where(
                JobRun.job_name == SETTLEMENT_REBUILD_JOB_NAME,
                JobRun.status == "running",
            )
            .limit(1)
        )
        if running is not None:
            return None
        claim_time = (
            _as_utc(claimed_at)
            if claimed_at is not None
            else _database_utcnow(session)
        )
        return _claim_settlement_rebuild_in_session(
            session,
            job_id=job_id,
            claim_time=claim_time,
            lease_duration=lease_duration,
        )


def heartbeat_settlement_rebuild_job(
    factory: sessionmaker,
    *,
    job_id: str,
    claim_id: str,
    stage: str,
    progress_current: int = 0,
    progress_total: int | None = None,
    heartbeat_at: datetime | None = None,
    lease_duration: timedelta = DEFAULT_SETTLEMENT_REBUILD_LEASE,
) -> bool:
    """Renew a claimed rebuild lease while recording bounded progress."""

    if lease_duration <= timedelta(0):
        raise ValueError("lease_duration must be greater than zero")
    with session_scope(factory) as session:
        statement = select(JobRun).where(JobRun.job_id == job_id)
        if session.get_bind().dialect.name == "postgresql":
            statement = statement.with_for_update()
        job = session.scalar(statement.execution_options(populate_existing=True))
        current_time = (
            _as_utc(heartbeat_at)
            if heartbeat_at is not None
            else _database_utcnow(session)
        )
        observed_lease_expires_at = (
            job.lease_expires_at if job is not None else None
        )
        active_lease_expires_at = (
            _as_utc(observed_lease_expires_at)
            if observed_lease_expires_at is not None
            else None
        )
        if (
            job is None
            or job.status != "running"
            or job.claim_token != claim_id
            or active_lease_expires_at is None
            or active_lease_expires_at <= current_time
        ):
            return False
        metadata = dict(job.metadata_json or {})
        metadata["stage"] = stage
        metadata["progress"] = {
            "current": max(0, int(progress_current)),
            "total": (
                max(0, int(progress_total)) if progress_total is not None else None
            ),
        }
        values: dict[str, object] = {
            "heartbeat_at": current_time,
            "lease_expires_at": current_time + lease_duration,
            "state_updated_at": current_time,
            "progress_current": max(0, int(progress_current)),
            "metadata_json": metadata,
        }
        if progress_total is not None:
            values["progress_total"] = max(0, int(progress_total))
        result = session.execute(
            update(JobRun)
            .where(
                JobRun.job_id == job_id,
                JobRun.job_name == SETTLEMENT_REBUILD_JOB_NAME,
                JobRun.status == "running",
                JobRun.claim_token == claim_id,
                JobRun.lease_expires_at == observed_lease_expires_at,
                JobRun.lease_expires_at > current_time,
            )
            .values(**values)
            .execution_options(synchronize_session=False)
        )
        return result.rowcount == 1


@contextmanager
def _settlement_rebuild_heartbeat_watchdog(
    factory: sessionmaker,
    *,
    job_id: str,
    claim_id: str,
    lease_duration: timedelta,
    heartbeat_interval_seconds: float | None = None,
) -> Iterator[Callable[[str, int, int | None], None]]:
    """Renew the lease by elapsed time, even while one stage is silent."""

    lease_seconds = lease_duration.total_seconds()
    if lease_seconds <= 0:
        raise ValueError("lease_duration must be greater than zero")
    interval = (
        heartbeat_interval_seconds
        if heartbeat_interval_seconds is not None
        else min(60.0, lease_seconds / 3.0)
    )
    if interval <= 0:
        raise ValueError("heartbeat_interval_seconds must be greater than zero")
    interval = min(interval, lease_seconds / 3.0)

    stop_event = Event()
    lease_lost = Event()
    state_lock = Lock()
    heartbeat_lock = Lock()
    state: dict[str, object] = {
        "stage": "settle",
        "current": 0,
        "total": None,
    }

    def renew() -> bool:
        if lease_lost.is_set():
            return False
        with heartbeat_lock:
            if lease_lost.is_set():
                return False
            with state_lock:
                stage = str(state["stage"])
                current = int(state["current"])
                total_value = state["total"]
                total = int(total_value) if total_value is not None else None
            try:
                active = heartbeat_settlement_rebuild_job(
                    factory,
                    job_id=job_id,
                    claim_id=claim_id,
                    stage=stage,
                    progress_current=current,
                    progress_total=total,
                    lease_duration=lease_duration,
                )
            except Exception:
                active = False
            if not active:
                lease_lost.set()
            return active

    def report_progress(stage: str, current: int, total: int | None) -> None:
        with state_lock:
            state["stage"] = stage
            state["current"] = max(0, int(current))
            state["total"] = max(0, int(total)) if total is not None else None
        if not renew():
            raise SettlementRebuildLeaseLost(
                "settlement rebuild claim was lost during execution"
            )

    def watch() -> None:
        while not stop_event.wait(interval):
            if not renew():
                return

    report_progress("settle", 0, None)
    watchdog = Thread(
        target=watch,
        name=f"settlement-rebuild-heartbeat-{job_id}",
        daemon=True,
    )
    watchdog.start()
    try:
        yield report_progress
    finally:
        stop_event.set()
        watchdog.join(timeout=max(1.0, interval * 2.0))


def _finish_claimed_settlement_rebuild(
    factory: sessionmaker,
    *,
    job_id: str,
    claim_id: str,
    stats: SettlementStats,
) -> None:
    with session_scope(factory) as session:
        statement = select(JobRun).where(JobRun.job_id == job_id)
        if session.get_bind().dialect.name == "postgresql":
            statement = statement.with_for_update()
        job = session.scalar(statement.execution_options(populate_existing=True))
        finished_at = _database_utcnow(session)
        observed_lease_expires_at = (
            job.lease_expires_at if job is not None else None
        )
        active_lease_expires_at = (
            _as_utc(observed_lease_expires_at)
            if observed_lease_expires_at is not None
            else None
        )
        if (
            job is None
            or job.status != "running"
            or job.claim_token != claim_id
            or active_lease_expires_at is None
            or active_lease_expires_at <= finished_at
        ):
            raise SettlementRebuildLeaseLost(
                "settlement rebuild claim was lost before completion"
            )
        metadata = dict(job.metadata_json or {})
        metadata.update(
            {
                "stage": "SUCCEEDED",
                "claimId": None,
                "completedAt": finished_at.isoformat(),
                "result": {
                    "detailCount": stats.detail_count,
                    "issueCount": stats.issue_count,
                    "rankingCount": stats.ranking_count,
                    "monthlyCount": stats.monthly_count,
                },
            }
        )
        result = session.execute(
            update(JobRun)
            .where(
                JobRun.job_id == job_id,
                JobRun.job_name == SETTLEMENT_REBUILD_JOB_NAME,
                JobRun.status == "running",
                JobRun.claim_token == claim_id,
                JobRun.lease_expires_at == observed_lease_expires_at,
                JobRun.lease_expires_at > finished_at,
            )
            .values(
                status="success",
                success_count=stats.detail_count,
                failed_count=0,
                error_message=None,
                finished_at=finished_at,
                claim_token=None,
                lease_expires_at=None,
                heartbeat_at=finished_at,
                state_updated_at=finished_at,
                lease_owner=None,
                current_stage=None,
                rows_written=stats.detail_count,
                error_code=None,
                error_summary=None,
                metadata_json=metadata,
            )
            .execution_options(synchronize_session=False)
        )
        if result.rowcount != 1:
            raise SettlementRebuildLeaseLost(
                "settlement rebuild claim was lost before completion"
            )


def _fail_claimed_settlement_rebuild(
    factory: sessionmaker,
    *,
    job_id: str,
    claim_id: str,
    error_message: str,
    requires_new_job: bool = False,
) -> str | None:
    controlled_error = sanitize_error_message(error_message) or "结算重建失败，请重试。"
    with session_scope(factory) as session:
        statement = select(JobRun).where(JobRun.job_id == job_id)
        if session.get_bind().dialect.name == "postgresql":
            statement = statement.with_for_update()
        job = session.scalar(statement.execution_options(populate_existing=True))
        failed_at = _database_utcnow(session)
        observed_lease_expires_at = (
            job.lease_expires_at if job is not None else None
        )
        active_lease_expires_at = (
            _as_utc(observed_lease_expires_at)
            if observed_lease_expires_at is not None
            else None
        )
        if (
            job is None
            or job.status != "running"
            or job.claim_token != claim_id
            or active_lease_expires_at is None
            or active_lease_expires_at <= failed_at
        ):
            return None
        if reconcile_published_settlement_rebuild(
            session,
            job=job,
            reconciled_at=failed_at,
        ):
            return "reconciled"

        attempt_count = max(0, int(job.attempt_count or 0))
        max_attempts = max(
            1,
            min(
                DEFAULT_SETTLEMENT_REBUILD_MAX_ATTEMPTS,
                int(job.max_attempts or DEFAULT_SETTLEMENT_REBUILD_MAX_ATTEMPTS),
            ),
        )
        retryable = not requires_new_job and attempt_count < max_attempts
        metadata = dict(job.metadata_json or {})
        metadata.update(
            {
                "stage": "RETRY_QUEUED" if retryable else "FAILED",
                "claimId": None,
                "failureReason": controlled_error,
                "failedAt": failed_at.isoformat(),
                "recoveryState": (
                    "NEW_REBUILD_JOB_REQUIRED" if requires_new_job else
                    "REQUEUED_RETRYABLE_FAILURE"
                    if retryable
                    else "FAILED_ATTEMPTS_EXHAUSTED"
                ),
            }
        )
        result = session.execute(
            update(JobRun)
            .where(
                JobRun.job_id == job_id,
                JobRun.job_name == SETTLEMENT_REBUILD_JOB_NAME,
                JobRun.status == "running",
                JobRun.claim_token == claim_id,
                JobRun.lease_expires_at == observed_lease_expires_at,
                JobRun.lease_expires_at > failed_at,
            )
            .values(
                status="retry_wait" if retryable else "failed",
                next_retry_at=(
                    failed_at + timedelta(seconds=min(300, 30 * 2 ** (attempt_count - 1)))
                    if retryable else None
                ),
                success_count=0,
                failed_count=0 if retryable else 1,
                error_message=controlled_error,
                finished_at=None if retryable else failed_at,
                claim_token=None,
                lease_expires_at=None,
                heartbeat_at=None if retryable else failed_at,
                state_updated_at=failed_at,
                lease_owner=None,
                current_stage=None,
                progress_current=0 if retryable else job.progress_current,
                progress_total=None if retryable else job.progress_total,
                error_code=(
                    "SETTLEMENT_REBUILD_SOURCE_DRIFT" if requires_new_job else
                    "SETTLEMENT_REBUILD_RETRY_QUEUED"
                    if retryable
                    else "SETTLEMENT_REBUILD_ATTEMPTS_EXHAUSTED"
                ),
                error_summary=controlled_error,
                metadata_json=metadata,
            )
            .execution_options(synchronize_session=False)
        )
        if result.rowcount != 1:
            return None
        return "retry_wait" if retryable else "failed"


def _settlement_rebuild_source_run_id(
    factory: sessionmaker,
    *,
    job_id: str,
) -> str:
    with factory() as session:
        job = session.get(JobRun, job_id)
        metadata = dict(job.metadata_json or {}) if job is not None else {}
    value = metadata.get("source_run_id")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return job_id


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def run_settlement_rebuild_job(
    *,
    job_id: str,
    factory: sessionmaker,
    source_run_id: str | None = None,
    claimed_at: datetime | None = None,
    claim_id: str | None = None,
    lease_duration: timedelta = DEFAULT_SETTLEMENT_REBUILD_LEASE,
    heartbeat_interval_seconds: float | None = None,
) -> bool:
    """Run a settlement rebuild and publish its active lineage overlay."""

    if factory is None:
        raise RuntimeError("settlement rebuild requires a database session factory")
    with factory() as session:
        job = session.get(JobRun, job_id)
        publication_only = isinstance((job.metadata_json or {}).get("publication_only"), dict) if job else False
    if publication_only:
        from apps.worker.settlement_publication_only import run_settlement_publication_job
        return run_settlement_publication_job(
            factory, job_id=job_id, claim_id=claim_id, lease_duration=lease_duration,
            heartbeat_interval_seconds=heartbeat_interval_seconds,
        )
    if claim_id is None:
        claim_id = claim_settlement_rebuild_job(
            factory,
            job_id=job_id,
            claimed_at=claimed_at,
            lease_duration=lease_duration,
        )
    if claim_id is None:
        return False
    active_source_run_id = source_run_id or _settlement_rebuild_source_run_id(
        factory, job_id=job_id,
    )
    try:
        from src.dy_data.settlement_schedule import monthly_settlement_enabled
        if monthly_settlement_enabled():
            raise SettlementMonthLockedError("ordinary full settlement rebuild superseded by monthly calculation")
        with _settlement_rebuild_heartbeat_watchdog(
            factory,
            job_id=job_id,
            claim_id=claim_id,
            lease_duration=lease_duration,
            heartbeat_interval_seconds=heartbeat_interval_seconds,
        ) as report_progress:
            report_progress("settle", 0, None)
            # The legacy rebuild owns one transaction. Sparse overlay partitions
            # intentionally use independent transactions, so they start only after
            # the authoritative fee results are committed and visible.
            with session_scope(factory) as session:
                stats = rebuild_settlement(
                    session,
                    source_run_id=active_source_run_id,
                    progress_callback=report_progress,
                )
                # A rejected recomputation can retire every current pointer.
                # Its original fee history still proves which months it touched.
                economic_months = set(session.scalars(select(SettlementFeeResult.original_business_month).where(
                    SettlementFeeResult.original_business_month >= "2026-10",
                ).distinct()))
                economic_months.update(session.scalars(select(SettlementStatement.statement_month).where(
                    SettlementStatement.is_current.is_(True), SettlementStatement.statement_month >= "2026-10",
                ).distinct()))
                _require_publication_qualification(session, tuple(sorted(economic_months)))
                _fence_settlement_rebuild_commit(
                    session, job_id=job_id, claim_id=claim_id,
                    stage="legacy_projection_committed",
                    lease_duration=lease_duration,
                )
            report_progress(
                "publish_projection", stats.detail_count, stats.detail_count
            )
            refresh_active_settlement_lineage(
                factory,
                job_id=job_id,
                claim_id=claim_id,
                progress_callback=report_progress,
                lease_duration=lease_duration,
            )
            report_progress(
                "projection_published", stats.detail_count, stats.detail_count
            )
        _finish_claimed_settlement_rebuild(
            factory, job_id=job_id, claim_id=claim_id, stats=stats,
        )
    except SettlementRebuildLeaseLost:
        raise
    except Exception as exc:
        transition = _fail_claimed_settlement_rebuild(
            factory, job_id=job_id, claim_id=claim_id, error_message=str(exc),
            requires_new_job=isinstance(exc, (BillingSourceDriftError, SettlementMonthLockedError)),
        )
        if transition == "reconciled":
            return True
        raise
    return True


def run_settlement_month_rebuild_job(
    *,
    job_id: str,
    factory: sessionmaker,
    business_month: str,
    source_run_id: str | None = None,
    claimed_at: datetime | None = None,
    claim_id: str | None = None,
    lease_duration: timedelta = DEFAULT_SETTLEMENT_REBUILD_LEASE,
    heartbeat_interval_seconds: float | None = None,
) -> bool:
    """Rebuild exactly one business month without touching any other month.

    Only the fee results of coupons whose latest non-cancelled valid verify
    falls in ``business_month`` are recomputed, and the publication plan is
    bounded to that month, so no other month's projection, commission result or
    statement can change.  Nothing is deleted globally: unlike
    ``rebuild_settlement`` this entry never clears the shared projections.
    """

    if factory is None:
        raise RuntimeError("settlement rebuild requires a database session factory")
    with factory() as session:
        job = session.get(JobRun, job_id)
        publication_only = isinstance((job.metadata_json or {}).get("publication_only"), dict) if job else False
    if publication_only:
        from apps.worker.settlement_publication_only import run_settlement_publication_job
        return run_settlement_publication_job(
            factory, job_id=job_id, claim_id=claim_id, lease_duration=lease_duration,
            heartbeat_interval_seconds=heartbeat_interval_seconds,
        )
    if not _MONTH_KEY_PATTERN.match(business_month):
        raise ValueError(f"invalid business month: {business_month}")
    if claim_id is None:
        claim_id = claim_settlement_rebuild_job(
            factory,
            job_id=job_id,
            claimed_at=claimed_at,
            lease_duration=lease_duration,
        )
    if claim_id is None:
        return False
    active_source_run_id = source_run_id or _settlement_rebuild_source_run_id(
        factory, job_id=job_id,
    )
    try:
        from apps.worker.month_close import MONTHLY_CLOSE_POLICY
        from src.dy_data.settlement_schedule import monthly_settlement_enabled

        with factory() as session:
            job = session.get(JobRun, job_id)
            metadata = (job.metadata_json or {}) if job is not None else {}
        official_monthly = metadata.get("monthly_close_policy") == MONTHLY_CLOSE_POLICY
        monthly_enabled = monthly_settlement_enabled()
        if metadata.get("monthly_close_policy") and not official_monthly:
            raise SettlementSourceNotReady("monthly close policy changed; await a new source-versioned close job")
        if official_monthly and (business_month < "2026-10" or not monthly_enabled):
            raise SettlementSourceNotReady("certified monthly close is not enabled for this business month")
        if monthly_enabled and not official_monthly and business_month >= "2026-10":
            raise SettlementMonthLockedError("legacy settlement close superseded by monthly calculation")
        if official_monthly:
            return _run_certified_month_close(
                factory, job_id=job_id, claim_id=claim_id, business_month=business_month,
                source_run_id=active_source_run_id, lease_duration=lease_duration,
                heartbeat_interval_seconds=heartbeat_interval_seconds,
            )
        with _settlement_rebuild_heartbeat_watchdog(
            factory,
            job_id=job_id,
            claim_id=claim_id,
            lease_duration=lease_duration,
            heartbeat_interval_seconds=heartbeat_interval_seconds,
        ) as report_progress:
            report_progress("settle_month", 0, None)
            with session_scope(factory) as session:
                if business_month >= "2026-10":
                    from apps.worker.account_qualification import freeze_month, frozen_version, AccountQualificationError
                    try:
                        try:
                            qualification = frozen_version(session, business_month)
                        except AccountQualificationError:
                            qualification = freeze_month(session, business_month)
                    except AccountQualificationError as exc:
                        raise SettlementSourceNotReady("month-end account qualification is not ready") from exc
                    job = session.get(JobRun, job_id)
                    expected = (job.metadata_json or {}).get("account_qualification_version_id") if job else None
                    if expected is not None and expected != qualification.version_id:
                        raise SettlementSourceNotReady("month-end account qualification version changed")
                    if job is not None:
                        job.metadata_json = {**(job.metadata_json or {}),
                                             "account_qualification_version_id": qualification.version_id}
                    _verify_month_calculation_input(session, business_month, job)
                coupon_ids = select_coupon_ids_by_verify_business_month(
                    session, business_month
                )
                stats = rebuild_dual_fee_results(
                    session,
                    calculation_run_id=active_source_run_id,
                    coupon_ids=coupon_ids,
                )
                # Source-readiness gate: a month without a single current
                # commission result is not billable.  Fail before any
                # publication so the job cannot report a successful no-op.
                ready_results = count_current_fee_results_for_month(
                    session, business_month
                )
                if ready_results == 0:
                    raise SettlementSourceNotReady(
                        "no billable source for business month "
                        f"{business_month}: candidates={len(coupon_ids)} "
                        f"current_results={ready_results}"
                    )
                _require_publication_qualification(session, (business_month,))
                _verify_month_calculation_input(session, business_month, session.get(JobRun, job_id))
                _fence_settlement_rebuild_commit(
                    session, job_id=job_id, claim_id=claim_id,
                    stage="business_month_committed",
                    lease_duration=lease_duration,
                )
            report_progress(
                "publish_projection", stats.result_count, stats.result_count
            )
            refresh_active_settlement_lineage(
                factory,
                job_id=job_id,
                claim_id=claim_id,
                progress_callback=report_progress,
                lease_duration=lease_duration,
                months=(business_month,),
            )
            report_progress(
                "projection_published", stats.result_count, stats.result_count
            )
        _finish_claimed_settlement_rebuild(
            factory, job_id=job_id, claim_id=claim_id,
            stats=SettlementStats(
                detail_count=stats.result_count,
                issue_count=stats.blocked_count,
                ranking_count=0,
                monthly_count=0,
            ),
        )
    except SettlementRebuildLeaseLost:
        raise
    except SettlementMonthLockedError:
        _fail_claimed_settlement_rebuild(
            factory, job_id=job_id, claim_id=claim_id,
            error_message=f"business month locked: {business_month}",
            requires_new_job=True,
        )
        raise
    except SettlementSourceNotReady as exc:
        # Late-arriving source may still make the month billable, so this is a
        # retryable failure rather than a terminal one.
        _fail_claimed_settlement_rebuild(
            factory, job_id=job_id, claim_id=claim_id,
            error_message=str(exc),
            requires_new_job=False,
        )
        raise
    except Exception as exc:
        transition = _fail_claimed_settlement_rebuild(
            factory, job_id=job_id, claim_id=claim_id, error_message=str(exc),
            requires_new_job=isinstance(exc, BillingSourceDriftError),
        )
        if transition == "reconciled":
            return True
        raise
    return True


def _run_certified_month_close(
    factory: sessionmaker, *, job_id: str, claim_id: str, business_month: str, source_run_id: str,
    lease_duration: timedelta, heartbeat_interval_seconds: float | None,
) -> bool:
    from apps.worker.account_qualification import frozen_version
    from apps.worker.month_close import previous_business_month
    from apps.worker.monthly_close_scope import inspect_month_close_scope, record_month_close
    from apps.worker.settlement import select_coupon_ids_for_monthly_cancellations, select_coupon_ids_for_monthly_refunds
    from apps.worker.standalone_month_close import APPROVAL_KEY, VERIFIED_AMOUNTS_APPROVAL_KEY, standalone_close_month

    if business_month > previous_business_month():
        raise SettlementSourceNotReady("unfinished business month cannot be billed")
    if source_run_id != job_id:
        raise ValueError("monthly close requires its own calculation run identity")
    with _settlement_rebuild_heartbeat_watchdog(
        factory, job_id=job_id, claim_id=claim_id, lease_duration=lease_duration,
        heartbeat_interval_seconds=heartbeat_interval_seconds,
    ) as report_progress:
        with session_scope(factory) as session:
            job = session.get(JobRun, job_id)
            metadata = dict(job.metadata_json or {})
            existing = session.get(SettlementMonthClose, business_month)
            already_certified = existing is not None and (existing.is_complete or existing.source_job_id == job_id)
            if not already_certified:
                qualification = frozen_version(session, business_month)
                if qualification.version_id != metadata.get("account_qualification_version_id"):
                    raise SettlementSourceNotReady("month-end account qualification version changed")
                if standalone_close_month(session, qualification.version_id) == business_month:
                    session.info[APPROVAL_KEY] = business_month
                _verify_month_calculation_input(session, business_month, job)
                primary_coupons = select_coupon_ids_by_verify_business_month(session, business_month, monthly=True)
                refund_coupons = select_coupon_ids_for_monthly_refunds(session, business_month)
                cancellation_coupons = select_coupon_ids_for_monthly_cancellations(session, business_month)
                from apps.worker.laike_close.review import begin_review
                review = begin_review(session, business_month)
                stats = rebuild_dual_fee_results(
                    session, calculation_run_id=source_run_id,
                    coupon_ids=(*primary_coupons, *refund_coupons, *cancellation_coupons),
                    accounting_month=business_month, progress_callback=report_progress,
                )
                scope = inspect_month_close_scope(
                    session, month=business_month, calculation_run_id=source_run_id, coupon_ids=primary_coupons,
                    qualification_version_id=qualification.version_id,
                )
                if approval_id := metadata.get(VERIFIED_AMOUNTS_APPROVAL_KEY):
                    scope = replace(scope, verified_amounts_approval_id=approval_id)
                if review is not None:
                    scope = review.filter_scope(session, scope, job_id, primary_coupons)
                scope, carryforward_stores = _certify_monthly_balance_inputs(session, scope)
                if review is not None:
                    review.withhold_blocked(scope.blocked_store_ids)
                _verify_month_calculation_input(session, business_month, job)
                if not scope.can_publish:
                    record_month_close(session, scope, job_id=job_id, input_sha256=metadata["calculation_input_sha256"])
                metadata["monthly_close_outcome"] = {
                    "complete": scope.complete, "blocked_store_count": len(scope.blocked_store_ids),
                    "unscoped_issue_count": scope.unscoped_issue_count,
                    "preceding_scope_unresolved": scope.preceding_scope_unresolved,
                }
                job.metadata_json = metadata
                _fence_settlement_rebuild_commit(session, job_id=job_id, claim_id=claim_id,
                                                  stage="business_month_committed")
        if not already_certified and scope.can_publish:
            report_progress("publish_projection", 0, 1)
            refresh_active_settlement_lineage(
                factory, job_id=job_id, claim_id=claim_id, months=(business_month,),
                monthly_scope=scope, carryforward_stores=carryforward_stores,
                source_guard=lambda session: _verify_month_calculation_input(
                    session, business_month, session.get(JobRun, job_id),
                ),
                lease_duration=lease_duration, progress_callback=report_progress,
            )
        result_count = 0 if already_certified else stats.result_count
        issue_count = 0 if already_certified else stats.blocked_count
    _finish_claimed_settlement_rebuild(
        factory, job_id=job_id, claim_id=claim_id,
        stats=SettlementStats(detail_count=result_count, issue_count=issue_count, ranking_count=0, monthly_count=0),
    )
    return True


def _certify_monthly_balance_inputs(session, scope):
    from apps.worker.account_qualification import FIRST_MONTH
    from apps.worker.monthly_close_scope import current_frozen_stores, preceding_period_has_no_statement
    from apps.worker.monthly_statement_balances import (
        MonthlyBalanceNotReady, carryforward_store_ids, preceding_statement_for_balance, previous_month,
    )
    from apps.worker.settlement import materialize_deferred_monthly_adjustments
    from apps.worker.standalone_month_close import standalone_close_month

    if scope.unscoped_issue_count:
        return scope, ()
    if standalone_close_month(session, scope.qualification_version_id) == scope.month:
        return scope, ()
    carried = carryforward_store_ids(session, month=scope.month)
    frozen = current_frozen_stores(session, scope.month)
    blocked = set(scope.blocked_store_ids)
    preceding_unresolved = False
    if scope.month > FIRST_MONTH:
        earlier_month = previous_month(scope.month)
        preceding_scope = session.get(SettlementMonthClose, earlier_month)
        preceding_unresolved = preceding_scope is None or preceding_scope.unscoped_issue_count > 0
        if preceding_scope is not None:
            blocked.update(set(preceding_scope.blocked_store_ids) - current_frozen_stores(session, earlier_month))
    blocked.update(materialize_deferred_monthly_adjustments(session, month=scope.month))
    relation = _sparse_authority_relation((scope.month,), monthly_scope=scope)
    stores = set(session.scalars(select(relation.c.store_id).distinct())) | carried
    stores.update(session.scalars(select(SettlementStatement.store_id).where(
        SettlementStatement.is_current.is_(True), SettlementStatement.statement_month == scope.month,
    )))
    for store_id in stores - frozen - blocked:
        if not store_id:
            raise SettlementSourceNotReady("monthly source cannot establish the responsible store")
        try:
            preceding_statement_for_balance(session, store_id=store_id, month=scope.month, first_month=FIRST_MONTH,
                preceding_period_has_no_statement=preceding_period_has_no_statement(
                    session, store_id=store_id, month=scope.month,
                ))
        except MonthlyBalanceNotReady:
            blocked.add(store_id)
    return replace(scope, blocked_store_ids=frozenset(blocked), preceding_scope_unresolved=preceding_unresolved
                  ), tuple(sorted(carried - blocked))


def settlement_month_scope_metadata(business_month: str) -> dict[str, str]:
    """Build the durable job metadata that selects the month-scoped entry."""

    if not _MONTH_KEY_PATTERN.match(business_month):
        raise ValueError(f"invalid business month: {business_month}")
    return {
        SETTLEMENT_SCOPE_KEY: SETTLEMENT_SCOPE_BUSINESS_MONTH,
        SETTLEMENT_SCOPE_MONTH_KEY: business_month,
    }


def scoped_business_month(metadata: object) -> str | None:
    """Return the requested month when a job is month-scoped, else ``None``."""

    if not isinstance(metadata, dict):
        return None
    if metadata.get(SETTLEMENT_SCOPE_KEY) != SETTLEMENT_SCOPE_BUSINESS_MONTH:
        return None
    value = metadata.get(SETTLEMENT_SCOPE_MONTH_KEY)
    if not isinstance(value, str) or not _MONTH_KEY_PATTERN.match(value):
        return None
    return value


__all__ = [
    "SETTLEMENT_REBUILD_JOB_NAME",
    "SETTLEMENT_REBUILD_SPARSE_BATCH_SIZE",
    "SETTLEMENT_SCOPE_BUSINESS_MONTH",
    "SETTLEMENT_SCOPE_KEY",
    "SETTLEMENT_SCOPE_MONTH_KEY",
    "SettlementMonthLockedError",
    "SettlementRebuildLeaseLost",
    "claim_latest_settlement_rebuild_job",
    "claim_settlement_rebuild_job",
    "heartbeat_settlement_rebuild_job",
    "reconcile_published_settlement_rebuild",
    "refresh_active_settlement_lineage",
    "run_settlement_month_rebuild_job",
    "run_settlement_rebuild_job",
    "scoped_business_month",
    "settlement_month_scope_metadata",
]
