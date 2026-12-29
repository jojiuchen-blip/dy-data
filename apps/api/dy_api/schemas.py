from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator


class ApiMeta(BaseModel):
    generated_at: datetime
    source: str


class ApiDefinition(BaseModel):
    key: str
    label: str
    description: str


class ApiEnvelope(BaseModel):
    data: Any
    definitions: list[ApiDefinition] = Field(default_factory=list)
    meta: ApiMeta


class LoginRequest(BaseModel):
    username: str
    password: str


class AdminUser(BaseModel):
    username: str
    user_id: str | None = None
    display_name: str | None = None
    role: str = "admin"
    status: str = "active"
    is_initialized: bool = True
    store_ids: list[str] = Field(default_factory=list)
    store_scope_mode: Literal["all", "specified", "none"] = "all"
    page_keys: list[str] = Field(default_factory=list)
    is_highest_admin: bool = False
    can_manage_accounts: bool = False
    can_manage_global_settings: bool = False


class CliDeviceStartResponse(BaseModel):
    device_code: str
    user_code: str
    verification_uri: str
    verification_uri_complete: str
    expires_in: Literal[600] = 600
    interval: Literal[3] = 3


class CliFollowUpMetrics(BaseModel):
    total_count: int = 0
    pending_count: int = 0
    followed_count: int = 0
    other_status_count: int = 0
    action_followed_count: int = 0
    effective_followed_count: int = 0
    system_follow_up_rate: float = 0
    action_follow_rate: float = 0


class CliFollowUpData(CliFollowUpMetrics):
    store_id: str
    store_name: str


class CliDeviceApproveRequest(BaseModel):
    user_code: str

    @field_validator("user_code")
    def normalize_user_code(cls, value: str) -> str:
        normalized = "".join(value.split()).upper()
        if not normalized:
            raise ValueError("user_code is required")
        return normalized


