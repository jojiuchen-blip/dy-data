from __future__ import annotations

import csv
import io
import json
import math
import os
import re
from collections.abc import Generator, Iterable, Sequence
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import Depends

try:
    from sqlalchemy import select, text
except ImportError:  # pragma: no cover - covered only in stripped runtime images.
    select = None  # type: ignore[assignment]
    text = None

try:
    from apps.api.dy_api.models import (
        ClueAssignmentRound,
        ClueFollowUpRecord,
        DimNonCommissionOwnerAccount,
        DimSkuProductRule,
        ProductTypeVisibilitySetting,
    )
    from apps.api.dy_api.rule_utils import normalize_owner_account_name
except ImportError:  # pragma: no cover - covered only in stripped runtime images.
    ClueAssignmentRound = None  # type: ignore[assignment]
    ClueFollowUpRecord = None  # type: ignore[assignment]
    DimNonCommissionOwnerAccount = None  # type: ignore[assignment]
    DimSkuProductRule = None  # type: ignore[assignment]
    ProductTypeVisibilitySetting = None  # type: ignore[assignment]
    normalize_owner_account_name = None  # type: ignore[assignment]

try:
    from apps.worker.pipeline import build_douyin_client_from_env
except ImportError:  # pragma: no cover - covered only in stripped runtime images.
    build_douyin_client_from_env = None  # type: ignore[assignment]

from apps.worker.clue_follow_up_state import (
    apply_follow_up_action,
    can_reveal_current_order_phone,
    soft_delete_follow_up_record,
)
from src.dy_data.clue_access import can_access_clue_store
from src.dy_data.phones import normalize_phone, mask_phone, is_online_cipher, phone_source_fingerprint
from src.dy_data.settlement_schedule import monthly_settlement_enabled
from ..clue_phone_cache import get_phone, put_phone
from ..clue_phone_filters import matching_phone_order_ids
from ..clue_verification_facts import enrich_verification_facts, verification_exists_sql
from ..clue_task_metrics import load_clue_task_facts, load_self_store_verifications
from ..clue_product_scope import validate_product_scope
from ..export_metadata import export_filter_header
from apps.worker.order_status import ACTIVE_ORDER_STATUSES, PAID_ORDER_STATUSES
from apps.worker.projection_lineage import (
    MAX_LINEAGE_DEPTH,
    MAX_PARTITION_KEYS,
    LineageError,
    PartitionResolution,
    active_generation_id,
    resolve_projection_partitions,
)


SENSITIVE_ERROR_RE = re.compile(
    r"(?i)(cookie|token|secret|password|passwd|authorization|credential)"
)
FILE_PATH_RE = re.compile(
    r"(?:(?:[A-Za-z]:\\|/)(?:Users|home|root|var|tmp|opt|data|mnt)[^\s,;]*)"
)
SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
BUSINESS_CLUE_EXECUTION_MODE = "formal"
# User-facing clue surfaces use the formal assignment date as their lower bound.
# Keep this display boundary separate from source collection, eligibility, and
# audit data so historical records remain available to their existing owners.
CLUE_VISIBLE_ASSIGNED_AT = datetime(2026, 9, 1, 0, 0, tzinfo=SHANGHAI_TZ)
CLUE_ROUND_STORE_NAME_SQL = (
    "COALESCE(round_store.display_name, NULLIF(r.assigned_store_name, ''), r.assigned_store_id)"
)


def _clue_store_names_cte(session: Any, params: dict[str, Any]) -> str:
    """Match the effective roster as a whole. A missing store must not revive an old binding."""
    from ..dashboard_publications.sources import effective_organization_version

    mode, version = effective_organization_version(session, datetime.now(timezone.utc))
    if mode == "history":
        params["display_org_version"] = version
        roster = """SELECT store_id, store_name AS service_name
                    FROM ranking_store_org_history WHERE mapping_version = :display_org_version"""
        join_key = "org.store_id = store.store_id"
    else:
        roster = """SELECT service_store_code, service_store_name AS service_name
                    FROM dim_store_org_assignments WHERE is_active"""
        join_key = "org.service_store_code = store.service_store_code"
    return f"""
    WITH clue_store_display_names AS (
        SELECT store.store_id, store.store_name AS source_name,
               CASE
                   WHEN NULLIF(TRIM(store.store_name), '') IS NULL THEN NULL
                   WHEN COUNT(*) OVER (PARTITION BY TRIM(store.store_name)) > 1 THEN
                       COALESCE(NULLIF(TRIM(org.service_name), ''), store.store_name)
                       || ' (' || store.store_id || ')'
                   ELSE store.store_name
               END AS display_name
        FROM dim_stores store
        LEFT JOIN ({roster}) org ON {join_key}
    )
    """


_SESSION_FACTORY: Any | None = None
FOLLOW_UP_RESULTS = {
    "appointment",
    "further_follow_up",
    "lost",
    "unreachable",
    "request_store_change",
    "success",  # legacy history only
}
CURRENT_OPERABLE_ROUND_STATUSES = {"active_unfollowed", "active_followed"}
CLUE_VERIFICATION_STATUSES = [
    "unverified",
    "self_store_verified",
    "other_store_verified",
]
UTF8_BOM = "\ufeff"
ALL_MONTHS = "all"
ALL_STORES_OPTION = {"store_id": "", "store_name": "全部门店"}
MAX_SALES_CYCLE_SAMPLE_POINTS = 90
# First month of the formal settlement window; mirrors the API contract value in
# ``meta/filters.formal_period_start_month``.
FORMAL_PERIOD_START_MONTH = "2026-08"

FEE_DIRECTION_TO_DB = {"PROMOTION": 1, "MANAGEMENT": 2}
FEE_DIRECTION_FROM_DB = {value: key for key, value in FEE_DIRECTION_TO_DB.items()}
PERIOD_TYPE_TO_DB = {"MONTHLY": 1, "CUMULATIVE": 2}
STATEMENT_STATUS_FROM_DB = {
    1: "GENERATING",
    2: "PENDING_CONFIRMATION",
    3: "CONFIRMED",
    4: "LOCKED",
}
RESULT_STATUS_FROM_DB = {
    1: "VALID",
    2: "SUPERSEDED",
    3: "DATA_QUALITY_BLOCKED",
}
ADJUSTMENT_TYPE_FROM_DB = {
    1: "PARTIAL_REFUND",
    2: "FULL_REFUND",
    3: "VERIFY_CANCELLED",
    4: "MANUAL_CORRECTION",
}


class ReportingValidationError(ValueError):
    def __init__(self, message: str, *, field: str = "request") -> None:
        self.field = field
        super().__init__(message)


class ReportingPermissionError(PermissionError):
    pass


def generated_at() -> datetime:
    return datetime.now(SHANGHAI_TZ)


def with_utf8_bom(csv_text: str) -> str:
    return csv_text if csv_text.startswith(UTF8_BOM) else f"{UTF8_BOM}{csv_text}"


def request_id(request: Any) -> str:
    existing = getattr(request.state, "reporting_request_id", None)
    if existing:
        return str(existing)
    provided = (request.headers.get("X-Request-ID") or "").strip()
    value = provided or f"req_{uuid4().hex}"
    request.state.reporting_request_id = value
    return value


def camelize(value: Any) -> Any:
    if isinstance(value, dict):
        return {_camelize_key(str(key)): camelize(item) for key, item in value.items()}
    if isinstance(value, list):
        return [camelize(item) for item in value]
    if isinstance(value, tuple):
        return [camelize(item) for item in value]
    if isinstance(value, Decimal):
        return format(value, "f")
    return value


def _camelize_key(value: str) -> str:
    head, *tail = value.split("_")
    return head + "".join(part[:1].upper() + part[1:] for part in tail)


def sanitize_error_message(message: str | None) -> str | None:
    if not message:
        return message
    if SENSITIVE_ERROR_RE.search(message):
        return "[redacted sensitive error]"
    return FILE_PATH_RE.sub("[path redacted]", message)


def _truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


def _load_db_get_session():
    try:
        from dy_api.db import get_session
    except ImportError:
        get_session = None
    if get_session is not None:
        return get_session

    try:
        from dy_api import db
    except ImportError:
        return None

    database_url = db.get_database_url(required=False)
    if not database_url:
        return None

    global _SESSION_FACTORY
    if _SESSION_FACTORY is None:
        engine = db.make_engine(database_url)
        _SESSION_FACTORY = db.make_session_factory(engine)

    # Compatibility path for the DB slice before it exposes a FastAPI dependency.
    def session_dependency():
        with db.session_scope(_SESSION_FACTORY) as session:
            yield session

    return session_dependency


def get_session_dependency() -> Generator[Any | None, None, None]:
    dependency = _load_db_get_session()
    if dependency is None:
        yield None
        return

    value = dependency()
    if hasattr(value, "__next__"):
        generator = value
        try:
            yield next(generator)
        finally:
            generator.close()
        return

    if hasattr(value, "__enter__") and hasattr(value, "__exit__"):
        with value as session:
            yield session
        return

    yield value


def get_data_store(session: Any | None = Depends(get_session_dependency)):
    return DashboardDataStore(session)


def _as_dicts(rows: Iterable[Any]) -> list[dict[str, Any]]:
    return [dict(row) for row in rows]


def _to_int(value: Any, default: int = 0) -> int:
    if value is None:
        return default
    return int(value)


def _to_float(value: Any, default: float = 0) -> float:
    if value is None:
        return default
    return float(value)


def _to_str(value: Any, default: str = "") -> str:
    if value is None:
        return default
    return str(value)


def _to_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, int):
        return value != 0
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _clue_utc_datetime(value: Any) -> datetime | None:
    """Give UTC-naive SQLite values an explicit zone before API serialization."""

    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def _follow_up_record_payload(record: Any) -> dict[str, Any] | None:
    if record is None:
        return None
    return {
        "follow_up_record_id": record.follow_up_record_id,
        "order_id": record.order_id,
        "assignment_round_id": record.assignment_round_id,
        "round_no": record.round_no,
        "assigned_store_id": record.assigned_store_id,
        "follow_result": record.follow_result,
        "appointment_at": _clue_utc_datetime(record.appointment_at),
        "note": record.note,
        "operator_user_id": record.operator_user_id,
        "operator_username": record.operator_username,
        "created_at": _clue_utc_datetime(record.created_at),
        "is_deleted": record.deleted_at is not None,
        "deleted_at": _clue_utc_datetime(record.deleted_at),
    }


