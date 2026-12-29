"""Source tracking and conservative multi-transaction materialization guard.

Migration installs statement triggers for SOURCE_TABLES. The guard delays
publication while a known business writer owns a multi-transaction operation;
it cannot certify an uninstrumented writer or repair a partially failed job.
"""

import hashlib
import json
from datetime import UTC, datetime
from zoneinfo import ZoneInfo
from sqlalchemy import func, inspect, or_, select, text
from sqlalchemy.orm import Session

from .schema import source_counters

_FINANCE_SHARED = (
    "historical_sale_attribution_decisions",
    "account_qualification_version",
    "dim_stores", "dim_sku_product_rules", "clue_center_orders", "raw_douyin_orders",
    "raw_douyin_verify_records", "settlement_order_details", "agg_store_ranking",
    "agg_store_monthly_settlement", "settlement_ranking_overlay", "settlement_monthly_overlay",
    "settlement_projection_active", "settlement_projection_generation",
    "settlement_projection_partition_manifest", "settlement_projection_compaction_closure",
    "settlement_statement", "settlement_month_close", "settlement_statement_balance",
)
_CLUE_TASK_SOURCES = (
    "clue_assignment_rounds", "clue_follow_up_records", "clue_master_leads", "clue_center_orders",
    "clue_order_status_events",
    "dim_sku_product_rules", "raw_douyin_orders", "raw_douyin_clues", "raw_douyin_order_coupons",
    "raw_douyin_verify_records", "raw_douyin_refund_records", "douyin_refund_event",
    "settlement_order_details", "dim_store_poi_mappings", "dim_stores",
)
MODULE_SOURCE_TABLES: dict[str, tuple[str, ...]] = {
    "daily-commission": (
        "dim_stores", "dim_store_poi_mappings", "dim_sku_product_rules", "raw_douyin_orders",
        "raw_douyin_order_coupons", "raw_douyin_verify_records", "douyin_refund_event", "raw_douyin_refund_records",
        "sku_fee_rule", "settlement_scope_rule", "dim_non_commission_owner_accounts", "clue_center_orders",
        "account_qualification_observation", "account_qualification_snapshot", "monthly_store_evidence_snapshot",
        "settlement_month_close", "settlement_fee_result", "settlement_fee_result_current", "settlement_fee_adjustment",
    ),
    "douyin-ranking": _CLUE_TASK_SOURCES + (
        "dim_aweme_accounts", "raw_aweme_bindings",
        "ranking_store_org_history", "ranking_area_corrections", "ranking_store_eligibility", "ranking_lead_org_bindings",
    ),
    "sales": ("settlement_order_details", "dim_stores", "dim_sku_product_rules"),
    "clue-overview": _CLUE_TASK_SOURCES + (
        "dim_aweme_accounts", "raw_aweme_bindings",
        "dim_store_org_assignments", "ranking_store_org_history", "users", "user_store_scopes",
    ),
    "settlement": _FINANCE_SHARED + (
        "data_quality_issues", "raw_douyin_order_coupons", "store_finance_profile", "monthly_store_evidence_snapshot",
        "settlement_statement_line", "settlement_statement_entry", "settlement_fee_result",
        "settlement_fee_result_current", "settlement_fee_adjustment",
    ),
    "finance": _FINANCE_SHARED + (
        "settlement_statement_confirmation", "promotion_invoice", "promotion_invoice_allocation",
        "invoice_record", "invoice_status_event", "store_finance_profile",
        "management_carryforward_application", "sap_suggestion", "finance_operation_audit", "finance_import_batch",
        "settlement_statement_visibility",
    ),
}
SOURCE_TABLES = tuple(sorted({name for names in MODULE_SOURCE_TABLES.values() for name in names}))

# Snapshot locks cover reads, not only tracked refresh dependencies. Keep this
# separate from SOURCE_TABLES: adding a read lock is not a tracker migration.
_SNAPSHOT_COMMON_TABLES = (
    "job_runs", "dashboard_publication_source_counters",
    "dashboard_publication_runs", "dashboard_publication_heads",
)
_SNAPSHOT_EXTRA_TABLES: dict[str, tuple[str, ...]] = {
    "daily-commission": (),
    "douyin-ranking": ("dashboard_ranking_lead_bindings", "dashboard_ranking_info"),
    "sales": (),
    "clue-overview": ("clue_daily_editions", "clue_daily_deliveries"),
    "settlement": (
        "settlement_statement_confirmation", "settlement_dispute", "promotion_invoice_allocation",
        "invoice_record", "settlement_carryforward_source", "settlement_carryforward_application",
    ),
    "finance": ("settlement_fee_result", "settlement_statement_entry", "settlement_statement_line"),
}


