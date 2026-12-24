"""One approved, immutable historical register. No invoice or billing write paths."""
from hashlib import sha256
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from apps.api.dy_api.models import FinanceRegisteredFee as Fee

APPROVED_SHA256 = "b96876d69a3f4b34323c1b7ff5cf7c42f2c6b6ce9966a5a4aedcde8485fe7384"
MONTHS = ("2026-08", "2026-09", "2026-10")
MAX_BYTES = 1024 * 1024


class RegisterConflict(Exception):
    """Partial history or a different registered revision requires investigation."""


class Source(BaseModel):
    model_config = ConfigDict(extra="forbid")
    month: str
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    rows: list[tuple[int, str, str, int | None, int | None]]


class Register(BaseModel):
    model_config = ConfigDict(extra="forbid")
    format: Literal[1]
    sources: list[Source]


def _validate(raw: bytes) -> list[dict]:
    if sha256(raw).hexdigest() != APPROVED_SHA256:
        raise ValueError
    try:
        register = Register.model_validate_json(raw, strict=True)
    except ValidationError:
        raise ValueError from None
    if tuple(source.month for source in register.sources) != MONTHS:
        raise ValueError
    expected = sum(len(source.rows) for source in register.sources)
    rows = []
    for source in register.sources:
        promotion = management = 0
        for index, (row, sap, subject, promo, mgmt) in enumerate(source.rows, 2):
            if (
                row != index or not sap.isalnum() or len(sap) > 128
                or not subject.strip() or len(subject) > 255
                or subject.lstrip().startswith(("=", "+", "-", "@"))
                or (promo or 0) < 0 or (mgmt or 0) < 0
            ):
                raise ValueError
            promotion += promo or 0
            management += mgmt or 0
            rows.append(dict(
                statement_month=source.month, source_row=row, sap_code=sap, subject=subject,
                promotion_cent=promo, management_cent=mgmt, source_sha256=source.sha256,
                version=APPROVED_SHA256, expected_rows=expected,
            ))
        if promotion <= 0 or promotion != management:
            raise ValueError
    return rows


def _available(session: Session) -> bool:
    n, lo, hi, vmin, vmax = session.execute(select(
        func.count(), func.min(Fee.expected_rows), func.max(Fee.expected_rows),
        func.min(Fee.version), func.max(Fee.version),
    )).one()
    if n and (lo != n or hi != n or vmin != APPROVED_SHA256 or vmax != APPROVED_SHA256):
        raise RegisterConflict
    return bool(n)


def _verify_rows(session: Session, expected: list[dict]) -> None:
    columns = [getattr(Fee, name) for name in expected[0]]
    stored = session.execute(select(*columns).order_by(Fee.statement_month, Fee.source_row))
    if stored.mappings().all() != expected:
        raise RegisterConflict


def register(session: Session, raw: bytes, actor: str) -> dict:
    rows = _validate(raw)
    repeat = _available(session)
    if not repeat:
        try:
            session.execute(Fee.__table__.insert(), [dict(row, registered_by=actor) for row in rows])
            _verify_rows(session, rows)
            session.commit()
        except IntegrityError:
            session.rollback()
            # Another administrator may have registered the same file concurrently.
            repeat = True
        except RegisterConflict:
            session.rollback()
            raise
    _verify_rows(session, rows)
    return {"version": APPROVED_SHA256, "row_count": len(rows), "already_registered": repeat}


def read(
    session: Session, *, month: str, direction: str, scope: str, q: str,
    page: int = 1, page_size: int = 50, export_version: str | None = None,
) -> dict:
    available = _available(session)
    if export_version is not None and (not available or export_version != APPROVED_SHA256):
        raise RegisterConflict
    if not available:
        return {"available": False}

    amount = Fee.promotion_cent if direction == "PROMOTION" else Fee.management_cent
    filters = [amount > 0, Fee.statement_month == month if scope == "MONTH" else Fee.statement_month <= month]
    if search := q.strip():
        filters.append(or_(Fee.sap_code.icontains(search, autoescape=True),
                           Fee.subject.icontains(search, autoescape=True)))
    count, total = session.execute(select(func.count(), func.sum(amount)).where(*filters)).one()
    stmt = select(
        Fee.statement_month, Fee.subject, Fee.sap_code, Fee.source_row, amount.label("amount_cent")
    ).where(*filters).order_by(Fee.statement_month, Fee.source_row)
    if export_version is None:
        stmt = stmt.offset((page - 1) * page_size).limit(page_size)
    return {
        "available": True, "version": APPROVED_SHA256, "month": month,
        "fee_direction": direction, "metric_scope": scope, "amount_cent": int(total or 0),
        "total": count, "page": page, "page_size": page_size,
        "list": [dict(row) for row in session.execute(stmt).mappings()],
    }