class CliDeviceTokenRequest(BaseModel):
    device_code: str

    @field_validator("device_code")
    def non_empty_device_code(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("device_code is required")
        return normalized


class CliRefreshTokenRequest(BaseModel):
    refresh_token: str

    @field_validator("refresh_token")
    def non_empty_refresh_token(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("refresh_token is required")
        return normalized


class CliTokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: Literal["Bearer"] = "Bearer"
    scope: Literal["cli:read"] = "cli:read"
    expires_in: Literal[1800] = 1800
    access_token_expires_at: datetime


class CliAuthorizationStatusResponse(BaseModel):
    status: Literal["authorization_pending", "approved", "revoked"]


class CliDeviceApproveResponse(BaseModel):
    user_code: str
    status: Literal["approved"]
    expires_at: datetime


class AccountActivationIdentityRequest(BaseModel):
    external_account_id: str

    poi_id: str

    @field_validator("external_account_id", "poi_id")
    def non_empty_activation_identity(cls, value: str) -> str:
        value = " ".join(value.strip().split())
        if not value:
            raise ValueError("value is required")
        return value


class AccountActivationStatusData(BaseModel):
    status: Literal["invalid", "activated", "ready"]
    reason_code: Literal[
        "identity_not_matched", "store_disabled", "account_disabled",
        "account_type_unsupported", "certification_not_successful",
        "verification_unavailable",
    ] | None = None
    certification_status: str | None = None


class AccountInitializeRequest(AccountActivationIdentityRequest):
    username: str
    password: str
    password_confirm: str

    @field_validator("username")
    def valid_account_username(cls, value: str) -> str:
        value = " ".join(value.strip().split())
        if not value:
            raise ValueError("value is required")
        if not value.isascii() or not value.isalnum():
            raise ValueError("username must contain only letters and numbers")
        return value

    @field_validator("password", "password_confirm")
    def non_empty_activation_password(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("password is required")
        return value


class AccountPasswordResetRequest(AccountActivationIdentityRequest):
    password: str
    password_confirm: str

    @field_validator("password", "password_confirm")
    def non_empty_reset_password(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("password is required")
        return value


class AccountStoreScopeRow(BaseModel):
    store_id: str
    store_name: str = ""


class AccountRow(BaseModel):
    org_scope: dict[str, str] | None = None
    user_id: str
    username: str
    external_account_id: str | None = None
    display_name: str
    role: Literal["admin", "store"] = "store"
    status: Literal["active", "disabled"] = "active"
    store_scope_mode: Literal["all", "specified", "none"] = "specified"
    is_initialized: bool = False
    stores: list[AccountStoreScopeRow] = Field(default_factory=list)
    default_page_keys: list[str] = Field(default_factory=list)
    extra_allow: list[str] = Field(default_factory=list)
    extra_deny: list[str] = Field(default_factory=list)
    effective_page_keys: list[str] = Field(default_factory=list)
    inherits_role_defaults: bool = True
    created_at: datetime | None = None
    updated_at: datetime | None = None


class AccountListData(BaseModel):
    rows: list[AccountRow]


class UnactivatedStoreAccountRow(BaseModel):
    store_id: str
    store_name: str = ""
    certified_subject_name: str = ""
    account_ids: list[str] = Field(default_factory=list)
    poi_ids: list[str] = Field(default_factory=list)
    poi_names: list[str] = Field(default_factory=list)


class UnactivatedStoreAccountListData(BaseModel):
    rows: list[UnactivatedStoreAccountRow]


class AccountUpsertRequest(BaseModel):
    org_scope: dict[str, str] | None = None
    username: str | None = None
    display_name: str
    role: Literal["admin", "store"] = "store"
    status: Literal["active", "disabled"] = "active"
    store_scope_mode: Literal["all", "specified", "none"] = "specified"
    external_account_id: str | None = None
    store_ids: list[str] = Field(default_factory=list)
    password: str | None = None
    password_confirm: str | None = None

    @field_validator("username")
    def optional_username(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = " ".join(value.strip().split())
        if not value:
            return None
        return value

    @field_validator("display_name")
    def non_empty_user_input(cls, value: str) -> str:
        value = " ".join(value.strip().split())
        if not value:
            raise ValueError("value is required")
        return value


class AccountPasswordUpdateRequest(BaseModel):
    password: str
    password_confirm: str

    @field_validator("password", "password_confirm")
    def non_empty_password_input(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("password is required")
        return value


class AccountPagePermissionUpdateRequest(BaseModel):
    extra_allow: list[str] = Field(default_factory=list)
    extra_deny: list[str] = Field(default_factory=list)


class RolePagePermissionUpdateRequest(BaseModel):
    page_keys: list[str] = Field(default_factory=list)
    confirmed: bool = False


class AccessPageRow(BaseModel):
    page_key: str
    page_name: str
    module_name: str
    route_patterns: list[str] = Field(default_factory=list)


class AccessControlData(BaseModel):
    pages: list[AccessPageRow]
    role_permissions: dict[str, list[str]]


class RolePermissionImpactData(BaseModel):
    role: Literal["admin", "store"]
    page_keys: list[str]
    inheriting_user_count: int
    customized_user_count: int


class AccountPermissionAuditRow(BaseModel):
    audit_id: str
    action: str
    result: Literal["success", "failed"] = "success"
    actor_user_id: str | None = None
    actor_username: str
    actor_role: str
    target_user_id: str | None = None
    target_username: str | None = None
    before: dict[str, Any] = Field(default_factory=dict)
    after: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class AccountPermissionAuditListData(BaseModel):
    rows: list[AccountPermissionAuditRow]


FeedbackCategory = Literal["experience", "data", "feature", "other"]


class FeedbackSubmissionRequest(BaseModel):
    category: FeedbackCategory = "experience"
    content: str = Field(min_length=1, max_length=2000)
    contact: str | None = Field(default=None, max_length=120)
    page_path: str | None = Field(default=None, max_length=240)

    @field_validator("content")
    def normalize_content(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("content is required")
        return value

    @field_validator("contact", "page_path")
    def normalize_optional_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = " ".join(value.strip().split())
        return value or None


class FeedbackSubmissionResponseData(BaseModel):
    feedback_id: str
    category: FeedbackCategory
    status: Literal["new"] = "new"
    created_at: datetime


FeedbackStatus = Literal["new", "reviewed", "resolved", "ignored"]


class FeedbackRow(BaseModel):
    feedback_id: str
    category: FeedbackCategory
    content: str
    contact: str | None = None
    page_path: str | None = None
    user_id: str | None = None
    username: str | None = None
    user_role: str | None = None
    status: FeedbackStatus
    created_at: datetime


class FeedbackListData(BaseModel):
    rows: list[FeedbackRow]
    pagination: "Pagination"
    status_counts: dict[str, int] = Field(default_factory=dict)


class FeedbackStatusUpdateRequest(BaseModel):
    status: FeedbackStatus


class SkuRuleRow(BaseModel):
    sku_id: str
    product_name: str = ""
    product_scope: str = ""
    product_type: str = ""
    commission_rate: float = 0
    is_service_product: bool = True
    order_count: int = 0
    verified_coupon_count: int = 0


class SkuRuleListData(BaseModel):
    rows: list[SkuRuleRow]
    pagination: "Pagination"


class SkuRuleLookupRequest(BaseModel):
    sku_ids: list[str] = Field(max_length=500)

    @field_validator("sku_ids")
    def normalize_sku_ids(cls, values: list[str]) -> list[str]:
        return [value.strip() for value in values if value.strip()]


class SkuRuleLookupData(BaseModel):
    rows: list[SkuRuleRow]
    missing_sku_ids: list[str] = Field(default_factory=list)
    duplicate_sku_ids: list[str] = Field(default_factory=list)


class SkuRuleInput(BaseModel):
    sku_id: str
    product_scope: str = ""
    product_type: str
    commission_rate: float = Field(ge=0, le=1)
    is_service_product: bool = True

    @field_validator("product_type")
    @classmethod
    def require_real_product_type(cls, value: str) -> str:
        value = " ".join(value.split())
        if not value or len(value) > 128 or value.casefold() in {"all", "unknown", "keep"}:
            raise ValueError("请填写有效商品类型，不能使用 all、unknown 或 KEEP")
        return value


class SkuRuleBulkUpdateRequest(BaseModel):
    rules: list[SkuRuleInput]


class SkuRuleBulkUpdateResult(BaseModel):
    updated_count: int
    job_id: str | None = None
    rebuild_status: Literal["not_required", "queued", "running", "success", "failed", "scheduled_monthly"] = "queued"
    settlement_detail_count: int | None = None
    settlement_monthly_count: int | None = None


class NonCommissionOwnerAccountRow(BaseModel):
    owner_account_name: str
    normalized_owner_account_name: str
    is_active: bool = True
    updated_at: datetime | None = None
    updated_by: str | None = None


class NonCommissionOwnerAccountInput(BaseModel):
    owner_account_name: str

    @field_validator("owner_account_name")
    def normalize_owner_account_name_input(cls, value: str) -> str:
        return value.strip()


class NonCommissionOwnerAccountListData(BaseModel):
    rows: list[NonCommissionOwnerAccountRow]


class NonCommissionOwnerAccountBulkUpdateRequest(BaseModel):
    accounts: list[NonCommissionOwnerAccountInput] = Field(default_factory=list, max_length=500)


class NonCommissionOwnerAccountBulkUpdateResult(BaseModel):
    rows: list[NonCommissionOwnerAccountRow]
    updated_count: int
    job_id: str
    rebuild_status: Literal["queued", "running", "success", "failed", "scheduled_monthly"] = "queued"


class CommissionRuleSkuSummaryRow(BaseModel):
    sku_id: str
    product_name: str = ""
    commission_rate: float = 0


class CommissionRulesSummaryData(BaseModel):
    non_commission_owner_accounts: list[str] = Field(default_factory=list)
    commission_skus: list[CommissionRuleSkuSummaryRow] = Field(default_factory=list)


class StoreOption(BaseModel):
    store_id: str
    store_name: str


class JobRun(BaseModel):
    job_id: str
    job_name: str
    status: Literal[
        "pending",
        "queued",
        "running",
        "retry_wait",
        "success",
        "partial",
        "failed",
        "cancelled",
    ]
    started_at: datetime | None = None
    finished_at: datetime | None = None
    success_count: int = 0
    failed_count: int = 0
    error_message: str | None = None
    metadata_json: dict[str, Any] = Field(default_factory=dict)


class SyncConfigData(BaseModel):
    history_start: str
    history_end: str = ""
    history_chunk_days: int = Field(ge=1, le=31)
    rolling_days: int = Field(ge=1, le=180)
    interval_seconds: int = Field(ge=300, le=604800)
    auto_sync_enabled: bool = True
    backfill_skip_completed: bool = True


class SyncConfigUpdate(BaseModel):
    history_start: str | None = None
    history_end: str | None = None
    history_chunk_days: int | None = Field(default=None, ge=1, le=31)
    rolling_days: int | None = Field(default=None, ge=1, le=180)
    interval_seconds: int | None = Field(default=None, ge=300, le=604800)
    auto_sync_enabled: bool | None = None
    backfill_skip_completed: bool | None = None


class SyncWindowData(BaseModel):
    start: str
    end: str
    timezone: str


class SyncProgressData(BaseModel):
    total_windows: int = 0
    completed_windows: int = 0
    running_jobs: int = 0
    failed_jobs: int = 0
    latest_completed_window: SyncWindowData | None = None


class SyncScheduleData(BaseModel):
    auto_sync_enabled: bool = True
    latest_successful_sync_at: datetime | None = None
    next_scheduled_sync_at: datetime | None = None


class SyncWorkerStatusData(BaseModel):
    mode: str = "collect_and_settle"
    auto_sync_enabled: bool = True
    interval_seconds: int = 86400
    rolling_days: int = 30
    history_chunk_days: int = 1
    run_on_start: bool = True
    run_once: bool = False
    chunk_max_attempts: int = 2
    disabled_poll_seconds: int = 60
    active_job: JobRun | None = None
    latest_success: JobRun | None = None
    latest_failure: JobRun | None = None
    next_scheduled_sync_at: datetime | None = None


class SyncResourceGuardData(BaseModel):
    """Latest resource decision declared by the worker resource monitor."""

    state: Literal[
        "normal",
        "constrained",
        "protected",
        "recovering",
        "unknown",
        "disabled",
    ] = "unknown"
    reasons: list[str] = Field(default_factory=list)
    allow_daily: bool = False
    allow_history: bool = False
    since: datetime | None = None
    duration_seconds: float = Field(default=0, ge=0)
    recovery_condition: str = ""
    sampled_at: datetime | None = None
    host_available_bytes: int | None = Field(default=None, ge=0)
    cgroup_used_ratio: float | None = Field(default=None, ge=0)
    swap_used_bytes: int | None = Field(default=None, ge=0)
    swap_activity_bytes_per_second: int | None = Field(default=None, ge=0)


class SyncDailyBatchData(BaseModel):
    """Freshness of the priority scheduler's all-domain daily publication."""

    business_date: date | None = None
    target: str = "all"
    status: Literal[
        "not_applicable",
        "missing",
        "incomplete",
        "pending",
        "queued",
        "running",
        "retry_wait",
        "success",
        "partial",
        "failed",
        "cancelled",
        "unknown",
    ] = "unknown"
    job_id: str | None = None
    scheduled_at: datetime | None = None
    deadline_at: datetime | None = None
    completed_at: datetime | None = None
    is_overdue: bool = False
    deadline_local_time: str = "06:00"
    deadline_configurable: bool = True
    incomplete_task_types: list[str] = Field(default_factory=list)


class SyncFreshnessData(BaseModel):
    """JobRun-backed sync freshness facts shown in the admin console."""

    latest_successful_sync_at: datetime | None = None
    latest_successful_sync_job_id: str | None = None
    latest_successful_sync_job_name: str | None = None
    latest_successful_sync_business_date: date | None = None
    latest_successful_sync_window_start: datetime | None = None
    latest_successful_sync_window_end: datetime | None = None
    latest_completed_business_date: date | None = None
    daily_batch: SyncDailyBatchData | None = None


class SyncAdminData(BaseModel):
    config: SyncConfigData
    progress: SyncProgressData
    schedule: SyncScheduleData
    worker_status: SyncWorkerStatusData
    jobs: list[JobRun] = Field(default_factory=list)
    resource_guard: SyncResourceGuardData | None = None
    sync_freshness: SyncFreshnessData | None = None


class AdminOperationCreateJobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start: date
    end: date
    target: Literal["all", "settlement", "clue_center", "backend_aweme_export"]
    reason: str = Field(min_length=1, max_length=512)

    @field_validator("reason")
    @classmethod
    def normalize_create_reason(cls, value: str) -> str:
        normalized = " ".join(value.strip().split())
        if not normalized:
            raise ValueError("reason is required")
        return normalized


class AdminControlIntentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=1, max_length=512)

    @field_validator("reason")
    @classmethod
    def normalize_control_reason(cls, value: str) -> str:
        normalized = " ".join(value.strip().split())
        if not normalized:
            raise ValueError("reason is required")
        return normalized


class AdminOpsCommandRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    command_type: Literal["restart"]
    target_component: Literal["worker", "browser"]
    reason: str = Field(min_length=1, max_length=512)
    confirmed: bool
    related_job_id: str | None = Field(default=None, min_length=1, max_length=512)

    @field_validator("reason")
    @classmethod
    def normalize_command_reason(cls, value: str) -> str:
        normalized = " ".join(value.strip().split())
        if not normalized:
            raise ValueError("reason is required")
        return normalized


class ProductSyncRunRequest(BaseModel):
    mode: Literal["INCREMENTAL", "FULL"]
    reason: str = Field(min_length=1, max_length=512)

    @field_validator("reason")
    @classmethod
    def normalize_reason(cls, value: str) -> str:
        normalized = " ".join(value.strip().split())
        if not normalized:
            raise ValueError("reason is required")
        return normalized


class SkuProductManualFieldsRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    # Compatibility input only. Ordinary classification never changes the
    # internal scope used by the independent Douyin ranking.
    product_scope: str | None = Field(default=None, alias="productScope")
    product_type: str | None = Field(
        default=None, alias="productType", min_length=1, max_length=128
    )
    is_service_product: bool | None = Field(default=None, alias="isServiceProduct")

    @field_validator("product_type")
    @classmethod
    def normalize_product_dimension(cls, value: str | None) -> str | None:
        if value is None:
            raise ValueError("product type cannot be null")
        normalized = " ".join(value.strip().split())
        if not normalized:
            raise ValueError("value is required")
        if normalized.casefold() in {"all", "unknown", "keep"}:
            raise ValueError("reserved product dimension value is not allowed")
        return normalized

    @model_validator(mode="after")
    def require_manual_field(self):
        manual_fields = {"product_type", "is_service_product"}
        if not self.model_fields_set.intersection(manual_fields):
            raise ValueError("至少需要商品类型或服务类标记；产品范围仅兼容接收，不再支持修改")
        return self


class SkuProductManualUpdateRequest(SkuProductManualFieldsRequest):
    expected_manual_modified_at: datetime | None = Field(
        alias="expectedManualModifiedAt"
    )


class SkuProductBulkUpdateRequest(SkuProductManualFieldsRequest):
    sku_ids: list[str] = Field(alias="skuIds", min_length=1, max_length=5000)

    @field_validator("sku_ids")
    @classmethod
    def normalize_sku_ids(cls, value: list[str]) -> list[str]:
        normalized = [sku_id.strip() for sku_id in value]
        if any(not sku_id for sku_id in normalized):
            raise ValueError("skuIds cannot contain blank values")
        if len(set(normalized)) != len(normalized):
            raise ValueError("skuIds cannot contain duplicates")
        return normalized


class SkuFeeRuleCreateRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    sku_id: str = Field(alias="skuId", min_length=1, max_length=128)
    promotion_service_fee_rate: Decimal = Field(alias="promotionServiceFeeRate")
    management_service_fee_rate: Decimal = Field(alias="managementServiceFeeRate")
    effective_date: date = Field(alias="effectiveDate")
    rule_status: Literal["ACTIVE", "INACTIVE"] = Field(alias="ruleStatus")
    change_reason: str = Field(alias="changeReason", min_length=1, max_length=512)

    @field_validator("promotion_service_fee_rate", "management_service_fee_rate")
    @classmethod
    def validate_fee_rate(cls, value: Decimal) -> Decimal:
        if value < 0 or value > 1:
            raise ValueError("fee rate must be between 0 and 1")
        if max(0, -value.as_tuple().exponent) > 6:
            raise ValueError("fee rate supports at most six decimal places")
        return value

    @field_validator("sku_id", "change_reason")
    @classmethod
    def normalize_fee_text(cls, value: str) -> str:
        normalized = " ".join(value.strip().split())
        if not normalized:
            raise ValueError("value is required")
        return normalized


class SkuFeeRuleImportCommitRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    change_reason: str = Field(alias="changeReason", min_length=1, max_length=512)

    @field_validator("change_reason")
    @classmethod
    def normalize_import_reason(cls, value: str) -> str:
        normalized = " ".join(value.strip().split())
        if not normalized:
            raise ValueError("changeReason is required")
        return normalized


class SkuFeeRuleRebuildRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    updated_rule_count: int = Field(
        default=0,
        alias="updatedRuleCount",
        ge=0,
        le=5000,
    )


class SettlementScopeRuleCreateRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    effective_month: str = Field(
        alias="effectiveMonth", pattern=r"^\d{4}-(0[1-9]|1[0-2])$"
    )
    owner_account_id: str = Field(alias="ownerAccountId", min_length=1, max_length=128)
    allowed_sale_channels: list[Literal["LIVE", "SHORT_VIDEO"]] = Field(
        alias="allowedSaleChannels", min_length=1, max_length=2
    )
    is_active: bool = Field(default=True, alias="isActive", strict=True)
    change_reason: str = Field(alias="changeReason", min_length=1, max_length=512)

    @field_validator("allowed_sale_channels", mode="before")
    @classmethod
    def deduplicate_sale_channels(
        cls, value: Any
    ) -> Any:
        if isinstance(value, list):
            return list(dict.fromkeys(value))
        return value

    @field_validator("owner_account_id", "change_reason")
    @classmethod
    def normalize_scope_text(cls, value: str) -> str:
        normalized = " ".join(value.strip().split())
        if not normalized:
            raise ValueError("value is required")
        return normalized


class ManualSyncRequest(BaseModel):
    target: Literal[
        "all",
        "orders",
        "verify_records",
        "shop_pois",
        "aweme_bindings",
        "backend_aweme_export",
        "settlement",
    ]
    days: int | None = Field(default=None, ge=1, le=180)
    start: datetime | None = None
    end: datetime | None = None


class ManualSyncResult(BaseModel):
    job_id: str
    target: str
    window: SyncWindowData


class FilterMetadata(BaseModel):
    stores: list[StoreOption]
    product_scopes: list[str] = Field(default_factory=list)
    product_scope_type_map: dict[str, list[str]] = Field(default_factory=dict)
    product_types: list[str]
    default_product_type: str = "all"
    sale_months: list[str]
    verify_months: list[str]


class ClueFilterMetadata(BaseModel):
    assigned_stores: list[StoreOption]
    assigned_provinces: list[str]
    assigned_cities: list[str]
    product_types: list[str]
    default_product_type: str = "all"
    lead_statuses: list[str]
    round_statuses: list[str]
    verification_statuses: list[str]


class ClueStoreOptionsData(BaseModel):
    stores: list[StoreOption]


class ClueOrganizationOption(BaseModel):
    value: str
    label: str


class ClueOrganizationOptionsData(BaseModel):
    options: list[ClueOrganizationOption]


class ClueOverviewMetrics(BaseModel):
    total_clues: int = 0
    active_clues: int = 0
    follow_rate: float = 0
    follow_success_rate: float = 0
    verified_count: int = 0
    self_store_verify_rate: float = 0
    pending_reassign_count: int = 0
    follow_24h_rate: float | None = None
    follow_any_rate: float | None = None
    verification_rate: float | None = None
    linked_verification_rate: float | None = None
    linked_verification_numerator: int | None = None
    self_store_verification_count: int | None = None
    follow_24h_numerator: int | None = None
    follow_any_numerator: int | None = None
    follow_denominator: int | None = None
    verification_numerator: int | None = None
    verification_denominator: int | None = None
    received_task_count: int | None = None


class ClueVerificationFact(BaseModel):
    verify_id: str
    verified_at: datetime
    verified_store_id: str | None = None
    verified_store_name: str | None = None
    assignment_round_id: str
    effective_assignment_round_id: str | None = None
    credited_assignment_round_id: str | None = None
    is_cross_store: bool
    is_after_close: bool
    had_valid_follow_before_verify: bool
    counts_for_store_verification_rate: bool
    is_back_credit: bool


class ClueAssignmentRoundRow(BaseModel):
    assignment_round_id: str
    order_id: str
    round_no: int = 1
    lead_status: str
    order_current_status: str = ""
    store_display_status: str = ""
    current_assignment_round_id: str | None = None
    current_round_no: int = 0
    current_round_status: str = ""
    current_assigned_store_id: str | None = None
    current_assigned_store_name: str | None = None
    is_current_round: bool = False
    can_operate_current_round: bool = False
    routing_mode: Literal["flow", "direct", "original"] | None = None
    can_delete_follow_up_records: bool = False
    round_effective_status: Literal["active", "inactive"] = "inactive"
    round_status: str
    closed_at: datetime | None = None
    terminal_reason: str | None = None
    assigned_at: datetime | None = None
    expires_at: datetime | None = None
    first_sla_expires_at: datetime | None = None
    protection_started_at: datetime | None = None
    protection_expires_at: datetime | None = None
    auto_expiry_enabled: bool | None = None
    first_follow_up_sla_hours: int | None = None
    protection_days: int | None = None
    remaining_reassign_seconds: int | None = None
    assigned_store_id: str | None = None
    assigned_store_name: str | None = None
    phone_masked: str = ""
    product_name: str | None = None
    product_type: str | None = None
    author_nickname: str | None = None
    followed_at: datetime | None = None
    appointment_at: datetime | None = None
    follow_result: str
    reassign_reason: str | None = None
    reassigned_at: datetime | None = None
    verified_store_id: str | None = None
    verified_store_name: str | None = None
    verified_at: datetime | None = None
    is_self_store_verified: bool = False
    verification_summary: str | None = None
    verification_facts: list[ClueVerificationFact] = Field(default_factory=list)
    follow_counted_pre_verification_sync: bool = False
    follow_24h_numerator: int = 0
    follow_any_numerator: int = 0
    follow_denominator: int = 0
    verification_numerator: int = 0
    verification_denominator: int = 0


class ClueAssignmentRoundData(BaseModel):
    rows: list[ClueAssignmentRoundRow]
    pagination: "Pagination"


class ClueFollowUpRequest(BaseModel):
    assignment_round_id: str
    follow_result: Literal["appointment", "further_follow_up", "lost", "unreachable", "request_store_change"]
    note: str | None = None
    appointment_at: AwareDatetime | None = None

    @field_validator("assignment_round_id")
    def non_empty_assignment_round_id(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("assignment_round_id is required")
        return value

    @field_validator("note")
    def normalize_note(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None


class ClueFollowUpRecordRow(BaseModel):
    follow_up_record_id: str
    order_id: str
    assignment_round_id: str
    round_no: int
    assigned_store_id: str | None = None
    follow_result: Literal[
        "appointment",
        "further_follow_up",
        "lost",
        "unreachable",
        "request_store_change",
        "continue_following",
        "success",
        "failed",
    ]
    note: str | None = None
    appointment_at: datetime | None = None
    operator_user_id: str | None = None
    operator_username: str | None = None
    created_at: datetime
    is_deleted: bool = False
    deleted_at: datetime | None = None
    deleted_by_user_id: str | None = None
    deleted_by_username: str | None = None
    deletion_reason: str | None = None


class ClueFollowUpResponseData(ClueFollowUpRecordRow):
    round_status: str | None = None
    round_expires_at: datetime | None = None


class ClueOrderDetailData(BaseModel):
    order_id: str
    order_created_at: datetime | None = None
    canonical_clue_id: str | None = None
    lead_status: str
    phone_masked: str = ""
    product_id: str | None = None
    product_name: str | None = None
    product_type: str | None = None
    author_nickname: str | None = None
    assigned_city: str | None = None
    assigned_province: str | None = None
    rounds: list[ClueAssignmentRoundRow] = Field(default_factory=list)
    follow_up_records: list[ClueFollowUpRecordRow] = Field(default_factory=list)


class CluePhoneRevealData(BaseModel):
    order_id: str
    phone: str
    phone_masked: str


class ProductTypeVisibilityData(BaseModel):
    enabled: bool = False
    visible_product_scopes: list[str] = Field(default_factory=list)
    visible_product_types: list[str] = Field(default_factory=list)
    default_product_type: str = "all"
    available_product_scopes: list[str] = Field(default_factory=list)
    available_product_types: list[str] = Field(default_factory=list)
    product_scope_type_map: dict[str, list[str]] = Field(default_factory=dict)
    updated_at: datetime | None = None
    updated_by: str | None = None


class ProductTypeVisibilityUpdate(BaseModel):
    enabled: bool = False
    visible_product_scopes: list[str] = Field(default_factory=list, max_length=100)
    visible_product_types: list[str] = Field(default_factory=list, max_length=100)
    default_product_type: str = "all"

    @field_validator("visible_product_scopes", "visible_product_types")
    def normalize_product_values(cls, values: list[str]) -> list[str]:
        normalized: list[str] = []
        seen: set[str] = set()
        for value in values:
            product_value = " ".join(str(value).strip().split())
            if not product_value or product_value == "all" or product_value in seen:
                continue
            normalized.append(product_value)
            seen.add(product_value)
        return normalized

    @field_validator("default_product_type")
    def normalize_default_product_type(cls, value: str) -> str:
        product_type = " ".join(str(value).strip().split())
        return product_type or "all"


class StoreRankingRow(BaseModel):
    rank: int
    store_id: str
    store_name: str
    sales_order_count: int = 0
    self_sold_self_verified_count: int = 0
    self_sold_other_verified_count: int = 0
    other_sold_self_verified_count: int = 0
    self_verify_income_cent: int = 0
    effective_commission_income_cent: int = 0


class StoreRankingTotals(BaseModel):
    sales_order_count: int = 0
    self_verify_income_cent: int = 0
    effective_commission_income_cent: int = 0


class StoreRankingData(BaseModel):
    month: str
    product_scope: str = "all"
    product_type: str
    limit: int
    totals: StoreRankingTotals
    rows: list[StoreRankingRow]


class SettlementMetrics(BaseModel):
    estimated_receivable_commission_cent: int = 0
    commissionable_total_cent: int = 0
    estimated_payable_commission_cent: int = 0


class ReceivableCommissionRow(BaseModel):
    product_type: str
    verified_coupon_count: int = 0
    paid_amount_cent: int = 0
    commission_rate: float = 0
    commissionable_total_cent: int = 0
    estimated_receivable_commission_cent: int = 0


class PayableCommissionRow(BaseModel):
    product_type: str
    verified_coupon_count: int = 0
    paid_amount_cent: int = 0
    commission_rate: float = 0
    payable_commission_cent: int = 0


class NonCommissionOrderRow(BaseModel):
    product_type: str
    verified_coupon_count: int = 0
    paid_amount_cent: int = 0


class SettlementTables(BaseModel):
    receivable_commissions: list[ReceivableCommissionRow] = Field(default_factory=list)
    payable_commissions: list[PayableCommissionRow] = Field(default_factory=list)
    non_commission_orders: list[NonCommissionOrderRow] = Field(default_factory=list)


class MonthlySettlementData(BaseModel):
    store: StoreOption
    month: str
    product_scope: str = "all"
    product_type: str
    metrics: SettlementMetrics
    tables: SettlementTables


class OrderDetailRow(BaseModel):
    order_id: str
    coupon_id: str
    product_name: str = ""
    sku_id: str
    owner_account_id: str
    owner_account_name: str
    product_type: str
    sale_store_id: str
    sale_store_name: str
    sale_store_subject_name: str = ""
    sale_time: datetime | None = None
    is_verified: bool
    verify_store_id: str = ""
    verify_store_name: str = ""
    verify_store_subject_name: str = ""
    verify_time: datetime | None = None
    relation_type: Literal["same_store", "cross_store", "unverified", "unknown", ""]
    is_commissionable: bool | None = None
    is_refund_excluded: bool = False
    paid_amount_cent: int = 0
    commission_rate: float = 0
    receivable_commission_cent: int = 0
    payable_commission_cent: int = 0


class Pagination(BaseModel):
    page: int
    page_size: int
    total: int
    total_pages: int


class ClueMasterLeadRow(BaseModel):
    canonical_clue_id: str | None = None
    order_id: str | None = None
    raw_order_status: str | None = None
    normalized_order_status: str
    lifecycle_status: str
    pool_location: str | None = None
    allocation_state: str
    current_assignment_round_id: str | None = None
    allocation_cycle_id: str | None = None
    ended_without_assignment: bool = False
    closed_at: datetime | None = None
    closed_reason: str | None = None
    first_seen_at: datetime | None = None
    last_seen_at: datetime | None = None
    anchor_poi_id: str | None = None
    anchor_store_id: str | None = None
    anchor_source: str | None = None
    anchor_unavailable_reason: str | None = None
    anchor_province: str | None = None
    anchor_city: str | None = None
    anchor_city_code: str | None = None


class ClueMasterLeadData(BaseModel):
    rows: list[ClueMasterLeadRow] = Field(default_factory=list)
    pagination: Pagination


class ClueAllocationDecisionRow(BaseModel):
    decision_id: str
    cycle_id: str | None = None
    lead_key: str
    order_id: str | None = None
    rule_id: str | None = None
    rule_version_id: str | None = None
    scope_type: str | None = None
    scope_key: str | None = None
    strategy_type: str
    execution_order: int | None = None
    allocation_cycle_id: str | None = None
    dataset_kind: str = "formal"
    execution_mode: str
    assignment_round_id: str | None = None
    round_no: int | None = None
    selected_store_id: str | None = None
    selected_store_name: str | None = None
    decision_status: str
    reason: str | None = None
    composite_score: float | None = None
    distance_km: float | None = None
    candidate_count: int = 0
    payload: dict[str, Any] = Field(default_factory=dict)
    actor: str | None = None
    executed_at: datetime


class ClueAllocationDecisionData(BaseModel):
    rows: list[ClueAllocationDecisionRow] = Field(default_factory=list)
    pagination: Pagination


class ClueAllocationCandidateRow(BaseModel):
    candidate_id: str
    store_id: str
    store_name: str | None = None
    eligibility_status: str
    exclusion_reason_code: str | None = None
    is_sales_store: bool = False
    is_historical_assignment: bool = False
    distance_km: float | None = None
    conversion_rate: float | None = None
    follow_24h_rate: float | None = None
    store_weight: float | None = None
    composite_score: float | None = None
    rank_no: int | None = None
    is_selected: bool = False


class ClueAllocationDecisionDetailData(BaseModel):
    decision: ClueAllocationDecisionRow
    candidates: list[ClueAllocationCandidateRow] = Field(default_factory=list)


class ClueAllocationEligibleLeadRow(BaseModel):
    lead_key: str
    canonical_clue_id: str | None = None
    order_id: str | None = None
    allocation_state: str
    pool_location: str | None = None
    anchor_store_id: str | None = None
    anchor_city: str | None = None
    anchor_city_code: str | None = None
    updated_at: datetime


class ClueAllocationEligibleLeadData(BaseModel):
    rows: list[ClueAllocationEligibleLeadRow] = Field(default_factory=list)
    pagination: Pagination


class ClueHeadquartersPoolEntryRow(BaseModel):
    headquarters_pool_entry_id: str
    lead_key: str
    canonical_clue_id: str | None = None
    order_id: str | None = None
    normalized_order_status: str
    order_status: str
    raw_order_status: str | None = None
    entry_status: str
    status: str
    reason_code: str
    reason_label: str
    reason: str
    entered_at: datetime
    closed_at: datetime | None = None
    close_reason: str | None = None
    anchor_store_id: str | None = None
    anchor_city: str | None = None
    anchor_city_code: str | None = None
    source_assignment_round_id: str | None = None
    source_decision_id: str | None = None
    source_rule_version_id: str | None = None
    allocation_cycle_id: str | None = None
    routing_product_id: str | None = None
    pending_round_no: int | None = None
    can_resume: bool = False


class ClueHeadquartersPoolSummary(BaseModel):
    current_inventory: int = 0
    filtered_total: int = 0


class ClueHeadquartersPoolFilterOptions(BaseModel):
    entry_statuses: list[str] = Field(default_factory=list)
    reason_codes: list[str] = Field(default_factory=list)
    normalized_order_statuses: list[str] = Field(default_factory=list)
    city_codes: list[str] = Field(default_factory=list)
    pool_statuses: list[str] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)
    order_statuses: list[str] = Field(default_factory=list)


class ClueHeadquartersPoolData(BaseModel):
    rows: list[ClueHeadquartersPoolEntryRow] = Field(default_factory=list)
    pagination: Pagination
    summary: ClueHeadquartersPoolSummary
    filter_options: ClueHeadquartersPoolFilterOptions


class ClueAllocationCycleRow(BaseModel):
    cycle_id: str
    allocation_cycle_id: str
    cycle_mode: str
    cycle_type: str
    execution_mode: str
    cycle_status: str
    status: str
    trigger_type: str = "manual"
    parent_cycle_id: str | None = None
    source_cycle_id: str | None = None
    selected_lead_keys: list[str] = Field(default_factory=list)
    requested_lead_count: int = 0
    eligible_lead_count: int = 0
    active_lead_count: int = 0
    assigned_lead_count: int = 0
    headquarters_pool_count: int = 0
    skipped_lead_count: int = 0
    failed_lead_count: int = 0
    planned_impact: dict[str, Any] = Field(default_factory=dict)
    actual_impact: dict[str, Any] = Field(default_factory=dict)
    actor: str | None = None
    actor_user_id: str | None = None
    actor_username: str | None = None
    privileged_confirmation: bool = False
    requested_at: datetime
    created_at: datetime
    executed_at: datetime | None = None
    completed_at: datetime | None = None
    error_summary: dict[str, Any] = Field(default_factory=dict)


class ClueAllocationCycleData(BaseModel):
    rows: list[ClueAllocationCycleRow] = Field(default_factory=list)
    pagination: Pagination


class ClueAllocationCycleItemRow(BaseModel):
    cycle_item_id: str
    sequence_no: int
    lead_key: str
    order_id: str | None = None
    item_status: str
    initial_pool_location: str | None = None
    outcome_reason: str | None = None
    rule_binding_id: str | None = None
    decision_id: str | None = None
    assignment_round_id: str | None = None
    headquarters_pool_entry_id: str | None = None
    attempt_count: int = 1
    started_at: datetime | None = None
    completed_at: datetime | None = None
    error_code: str | None = None


class ClueAllocationCycleDetailData(BaseModel):
    cycle: ClueAllocationCycleRow
    items: list[ClueAllocationCycleItemRow] = Field(default_factory=list)
    pagination: Pagination


class ClueAllocationAuditLogRow(BaseModel):
    audit_log_id: str
    event_type: str
    allocation_cycle_id: str | None = None
    actor: str | None = None
    actor_user_id: str | None = None
    actor_username_snapshot: str | None = None
    actor_role_snapshot: str | None = None
    actor_scope_snapshot: dict[str, Any] = Field(default_factory=dict)
    request_id: str | None = None
    result_status: str = "success"
    reason_code: str | None = None
    privileged_confirmation: bool = False
    before_snapshot: dict[str, Any] = Field(default_factory=dict)
    after_snapshot: dict[str, Any] = Field(default_factory=dict)
    detail: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class ClueAllocationAuditLogData(BaseModel):
    rows: list[ClueAllocationAuditLogRow] = Field(default_factory=list)
    pagination: Pagination


class ClueAllocationCyclePreviewRequest(BaseModel):
    operation: Literal["trial", "trial_rebuild"]
    lead_keys: list[str] = Field(default_factory=list, max_length=200)
    source_cycle_id: str | None = Field(default=None, max_length=256)
    privileged_confirmation: bool = False
    rebind_rule_version: bool = False

    @field_validator("lead_keys")
    def normalize_preview_lead_keys(cls, values: list[str]) -> list[str]:
        return sorted({value.strip() for value in values if value.strip()})

    @model_validator(mode="after")
    def validate_preview_target(self) -> "ClueAllocationCyclePreviewRequest":
        if self.operation == "trial" and not self.lead_keys:
            raise ValueError("trial preview requires at least one lead key")
        if self.operation == "trial_rebuild" and not (self.source_cycle_id or "").strip():
            raise ValueError("rebuild preview requires a source cycle")
        return self


class ClueAllocationCycleRequest(BaseModel):
    lead_keys: list[str] = Field(min_length=1, max_length=200)
    preview_token: str | None = Field(default=None, max_length=4096)
    confirmation_text: str = Field(max_length=32)
    privileged_confirmation: bool = False

    @field_validator("lead_keys")
    def normalize_lead_keys(cls, values: list[str]) -> list[str]:
        normalized = sorted({value.strip() for value in values if value.strip()})
        if not normalized:
            raise ValueError("at least one lead key is required")
        return normalized


class ClueAllocationCycleRebuildRequest(BaseModel):
    source_cycle_id: str = Field(min_length=1, max_length=256)
    preview_token: str | None = Field(default=None, max_length=4096)
    confirmation_text: str = Field(max_length=32)
    privileged_confirmation: bool = False

    @field_validator("source_cycle_id")
    def normalize_source_cycle_id(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("source cycle is required")
        return normalized


class ClueAllocationCyclePreviewData(BaseModel):
    requested_lead_count: int = 0
    eligible_lead_count: int = 0
    active_lead_count: int = 0
    lead_keys: list[str] = Field(default_factory=list)
    summary: dict[str, int] = Field(default_factory=dict)
    changed_leads: list[dict[str, Any]] = Field(default_factory=list)
    operation: str = "trial"
    source_cycle_id: str | None = None
    preview_token: str
    preview_expires_at: datetime


class ClueAllocationCycleExecutionData(BaseModel):
    cycle_id: str
    allocation_cycle_id: str
    cycle_mode: str
    cycle_type: str
    execution_mode: str
    cycle_status: str
    status: str
    requested_lead_count: int = 0
    eligible_lead_count: int = 0
    active_lead_count: int = 0
    assigned_lead_count: int = 0
    headquarters_pool_count: int = 0
    skipped_lead_count: int = 0
    failed_lead_count: int = 0
    privileged_confirmation: bool = False
    parent_cycle_id: str | None = None
    source_cycle_id: str | None = None
    summary: dict[str, int] = Field(default_factory=dict)


class StoreScoreSnapshotRunData(BaseModel):
    snapshot_run_id: str
    snapshot_date: date
    run_mode: str
    window_start: datetime
    window_end: datetime
    candidate_store_count: int = 0
    snapshot_count: int = 0
    triggered_by: str | None = None
    computed_at: datetime
    rule_version_id: str | None = None


class StoreScoreSnapshotRow(BaseModel):
    store_id: str
    city_code: str | None = None
    conversion_numerator: int = 0
    conversion_denominator: int = 0
    conversion_rate: float = 0
    conversion_value_source: str
    follow_24h_numerator: int = 0
    follow_24h_denominator: int = 0
    follow_24h_rate: float = 0
    follow_24h_value_source: str
    store_weight: float = 1
    composite_score: float = 0
    rule_version_id: str | None = None


class StoreScoreSnapshotData(BaseModel):
    run: StoreScoreSnapshotRunData | None = None
    rows: list[StoreScoreSnapshotRow] = Field(default_factory=list)
    pagination: Pagination


class StoreScoreRefreshRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rule_version_id: str = Field(min_length=1, max_length=128)


class StoreScoreRefreshResult(BaseModel):
    snapshot_run_id: str
    snapshot_count: int = 0


class ClueAllocationRuleScopeInput(BaseModel):
    scope_type: Literal["global", "city", "store_group", "anchor_store"]
    city_code: str | None = Field(default=None, max_length=128)
    store_group_id: str | None = Field(default=None, max_length=256)
    anchor_store_id: str | None = Field(default=None, max_length=256)

    @model_validator(mode="after")
    def validate_scope_target(self) -> "ClueAllocationRuleScopeInput":
        targets = {
            "city": self.city_code,
            "store_group": self.store_group_id,
            "anchor_store": self.anchor_store_id,
        }
        if self.scope_type == "global":
            if any(target.strip() for target in targets.values() if target):
                raise ValueError("global scope cannot include a target")
            return self
        selected_target = targets[self.scope_type]
        if not selected_target or not selected_target.strip():
            raise ValueError(f"{self.scope_type} scope requires its target identifier")
        if any(target.strip() for name, target in targets.items() if name != self.scope_type and target):
            raise ValueError("a logical rule scope can only declare one target")
        return self


class ClueAllocationRuleScopeData(BaseModel):
    scope_type: Literal["global", "city", "store_group", "anchor_store"]
    city_code: str | None = None
    store_group_id: str | None = None
    anchor_store_id: str | None = None


class ClueAllocationRuleCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    scope: ClueAllocationRuleScopeInput

    @field_validator("name")
    def normalize_name(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("name is required")
        return normalized


class ClueAllocationStrategyConfigInput(BaseModel):
    strategy_type: Literal["sales_store_priority", "nearby_city_optimization", "city_fallback"]
    enabled: bool
    execution_order: int
    params: dict[str, Any] = Field(default_factory=dict)


class ClueAllocationStrategyConfigData(BaseModel):
    strategy_type: Literal["sales_store_priority", "nearby_city_optimization", "city_fallback"]
    enabled: bool
    execution_order: int
    params: dict[str, Any] = Field(default_factory=dict)


class ClueAllocationRuleVersionWrite(BaseModel):
    auto_expiry_enabled: bool | None = None
    first_follow_up_sla_hours: int | None = None
    protection_days: int | None = None
    conversion_weight: float | None = None
    follow_24h_weight: float | None = None
    lookback_days: int | None = None
    min_samples: int | None = None
    strategy_configs: list[ClueAllocationStrategyConfigInput] = Field(default_factory=list, max_length=10)


class ClueAllocationRuleVersionData(BaseModel):
    rule_version_id: str
    rule_id: str
    version_no: int
    status: Literal["draft", "published", "retired"]
    auto_expiry_enabled: bool | None = None
    first_follow_up_sla_hours: int | None = None
    protection_days: int | None = None
    conversion_weight: float | None = None
    follow_24h_weight: float | None = None
    lookback_days: int | None = None
    min_samples: int | None = None
    strategy_configs: list[ClueAllocationStrategyConfigData] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime
    published_at: datetime | None = None
    retired_at: datetime | None = None


class ClueAllocationRuleData(BaseModel):
    rule_id: str
    name: str
    scope: ClueAllocationRuleScopeData
    created_at: datetime
    updated_at: datetime


class ClueAllocationRuleListData(BaseModel):
    rows: list[ClueAllocationRuleData] = Field(default_factory=list)
    pagination: Pagination


class ClueAllocationRuleDetailData(BaseModel):
    rule: ClueAllocationRuleData
    versions: list[ClueAllocationRuleVersionData] = Field(default_factory=list)


class ClueAllocationRuleVersionDeleteData(BaseModel):
    rule_version_id: str
    deleted: bool


class ClueStoreGroupCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    member_store_ids: list[str] = Field(default_factory=list, max_length=500)

    @field_validator("name")
    def normalize_group_name(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("name is required")
        return normalized


class ClueStoreGroupMembersUpdate(BaseModel):
    member_store_ids: list[str] = Field(default_factory=list, max_length=500)


class ClueStoreGroupData(BaseModel):
    store_group_id: str
    name: str
    member_store_ids: list[str] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class ClueStoreGroupListData(BaseModel):
    rows: list[ClueStoreGroupData] = Field(default_factory=list)


class OrderDetailsData(BaseModel):
    rows: list[OrderDetailRow]
    pagination: Pagination


class SalesDashboardMetrics(BaseModel):
    total_sales_order_count: int = 0
    self_verify_order_count: int = 0
    self_verify_rate: float = 0
    total_verify_order_count: int = 0
    actual_verify_amount_cent: int = 0
    avg_verify_cycle_days: float | None = None


class SalesMetricRow(SalesDashboardMetrics):
    product_type: str


class SalesTrendRow(BaseModel):
    month: str
    order_count: int = 0
    verify_order_count: int = 0


class SalesCyclePoint(BaseModel):
    order_id: str
    cycle_days: float
    sale_time: datetime | None = None
    verify_time: datetime | None = None


class SalesCycleDistributionRow(BaseModel):
    product_type: str
    count: int = 0
    min_days: float | None = None
    q1_days: float | None = None
    median_days: float | None = None
    q3_days: float | None = None
    max_days: float | None = None
    avg_days: float | None = None
    sample_points: list[SalesCyclePoint] = Field(default_factory=list)


class SalesDashboardData(BaseModel):
    store: StoreOption
    month: str
    product_scope: str = "all"
    product_type: str
    metrics: SalesDashboardMetrics
    product_rows: list[SalesMetricRow] = Field(default_factory=list)
    trend_rows: list[SalesTrendRow] = Field(default_factory=list)
    cycle_rows: list[SalesCycleDistributionRow] = Field(default_factory=list)
    source_row_count: int = 0


def dump_model(model: BaseModel) -> dict[str, Any]:
    if hasattr(model, "model_dump"):
        return model.model_dump(mode="json")
    return model.dict()
