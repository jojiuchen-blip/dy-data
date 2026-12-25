from __future__ import annotations

from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select

from dy_api.auth import (
    AuthContext,
    AdminPasswordNotConfigured,
    clear_session_cookie,
    find_user_by_account_identifier,
    find_user_by_identifier,
    get_current_user,
    hash_password_pbkdf2,
    normalize_account_value,
    set_auth_cookie,
    set_session_cookie,
    user_store_ids,
    verify_user_credentials,
    verify_admin_credentials,
)
from dy_api.routes._data import generated_at, get_session_dependency
from dy_api.schemas import (
    AccountActivationIdentityRequest,
    AccountActivationStatusData,
    AccountInitializeRequest,
    AccountPasswordResetRequest,
    AccountPasswordUpdateRequest,
    AdminUser,
    LoginRequest,
    dump_model,
)
from apps.api.dy_api.models import (
    DimStore,
    DimStorePoiMapping,
    RawAwemeBinding,
    User,
)
from apps.api.dy_api.access_control import ALL_PAGE_KEYS, add_audit_log, effective_page_keys
from apps.api.dy_api.user_auth_state import replace_user_store_scopes


router = APIRouter()
SUB_ACCOUNT_TYPES = {
    "子机构经营号",
    "子机构账号",
    "子机构门店号",
    "子机构区域号",
}
SUCCESSFUL_BINDING_STATUS = "认证成功"
ACCOUNT_TYPE_KEYS = ("账号类型", "账户类型", "account_type")
API_SUB_ACCOUNT_TYPES = {"10", "20"}
API_ACTIVE_BINDING_STATUS = "active"


def _session_response(auth: AuthContext) -> dict:
    data = AdminUser(
        user_id=auth.user_id,
        username=auth.username,
        display_name=auth.display_name,
        role=auth.role,
        status="active",
        is_initialized=True,
        store_ids=list(auth.store_ids),
        store_scope_mode=auth.store_scope_mode,
        page_keys=list(auth.page_keys),
        is_highest_admin=auth.is_highest_admin,
        can_manage_accounts=auth.can_manage_accounts,
        can_manage_global_settings=auth.can_manage_global_settings,
    )
    return {
        "data": dump_model(data),
        "meta": {"generated_at": generated_at(), "source": "session"},
    }


@router.post("/login")
def login(
    payload: LoginRequest,
    response: Response,
    session=Depends(get_session_dependency),
):
    user = verify_user_credentials(session, payload.username, payload.password)
    if user is not None:
        role = "admin" if user.role in {"highest_admin", "viewer"} else user.role
        scope_mode = user.store_scope_mode
        auth = AuthContext(
            user_id=user.user_id,
            username=user.username,
            display_name=user.display_name,
            role=role,
            store_ids=user_store_ids(session, user.user_id),
            auth_type="user",
            store_scope_mode=scope_mode,
            page_keys=effective_page_keys(session, user, role=role),
            auth_version=user.auth_version,
        )
        set_auth_cookie(response, auth)
        return _session_response(auth)

    try:
        valid = verify_admin_credentials(payload.username, payload.password)
    except AdminPasswordNotConfigured as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc

    if not valid:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials"
        )

    set_session_cookie(response, payload.username)
    return _session_response(
        AuthContext(
            user_id=None,
            username=payload.username,
            display_name=payload.username,
            role="admin",
            store_ids=(),
            auth_type="env_admin",
            store_scope_mode="all",
            page_keys=effective_page_keys(session, None, role="admin") if session is not None else ALL_PAGE_KEYS,
        )
    )


@router.get("/me")
def me(current_user: AuthContext = Depends(get_current_user)):
    return _session_response(current_user)


@router.post("/logout")
def logout(request: Request, response: Response, current_user: AuthContext = Depends(get_current_user)):
    if current_user.auth_type == "env_admin":
        request.app.state.desktop_access.revoke(request)
    clear_session_cookie(response)
    return _session_response(current_user)


