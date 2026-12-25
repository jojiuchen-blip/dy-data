"""Eligibility shared by registration, financial projections and invoice filters."""

import os
from collections.abc import Iterable
from datetime import date

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from .dashboard_publications.period_readiness import FORMAL_START, signed_legacy_statement_condition
from .models import (
    FinanceOperationAudit, SettlementDispute, SettlementStatement,
    SettlementStatementBalance, SettlementStatementVisibility,
)


def published_statement():
    """Only published versions or signed legacy bills, never a historical register."""
    bill = SettlementStatement
    visible = select(SettlementStatementVisibility.statement_id).where(
        SettlementStatementVisibility.statement_id == bill.statement_id,
    ).correlate(bill).exists()
    # This deployment predates the separate finance register. Protect the
    # already settled range without introducing a migration or modifying bills.
    closed_through = os.getenv("BILLING_OFFLINE_SETTLED_THROUGH", "")
    if closed_through:
        date.fromisoformat(f"{closed_through}-01")
    return and_(
        bill.is_current.is_(True),
        bill.statement_month >= FORMAL_START,
        bill.statement_status.in_((2, 3, 4)),
        bill.statement_month > closed_through,
        or_(visible, and_(bill.monthly_close_input_sha256.is_(None),
                          signed_legacy_statement_condition(bill))),
    )


def invoice_basis(session: Session, direction: int, conditions: Iterable):
    """Return signed fees and their exact balances after per-direction protections."""
    from src.dy_data.billing_holds import HOLD_OPERATION, HOLD_TARGET, hold_target

    bill = SettlementStatement
    balance = SettlementStatementBalance
    fee = bill.promotion_net_fee_cent if direction == 1 else bill.management_net_fee_cent
    # Registration takes complete periods. Never issue a partial invoice on a
    # disputed direction or let a superseded bill bypass an open dispute.
    disputed = select(SettlementDispute.dispute_id).where(
        SettlementDispute.store_id == bill.store_id,
        SettlementDispute.statement_month == bill.statement_month,
        SettlementDispute.fee_direction == direction,
        SettlementDispute.status.in_((1, 2, 3)),
    ).correlate(bill).exists()
    rows = session.execute(
        select(bill, fee, balance).outerjoin(balance, and_(
            balance.statement_id == bill.statement_id, balance.fee_direction == direction,
        )).where(published_statement(), ~disputed, *conditions,
                 or_(balance.statement_id.is_(None), balance.period_net_fee_cent == fee))
        .order_by(bill.store_id, bill.statement_month, bill.statement_id)
    ).all()
    targets = [hold_target(row.store_id, row.statement_month, direction) for row, _, _ in rows]
    blocked = set()
    for start in range(0, len(targets), 1000):
        audit = FinanceOperationAudit
        latest = select(func.max(audit.id)).where(
            audit.operation_type == HOLD_OPERATION, audit.target_type == HOLD_TARGET,
            audit.target_id.in_(targets[start:start + 1000]),
        ).group_by(audit.target_id)
        for key, snapshot in session.execute(select(audit.target_id, audit.after_snapshot).where(
            audit.id.in_(latest),
        )):
            if (snapshot or {}).get("active"):
                blocked.add(key)
    return [row for row, key in zip(rows, targets, strict=True) if key not in blocked]
