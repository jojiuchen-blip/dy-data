"""Private aggregate check of a daily publication and current store login eligibility."""
from collections import Counter, defaultdict

from sqlalchemy import select

from apps.api.dy_api.access_control import effective_page_keys
from apps.api.dy_api.dashboard_publications.daily import read
from apps.api.dy_api.dashboard_publications.lifecycle import resolve_publication
from apps.api.dy_api.dashboard_publications.schema import daily_commission as lines, runs
from apps.api.dy_api.models import User


def check_store_access(session, month):
    from dy_api.auth import user_store_ids
    from dy_api.routes.dashboard import _visible_billing_statement_condition

    publication = resolve_publication(session, "daily-commission-" + month)
    stats = session.scalar(select(runs.c.stats_json).where(runs.c.id == publication.id))
    c = lines.c
    expected = defaultdict(Counter)
    for row in session.execute(select(lines).where(c.publication_id == publication.id)).mappings():
        check = expected[row["store_id"]]
        check["rows"] += 1
        check[row["direction"]] += row["fee_cent"]
        if row["day"].isoformat() == stats["through"]:
            check[row["direction"] + "_latest"] += row["fee_cent"]

    eligible = defaultdict(set)
    mapped, active = set(), set()
    for user in session.scalars(select(User).where(User.role == "store")):
        stores = set(user_store_ids(session, user.user_id))
        if user.store_scope_mode == "all":
            # Do not count a global operator as an independent store login.
            continue
        mapped.update(stores)
        if user.status != "active" or not user.is_initialized or not user.password_hash:
            continue
        active.update(stores)
        pages = effective_page_keys(session, user)
        for store in stores & expected.keys():
            eligible[store].update(pages)
    totals = Counter()
    for store, amounts in expected.items():
        access = eligible[store]
        if store not in mapped:
            totals["no_store_account"] += 1
        elif store not in active:
            totals["not_ready_to_login"] += 1
        elif "B02" not in access and "B03" not in access:
            totals["no_page"] += 1
        totals["settlement_page"] += int("B02" in access)
        totals["details_page"] += int("B03" in access)
        totals["promotion_stores"] += int(amounts["promotion"] != 0)
        totals["management_stores"] += int(amounts["management"] != 0)
        for key in ("promotion", "management", "promotion_latest", "management_latest"):
            totals[key + "_cent"] += amounts[key]
        seen = Counter()
        for page in range(1, (amounts["rows"] + 49) // 50 + 1):
            data = read(session, publication, view="store" if "B02" in access else "details",
                        month=month, scope=(store,), store_id=store, page=page, page_size=50,
                        formal=_visible_billing_statement_condition())
            if data["status"] != "estimate" or data["total"] != amounts["rows"]:
                raise ValueError("scope or official status changed")
            for key in ("promotion", "management", "promotion_latest", "management_latest"):
                if data["totals"][key] != amounts[key]:
                    raise ValueError("store totals differ")
            for item in data["list"]:
                if item["store_id"] != store or not item["coupon_id"]:
                    raise ValueError("detail scope invalid")
                seen[item["direction"]] += item["fee_cent"]
                seen["rows"] += 1
        if any(seen[key] != amounts[key] for key in ("rows", "promotion", "management")):
            raise ValueError("store detail total mismatch")
        totals["readback_ok"] += 1
        totals["visible_by_store_account"] += int(bool(access.intersection({"B02", "B03"})))
    return dict(totals, through=stats["through"], roster_at=stats["roster_at"], stores=len(expected),
                counts=stats["counts"], matched=stats["matched"], reasons=stats["reasons"], rows=stats["rows"])