def snapshot_source_tables(module: str) -> tuple[str, ...]:
    """Declare physical relations read by the audited built-in builders.

    ACCESS SHARE protects the MVCC snapshot from TRUNCATE/DDL while allowing
    normal source DML. Names are code-owned declarations, never request input.
    """
    return tuple(sorted(set(MODULE_SOURCE_TABLES[module])
                        | set(_SNAPSHOT_COMMON_TABLES) | set(_SNAPSHOT_EXTRA_TABLES[module])))

# Only changed analytical contracts participate; finance keeps its immutable amount contract.
MODULE_CONTRACT_VERSIONS = {
    "sales": "product-type-v2",
    "clue-overview": "product-type-v2",
    "settlement": "commission-product-type-v5-monthly-ranking",
}
TASK_METRICS_CONTRACT_VERSIONS = {"clue-overview": "clue-task-v5", "douyin-ranking": "clue-task-v3"}


def effective_organization_version(session: Session, cutoff: datetime) -> tuple[str, str | None]:
    """Select the same one-roster boundary used by frozen clue organizations.

    No effective roster while future history exists means an empty historical
    catalog, not a revival of the compatibility roster. The token changes only
    at an actual effective version transition, not on every polling interval.
    """
    from ..ranking_schema_v1 import org_history

    if inspect(session.connection()).has_table(org_history.name):
        cutoff = cutoff.replace(tzinfo=UTC) if cutoff.tzinfo is None else cutoff.astimezone(UTC)
        bound = cutoff.replace(tzinfo=None) if session.get_bind().dialect.name == "sqlite" else cutoff
        version = session.scalar(select(org_history.c.mapping_version).where(
            org_history.c.effective_from <= bound,
        ).order_by(org_history.c.effective_from.desc(), org_history.c.mapping_version.desc()).limit(1))
        if version is not None:
            return "history", version
        if session.scalar(select(org_history.c.mapping_version).limit(1)) is not None:
            return "history", None
    return "legacy", None