@router.post("/change-password")
def change_password(
    payload: AccountPasswordUpdateRequest,
    response: Response,
    current_user: AuthContext = Depends(get_current_user),
    session=Depends(get_session_dependency),
):
    if session is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is not available",
        )
    if not current_user.user_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Environment admin password cannot be changed here",
        )
    if payload.password != payload.password_confirm:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Password confirmation does not match",
        )
    user = session.get(User, current_user.user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Account not found")
    user.password_hash = hash_password_pbkdf2(payload.password)
    user.is_initialized = True
    user.auth_version += 1
    user.updated_at = generated_at()
    add_audit_log(
        session,
        action="account.password_changed",
        actor=current_user,
        target=user,
        after={"password_changed": True},
    )
    session.commit()
    auth = AuthContext(
        user_id=user.user_id,
        username=user.username,
        display_name=user.display_name,
        role=user.role,
        store_ids=user_store_ids(session, user.user_id),
        auth_type="user",
        store_scope_mode=user.store_scope_mode,
        page_keys=effective_page_keys(session, user),
        auth_version=user.auth_version,
    )
    set_auth_cookie(response, auth)
    return _session_response(auth)


@router.post("/initialize")
def initialize_account(
    payload: AccountInitializeRequest,
    response: Response,
    session=Depends(get_session_dependency),
):
    user = _activate_account(payload, session=session)
    auth = AuthContext(
        user_id=user.user_id,
        username=user.username,
        display_name=user.display_name,
        role=user.role,
        store_ids=user_store_ids(session, user.user_id),
        auth_type="user",
        store_scope_mode=user.store_scope_mode,
        page_keys=effective_page_keys(session, user),
        auth_version=user.auth_version,
    )
    set_auth_cookie(response, auth)
    return _session_response(auth)


@router.post("/activation-status")
def activation_status(
    payload: AccountActivationIdentityRequest,
    session=Depends(get_session_dependency),
):
    if session is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is not available",
        )
    _, data = _activation_verification(
        session,
        payload.external_account_id,
        payload.poi_id,
    )
    return {
        "data": dump_model(data),
        "meta": {"generated_at": generated_at(), "source": "database"},
    }


@router.post("/reset-password")
def reset_password(
    payload: AccountPasswordResetRequest,
    response: Response,
    session=Depends(get_session_dependency),
):
    user = _reset_account_password(payload, session=session)
    auth = AuthContext(
        user_id=user.user_id,
        username=user.username,
        display_name=user.display_name,
        role=user.role,
        store_ids=user_store_ids(session, user.user_id),
        auth_type="user",
        store_scope_mode=user.store_scope_mode,
        page_keys=effective_page_keys(session, user),
        auth_version=user.auth_version,
    )
    set_auth_cookie(response, auth)
    return _session_response(auth)


def _activate_account(
    payload: AccountInitializeRequest,
    *,
    session,
) -> User:
    if session is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is not available",
        )
    if payload.password != payload.password_confirm:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Password confirmation does not match",
        )

    store, verification = _activation_verification(
        session,
        payload.external_account_id,
        payload.poi_id,
    )
    if store is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "activation_verification_failed", **dump_model(verification)},
        )

    username = normalize_account_value(payload.username)
    external_account_id = normalize_account_value(store.store_id)
    target = find_user_by_account_identifier(session, store.store_id)
    existing_by_username = find_user_by_identifier(session, username)

    if existing_by_username is not None and existing_by_username is not target:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Username already exists",
        )
    if target is not None and (target.password_hash or target.is_initialized):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Account already initialized",
        )

    now = generated_at()
    if target is None:
        target = User(
            user_id=uuid4().hex,
            username=username,
            external_account_id=external_account_id,
            display_name=store.store_name,
            role="store",
            store_scope_mode="specified",
            status="active",
            is_initialized=True,
            password_hash=hash_password_pbkdf2(payload.password),
            created_at=now,
            updated_at=now,
        )
        session.add(target)
    else:
        target.username = username
        target.external_account_id = external_account_id
        target.display_name = store.store_name
        target.status = "active"
        target.store_scope_mode = "specified"
        target.is_initialized = True
        target.password_hash = hash_password_pbkdf2(payload.password)
        target.auth_version += 1
        target.updated_at = now

    session.flush()
    _replace_store_scopes(session, target.user_id, [store.store_id])
    add_audit_log(
        session,
        action="account.activated",
        actor=target,
        target=target,
        after={"store_ids": [store.store_id], "activated": True},
    )
    session.commit()
    return target


def _reset_account_password(
    payload: AccountPasswordResetRequest,
    *,
    session,
) -> User:
    if session is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is not available",
        )
    if payload.password != payload.password_confirm:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Password confirmation does not match",
        )

    store, verification = _activation_verification(
        session,
        payload.external_account_id,
        payload.poi_id,
    )
    if store is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "activation_verification_failed", **dump_model(verification)},
        )

    target = find_user_by_account_identifier(session, store.store_id)
    if target is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Account is not activated",
        )
    if target.role != "store" or target.status != "active":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Account verification failed",
        )

    if not target.password_hash:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Account is not activated",
        )

    now = generated_at()
    target.is_initialized = True
    target.password_hash = hash_password_pbkdf2(payload.password)
    target.auth_version += 1
    target.updated_at = now

    add_audit_log(
        session,
        action="account.password_reset_by_identity",
        actor=target,
        target=target,
        after={"password_reset": True},
    )

    session.commit()
    return target


