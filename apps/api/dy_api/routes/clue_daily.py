"""Scoped reports for administrators. Delivery and mailing lists require all-store access."""
from datetime import date, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import select

from apps.api.dy_api import clue_daily as reports
from apps.api.dy_api import clue_daily_delivery as delivery
from apps.api.dy_api import clue_daily_directory as directory
from apps.api.dy_api.clue_task_metrics_sources import utc
from apps.api.dy_api.models import ClueDailyRobot
from dy_api.auth import AuthContext, get_current_admin, get_current_global_admin, get_current_user
from dy_api.routes._data import generated_at, get_session_dependency, request_id

router = APIRouter(prefix="/admin/clue-daily", dependencies=[Depends(get_current_admin)])
Target = Literal["test", "live"]


class RobotChange(BaseModel):
    version: int = Field(ge=0)
    name: str = Field(min_length=1, max_length=60)
    group_name: str = Field(min_length=1, max_length=80)
    webhook: SecretStr | None = None
    enabled: bool = False
    send_at: str | None = Field(default=None, pattern="^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")


class SendRequest(BaseModel):
    report_date: date
    revision: int = Field(ge=1)
    version: int = Field(ge=1)
    digest: str = Field(pattern="^[a-f0-9]{64}$")
    action: Literal["send", "retry", "correct"]
    confirm: Literal[True]


class MailRank(BaseModel):
    store_id: str
    rank: int | None = Field(ge=1)


class MailTotals(BaseModel):
    stores: int
    affected: int
    assigned: int
    followed: int
    pending: int
    ended: int
    unresolved: int
    actions: int
    tasks: int
    backlog: int
    overdue: int
    numerator: int
    denominator: int
    appointment: int
    further_follow_up: int
    unreachable: int
    lost: int
    request_store_change: int
    legacy: int
    asof_followed: int
    asof_pending: int
    asof_ended: int
    asof_unresolved: int
    todo: int
    waiting_first: int
    waiting_more: int
    waiting_contact: int
    open_appointments: int
    due_soon: int
    cumulative: int
    verified: int
    received: int


class MailSummary(BaseModel):
    """Only checked district/area names, never addresses, accompany the frozen metrics."""

    ranking: list[MailRank]
    total: MailTotals
    owners: dict[str, str] = Field(default_factory=dict)


def _session(session=Depends(get_session_dependency)):
    if session is None:
        raise HTTPException(503, "日报数据库不可用")
    return session


def _response(request, data):
    return {"data": data, "meta": {"source": "postgres", "requestId": request_id(request),
                                   "generatedAt": generated_at()}}


@router.get("")
def read_report(request: Request, response: Response, report_date: date | None = Query(None),
                target: Target = "live", session=Depends(_session), user: AuthContext = Depends(get_current_user)):
    response.headers["Cache-Control"] = "no-store"
    day = report_date or datetime.now(reports.SHANGHAI).date()
    if day.year < 2026:
        raise HTTPException(422, "发报日期不在业务范围内")
    edition = reports.latest(session, day)
    report = None
    if edition:
        content = ({key: value for key, value in edition.content.items() if key not in ("lead_store_counts", "metric_store_counts", "wecom_v33", "wecom_pending")}
                   if user.can_manage_global_settings else reports.scoped_content(edition.content, user.store_ids))
        report = dict(content, revision=edition.revision, publication_id=edition.publication_id,
                      published_at=utc(edition.published_at), data_as_of=None)
    blocked = delivery.report_blocked(session, day, edition, visible=report)
    if not user.can_manage_global_settings:
        return _response(request, dict(
            account=user.user_id or user.username, report_date=day, target=target, report=report,
            report_blocked=blocked, blocked="仅限全部门店范围管理员", mail_blocked="仅限全部门店范围管理员",
            secret_ready=False, preview=None, robots=[], receipts=[],
        ))
    history = delivery.receipts(session, day, target)
    mail_blocked = blocked or delivery.mail_blocked(edition)
    selected = delivery.delivery_edition(session, edition, history)
    reason = (blocked if selected is edition else delivery.report_blocked(session, day, selected))
    reason = reason or delivery.region_blocked(selected) or delivery.poster_blocked(session, day, selected)
    try:
        preview = delivery.preview(selected, target, history) if selected else None
    except delivery.Refused as error:
        preview, reason = None, str(error)
    return _response(request, dict(
        account=user.user_id or user.username, report_date=day, target=target, blocked=reason, report_blocked=blocked,
        secret_ready=delivery.configured(), mail_blocked=mail_blocked,
        report=report,
        preview=preview,
        robots=[delivery.public_robot(r) for r in session.scalars(select(ClueDailyRobot).where(ClueDailyRobot.target.in_(("live", "test"))))],
        receipts=[dict(revision=r.revision, part=r.part, status=r.status, group_name=r.group_name,
                       attempts=r.attempts, updated_at=utc(r.updated_at), operator=r.operator) for r in history],
    ))