def source_fingerprint(session: Session, module: str | None = None, *, now: datetime | None = None) -> str:
    """Read small counters and explicit time boundaries, never fact-row hashes."""
    required = set(SOURCE_TABLES if module is None else MODULE_SOURCE_TABLES[module])
    rows = session.execute(select(source_counters.c.source_name, source_counters.c.generation)
                           .where(source_counters.c.source_name.in_(required))
                           .order_by(source_counters.c.source_name)).all()
    if not required.issubset({row.source_name for row in rows}):
        # A half-installed tracker must never look like an unchanged source.
        from .lifecycle import PublicationError
        raise PublicationError("PUBLICATION_SOURCE_TRACKING_INCOMPLETE", "来源变化跟踪不完整，暂缓更新", 503)
    cutoff = now or datetime.now(UTC)
    cutoff = cutoff.replace(tzinfo=UTC) if cutoff.tzinfo is None else cutoff.astimezone(UTC)
    time_token = {}
    if module in {None, "clue-overview"}:
        time_token["clue_organization"] = effective_organization_version(session, cutoff)
        from ..clue_daily import SHANGHAI, source_window, wecom_revision
        from ..clue_daily_wecom import previous_revision
        report_day = cutoff.astimezone(SHANGHAI).date()
        generations = source_window(session, report_day)
        # With no new finalized daily pair, midnight alone must not rebuild the clue overview.
        time_token["daily_v1"] = [(day.isoformat(), revision) for day, revision in generations.items()]
        if report_day in generations:
            time_token["wecom_v33"] = (wecom_revision(session, report_day), previous_revision(session, report_day))
            # Tasks enter the next-24h window even in the absence of business writes.
            time_token["daily_expiry_window"] = int(cutoff.timestamp()) // 900
    if module in {None, "finance", "settlement"}:
        time_token["shanghai_month"] = cutoff.astimezone(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m")
        from . import period_readiness
        time_token["financial_periods"] = period_readiness.fingerprint(period_readiness.capture(session, cutoff))
    payload = {"sources": [tuple(row) for row in rows], "time": time_token}
    if module == "settlement":
        # Observe the first successful post-rollout head even if its sources
        # stayed unchanged. Earlier availability has no durable timestamp.
        payload["statement_visibility"] = "v1"
        payload["commission_period"] = "redemption-and-posted-adjustments-from-2026-12"
    if module == "douyin-ranking":
        # A rebuild dependency, not a wire-format change: old complete heads
        # remain readable until a new immutable ranking is ready.
        payload["order_attribution_version"] = "historical-store-account-v1"
    if module in MODULE_CONTRACT_VERSIONS:
        payload["contract_version"] = MODULE_CONTRACT_VERSIONS[module]
    if module in TASK_METRICS_CONTRACT_VERSIONS:
        payload["task_metrics_contract"] = TASK_METRICS_CONTRACT_VERSIONS[module]
        # Calculation change only: keep archived publications and their wire contract readable.
        from ..clue_task_metrics import TASK_METRIC_VERSION
        payload["task_metric_calculation"] = TASK_METRIC_VERSION
        payload["management_verification"] = "in-scope-since-receipt-v1"
        if module == "clue-overview":
            payload["wecom_sales_population"] = "national-v2"
            payload["wecom_distribution"] = "assigned-orders-v1"
    return hashlib.sha256(json.dumps(payload, separators=(",", ":")).encode()).hexdigest()


def assert_sources_ready(session: Session, *, exclude_repair_run_id: str | None = None) -> None:
    """Fail closed around known multi-transaction writers, without blocking them."""
    from .lifecycle import PublicationError  # Avoid the lifecycle/source import cycle.

    existing = set(inspect(session.connection()).get_table_names())
    if "job_runs" not in existing:
        raise PublicationError("PUBLICATION_SOURCE_STATE_UNKNOWN", "缺少来源任务状态，暂缓更新", 503)
    busy = session.execute(text(
        "SELECT 1 FROM job_runs WHERE status IN ('running', 'retry_wait') "
        "AND (job_kind IN ('date_sync', 'parent_sync', 'finalize', 'product_sync') "
        "OR job_name IN ('collect_and_settle', 'settlement_rebuild', 'manual_backend_aweme_export', "
        "'manual_sync', 'collect_once', 'settlement_compaction')) LIMIT 1"
    )).first()
    if busy:
        raise PublicationError("PUBLICATION_SOURCE_BUSY", "业务数据正在物化，保留上一完整版本", 503)
    from apps.api.dy_api.models import JobRun

    # A replay's event writes can finish before materialization/settlement.
    # Keep the last complete dashboard until that downstream work is verified.
    # The replay itself may exclude only its own repair audit, never a normal
    # source writer. Missing recovery metadata is deliberately not a release.
    pending_repair = session.scalar(select(JobRun.job_id).where(
        JobRun.job_name == "refund_evidence_replay",
        JobRun.job_id != (exclude_repair_run_id or ""),
        or_(
            JobRun.status.in_(("running", "retry_wait", "partial")),
            func.coalesce(JobRun.metadata_json["needs_downstream_processing"].as_boolean(), True).is_(True),
        ),
    ).limit(1))
    if pending_repair is not None:
        raise PublicationError("PUBLICATION_SOURCE_BUSY", "退款修复尚未完成后续核验，保留上一完整版本", 503)


def writer_lock_keys() -> tuple[int, ...]:
    """Share the actual writer lock identities without importing calculators."""
    # settlement_rebuild.SETTLEMENT_REBUILD_CLAIM_LOCK_KEY serializes claim
    # selection only. Holding it shared prevents a NEW rebuild from starting;
    # assert_sources_ready detects one already running. The other key is
    # clue_allocation._advisory_lock_key(MASTER_MATERIALIZATION_LOCK).
    # HEAVY_SYNC_CLAIM_LOCK_KEY also protects normal collection and bounded
    # refund replay admission. Detect already-running writers above, and hold
    # this shared lock to prevent a new claim after the readiness check.
    return (0x4459444154410087, 661893198734880846, int.from_bytes(
        hashlib.sha256(b"clue-allocation-master-materialization").digest()[:8], "big", signed=True,
    ))


def tracking_ddl(table_name: str) -> tuple[str, ...]:
    """Return allowlisted PostgreSQL DDL for the integrating migration.

    Install the function once, seed each existing table's counter, then install
    its trigger. Counter increments and source DML roll back together.
    """
    if table_name not in SOURCE_TABLES:
        raise ValueError("source table is not allowlisted")
    return (
        "CREATE OR REPLACE FUNCTION dashboard_publication_track_change() RETURNS trigger "
        "LANGUAGE plpgsql AS $$ BEGIN UPDATE dashboard_publication_source_counters "
        "SET generation = generation + 1, changed_at = clock_timestamp() "
        "WHERE source_name = TG_TABLE_NAME; "
        "IF NOT FOUND THEN RAISE EXCEPTION 'dashboard publication source counter missing'; END IF; "
        "RETURN NULL; END $$",
        f"INSERT INTO dashboard_publication_source_counters (source_name, generation, changed_at) "
        f"VALUES ('{table_name}', 0, clock_timestamp()) ON CONFLICT (source_name) DO NOTHING",
        f'CREATE TRIGGER dashboard_publication_change AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE '
        f'ON "{table_name}" FOR EACH STATEMENT EXECUTE FUNCTION dashboard_publication_track_change()',
    )