def _json_object(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _normalized_phone(value: Any) -> str:
    return normalize_phone(value)


def _masked_phone(value: Any) -> str:
    return mask_phone(value)


def _mask_or_masked_phone(value: Any) -> str:
    text_value = _to_str(value).strip()
    if re.fullmatch(r"\d{3}\*{4}\d{4}", text_value):
        return text_value
    return _masked_phone(text_value)


def _phone_from_clue_payload(row: dict[str, Any]) -> str:
    phone = _normalized_phone(row.get("telephone"))
    if phone:
        return phone
    payload = _json_object(row.get("raw_payload"))
    for key in (
        "telephone",
        "tel_addr",
        "phone",
        "mobile",
        "phone_number",
        "customer_phone",
        "contact_phone",
    ):
        phone = _normalized_phone(payload.get(key))
        if phone:
            return phone
    return ""


def _encrypted_phone_from_clue_payload(row: dict[str, Any]) -> str:
    for key in ("telephone", "enc_telephone", "encrypted_telephone"):
        value = _to_str(row.get(key)).strip()
        if _is_online_cipher(value):
            return value
    payload = _json_object(row.get("raw_payload"))
    for key in (
        "enc_telephone",
        "encrypted_telephone",
        "telephone",
        "tel_addr",
        "phone",
        "mobile",
        "phone_number",
        "customer_phone",
        "contact_phone",
    ):
        value = _to_str(payload.get(key)).strip()
        if _is_online_cipher(value):
            return value
    return ""


def _is_online_cipher(value: str) -> bool:
    return is_online_cipher(value)


def _optional_bool(value: Any) -> bool | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value != 0
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _total_pages(total: int, page_size: int) -> int:
    if total <= 0:
        return 0
    return math.ceil(total / page_size)


def _ratio(numerator: int, denominator: int) -> float:
    if denominator <= 0:
        return 0
    return round(numerator / denominator, 4)


def _in_clause_params(prefix: str, values: Iterable[str]) -> tuple[str, dict[str, Any]]:
    cleaned = [value for value in dict.fromkeys(_to_str(value).strip() for value in values) if value]
    params = {f"{prefix}_{index}": value for index, value in enumerate(cleaned)}
    return ", ".join(f":{key}" for key in params), params


def _normalize_product_type_list(values: Iterable[Any]) -> list[str]:
    normalized: list[str] = []
    seen: set[str] = set()
    for value in values:
        product_type = " ".join(_to_str(value).strip().split())
        if not product_type or product_type == "all" or product_type in seen:
            continue
        normalized.append(product_type)
        seen.add(product_type)
    return normalized


def _normalize_product_scope_list(values: Iterable[Any]) -> list[str]:
    return _normalize_product_type_list(values)


def _normalize_product_type_value(value: Any) -> str:
    product_type = " ".join(_to_str(value, "all").strip().split())
    return product_type or "all"


def _normalize_product_scope_value(value: Any) -> str:
    # Ordinary reporting keeps the legacy parameter only as a compatibility input.
    return "all"


def _parse_filter_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value.astimezone(SHANGHAI_TZ) if value.tzinfo else value.replace(tzinfo=SHANGHAI_TZ)
    raw = _to_str(value).strip()
    if not raw:
        return None
    try:
        if len(raw) == 10:
            parsed = datetime.fromisoformat(raw)
        else:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(SHANGHAI_TZ) if parsed.tzinfo else parsed.replace(tzinfo=SHANGHAI_TZ)


def _parse_filter_date_end(value: Any) -> datetime | None:
    parsed = _parse_filter_datetime(value)
    if parsed is None:
        return None
    if isinstance(value, datetime):
        return parsed
    raw = _to_str(value).strip()
    if len(raw) == 10:
        return parsed + timedelta(days=1)
    return parsed


def _month_from_datetime(value: Any) -> str:
    parsed = _parse_filter_datetime(value)
    return parsed.strftime("%Y-%m") if parsed is not None else ""


def _matches_dashboard_month(value: Any, month: str) -> bool:
    return not month or month == ALL_MONTHS or _month_from_datetime(value) == month


def _formal_cumulative_periods(month: str) -> list[str]:
    """Formal cumulative periods to try for ``month``, newest first.

    The formal window starts at ``FORMAL_PERIOD_START_MONTH``, so a selected
    month outside it has no cumulative periods at all.
    """

    normalized = _to_str(month)
    if normalized < FORMAL_PERIOD_START_MONTH:
        return []
    try:
        end_year, end_month = (int(part) for part in normalized.split("-"))
        start_year, start_month = (
            int(part) for part in FORMAL_PERIOD_START_MONTH.split("-")
        )
    except ValueError:
        return []
    end_index = end_year * 12 + end_month - 1
    start_index = start_year * 12 + start_month - 1
    return [
        f"{index // 12:04d}-{index % 12 + 1:02d}"
        for index in range(end_index, start_index - 1, -1)
    ]


def _order_identity(row: dict[str, Any]) -> str:
    return _to_str(row.get("order_id")) or _to_str(row.get("coupon_id"))


def _sales_store_matches(row_store_id: str, store_id: str | None) -> bool:
    return store_id is None or row_store_id == store_id


def _is_self_verified_for_store(row: dict[str, Any], store_id: str | None) -> bool:
    sale_store_id = _to_str(row.get("sale_store_id"))
    return (
        bool(row.get("is_verified"))
        and bool(sale_store_id)
        and sale_store_id == _to_str(row.get("verify_store_id"))
        and _sales_store_matches(sale_store_id, store_id)
    )


def _round_metric(value: float) -> float:
    return round(value, 2)


def _cycle_days(row: dict[str, Any]) -> float | None:
    sale_time = _parse_filter_datetime(row.get("sale_time"))
    verify_time = _parse_filter_datetime(row.get("verify_time"))
    if sale_time is None or verify_time is None:
        return None
    return max((verify_time - sale_time).total_seconds() / 86400, 0)


def _percentile(sorted_values: list[float], ratio: float) -> float | None:
    if not sorted_values:
        return None
    position = (len(sorted_values) - 1) * ratio
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return sorted_values[lower]
    weight = position - lower
    return sorted_values[lower] * (1 - weight) + sorted_values[upper] * weight


def _sample_sales_cycle_points(points: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if len(points) <= MAX_SALES_CYCLE_SAMPLE_POINTS:
        return points
    last_index = len(points) - 1
    return [
        points[round((index * last_index) / (MAX_SALES_CYCLE_SAMPLE_POINTS - 1))]
        for index in range(MAX_SALES_CYCLE_SAMPLE_POINTS)
    ]


def _remaining_reassign_seconds(expires_at: Any) -> int | None:
    expires = _parse_filter_datetime(expires_at)
    if expires is None:
        return None
    return max(0, int((expires - generated_at()).total_seconds()))


class DashboardDataStore:
    def __init__(self, session: Any | None):
        self.session = session
        self._aggregate_generation_unset = object()
        self._aggregate_generation: str | None | object = self._aggregate_generation_unset

    @property
    def available(self) -> bool:
        return self.session is not None and text is not None

    def _dialect_name(self) -> str:
        if self.session is None:
            return ""
        try:
            bind = self.session.get_bind()
            return bind.dialect.name
        except Exception:
            return ""

    def _clue_query_datetime(self, value: datetime) -> datetime:
        """Bind clue timestamps in the representation used by each database.

        PostgreSQL stores clue timestamps as timezone-aware values. SQLite's
        test adapter serializes ``DateTime(timezone=True)`` as a naive string,
        while the fixtures represent instants in UTC. Normalize only the
        SQLite bind value so the Shanghai business boundary remains the same
        instant in both dialects.
        """

        if self._dialect_name() != "sqlite":
            return value
        aware_value = value if value.tzinfo else value.replace(tzinfo=SHANGHAI_TZ)
        return aware_value.astimezone(timezone.utc).replace(tzinfo=None)

    def _month_expr(self, column: str) -> str:
        if self._dialect_name() == "sqlite":
            return f"substr(CAST({column} AS TEXT), 1, 7)"
        return f"to_char({column} AT TIME ZONE 'Asia/Shanghai', 'YYYY-MM')"

    def _execute(self, sql: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        if not self.available:
            return []
        try:
            result = self.session.execute(text(sql), params or {})
            return _as_dicts(result.mappings().all())
        except Exception:
            if _truthy(os.getenv("DY_API_ALLOW_EMPTY_ON_DB_ERROR")):
                return []
            raise


    def _execute_lineage(
        self, sql: str, params: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        """Execute a pinned aggregate query without the legacy empty-on-error escape."""

        if not self.available:
            return []
        try:
            result = self.session.execute(text(sql), params or {})
            return _as_dicts(result.mappings().all())
        except LineageError:
            raise
        except Exception as exc:
            raise LineageError("pinned projection read failed") from exc

    def _pinned_aggregate_generation(self) -> str | None:
        """Capture active generation once per request-scoped data store."""

        if self._aggregate_generation is self._aggregate_generation_unset:
            if not self.available:
                self._aggregate_generation = None
            else:
                self._aggregate_generation = active_generation_id(self.session)
        value = self._aggregate_generation
        return None if value is self._aggregate_generation_unset else value  # type: ignore[return-value]

    def _resolve_aggregate_partitions(
        self, artifact: str, partition_keys: Iterable[str]
    ) -> dict[str, PartitionResolution]:
        pinned = self._pinned_aggregate_generation()
        return resolve_projection_partitions(
            self.session,
            artifact=artifact,
            partition_keys=partition_keys,
            pinned_generation_id=pinned,
        )

    def _ranking_partition_key(self, period_type: int, period_key: str) -> str:
        prefix = "monthly" if period_type == PERIOD_TYPE_TO_DB["MONTHLY"] else "cumulative"
        return f"{prefix}:{period_key}"

    def _ranking_source_spec(
        self,
        *,
        period_type: int,
        period_key: str,
        resolutions: dict[str, PartitionResolution] | None = None,
    ) -> tuple[str | None, str, dict[str, Any]]:
        """Return a bounded SQL source relation for one ranking partition."""

        partition_key = self._ranking_partition_key(period_type, period_key)
        resolution = (
            resolutions or self._resolve_aggregate_partitions("ranking", [partition_key])
        )[partition_key]
        if resolution.source_kind == "tombstone":
            return None, "1 = 0", {}
        if resolution.source_kind == "overlay":
            if not resolution.actual_data_generation_id:
                raise LineageError("overlay ranking partition has no data generation")
            return (
                "settlement_ranking_overlay AS source",
                "source.generation_id = :source_generation_id "
                "AND source.partition_key = :source_partition_key "
                "AND (source.tombstone = FALSE OR source.tombstone IS NULL)",
                {
                    "source_generation_id": resolution.actual_data_generation_id,
                    "source_partition_key": partition_key,
                },
            )
        return (
            "agg_store_ranking AS source",
            "source.period_type = :source_period_type "
            "AND source.period_key = :source_period_key",
            {
                "source_period_type": period_type,
                "source_period_key": period_key,
            },
        )

    def _monthly_source_spec(
        self,
        *,
        month: str,
        resolutions: dict[str, PartitionResolution] | None = None,
    ) -> tuple[str | None, str, dict[str, Any]]:
        """Return a bounded SQL source relation for one monthly partition."""

        resolution = (resolutions or self._resolve_aggregate_partitions("monthly", [month]))[
            month
        ]
        if resolution.source_kind == "tombstone":
            return None, "1 = 0", {}
        if resolution.source_kind == "overlay":
            if not resolution.actual_data_generation_id:
                raise LineageError("overlay monthly partition has no data generation")
            return (
                "settlement_monthly_overlay AS source",
                "source.generation_id = :source_generation_id "
                "AND source.partition_key = :source_partition_key "
                "AND (source.tombstone = FALSE OR source.tombstone IS NULL)",
                {
                    "source_generation_id": resolution.actual_data_generation_id,
                    "source_partition_key": month,
                },
            )
        return (
            "agg_store_monthly_settlement AS source",
            "source.month = :source_month",
            {"source_month": month},
        )

    def finance_monthly_projection_sql(self, months: list[str]) -> tuple[str, dict[str, Any]]:
        """Expose only published monthly partitions, pinned once for this request."""
        if len(months) > MAX_PARTITION_KEYS:
            raise LineageError("finance partition input exceeds maximum")
        parts: list[str] = []
        parameters: dict[str, Any] = {}
        for index, month in enumerate(months):
            if self._pinned_aggregate_generation() is None:
                continue
            table, condition, params = self._monthly_source_spec(month=month)
            if table is None:
                continue
            product_condition = self._reporting_projection_product_condition(
                params, product_scope="all", product_type="all", prefix="finance_product",
            )
            sql = (
                "SELECT source.month, source.store_id, "
                "SUM(source.promotion_net_fee_cent) AS promotion_net_fee_cent, "
                "SUM(source.management_net_fee_cent) AS management_net_fee_cent "
                f"FROM {table} WHERE {condition} AND {product_condition} "
                "GROUP BY source.month, source.store_id"
            )
            for key, value in params.items():
                renamed = f"finance_{index}_{key}"
                sql = re.sub(r":" + re.escape(key) + r"\b", ":" + renamed, sql)
                parameters[renamed] = value
            parts.append(sql)
        return (
            " UNION ALL ".join(parts) if parts else
            "SELECT NULL AS month, NULL AS store_id, 0 AS promotion_net_fee_cent, "
            "0 AS management_net_fee_cent WHERE 1 = 0",
            parameters,
        )

    def _ranking_source_rows(
        self,
        *,
        period_type: int,
        period_key: str,
        resolutions: dict[str, PartitionResolution] | None = None,
    ) -> list[dict[str, Any]]:
        source_table, source_where, source_params = self._ranking_source_spec(
            period_type=period_type,
            period_key=period_key,
            resolutions=resolutions,
        )
        if source_table is None:
            return []
        # This compatibility helper is intentionally page bounded.  Aggregate
        # readers use SQL grouping/limit directly and never call it for a whole
        # partition, while direct callers cannot materialize an unbounded slice.
        return self._execute_lineage(
            f"""
            SELECT source.store_id, source.store_name, source.product_scope,
                   source.product_type, source.sales_order_count,
                   source.sales_amount_cent, source.verified_order_count,
                   source.verified_amount_cent, source.promotion_net_fee_cent,
                   source.management_net_fee_cent, source.net_settlement_reference_cent,
                   source.self_sold_self_verified_count,
                   source.self_sold_other_verified_count,
                   source.other_sold_self_verified_count,
                   source.self_verify_income_cent,
                   source.effective_commission_income_cent
            FROM {source_table}
            WHERE {source_where}
            ORDER BY source.store_id, source.product_scope, source.product_type
            LIMIT :source_page_limit
            """,
            {**source_params, "source_page_limit": 500},
        )

    def _monthly_source_rows(
        self,
        *,
        month: str,
        resolutions: dict[str, PartitionResolution] | None = None,
    ) -> list[dict[str, Any]]:
        source_table, source_where, source_params = self._monthly_source_spec(
            month=month,
            resolutions=resolutions,
        )
        if source_table is None:
            return []
        return self._execute_lineage(
            f"""
            SELECT source.store_id, source.product_scope, source.product_type,
                   source.sales_order_count, source.sales_amount_cent,
                   source.verified_order_count, source.verified_amount_cent,
                   source.promotion_base_cent, source.promotion_original_fee_cent,
                   source.promotion_adjustment_fee_cent, source.promotion_net_fee_cent,
                   source.management_base_cent, source.management_original_fee_cent,
                   source.management_adjustment_fee_cent, source.management_net_fee_cent,
                   source.statement_status,
                   source.estimated_receivable_commission_cent,
                   source.commissionable_total_cent,
                   source.estimated_payable_commission_cent
            FROM {source_table}
            WHERE {source_where}
            ORDER BY source.store_id, source.product_scope, source.product_type
            LIMIT :source_page_limit
            """,
            {**source_params, "source_page_limit": 500},
        )

    def _aggregate_row_matches_product(
        self,
        row: dict[str, Any],
        *,
        product_scope: str,
        product_type: str,
    ) -> bool:
        if _to_str(row.get("product_scope"), "all") != product_scope:
            return False
        row_type = _to_str(row.get("product_type"), "all")
        if product_type != "all":
            return row_type == product_type
        visible_product_types = self._visible_product_types()
        if visible_product_types is None:
            return row_type == "all"
        return row_type in set(visible_product_types)

    def _store_ranking_report_pinned(self, filters: dict[str, Any]) -> dict[str, Any]:
        period_type = _to_str(filters.get("period_type"), "MONTHLY")
        period_key = _to_str(filters.get("period_key"))
        page = _to_int(filters.get("page"), 1)
        page_size = _to_int(filters.get("page_size"), 20)
        product_scope = _normalize_product_scope_value(filters.get("product_scope"))
        product_type = _normalize_product_type_value(filters.get("product_type"))
        empty_totals = {
            "sales_order_count": 0,
            "sales_amount_cent": 0,
            "verified_order_count": 0,
            "verified_amount_cent": 0,
            "promotion_net_fee_cent": 0,
            "management_net_fee_cent": 0,
            "net_settlement_reference_cent": 0,
        }
        if period_type == "CUMULATIVE" and period_key < "2026-08":
            return {
                "period_type": period_type,
                "period_key": period_key,
                "product_scope": product_scope,
                "product_type": product_type,
                "formal_period_start_month": "2026-08",
                "scope_mode": filters.get("scope_mode", "AUTHORIZED"),
                "totals": empty_totals,
                "list": [],
                "total": 0,
                "page": page,
                "page_size": page_size,
            }
        period_type_db = PERIOD_TYPE_TO_DB[period_type]
        # A cumulative period with no rows of its own must not report zero: the
        # formal window is 2026-08 → the selected month, so the newest published
        # period inside that window that actually holds rows is the figure the
        # operator is owed. Monthly periods keep their exact requested key.
        read_period_key = self._servable_cumulative_period(
            filters,
            period_type=period_type,
            period_type_db=period_type_db,
            period_key=period_key,
            product_scope=product_scope,
            product_type=product_type,
        )
        metrics = tuple(empty_totals)
        source_table = None
        if read_period_key is not None:
            source_table, source_where, source_params = self._ranking_source_spec(
                period_type=period_type_db, period_key=read_period_key
            )
        if source_table is None:
            return {
                "period_type": period_type,
                "period_key": period_key,
                "product_scope": product_scope,
                "product_type": product_type,
                "formal_period_start_month": "2026-08",
                "scope_mode": filters.get("scope_mode", "AUTHORIZED"),
                "totals": empty_totals,
                "list": [],
                "total": 0,
                "page": page,
                "page_size": page_size,
            }
        params = dict(source_params)
        clauses = [
            source_where,
            self._reporting_projection_product_condition(
                params,
                product_scope=product_scope,
                product_type=product_type,
                prefix="ranking_product",
            ),
        ]
        keyword = _to_str(filters.get("q")).strip()
        if keyword:
            params["ranking_keyword"] = f"%{keyword.lower()}%"
            clauses.append("LOWER(source.store_name) LIKE :ranking_keyword")
        if filters.get("scope_mode") == "AUTHORIZED" and filters.get("scope_store_ids") is not None:
            placeholders, scope_params = _in_clause_params(
                "ranking_scope", filters.get("scope_store_ids") or []
            )
            if not placeholders:
                clauses.append("1 = 0")
            else:
                params.update(scope_params)
                clauses.append(f"source.store_id IN ({placeholders})")
        where_sql = " AND ".join(clauses)
        aggregate_rows = self._execute_lineage(
            f"""
            SELECT COUNT(DISTINCT source.store_id) AS total,
                   COALESCE(SUM(source.sales_order_count), 0) AS sales_order_count,
                   COALESCE(SUM(source.sales_amount_cent), 0) AS sales_amount_cent,
                   COALESCE(SUM(source.verified_order_count), 0) AS verified_order_count,
                   COALESCE(SUM(source.verified_amount_cent), 0) AS verified_amount_cent,
                   COALESCE(SUM(source.promotion_net_fee_cent), 0) AS promotion_net_fee_cent,
                   COALESCE(SUM(source.management_net_fee_cent), 0) AS management_net_fee_cent,
                   COALESCE(SUM(source.net_settlement_reference_cent), 0)
                       AS net_settlement_reference_cent
            FROM {source_table}
            WHERE {where_sql}
            """,
            params,
        )
        aggregate_row = aggregate_rows[0] if aggregate_rows else {}
        totals = {key: _to_int(aggregate_row.get(key)) for key in metrics}
        total = _to_int(aggregate_row.get("total"))
        sort_column = {
            "SALES_AMOUNT": "sales_amount_cent",
            "VERIFIED_AMOUNT": "verified_amount_cent",
            "PROMOTION_FEE": "promotion_net_fee_cent",
            "MANAGEMENT_FEE": "management_net_fee_cent",
            "NET_SETTLEMENT_REFERENCE": "net_settlement_reference_cent",
        }[_to_str(filters.get("sort_by"), "NET_SETTLEMENT_REFERENCE")]
        offset = (page - 1) * page_size
        sort_order = (
            "ASC" if _to_str(filters.get("sort_order"), "DESC") == "ASC" else "DESC"
        )
        page_rows = self._execute_lineage(
            f"""
            SELECT source.store_id,
                   COALESCE(MAX(NULLIF(source.store_name, '')), source.store_id) AS store_name,
                   COALESCE(SUM(source.sales_order_count), 0) AS sales_order_count,
                   COALESCE(SUM(source.sales_amount_cent), 0) AS sales_amount_cent,
                   COALESCE(SUM(source.verified_order_count), 0) AS verified_order_count,
                   COALESCE(SUM(source.verified_amount_cent), 0) AS verified_amount_cent,
                   COALESCE(SUM(source.promotion_net_fee_cent), 0) AS promotion_net_fee_cent,
                   COALESCE(SUM(source.management_net_fee_cent), 0) AS management_net_fee_cent,
                   COALESCE(SUM(source.net_settlement_reference_cent), 0)
                       AS net_settlement_reference_cent
            FROM {source_table}
            WHERE {where_sql}
            GROUP BY source.store_id
            ORDER BY {sort_column} {sort_order}, source.store_id ASC
            LIMIT :ranking_page_limit OFFSET :ranking_page_offset
            """,
            {
                **params,
                "ranking_page_limit": page_size,
                "ranking_page_offset": offset,
            },
        )
        return {
            "period_type": period_type,
            "period_key": period_key,
            "product_scope": product_scope,
            "product_type": product_type,
            "formal_period_start_month": "2026-08",
            "scope_mode": filters.get("scope_mode", "AUTHORIZED"),
            "totals": totals,
            "list": [
                {
                    "rank": offset + index + 1,
                    "store_id": _to_str(row.get("store_id")),
                    "store_name": _to_str(row.get("store_name")),
                    **{key: _to_int(row.get(key)) for key in metrics},
                }
                for index, row in enumerate(page_rows)
            ],
            "total": total,
            "page": page,
            "page_size": page_size,
        }

    def _monthly_settlement_report_pinned(self, filters: dict[str, Any]) -> dict[str, Any]:
        store_id = _to_str(filters.get("store_id"))
        month = _to_str(filters.get("month"))
        product_scope = _normalize_product_scope_value(filters.get("product_scope"))
        product_type = _normalize_product_type_value(filters.get("product_type"))
        source_table, source_where, source_params = self._monthly_source_spec(month=month)
        metric_fields = (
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
        )
        if source_table is None:
            metrics = {key: 0 for key in metric_fields}
        else:
            params = {
                **source_params,
                "monthly_store_id": store_id,
            }
            product_sql = self._reporting_projection_product_condition(
                params,
                product_scope=product_scope,
                product_type=product_type,
                prefix="monthly_source_product",
            )
            rows = self._execute_lineage(
                f"""
                SELECT COALESCE(SUM(source.sales_order_count), 0) AS sales_order_count,
                       COALESCE(SUM(source.sales_amount_cent), 0) AS sales_amount_cent,
                       COALESCE(SUM(source.verified_order_count), 0) AS verified_order_count,
                       COALESCE(SUM(source.verified_amount_cent), 0) AS verified_amount_cent,
                       COALESCE(SUM(source.promotion_base_cent), 0) AS promotion_base_cent,
                       COALESCE(SUM(source.promotion_original_fee_cent), 0)
                           AS promotion_original_fee_cent,
                       COALESCE(SUM(source.promotion_adjustment_fee_cent), 0)
                           AS promotion_adjustment_fee_cent,
                       COALESCE(SUM(source.promotion_net_fee_cent), 0) AS promotion_net_fee_cent,
                       COALESCE(SUM(source.management_base_cent), 0) AS management_base_cent,
                       COALESCE(SUM(source.management_original_fee_cent), 0)
                           AS management_original_fee_cent,
                       COALESCE(SUM(source.management_adjustment_fee_cent), 0)
                           AS management_adjustment_fee_cent,
                       COALESCE(SUM(source.management_net_fee_cent), 0) AS management_net_fee_cent,
                       MAX(source.statement_status) AS statement_status
                FROM {source_table}
                WHERE {source_where}
                  AND source.store_id = :monthly_store_id
                  AND {product_sql}
                """,
                params,
            )
            summary = rows[0] if rows else {}
            metrics = {key: _to_int(summary.get(key)) for key in metric_fields}
        metrics["net_settlement_reference_cent"] = (
            metrics["promotion_net_fee_cent"] - metrics["management_net_fee_cent"]
        )
        statement_rows = self._execute_lineage(
            """
            SELECT statement_id, statement_status, confirmed_at, locked_at, lock_version
            FROM settlement_statement
            WHERE store_id = :store_id AND statement_month = :month
              AND is_current = TRUE
            LIMIT 1
            """,
            {"store_id": store_id, "month": month},
        )
        statement_row = statement_rows[0] if statement_rows else None
        statement = None
        if statement_row is not None:
            statement = {
                "statement_id": _to_str(statement_row.get("statement_id")),
                "statement_status": STATEMENT_STATUS_FROM_DB.get(
                    _to_int(statement_row.get("statement_status")), "GENERATING"
                ),
                "confirmed_at": statement_row.get("confirmed_at"),
                "locked_at": statement_row.get("locked_at"),
                "lock_version": statement_row.get("lock_version"),
            }
        lines = self._statement_report_lines(
            statement_id=(
                statement["statement_id"]
                if statement and statement["statement_status"] == "LOCKED"
                else None
            ),
            store_id=store_id,
            month=month,
            product_scope=product_scope,
            product_type=product_type,
        )
        if statement and statement["statement_status"] == "LOCKED":
            promotion_lines = [line for line in lines if line["fee_direction"] == "PROMOTION"]
            management_lines = [line for line in lines if line["fee_direction"] == "MANAGEMENT"]
            metrics.update(
                {
                    "promotion_base_cent": sum(line["net_base_cent"] for line in promotion_lines),
                    "promotion_original_fee_cent": sum(line["original_fee_cent"] for line in promotion_lines),
                    "promotion_adjustment_fee_cent": sum(line["adjustment_fee_cent"] for line in promotion_lines),
                    "promotion_net_fee_cent": sum(line["net_fee_cent"] for line in promotion_lines),
                    "management_base_cent": sum(line["net_base_cent"] for line in management_lines),
                    "management_original_fee_cent": sum(line["original_fee_cent"] for line in management_lines),
                    "management_adjustment_fee_cent": sum(line["adjustment_fee_cent"] for line in management_lines),
                    "management_net_fee_cent": sum(line["net_fee_cent"] for line in management_lines),
                }
            )
            metrics["net_settlement_reference_cent"] = (
                metrics["promotion_net_fee_cent"] - metrics["management_net_fee_cent"]
            )
        return {
            "store": self.get_store(store_id),
            "month": month,
            "product_scope": product_scope,
            "product_type": product_type,
            "is_formal_period": month >= "2026-08",
            "statement": statement,
            "metrics": metrics,
            "computed_cumulative": self._computed_store_cumulative(filters),
            "lines": lines,
        }

    def _store_ranking_pinned(
        self,
        *,
        month: str,
        product_type: str,
        limit: int,
        product_scope: str,
    ) -> list[dict[str, Any]]:
        requested_product_type = _normalize_product_type_value(product_type)
        requested_product_scope = _normalize_product_scope_value(product_scope)
        source_table, source_where, source_params = self._ranking_source_spec(
            period_type=1, period_key=month
        )
        if source_table is None:
            return []
        params = dict(source_params)
        product_sql = self._reporting_projection_product_condition(
            params,
            product_scope=requested_product_scope,
            product_type=requested_product_type,
            prefix="ranking_product",
        )
        where_sql = f"{source_where} AND {product_sql}"
        ranked = self._execute_lineage(
            f"""
            SELECT source.store_id,
                   COALESCE(MAX(NULLIF(source.store_name, '')), source.store_id) AS store_name,
                   COALESCE(SUM(source.sales_order_count), 0) AS sales_order_count,
                   COALESCE(SUM(source.self_sold_self_verified_count), 0)
                       AS self_sold_self_verified_count,
                   COALESCE(SUM(source.self_sold_other_verified_count), 0)
                       AS self_sold_other_verified_count,
                   COALESCE(SUM(source.other_sold_self_verified_count), 0)
                       AS other_sold_self_verified_count,
                   COALESCE(SUM(source.self_verify_income_cent), 0) AS self_verify_income_cent,
                   COALESCE(SUM(source.effective_commission_income_cent), 0)
                       AS effective_commission_income_cent
            FROM {source_table}
            WHERE {where_sql}
            GROUP BY source.store_id
            ORDER BY sales_order_count DESC,
                     effective_commission_income_cent DESC,
                     source.store_id ASC
            LIMIT :ranking_result_limit
            """,
            {**params, "ranking_result_limit": limit},
        )
        return [self._clean_ranking_row(index + 1, row) for index, row in enumerate(ranked)]

    def _store_ranking_totals_pinned(
        self,
        *,
        month: str,
        product_type: str,
        product_scope: str,
    ) -> dict[str, Any]:
        requested_product_type = _normalize_product_type_value(product_type)
        requested_product_scope = _normalize_product_scope_value(product_scope)
        source_table, source_where, source_params = self._ranking_source_spec(
            period_type=1, period_key=month
        )
        if source_table is None:
            return {
                "sales_order_count": 0,
                "self_verify_income_cent": 0,
                "effective_commission_income_cent": 0,
            }
        params = dict(source_params)
        product_sql = self._reporting_projection_product_condition(
            params,
            product_scope=requested_product_scope,
            product_type=requested_product_type,
            prefix="ranking_total_product",
        )
        rows = self._execute_lineage(
            f"""
            SELECT COALESCE(SUM(source.sales_order_count), 0) AS sales_order_count,
                   COALESCE(SUM(source.self_verify_income_cent), 0)
                       AS self_verify_income_cent,
                   COALESCE(SUM(source.effective_commission_income_cent), 0)
                       AS effective_commission_income_cent
            FROM {source_table}
            WHERE {source_where} AND {product_sql}
            """,
            params,
        )
        row = rows[0] if rows else {}
        return {
            "sales_order_count": _to_int(row.get("sales_order_count")),
            "self_verify_income_cent": _to_int(row.get("self_verify_income_cent")),
            "effective_commission_income_cent": _to_int(
                row.get("effective_commission_income_cent")
            ),
        }

    def _servable_cumulative_period(
        self,
        filters: dict[str, Any],
        *,
        period_type: str,
        period_type_db: int,
        period_key: str,
        product_scope: str,
        product_type: str,
    ) -> str | None:
        """The published cumulative period that answers this request.

        Monthly requests keep their exact key.  A cumulative request keeps its
        own key whenever that partition holds rows for the requested scope, so a
        published-but-zero cumulative is never replaced by an older period.  Only
        when the selected period has no rows at all does the read fall back to
        the newest earlier period inside the formal window, because that window
        (2026-08 → the selected month) is what the operator is asking about.

        Returns ``None`` when no period in the window holds rows; the caller then
        answers with an empty payload.  Only the pinned published lineage is ever
        read — unpublished legacy aggregates are never substituted.
        """

        if period_type != "CUMULATIVE":
            return period_key
        for candidate in _formal_cumulative_periods(period_key):
            source_table, source_where, source_params = self._ranking_source_spec(
                period_type=period_type_db, period_key=candidate
            )
            if source_table is None:
                continue
            params = dict(source_params)
            clauses = [
                source_where,
                self._reporting_projection_product_condition(
                    params,
                    product_scope=product_scope,
                    product_type=product_type,
                    prefix="ranking_probe_product",
                ),
            ]
            keyword = _to_str(filters.get("q")).strip()
            if keyword:
                params["ranking_probe_keyword"] = f"%{keyword.lower()}%"
                clauses.append("LOWER(source.store_name) LIKE :ranking_probe_keyword")
            if (
                filters.get("scope_mode") == "AUTHORIZED"
                and filters.get("scope_store_ids") is not None
            ):
                placeholders, scope_params = _in_clause_params(
                    "ranking_probe_scope", filters.get("scope_store_ids") or []
                )
                if not placeholders:
                    clauses.append("1 = 0")
                else:
                    params.update(scope_params)
                    clauses.append(f"source.store_id IN ({placeholders})")
            rows = self._execute_lineage(
                f"""
                SELECT COUNT(DISTINCT source.store_id) AS period_store_count
                FROM {source_table}
                WHERE {' AND '.join(clauses)}
                """,
                params,
            )
            if _to_int((rows[0] if rows else {}).get("period_store_count")) > 0:
                return candidate
        return None

    def _monthly_settlement_pinned(
        self,
        *,
        store_id: str,
        month: str,
        product_type: str,
        product_scope: str,
    ) -> dict[str, Any]:
        requested_product_type = _normalize_product_type_value(product_type)
        requested_product_scope = _normalize_product_scope_value(product_scope)
        source_table, source_where, source_params = self._monthly_source_spec(month=month)
        if source_table is None:
            metrics = {
                "estimated_receivable_commission_cent": 0,
                "commissionable_total_cent": 0,
                "estimated_payable_commission_cent": 0,
            }
        else:
            params = {**source_params, "settlement_store_id": store_id}
            product_sql = self._reporting_projection_product_condition(
                params,
                product_scope=requested_product_scope,
                product_type=requested_product_type,
                prefix="monthly_settlement_product",
            )
            rows = self._execute_lineage(
                f"""
                SELECT COALESCE(SUM(source.estimated_receivable_commission_cent), 0)
                           AS estimated_receivable_commission_cent,
                       COALESCE(SUM(source.commissionable_total_cent), 0)
                           AS commissionable_total_cent,
                       COALESCE(SUM(source.estimated_payable_commission_cent), 0)
                           AS estimated_payable_commission_cent
                FROM {source_table}
                WHERE {source_where}
                  AND source.store_id = :settlement_store_id
                  AND {product_sql}
                """,
                params,
            )
            row = rows[0] if rows else {}
            metrics = {
                "estimated_receivable_commission_cent": _to_int(
                    row.get("estimated_receivable_commission_cent")
                ),
                "commissionable_total_cent": _to_int(row.get("commissionable_total_cent")),
                "estimated_payable_commission_cent": _to_int(
                    row.get("estimated_payable_commission_cent")
                ),
            }
        return {
            "store": self.get_store(store_id),
            "month": month,
            "product_scope": requested_product_scope,
            "product_type": requested_product_type,
            "metrics": metrics,
            "tables": {
                "receivable_commissions": self._receivable_rows(
                    store_id, month, requested_product_type, requested_product_scope
                ),
                "payable_commissions": self._payable_rows(
                    store_id, month, requested_product_type, requested_product_scope
                ),
                "non_commission_orders": self._non_commission_rows(
                    store_id, month, requested_product_type, requested_product_scope
                ),
            },
        }



    def list_stores(self, scope_store_ids: tuple[str, ...] | None = None) -> list[dict[str, Any]]:
        params: dict[str, Any] = {}
        where_sql = ""
        if scope_store_ids is not None:
            placeholders, params = _in_clause_params("store_scope", scope_store_ids)
            if not placeholders:
                return []
            where_sql = f"WHERE store_id IN ({placeholders})"
        return [
            {
                "store_id": _to_str(row.get("store_id")),
                "store_name": _to_str(row.get("store_name")),
            }
            for row in self._execute(
                f"""
                SELECT store_id, store_name
                FROM dim_stores
                {where_sql}
                ORDER BY store_name, store_id
                """,
                params,
            )
        ]

    def _all_product_types(self) -> list[str]:
        product_types: set[str] = set()
        for sql in (
            "SELECT DISTINCT product_type FROM dim_sku_product_rules WHERE product_type IS NOT NULL",
            "SELECT DISTINCT product_type FROM settlement_order_details WHERE product_type IS NOT NULL",
            "SELECT DISTINCT product_type FROM clue_center_orders WHERE product_type IS NOT NULL",
            "SELECT DISTINCT product_type FROM settlement_fee_result WHERE product_type IS NOT NULL",
            "SELECT DISTINCT product_type FROM settlement_statement_entry WHERE product_type IS NOT NULL",
            "SELECT DISTINCT product_type FROM settlement_statement_line WHERE product_type IS NOT NULL",
        ):
            for row in self._execute(sql):
                product_type = _to_str(row.get("product_type")).strip()
                if product_type and product_type != "all":
                    product_types.add(product_type)
        return sorted(product_types)

    def _product_type_visibility_setting(self):
        if self.session is None or ProductTypeVisibilitySetting is None:
            return None
        return self.session.get(ProductTypeVisibilitySetting, "global")

    def _visible_product_types(self) -> tuple[str, ...] | None:
        # DYDATA-72: product classification describes reporting dimensions; it no
        # longer acts as a visibility allowlist. Keep the legacy setting readable
        # for backwards compatibility, but never use it to hide business data.
        return None

    def _visible_product_type_clause(
        self,
        column: str,
        params: dict[str, Any],
        *,
        prefix: str = "visible_product_type",
    ) -> str:
        visible_product_types = self._visible_product_types()
        if visible_product_types is None:
            return ""
        placeholders, visible_params = _in_clause_params(prefix, visible_product_types)
        if not placeholders:
            return " AND 1 = 0"
        params.update(visible_params)
        return f" AND {column} IN ({placeholders})"

    def _is_product_type_visible(self, product_type: str) -> bool:
        visible_product_types = self._visible_product_types()
        if visible_product_types is None:
            return True
        product_type = _to_str(product_type).strip()
        if not product_type or product_type == "all":
            return True
        return product_type in set(visible_product_types)

    def list_product_types(
        self, scope_store_ids: tuple[str, ...] | None = None
    ) -> list[str]:
        """Return types from authorized facts, preserving frozen financial names."""
        if scope_store_ids is None:
            product_types = self._all_product_types()
        else:
            placeholders, params = _in_clause_params("meta_type_store", scope_store_ids)
            if not placeholders:
                return ["all"]
            clue_where, clue_params = self._clue_where(
                {"scope_store_ids": scope_store_ids}, include_round=True
            )
            rows = self._execute(
                f"""
                SELECT DISTINCT product_type FROM settlement_order_details
                WHERE sale_store_id IN ({placeholders}) OR verify_store_id IN ({placeholders})
                UNION
                SELECT DISTINCT product_type FROM settlement_fee_result
                WHERE sale_store_id IN ({placeholders}) OR verify_store_id IN ({placeholders})
                UNION
                SELECT DISTINCT entry.product_type
                FROM settlement_statement_entry entry
                JOIN settlement_statement statement ON statement.statement_id = entry.statement_id
                WHERE statement.store_id IN ({placeholders})
                UNION
                SELECT DISTINCT line.product_type
                FROM settlement_statement_line line
                JOIN settlement_statement statement ON statement.statement_id = line.statement_id
                WHERE statement.store_id IN ({placeholders})
                UNION
                SELECT DISTINCT {self._clue_product_type_sql()} AS product_type
                FROM clue_assignment_rounds r
                JOIN clue_center_orders c ON c.order_id = r.order_id
                {clue_where}
                """,
                {**params, **clue_params},
            )
            product_types = sorted({
                value for row in rows
                if (value := _to_str(row.get("product_type")).strip()) and value != "all"
            })
        visible_product_types = self._visible_product_types()
        if visible_product_types is not None:
            allowed = set(visible_product_types)
            product_types = [product_type for product_type in product_types if product_type in allowed]
        return ["all", *product_types]

    def _all_product_scope_type_map(self) -> dict[str, list[str]]:
        scope_types: dict[str, set[str]] = {}
        rows = self._execute(
            """
            SELECT DISTINCT product_scope, product_type
            FROM dim_sku_product_rules
            WHERE product_scope IS NOT NULL
              AND product_scope != ''
              AND product_type IS NOT NULL
              AND product_type != ''
              AND product_type != 'all'
            ORDER BY product_scope, product_type
            """
        )
        for row in rows:
            product_scope = _to_str(row.get("product_scope")).strip()
            product_type = _to_str(row.get("product_type")).strip()
            if not product_scope or not product_type:
                continue
            scope_types.setdefault(product_scope, set()).add(product_type)
        return {
            product_scope: sorted(product_types)
            for product_scope, product_types in scope_types.items()
        }

    def product_scope_type_map(self) -> dict[str, list[str]]:
        available_product_types = {
            product_type
            for product_type in self.list_product_types()
            if product_type != "all"
        }
        if not available_product_types:
            return {}
        return {
            product_scope: [
                product_type
                for product_type in product_types
                if product_type in available_product_types
            ]
            for product_scope, product_types in self._all_product_scope_type_map().items()
            if any(product_type in available_product_types for product_type in product_types)
        }

    def list_product_scopes(self) -> list[str]:
        return ["all", *sorted(self.product_scope_type_map())]

    def _product_types_for_scope(self, product_scope: str) -> tuple[str, ...] | None:
        return None

    def _product_type_filter_values(
        self, *, product_scope: str = "all", product_type: str = "all"
    ) -> tuple[str, ...] | None:
        requested_product_type = _normalize_product_type_value(product_type)
        if requested_product_type != "all":
            return (requested_product_type,) if self._is_product_type_visible(requested_product_type) else ()
        return self._visible_product_types()

    def _reporting_projection_product_condition(
        self,
        params: dict[str, Any],
        *,
        product_scope: str,
        product_type: str,
        prefix: str,
    ) -> str:
        params[f"{prefix}_scope"] = "all"
        clauses = [f"product_scope = :{prefix}_scope"]
        if product_type != "all":
            params[f"{prefix}_type"] = product_type
            clauses.append(f"product_type = :{prefix}_type")
            return " AND ".join(clauses)
        visible_product_types = self._visible_product_types()
        if visible_product_types is None:
            params[f"{prefix}_type"] = "all"
            clauses.append(f"product_type = :{prefix}_type")
            return " AND ".join(clauses)
        placeholders, visible_params = _in_clause_params(
            f"{prefix}_visible_type", visible_product_types
        )
        if not placeholders:
            clauses.append("1 = 0")
        else:
            params.update(visible_params)
            clauses.append(f"product_type IN ({placeholders})")
        return " AND ".join(clauses)

    def _product_filter_condition(
        self,
        column: str,
        params: dict[str, Any],
        *,
        product_scope: str = "all",
        product_type: str = "all",
        prefix: str = "product_filter",
    ) -> str:
        values = self._product_type_filter_values(
            product_scope=product_scope, product_type=product_type
        )
        if values is None:
            return ""
        placeholders, product_params = _in_clause_params(prefix, values)
        if not placeholders:
            return "1 = 0"
        params.update(product_params)
        return f"{column} IN ({placeholders})"

    def default_product_type(self) -> str:
        return "all"

    def product_type_visibility(self) -> dict[str, Any]:
        setting = self._product_type_visibility_setting()
        visible_product_types: list[str] = []
        default_product_type = "all"
        enabled = False
        updated_at = None
        updated_by = None
        if setting is not None:
            enabled = bool(setting.enabled)
            raw_values = setting.visible_product_types
            if isinstance(raw_values, str):
                try:
                    raw_values = json.loads(raw_values)
                except json.JSONDecodeError:
                    raw_values = []
            if not isinstance(raw_values, list):
                raw_values = []
            visible_product_types = _normalize_product_type_list(raw_values)
            default_product_type = _normalize_product_type_value(
                getattr(setting, "default_product_type", "all")
            )
            updated_at = setting.updated_at
            updated_by = setting.updated_by
        available = sorted(set(self._all_product_types()) | set(visible_product_types))
        if default_product_type != "all" and default_product_type not in available:
            default_product_type = "all"
        if (
            enabled
            and default_product_type != "all"
            and default_product_type not in set(visible_product_types)
        ):
            default_product_type = "all"
        return {
            "enabled": enabled,
            "visible_product_scopes": [],
            "visible_product_types": visible_product_types,
            "default_product_type": default_product_type,
            "available_product_scopes": [],
            "available_product_types": available,
            "product_scope_type_map": {},
            "updated_at": updated_at,
            "updated_by": updated_by,
        }

    def save_product_type_visibility(
        self,
        *,
        enabled: bool,
        visible_product_scopes: list[str],
        visible_product_types: list[str],
        default_product_type: str,
        updated_by: str,
    ) -> dict[str, Any]:
        if self.session is None or ProductTypeVisibilitySetting is None:
            return self.product_type_visibility()
        # Legacy payloads are accepted, but scope is no longer user configuration.
        # Preserve stored scope evidence instead of rewriting it from old clients.
        visible_product_types = _normalize_product_type_list(visible_product_types)
        default_product_type = _normalize_product_type_value(default_product_type)
        if (
            enabled
            and default_product_type != "all"
            and default_product_type not in set(visible_product_types)
        ):
            default_product_type = "all"
        now = generated_at()
        setting = self.session.get(ProductTypeVisibilitySetting, "global")
        if setting is None:
            setting = ProductTypeVisibilitySetting(
                setting_key="global",
                enabled=enabled,
                visible_product_scopes=[],
                visible_product_types=visible_product_types,
                default_product_type=default_product_type,
                updated_by=updated_by,
                updated_at=now,
            )
            self.session.add(setting)
        else:
            setting.enabled = enabled
            setting.visible_product_types = visible_product_types
            setting.default_product_type = default_product_type
            setting.updated_by = updated_by
            setting.updated_at = now
        self.session.flush()
        return self.product_type_visibility()

    def list_sale_months(self) -> list[str]:
        pinned_generation = self._pinned_aggregate_generation()
        months: set[str] = set()
        raw_month_reader = (
            self._execute_lineage if pinned_generation is not None else self._execute
        )
        for table, column in (
            ("settlement_order_details", "sale_time"),
            ("raw_douyin_orders", "sale_time"),
        ):
            expr = self._month_expr(column)
            raw_month_bound = (
                " ORDER BY month DESC LIMIT :raw_month_limit"
                if pinned_generation is not None
                else ""
            )
            raw_month_params = (
                {"raw_month_limit": MAX_PARTITION_KEYS}
                if pinned_generation is not None
                else {}
            )
            rows = raw_month_reader(
                f"""
                SELECT DISTINCT {expr} AS month
                FROM {table}
                WHERE {column} IS NOT NULL
                {raw_month_bound}
                """,
                raw_month_params,
            )
            months.update(
                _to_str(row.get("month")) for row in rows if row.get("month")
            )
        if pinned_generation is None:
            months.update(
                _to_str(row.get("month"))
                for row in self._execute(
                    """
                    SELECT DISTINCT period_key AS month
                    FROM agg_store_ranking
                    WHERE period_key IS NOT NULL AND period_key != ''
                    """
                )
                if row.get("month")
            )
        else:
            candidate_rows = self._execute_lineage(
                """
                WITH RECURSIVE projection_lineage AS (
                    SELECT generation_id, base_generation_id, 0 AS hop
                    FROM settlement_projection_generation
                    WHERE generation_id = :pinned_generation_id
                    UNION ALL
                    SELECT generation.generation_id, generation.base_generation_id,
                           projection_lineage.hop + 1
                    FROM settlement_projection_generation AS generation
                    JOIN projection_lineage
                      ON generation.generation_id = projection_lineage.base_generation_id
                    WHERE projection_lineage.hop < :max_lineage_depth
                )
                SELECT month
                FROM (
                    SELECT DISTINCT period_key AS month
                    FROM agg_store_ranking
                    WHERE period_type = 1 AND period_key IS NOT NULL AND period_key != ''
                    UNION
                    SELECT DISTINCT substr(overlay.partition_key, 9) AS month
                    FROM settlement_ranking_overlay AS overlay
                    JOIN projection_lineage
                      ON projection_lineage.generation_id = overlay.generation_id
                    WHERE overlay.period_type = 1
                      AND overlay.partition_key LIKE 'monthly:%'
                      AND (overlay.tombstone = FALSE OR overlay.tombstone IS NULL)
                ) AS candidates
                ORDER BY month DESC
                LIMIT :candidate_limit
                """
                ,
                {
                    "pinned_generation_id": pinned_generation,
                    "max_lineage_depth": MAX_LINEAGE_DEPTH,
                    "candidate_limit": MAX_PARTITION_KEYS,
                },
            )
            candidate_months = [
                _to_str(row.get("month"))
                for row in candidate_rows
                if row.get("month")
            ]
            resolutions = self._resolve_aggregate_partitions(
                "ranking", [f"monthly:{month}" for month in candidate_months]
            )
            months.update(
                month
                for month in candidate_months
                if resolutions.get(f"monthly:{month}") is not None
                and resolutions[f"monthly:{month}"].source_kind != "tombstone"
            )
        return sorted(months, reverse=True)

    def list_verify_months(self) -> list[str]:
        # Verify-month enumeration remains raw-detail based, but pin the request
        # alongside the other aggregate readers so a later call cannot observe a
        # different active generation.
        pinned_generation = self._pinned_aggregate_generation()
        months: set[str] = set()
        raw_month_reader = (
            self._execute_lineage if pinned_generation is not None else self._execute
        )
        for table in ("settlement_order_details", "raw_douyin_verify_records"):
            expr = self._month_expr("verify_time")
            raw_month_bound = (
                " ORDER BY month DESC LIMIT :raw_month_limit"
                if pinned_generation is not None
                else ""
            )
            raw_month_params = (
                {"raw_month_limit": MAX_PARTITION_KEYS}
                if pinned_generation is not None
                else {}
            )
            rows = raw_month_reader(
                f"""
                SELECT DISTINCT {expr} AS month
                FROM {table}
                WHERE verify_time IS NOT NULL
                {raw_month_bound}
                """,
                raw_month_params,
            )
            months.update(
                _to_str(row.get("month")) for row in rows if row.get("month")
            )
        return sorted(months, reverse=True)

    def list_statement_months(self) -> list[str]:
        pinned_generation = self._pinned_aggregate_generation()
        if pinned_generation is None:
            rows = self._execute(
                """
                SELECT DISTINCT month
                FROM agg_store_monthly_settlement
                WHERE month IS NOT NULL AND month != ''
                ORDER BY month DESC
                """
            )
            return [_to_str(row.get("month")) for row in rows if row.get("month")]
        candidate_rows = self._execute_lineage(
            """
            WITH RECURSIVE projection_lineage AS (
                SELECT generation_id, base_generation_id, 0 AS hop
                FROM settlement_projection_generation
                WHERE generation_id = :pinned_generation_id
                UNION ALL
                SELECT generation.generation_id, generation.base_generation_id,
                       projection_lineage.hop + 1
                FROM settlement_projection_generation AS generation
                JOIN projection_lineage
                  ON generation.generation_id = projection_lineage.base_generation_id
                WHERE projection_lineage.hop < :max_lineage_depth
            )
            SELECT month
            FROM (
                SELECT DISTINCT month
                FROM agg_store_monthly_settlement
                WHERE month IS NOT NULL AND month != ''
                UNION
                SELECT DISTINCT overlay.partition_key AS month
                FROM settlement_monthly_overlay AS overlay
                JOIN projection_lineage
                  ON projection_lineage.generation_id = overlay.generation_id
                WHERE overlay.partition_key IS NOT NULL
                  AND overlay.partition_key != ''
                  AND (overlay.tombstone = FALSE OR overlay.tombstone IS NULL)
            ) AS candidates
            ORDER BY month DESC
            LIMIT :candidate_limit
            """,
            {
                "pinned_generation_id": pinned_generation,
                "max_lineage_depth": MAX_LINEAGE_DEPTH,
                "candidate_limit": MAX_PARTITION_KEYS,
            },
        )
        candidate_months = [
            _to_str(row.get("month"))
            for row in candidate_rows
            if row.get("month")
        ]
        resolutions = self._resolve_aggregate_partitions("monthly", candidate_months)
        return sorted(
            [
                month
                for month in candidate_months
                if resolutions.get(month) is not None
                and resolutions[month].source_kind != "tombstone"
            ],
            reverse=True,
        )

    def _sku_rule_source_cte(self) -> str:
        return """
            WITH sku_source AS (
                SELECT sku_id,
                       product_name,
                       order_id,
                       NULL AS coupon_id
                FROM raw_douyin_orders
                WHERE sku_id IS NOT NULL AND sku_id != ''
                UNION ALL
                SELECT sku_id,
                       product_name,
                       NULL AS order_id,
                       coupon_id
                FROM raw_douyin_verify_records
                WHERE sku_id IS NOT NULL AND sku_id != ''
                UNION ALL
                SELECT sku_id,
                       product_name,
                       NULL AS order_id,
                       NULL AS coupon_id
                FROM dim_sku_product_rules
                WHERE sku_id IS NOT NULL AND sku_id != ''
            ),
            sku_rows AS (
                SELECT sku_id,
                       COALESCE(MAX(NULLIF(product_name, '')), '') AS product_name,
                       COUNT(DISTINCT order_id) AS order_count,
                       COUNT(DISTINCT coupon_id) AS verified_coupon_count
                FROM sku_source
                GROUP BY sku_id
            )
        """

    def list_sku_rules(
        self,
        *,
        page: int,
        page_size: int,
        q: str | None = None,
        product_scope: str | None = None,
        product_type: str | None = None,
    ) -> dict[str, Any]:
        page = max(1, page)
        page_size = max(1, min(page_size, 1000))
        offset = (page - 1) * page_size
        params: dict[str, Any] = {"limit": page_size, "offset": offset}
        clauses: list[str] = []
        query = _to_str(q).strip().lower()
        if query:
            clauses.append(
                "lower(sku_rows.sku_id) LIKE :q OR lower(sku_rows.product_name) LIKE :q"
            )
            params["q"] = f"%{query}%"
        product_type_query = _to_str(product_type).strip()
        if product_type_query and product_type_query != "all":
            clauses.append("rules.product_type = :product_type")
            params["product_type"] = product_type_query

        where_sql = (
            "WHERE " + " AND ".join(f"({clause})" for clause in clauses)
            if clauses
            else ""
        )

        source_cte = self._sku_rule_source_cte()
        total_rows = self._execute(
            f"""
            {source_cte}
            SELECT COUNT(*) AS total
            FROM sku_rows
            LEFT JOIN dim_sku_product_rules rules ON rules.sku_id = sku_rows.sku_id
            {where_sql}
            """,
            params,
        )
        rows = self._execute(
            f"""
            {source_cte}
            SELECT sku_rows.sku_id,
                   COALESCE(NULLIF(rules.product_name, ''), sku_rows.product_name, '') AS product_name,
                   COALESCE(rules.product_scope, '') AS product_scope,
                   COALESCE(rules.product_type, '') AS product_type,
                   COALESCE(rules.commission_rate, 0) AS commission_rate,
                   COALESCE(rules.is_service_product, true) AS is_service_product,
                   sku_rows.order_count,
                   sku_rows.verified_coupon_count
            FROM sku_rows
            LEFT JOIN dim_sku_product_rules rules ON rules.sku_id = sku_rows.sku_id
            {where_sql}
            ORDER BY sku_rows.sku_id
            LIMIT :limit OFFSET :offset
            """,
            params,
        )
        total = _to_int(total_rows[0].get("total"), 0) if total_rows else 0
        return {
            "rows": [self._clean_sku_rule_row(row) for row in rows],
            "pagination": {
                "page": page,
                "page_size": page_size,
                "total": total,
                "total_pages": _total_pages(total, page_size),
            },
        }

    def lookup_sku_rules(self, sku_ids: list[str]) -> dict[str, Any]:
        requested: list[str] = []
        seen: set[str] = set()
        duplicate_seen: set[str] = set()
        duplicate_sku_ids: list[str] = []
        for value in sku_ids:
            sku_id = _to_str(value).strip()
            if not sku_id:
                continue
            if sku_id in seen:
                if sku_id not in duplicate_seen:
                    duplicate_sku_ids.append(sku_id)
                    duplicate_seen.add(sku_id)
                continue
            requested.append(sku_id)
            seen.add(sku_id)

        if not requested:
            return {"rows": [], "missing_sku_ids": [], "duplicate_sku_ids": duplicate_sku_ids}

        params = {f"sku_{index}": sku_id for index, sku_id in enumerate(requested)}
        placeholders = ", ".join(f":sku_{index}" for index in range(len(requested)))
        rows = self._execute(
            f"""
            {self._sku_rule_source_cte()}
            SELECT sku_rows.sku_id,
                   COALESCE(NULLIF(rules.product_name, ''), sku_rows.product_name, '') AS product_name,
                   COALESCE(rules.product_scope, '') AS product_scope,
                   COALESCE(rules.product_type, '') AS product_type,
                   COALESCE(rules.commission_rate, 0) AS commission_rate,
                   COALESCE(rules.is_service_product, true) AS is_service_product,
                   sku_rows.order_count,
                   sku_rows.verified_coupon_count
            FROM sku_rows
            LEFT JOIN dim_sku_product_rules rules ON rules.sku_id = sku_rows.sku_id
            WHERE sku_rows.sku_id IN ({placeholders})
            """,
            params,
        )
        rows_by_sku = {
            cleaned["sku_id"]: cleaned
            for cleaned in (self._clean_sku_rule_row(row) for row in rows)
        }
        return {
            "rows": [rows_by_sku[sku_id] for sku_id in requested if sku_id in rows_by_sku],
            "missing_sku_ids": [sku_id for sku_id in requested if sku_id not in rows_by_sku],
            "duplicate_sku_ids": duplicate_sku_ids,
        }

    def upsert_sku_rules(
        self, rules: list[dict[str, Any]], *, updated_by: str
    ) -> tuple[int, bool]:
        if self.session is None or DimSkuProductRule is None:
            return 0, False
        from ..commission_classification import maintained_type, participation_rules

        updated = 0
        requires_rebuild = False
        classification_rules = participation_rules(self.session, (_to_str(rule.get("sku_id")).strip() for rule in rules))
        for rule in rules:
            sku_id = _to_str(rule.get("sku_id")).strip()
            product_type = _to_str(rule.get("product_type")).strip()
            if not sku_id or not product_type:
                continue
            existing_name = self._sku_product_name(sku_id)
            existing = self.session.scalar(
                select(DimSkuProductRule).where(
                    DimSkuProductRule.sku_id == sku_id
                ).with_for_update()
            )
            if existing is None:
                existing = DimSkuProductRule(
                    sku_id=sku_id,
                    product_name=existing_name,
                )
                self.session.add(existing)
            rate = Decimal(str(rule.get("commission_rate") or 0))
            is_service = _to_bool(rule.get("is_service_product"))
            requires_rebuild = requires_rebuild or (
                Decimal(str(existing.commission_rate or 0)) != rate
                or (existing.is_service_product if existing.is_service_product is not None else False) != is_service
            )
            # Internal scope still defines independent Douyin ranking membership.
            # A legacy edit must not change it or infer it from a product type.
            existing.product_type = maintained_type(existing, product_type, classification_rules)
            existing.commission_rate = rate
            existing.is_service_product = is_service
            existing.manual_modified_at = generated_at()
            existing.manual_modified_by = updated_by
            updated += 1
        self.session.flush()
        return updated, requires_rebuild

    def list_non_commission_owner_accounts(
        self, *, include_inactive: bool = False
    ) -> list[dict[str, Any]]:
        where_sql = "" if include_inactive else "WHERE is_active = true"
        rows = self._execute(
            f"""
            SELECT owner_account_name, normalized_owner_account_name,
                   is_active, updated_at, updated_by
            FROM dim_non_commission_owner_accounts
            {where_sql}
            ORDER BY owner_account_name
            """
        )
        return [self._clean_non_commission_owner_account_row(row) for row in rows]

    def replace_non_commission_owner_accounts(
        self,
        accounts: list[str],
        *,
        updated_by: str,
    ) -> dict[str, Any]:
        if (
            self.session is None
            or DimNonCommissionOwnerAccount is None
            or normalize_owner_account_name is None
            or select is None
        ):
            return {"rows": [], "updated_count": 0}

        deduped: dict[str, str] = {}
        for account in accounts:
            account_name = _to_str(account).strip()
            normalized = normalize_owner_account_name(account_name)
            if not account_name or not normalized:
                continue
            deduped[normalized] = account_name

        now = generated_at()
        for normalized, account_name in deduped.items():
            self.session.merge(
                DimNonCommissionOwnerAccount(
                    normalized_owner_account_name=normalized,
                    owner_account_name=account_name,
                    is_active=True,
                    updated_by=updated_by,
                    updated_at=now,
                )
            )

        for row in self.session.scalars(select(DimNonCommissionOwnerAccount)).all():
            if row.normalized_owner_account_name not in deduped and row.is_active:
                row.is_active = False
                row.updated_by = updated_by
                row.updated_at = now

        self.session.flush()
        return {
            "rows": self.list_non_commission_owner_accounts(),
            "updated_count": len(deduped),
        }

    def commission_rules_summary(self) -> dict[str, Any]:
        sku_rows = self._execute(
            """
            SELECT sku_id, COALESCE(product_name, '') AS product_name, commission_rate
            FROM dim_sku_product_rules
            WHERE is_service_product = true
              AND commission_rate > 0
            ORDER BY sku_id
            """
        )
        return {
            "non_commission_owner_accounts": [
                row["owner_account_name"]
                for row in self.list_non_commission_owner_accounts()
            ],
            "commission_skus": [
                {
                    "sku_id": _to_str(row.get("sku_id")),
                    "product_name": _to_str(row.get("product_name")),
                    "commission_rate": _to_float(row.get("commission_rate")),
                }
                for row in sku_rows
            ],
        }

    def _sku_product_name(self, sku_id: str) -> str | None:
        rows = self._execute(
            """
            SELECT product_name
            FROM (
                SELECT product_name FROM raw_douyin_orders WHERE sku_id = :sku_id
                UNION ALL
                SELECT product_name FROM raw_douyin_verify_records WHERE sku_id = :sku_id
                UNION ALL
                SELECT product_name FROM dim_sku_product_rules WHERE sku_id = :sku_id
            ) names
            WHERE product_name IS NOT NULL AND product_name != ''
            LIMIT 1
            """,
            {"sku_id": sku_id},
        )
        return _to_str(rows[0].get("product_name")) if rows else None

    def latest_job(self) -> dict[str, Any] | None:
        rows = self.recent_jobs(1)
        return rows[0] if rows else None

    def recent_jobs(self, limit: int) -> list[dict[str, Any]]:
        rows = self._execute(
            """
            SELECT job_id, job_name, status, started_at, finished_at,
                   success_count, failed_count, error_message, metadata_json
            FROM job_runs
            ORDER BY started_at DESC, job_id DESC
            LIMIT :limit
            """,
            {"limit": limit},
        )
        return [self._clean_job(row) for row in rows]

    def store_ranking_report(self, filters: dict[str, Any]) -> dict[str, Any]:
        if self._pinned_aggregate_generation() is not None:
            if _to_str(filters.get("ranking_basis")).strip():
                return self._store_finance_ranking_report_pinned(filters)
            return self._store_ranking_report_pinned(filters)
        if _to_str(filters.get("ranking_basis")).strip():
            return self._store_finance_ranking_report(filters)
        period_type = _to_str(filters.get("period_type"), "MONTHLY")
        period_key = _to_str(filters.get("period_key"))
        page = _to_int(filters.get("page"), 1)
        page_size = _to_int(filters.get("page_size"), 20)
        product_scope = _normalize_product_scope_value(filters.get("product_scope"))
        product_type = _normalize_product_type_value(filters.get("product_type"))
        empty_totals = {
            "sales_order_count": 0,
            "sales_amount_cent": 0,
            "verified_order_count": 0,
            "verified_amount_cent": 0,
            "promotion_net_fee_cent": 0,
            "management_net_fee_cent": 0,
            "net_settlement_reference_cent": 0,
        }
        if period_type == "CUMULATIVE" and period_key < "2026-08":
            return {
                "period_type": period_type,
                "period_key": period_key,
                "product_scope": product_scope,
                "product_type": product_type,
                "formal_period_start_month": "2026-08",
                "scope_mode": filters.get("scope_mode", "AUTHORIZED"),
                "totals": empty_totals,
                "list": [],
                "total": 0,
                "page": page,
                "page_size": page_size,
            }

        params: dict[str, Any] = {
            "period_type": PERIOD_TYPE_TO_DB[period_type],
            "period_key": period_key,
        }
        clauses = [
            "period_type = :period_type",
            "period_key = :period_key",
            self._reporting_projection_product_condition(
                params,
                product_scope=product_scope,
                product_type=product_type,
                prefix="ranking_product",
            ),
        ]
        keyword = _to_str(filters.get("q")).strip()
        if keyword:
            params["q"] = f"%{keyword.lower()}%"
            clauses.append("LOWER(store_name) LIKE :q")
        scope_store_ids = filters.get("scope_store_ids")
        if filters.get("scope_mode") == "AUTHORIZED" and scope_store_ids is not None:
            placeholders, scope_params = _in_clause_params(
                "ranking_scope", scope_store_ids
            )
            if not placeholders:
                clauses.append("1 = 0")
            else:
                params.update(scope_params)
                clauses.append(f"store_id IN ({placeholders})")
        where_sql = " AND ".join(clauses)
        aggregate = self._execute(
            f"""
            SELECT COUNT(DISTINCT store_id) AS total,
                   COALESCE(SUM(sales_order_count), 0) AS sales_order_count,
                   COALESCE(SUM(sales_amount_cent), 0) AS sales_amount_cent,
                   COALESCE(SUM(verified_order_count), 0) AS verified_order_count,
                   COALESCE(SUM(verified_amount_cent), 0) AS verified_amount_cent,
                   COALESCE(SUM(promotion_net_fee_cent), 0) AS promotion_net_fee_cent,
                   COALESCE(SUM(management_net_fee_cent), 0) AS management_net_fee_cent,
                   COALESCE(SUM(net_settlement_reference_cent), 0)
                       AS net_settlement_reference_cent
            FROM agg_store_ranking
            WHERE {where_sql}
            """,
            params,
        )
        aggregate_row = aggregate[0] if aggregate else {}
        total = _to_int(aggregate_row.get("total"))
        sort_column = {
            "SALES_AMOUNT": "sales_amount_cent",
            "VERIFIED_AMOUNT": "verified_amount_cent",
            "PROMOTION_FEE": "promotion_net_fee_cent",
            "MANAGEMENT_FEE": "management_net_fee_cent",
            "NET_SETTLEMENT_REFERENCE": "net_settlement_reference_cent",
        }[_to_str(filters.get("sort_by"), "NET_SETTLEMENT_REFERENCE")]
        sort_order = (
            "ASC" if _to_str(filters.get("sort_order"), "DESC") == "ASC" else "DESC"
        )
        rows = self._execute(
            f"""
            SELECT ranked.*
            FROM (
                SELECT grouped.*,
                       ROW_NUMBER() OVER (
                           ORDER BY {sort_column} {sort_order}, store_id ASC
                       ) AS rank
                FROM (
                    SELECT store_id,
                           COALESCE(MAX(NULLIF(store_name, '')), store_id) AS store_name,
                           COALESCE(SUM(sales_order_count), 0) AS sales_order_count,
                           COALESCE(SUM(sales_amount_cent), 0) AS sales_amount_cent,
                           COALESCE(SUM(verified_order_count), 0) AS verified_order_count,
                           COALESCE(SUM(verified_amount_cent), 0) AS verified_amount_cent,
                           COALESCE(SUM(promotion_net_fee_cent), 0) AS promotion_net_fee_cent,
                           COALESCE(SUM(management_net_fee_cent), 0) AS management_net_fee_cent,
                           COALESCE(SUM(net_settlement_reference_cent), 0)
                               AS net_settlement_reference_cent
                    FROM agg_store_ranking
                    WHERE {where_sql}
                    GROUP BY store_id
                ) grouped
            ) ranked
            ORDER BY rank
            LIMIT :limit OFFSET :offset
            """,
            {
                **params,
                "limit": page_size,
                "offset": (page - 1) * page_size,
            },
        )
        metrics = tuple(empty_totals)
        return {
            "period_type": period_type,
            "period_key": period_key,
            "product_scope": product_scope,
            "product_type": product_type,
            "formal_period_start_month": "2026-08",
            "scope_mode": filters.get("scope_mode", "AUTHORIZED"),
            "totals": {
                key: _to_int(aggregate_row.get(key)) for key in metrics
            },
            "list": [
                {
                    "rank": _to_int(row.get("rank")),
                    "store_id": _to_str(row.get("store_id")),
                    "store_name": _to_str(row.get("store_name")),
                    **{key: _to_int(row.get(key)) for key in metrics},
                }
                for row in rows
            ],
            "total": total,
            "page": page,
            "page_size": page_size,
        }

    def _store_finance_ranking_report_pinned(
        self, filters: dict[str, Any]
    ) -> dict[str, Any]:
        period_type = _to_str(filters.get("period_type"), "MONTHLY")
        period_key = _to_str(filters.get("period_key"))
        ranking_basis = _to_str(filters.get("ranking_basis"))
        page = _to_int(filters.get("page"), 1)
        page_size = _to_int(filters.get("page_size"), 20)
        product_scope = _normalize_product_scope_value(filters.get("product_scope"))
        product_type = _normalize_product_type_value(filters.get("product_type"))
        metric_keys = (
            "sales_order_count_cumulative",
            "sales_amount_cumulative_cent",
            "verified_order_count_cumulative",
            "verified_amount_cumulative_cent",
            "promotion_month_fee_cent",
            "promotion_cumulative_fee_cent",
            "management_month_fee_cent",
            "management_cumulative_fee_cent",
            "net_settlement_reference_month_cent",
            "net_settlement_reference_cumulative_cent",
        )
        empty_metrics = {key: 0 for key in metric_keys}
        if period_key < "2026-08":
            return {
                "period_type": period_type,
                "period_key": period_key,
                "ranking_basis": ranking_basis,
                "product_scope": product_scope,
                "product_type": product_type,
                "formal_period_start_month": "2026-08",
                "scope_mode": filters.get("scope_mode", "AUTHORIZED"),
                "totals": {
                    "sales_order_count": 0,
                    "sales_amount_cent": 0,
                    "verified_order_count": 0,
                    "verified_amount_cent": 0,
                    "promotion_net_fee_cent": 0,
                    "management_net_fee_cent": 0,
                    "net_settlement_reference_cent": 0,
                    **empty_metrics,
                },
                "list": [],
                "total": 0,
                "page": page,
                "page_size": page_size,
            }

        params: dict[str, Any] = {}
        product_condition = self._reporting_projection_product_condition(
            params,
            product_scope=product_scope,
            product_type=product_type,
            prefix="finance_ranking_filter",
        )
        source_clauses = [
            product_condition.replace("product_scope", "source.product_scope")
            .replace("product_type", "source.product_type")
        ]
        keyword = _to_str(filters.get("q")).strip()
        if keyword:
            params["finance_ranking_keyword"] = f"%{keyword.lower()}%"
            source_clauses.append("LOWER(source.store_name) LIKE :finance_ranking_keyword")
        scope_store_ids = filters.get("scope_store_ids")
        if filters.get("scope_mode") == "AUTHORIZED" and scope_store_ids is not None:
            placeholders, scope_params = _in_clause_params(
                "finance_ranking_scope", scope_store_ids
            )
            if not placeholders:
                source_clauses.append("1 = 0")
            else:
                params.update(scope_params)
                source_clauses.append(f"source.store_id IN ({placeholders})")

        source_selects: list[str] = []
        for period_type_db, source_name in ((1, "monthly"), (2, "cumulative")):
            source_table, source_where, source_params = self._ranking_source_spec(
                period_type=period_type_db,
                period_key=period_key,
            )
            if source_table is None:
                continue
            namespaced_where = source_where
            for name, value in source_params.items():
                namespaced_name = f"finance_{source_name}_{name}"
                namespaced_where = namespaced_where.replace(
                    f":{name}", f":{namespaced_name}"
                )
                params[namespaced_name] = value
            period_param = f"finance_{source_name}_period_type"
            params[period_param] = period_type_db
            source_selects.append(
                f"""
                SELECT source.store_id,
                       source.store_name,
                       source.product_scope,
                       source.product_type,
                       source.sales_order_count,
                       source.sales_amount_cent,
                       source.verified_order_count,
                       source.verified_amount_cent,
                       source.promotion_net_fee_cent,
                       source.management_net_fee_cent,
                       source.net_settlement_reference_cent,
                       :{period_param} AS row_period_type
                FROM {source_table}
                WHERE {namespaced_where}
                  AND {' AND '.join(source_clauses)}
                """
            )

        if not source_selects:
            return {
                "period_type": period_type,
                "period_key": period_key,
                "ranking_basis": ranking_basis,
                "product_scope": product_scope,
                "product_type": product_type,
                "formal_period_start_month": "2026-08",
                "scope_mode": filters.get("scope_mode", "AUTHORIZED"),
                "totals": {
                    "sales_order_count": 0,
                    "sales_amount_cent": 0,
                    "verified_order_count": 0,
                    "verified_amount_cent": 0,
                    "promotion_net_fee_cent": 0,
                    "management_net_fee_cent": 0,
                    "net_settlement_reference_cent": 0,
                    **empty_metrics,
                },
                "list": [],
                "total": 0,
                "page": page,
                "page_size": page_size,
            }

        source_sql = "\nUNION ALL\n".join(source_selects)
        monthly_period_param = "finance_monthly_period_type"
        cumulative_period_param = "finance_cumulative_period_type"
        params[monthly_period_param] = 1
        params[cumulative_period_param] = 2
        grouped_sql = f"""
            SELECT ranked_source.store_id,
                   COALESCE(
                       MAX(NULLIF(ranked_source.store_name, '')),
                       ranked_source.store_id
                   ) AS store_name,
                   COALESCE(SUM(CASE WHEN ranked_source.row_period_type = :{cumulative_period_param}
                                     THEN ranked_source.sales_order_count ELSE 0 END), 0)
                       AS sales_order_count_cumulative,
                   COALESCE(SUM(CASE WHEN ranked_source.row_period_type = :{cumulative_period_param}
                                     THEN ranked_source.sales_amount_cent ELSE 0 END), 0)
                       AS sales_amount_cumulative_cent,
                   COALESCE(SUM(CASE WHEN ranked_source.row_period_type = :{cumulative_period_param}
                                     THEN ranked_source.verified_order_count ELSE 0 END), 0)
                       AS verified_order_count_cumulative,
                   COALESCE(SUM(CASE WHEN ranked_source.row_period_type = :{cumulative_period_param}
                                     THEN ranked_source.verified_amount_cent ELSE 0 END), 0)
                       AS verified_amount_cumulative_cent,
                   COALESCE(SUM(CASE WHEN ranked_source.row_period_type = :{monthly_period_param}
                                     THEN ranked_source.promotion_net_fee_cent ELSE 0 END), 0)
                       AS promotion_month_fee_cent,
                   COALESCE(SUM(CASE WHEN ranked_source.row_period_type = :{cumulative_period_param}
                                     THEN ranked_source.promotion_net_fee_cent ELSE 0 END), 0)
                       AS promotion_cumulative_fee_cent,
                   COALESCE(SUM(CASE WHEN ranked_source.row_period_type = :{monthly_period_param}
                                     THEN ranked_source.management_net_fee_cent ELSE 0 END), 0)
                       AS management_month_fee_cent,
                   COALESCE(SUM(CASE WHEN ranked_source.row_period_type = :{cumulative_period_param}
                                     THEN ranked_source.management_net_fee_cent ELSE 0 END), 0)
                       AS management_cumulative_fee_cent,
                   COALESCE(SUM(CASE WHEN ranked_source.row_period_type = :{monthly_period_param}
                                     THEN ranked_source.net_settlement_reference_cent ELSE 0 END), 0)
                       AS net_settlement_reference_month_cent,
                   COALESCE(SUM(CASE WHEN ranked_source.row_period_type = :{cumulative_period_param}
                                     THEN ranked_source.net_settlement_reference_cent ELSE 0 END), 0)
                       AS net_settlement_reference_cumulative_cent
            FROM ({source_sql}) ranked_source
            GROUP BY ranked_source.store_id
        """
        aggregate_rows = self._execute_lineage(
            f"""
            SELECT COUNT(*) AS total,
                   {', '.join(f'COALESCE(SUM({key}), 0) AS {key}' for key in metric_keys)}
            FROM ({grouped_sql}) grouped
            """,
            params,
        )
        aggregate_row = aggregate_rows[0] if aggregate_rows else {}
        sort_column = {
            "SALES_AMOUNT_CUMULATIVE": "sales_amount_cumulative_cent",
            "VERIFIED_AMOUNT_CUMULATIVE": "verified_amount_cumulative_cent",
            "PROMOTION_FEE_MONTH": "promotion_month_fee_cent",
            "PROMOTION_FEE_CUMULATIVE": "promotion_cumulative_fee_cent",
        }[ranking_basis]
        sort_order = (
            "ASC" if _to_str(filters.get("sort_order"), "DESC") == "ASC" else "DESC"
        )
        rows = self._execute_lineage(
            f"""
            SELECT ranked.*
            FROM ({grouped_sql}) ranked
            ORDER BY {sort_column} {sort_order}, store_id ASC
            LIMIT :finance_ranking_limit OFFSET :finance_ranking_offset
            """,
            {
                **params,
                "finance_ranking_limit": page_size,
                "finance_ranking_offset": (page - 1) * page_size,
            },
        )

        use_cumulative = period_type == "CUMULATIVE"

        def projection(values: dict[str, Any]) -> dict[str, Any]:
            metrics = {key: _to_int(values.get(key)) for key in metric_keys}
            return {
                "sales_order_count": metrics["sales_order_count_cumulative"],
                "sales_amount_cent": metrics["sales_amount_cumulative_cent"],
                "verified_order_count": metrics["verified_order_count_cumulative"],
                "verified_amount_cent": metrics["verified_amount_cumulative_cent"],
                "promotion_net_fee_cent": metrics[
                    "promotion_cumulative_fee_cent"
                    if use_cumulative
                    else "promotion_month_fee_cent"
                ],
                "management_net_fee_cent": metrics[
                    "management_cumulative_fee_cent"
                    if use_cumulative
                    else "management_month_fee_cent"
                ],
                "net_settlement_reference_cent": metrics[
                    "net_settlement_reference_cumulative_cent"
                    if use_cumulative
                    else "net_settlement_reference_month_cent"
                ],
                **metrics,
            }

        return {
            "period_type": period_type,
            "period_key": period_key,
            "ranking_basis": ranking_basis,
            "product_scope": product_scope,
            "product_type": product_type,
            "formal_period_start_month": "2026-08",
            "scope_mode": filters.get("scope_mode", "AUTHORIZED"),
            "totals": projection(aggregate_row),
            "list": [
                {
                    "rank": (page - 1) * page_size + index + 1,
                    "store_id": _to_str(row.get("store_id")),
                    "store_name": _to_str(row.get("store_name")),
                    **projection(row),
                }
                for index, row in enumerate(rows)
            ],
            "total": _to_int(aggregate_row.get("total")),
            "page": page,
            "page_size": page_size,
        }

    def _store_finance_ranking_report(
        self, filters: dict[str, Any]
    ) -> dict[str, Any]:
        period_type = _to_str(filters.get("period_type"), "MONTHLY")
        period_key = _to_str(filters.get("period_key"))
        ranking_basis = _to_str(filters.get("ranking_basis"))
        page = _to_int(filters.get("page"), 1)
        page_size = _to_int(filters.get("page_size"), 20)
        product_scope = _normalize_product_scope_value(filters.get("product_scope"))
        product_type = _normalize_product_type_value(filters.get("product_type"))
        metric_keys = (
            "sales_order_count_cumulative",
            "sales_amount_cumulative_cent",
            "verified_order_count_cumulative",
            "verified_amount_cumulative_cent",
            "promotion_month_fee_cent",
            "promotion_cumulative_fee_cent",
            "management_month_fee_cent",
            "management_cumulative_fee_cent",
            "net_settlement_reference_month_cent",
            "net_settlement_reference_cumulative_cent",
        )
        empty_metrics = {key: 0 for key in metric_keys}
        if period_key < "2026-08":
            return {
                "period_type": period_type,
                "period_key": period_key,
                "ranking_basis": ranking_basis,
                "product_scope": product_scope,
                "product_type": product_type,
                "formal_period_start_month": "2026-08",
                "scope_mode": filters.get("scope_mode", "AUTHORIZED"),
                "totals": {
                    "sales_order_count": 0,
                    "sales_amount_cent": 0,
                    "verified_order_count": 0,
                    "verified_amount_cent": 0,
                    "promotion_net_fee_cent": 0,
                    "management_net_fee_cent": 0,
                    "net_settlement_reference_cent": 0,
                    **empty_metrics,
                },
                "list": [],
                "total": 0,
                "page": page,
                "page_size": page_size,
            }

        params: dict[str, Any] = {
            "period_key": period_key,
            "monthly_period_type": PERIOD_TYPE_TO_DB["MONTHLY"],
            "cumulative_period_type": PERIOD_TYPE_TO_DB["CUMULATIVE"],
        }
        clauses = [
            "period_key = :period_key",
            "period_type IN (:monthly_period_type, :cumulative_period_type)",
            self._reporting_projection_product_condition(
                params,
                product_scope=product_scope,
                product_type=product_type,
                prefix="store_finance_ranking_product",
            ),
        ]
        keyword = _to_str(filters.get("q")).strip()
        if keyword:
            params["q"] = f"%{keyword.lower()}%"
            clauses.append("LOWER(store_name) LIKE :q")
        scope_store_ids = filters.get("scope_store_ids")
        if filters.get("scope_mode") == "AUTHORIZED" and scope_store_ids is not None:
            placeholders, scope_params = _in_clause_params(
                "store_finance_ranking_scope", scope_store_ids
            )
            if not placeholders:
                clauses.append("1 = 0")
            else:
                params.update(scope_params)
                clauses.append(f"store_id IN ({placeholders})")
        where_sql = " AND ".join(clauses)
        grouped_sql = f"""
            SELECT store_id,
                   COALESCE(MAX(NULLIF(store_name, '')), store_id) AS store_name,
                   COALESCE(SUM(CASE WHEN period_type = :cumulative_period_type THEN sales_order_count ELSE 0 END), 0) AS sales_order_count_cumulative,
                   COALESCE(SUM(CASE WHEN period_type = :cumulative_period_type THEN sales_amount_cent ELSE 0 END), 0) AS sales_amount_cumulative_cent,
                   COALESCE(SUM(CASE WHEN period_type = :cumulative_period_type THEN verified_order_count ELSE 0 END), 0) AS verified_order_count_cumulative,
                   COALESCE(SUM(CASE WHEN period_type = :cumulative_period_type THEN verified_amount_cent ELSE 0 END), 0) AS verified_amount_cumulative_cent,
                   COALESCE(SUM(CASE WHEN period_type = :monthly_period_type THEN promotion_net_fee_cent ELSE 0 END), 0) AS promotion_month_fee_cent,
                   COALESCE(SUM(CASE WHEN period_type = :cumulative_period_type THEN promotion_net_fee_cent ELSE 0 END), 0) AS promotion_cumulative_fee_cent,
                   COALESCE(SUM(CASE WHEN period_type = :monthly_period_type THEN management_net_fee_cent ELSE 0 END), 0) AS management_month_fee_cent,
                   COALESCE(SUM(CASE WHEN period_type = :cumulative_period_type THEN management_net_fee_cent ELSE 0 END), 0) AS management_cumulative_fee_cent,
                   COALESCE(SUM(CASE WHEN period_type = :monthly_period_type THEN net_settlement_reference_cent ELSE 0 END), 0) AS net_settlement_reference_month_cent,
                   COALESCE(SUM(CASE WHEN period_type = :cumulative_period_type THEN net_settlement_reference_cent ELSE 0 END), 0) AS net_settlement_reference_cumulative_cent
            FROM agg_store_ranking
            WHERE {where_sql}
            GROUP BY store_id
        """
        aggregate_rows = self._execute(
            f"""
            SELECT COUNT(*) AS total,
                   {', '.join(f'COALESCE(SUM({key}), 0) AS {key}' for key in metric_keys)}
            FROM ({grouped_sql}) grouped
            """,
            params,
        )
        aggregate_row = aggregate_rows[0] if aggregate_rows else {}
        sort_column = {
            "SALES_AMOUNT_CUMULATIVE": "sales_amount_cumulative_cent",
            "VERIFIED_AMOUNT_CUMULATIVE": "verified_amount_cumulative_cent",
            "PROMOTION_FEE_MONTH": "promotion_month_fee_cent",
            "PROMOTION_FEE_CUMULATIVE": "promotion_cumulative_fee_cent",
        }[ranking_basis]
        sort_order = (
            "ASC" if _to_str(filters.get("sort_order"), "DESC") == "ASC" else "DESC"
        )
        rows = self._execute(
            f"""
            SELECT ranked.*
            FROM (
                SELECT grouped.*,
                       ROW_NUMBER() OVER (
                           ORDER BY {sort_column} {sort_order}, store_id ASC
                       ) AS rank
                FROM ({grouped_sql}) grouped
            ) ranked
            ORDER BY rank
            LIMIT :limit OFFSET :offset
            """,
            {
                **params,
                "limit": page_size,
                "offset": (page - 1) * page_size,
            },
        )

        use_cumulative = period_type == "CUMULATIVE"

        def projection(values: dict[str, Any]) -> dict[str, Any]:
            metrics = {key: _to_int(values.get(key)) for key in metric_keys}
            return {
                "sales_order_count": metrics["sales_order_count_cumulative"],
                "sales_amount_cent": metrics["sales_amount_cumulative_cent"],
                "verified_order_count": metrics["verified_order_count_cumulative"],
                "verified_amount_cent": metrics["verified_amount_cumulative_cent"],
                "promotion_net_fee_cent": metrics[
                    "promotion_cumulative_fee_cent"
                    if use_cumulative
                    else "promotion_month_fee_cent"
                ],
                "management_net_fee_cent": metrics[
                    "management_cumulative_fee_cent"
                    if use_cumulative
                    else "management_month_fee_cent"
                ],
                "net_settlement_reference_cent": metrics[
                    "net_settlement_reference_cumulative_cent"
                    if use_cumulative
                    else "net_settlement_reference_month_cent"
                ],
                **metrics,
            }

        return {
            "period_type": period_type,
            "period_key": period_key,
            "ranking_basis": ranking_basis,
            "product_scope": product_scope,
            "product_type": product_type,
            "formal_period_start_month": "2026-08",
            "scope_mode": filters.get("scope_mode", "AUTHORIZED"),
            "totals": projection(aggregate_row),
            "list": [
                {
                    "rank": _to_int(row.get("rank")),
                    "store_id": _to_str(row.get("store_id")),
                    "store_name": _to_str(row.get("store_name")),
                    **projection(row),
                }
                for row in rows
            ],
            "total": _to_int(aggregate_row.get("total")),
            "page": page,
            "page_size": page_size,
        }

    def _computed_store_cumulative(self, filters: dict[str, Any]) -> dict[str, int]:
        """Read displayed fees from the pinned ranking, never from formal bills.

        A period with no rows of its own must not reset the formal cumulative;
        ``store_ranking_report`` resolves the newest published cumulative period
        inside the formal window, so 2026-09 still reports 2026-08 → 2026-09.
        """

        fields = ("promotion_net_fee_cent", "management_net_fee_cent")
        if self._pinned_aggregate_generation() is None:
            return {key: 0 for key in fields}
        report = self.store_ranking_report({
            "period_type": "CUMULATIVE",
            "period_key": filters.get("month"),
            "product_scope": "all",
            "product_type": filters.get("product_type"),
            "scope_mode": "AUTHORIZED",
            "scope_store_ids": (_to_str(filters.get("store_id")),),
            "page": 1,
            "page_size": 1,
        })
        return {key: _to_int(report["totals"].get(key)) for key in fields}

    def monthly_settlement_report(self, filters: dict[str, Any]) -> dict[str, Any]:
        if self._pinned_aggregate_generation() is not None:
            return self._monthly_settlement_report_pinned(filters)
        store_id = _to_str(filters.get("store_id"))
        month = _to_str(filters.get("month"))
        product_scope = _normalize_product_scope_value(filters.get("product_scope"))
        product_type = _normalize_product_type_value(filters.get("product_type"))
        projection_params: dict[str, Any] = {
            "store_id": store_id,
            "month": month,
        }
        product_condition = self._reporting_projection_product_condition(
            projection_params,
            product_scope=product_scope,
            product_type=product_type,
            prefix="monthly_product",
        )
        rows = self._execute(
            f"""
            SELECT COALESCE(SUM(sales_order_count), 0) AS sales_order_count,
                   COALESCE(SUM(sales_amount_cent), 0) AS sales_amount_cent,
                   COALESCE(SUM(verified_order_count), 0) AS verified_order_count,
                   COALESCE(SUM(verified_amount_cent), 0) AS verified_amount_cent,
                   COALESCE(SUM(promotion_base_cent), 0) AS promotion_base_cent,
                   COALESCE(SUM(promotion_original_fee_cent), 0)
                       AS promotion_original_fee_cent,
                   COALESCE(SUM(promotion_adjustment_fee_cent), 0)
                       AS promotion_adjustment_fee_cent,
                   COALESCE(SUM(promotion_net_fee_cent), 0) AS promotion_net_fee_cent,
                   COALESCE(SUM(management_base_cent), 0) AS management_base_cent,
                   COALESCE(SUM(management_original_fee_cent), 0)
                       AS management_original_fee_cent,
                   COALESCE(SUM(management_adjustment_fee_cent), 0)
                       AS management_adjustment_fee_cent,
                   COALESCE(SUM(management_net_fee_cent), 0) AS management_net_fee_cent,
                   MAX(statement_status) AS statement_status
            FROM agg_store_monthly_settlement
            WHERE store_id = :store_id
              AND month = :month
              AND {product_condition}
            """,
            projection_params,
        )
        projection = rows[0] if rows else {}
        statement_rows = self._execute(
            """
            SELECT statement_id, statement_status, confirmed_at, locked_at, lock_version
            FROM settlement_statement
            WHERE store_id = :store_id AND statement_month = :month
              AND is_current = TRUE
            LIMIT 1
            """,
            {"store_id": store_id, "month": month},
        )
        statement_row = statement_rows[0] if statement_rows else None
        statement = None
        if statement_row is not None:
            statement = {
                "statement_id": _to_str(statement_row.get("statement_id")),
                "statement_status": STATEMENT_STATUS_FROM_DB.get(
                    _to_int(statement_row.get("statement_status")), "GENERATING"
                ),
                "confirmed_at": statement_row.get("confirmed_at"),
                "locked_at": statement_row.get("locked_at"),
                "lock_version": statement_row.get("lock_version"),
            }
        metric_fields = (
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
        )
        metrics = {key: _to_int(projection.get(key)) for key in metric_fields}
        metrics["net_settlement_reference_cent"] = (
            metrics["promotion_net_fee_cent"] - metrics["management_net_fee_cent"]
        )
        lines = self._statement_report_lines(
            statement_id=(
                statement["statement_id"]
                if statement and statement["statement_status"] == "LOCKED"
                else None
            ),
            store_id=store_id,
            month=month,
            product_scope=product_scope,
            product_type=product_type,
        )
        if statement and statement["statement_status"] == "LOCKED":
            promotion_lines = [
                line for line in lines if line["fee_direction"] == "PROMOTION"
            ]
            management_lines = [
                line for line in lines if line["fee_direction"] == "MANAGEMENT"
            ]
            metrics.update(
                {
                    "promotion_base_cent": sum(
                        line["net_base_cent"] for line in promotion_lines
                    ),
                    "promotion_original_fee_cent": sum(
                        line["original_fee_cent"] for line in promotion_lines
                    ),
                    "promotion_adjustment_fee_cent": sum(
                        line["adjustment_fee_cent"] for line in promotion_lines
                    ),
                    "promotion_net_fee_cent": sum(
                        line["net_fee_cent"] for line in promotion_lines
                    ),
                    "management_base_cent": sum(
                        line["net_base_cent"] for line in management_lines
                    ),
                    "management_original_fee_cent": sum(
                        line["original_fee_cent"] for line in management_lines
                    ),
                    "management_adjustment_fee_cent": sum(
                        line["adjustment_fee_cent"] for line in management_lines
                    ),
                    "management_net_fee_cent": sum(
                        line["net_fee_cent"] for line in management_lines
                    ),
                }
            )
            metrics["net_settlement_reference_cent"] = (
                metrics["promotion_net_fee_cent"]
                - metrics["management_net_fee_cent"]
            )
        return {
            "store": self.get_store(store_id),
            "month": month,
            "product_scope": product_scope,
            "product_type": product_type,
            "is_formal_period": month >= "2026-08",
            "statement": statement,
            "metrics": metrics,
            "computed_cumulative": self._computed_store_cumulative(filters),
            "lines": lines,
        }

    def _statement_report_lines(
        self,
        *,
        statement_id: str | None,
        store_id: str,
        month: str,
        product_scope: str,
        product_type: str,
    ) -> list[dict[str, Any]]:
        dimension_clauses: list[str] = []
        dimension_params: dict[str, Any] = {}
        if product_type != "all":
            dimension_clauses.append("product_type = :product_type")
            dimension_params["product_type"] = product_type
        else:
            visible_product_types = self._visible_product_types()
            if visible_product_types is not None:
                placeholders, visible_params = _in_clause_params(
                    "statement_visible_type", visible_product_types
                )
                if not placeholders:
                    dimension_clauses.append("1 = 0")
                else:
                    dimension_params.update(visible_params)
                    dimension_clauses.append(
                        f"product_type IN ({placeholders})"
                    )
        dimension_sql = (
            " AND " + " AND ".join(dimension_clauses)
            if dimension_clauses
            else ""
        )
        if statement_id:
            rows = self._execute(
                f"""
                SELECT statement_line_id, fee_direction, product_scope, product_type,
                       original_entry_count, adjustment_entry_count,
                       original_base_cent, adjustment_base_cent, net_base_cent,
                       original_fee_cent, adjustment_fee_cent, net_fee_cent
                FROM settlement_statement_line
                WHERE statement_id = :statement_id
                  {dimension_sql}
                ORDER BY fee_direction, product_scope, product_type
                """,
                {
                    "statement_id": statement_id,
                    **dimension_params,
                },
            )
        else:
            result_dimension_sql = dimension_sql.replace(
                "product_scope", "r.product_scope"
            ).replace("product_type", "r.product_type")
            rows = self._execute(
                f"""
                SELECT NULL AS statement_line_id, r.fee_direction,
                       r.product_scope, r.product_type,
                       COALESCE(SUM(CASE WHEN r.original_business_month = :month THEN 1 ELSE 0 END), 0)
                           AS original_entry_count,
                       COALESCE(SUM(a.adjustment_entry_count), 0)
                           AS adjustment_entry_count,
                       COALESCE(SUM(CASE WHEN r.original_business_month = :month
                           THEN r.fee_base_cent ELSE 0 END), 0) AS original_base_cent,
                       COALESCE(SUM(a.adjustment_base_cent), 0) AS adjustment_base_cent,
                       COALESCE(SUM(CASE WHEN r.original_business_month = :month
                           THEN r.fee_base_cent ELSE 0 END), 0)
                           + COALESCE(SUM(a.adjustment_base_cent), 0) AS net_base_cent,
                       COALESCE(SUM(CASE WHEN r.original_business_month = :month
                           THEN r.fee_amount_cent ELSE 0 END), 0) AS original_fee_cent,
                       COALESCE(SUM(a.adjustment_fee_cent), 0) AS adjustment_fee_cent,
                       COALESCE(SUM(CASE WHEN r.original_business_month = :month
                           THEN r.fee_amount_cent ELSE 0 END), 0)
                           + COALESCE(SUM(a.adjustment_fee_cent), 0) AS net_fee_cent
                FROM settlement_fee_result_current c
                JOIN settlement_fee_result r ON r.fee_result_id = c.fee_result_id
                LEFT JOIN (
                    SELECT original_fee_result_id,
                           COUNT(*) AS adjustment_entry_count,
                           SUM(adjustment_base_cent) AS adjustment_base_cent,
                           SUM(adjustment_fee_cent) AS adjustment_fee_cent
                    FROM settlement_fee_adjustment
                    WHERE adjustment_posting_month = :month
                    GROUP BY original_fee_result_id
                ) a ON a.original_fee_result_id = r.fee_result_id
                WHERE (r.original_business_month = :month
                    OR COALESCE(a.adjustment_entry_count, 0) > 0)
                  {result_dimension_sql}
                  AND ((r.fee_direction = 1 AND r.sale_store_id = :store_id)
                    OR (r.fee_direction = 2 AND r.verify_store_id = :store_id))
                GROUP BY r.fee_direction, r.product_scope, r.product_type
                ORDER BY r.fee_direction, r.product_scope, r.product_type
                """,
                {
                    "store_id": store_id,
                    "month": month,
                    **dimension_params,
                },
            )
        cleaned: list[dict[str, Any]] = []
        for row in rows:
            source_rows = self._execute(
                """
                SELECT DISTINCT r.fee_rate, r.rule_version
                FROM settlement_fee_result r
                LEFT JOIN settlement_fee_result_current c
                  ON c.fee_result_id = r.fee_result_id
                LEFT JOIN settlement_statement_entry e
                  ON e.original_fee_result_id = r.fee_result_id
                WHERE (CAST(:statement_line_id AS TEXT) IS NULL OR e.statement_line_id = :statement_line_id)
                  AND (CAST(:statement_line_id AS TEXT) IS NOT NULL OR c.fee_result_id = r.fee_result_id)
                  AND r.fee_direction = :fee_direction
                  AND r.product_scope = :product_scope
                  AND r.product_type = :product_type
                  AND ((r.fee_direction = 1 AND r.sale_store_id = :store_id)
                    OR (r.fee_direction = 2 AND r.verify_store_id = :store_id))
                  AND (
                      CAST(:statement_line_id AS TEXT) IS NOT NULL
                      OR r.original_business_month = :month
                      OR EXISTS (
                          SELECT 1
                          FROM settlement_fee_adjustment rate_adjustment
                          WHERE rate_adjustment.original_fee_result_id = r.fee_result_id
                            AND rate_adjustment.adjustment_posting_month = :month
                      )
                  )
                ORDER BY r.fee_rate, r.rule_version
                """,
                {
                    "statement_line_id": row.get("statement_line_id"),
                    "fee_direction": row.get("fee_direction"),
                    "product_scope": row.get("product_scope"),
                    "product_type": row.get("product_type"),
                    "store_id": store_id,
                    "month": month,
                },
            )
            rates = sorted(
                {self._format_rate(item.get("fee_rate")) for item in source_rows}
            )
            versions = sorted(
                {_to_str(item.get("rule_version")) for item in source_rows if item.get("rule_version")}
            )
            cleaned.append(
                {
                    "statement_line_id": row.get("statement_line_id"),
                    "fee_direction": FEE_DIRECTION_FROM_DB.get(
                        _to_int(row.get("fee_direction")), "PROMOTION"
                    ),
                    "product_scope": _to_str(row.get("product_scope")),
                    "product_type": _to_str(row.get("product_type")),
                    "original_entry_count": _to_int(row.get("original_entry_count")),
                    "adjustment_entry_count": _to_int(row.get("adjustment_entry_count")),
                    "original_base_cent": _to_int(row.get("original_base_cent")),
                    "adjustment_base_cent": _to_int(row.get("adjustment_base_cent")),
                    "net_base_cent": _to_int(row.get("net_base_cent")),
                    "original_fee_cent": _to_int(row.get("original_fee_cent")),
                    "adjustment_fee_cent": _to_int(row.get("adjustment_fee_cent")),
                    "net_fee_cent": _to_int(row.get("net_fee_cent")),
                    "min_fee_rate": rates[0] if rates else None,
                    "max_fee_rate": rates[-1] if rates else None,
                    "rule_version_count": len(versions),
                    "fee_rates": rates,
                    "rule_versions": versions,
                }
            )
        return cleaned

    def order_fee_details(self, filters: dict[str, Any]) -> dict[str, Any]:
        context_filters = {
            **filters,
            "sale_month": None,
            "verify_month": None,
            "q": None,
            "data_status": None,
            "_select_mode": "context",
        }
        context_rows, statement_status = self._order_fee_source_rows(context_filters)
        fee_rates = sorted(
            {self._format_rate(row.get("fee_rate")) for row in context_rows}
        )
        rule_versions = sorted(
            {
                _to_str(row.get("rule_version"))
                for row in context_rows
                if row.get("rule_version")
            }
        )
        requested_rates = sorted(
            {self._format_rate(value) for value in filters.get("fee_rates", [])}
        )
        requested_versions = sorted(
            {_to_str(value) for value in filters.get("rule_versions", []) if value}
        )
        if requested_rates and requested_rates != fee_rates:
            raise ReportingValidationError(
                "feeRates 与当前来源上下文不一致，请返回单店分账重新选择",
                field="feeRates",
            )
        if requested_versions and requested_versions != rule_versions:
            raise ReportingValidationError(
                "ruleVersions 与当前来源上下文不一致，请返回单店分账重新选择",
                field="ruleVersions",
            )

        page = _to_int(filters.get("page"), 1)
        page_size = _to_int(filters.get("page_size"), 50)
        data_status = filters.get("data_status")
        if filters.get("export"):
            rows = self._order_fee_source_rows(filters)[0]
            adjustments_by_result = self._order_fee_adjustments_by_result(rows)
            cleaned = [
                self._clean_order_fee_row(
                    row,
                    statement_status,
                    adjustments_by_result.get(self._order_fee_row_key(row), []),
                )
                for row in rows
            ]
        else:
            count_rows = self._order_fee_source_rows(
                {**filters, "_select_mode": "count"}
            )[0]
            total = _to_int(count_rows[0].get("total")) if count_rows else 0
            rows = self._order_fee_source_rows(
                {
                    **filters,
                    "_limit": page_size,
                    "_offset": (page - 1) * page_size,
                }
            )[0]
            adjustments_by_result = self._order_fee_adjustments_by_result(rows)
            cleaned = [
                self._clean_order_fee_row(
                    row,
                    statement_status,
                    adjustments_by_result.get(self._order_fee_row_key(row), []),
                )
                for row in rows
            ]
        if data_status:
            cleaned = [
                row for row in cleaned if self._order_fee_data_status(row) == data_status
            ]
        if filters.get("export"):
            total = len(cleaned)
        context = {
            "statement_id": filters.get("statement_id"),
            "statement_line_id": filters.get("statement_line_id"),
            "store_id": filters.get("store_id"),
            "month": filters.get("month"),
            "sale_month": filters.get("sale_month"),
            "verify_month": filters.get("verify_month"),
            "fee_direction": filters.get("fee_direction"),
            "product_scope": "all",
            "product_type": filters.get("product_type", "all"),
            "fee_rates": fee_rates,
            "rule_versions": rule_versions,
            "data_status": data_status,
            "q": filters.get("q"),
            "statement_status": statement_status,
        }
        return {
            "context": context,
            "list": cleaned,
            "total": total,
            "page": page,
            "page_size": page_size,
        }

    @staticmethod
    def _commission_product_type_sql(sku_column: str, snapshot_column: str) -> str:
        """Read a display type by exact SKU, retaining the financial snapshot."""
        catalog = f"(SELECT cc.product_type FROM dim_sku_product_rules cc WHERE cc.sku_id = {sku_column})"
        return (f"CASE WHEN {snapshot_column} = '售后官方' OR {catalog} = '售后官方' THEN '售后官方' "
                f"WHEN {catalog} = '精诚养车' THEN '精诚养车' ELSE {snapshot_column} END")

    def _order_fee_source_rows(
        self, filters: dict[str, Any]
    ) -> tuple[list[dict[str, Any]], str | None]:
        from apps.worker.account_qualification import FIRST_MONTH

        statement_id = filters.get("statement_id")
        monthly_mode = monthly_settlement_enabled()
        if monthly_mode and not statement_id and (not filters.get("month") or filters["month"] >= FIRST_MONTH):
            return self._certified_order_fee_source_rows(filters)
        statement_line_id = filters.get("statement_line_id")
        params: dict[str, Any] = {
            "fee_direction": FEE_DIRECTION_TO_DB[filters["fee_direction"]],
        }
        requested_product_scope = filters.get("product_scope", "all")
        requested_product_type = filters.get("product_type", "all")
        statement_status = None
        if statement_id:
            statement_rows = self._execute(
                """
                SELECT store_id, statement_status, statement_month
                FROM settlement_statement
                WHERE statement_id = :statement_id
                LIMIT 1
                """,
                {"statement_id": statement_id},
            )
            if not statement_rows:
                raise ReportingValidationError(
                    "statementId 不存在或已失效", field="statementId"
                )
            statement_row = statement_rows[0]
            scope_store_ids = filters.get("scope_store_ids")
            if scope_store_ids is not None and _to_str(
                statement_row.get("store_id")
            ) not in set(scope_store_ids):
                raise ReportingPermissionError("账单不在当前用户门店范围内")
            statement_status = STATEMENT_STATUS_FROM_DB.get(
                _to_int(statement_row.get("statement_status")), "GENERATING"
            )
            if statement_status != "LOCKED":
                raise ReportingValidationError(
                    "statementId 仅支持已锁账明细下钻",
                    field="statementId",
                )
            line_rows = self._execute(
                """
                SELECT 1
                FROM settlement_statement_line
                WHERE statement_id = :statement_id
                  AND statement_line_id = :statement_line_id
                LIMIT 1
                """,
                {
                    "statement_id": statement_id,
                    "statement_line_id": statement_line_id,
                },
            )
            if not line_rows:
                raise ReportingValidationError(
                    "statementLineId 不属于 statementId", field="statementLineId"
                )
            if monthly_mode and statement_row["statement_month"] >= FIRST_MONTH:
                return self._certified_order_fee_source_rows({
                    **filters, "month": statement_row["statement_month"],
                    "_monthly_statement_ids": (statement_id,),
                })
            params.update(
                {
                    "statement_id": statement_id,
                    "statement_line_id": statement_line_id,
                }
            )
            source_sql = """
                (
                    SELECT original_fee_result_id,
                           COALESCE(
                               MAX(CASE WHEN source_type = 1 THEN statement_entry_id END),
                               MIN(statement_entry_id)
                           ) AS statement_entry_id,
                           statement_id,
                           statement_line_id
                    FROM settlement_statement_entry
                    WHERE statement_id = :statement_id
                      AND statement_line_id = :statement_line_id
                    GROUP BY original_fee_result_id, statement_id, statement_line_id
                ) e
                JOIN settlement_fee_result r
                  ON r.fee_result_id = e.original_fee_result_id
            """
            clauses = [
                "e.statement_id = :statement_id",
                "e.statement_line_id = :statement_line_id",
                "r.fee_direction = :fee_direction",
            ]
            entry_fields = (
                "e.statement_entry_id, e.statement_id, e.statement_line_id"
            )
        else:
            source_sql = """
                settlement_fee_result_current c
                JOIN settlement_fee_result r ON r.fee_result_id = c.fee_result_id
            """
            store_column = (
                "r.sale_store_id"
                if filters["fee_direction"] == "PROMOTION"
                else "r.verify_store_id"
            )
            clauses = ["r.fee_direction = :fee_direction"]
            month = filters.get("month")
            if month:
                params["month"] = month
                clauses.append(
                    "(r.original_business_month = :month OR EXISTS ("
                    "SELECT 1 FROM settlement_fee_adjustment month_adjustment "
                    "WHERE month_adjustment.original_fee_result_id = r.fee_result_id "
                    "AND month_adjustment.adjustment_posting_month = :month))"
                )
            store_id = filters.get("store_id")
            if store_id:
                params["store_id"] = store_id
                clauses.append(f"{store_column} = :store_id")
            scope_store_ids = filters.get("scope_store_ids")
            if scope_store_ids is not None:
                placeholders, scope_params = _in_clause_params(
                    "order_fee_scope_store", tuple(scope_store_ids)
                )
                if not placeholders:
                    clauses.append("1 = 0")
                else:
                    params.update(scope_params)
                    clauses.append(f"{store_column} IN ({placeholders})")
            entry_fields = (
                "NULL AS statement_entry_id, NULL AS statement_id, "
                "NULL AS statement_line_id"
            )

        data_status = filters.get("data_status")
        if data_status:
            if statement_id:
                if data_status != "LOCKED":
                    clauses.append("1 = 0")
            elif data_status == "LOCKED":
                clauses.append("1 = 0")
            elif data_status == "BLOCKED":
                clauses.append("COALESCE(r.result_status, 0) NOT IN (1, 2)")
            elif data_status == "ADJUSTED":
                clauses.append("r.result_status IN (1, 2)")
                clauses.append(
                    "EXISTS (SELECT 1 FROM settlement_fee_adjustment status_adjustment "
                    "WHERE status_adjustment.original_fee_result_id = r.fee_result_id)"
                )
            elif data_status == "VALID":
                clauses.append("r.result_status IN (1, 2)")
                clauses.append(
                    "NOT EXISTS (SELECT 1 FROM settlement_fee_adjustment status_adjustment "
                    "WHERE status_adjustment.original_fee_result_id = r.fee_result_id)"
                )

        classification_sku = ("COALESCE((SELECT NULLIF(ce.sku_id_snapshot, '') "
            "FROM settlement_statement_entry ce WHERE ce.statement_entry_id = e.statement_entry_id), r.sku_id)"
            if statement_id else "r.sku_id")
        reporting_product_type = self._commission_product_type_sql(classification_sku, "r.product_type")
        if requested_product_type != "all":
            params["product_type"] = requested_product_type
            clauses.append(f"{reporting_product_type} = :product_type")
        else:
            visible_product_types = self._visible_product_types()
            if visible_product_types is not None:
                placeholders, visible_params = _in_clause_params(
                    "detail_visible_type", visible_product_types
                )
                if not placeholders:
                    clauses.append("1 = 0")
                else:
                    params.update(visible_params)
                    clauses.append(f"r.product_type IN ({placeholders})")

        sale_month = filters.get("sale_month")
        verify_month = filters.get("verify_month")
        if sale_month:
            params["sale_month"] = sale_month
            clauses.append(f"{self._month_expr('o.sale_time')} = :sale_month")
        verify_time_sql = """(
            SELECT MAX(v.verify_time)
            FROM raw_douyin_verify_records v
            WHERE v.coupon_id = r.coupon_id
        )"""
        if verify_month:
            params["verify_month"] = verify_month
            clauses.append(f"{self._month_expr(verify_time_sql)} = :verify_month")
        keyword = _to_str(filters.get("q")).strip()
        if keyword:
            params["q"] = f"%{keyword.lower()}%"
            clauses.append(
                "(LOWER(r.order_id) LIKE :q OR LOWER(r.coupon_id) LIKE :q "
                "OR LOWER(r.sale_account_match_json ->> 'account_name') LIKE :q "
                "OR LOWER(r.sale_account_match_json ->> 'douyin_id') LIKE :q "
                "OR LOWER(r.sku_id) LIKE :q OR LOWER(COALESCE(o.product_name, '')) LIKE :q)"
            )
        select_mode = filters.get("_select_mode")
        if select_mode == "context":
            rows = self._execute(
                f"""
                SELECT DISTINCT r.fee_rate, r.rule_version
                FROM {source_sql}
                LEFT JOIN raw_douyin_orders o ON o.order_id = r.order_id
                WHERE {' AND '.join(clauses)}
                """,
                params,
            )
            return rows, statement_status
        if select_mode == "count":
            rows = self._execute(
                f"""
                SELECT COUNT(*) AS total
                FROM {source_sql}
                LEFT JOIN raw_douyin_orders o ON o.order_id = r.order_id
                WHERE {' AND '.join(clauses)}
                """,
                params,
            )
            return rows, statement_status
        pagination_sql = ""
        if filters.get("_limit") is not None:
            params["order_fee_limit"] = _to_int(filters.get("_limit"), 50)
            params["order_fee_offset"] = _to_int(filters.get("_offset"), 0)
            pagination_sql = "LIMIT :order_fee_limit OFFSET :order_fee_offset"
        rows = self._execute(
            f"""
            SELECT {entry_fields},
                   r.fee_result_id, r.order_id, r.coupon_id,
                   r.sale_account_match_json ->> 'account_name' AS seller_nickname,
                   r.sale_account_match_json ->> 'douyin_id' AS seller_douyin_id,
                   o.order_status_normalized AS order_status,
                   cp.coupon_status_normalized AS coupon_status,
                   r.fee_direction, r.original_business_month,
                   r.rule_match_date, o.sale_time,
                   {verify_time_sql} AS verify_time,
                   r.sale_store_id,
                   (SELECT store_name FROM dim_stores ds
                     WHERE ds.store_id = r.sale_store_id LIMIT 1) AS sale_store_name,
                   r.verify_store_id,
                   (SELECT store_name FROM dim_stores ds
                     WHERE ds.store_id = r.verify_store_id LIMIT 1) AS verify_store_name,
                   r.sku_id,
                   (SELECT sku_name FROM dim_sku_product_rules d
                     WHERE d.sku_id = r.sku_id LIMIT 1) AS sku_name,
                   COALESCE(
                       (SELECT product_name FROM dim_sku_product_rules d
                         WHERE d.sku_id = r.sku_id LIMIT 1),
                       o.product_name
                   ) AS product_name,
                   r.product_scope, {reporting_product_type} AS product_type,
                   r.product_type AS snapshot_product_type, r.sale_channel_normalized,
                   r.source_amount_cent, r.refunded_amount_cent,
                   r.fee_base_cent, r.fee_rate, r.fee_amount_cent,
                   r.rule_version, r.result_status
            FROM {source_sql}
            LEFT JOIN raw_douyin_orders o ON o.order_id = r.order_id
            LEFT JOIN raw_douyin_order_coupons cp ON cp.coupon_id = r.coupon_id
            WHERE {' AND '.join(clauses)}
            ORDER BY o.sale_time DESC, r.order_id, r.coupon_id, r.fee_result_id
            {pagination_sql}
            """,
            params,
        )
        return rows, statement_status

    def _certified_order_fee_source_rows(
        self, filters: dict[str, Any],
    ) -> tuple[list[dict[str, Any]], str | None]:
        # Accept only statement identities from the route's pinned publication.
        # A ready raw-source month may still have no certified store statement.
        month = filters.get("month")
        statement_ids = tuple(filters.get("_monthly_statement_ids") or ())
        if not month or not statement_ids:
            return [], None
        statement_sql, params = _in_clause_params("monthly_fee_bill", statement_ids)
        params.update(month=month, fee_direction=FEE_DIRECTION_TO_DB[filters["fee_direction"]])
        statement_clauses = [
            f"s.statement_id IN ({statement_sql})", "s.statement_month = :month",
            "s.statement_status IN (2, 3, 4)",
        ]
        statement_line_id = filters.get("statement_line_id") if filters.get("statement_id") else None
        if statement_line_id:
            params["statement_line_id"] = statement_line_id
            statement_clauses.append("e.statement_line_id = :statement_line_id")
        if store_id := filters.get("store_id"):
            params["store_id"] = store_id
            statement_clauses.append("s.store_id = :store_id")
        if (scope_stores := filters.get("scope_store_ids")) is not None:
            if not scope_stores:
                return [], None
            store_sql, store_params = _in_clause_params("monthly_fee_store", tuple(scope_stores))
            params.update(store_params)
            statement_clauses.append(f"s.store_id IN ({store_sql})")

        # Use only the certified entries posted in this month. One result can
        # appear in an older original bill and in a later adjustment-only bill.
        source_sql = f"""
            (
                SELECT e.statement_id, e.original_fee_result_id,
                       COALESCE(MIN(CASE WHEN e.source_type = 1 THEN e.statement_entry_id END),
                                MIN(e.statement_entry_id)) AS entry_id,
                       SUM(CASE WHEN e.source_type = 1 THEN e.base_amount_cent ELSE 0 END) AS base_cent,
                       SUM(CASE WHEN e.source_type = 1 THEN e.fee_amount_cent ELSE 0 END) AS fee_cent,
                       SUM(CASE WHEN e.source_type = 2 THEN 1 ELSE 0 END) AS adjustment_count
                FROM settlement_statement_entry e
                JOIN settlement_statement s ON s.statement_id = e.statement_id
                WHERE {' AND '.join(statement_clauses)}
                  AND e.statement_posting_month = :month
                  AND e.fee_direction = :fee_direction
                GROUP BY e.statement_id, e.original_fee_result_id
            ) economic
            JOIN settlement_statement_entry entry ON entry.statement_entry_id = economic.entry_id
            JOIN settlement_statement s ON s.statement_id = economic.statement_id
            JOIN settlement_fee_result r ON r.fee_result_id = economic.original_fee_result_id
        """
        sku = "COALESCE(NULLIF(entry.sku_id_snapshot, ''), r.sku_id)"
        fee_rate = "COALESCE(entry.fee_rate_snapshot, r.fee_rate)"
        product_type = "entry.product_type"
        clauses = []
        requested_type = filters.get("product_type", "all")
        if requested_type != "all":
            params["product_type"] = requested_type
            clauses.append(f"{product_type} = :product_type")
        elif (visible_types := self._visible_product_types()) is not None:
            if not visible_types:
                return [], None
            type_sql, type_params = _in_clause_params("monthly_fee_visible_type", visible_types)
            params.update(type_params)
            clauses.append(f"{product_type} IN ({type_sql})")
        for name, column in (("sale_month", "entry.sale_time_snapshot"),
                             ("verify_month", "entry.verify_time_snapshot")):
            if value := filters.get(name):
                params[name] = value
                clauses.append(f"{self._month_expr(column)} = :{name}")
        if keyword := _to_str(filters.get("q")).strip():
            params["q"] = f"%{keyword.lower()}%"
            clauses.append(f"(LOWER(entry.order_id) LIKE :q OR LOWER(entry.coupon_id) LIKE :q "
                           "OR LOWER(r.sale_account_match_json ->> 'account_name') LIKE :q "
                           "OR LOWER(r.sale_account_match_json ->> 'douyin_id') LIKE :q "
                           f"OR LOWER({sku}) LIKE :q OR LOWER(COALESCE(entry.product_name_snapshot, '')) LIKE :q)")
        if data_status := filters.get("data_status"):
            clauses.append({
                "LOCKED": "s.statement_status = 4",
                "BLOCKED": "1 = 0",
                "ADJUSTED": "s.statement_status <> 4 AND economic.adjustment_count > 0",
                "VALID": "s.statement_status <> 4 AND economic.adjustment_count = 0",
            }.get(data_status, "1 = 0"))
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        select_mode = filters.get("_select_mode")
        if select_mode == "context":
            rows = self._execute(f"""
                SELECT DISTINCT {fee_rate} AS fee_rate, entry.rule_version, s.statement_status
                FROM {source_sql} {where_sql}
            """, params)
            statuses = {row["statement_status"] for row in rows}
            status = STATEMENT_STATUS_FROM_DB.get(statuses.pop()) if len(statuses) == 1 else None
            return rows, status
        if select_mode == "count":
            return self._execute(f"SELECT COUNT(*) AS total FROM {source_sql} {where_sql}", params), None
        pagination_sql = ""
        if filters.get("_limit") is not None:
            params["order_fee_limit"] = _to_int(filters["_limit"], 50)
            params["order_fee_offset"] = _to_int(filters.get("_offset"), 0)
            pagination_sql = "LIMIT :order_fee_limit OFFSET :order_fee_offset"
        line_scope_sql = "entry.statement_line_id" if statement_line_id else "NULL"
        return self._execute(f"""
            SELECT entry.statement_entry_id, entry.statement_id, entry.statement_line_id,
                   {line_scope_sql} AS certified_line_scope,
                   entry.statement_posting_month AS certified_posting_month,
                   s.statement_status AS certified_statement_status,
                   r.fee_result_id, entry.order_id, entry.coupon_id,
                   r.sale_account_match_json ->> 'account_name' AS seller_nickname,
                   r.sale_account_match_json ->> 'douyin_id' AS seller_douyin_id,
                   entry.order_status_snapshot AS order_status,
                   entry.coupon_status_snapshot AS coupon_status,
                   entry.fee_direction, entry.original_business_month, r.rule_match_date,
                   entry.sale_time_snapshot AS sale_time, entry.verify_time_snapshot AS verify_time,
                   entry.sale_store_id_snapshot AS sale_store_id, entry.sale_store_snapshot AS sale_store_name,
                   entry.verify_store_id_snapshot AS verify_store_id, entry.verify_store_snapshot AS verify_store_name,
                   {sku} AS sku_id, entry.sku_name_snapshot AS sku_name,
                   entry.product_name_snapshot AS product_name,
                   entry.product_scope, {product_type} AS product_type,
                   entry.product_type AS snapshot_product_type,
                   entry.sale_channel_snapshot AS sale_channel_normalized,
                   COALESCE(entry.received_amount_cent_snapshot, r.source_amount_cent) AS source_amount_cent,
                   r.refunded_amount_cent, economic.base_cent AS fee_base_cent,
                   {fee_rate} AS fee_rate, economic.fee_cent AS fee_amount_cent,
                   entry.rule_version, 1 AS result_status
            FROM {source_sql} {where_sql}
            ORDER BY entry.sale_time_snapshot DESC, entry.order_id, entry.coupon_id, r.fee_result_id, entry.statement_id
            {pagination_sql}
        """, params), None

    @staticmethod
    def _order_fee_row_key(row: dict[str, Any]) -> tuple[str | None, str]:
        return row.get("statement_id"), _to_str(row.get("fee_result_id"))

    def _order_fee_adjustments_by_result(
        self, rows: list[dict[str, Any]]
    ) -> dict[tuple[str | None, str], list[dict[str, Any]]]:
        if rows and rows[0].get("certified_posting_month"):
            return self._certified_order_fee_adjustments(rows)
        fee_result_ids = sorted(
            {
                _to_str(row.get("fee_result_id"))
                for row in rows
                if row.get("fee_result_id")
            }
        )
        grouped: dict[tuple[str | None, str], list[dict[str, Any]]] = {}
        if not fee_result_ids:
            return grouped
        statement_id = rows[0].get("statement_id")
        statement_line_id = rows[0].get("statement_line_id")
        for chunk_index in range(0, len(fee_result_ids), 500):
            chunk = tuple(fee_result_ids[chunk_index : chunk_index + 500])
            placeholders, params = _in_clause_params(
                f"order_fee_adjustment_{chunk_index}", chunk
            )
            if statement_id:
                params.update(
                    {
                        "statement_id": statement_id,
                        "statement_line_id": statement_line_id,
                    }
                )
                adjustment_rows = self._execute(
                    f"""
                    SELECT a.original_fee_result_id, a.adjustment_id,
                           a.adjustment_posting_month, a.adjustment_type,
                           a.adjustment_base_cent, a.adjustment_fee_cent,
                           a.rule_version, a.adjustment_reason, a.occurred_at
                    FROM settlement_fee_adjustment a
                    JOIN settlement_statement_entry e
                      ON e.source_type = 2
                     AND e.source_record_id = a.adjustment_id
                     AND e.original_fee_result_id = a.original_fee_result_id
                    WHERE a.original_fee_result_id IN ({placeholders})
                      AND e.statement_id = :statement_id
                      AND e.statement_line_id = :statement_line_id
                    ORDER BY a.original_fee_result_id, a.occurred_at, a.adjustment_id
                    """,
                    params,
                )
            else:
                adjustment_rows = self._execute(
                    f"""
                    SELECT original_fee_result_id, adjustment_id,
                           adjustment_posting_month, adjustment_type,
                           adjustment_base_cent, adjustment_fee_cent, rule_version,
                           adjustment_reason, occurred_at
                    FROM settlement_fee_adjustment
                    WHERE original_fee_result_id IN ({placeholders})
                    ORDER BY original_fee_result_id, occurred_at, adjustment_id
                    """,
                    params,
                )
            for adjustment in adjustment_rows:
                grouped.setdefault(
                    (statement_id, _to_str(adjustment.get("original_fee_result_id"))), []
                ).append(adjustment)
        return grouped

    def _certified_order_fee_adjustments(
        self, rows: list[dict[str, Any]],
    ) -> dict[tuple[str | None, str], list[dict[str, Any]]]:
        grouped = {self._order_fee_row_key(row): [] for row in rows}
        for start in range(0, len(rows), 500):
            chunk = rows[start : start + 500]
            bill_sql, params = _in_clause_params("certified_fee_bill", tuple(sorted({row["statement_id"] for row in chunk})))
            result_sql, result_params = _in_clause_params("certified_fee_result", tuple(sorted({row["fee_result_id"] for row in chunk})))
            params.update(result_params, posting_month=chunk[0]["certified_posting_month"])
            line_sql = ""
            if line_scope := chunk[0]["certified_line_scope"]:
                params["certified_line_scope"] = line_scope
                line_sql = "AND e.statement_line_id = :certified_line_scope"
            adjustments = self._execute(f"""
                SELECT e.statement_id, e.original_fee_result_id, e.source_record_id AS adjustment_id,
                       e.statement_posting_month AS adjustment_posting_month,
                       COALESCE(e.adjustment_type_snapshot, a.adjustment_type) AS adjustment_type,
                       e.base_amount_cent AS adjustment_base_cent, e.fee_amount_cent AS adjustment_fee_cent,
                       e.rule_version, a.adjustment_reason,
                       COALESCE(e.refund_at_snapshot, a.occurred_at) AS occurred_at
                FROM settlement_statement_entry e
                LEFT JOIN settlement_fee_adjustment a ON a.adjustment_id = e.source_record_id
                WHERE e.source_type = 2 AND e.statement_posting_month = :posting_month
                  AND e.statement_id IN ({bill_sql}) AND e.original_fee_result_id IN ({result_sql})
                  {line_sql}
                ORDER BY e.statement_id, e.original_fee_result_id, occurred_at, e.source_record_id
            """, params)
            chunk_keys = {self._order_fee_row_key(row) for row in chunk}
            for adjustment in adjustments:
                key = (adjustment["statement_id"], adjustment["original_fee_result_id"])
                if key in chunk_keys:
                    grouped[key].append(adjustment)
        return grouped

    def _clean_order_fee_row(
        self,
        row: dict[str, Any],
        statement_status: str | None,
        adjustment_rows: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        if row.get("certified_posting_month"):
            statement_status = STATEMENT_STATUS_FROM_DB.get(_to_int(row.get("certified_statement_status")))
        if adjustment_rows is None and row.get("statement_id"):
            adjustment_rows = self._execute(
                """
                SELECT a.adjustment_id, a.adjustment_posting_month, a.adjustment_type,
                       a.adjustment_base_cent, a.adjustment_fee_cent, a.rule_version,
                       a.adjustment_reason, a.occurred_at
                FROM settlement_fee_adjustment a
                JOIN settlement_statement_entry e
                  ON e.source_type = 2
                 AND e.source_record_id = a.adjustment_id
                 AND e.original_fee_result_id = a.original_fee_result_id
                WHERE a.original_fee_result_id = :fee_result_id
                  AND e.statement_id = :statement_id
                  AND e.statement_line_id = :statement_line_id
                ORDER BY a.occurred_at, a.adjustment_id
                """,
                {
                    "fee_result_id": row.get("fee_result_id"),
                    "statement_id": row.get("statement_id"),
                    "statement_line_id": row.get("statement_line_id"),
                },
            )
        elif adjustment_rows is None:
            adjustment_rows = self._execute(
                """
                SELECT adjustment_id, adjustment_posting_month, adjustment_type,
                       adjustment_base_cent, adjustment_fee_cent, rule_version,
                       adjustment_reason, occurred_at
                FROM settlement_fee_adjustment
                WHERE original_fee_result_id = :fee_result_id
                ORDER BY occurred_at, adjustment_id
                """,
                {"fee_result_id": row.get("fee_result_id")},
            )
        adjustments = [
            {
                "adjustment_id": _to_str(item.get("adjustment_id")),
                "adjustment_posting_month": _to_str(
                    item.get("adjustment_posting_month")
                ),
                "adjustment_type": ADJUSTMENT_TYPE_FROM_DB.get(
                    _to_int(item.get("adjustment_type")), "MANUAL_CORRECTION"
                ),
                "adjustment_base_cent": _to_int(item.get("adjustment_base_cent")),
                "adjustment_fee_cent": _to_int(item.get("adjustment_fee_cent")),
                "rule_version": _to_str(item.get("rule_version")),
                "adjustment_reason": _to_str(item.get("adjustment_reason")),
                "occurred_at": item.get("occurred_at"),
            }
            for item in adjustment_rows
        ]
        adjustment_base_cent = sum(
            item["adjustment_base_cent"] for item in adjustments
        )
        adjustment_fee_cent = sum(
            item["adjustment_fee_cent"] for item in adjustments
        )
        sale_time = row.get("sale_time")
        verify_time = row.get("verify_time")
        original_base_cent = _to_int(row.get("fee_base_cent"))
        original_fee_cent = _to_int(row.get("fee_amount_cent"))
        return {
            "fee_result_id": _to_str(row.get("fee_result_id")),
            "statement_entry_id": row.get("statement_entry_id"),
            "order_id": _to_str(row.get("order_id")),
            "coupon_id": _to_str(row.get("coupon_id")),
            "seller_nickname": row.get("seller_nickname"),
            "seller_douyin_id": row.get("seller_douyin_id"),
            "order_status": row.get("order_status"),
            "coupon_status": row.get("coupon_status"),
            "fee_direction": FEE_DIRECTION_FROM_DB.get(
                _to_int(row.get("fee_direction")), "PROMOTION"
            ),
            "original_business_month": _to_str(
                row.get("original_business_month")
            ),
            "sale_month": self._business_month(sale_time),
            "verify_month": self._business_month(verify_time),
            "rule_match_date": row.get("rule_match_date"),
            "sale_time": sale_time,
            "verify_time": verify_time,
            "sale_store_id": row.get("sale_store_id"),
            "sale_store_name": row.get("sale_store_name"),
            "verify_store_id": row.get("verify_store_id"),
            "verify_store_name": row.get("verify_store_name"),
            "sku_id": _to_str(row.get("sku_id")),
            "sku_name": row.get("sku_name"),
            "product_name": row.get("product_name"),
            "product_scope": _to_str(row.get("product_scope")),
            "product_type": _to_str(row.get("product_type")),
            "snapshot_product_type": _to_str(row.get("snapshot_product_type", row.get("product_type"))),
            "sale_channel": _to_str(row.get("sale_channel_normalized"), "UNKNOWN"),
            "source_amount_cent": _to_int(row.get("source_amount_cent")),
            "refunded_amount_cent": _to_int(row.get("refunded_amount_cent")),
            "original_base_cent": original_base_cent,
            "fee_rate": self._format_rate(row.get("fee_rate")),
            "original_fee_cent": original_fee_cent,
            "adjustment_base_cent": adjustment_base_cent,
            "adjustment_fee_cent": adjustment_fee_cent,
            "adjusted_net_base_cent": original_base_cent + adjustment_base_cent,
            "adjusted_net_fee_cent": original_fee_cent + adjustment_fee_cent,
            "rule_version": _to_str(row.get("rule_version")),
            "result_status": RESULT_STATUS_FROM_DB.get(
                _to_int(row.get("result_status")), "DATA_QUALITY_BLOCKED"
            ),
            "statement_id": row.get("statement_id"),
            "statement_line_id": row.get("statement_line_id"),
            "statement_status": statement_status,
            "adjustments": adjustments,
        }

    def order_fee_details_export_csv(self, filters: dict[str, Any]) -> str:
        data = self.order_fee_details({**filters, "export": True})
        if not data["list"]:
            return ""
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        writer.writerow(
            [
                "订单ID", "券ID", "费用方向", "原始发生月份", "销售月份", "核销月份",
                "调整入账月份", "规则匹配日", "销售门店", "核销门店", "SKU ID",
                "产品范围", "商品类型", "原始基数", "调整基数", "净基数", "费率",
                "原始费用", "调整费用", "调整后净额", "规则版本", "账单状态",
            ]
        )
        for row in data["list"]:
            writer.writerow(
                [
                    row["order_id"], row["coupon_id"], row["fee_direction"],
                    row["original_business_month"], row["sale_month"], row["verify_month"],
                    ";".join(
                        sorted(
                            {
                                item["adjustment_posting_month"]
                                for item in row["adjustments"]
                            }
                        )
                    ),
                    row["rule_match_date"], row["sale_store_name"] or row["sale_store_id"],
                    row["verify_store_name"] or row["verify_store_id"], row["sku_id"],
                    row["product_scope"], row["product_type"], row["original_base_cent"],
                    row["adjustment_base_cent"], row["adjusted_net_base_cent"], row["fee_rate"],
                    row["original_fee_cent"], row["adjustment_fee_cent"],
                    row["adjusted_net_fee_cent"], row["rule_version"],
                    row["statement_status"] or "PREVIEW",
                ]
            )
        return output.getvalue()

    @staticmethod
    def _format_rate(value: Any) -> str:
        try:
            return f"{Decimal(str(value)):.6f}"
        except (ValueError, TypeError, ArithmeticError):
            return "0.000000"

    @staticmethod
    def _business_month(value: Any) -> str | None:
        if value is None:
            return None
        if isinstance(value, datetime):
            if value.tzinfo is not None:
                value = value.astimezone(SHANGHAI_TZ)
            return value.strftime("%Y-%m")
        text_value = _to_str(value)
        return text_value[:7] if len(text_value) >= 7 else None

    @staticmethod
    def _order_fee_data_status(row: dict[str, Any]) -> str:
        if row.get("statement_status") == "LOCKED":
            return "LOCKED"
        if row.get("result_status") == "DATA_QUALITY_BLOCKED":
            return "BLOCKED"
        if row.get("adjustments"):
            return "ADJUSTED"
        return "VALID"

    def store_ranking(
        self, *, month: str, product_type: str, limit: int, product_scope: str = "all"
    ) -> list[dict[str, Any]]:
        if self._pinned_aggregate_generation() is not None:
            return self._store_ranking_pinned(
                month=month,
                product_type=product_type,
                limit=limit,
                product_scope=product_scope,
            )
        params: dict[str, Any] = {"month": month, "limit": limit}
        product_sql = self._product_filter_condition(
            "product_type",
            params,
            product_scope=product_scope,
            product_type=product_type,
            prefix="ranking_product",
        )
        if product_sql:
            rows = self._execute(
                f"""
                SELECT store_id,
                       COALESCE(MAX(NULLIF(store_name, '')), store_id) AS store_name,
                       COALESCE(SUM(sales_order_count), 0) AS sales_order_count,
                       COALESCE(SUM(self_sold_self_verified_count), 0)
                           AS self_sold_self_verified_count,
                       COALESCE(SUM(self_sold_other_verified_count), 0)
                           AS self_sold_other_verified_count,
                       COALESCE(SUM(other_sold_self_verified_count), 0)
                           AS other_sold_self_verified_count,
                       COALESCE(SUM(self_verify_income_cent), 0) AS self_verify_income_cent,
                       COALESCE(SUM(effective_commission_income_cent), 0)
                           AS effective_commission_income_cent
                FROM agg_store_ranking
                WHERE month = :month AND {product_sql}
                GROUP BY store_id
                ORDER BY sales_order_count DESC,
                         effective_commission_income_cent DESC,
                         store_id
                LIMIT :limit
                """,
                params,
            )
            return [self._clean_ranking_row(index + 1, row) for index, row in enumerate(rows)]

        rows = self._execute(
            """
            SELECT store_id, store_name, sales_order_count,
                   self_sold_self_verified_count,
                   self_sold_other_verified_count,
                   other_sold_self_verified_count,
                   self_verify_income_cent,
                   effective_commission_income_cent
            FROM agg_store_ranking
            WHERE month = :month AND product_type = :product_type
            ORDER BY sales_order_count DESC,
                     effective_commission_income_cent DESC,
                     store_id
            LIMIT :limit
            """,
            {"month": month, "product_type": "all", "limit": limit},
        )
        return [self._clean_ranking_row(index + 1, row) for index, row in enumerate(rows)]

    def store_ranking_totals(
        self, *, month: str, product_type: str, product_scope: str = "all"
    ) -> dict[str, Any]:
        if self._pinned_aggregate_generation() is not None:
            return self._store_ranking_totals_pinned(
                month=month,
                product_type=product_type,
                product_scope=product_scope,
            )
        params: dict[str, Any] = {"month": month}
        product_sql = self._product_filter_condition(
            "product_type",
            params,
            product_scope=product_scope,
            product_type=product_type,
            prefix="ranking_total_product",
        )
        if not product_sql:
            product_sql = "product_type = :product_type"
            params["product_type"] = "all"

        rows = self._execute(
            f"""
            SELECT COALESCE(SUM(sales_order_count), 0) AS sales_order_count,
                   COALESCE(SUM(self_verify_income_cent), 0) AS self_verify_income_cent,
                   COALESCE(SUM(effective_commission_income_cent), 0)
                       AS effective_commission_income_cent
            FROM agg_store_ranking
            WHERE month = :month AND {product_sql}
            """,
            params,
        )
        row = rows[0] if rows else {}
        return {
            "sales_order_count": _to_int(row.get("sales_order_count")),
            "self_verify_income_cent": _to_int(row.get("self_verify_income_cent")),
            "effective_commission_income_cent": _to_int(
                row.get("effective_commission_income_cent")
            ),
        }

    def get_store(self, store_id: str) -> dict[str, Any]:
        rows = self._execute(
            """
            SELECT store_id, store_name
            FROM dim_stores
            WHERE store_id = :store_id
            LIMIT 1
            """,
            {"store_id": store_id},
        )
        if rows:
            return {
                "store_id": _to_str(rows[0].get("store_id")),
                "store_name": _to_str(rows[0].get("store_name")),
            }
        return {"store_id": store_id, "store_name": store_id}

    def store_exists(self, store_id: str) -> bool:
        return bool(
            self._execute(
                "SELECT 1 FROM dim_stores WHERE store_id = :store_id LIMIT 1",
                {"store_id": store_id},
            )
        )

    def monthly_settlement_context_exists(self, store_id: str, month: str) -> bool:
        if self._pinned_aggregate_generation() is not None:
            source_table, source_where, source_params = self._monthly_source_spec(month=month)
            monthly_rows = (
                []
                if source_table is None
                else self._execute_lineage(
                    f"""
                    SELECT 1
                    FROM {source_table}
                    WHERE {source_where}
                      AND source.store_id = :context_store_id
                    LIMIT 1
                    """,
                    {**source_params, "context_store_id": store_id},
                )
            )
            return bool(
                monthly_rows
            ) or bool(
                self._execute_lineage(
                    """
                    SELECT 1
                    FROM settlement_statement
                    WHERE store_id = :store_id AND statement_month = :month
                    LIMIT 1
                    """,
                    {"store_id": store_id, "month": month},
                )
            )
        return bool(
            self._execute(
                """
                SELECT 1
                FROM agg_store_monthly_settlement
                WHERE store_id = :store_id AND month = :month
                UNION ALL
                SELECT 1
                FROM settlement_statement
                WHERE store_id = :store_id AND statement_month = :month
                LIMIT 1
                """,
                {"store_id": store_id, "month": month},
            )
        )

    def monthly_settlement(
        self,
        *,
        store_id: str,
        month: str,
        product_type: str,
        product_scope: str = "all",
    ) -> dict[str, Any]:
        if self._pinned_aggregate_generation() is not None:
            return self._monthly_settlement_pinned(
                store_id=store_id,
                month=month,
                product_type=product_type,
                product_scope=product_scope,
            )
        requested_product_type = _normalize_product_type_value(product_type)
        requested_product_scope = _normalize_product_scope_value(product_scope)
        summary_params: dict[str, Any] = {"store_id": store_id, "month": month}
        summary_product_sql = self._product_filter_condition(
            "product_type",
            summary_params,
            product_scope=requested_product_scope,
            product_type=requested_product_type,
            prefix="monthly_product",
        )
        if not summary_product_sql:
            summary_product_sql = "product_type = :product_type"
            summary_params["product_type"] = "all"

        summary = self._execute(
            f"""
            SELECT COALESCE(SUM(estimated_receivable_commission_cent), 0)
                       AS estimated_receivable_commission_cent,
                   COALESCE(SUM(commissionable_total_cent), 0)
                       AS commissionable_total_cent,
                   COALESCE(SUM(estimated_payable_commission_cent), 0)
                       AS estimated_payable_commission_cent
            FROM agg_store_monthly_settlement
            WHERE store_id = :store_id
              AND month = :month
              AND {summary_product_sql}
            """,
            summary_params,
        )
        metrics = (
            self._clean_metrics(summary[0])
            if summary
            else {
                "estimated_receivable_commission_cent": 0,
                "commissionable_total_cent": 0,
                "estimated_payable_commission_cent": 0,
            }
        )

        return {
            "store": self.get_store(store_id),
            "month": month,
            "product_scope": requested_product_scope,
            "product_type": requested_product_type,
            "metrics": metrics,
            "tables": {
                "receivable_commissions": self._receivable_rows(
                    store_id, month, requested_product_type, requested_product_scope
                ),
                "payable_commissions": self._payable_rows(
                    store_id, month, requested_product_type, requested_product_scope
                ),
                "non_commission_orders": self._non_commission_rows(
                    store_id, month, requested_product_type, requested_product_scope
                ),
            },
        }

    def order_details(self, filters: dict[str, Any]) -> dict[str, Any]:
        page = _to_int(filters.get("page"), 1)
        page_size = _to_int(filters.get("page_size"), 50)
        where_sql, params = self._detail_where(filters)
        total_rows = self._execute(
            f"SELECT COUNT(*) AS total FROM settlement_order_details {where_sql}",
            params,
        )
        total = _to_int(total_rows[0].get("total"), 0) if total_rows else 0
        offset = (page - 1) * page_size
        rows = self._execute(
            f"""
            SELECT settlement_order_details.order_id,
                   settlement_order_details.coupon_id,
                   COALESCE(
                       (
                           SELECT NULLIF(product_name, '')
                           FROM dim_sku_product_rules
                           WHERE sku_id = settlement_order_details.sku_id
                       ),
                       (
                           SELECT NULLIF(product_name, '')
                           FROM raw_douyin_orders
                           WHERE order_id = settlement_order_details.order_id
                       ),
                       (
                           SELECT NULLIF(product_name, '')
                           FROM raw_douyin_verify_records
                           WHERE verify_id = settlement_order_details.verify_id
                       ),
                       ''
                   ) AS product_name,
                   settlement_order_details.sku_id, owner_account_id,
                   owner_account_name,
                   {self._commission_product_type_sql("settlement_order_details.sku_id", "settlement_order_details.product_type")} AS product_type, sale_store_id,
                   sale_store_name, sale_store.certified_subject_name AS sale_store_subject_name,
                   sale_time, is_verified, verify_store_id,
                   verify_store_name, verify_store.certified_subject_name AS verify_store_subject_name,
                   verify_time, relation_type,
                   is_commissionable, is_refund_excluded, paid_amount_cent, commission_rate,
                   receivable_commission_cent, payable_commission_cent
            FROM settlement_order_details
            LEFT JOIN dim_stores sale_store ON sale_store.store_id = settlement_order_details.sale_store_id
            LEFT JOIN dim_stores verify_store ON verify_store.store_id = settlement_order_details.verify_store_id
            {where_sql}
            ORDER BY sale_time DESC, order_id, coupon_id
            LIMIT :limit OFFSET :offset
            """,
            {**params, "limit": page_size, "offset": offset},
        )
        return {
            "rows": [self._clean_order_row(row) for row in rows],
            "pagination": {
                "page": page,
                "page_size": page_size,
                "total": total,
                "total_pages": _total_pages(total, page_size),
            },
        }

    def sales_dashboard(
        self,
        *,
        store_id: str | None,
        month: str,
        product_type: str,
        product_scope: str = "all",
        trend_months: Iterable[str] = (),
    ) -> dict[str, Any]:
        scoped_store_id = _to_str(store_id).strip() or None
        requested_product_type = _normalize_product_type_value(product_type)
        requested_product_scope = _normalize_product_scope_value(product_scope)
        period = _to_str(month, ALL_MONTHS).strip() or ALL_MONTHS
        rows = self._sales_dashboard_source_rows(
            store_id=scoped_store_id,
            month=period,
            product_type=requested_product_type,
            product_scope=requested_product_scope,
        )
        cleaned_rows = [self._clean_sales_dashboard_row(row) for row in rows]
        ordered_trend_months = [
            value
            for value in dict.fromkeys(
                _to_str(value).strip()
                for value in trend_months
                if _to_str(value).strip() and _to_str(value).strip() != ALL_MONTHS
            )
        ]
        if period != ALL_MONTHS and period not in ordered_trend_months:
            ordered_trend_months.insert(0, period)
        if not ordered_trend_months:
            ordered_trend_months = self._sales_trend_months(
                cleaned_rows,
                store_id=scoped_store_id,
                product_type=requested_product_type,
            )

        return {
            "store": self.get_store(scoped_store_id) if scoped_store_id else ALL_STORES_OPTION,
            "month": period,
            "product_scope": requested_product_scope,
            "product_type": requested_product_type,
            "metrics": self._sales_dashboard_metrics(
                cleaned_rows,
                store_id=scoped_store_id,
                month=period,
                product_type=requested_product_type,
            ),
            "product_rows": self._sales_product_rows(
                cleaned_rows,
                store_id=scoped_store_id,
                month=period,
                product_type=requested_product_type,
            ),
            "trend_rows": self._sales_trend_rows(
                cleaned_rows,
                store_id=scoped_store_id,
                product_type=requested_product_type,
                months=ordered_trend_months,
            ),
            "cycle_rows": self._sales_cycle_rows(
                cleaned_rows,
                store_id=scoped_store_id,
                month=period,
                product_type=requested_product_type,
            ),
            "source_row_count": len(cleaned_rows),
        }

    def _sales_dashboard_source_rows(
        self,
        *,
        store_id: str | None,
        month: str,
        product_type: str,
        product_scope: str = "all",
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {}
        clauses = [
            "COALESCE(settlement_order_details.is_refund_excluded, false) = false",
        ]
        if store_id is not None:
            params["store_id"] = store_id
            clauses.append(
                "(settlement_order_details.sale_store_id = :store_id OR settlement_order_details.verify_store_id = :store_id)"
            )

        scope_product_types = self._product_types_for_scope(product_scope)
        if product_type != "all":
            if scope_product_types is not None and product_type not in set(scope_product_types):
                clauses.append("1 = 0")
            elif not self._is_product_type_visible(product_type):
                clauses.append("1 = 0")
            else:
                clauses.append("settlement_order_details.product_type = :product_type")
                params["product_type"] = product_type
        else:
            visible_product_types = self._visible_product_types()
            product_filter_values: tuple[str, ...] | None = None
            if scope_product_types is not None:
                if visible_product_types is not None:
                    visible_set = set(visible_product_types)
                    product_filter_values = tuple(
                        product_type
                        for product_type in scope_product_types
                        if product_type in visible_set
                    )
                else:
                    product_filter_values = scope_product_types
            elif visible_product_types is not None:
                product_filter_values = visible_product_types

            if product_filter_values is not None:
                placeholders, product_params = _in_clause_params(
                    "sales_visible_product", product_filter_values
                )
                if placeholders:
                    clauses.append(
                        f"settlement_order_details.product_type IN ({placeholders})"
                    )
                    params.update(product_params)
                else:
                    clauses.append("1 = 0")

        if month and month != ALL_MONTHS:
            sale_month_expr = self._month_expr("settlement_order_details.sale_time")
            verify_month_expr = self._month_expr("settlement_order_details.verify_time")
            if store_id is not None:
                clauses.append(
                    f"""
                    (
                        (settlement_order_details.sale_store_id = :store_id
                         AND settlement_order_details.sale_time IS NOT NULL
                         AND {sale_month_expr} = :sales_dashboard_month)
                        OR
                        (settlement_order_details.verify_store_id = :store_id
                         AND settlement_order_details.verify_time IS NOT NULL
                         AND {verify_month_expr} = :sales_dashboard_month)
                    )
                    """
                )
            else:
                clauses.append(
                    f"""
                    (
                        (settlement_order_details.sale_time IS NOT NULL
                         AND {sale_month_expr} = :sales_dashboard_month)
                        OR
                        (settlement_order_details.verify_time IS NOT NULL
                         AND {verify_month_expr} = :sales_dashboard_month)
                    )
                    """
                )
            params["sales_dashboard_month"] = month

        where_sql = "WHERE " + " AND ".join(f"({clause})" for clause in clauses)
        return self._execute(
            f"""
            SELECT order_id,
                   coupon_id,
                   product_type,
                   sale_store_id,
                   sale_time,
                   is_verified,
                   verify_store_id,
                   verify_time,
                   paid_amount_cent
            FROM settlement_order_details
            {where_sql}
            ORDER BY sale_time, order_id, coupon_id
            """,
            params,
        )

    def _clean_sales_dashboard_row(self, row: dict[str, Any]) -> dict[str, Any]:
        return {
            "order_id": _to_str(row.get("order_id")),
            "coupon_id": _to_str(row.get("coupon_id")),
            "product_type": _to_str(row.get("product_type")),
            "sale_store_id": _to_str(row.get("sale_store_id")),
            "sale_time": row.get("sale_time"),
            "is_verified": _to_bool(row.get("is_verified")),
            "verify_store_id": _to_str(row.get("verify_store_id")),
            "verify_time": row.get("verify_time"),
            "paid_amount_cent": _to_int(row.get("paid_amount_cent")),
        }

    def _sales_dashboard_metrics(
        self,
        rows: list[dict[str, Any]],
        *,
        store_id: str | None,
        month: str,
        product_type: str,
    ) -> dict[str, Any]:
        sales_orders: set[str] = set()
        self_verify_orders: set[str] = set()
        verify_orders: set[str] = set()
        amount_rows: set[str] = set()
        cycle_days_by_order: dict[str, float] = {}
        actual_verify_amount_cent = 0

        for row in rows:
            if not self._sales_row_matches_product(row, product_type):
                continue
            order_id = _order_identity(row)
            if (
                _sales_store_matches(row["sale_store_id"], store_id)
                and _matches_dashboard_month(row["sale_time"], month)
            ):
                sales_orders.add(order_id)
                if _is_self_verified_for_store(row, store_id):
                    self_verify_orders.add(order_id)

            if (
                row["is_verified"]
                and _sales_store_matches(row["verify_store_id"], store_id)
                and _matches_dashboard_month(row["verify_time"], month)
            ):
                verify_orders.add(order_id)
                amount_key = _to_str(row.get("coupon_id")) or f"{order_id}:{row.get('verify_time')}"
                if amount_key not in amount_rows:
                    amount_rows.add(amount_key)
                    actual_verify_amount_cent += row["paid_amount_cent"]

                cycle_days = _cycle_days(row)
                if cycle_days is not None:
                    existing = cycle_days_by_order.get(order_id)
                    if existing is None or cycle_days < existing:
                        cycle_days_by_order[order_id] = cycle_days

        cycle_values = list(cycle_days_by_order.values())
        return {
            "total_sales_order_count": len(sales_orders),
            "self_verify_order_count": len(self_verify_orders),
            "self_verify_rate": _ratio(len(self_verify_orders), len(sales_orders)),
            "total_verify_order_count": len(verify_orders),
            "actual_verify_amount_cent": actual_verify_amount_cent,
            "avg_verify_cycle_days": (
                _round_metric(sum(cycle_values) / len(cycle_values))
                if cycle_values
                else None
            ),
        }

    def _sales_product_rows(
        self,
        rows: list[dict[str, Any]],
        *,
        store_id: str | None,
        month: str,
        product_type: str,
    ) -> list[dict[str, Any]]:
        product_types: set[str] = set()
        for row in rows:
            if not self._sales_row_matches_product(row, product_type):
                continue
            in_sale_period = _sales_store_matches(
                row["sale_store_id"], store_id
            ) and _matches_dashboard_month(row["sale_time"], month)
            in_verify_period = (
                row["is_verified"]
                and _sales_store_matches(row["verify_store_id"], store_id)
                and _matches_dashboard_month(row["verify_time"], month)
            )
            if in_sale_period or in_verify_period:
                product_types.add(row["product_type"])

        return [
            {
                "product_type": item,
                **self._sales_dashboard_metrics(
                    rows, store_id=store_id, month=month, product_type=item
                ),
            }
            for item in sorted(product_types)
        ]

    def _sales_trend_rows(
        self,
        rows: list[dict[str, Any]],
        *,
        store_id: str | None,
        product_type: str,
        months: list[str],
    ) -> list[dict[str, Any]]:
        trend_rows: list[dict[str, Any]] = []
        for month in months:
            orders: set[str] = set()
            verified_orders: set[str] = set()
            for row in rows:
                if (
                    not self._sales_row_matches_product(row, product_type)
                    or _month_from_datetime(row["sale_time"]) != month
                ):
                    continue
                order_id = _order_identity(row)
                if _sales_store_matches(row["sale_store_id"], store_id):
                    orders.add(order_id)
                if row["is_verified"] and _sales_store_matches(
                    row["verify_store_id"], store_id
                ):
                    verified_orders.add(order_id)
            trend_rows.append(
                {
                    "month": month,
                    "order_count": len(orders),
                    "verify_order_count": len(verified_orders),
                }
            )
        return trend_rows

    def _sales_cycle_rows(
        self,
        rows: list[dict[str, Any]],
        *,
        store_id: str | None,
        month: str,
        product_type: str,
    ) -> list[dict[str, Any]]:
        best_by_order: dict[tuple[str, str], dict[str, Any]] = {}
        for row in rows:
            if (
                not self._sales_row_matches_product(row, product_type)
                or not row["is_verified"]
                or not _sales_store_matches(row["verify_store_id"], store_id)
                or not _matches_dashboard_month(row["verify_time"], month)
            ):
                continue
            cycle_days = _cycle_days(row)
            if cycle_days is None:
                continue
            product = row["product_type"] or "未映射"
            order_id = _order_identity(row)
            point = {
                "order_id": order_id,
                "cycle_days": _round_metric(cycle_days),
                "sale_time": row["sale_time"],
                "verify_time": row["verify_time"],
            }
            key = (product, order_id)
            existing = best_by_order.get(key)
            if existing is None or point["cycle_days"] < existing["cycle_days"]:
                best_by_order[key] = point

        by_product: dict[str, list[dict[str, Any]]] = {}
        for (product, _order_id), point in best_by_order.items():
            by_product.setdefault(product, []).append(point)

        cycle_rows: list[dict[str, Any]] = []
        for product, points in by_product.items():
            sorted_points = sorted(points, key=lambda item: (item["cycle_days"], item["order_id"]))
            values = [point["cycle_days"] for point in sorted_points]
            cycle_rows.append(
                {
                    "product_type": product,
                    "count": len(values),
                    "min_days": _round_metric(values[0]),
                    "q1_days": _round_metric(_percentile(values, 0.25) or values[0]),
                    "median_days": _round_metric(_percentile(values, 0.5) or values[0]),
                    "q3_days": _round_metric(_percentile(values, 0.75) or values[0]),
                    "max_days": _round_metric(values[-1]),
                    "avg_days": _round_metric(sum(values) / len(values)),
                    "sample_points": _sample_sales_cycle_points(sorted_points),
                }
            )

        return sorted(cycle_rows, key=lambda item: (-item["count"], item["product_type"]))

    def _sales_trend_months(
        self, rows: list[dict[str, Any]], *, store_id: str | None, product_type: str
    ) -> list[str]:
        months: set[str] = set()
        for row in rows:
            if not self._sales_row_matches_product(row, product_type):
                continue
            if _sales_store_matches(
                row["sale_store_id"], store_id
            ) or _sales_store_matches(row["verify_store_id"], store_id):
                month = _month_from_datetime(row["sale_time"])
                if month:
                    months.add(month)
        return sorted(months)

    def _sales_row_matches_product(self, row: dict[str, Any], product_type: str) -> bool:
        return product_type == "all" or row["product_type"] == product_type

    def _clue_product_type_sql(self) -> str:
        # Shared with publication builds; live reads never update source facts.
        from apps.api.dy_api.dashboard_publications.clues import current_product_type_sql

        return current_product_type_sql()

    def label_resolved_clue_stores(self, stores: list[dict[str, Any]]) -> None:
        """Label only the account/POI matches already authorized by the resolver."""
        if not stores:
            return
        display_params: dict[str, Any] = {}
        cte = _clue_store_names_cte(self.session, display_params)
        for offset in range(0, len(stores), 400):
            batch = {s["store_id"]: s for s in stores[offset:offset + 400]}
            placeholders, params = _in_clause_params("resolved_store", list(batch))
            for row in self._execute(
                f"""{cte} SELECT store_id, display_name FROM clue_store_display_names
                    WHERE store_id IN ({placeholders}) AND display_name IS NOT NULL""",
                {**params, **display_params},
            ):
                batch[row["store_id"]]["store_name"] = row["display_name"]

    def clue_store_options(
        self,
        scope_store_ids: tuple[str, ...] | None = None,
        *,
        q: str | None = None,
        province: str | None = None,
        city: str | None = None,
        selected_store_id: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, str]]:
        round_scope_sql, round_scope_params = self._store_scope_clause(
            "r.assigned_store_id", scope_store_ids
        )
        visibility_params: dict[str, Any] = {}
        visibility_sql = self._visible_product_type_clause(
            self._clue_product_type_sql(),
            visibility_params,
            prefix="clue_store_option_product",
        )
        base_params = {
            **round_scope_params,
            **visibility_params,
            "clue_min_assigned_at": self._clue_query_datetime(CLUE_VISIBLE_ASSIGNED_AT),
        }
        base_clauses = [
            "r.execution_mode = 'formal'",
            "r.assigned_at >= :clue_min_assigned_at",
            "r.assigned_store_id IS NOT NULL",
            "r.assigned_store_id != ''",
        ]
        if round_scope_sql:
            base_clauses.append(round_scope_sql.strip().removeprefix("AND "))
        if visibility_sql:
            base_clauses.append(visibility_sql.strip().removeprefix("AND "))

        display_names = _clue_store_names_cte(self.session, base_params)

        def query_rows(
            clauses: list[str], params: dict[str, Any], row_limit: int
        ) -> list[dict[str, Any]]:
            return self._execute(
                f"""
                {display_names}
                SELECT r.assigned_store_id AS store_id,
                       MAX({CLUE_ROUND_STORE_NAME_SQL}) AS store_name
                FROM clue_assignment_rounds r
                JOIN clue_center_orders c ON c.order_id = r.order_id
                LEFT JOIN clue_store_display_names round_store
                  ON round_store.store_id = r.assigned_store_id
                WHERE {' AND '.join(f'({clause})' for clause in clauses)}
                GROUP BY r.assigned_store_id
                ORDER BY store_name, store_id
                LIMIT :limit
                """,
                {**params, "limit": row_limit},
            )

        selected_rows: list[dict[str, Any]] = []
        selected = _to_str(selected_store_id).strip()
        if selected:
            selected_rows = query_rows(
                [*base_clauses, "r.assigned_store_id = :selected_store_id"],
                {**base_params, "selected_store_id": selected},
                1,
            )

        clauses = list(base_clauses)
        params = dict(base_params)
        query = _to_str(q).strip().lower()
        if query:
            clauses.append(
                "(LOWER(COALESCE(r.assigned_store_name, '')) LIKE :query "
                "OR LOWER(COALESCE(round_store.display_name, '')) LIKE :query "
                "OR LOWER(COALESCE(round_store.source_name, '')) LIKE :query "
                "OR LOWER(r.assigned_store_id) LIKE :query)"
            )
            params["query"] = f"%{query}%"
        province_value = _to_str(province).strip()
        if province_value:
            clauses.append("c.assigned_province = :province")
            params["province"] = province_value
        city_value = _to_str(city).strip()
        if city_value:
            clauses.append("c.assigned_city = :city")
            params["city"] = city_value

        bounded_limit = max(1, min(int(limit), 100))
        rows = [*selected_rows, *query_rows(clauses, params, bounded_limit)]
        result: list[dict[str, str]] = []
        seen: set[str] = set()
        for row in rows:
            store_id = _to_str(row.get("store_id"))
            if not store_id or store_id in seen:
                continue
            seen.add(store_id)
            result.append(
                {
                    "store_id": store_id,
                    "store_name": _to_str(row.get("store_name"), store_id),
                }
            )
            if len(result) >= bounded_limit:
                break
        return result

    def clue_filters(
        self,
        scope_store_ids: tuple[str, ...] | None = None,
        *,
        include_assigned_stores: bool = True,
    ) -> dict[str, Any]:
        round_scope_sql, round_scope_params = self._store_scope_clause(
            "r.assigned_store_id", scope_store_ids
        )
        order_scope_sql = self._order_scope_exists_clause(
            scope_store_ids, order_ref="c.order_id"
        )
        order_scope_params = self._order_scope_params(scope_store_ids)
        round_visibility_params: dict[str, Any] = {}
        round_visibility_sql = self._visible_product_type_clause(
            self._clue_product_type_sql(),
            round_visibility_params,
            prefix="clue_filter_round_product",
        )
        order_visibility_params: dict[str, Any] = {}
        order_visibility_sql = self._visible_product_type_clause(
            self._clue_product_type_sql(),
            order_visibility_params,
            prefix="clue_filter_order_product",
        )
        round_params = {
            **round_scope_params,
            **round_visibility_params,
            "clue_min_assigned_at": self._clue_query_datetime(CLUE_VISIBLE_ASSIGNED_AT),
        }
        order_params = {
            **order_scope_params,
            **order_visibility_params,
            "clue_min_assigned_at": self._clue_query_datetime(CLUE_VISIBLE_ASSIGNED_AT),
        }
        formal_order_exists_sql = (
            " AND EXISTS ("
            "SELECT 1 FROM clue_assignment_rounds formal_round "
            "WHERE formal_round.order_id = c.order_id "
            "AND formal_round.execution_mode = 'formal' "
            "AND formal_round.assigned_at >= :clue_min_assigned_at"
            ")"
        )
        assigned_stores = [
            {
                "store_id": _to_str(row.get("store_id")),
                "store_name": _to_str(row.get("store_name")),
            }
            for row in self._execute(
                f"""
                {_clue_store_names_cte(self.session, round_params)}
                SELECT r.assigned_store_id AS store_id,
                       MAX({CLUE_ROUND_STORE_NAME_SQL}) AS store_name
                FROM clue_assignment_rounds r
                JOIN clue_center_orders c ON c.order_id = r.order_id
                LEFT JOIN clue_store_display_names round_store
                  ON round_store.store_id = r.assigned_store_id
                WHERE r.assigned_store_id IS NOT NULL
                  AND r.assigned_store_id != ''
                  AND r.execution_mode = 'formal'
                  AND r.assigned_at >= :clue_min_assigned_at
                  {round_scope_sql}
                  {round_visibility_sql}
                GROUP BY r.assigned_store_id
                ORDER BY store_name, store_id
                """,
                round_params,
            )
        ] if include_assigned_stores else []
        assigned_cities = [
            _to_str(row.get("assigned_city"))
            for row in self._execute(
                f"""
                SELECT DISTINCT c.assigned_city
                FROM clue_center_orders c
                WHERE c.assigned_city IS NOT NULL AND c.assigned_city != ''
                  {formal_order_exists_sql}
                  {order_scope_sql}
                  {order_visibility_sql}
                ORDER BY c.assigned_city
                """,
                order_params,
            )
        ]
        assigned_provinces = [
            _to_str(row.get("assigned_province"))
            for row in self._execute(
                f"""
                SELECT DISTINCT c.assigned_province
                FROM clue_center_orders c
                WHERE c.assigned_province IS NOT NULL AND c.assigned_province != ''
                  {formal_order_exists_sql}
                  {order_scope_sql}
                  {order_visibility_sql}
                ORDER BY c.assigned_province
                """,
                order_params,
            )
        ]
        product_types = [
            _to_str(row.get("product_type"))
            for row in self._execute(
                f"""
                SELECT DISTINCT {self._clue_product_type_sql()} AS product_type
                FROM clue_center_orders c
                WHERE {self._clue_product_type_sql()} IS NOT NULL AND {self._clue_product_type_sql()} != ''
                  {formal_order_exists_sql}
                  {order_scope_sql}
                  {order_visibility_sql}
                ORDER BY {self._clue_product_type_sql()}
                """,
                order_params,
            )
        ]
        lead_statuses = [
            _to_str(row.get("lead_status"))
            for row in self._execute(
                f"""
                SELECT DISTINCT c.lead_status
                FROM clue_center_orders c
                WHERE c.lead_status IS NOT NULL AND c.lead_status != ''
                  {formal_order_exists_sql}
                  {order_scope_sql}
                  {order_visibility_sql}
                ORDER BY c.lead_status
                """,
                order_params,
            )
        ]
        round_statuses = [
            _to_str(row.get("round_status"))
            for row in self._execute(
                f"""
                SELECT DISTINCT r.round_status
                FROM clue_assignment_rounds r
                JOIN clue_center_orders c ON c.order_id = r.order_id
                WHERE r.round_status IS NOT NULL AND r.round_status != ''
                  AND r.execution_mode = 'formal'
                  AND r.assigned_at >= :clue_min_assigned_at
                  {round_scope_sql}
                  {round_visibility_sql}
                ORDER BY r.round_status
                """,
                round_params,
            )
        ]
        return {
            "assigned_stores": assigned_stores,
            "assigned_provinces": assigned_provinces,
            "assigned_cities": assigned_cities,
            "product_types": product_types,
            "default_product_type": "all",
            "lead_statuses": lead_statuses,
            "round_statuses": round_statuses,
            "verification_statuses": CLUE_VERIFICATION_STATUSES,
        }

    def clue_overview(self, filters: dict[str, Any]) -> dict[str, Any]:
        """Use the same received-task facts as frozen clue/ranking publications."""

        from ..dashboard_publications.metric_scope import Coverage, report_flags

        store_view = filters.get("store_view") or filters.get("assigned_store_id") not in (None, "", "all")
        coverage = Coverage()
        scopes = [set(filters[key]) for key in ("organization_store_ids", "scope_store_ids")
                  if filters.get(key) is not None]

        def in_scope(sid):
            return all(sid in selection for selection in scopes)

        where_sql, params = self._clue_where(filters, include_round=True)
        product_scope = validate_product_scope(_to_str(filters.get("product_scope")) or "all")
        cutoff = datetime.now(timezone.utc)
        fields = ("follow_24h_numerator", "follow_any_numerator", "follow_denominator",
                  "verification_numerator", "linked_verification_numerator", "verification_denominator")
        counts = dict.fromkeys((*fields, "received_task_count"), 0)
        order_flags: dict[str, list[bool]] = {}
        query = text(f"""
            SELECT r.assignment_round_id, r.order_id, r.round_status, r.is_follow_success,
                   c.current_assignment_round_id, c.lead_status
            FROM clue_assignment_rounds r
            JOIN clue_center_orders c ON c.order_id = r.order_id
            {where_sql}
            ORDER BY r.order_id, r.assignment_round_id
        """)
        for batch in self.session.execute(query, params).mappings().partitions(400):
            facts = load_clue_task_facts(self.session, {row["order_id"] for row in batch}, observed_through=cutoff)
            scoped_flags = report_flags(facts)
            for row in batch:
                fact = facts.get(row["assignment_round_id"])
                if fact is None or product_scope != "all" and fact.product_scope != product_scope:
                    continue
                credit = scoped_flags[row["assignment_round_id"]]
                if store_view:
                    for field in fields:
                        counts[field] += (credit.verification_numerator if field == "verification_numerator"
                                          else getattr(fact, field))
                else:
                    coverage.include(fact, credit, in_scope=in_scope)
                counts["received_task_count"] += 1
                current = row["assignment_round_id"] == row["current_assignment_round_id"]
                flags = order_flags.setdefault(row["order_id"], [False, False, False])
                flags[0] |= current and row["round_status"] in CURRENT_OPERABLE_ROUND_STATUSES
                flags[1] |= _to_bool(row["is_follow_success"])
                flags[2] |= current and (row["lead_status"] == "pending_reassign" or row["round_status"] in {
                    "failed_pending_reassign", "expired_pending_reassign",
                })
        if not store_view:
            measures = coverage.counts()
            measures["follow_24h_numerator"] = measures.pop("follow_numerator")
            measures.pop("follow_any_denominator")
            counts.update(measures)
        total = len(order_flags)
        rate = lambda numerator, denominator: round(numerator / denominator, 6) if denominator else None
        follow_24h_rate = rate(counts["follow_24h_numerator"], counts["follow_denominator"])
        follow_any_rate = rate(counts["follow_any_numerator"], counts["follow_denominator"])
        verification_rate = rate(counts["verification_numerator"], counts["verification_denominator"])
        return {
            "total_clues": total,
            "active_clues": sum(flags[0] for flags in order_flags.values()),
            "follow_rate": follow_any_rate or 0,
            "follow_success_rate": _ratio(sum(flags[1] for flags in order_flags.values()), total),
            "verified_count": counts["verification_numerator"],
            "self_store_verify_rate": verification_rate or 0,
            "pending_reassign_count": sum(flags[2] for flags in order_flags.values()),
            **counts,
            "follow_24h_rate": follow_24h_rate,
            "follow_any_rate": follow_any_rate,
            "verification_rate": verification_rate,
            "linked_verification_rate": rate(counts["linked_verification_numerator"], counts["verification_denominator"]),
            "self_store_verification_count": self._live_self_store_verification_count(filters, cutoff=cutoff),
        }

    def _live_self_store_verification_count(self, filters: dict[str, Any], *, cutoff: datetime) -> int:
        """Count actual-store first verifications, including orders with no task."""

        product_scope = validate_product_scope(_to_str(filters.get("product_scope")) or "all")
        start = _parse_filter_datetime(filters.get("assigned_date_start"))
        end = _parse_filter_date_end(filters.get("assigned_date_end"))
        visible_types = self._visible_product_types()
        scope_sets = [set(filters[key]) for key in ("scope_store_ids", "organization_store_ids")
                      if filters.get(key) is not None]
        exact_store = _to_str(filters.get("assigned_store_id")).strip()
        exact_type = _to_str(filters.get("product_type")).strip()
        province, city = (_to_str(filters.get(key)).strip() for key in ("province", "city"))
        query = _to_str(filters.get("q")).strip().lower()
        count, after = 0, ""
        while True:
            orders = self._execute("""
                SELECT DISTINCT order_id FROM raw_douyin_order_coupons
                WHERE order_id IS NOT NULL AND order_id > :after
                ORDER BY order_id LIMIT 400
            """, {"after": after})
            if not orders:
                break
            order_ids = [row["order_id"] for row in orders]
            facts = load_self_store_verifications(self.session, order_ids, observed_through=cutoff)
            placeholders, store_params = _in_clause_params("verification_store", {fact.store_id for fact in facts})
            stores = {row["store_id"]: row for row in self._execute(f"""
                SELECT store_id, store_name, standard_province, standard_city FROM dim_stores
                WHERE store_id IN ({placeholders})
            """, store_params)} if placeholders else {}
            for fact in facts:
                if fact.business_date < CLUE_VISIBLE_ASSIGNED_AT.date():
                    continue
                if product_scope != "all" and fact.product_scope != product_scope:
                    continue
                if any(fact.store_id not in scope for scope in scope_sets):
                    continue
                if exact_store and exact_store != "all" and fact.store_id != exact_store:
                    continue
                if exact_type and exact_type != "all" and fact.product_type != exact_type:
                    continue
                if visible_types is not None and fact.product_type not in visible_types:
                    continue
                if start is not None and fact.verified_at < start or end is not None and fact.verified_at >= end:
                    continue
                store = stores.get(fact.store_id, {})
                if province and province != "all" and store.get("standard_province") != province:
                    continue
                if city and city != "all" and store.get("standard_city") != city:
                    continue
                if query and query not in fact.order_id.lower() and query not in _to_str(store.get("store_name")).lower():
                    continue
                count += 1
            after = order_ids[-1]
        return count

    def clue_store_follow_up_summary(
        self,
        *,
        store_ids: Sequence[str],
        assigned_date_start: str,
        assigned_date_end: str,
    ) -> list[dict[str, Any]]:
        """Return stable per-store assignment-round metrics for an inclusive Shanghai date range."""

        scoped_store_ids = tuple(store_ids)
        stores = self.list_stores(scoped_store_ids)
        if not stores:
            return []

        if not scoped_store_ids:
            return []
        where_sql, params = self._clue_where({
            "scope_store_ids": scoped_store_ids,
            "assigned_date_start": assigned_date_start,
            "assigned_date_end": assigned_date_end,
        }, include_round=True)

        display_status_sql = self._store_display_status_sql(include_round=True)
        # The report's received-task denominator, status partitions and
        # system-result flag are its existing v1 contract. A human action,
        # however, needs a traceable valid submission, just like clue details
        # and exports; a projection flag alone is not submission evidence.
        # Derive both counts from the same selected task stream so concurrent
        # receipt cannot add a numerator outside the report's denominator.
        metrics_by_store: dict[str, dict[str, int]] = {}
        cutoff = datetime.now(timezone.utc)
        query = text(f"""
            SELECT r.assignment_round_id, r.order_id, r.assigned_store_id,
                   r.is_follow_success, {display_status_sql} AS store_display_status
            FROM clue_assignment_rounds r
            JOIN clue_center_orders c ON c.order_id = r.order_id
            {where_sql}
            ORDER BY r.order_id, r.assignment_round_id
        """).execution_options(yield_per=400)
        for batch in self.session.execute(query, params).mappings().partitions(400):
            facts = load_clue_task_facts(self.session, {row["order_id"] for row in batch}, observed_through=cutoff)
            for row in batch:
                store_id = row["assigned_store_id"]
                metrics = metrics_by_store.setdefault(store_id, dict.fromkeys((
                    "total_count", "pending_count", "followed_count", "effective_followed_count", "action_followed_count",
                ), 0))
                metrics["total_count"] += 1
                metrics["pending_count"] += int(row["store_display_status"] == "待跟进")
                metrics["followed_count"] += int(row["store_display_status"] == "已跟进")
                metrics["effective_followed_count"] += int(_to_bool(row["is_follow_success"]))
                fact = facts.get(row["assignment_round_id"])
                if fact is not None and fact.follow_any_record_ids:
                    metrics["action_followed_count"] += 1
        summary_rows = []
        for store in stores:
            metrics = metrics_by_store.get(store["store_id"], {})
            total = _to_int(metrics.get("total_count"))
            pending = _to_int(metrics.get("pending_count"))
            followed = _to_int(metrics.get("followed_count"))
            action_followed = _to_int(metrics.get("action_followed_count"))
            effective_followed = _to_int(metrics.get("effective_followed_count"))
            summary_rows.append(
                {
                    "store_id": store["store_id"],
                    "store_name": store["store_name"],
                    "total_count": total,
                    "pending_count": pending,
                    "followed_count": followed,
                    "other_status_count": total - pending - followed,
                    "action_followed_count": action_followed,
                    "effective_followed_count": effective_followed,
                    "system_follow_up_rate": _ratio(effective_followed, total),
                    "action_follow_rate": _ratio(action_followed, total),
                }
            )
        return summary_rows

    def clue_assignment_rounds(
        self,
        filters: dict[str, Any],
        actor: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        page = max(1, _to_int(filters.get("page"), 1))
        page_size = max(1, min(_to_int(filters.get("page_size"), 20), 100))
        offset = (page - 1) * page_size
        where_sql, params = self._clue_where(
            filters, include_round=True, verification_store_fact=True, search_round_store=True,
        )
        display_names = _clue_store_names_cte(self.session, params)
        total_rows = self._execute(
            f"""
            {display_names if "q" in params else ""}
            SELECT COUNT(*) AS total
            FROM clue_assignment_rounds r
            JOIN clue_center_orders c ON c.order_id = r.order_id
            {where_sql}
            """,
            params,
        )
        total = _to_int(total_rows[0].get("total"), 0) if total_rows else 0
        rows = self._execute(
            f"""
            {display_names}
            SELECT r.assignment_round_id,
                   r.order_id,
                   CASE WHEN r.assigned_at_source = 'product_reentry'
                        THEN r.round_no - 3 ELSE r.round_no END AS round_no,
                   c.lead_status,
                   c.current_assignment_round_id,
                   CASE WHEN c.assigned_at_source = 'product_reentry'
                        THEN c.current_round_no - 3 ELSE c.current_round_no END AS current_round_no,
                   c.current_round_status,
                   c.assigned_store_id AS current_assigned_store_id,
                   COALESCE(current_store.display_name, c.assigned_store_name)
                       AS current_assigned_store_name,
                    r.execution_mode,
                    r.lead_key,
                    lead.current_assignment_round_id AS master_current_assignment_round_id,
                    lead.lifecycle_status AS master_lifecycle_status,
                    lead.normalized_order_status AS master_normalized_order_status,
                    lead.pool_location AS master_pool_location,
                    lead.routing_mode,
                    EXISTS (
                        SELECT 1
                        FROM clue_master_leads headquarters_lead
                        WHERE headquarters_lead.order_id = r.order_id
                          AND headquarters_lead.lifecycle_status = 'active'
                          AND headquarters_lead.pool_location = 'headquarters_pool'
                    ) AS has_headquarters_lead,
                    r.round_status,
                   r.assigned_at,
                   r.expires_at,
                   r.first_sla_expires_at,
                   r.protection_started_at,
                   r.protection_expires_at,
                   r.auto_expiry_enabled,
                   r.first_follow_up_sla_hours,
                   r.protection_days,
                   r.appointment_at,
                   r.closed_at,
                   r.terminal_reason,
                   r.assigned_store_id,
                   {CLUE_ROUND_STORE_NAME_SQL} AS assigned_store_name,
                   COALESCE(c.phone_masked, '') AS phone_masked,
                   c.product_name,
                   {self._clue_product_type_sql()} AS product_type,
                   c.author_nickname,
                   r.followed_at,
                   r.follow_result,
                   r.reassign_reason,
                   r.reassigned_at,
                   r.verified_store_id,
                   r.verified_store_name,
                   r.verified_at,
                   r.is_self_store_verified
            FROM clue_assignment_rounds r
             JOIN clue_center_orders c ON c.order_id = r.order_id
             LEFT JOIN clue_master_leads lead ON lead.lead_key = r.lead_key
             LEFT JOIN clue_store_display_names round_store ON round_store.store_id = r.assigned_store_id
             LEFT JOIN clue_store_display_names current_store ON current_store.store_id = c.assigned_store_id
            {where_sql}
            ORDER BY r.assigned_at DESC, r.assignment_round_id DESC
            LIMIT :limit OFFSET :offset
            """,
            {**params, "limit": page_size, "offset": offset},
        )
        enrich_verification_facts(self.session, rows, datetime.now(timezone.utc))
        phones = self._clue_order_phones([_to_str(row.get("order_id")) for row in rows])
        cleaned_rows = []
        for row in rows:
            cleaned = self._clean_clue_round_row(row, actor=actor)
            cleaned["phone_masked"] = phones.get(cleaned["order_id"], ("", ""))[1]
            cleaned_rows.append(cleaned)

        return {
            "rows": cleaned_rows,
            "pagination": {
                "page": page,
                "page_size": page_size,
                "total": total,
                "total_pages": _total_pages(total, page_size),
            },
        }

    def clue_assignment_rounds_export_csv(
        self,
        filters: dict[str, Any],
        actor: dict[str, Any],
    ) -> str:
        where_sql, params = self._clue_where(
            filters, include_round=True, verification_store_fact=True, search_round_store=True,
        )
        rows = self._execute(
            f"""
            {_clue_store_names_cte(self.session, params)}
            SELECT r.assignment_round_id,
                   lead.routing_product_id AS trial_product_id,
                   r.rule_version_id AS trial_rule_version_id,
                   r.assigned_at_source AS trial_assignment_source,
                   r.order_id,
                   CASE WHEN r.assigned_at_source = 'product_reentry'
                        THEN r.round_no - 3 ELSE r.round_no END AS round_no,
                   c.lead_status,
                   c.current_assignment_round_id,
                   CASE WHEN c.assigned_at_source = 'product_reentry'
                        THEN c.current_round_no - 3 ELSE c.current_round_no END AS current_round_no,
                   c.current_round_status,
                   c.assigned_store_id AS current_assigned_store_id,
                   COALESCE(current_store.display_name, c.assigned_store_name)
                       AS current_assigned_store_name,
                   r.execution_mode,
                   r.lead_key,
                   lead.current_assignment_round_id AS master_current_assignment_round_id,
                   lead.lifecycle_status AS master_lifecycle_status,
                   lead.normalized_order_status AS master_normalized_order_status,
                   lead.pool_location AS master_pool_location,
                   lead.routing_mode,
                   EXISTS (
                       SELECT 1
                       FROM clue_master_leads headquarters_lead
                       WHERE headquarters_lead.order_id = r.order_id
                         AND headquarters_lead.lifecycle_status = 'active'
                         AND headquarters_lead.pool_location = 'headquarters_pool'
                   ) AS has_headquarters_lead,
                   r.round_status,
                   r.assigned_at,
                   r.expires_at,
                   r.first_sla_expires_at,
                   r.protection_started_at,
                   r.protection_expires_at,
                   r.auto_expiry_enabled,
                   r.first_follow_up_sla_hours,
                   r.protection_days,
                   r.appointment_at,
                   r.closed_at,
                   r.terminal_reason,
                   r.assigned_store_id,
                   {CLUE_ROUND_STORE_NAME_SQL} AS assigned_store_name,
                   COALESCE(c.phone_plain, '') AS phone_plain,
                   COALESCE(c.phone_masked, '') AS phone_masked,
                   c.product_name,
                   {self._clue_product_type_sql()} AS product_type,
                   c.author_nickname,
                   r.followed_at,
                   r.follow_result,
                   r.reassign_reason,
                   r.reassigned_at,
                   r.verified_store_id,
                   r.verified_store_name,
                   r.verified_at,
                   r.is_self_store_verified
            FROM clue_assignment_rounds r
             JOIN clue_center_orders c ON c.order_id = r.order_id
             LEFT JOIN clue_master_leads lead ON lead.lead_key = r.lead_key
             LEFT JOIN clue_store_display_names round_store ON round_store.store_id = r.assigned_store_id
             LEFT JOIN clue_store_display_names current_store ON current_store.store_id = c.assigned_store_id
            {where_sql}
            ORDER BY r.assigned_at DESC, r.assignment_round_id DESC
            """,
            params,
        )
        fieldnames = [
            "assignment_round_id",
            "order_id",
            "round_no",
            "store_display_status",
            "lead_status",
            "round_status",
            "assigned_at",
            "expires_at",
            "assigned_store_id",
            "assigned_store_name",
            "phone_plain",
            "phone_masked",
            "product_name",
            "product_type",
            "author_nickname",
            "followed_at",
            "follow_result",
            "reassign_reason",
            "reassigned_at",
            "verified_store_id",
            "verified_store_name",
            "verified_at",
            "is_self_store_verified",
            "product_id", "rule_version_id", "assignment_source", "first_valid_follow_at",
        ]
        buffer = io.StringIO()
        buffer.write("\ufeff")
        writer = csv.DictWriter(buffer, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        enrich_verification_facts(self.session, rows, datetime.now(timezone.utc))
        phones = self._clue_order_phones([_to_str(row.get("order_id")) for row in rows])
        for row in rows:
            cleaned = self._clean_clue_round_row(row)
            phone, masked = phones.get(cleaned["order_id"], ("", ""))
            cleaned["phone_plain"] = phone if self._actor_can_reveal_round_phone(row, actor) else ""
            cleaned["phone_masked"] = masked
            cleaned.update(product_id=row.get("trial_product_id"),
                           rule_version_id=row.get("trial_rule_version_id"),
                           assignment_source=row.get("trial_assignment_source"),
                           first_valid_follow_at=row.get("first_valid_follow_at"))
            writer.writerow(cleaned)
        return buffer.getvalue()

    def clue_order_detail(
        self,
        order_id: str,
        scope_store_ids: tuple[str, ...] | None = None,
        actor: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        order_id = _to_str(order_id).strip()
        if not order_id:
            return None
        if not self._clue_order_allowed(order_id, scope_store_ids):
            return None
        orders = self._execute(
            f"""
            SELECT c.order_id,
                   c.canonical_clue_id,
                   c.lead_status,
                   COALESCE(c.phone_masked, '') AS phone_masked,
                   c.product_id,
                   c.product_name,
                   {self._clue_product_type_sql()} AS product_type,
                   c.author_nickname,
                   c.assigned_city,
                   c.assigned_province,
                   o.create_order_time AS order_created_at
            FROM clue_center_orders c
            LEFT JOIN raw_douyin_orders o ON o.order_id = c.order_id
            WHERE c.order_id = :order_id
            LIMIT 1
            """,
            {"order_id": order_id},
        )
        if not orders:
            return None

        round_params = {
            "order_id": order_id,
            "clue_min_assigned_at": self._clue_query_datetime(CLUE_VISIBLE_ASSIGNED_AT),
        }
        rows = self._execute(
            f"""
            {_clue_store_names_cte(self.session, round_params)}
            SELECT r.assignment_round_id,
                   r.order_id,
                   CASE WHEN r.assigned_at_source = 'product_reentry'
                        THEN r.round_no - 3 ELSE r.round_no END AS round_no,
                   c.lead_status,
                   c.current_assignment_round_id,
                   CASE WHEN c.assigned_at_source = 'product_reentry'
                        THEN c.current_round_no - 3 ELSE c.current_round_no END AS current_round_no,
                   c.current_round_status,
                   c.assigned_store_id AS current_assigned_store_id,
                   COALESCE(current_store.display_name, c.assigned_store_name)
                       AS current_assigned_store_name,
                   r.execution_mode,
                   r.lead_key,
                   lead.current_assignment_round_id AS master_current_assignment_round_id,
                   lead.lifecycle_status AS master_lifecycle_status,
                   lead.normalized_order_status AS master_normalized_order_status,
                   lead.pool_location AS master_pool_location,
                   lead.routing_mode,
                   EXISTS (
                       SELECT 1
                       FROM clue_master_leads headquarters_lead
                       WHERE headquarters_lead.order_id = r.order_id
                         AND headquarters_lead.lifecycle_status = 'active'
                         AND headquarters_lead.pool_location = 'headquarters_pool'
                   ) AS has_headquarters_lead,
                   r.round_status,
                   r.assigned_at,
                   r.expires_at,
                   r.first_sla_expires_at,
                   r.protection_started_at,
                   r.protection_expires_at,
                   r.auto_expiry_enabled,
                   r.first_follow_up_sla_hours,
                   r.protection_days,
                   r.appointment_at,
                   r.closed_at,
                   r.terminal_reason,
                   r.assigned_store_id,
                   {CLUE_ROUND_STORE_NAME_SQL} AS assigned_store_name,
                   COALESCE(c.phone_masked, '') AS phone_masked,
                   {self._clue_product_type_sql()} AS product_type,
                   c.author_nickname,
                   r.followed_at,
                   r.follow_result,
                   r.reassign_reason,
                   r.reassigned_at,
                   r.verified_store_id,
                   r.verified_store_name,
                   r.verified_at,
                   r.is_self_store_verified
            FROM clue_assignment_rounds r
             JOIN clue_center_orders c ON c.order_id = r.order_id
             LEFT JOIN clue_master_leads lead ON lead.lead_key = r.lead_key
             LEFT JOIN clue_store_display_names round_store ON round_store.store_id = r.assigned_store_id
             LEFT JOIN clue_store_display_names current_store ON current_store.store_id = c.assigned_store_id
            WHERE r.order_id = :order_id
              AND r.execution_mode = 'formal'
              AND r.assigned_at >= :clue_min_assigned_at
            ORDER BY r.round_no, r.assigned_at, r.assignment_round_id
            """,
            round_params,
        )
        if scope_store_ids is not None and any(row.get("routing_mode") is not None for row in rows):
            allowed_stores = set(scope_store_ids)
            allowed_lead_keys = {
                row.get("lead_key") for row in rows
                if row.get("assigned_store_id") in allowed_stores and row.get("lead_key")
            }
            rows = [row for row in rows if (
                row.get("lead_key") in allowed_lead_keys
                or (not row.get("lead_key") and row.get("assigned_store_id") in allowed_stores)
            )]
        visible_round_ids = {row["assignment_round_id"] for row in rows}
        deleted_scope_sql, deleted_scope_params = self._store_scope_clause(
            "follow_round.assigned_store_id", scope_store_ids, prefix="deleted_history_scope",
        )
        record_rows = self._execute(
            f"""
            SELECT follow_record.follow_up_record_id,
                   follow_record.order_id,
                   follow_record.assignment_round_id,
                   CASE WHEN follow_round.assigned_at_source = 'product_reentry'
                        THEN follow_record.round_no - 3 ELSE follow_record.round_no END AS round_no,
                   follow_record.assigned_store_id,
                   follow_record.follow_result,
                   follow_record.appointment_at,
                   follow_record.note,
                   follow_record.operator_user_id,
                   follow_record.operator_username,
                   follow_record.created_at,
                   follow_record.deleted_at,
                   follow_record.deleted_by_user_id,
                   follow_record.deleted_by_username,
                   follow_record.deletion_reason
            FROM clue_follow_up_records follow_record
            JOIN clue_assignment_rounds follow_round
              ON follow_round.assignment_round_id = follow_record.assignment_round_id
            WHERE follow_record.order_id = :order_id
              AND follow_round.execution_mode = 'formal'
              AND follow_round.assigned_at >= :clue_min_assigned_at
              AND (follow_record.deleted_at IS NULL OR (:include_deleted = true {deleted_scope_sql}))
            ORDER BY follow_record.created_at, follow_record.follow_up_record_id
            """,
            {
                "order_id": order_id,
                "clue_min_assigned_at": self._clue_query_datetime(CLUE_VISIBLE_ASSIGNED_AT),
                "include_deleted": bool(actor and actor.get("role") in {"admin", "highest_admin"}),
                **deleted_scope_params,
            },
        )
        order = orders[0]
        phone_masked = self._clue_order_masked_phone(order_id)
        enrich_verification_facts(self.session, rows, datetime.now(timezone.utc))
        cleaned_rounds = []
        for row in rows:
            cleaned = self._clean_clue_round_row(row, actor=actor)
            cleaned["phone_masked"] = phone_masked
            cleaned_rounds.append(cleaned)

        return {
            "order_id": _to_str(order.get("order_id")),
            "canonical_clue_id": order.get("canonical_clue_id"),
            "order_created_at": _clue_utc_datetime(order.get("order_created_at")),
            "lead_status": _to_str(order.get("lead_status")),
            "phone_masked": phone_masked,
            "product_id": order.get("product_id"),
            "product_name": order.get("product_name"),
            "product_type": order.get("product_type"),
            "author_nickname": order.get("author_nickname"),
            "assigned_city": order.get("assigned_city"),
            "assigned_province": order.get("assigned_province"),
            "rounds": cleaned_rounds,
            "follow_up_records": [
                self._clean_follow_up_record(row) for row in record_rows
                if row.get("assignment_round_id") in visible_round_ids
            ],
        }

    def _clue_order_phones(self, order_ids: Sequence[str]) -> dict[str, tuple[str, str]]:
        """Resolve current sources in batches without committing a read transaction."""
        order_ids = tuple(dict.fromkeys(order_ids))
        result = {order_id: ("", "") for order_id in order_ids}
        if not order_ids:
            return result
        if len(order_ids) > 200:
            for offset in range(0, len(order_ids), 200):
                result.update(self._clue_order_phones(order_ids[offset:offset + 200]))
            return result
        placeholders, params = _in_clause_params("phone_order", order_ids)
        cached_rows = self._execute(
            f"SELECT order_id, phone_plain, phone_source_fingerprint FROM clue_center_orders "
            f"WHERE order_id IN ({placeholders})", params,
        )
        cached = {_to_str(row.get("order_id")): row for row in cached_rows}
        statuses, status_params = _in_clause_params("phone_status", sorted(ACTIVE_ORDER_STATUSES | PAID_ORDER_STATUSES))
        raw_rows = self._execute(
            f"SELECT order_id, telephone, enc_telephone, raw_payload FROM raw_douyin_clues "
            f"WHERE order_id IN ({placeholders}) AND order_status IN ({statuses}) "
            "ORDER BY CASE WHEN create_time_detail IS NULL THEN 1 ELSE 0 END, "
            "create_time_detail, COALESCE(clue_id, ''), clue_row_key", {**params, **status_params},
        )
        grouped: dict[str, list[dict[str, Any]]] = {}
        for row in raw_rows:
            grouped.setdefault(_to_str(row.get("order_id")), []).append(row)
        pending: dict[str, list[tuple[str, str]]] = {}
        engine = self.session.get_bind()
        for order_id, source_rows in grouped.items():
            plain = next((phone for row in source_rows if (phone := _phone_from_clue_payload(row))), "")
            if plain:
                result[order_id] = (plain, _masked_phone(plain))
                continue
            masked = ""
            for row in source_rows:
                payload = _json_object(row.get("raw_payload"))
                values = [row.get("telephone"), *(payload.get(key) for key in (
                    "telephone", "tel_addr", "phone", "mobile", "phone_number", "customer_phone", "contact_phone"
                ))]
                masked = next((value for value in values if isinstance(value, str)
                               and re.fullmatch(r"1[3-9]\d\*{4}\d{4}", value.strip())), "")
                if masked:
                    break
            if masked:
                result[order_id] = ("", masked.strip())
                continue
            cipher = next((value for row in source_rows if (value := _encrypted_phone_from_clue_payload(row))), "")
            fingerprint = phone_source_fingerprint(cipher_text=cipher)
            if not fingerprint:
                continue
            stored = cached.get(order_id, {})
            plain = _normalized_phone(stored.get("phone_plain"))
            if plain and stored.get("phone_source_fingerprint") == fingerprint:
                result[order_id] = (plain, _masked_phone(plain))
                continue
            memory_phone = get_phone(engine, fingerprint)
            if memory_phone is not None:
                result[order_id] = (memory_phone, _masked_phone(memory_phone))
                continue
            pending.setdefault(cipher, []).append((order_id, fingerprint))
        if pending:
            decrypted = {}
            try:
                if build_douyin_client_from_env is not None:
                    decrypted = build_douyin_client_from_env().decrypt_cipher_texts(list(pending))
            except Exception:
                # Fail closed; never log source values or serve a different source's cache.
                pass
            for cipher, targets in pending.items():
                plain = _normalized_phone(decrypted.get(cipher))
                for order_id, fingerprint in targets:
                    put_phone(engine, fingerprint, plain)
                    result[order_id] = (plain, _masked_phone(plain))
        return result

    def _clue_order_masked_phone(self, order_id: str) -> str:
        return self._clue_order_phones([order_id])[order_id][1]

    def _current_operation_round(
        self,
        order_id: str,
        *,
        visible_only: bool = False,
    ) -> dict[str, Any] | None:
        visibility_sql = (
            " AND r.assigned_at >= :clue_min_assigned_at"
            if visible_only
            else ""
        )
        params: dict[str, Any] = {"order_id": order_id}
        if visible_only:
            params["clue_min_assigned_at"] = self._clue_query_datetime(CLUE_VISIBLE_ASSIGNED_AT)
        rows = self._execute(
            f"""
            SELECT c.order_id,
                   c.lead_status,
                   c.current_assignment_round_id,
                   CASE WHEN c.assigned_at_source = 'product_reentry'
                        THEN c.current_round_no - 3 ELSE c.current_round_no END AS current_round_no,
                   c.current_round_status,
                   c.assigned_store_id AS current_assigned_store_id,
                   r.assignment_round_id,
                   CASE WHEN r.assigned_at_source = 'product_reentry'
                        THEN r.round_no - 3 ELSE r.round_no END AS round_no,
                   r.assigned_store_id,
                   r.round_status,
                   r.execution_mode,
                   r.lead_key,
                   lead.current_assignment_round_id AS master_current_assignment_round_id,
                   lead.lifecycle_status AS master_lifecycle_status,
                   lead.normalized_order_status AS master_normalized_order_status,
                   lead.pool_location AS master_pool_location,
                   EXISTS (
                       SELECT 1
                       FROM clue_master_leads headquarters_lead
                       WHERE headquarters_lead.order_id = r.order_id
                         AND headquarters_lead.lifecycle_status = 'active'
                         AND headquarters_lead.pool_location = 'headquarters_pool'
                   ) AS has_headquarters_lead
            FROM clue_center_orders c
            JOIN clue_assignment_rounds r
              ON r.order_id = c.order_id
             AND r.assignment_round_id = c.current_assignment_round_id
            LEFT JOIN clue_master_leads lead ON lead.lead_key = r.lead_key
            WHERE c.order_id = :order_id
              AND r.execution_mode = 'formal'
              {visibility_sql}
            LIMIT 1
            """,
            params,
        )
        return rows[0] if rows else None

    def _is_current_effective_round(self, row: dict[str, Any]) -> bool:
        assignment_round_id = _to_str(row.get("assignment_round_id"))
        return bool(
            assignment_round_id
            and assignment_round_id == _to_str(row.get("current_assignment_round_id"))
            and _to_str(row.get("lead_status")) == "active"
            and _to_str(row.get("round_status")) in CURRENT_OPERABLE_ROUND_STATUSES
            and _to_str(row.get("current_round_status")) in CURRENT_OPERABLE_ROUND_STATUSES
        )

    def _actor_store_ids(self, actor: dict[str, Any]) -> set[str]:
        return {
            store_id
            for store_id in (_to_str(value).strip() for value in actor.get("store_ids") or ())
            if store_id
        }

    def _actor_can_operate_current_round(
        self,
        row: dict[str, Any],
        actor: dict[str, Any],
    ) -> bool:
        assignment_round_id = _to_str(row.get("assignment_round_id")).strip()
        if not assignment_round_id:
            return False
        if _to_str(row.get("execution_mode")) != BUSINESS_CLUE_EXECUTION_MODE:
            return False
        if assignment_round_id != _to_str(row.get("master_current_assignment_round_id")):
            return False
        if _to_str(row.get("master_lifecycle_status")) != "active":
            return False
        if _to_str(row.get("master_normalized_order_status")) != "active":
            return False
        if _to_str(row.get("master_pool_location")) != "store_follow_up_pool":
            return False
        if _to_str(row.get("round_status")) not in CURRENT_OPERABLE_ROUND_STATUSES:
            return False
        assigned_store_id = _to_str(row.get("assigned_store_id")).strip()
        return can_access_clue_store(actor, assigned_store_id)

    def save_clue_follow_up(
        self,
        order_id: str,
        payload: dict[str, Any],
        actor: dict[str, Any],
    ) -> tuple[str, dict[str, Any] | None]:
        order_id = _to_str(order_id).strip()
        assignment_round_id = _to_str(payload.get("assignment_round_id")).strip()
        follow_result = _to_str(payload.get("follow_result")).strip()
        note = _to_str(payload.get("note")).strip() or None
        appointment_at = payload.get("appointment_at")
        if isinstance(appointment_at, str):
            try:
                appointment_at = datetime.fromisoformat(appointment_at.replace("Z", "+00:00"))
            except ValueError:
                return "appointment_invalid", None
        if not order_id or not assignment_round_id:
            return "not_found", None
        if follow_result not in FOLLOW_UP_RESULTS:
            return "conflict", None
        if not self._clue_order_product_visible(order_id):
            return "not_found", None
        if _to_str(actor.get("role")) not in {"admin", "store"}:
            return "forbidden", None
        formal_round = self.session.get(ClueAssignmentRound, assignment_round_id) if ClueAssignmentRound is not None else None
        if formal_round is not None and formal_round.execution_mode == BUSINESS_CLUE_EXECUTION_MODE:
            result = apply_follow_up_action(
                self.session,
                order_id=order_id,
                assignment_round_id=assignment_round_id,
                follow_result=follow_result,
                actor=actor,
                note=note,
                appointment_at=appointment_at,
                now=generated_at(),
            )
            record = _follow_up_record_payload(result.record)
            if result.status == "ok" and record is not None:
                # The locked action updated this same identity in the session.
                # Include its deadline without a second detail query after commit.
                record["round_status"] = formal_round.round_status
                record["round_expires_at"] = _clue_utc_datetime(formal_round.expires_at)
            return result.status, record
        # Non-formal rounds are evidence only and never enter the business workflow.
        return "conflict", None

    def delete_clue_follow_up_record(
        self,
        follow_up_record_id: str,
        actor: dict[str, Any],
    ) -> tuple[str, dict[str, Any] | None]:
        follow_up_record_id = _to_str(follow_up_record_id).strip()
        if not follow_up_record_id:
            return "not_found", None
        result = soft_delete_follow_up_record(
            self.session,
            follow_up_record_id=follow_up_record_id,
            actor=actor,
            reason="reversed_by_admin",
            now=generated_at(),
        )
        return result.status, _follow_up_record_payload(result.record)

    def _actor_can_reveal_round_phone(
        self,
        row: dict[str, Any],
        actor: dict[str, Any],
    ) -> bool:
        if _to_bool(row.get("has_headquarters_lead")):
            return False
        if _to_str(row.get("execution_mode")) != BUSINESS_CLUE_EXECUTION_MODE:
            return False
        return bool(
            self._actor_can_operate_current_round(row, actor)
            and _to_str(row.get("assignment_round_id"))
            == _to_str(row.get("current_assignment_round_id"))
        )

    def clue_order_phone(
        self,
        order_id: str,
        actor: dict[str, Any],
    ) -> dict[str, Any] | None:
        order_id = _to_str(order_id).strip()
        if not order_id:
            return None
        if not self._clue_order_product_visible(order_id):
            return None
        row = self._current_operation_round(order_id, visible_only=True)
        if row is None:
            return None
        if not self._actor_can_reveal_round_phone(row, actor):
            return None
        formal_round = self.session.get(ClueAssignmentRound, _to_str(row.get("assignment_round_id"))) if ClueAssignmentRound is not None else None
        if formal_round is not None and formal_round.execution_mode == BUSINESS_CLUE_EXECUTION_MODE:
            if not can_reveal_current_order_phone(self.session, order_id=order_id, actor=actor):
                return None

        phone = self._clue_order_phones([order_id])[order_id][0]
        if phone:
            return {
                "order_id": order_id,
                "phone": phone,
                "phone_masked": _masked_phone(phone),
            }
        return None

    def order_details_export_csv(self, filters: dict[str, Any]) -> str:
        where_sql, params = self._detail_where(filters)
        rows = self._execute(
            f"""
            SELECT settlement_order_details.order_id,
                   settlement_order_details.coupon_id,
                   COALESCE(
                       (
                           SELECT NULLIF(product_name, '')
                           FROM dim_sku_product_rules
                           WHERE sku_id = settlement_order_details.sku_id
                       ),
                       (
                           SELECT NULLIF(product_name, '')
                           FROM raw_douyin_orders
                           WHERE order_id = settlement_order_details.order_id
                       ),
                       (
                           SELECT NULLIF(product_name, '')
                           FROM raw_douyin_verify_records
                           WHERE verify_id = settlement_order_details.verify_id
                       ),
                       ''
                   ) AS product_name,
                   settlement_order_details.sku_id, owner_account_id,
                   owner_account_name,
                   {self._commission_product_type_sql("settlement_order_details.sku_id", "settlement_order_details.product_type")} AS product_type, sale_store_id,
                   sale_store_name, sale_store.certified_subject_name AS sale_store_subject_name,
                   sale_time, is_verified, verify_store_id,
                   verify_store_name, verify_store.certified_subject_name AS verify_store_subject_name,
                   verify_time, relation_type,
                   is_commissionable, is_refund_excluded, paid_amount_cent, commission_rate,
                   receivable_commission_cent, payable_commission_cent
            FROM settlement_order_details
            LEFT JOIN dim_stores sale_store ON sale_store.store_id = settlement_order_details.sale_store_id
            LEFT JOIN dim_stores verify_store ON verify_store.store_id = settlement_order_details.verify_store_id
            {where_sql}
            ORDER BY sale_time DESC, order_id, coupon_id
            """,
            params,
        )
        output = io.StringIO()
        output.write("\ufeff")
        writer = csv.DictWriter(
            output,
            fieldnames=[
                "order_id",
                "coupon_id",
                "product_name",
                "sku_id",
                "owner_account_id",
                "owner_account_name",
                "product_type",
                "sale_store_id",
                "sale_store_name",
                "sale_store_subject_name",
                "sale_time",
                "is_verified",
                "verify_store_id",
                "verify_store_name",
                "verify_store_subject_name",
                "verify_time",
                "relation_type",
                "is_commissionable",
                "is_refund_excluded",
                "paid_amount_cent",
                "commission_rate",
                "receivable_commission_cent",
                "payable_commission_cent",
            ],
        )
        writer.writeheader()
        for row in rows:
            writer.writerow(self._clean_order_row(row))
        return output.getvalue()

    def export_filter_header(self, filters: dict[str, Any]) -> str:
        return export_filter_header(filters)

    def _product_type_clause(
        self,
        product_type: str,
        params: dict[str, Any],
        product_scope: str = "all",
    ) -> str:
        product_sql = self._product_filter_condition(
            "product_type",
            params,
            product_scope=product_scope,
            product_type=product_type,
            prefix="monthly_table_product",
        )
        return f" AND {product_sql}" if product_sql else ""

    def _receivable_rows(
        self, store_id: str, month: str, product_type: str, product_scope: str = "all"
    ) -> list[dict[str, Any]]:
        params = {"store_id": store_id, "month": month}
        product_clause = self._product_type_clause(product_type, params, product_scope)
        month_expr = self._month_expr("verify_time")
        rows = self._execute(
            f"""
            SELECT product_type,
                   COUNT(*) AS verified_coupon_count,
                   COALESCE(SUM(paid_amount_cent), 0) AS paid_amount_cent,
                   COALESCE(AVG(commission_rate), 0) AS commission_rate,
                   COALESCE(SUM(paid_amount_cent), 0) AS commissionable_total_cent,
                   COALESCE(SUM(receivable_commission_cent), 0)
                       AS estimated_receivable_commission_cent
            FROM settlement_order_details
            WHERE sale_store_id = :store_id
              AND is_verified = true
              AND relation_type = 'cross_store'
              AND is_commissionable = true
              AND {month_expr} = :month
              {product_clause}
            GROUP BY product_type
            ORDER BY product_type
            """,
            params,
        )
        return [self._clean_receivable_row(row) for row in rows]

    def _payable_rows(
        self, store_id: str, month: str, product_type: str, product_scope: str = "all"
    ) -> list[dict[str, Any]]:
        params = {"store_id": store_id, "month": month}
        product_clause = self._product_type_clause(product_type, params, product_scope)
        month_expr = self._month_expr("verify_time")
        rows = self._execute(
            f"""
            SELECT product_type,
                   COUNT(*) AS verified_coupon_count,
                   COALESCE(SUM(paid_amount_cent), 0) AS paid_amount_cent,
                   COALESCE(AVG(commission_rate), 0) AS commission_rate,
                   COALESCE(SUM(payable_commission_cent), 0)
                       AS payable_commission_cent
            FROM settlement_order_details
            WHERE verify_store_id = :store_id
              AND is_verified = true
              AND relation_type = 'cross_store'
              AND is_commissionable = true
              AND {month_expr} = :month
              {product_clause}
            GROUP BY product_type
            ORDER BY product_type
            """,
            params,
        )
        return [self._clean_payable_row(row) for row in rows]

    def _non_commission_rows(
        self, store_id: str, month: str, product_type: str, product_scope: str = "all"
    ) -> list[dict[str, Any]]:
        params = {"store_id": store_id, "month": month}
        product_clause = self._product_type_clause(product_type, params, product_scope)
        month_expr = self._month_expr("verify_time")
        rows = self._execute(
            f"""
            SELECT product_type,
                   COUNT(*) AS verified_coupon_count,
                   COALESCE(SUM(paid_amount_cent), 0) AS paid_amount_cent
            FROM settlement_order_details
            WHERE sale_store_id = :store_id
              AND verify_store_id = :store_id
              AND is_verified = true
              AND relation_type = 'same_store'
              AND is_commissionable = false
              AND {month_expr} = :month
              {product_clause}
            GROUP BY product_type
            ORDER BY product_type
            """,
            params,
        )
        return [self._clean_non_commission_row(row) for row in rows]

    def _store_scope_clause(
        self,
        column: str,
        scope_store_ids: tuple[str, ...] | None,
        *,
        prefix: str = "scope_store",
    ) -> tuple[str, dict[str, Any]]:
        if scope_store_ids is None:
            return "", {}
        placeholders, params = _in_clause_params(prefix, scope_store_ids)
        if not placeholders:
            return " AND 1 = 0", {}
        return f" AND {column} IN ({placeholders})", params

    def _order_scope_params(
        self, scope_store_ids: tuple[str, ...] | None
    ) -> dict[str, Any]:
        if scope_store_ids is None:
            return {}
        _, params = _in_clause_params("order_scope_store", scope_store_ids)
        return params

    def _order_scope_exists_clause(
        self,
        scope_store_ids: tuple[str, ...] | None,
        *,
        order_ref: str = "clue_center_orders.order_id",
    ) -> str:
        if scope_store_ids is None:
            return ""
        placeholders, _params = _in_clause_params("order_scope_store", scope_store_ids)
        if not placeholders:
            return " AND 1 = 0"
        return (
            " AND EXISTS ("
            "SELECT 1 FROM clue_assignment_rounds scope_round "
            f"WHERE scope_round.order_id = {order_ref} "
            "AND scope_round.execution_mode = 'formal' "
            f"AND scope_round.assigned_store_id IN ({placeholders})"
            ")"
        )

    def _clue_order_allowed(
        self,
        order_id: str,
        scope_store_ids: tuple[str, ...] | None,
    ) -> bool:
        if not self._clue_order_product_visible(order_id):
            return False
        if scope_store_ids is None:
            rows = self._execute(
                """
                SELECT 1
                FROM clue_assignment_rounds
                WHERE order_id = :order_id
                  AND execution_mode = 'formal'
                  AND assigned_at >= :clue_min_assigned_at
                LIMIT 1
                """,
                {
                    "order_id": order_id,
                    "clue_min_assigned_at": self._clue_query_datetime(CLUE_VISIBLE_ASSIGNED_AT),
                },
            )
            if rows:
                return True
            formal_rows = self._execute(
                """
                SELECT 1
                FROM clue_assignment_rounds
                WHERE order_id = :order_id
                  AND execution_mode = 'formal'
                LIMIT 1
                """,
                {"order_id": order_id},
            )
            # Preserve the existing trial-only detail response (empty
            # business rounds) while hiding formal historical-only orders.
            return not formal_rows
        if self._clue_order_has_active_headquarters_lead(order_id, legacy_only=True):
            return False
        placeholders, params = _in_clause_params("detail_scope_store", scope_store_ids)
        if not placeholders:
            return False
        rows = self._execute(
            f"""
            SELECT 1
            FROM clue_assignment_rounds
            WHERE order_id = :order_id
              AND execution_mode = 'formal'
              AND assigned_at >= :clue_min_assigned_at
              AND assigned_store_id IN ({placeholders})
            LIMIT 1
            """,
            {
                "order_id": order_id,
                "clue_min_assigned_at": self._clue_query_datetime(CLUE_VISIBLE_ASSIGNED_AT),
                **params,
            },
        )
        return bool(rows)

    def _clue_order_has_active_headquarters_lead(self, order_id: str, *, legacy_only: bool = False) -> bool:
        legacy_clause = "AND headquarters_lead.routing_mode IS NULL" if legacy_only else ""
        rows = self._execute(
            f"""
            SELECT 1
            FROM clue_master_leads headquarters_lead
            WHERE headquarters_lead.order_id = :order_id
              AND headquarters_lead.lifecycle_status = 'active'
              AND headquarters_lead.pool_location = 'headquarters_pool'
              {legacy_clause}
            LIMIT 1
            """,
            {"order_id": order_id},
        )
        return bool(rows)

    def _clue_order_product_visible(self, order_id: str) -> bool:
        visible_product_types = self._visible_product_types()
        if visible_product_types is None:
            return True
        rows = self._execute(
            f"""
            SELECT {self._clue_product_type_sql()} AS product_type
            FROM clue_center_orders c
            WHERE c.order_id = :order_id
            LIMIT 1
            """,
            {"order_id": order_id},
        )
        if not rows:
            return False
        product_type = _to_str(rows[0].get("product_type")).strip()
        return product_type in set(visible_product_types)

    def _detail_where(self, filters: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        clauses: list[str] = []
        params: dict[str, Any] = {}

        product_sql = self._product_filter_condition(
            self._commission_product_type_sql("settlement_order_details.sku_id", "settlement_order_details.product_type"),
            params,
            product_scope=_to_str(filters.get("product_scope"), "all"),
            product_type=_to_str(filters.get("product_type"), "all"),
            prefix="detail_product",
        )
        if product_sql:
            clauses.append(product_sql)

        for key in ("sale_store_id", "verify_store_id", "relation_type"):
            value = filters.get(key)
            if value:
                clauses.append(f"{key} = :{key}")
                params[key] = value

        for key in ("exclude_sale_store_id", "exclude_verify_store_id"):
            value = filters.get(key)
            if value:
                column = key.removeprefix("exclude_")
                clauses.append(f"({column} IS NULL OR {column} != :{key})")
                params[key] = value

        if filters.get("sale_month"):
            clauses.append(f"{self._month_expr('sale_time')} = :sale_month")
            params["sale_month"] = filters["sale_month"]

        if filters.get("verify_month"):
            clauses.append(
                f"verify_time IS NOT NULL AND {self._month_expr('verify_time')} = :verify_month"
            )
            params["verify_month"] = filters["verify_month"]

        for key in ("is_verified", "is_commissionable"):
            value = _optional_bool(filters.get(key))
            if value is not None:
                clauses.append(f"{key} = :{key}")
                params[key] = value

        query = _to_str(filters.get("q")).strip().lower()
        if query:
            clauses.append("(lower(order_id) LIKE :q OR lower(coupon_id) LIKE :q)")
            params["q"] = f"%{query}%"

        scope_store_ids = filters.get("scope_store_ids")
        if scope_store_ids is not None:
            placeholders, scope_params = _in_clause_params("detail_scope_store", scope_store_ids)
            if placeholders:
                clauses.append(
                    f"(sale_store_id IN ({placeholders}) OR verify_store_id IN ({placeholders}))"
                )
                params.update(scope_params)
            else:
                clauses.append("1 = 0")

        if not clauses:
            return "", params
        return "WHERE " + " AND ".join(f"({clause})" for clause in clauses), params

    def _clue_where(
        self, filters: dict[str, Any], *, include_round: bool,
        verification_store_fact: bool = False, search_round_store: bool = False,
    ) -> tuple[str, dict[str, Any]]:
        clauses: list[str] = []
        params: dict[str, Any] = {}
        if include_round:
            clauses.append("r.execution_mode = 'formal'")
            clauses.append("r.assigned_at >= :clue_min_assigned_at")
            params["clue_min_assigned_at"] = self._clue_query_datetime(CLUE_VISIBLE_ASSIGNED_AT)

        exact_filters = {
            "assigned_store_id": "r.assigned_store_id" if include_round else "c.assigned_store_id",
            "lead_status": "c.lead_status",
            "province": "c.assigned_province",
            "city": "c.assigned_city",
        }
        for key, column in exact_filters.items():
            value = _to_str(filters.get(key)).strip()
            if value and value != "all":
                clauses.append(f"{column} = :{key}")
                params[key] = value
        product = _to_str(filters.get("product_type")).strip()
        if product and product != "all":
            clauses.append(f"{self._clue_product_type_sql()} = :product_type")
            params["product_type"] = product
        visible_product_types = self._visible_product_types()
        if visible_product_types is not None:
            placeholders, visible_params = _in_clause_params(
                "clue_visible_product", visible_product_types
            )
            if placeholders:
                clauses.append(f"{self._clue_product_type_sql()} IN ({placeholders})")
                params.update(visible_params)
            else:
                clauses.append("1 = 0")

        store_display_status = _to_str(filters.get("store_display_status")).strip()
        if store_display_status and store_display_status != "all":
            clauses.append(
                f"{self._store_display_status_sql(include_round=include_round)} "
                "= :store_display_status"
            )
            params["store_display_status"] = store_display_status

        round_status = _to_str(filters.get("round_status")).strip()
        if round_status and round_status != "all":
            column = "r.round_status" if include_round else "c.current_round_status"
            clauses.append(f"{column} = :round_status")
            params["round_status"] = round_status

        verification_status = _to_str(filters.get("verification_status")).strip()
        if verification_store_fact and include_round and verification_status in {
            "unverified", "self_store_verified", "other_store_verified",
        }:
            params["clue_verification_cutoff"] = self._clue_query_datetime(datetime.now(timezone.utc))
            if verification_status == "self_store_verified":
                clauses.append(verification_exists_sql(self_store=True))
            elif verification_status == "other_store_verified":
                clauses.append(verification_exists_sql(self_store=False))
                clauses.append("NOT " + verification_exists_sql(self_store=True))
            else:
                clauses.append("NOT " + verification_exists_sql())
        elif verification_status and verification_status != "all":
            verified_at_column = "r.verified_at" if include_round else "c.verified_at"
            verification_prefix = "r" if include_round else "c"
            verified_store_column = f"{verification_prefix}.verified_store_id"
            assigned_store_column = f"{verification_prefix}.assigned_store_id"
            if verification_status == "unverified":
                clauses.append(f"{verified_at_column} IS NULL")
            elif not verification_store_fact and verification_status in (
                "self_store_verified", "other_store_verified",
            ):
                # Overview publications retain their existing scoring contract.
                # The contact list/export opt into actual store attribution.
                expected = "true" if verification_status == "self_store_verified" else "false"
                clauses.append(
                    f"{verified_at_column} IS NOT NULL "
                    f"AND {verification_prefix}.is_self_store_verified = {expected}"
                )
            elif verification_status == "self_store_verified":
                clauses.append(
                    f"{verified_at_column} IS NOT NULL "
                    f"AND NULLIF(TRIM({verified_store_column}), '') IS NOT NULL "
                    f"AND {verified_store_column} = {assigned_store_column}"
                )
            elif verification_status == "other_store_verified":
                clauses.append(
                    f"{verified_at_column} IS NOT NULL "
                    f"AND NULLIF(TRIM({verified_store_column}), '') IS NOT NULL "
                    f"AND NULLIF(TRIM({assigned_store_column}), '') IS NOT NULL "
                    f"AND {verified_store_column} <> {assigned_store_column}"
                )

        assigned_start = _parse_filter_datetime(filters.get("assigned_date_start"))
        if assigned_start is not None:
            column = "r.assigned_at" if include_round else "c.assigned_at"
            clauses.append(f"{column} >= :assigned_date_start")
            params["assigned_date_start"] = self._clue_query_datetime(assigned_start)

        assigned_end = _parse_filter_date_end(filters.get("assigned_date_end"))
        if assigned_end is not None:
            column = "r.assigned_at" if include_round else "c.assigned_at"
            clauses.append(f"{column} < :assigned_date_end")
            params["assigned_date_end"] = self._clue_query_datetime(assigned_end)

        query = _to_str(filters.get("q")).strip().lower()
        if query:
            if search_round_store:
                clauses.append(
                    "(lower(c.order_id) LIKE :q OR lower(r.assigned_store_name) LIKE :q "
                    "OR lower(r.assigned_store_id) LIKE :q OR r.assigned_store_id IN ("
                    "SELECT store_id FROM clue_store_display_names "
                    "WHERE lower(display_name) LIKE :q OR lower(source_name) LIKE :q))"
                )
            else:
                clauses.append("(lower(c.order_id) LIKE :q OR lower(c.assigned_store_name) LIKE :q)")
            params["q"] = f"%{query}%"

        phone = filters.get("phone")
        if phone:
            matched_orders = matching_phone_order_ids(self.session, phone)
            placeholders, phone_params = _in_clause_params("phone_match", matched_orders)
            clauses.append(f"c.order_id IN ({placeholders})" if placeholders else "1 = 0")
            params.update(phone_params)

        selected_store_ids = filters.get("assigned_store_ids")
        if selected_store_ids is not None:
            placeholders, selected_params = _in_clause_params("clue_selected_store", selected_store_ids)
            column = "r.assigned_store_id" if include_round else "c.assigned_store_id"
            clauses.append(f"{column} IN ({placeholders})" if placeholders else "1 = 0")
            params.update(selected_params)

        organization_store_ids = filters.get("organization_store_ids")
        if organization_store_ids is not None:
            placeholders, org_params = _in_clause_params("clue_org_store", organization_store_ids)
            column = "r.assigned_store_id" if include_round else "c.assigned_store_id"
            clauses.append(f"{column} IN ({placeholders})" if placeholders else "1 = 0")
            params.update(org_params)

        scope_store_ids = filters.get("scope_store_ids")
        if scope_store_ids is not None:
            order_ref = "r.order_id" if include_round else "c.order_id"
            clauses.append(
                "NOT EXISTS ("
                "SELECT 1 FROM clue_master_leads headquarters_lead "
                f"WHERE headquarters_lead.order_id = {order_ref} "
                "AND headquarters_lead.lifecycle_status = 'active' "
                "AND headquarters_lead.pool_location = 'headquarters_pool'"
                " AND headquarters_lead.routing_mode IS NULL"
                ")"
            )
            if include_round:
                placeholders, scope_params = _in_clause_params("clue_scope_store", scope_store_ids)
                if placeholders:
                    clauses.append(f"r.assigned_store_id IN ({placeholders})")
                    params.update(scope_params)
                else:
                    clauses.append("1 = 0")
            else:
                scope_sql = self._order_scope_exists_clause(scope_store_ids, order_ref="c.order_id")
                scope_sql = scope_sql.removeprefix(" AND ")
                if scope_sql:
                    clauses.append(scope_sql)
                    params.update(self._order_scope_params(scope_store_ids))

        if not clauses:
            return "", params
        if verification_store_fact and include_round and verification_status == "self_store_verified":
            # Ranking counts order/store responsibilities, not repeated rounds.
            # Keep the first matching round *inside the selected date/scope*.
            matching = " AND ".join(f"({clause})" for clause in clauses)
            matching = re.sub(r"\br\.", "responsibility_round.", matching)
            clauses.append(f"""NOT EXISTS (
                SELECT 1 FROM clue_assignment_rounds responsibility_round
                WHERE responsibility_round.order_id = r.order_id
                  AND responsibility_round.assigned_store_id = r.assigned_store_id
                  AND ({matching})
                  AND (responsibility_round.assigned_at < r.assigned_at
                    OR (responsibility_round.assigned_at = r.assigned_at
                      AND responsibility_round.assignment_round_id < r.assignment_round_id))
            )""")
        return "WHERE " + " AND ".join(f"({clause})" for clause in clauses), params

    def _clean_clue_round_row(
        self,
        row: dict[str, Any],
        *,
        actor: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        expires_at = _clue_utc_datetime(row.get("expires_at"))
        assignment_round_id = _to_str(row.get("assignment_round_id"))
        current_assignment_round_id = _to_str(row.get("current_assignment_round_id"))
        authoritative_round_id = (
            _to_str(row.get("master_current_assignment_round_id"))
            if row.get("routing_mode") is not None else current_assignment_round_id
        )
        is_current_round = bool(
            assignment_round_id
            and authoritative_round_id
            and assignment_round_id == authoritative_round_id
            and _to_str(row.get("round_status")) in CURRENT_OPERABLE_ROUND_STATUSES
        )
        return {
            "assignment_round_id": assignment_round_id,
            "order_id": _to_str(row.get("order_id")),
            "round_no": _to_int(row.get("round_no"), 1),
            "lead_status": _to_str(row.get("lead_status")),
            "order_current_status": _to_str(row.get("lead_status")),
            "store_display_status": self._store_display_status(row),
            "current_assignment_round_id": current_assignment_round_id or None,
            "current_round_no": _to_int(row.get("current_round_no"), 0),
            "current_round_status": _to_str(row.get("current_round_status")),
            "current_assigned_store_id": row.get("current_assigned_store_id"),
            "current_assigned_store_name": row.get("current_assigned_store_name"),
            "is_current_round": is_current_round,
            "can_operate_current_round": bool(
                actor and self._actor_can_operate_current_round(row, actor)
            ),
            "round_effective_status": "active" if is_current_round else "inactive",
            "round_status": _to_str(row.get("round_status")),
            "assigned_at": _clue_utc_datetime(row.get("assigned_at")),
            "expires_at": expires_at,
            "first_sla_expires_at": _clue_utc_datetime(row.get("first_sla_expires_at")),
            "protection_started_at": _clue_utc_datetime(row.get("protection_started_at")),
            "protection_expires_at": _clue_utc_datetime(row.get("protection_expires_at")),
            "auto_expiry_enabled": row.get("auto_expiry_enabled"),
            "first_follow_up_sla_hours": row.get("first_follow_up_sla_hours"),
            "protection_days": row.get("protection_days"),
            "appointment_at": _clue_utc_datetime(row.get("appointment_at")),
            "routing_mode": row.get("routing_mode"),
            "closed_at": _clue_utc_datetime(row.get("closed_at")),
            "terminal_reason": row.get("terminal_reason"),
            "can_delete_follow_up_records": bool(
                actor and row.get("routing_mode") is None
                and _to_str(row.get("execution_mode")) == BUSINESS_CLUE_EXECUTION_MODE
                and _to_str(actor.get("role")) in {"admin", "highest_admin"}
                and can_access_clue_store(actor, _to_str(row.get("assigned_store_id")))
            ),
            "remaining_reassign_seconds": _remaining_reassign_seconds(expires_at),
            "assigned_store_id": row.get("assigned_store_id"),
            "assigned_store_name": row.get("assigned_store_name"),
            "phone_masked": _to_str(row.get("phone_masked")),
            "product_name": row.get("product_name"),
            "product_type": row.get("product_type"),
            "author_nickname": row.get("author_nickname"),
            "followed_at": _clue_utc_datetime(row.get("followed_at")),
            "follow_result": _to_str(row.get("follow_result"), "pending"),
            "reassign_reason": row.get("reassign_reason"),
            "reassigned_at": _clue_utc_datetime(row.get("reassigned_at")),
            "verified_store_id": row.get("verified_store_id"),
            "verified_store_name": row.get("verified_store_name"),
            "verified_at": _clue_utc_datetime(row.get("verified_at")),
            "is_self_store_verified": _to_bool(row.get("is_self_store_verified")),
            "verification_summary": row.get("verification_summary"),
            "verification_facts": row.get("verification_facts") or [],
            "follow_counted_pre_verification_sync": _to_bool(row.get("follow_counted_pre_verification_sync")),
            "follow_24h_numerator": _to_int(row.get("follow_24h_numerator")),
            "follow_any_numerator": _to_int(row.get("follow_any_numerator")),
            "follow_denominator": _to_int(row.get("follow_denominator")),
            "verification_numerator": _to_int(row.get("verification_numerator")),
            "verification_denominator": _to_int(row.get("verification_denominator")),
        }

    def _store_display_status(self, row: dict[str, Any]) -> str:
        lead_status = _to_str(row.get("lead_status"))
        round_status = _to_str(row.get("round_status"))
        follow_result = _to_str(row.get("follow_result"), "pending")
        if lead_status == "converted":
            return "已核销"
        if lead_status == "refunded":
            return "已退款"
        if round_status == "expired_pending_reassign":
            return "超期失效"
        if follow_result == "request_store_change":
            return "客户要求换门店"
        if round_status == "failed_pending_reassign" or follow_result in {"lost", "failed"}:
            return "主动战败"
        if lead_status == "active" and round_status == "active_followed":
            return "已跟进"
        if lead_status == "active" and round_status == "active_unfollowed":
            return "待跟进"
        return "不可跟进"

    def _store_display_status_sql(self, *, include_round: bool) -> str:
        round_status_column = "r.round_status" if include_round else "c.current_round_status"
        follow_result_column = "r.follow_result" if include_round else "c.follow_result"
        return f"""
            CASE
                WHEN c.lead_status = 'converted' THEN '已核销'
                WHEN c.lead_status = 'refunded' THEN '已退款'
                WHEN {round_status_column} = 'expired_pending_reassign' THEN '超期失效'
                WHEN COALESCE({follow_result_column}, 'pending') = 'request_store_change'
                THEN '客户要求换门店'
                WHEN {round_status_column} = 'failed_pending_reassign'
                  OR COALESCE({follow_result_column}, 'pending') IN ('lost', 'failed')
                THEN '主动战败'
                WHEN c.lead_status = 'active'
                  AND {round_status_column} = 'active_followed'
                THEN '已跟进'
                WHEN c.lead_status = 'active'
                  AND {round_status_column} = 'active_unfollowed'
                THEN '待跟进'
                ELSE '不可跟进'
            END
        """

    def _clean_follow_up_record(self, row: dict[str, Any]) -> dict[str, Any]:
        return {
            "follow_up_record_id": _to_str(row.get("follow_up_record_id")),
            "order_id": _to_str(row.get("order_id")),
            "assignment_round_id": _to_str(row.get("assignment_round_id")),
            "round_no": _to_int(row.get("round_no"), 1),
            "assigned_store_id": row.get("assigned_store_id"),
            "follow_result": _to_str(row.get("follow_result")),
            "appointment_at": _clue_utc_datetime(row.get("appointment_at")),
            "note": row.get("note"),
            "operator_user_id": row.get("operator_user_id"),
            "operator_username": row.get("operator_username"),
            "created_at": _clue_utc_datetime(row.get("created_at")),
            "is_deleted": row.get("deleted_at") is not None,
            "deleted_at": _clue_utc_datetime(row.get("deleted_at")),
            "deleted_by_user_id": row.get("deleted_by_user_id"),
            "deleted_by_username": row.get("deleted_by_username"),
            "deletion_reason": row.get("deletion_reason"),
        }

    def _clean_job(self, row: dict[str, Any]) -> dict[str, Any]:
        metadata = row.get("metadata_json") or {}
        if isinstance(metadata, str):
            try:
                metadata = json.loads(metadata)
            except json.JSONDecodeError:
                metadata = {}
        return {
            "job_id": _to_str(row.get("job_id")),
            "job_name": _to_str(row.get("job_name")),
            "status": _to_str(row.get("status"), "failed"),
            "started_at": row.get("started_at"),
            "finished_at": row.get("finished_at"),
            "success_count": _to_int(row.get("success_count")),
            "failed_count": _to_int(row.get("failed_count")),
            "error_message": sanitize_error_message(row.get("error_message")),
            "metadata_json": metadata if isinstance(metadata, dict) else {},
        }

    def _clean_sku_rule_row(self, row: dict[str, Any]) -> dict[str, Any]:
        sku_id = _to_str(row.get("sku_id"))
        return {
            "sku_id": sku_id,
            "product_name": _to_str(row.get("product_name")),
            "product_scope": _to_str(row.get("product_scope")),
            "product_type": _to_str(row.get("product_type")),
            "commission_rate": _to_float(row.get("commission_rate")),
            "is_service_product": _to_bool(row.get("is_service_product")),
            "order_count": _to_int(row.get("order_count")),
            "verified_coupon_count": _to_int(row.get("verified_coupon_count")),
        }

    def _clean_non_commission_owner_account_row(self, row: dict[str, Any]) -> dict[str, Any]:
        return {
            "owner_account_name": _to_str(row.get("owner_account_name")),
            "normalized_owner_account_name": _to_str(row.get("normalized_owner_account_name")),
            "is_active": _to_bool(row.get("is_active")),
            "updated_at": row.get("updated_at"),
            "updated_by": row.get("updated_by"),
        }

    def _clean_ranking_row(self, rank: int, row: dict[str, Any]) -> dict[str, Any]:
        return {
            "rank": rank,
            "store_id": _to_str(row.get("store_id")),
            "store_name": _to_str(row.get("store_name")),
            "sales_order_count": _to_int(row.get("sales_order_count")),
            "self_sold_self_verified_count": _to_int(
                row.get("self_sold_self_verified_count")
            ),
            "self_sold_other_verified_count": _to_int(
                row.get("self_sold_other_verified_count")
            ),
            "other_sold_self_verified_count": _to_int(
                row.get("other_sold_self_verified_count")
            ),
            "self_verify_income_cent": _to_int(row.get("self_verify_income_cent")),
            "effective_commission_income_cent": _to_int(
                row.get("effective_commission_income_cent")
            ),
        }

    def _clean_metrics(self, row: dict[str, Any]) -> dict[str, Any]:
        return {
            "estimated_receivable_commission_cent": _to_int(
                row.get("estimated_receivable_commission_cent")
            ),
            "commissionable_total_cent": _to_int(
                row.get("commissionable_total_cent")
            ),
            "estimated_payable_commission_cent": _to_int(
                row.get("estimated_payable_commission_cent")
            ),
        }

    def _clean_receivable_row(self, row: dict[str, Any]) -> dict[str, Any]:
        return {
            "product_type": _to_str(row.get("product_type")),
            "verified_coupon_count": _to_int(row.get("verified_coupon_count")),
            "paid_amount_cent": _to_int(row.get("paid_amount_cent")),
            "commission_rate": _to_float(row.get("commission_rate")),
            "commissionable_total_cent": _to_int(
                row.get("commissionable_total_cent")
            ),
            "estimated_receivable_commission_cent": _to_int(
                row.get("estimated_receivable_commission_cent")
            ),
        }

    def _clean_payable_row(self, row: dict[str, Any]) -> dict[str, Any]:
        return {
            "product_type": _to_str(row.get("product_type")),
            "verified_coupon_count": _to_int(row.get("verified_coupon_count")),
            "paid_amount_cent": _to_int(row.get("paid_amount_cent")),
            "commission_rate": _to_float(row.get("commission_rate")),
            "payable_commission_cent": _to_int(row.get("payable_commission_cent")),
        }

    def _clean_non_commission_row(self, row: dict[str, Any]) -> dict[str, Any]:
        return {
            "product_type": _to_str(row.get("product_type")),
            "verified_coupon_count": _to_int(row.get("verified_coupon_count")),
            "paid_amount_cent": _to_int(row.get("paid_amount_cent")),
        }

    def _clean_order_row(self, row: dict[str, Any]) -> dict[str, Any]:
        return {
            "order_id": _to_str(row.get("order_id")),
            "coupon_id": _to_str(row.get("coupon_id")),
            "product_name": _to_str(row.get("product_name")),
            "sku_id": _to_str(row.get("sku_id")),
            "owner_account_id": _to_str(row.get("owner_account_id")),
            "owner_account_name": _to_str(row.get("owner_account_name")),
            "product_type": _to_str(row.get("product_type")),
            "sale_store_id": _to_str(row.get("sale_store_id")),
            "sale_store_name": _to_str(row.get("sale_store_name")),
            "sale_store_subject_name": _to_str(row.get("sale_store_subject_name")),
            "sale_time": row.get("sale_time"),
            "is_verified": _to_bool(row.get("is_verified")),
            "verify_store_id": _to_str(row.get("verify_store_id")),
            "verify_store_name": _to_str(row.get("verify_store_name")),
            "verify_store_subject_name": _to_str(row.get("verify_store_subject_name")),
            "verify_time": row.get("verify_time"),
            "relation_type": _to_str(row.get("relation_type")),
            "is_commissionable": _optional_bool(row.get("is_commissionable")),
            "is_refund_excluded": _to_bool(row.get("is_refund_excluded")),
            "paid_amount_cent": _to_int(row.get("paid_amount_cent")),
            "commission_rate": _to_float(row.get("commission_rate")),
            "receivable_commission_cent": _to_int(
                row.get("receivable_commission_cent")
            ),
            "payable_commission_cent": _to_int(row.get("payable_commission_cent")),
        }