@router.get("/poster", dependencies=[Depends(get_current_global_admin)])
def poster(request: Request, response: Response, report_date: date, target: Target,
           revision: int = Query(ge=1), part: int = Query(ge=1, le=2),
           digest: str = Query(pattern="^[a-f0-9]{64}$"), session=Depends(_session),
           user: AuthContext = Depends(get_current_user)):
    response.headers["Cache-Control"] = "no-store"
    history = delivery.receipts(session, report_date, target)
    edition = delivery.delivery_edition(session, reports.latest(session, report_date), history)
    try:
        if not edition or edition.revision != revision or "wecom_v33" not in edition.content:
            raise delivery.Refused("通报版本已变化，请刷新后重新预览。")
        preview = delivery.preview(edition, target, history)
        if digest != preview["digest"]:
            raise delivery.Refused("通报内容已变化，请刷新后重新预览。")
        document = delivery.poster_html(edition, target, preview["correction"], part)
    except delivery.Refused as error:
        raise HTTPException(409, {"code": "CLUE_DAILY_REFUSED", "message": str(error)}) from None
    return _response(request, dict(account=user.user_id or user.username, report_date=report_date, target=target,
                                   revision=revision, digest=digest, part=part, html=document))


@router.get("/owners")
def owners(request: Request, response: Response, report_date: date, revision: int = Query(ge=1),
           publication_id: str = Query(min_length=1, max_length=64),
           session=Depends(_session), user: AuthContext = Depends(get_current_user)):
    response.headers["Cache-Control"] = "no-store"
    try:
        rows, source_date = directory.read_directory(with_names=True)
    except directory.DirectoryError as error:
        raise HTTPException(503, {"code": "CLUE_DAILY_REFUSED", "message": str(error)}) from None
    edition = reports.latest(session, report_date)
    if not edition or edition.revision != revision or edition.publication_id != publication_id:
        raise HTTPException(409, {"code": "CLUE_DAILY_REFUSED", "message": "日报版本已变化，请刷新后核对责任人。"})
    names = directory.organization_owners(edition.content["stores"], rows) if edition.content.get("snapshot_at") else {}
    if not user.can_manage_global_settings:
        allowed = set(user.store_ids)
        paths = {store["region"] for store in edition.content["stores"] if store["store_id"] in allowed}
        visible = paths | {path.rpartition(" / ")[0] for path in paths}
        names = {path: name for path, name in names.items() if path in visible}
    return _response(request, dict(account=user.user_id or user.username, report_date=report_date,
                                   revision=revision, publication_id=publication_id, source_date=source_date, names=names))