def _account_activation_state(
    session,
    external_account_id: str,
    poi_id: str,
) -> str:
    return _activation_verification(session, external_account_id, poi_id)[1].status


def _verified_activation_store(
    session,
    external_account_id: str,
    poi_id: str,
) -> DimStore | None:
    return _activation_verification(session, external_account_id, poi_id)[0]


def _activation_verification(
    session,
    external_account_id: str,
    poi_id: str,
) -> tuple[DimStore | None, AccountActivationStatusData]:
    unmatched = AccountActivationStatusData(status="invalid", reason_code="identity_not_matched")
    normalized_account_id = normalize_account_value(external_account_id)
    normalized_poi_id = normalize_account_value(poi_id)
    store = session.get(DimStore, normalized_account_id)
    if store is None:
        return None, unmatched

    mapping = session.execute(
        select(DimStorePoiMapping).where(
            DimStorePoiMapping.store_id == store.store_id,
            DimStorePoiMapping.poi_id == normalized_poi_id,
        )
    ).scalar_one_or_none()
    if mapping is None:
        return None, unmatched

    # Only disclose eligibility after the submitted identity pair matches.
    if not store.is_active:
        return None, AccountActivationStatusData(status="invalid", reason_code="store_disabled")
    target = find_user_by_account_identifier(session, store.store_id)
    if target is not None and target.status != "active":
        return None, AccountActivationStatusData(status="invalid", reason_code="account_disabled")

    bindings = session.execute(
        select(RawAwemeBinding).where(
            RawAwemeBinding.account_id == normalized_account_id,
        )
    ).scalars().all()
    has_exact_export_binding = any(
        binding.poi_id == normalized_poi_id
        and binding.binding_status == SUCCESSFUL_BINDING_STATUS
        and _is_sub_account_binding(binding)
        for binding in bindings
    )
    has_api_sub_account_binding = any(
        _is_active_api_sub_account_binding(binding) for binding in bindings
    )
    if has_exact_export_binding or has_api_sub_account_binding:
        activated = target is not None and (target.password_hash or target.is_initialized)
        return store, AccountActivationStatusData(
            status="activated" if activated else "ready",
        )

    relevant = [b for b in bindings if b.poi_id in (None, "", normalized_poi_id)]
    sub_accounts = [
        binding for binding in relevant
        if _binding_account_type(binding) in SUB_ACCOUNT_TYPES | API_SUB_ACCOUNT_TYPES
    ]
    if sub_accounts:
        # Timestamp ordering is deterministic; other historical failures never veto success above.
        latest = max(
            sub_accounts,
            key=lambda b: (
                b.updated_at.timestamp() if b.updated_at else float("-inf"), b.binding_key,
            ),
        )
        return None, AccountActivationStatusData(
            status="invalid", reason_code="certification_not_successful",
            certification_status=_certification_status_label(latest),
        )
    reason = (
        "account_type_unsupported"
        if relevant and all(_binding_account_type(b) for b in relevant)
        else "verification_unavailable"
    )
    return None, AccountActivationStatusData(status="invalid", reason_code=reason)


def _binding_account_type(binding: RawAwemeBinding) -> str:
    payload = binding.raw_payload or {}
    return next(
        (
            normalize_account_value(str(payload[key]))
            for key in ACCOUNT_TYPE_KEYS
            if payload.get(key) is not None and normalize_account_value(str(payload[key]))
        ),
        "",
    )


def _certification_status_label(binding: RawAwemeBinding) -> str:
    value = binding.binding_status
    if value in {"认证中", "审核中", "审核失败", "认证失败", "已解绑", "未认证", "待审核"}:
        return value
    # Preserve only established translations; inactive does not identify a specific review state.
    return {"rejected": "审核失败", "pending": "审核中"}.get(value, "未知")


def _is_sub_account_binding(binding: RawAwemeBinding) -> bool:
    account_type = _binding_account_type(binding)
    return not account_type or account_type in SUB_ACCOUNT_TYPES


def _is_active_api_sub_account_binding(binding: RawAwemeBinding) -> bool:
    if binding.binding_status != API_ACTIVE_BINDING_STATUS:
        return False
    raw_payload = binding.raw_payload or {}
    raw_status = raw_payload.get("status")
    raw_account_type = raw_payload.get("account_type")
    account_type = normalize_account_value(
        str(raw_account_type) if raw_account_type is not None else None
    )
    return str(raw_status) == "1" and account_type in API_SUB_ACCOUNT_TYPES


def _replace_store_scopes(session, user_id: str, store_ids: list[str]) -> None:
    replace_user_store_scopes(session, user_id, store_ids)
