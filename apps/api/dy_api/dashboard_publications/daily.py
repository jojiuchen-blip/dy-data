"""Only read the immutable daily view. Page access, store scope and formal visibility remain live."""
from __future__ import annotations

from datetime import date

from sqlalchemy import case, func, select

from .schema import daily_commission as lines, runs
from ..models import SettlementStatement

VIEWS = {
    "ranking": ("B01",), "store": ("B02",), "details": ("B03",),
    "promotion": ("FIN01",), "management": ("FIN02",), "finance": ("FIN03",), "status": ("D10",),
}


def read(session, publication, *, view, month, scope, store_id, formal, page, page_size,
         day=None, direction=None, product_type="all", search="", sort="promotion"):
    stats = session.scalar(select(runs.c.stats_json).where(runs.c.id == publication.id))
    through = date.fromisoformat(stats["through"])
    if through.strftime("%Y-%m") != month or (day and (day > through or day.strftime("%Y-%m") != month)):
        from .lifecycle import PublicationError
        raise PublicationError("DAY_OUT_OF_RANGE", "所选日期不在当前预估范围内", 422)
    info = dict(through=through, roster_at=stats["roster_at"], month=month, status="estimate")
    if view == "status":
        if scope is None:
            info.update(stores=stats["stores"], matched=stats["matched"], reasons=stats["reasons"],
                        coverage_days=stats["coverage_days"])
        return info
    c = lines.c
    bills = select(SettlementStatement.store_id).where(
        SettlementStatement.statement_month == month, SettlementStatement.is_current.is_(True), formal,
    )
    if scope is not None:
        bills = bills.where(SettlementStatement.store_id.in_(scope))
    if store_id:
        bills = bills.where(SettlementStatement.store_id == store_id)
    if session.scalar(bills.limit(1)) is not None:
        # Suppress estimates once the formal version is visible. Do not merge the two sources.
        if store_id or view == "ranking":
            return {"status": "formal"}
        info["has_formal"] = True
    conditions = [c.publication_id == publication.id, c.store_id.not_in(bills)]
    if scope is not None:
        conditions.append(c.store_id.in_(scope))
    if store_id:
        conditions.append(c.store_id == store_id)
    if view in ("promotion", "management"):
        direction = view
    if direction:
        conditions.append(c.direction == direction)
    if product_type != "all":
        conditions.append(c.detail["type"].as_string() == product_type)
    name = c.detail["store"].as_string()
    if search:
        fields = [name] if view == "ranking" else [
            name, c.coupon_id, c.detail["orderId"].as_string(), c.detail["seller"].as_string(),
            c.detail["handle"].as_string(), c.detail["product"].as_string(),
        ]
        from sqlalchemy import or_
        conditions.append(or_(*(field.contains(search, autoescape=True) for field in fields)))

    amounts = {}
    for kind in ("promotion", "management"):
        own = c.direction == kind
        amounts[kind] = func.sum(case((own, c.fee_cent), else_=0))
        amounts[kind + "_base"] = func.sum(case((own, c.base_cent), else_=0))
        amounts[kind + "_latest"] = func.sum(case((own & (c.day == through), c.fee_cent), else_=0))
    totals = session.execute(select(*amounts.values()).where(*conditions)).one()
    info.update(totals={k: int(v or 0) for k, v in zip(amounts, totals)}, page=page, page_size=page_size)
    if day:
        conditions.append(c.day == day)
    offset = (page - 1) * page_size
    if view in ("ranking", "promotion", "management"):
        grouped = select(c.store_id, func.max(name).label("store"),
                         *(v.label(k) for k, v in amounts.items())).where(*conditions).group_by(c.store_id).subquery()
        info["total"] = session.scalar(select(func.count()).select_from(grouped))
        chosen = sort if view == "ranking" else view
        records = session.execute(select(grouped).order_by(grouped.c[chosen].desc(), grouped.c.store_id)
                                  .offset(offset).limit(page_size)).mappings()
        info["list"] = [dict(row, rank=index + offset) for index, row in enumerate(records, 1)]
    else:
        info["total"] = session.scalar(select(func.count()).select_from(lines).where(*conditions))
        records = session.execute(select(lines).where(*conditions).order_by(
            c.day.desc(), c.coupon_id, c.direction, c.store_id,
        ).offset(offset).limit(page_size)).mappings()
        info["list"] = [
            dict(day=r["day"], store_id=r["store_id"], direction=r["direction"], coupon_id=r["coupon_id"],
                 base_cent=r["base_cent"], fee_cent=r["fee_cent"], **{
                     key: r["detail"][key] for key in
                     ("store", "verifiedAt", "orderId", "seller", "handle", "channel", "product", "sku", "rate")
                 }) for r in records
        ]
    return info