@router.get("/recipients", dependencies=[Depends(get_current_global_admin)])
def recipients(request: Request, response: Response, report_date: date, revision: int = Query(ge=1),
               publication_id: str = Query(min_length=1, max_length=64),
               session=Depends(_session), user: AuthContext = Depends(get_current_user)):
    response.headers["Cache-Control"] = "no-store"
    try:
        rows, source_date = directory.read_directory(with_names=True)
    except directory.DirectoryError as error:
        raise HTTPException(503, {"code": "CLUE_DAILY_REFUSED", "message": str(error)}) from None
    # Check the latest immutable snapshot after the external fetch, never join today's store table.
    edition = reports.latest(session, report_date)
    if not edition or edition.revision != revision or edition.publication_id != publication_id:
        raise HTTPException(409, {"code": "CLUE_DAILY_REFUSED", "message": "日报版本已变化，请刷新后重新核对。"})
    reason = delivery.report_blocked(session, report_date, edition) or delivery.mail_blocked(edition)
    stores = edition.content["stores"]
    if reason or not edition.content.get("lead_store_counts") or any("service_store_code" not in store for store in stores):
        raise HTTPException(409, {"code": "CLUE_DAILY_REFUSED", "message": reason or "缺少门店编码或线索统计，请等待日报重新发布。"})
    result = directory.match_recipients(stores, rows, source_date, edition.content["lead_store_counts"],
                                        edition.content.get("metric_store_counts"))
    if edition.content.get("snapshot_at"):
        result["mail"]["owners"] = directory.organization_owners(stores, rows)
    result["mail"] = MailSummary.model_validate(result["mail"])
    return _response(request, dict(account=user.user_id or user.username, report_date=report_date,
                                   revision=revision, publication_id=publication_id, **result))


@router.put("/robots/{target}")
def configure(request: Request, target: Target, body: RobotChange,
              operator: str = Depends(get_current_global_admin), session=Depends(_session)):
    try:
        return _response(request, delivery.save_robot(session, target, body, operator))
    except delivery.Refused as error:
        raise HTTPException(409, {"code": "CLUE_DAILY_REFUSED", "message": str(error)}) from None


@router.post("/send/{target}")
def send(request: Request, target: Target, body: SendRequest,
         operator: str = Depends(get_current_global_admin), session=Depends(_session)):
    try:
        delivery.enqueue(session, body.report_date, target, revision=body.revision, version=body.version,
                         digest=body.digest, action=body.action, operator=operator)
    except delivery.Refused as error:
        raise HTTPException(409, {"code": "CLUE_DAILY_REFUSED", "message": str(error)}) from None
    return _response(request, {"queued": True})

class CloudChange(BaseModel):
    version: int = Field(ge=0)
    group: str = Field(min_length=1, max_length=80)
    webhook: SecretStr | None = None
    enabled: bool


@router.get("/cloud", dependencies=[Depends(get_current_global_admin)])
def cloud_status(request: Request, response: Response, session=Depends(_session),
                 user: AuthContext = Depends(get_current_user)):
    from apps.api.dy_api.cloud_push.config import describe
    response.headers["Cache-Control"] = "no-store"
    return _response(request, dict(account=user.user_id or user.username, targets=describe(session)))


@router.put("/cloud/{target}")
def cloud_configure(target: str, body: CloudChange, request: Request,
                    operator: str = Depends(get_current_global_admin), session=Depends(_session)):
    from apps.api.dy_api.cloud_push.config import save
    try:
        save(session, target, body, operator)
    except delivery.Refused as error:
        raise HTTPException(409, {"code": "CLUE_DAILY_REFUSED", "message": str(error)}) from None
    return _response(request, {"saved": True})


@router.post("/cloud/preview/{job}", dependencies=[Depends(get_current_global_admin)])
def start_cloud_preview(job: str, request: Request, response: Response, session=Depends(_session),
                        user: AuthContext = Depends(get_current_user)):
    from apps.api.dy_api.cloud_push.preview import request_preview
    response.headers["Cache-Control"] = "no-store"
    try:
        ticket = request_preview(session, job, datetime.now(reports.SHANGHAI))
    except delivery.Refused as error:
        raise HTTPException(409, {"code": "CLUE_DAILY_REFUSED", "message": str(error)}) from None
    return _response(request, dict(account=user.user_id or user.username, ticket=ticket))


@router.get("/cloud/preview/{job}/{ticket}", dependencies=[Depends(get_current_global_admin)])
def cloud_preview(job: str, ticket: str, request: Request, response: Response, session=Depends(_session),
                  user: AuthContext = Depends(get_current_user)):
    from apps.api.dy_api.cloud_push.preview import read_preview
    response.headers["Cache-Control"] = "no-store"
    try:
        result = read_preview(session, job, ticket, datetime.now(reports.SHANGHAI))
    except delivery.Refused as error:
        raise HTTPException(409, {"code": "CLUE_DAILY_REFUSED", "message": str(error)}) from None
    return _response(request, dict(account=user.user_id or user.username, **result))
