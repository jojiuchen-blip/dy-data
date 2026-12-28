"""Read complete pages through the same governed client used by order collection."""

from datetime import datetime

from ..clue_daily import SHANGHAI as TZ

PRODUCTS = set(
    """1834807415534650 1836174232747016 1836174558502924 1859251879725066
1842945450213424 1834808062911500 1859247916957723 1865042571753472 1865042831665155""".split()
)


class DataError(ValueError):
    pass


class Api:
    def __init__(self, client=None):
        if client is None:
            from apps.worker.pipeline import build_douyin_client_from_env

            client = build_douyin_client_from_env()
        self.client = client

    def orders(self, start, end, field="create_order"):
        import json

        cursor, seen = "0", set()
        for _ in range(150):
            data = self.client.query_orders(
                datetime.fromtimestamp(start, TZ),
                datetime.fromtimestamp(end, TZ),
                cursor=cursor,
                time_field=field,
            )["data"]
            rows = data.get("orders")
            if not isinstance(rows, list):
                raise DataError("订单缺页")
            yield from rows
            if len(rows) < 100:
                if data.get("has_more"):
                    raise DataError("订单分页不完整")
                return
            value = (data.get("search_after") or {}).get("CursorValue")
            cursor = (
                json.dumps(value, separators=(",", ":")) if isinstance(value, (dict, list)) else str(value)
            )
            if not value or cursor in seen:
                raise DataError("订单游标异常")
            seen.add(cursor)

        raise DataError("订单分页超限")

    def verifications(self, start, end):
        cursor, seen, total = "0", set(), None
        for _ in range(500):
            data = self.client.query_verify_records(
                datetime.fromtimestamp(start, TZ), datetime.fromtimestamp(end, TZ), cursor=cursor
            )["data"]
            rows = data.get("records_v2") or data.get("records", data.get("records_v2"))
            if not isinstance(rows, list):
                raise DataError("核销缺页")
            if total is None and data.get("total") is not None:
                total = int(data["total"])
            if not rows:
                break
            for row in rows:
                key = row.get("verify_id")
                if not key:
                    raise DataError("核销标识缺失")
                seen.add(str(key))
                yield row
            nxt = str(rows[-1].get("cursor") or "0")
            if nxt in ("0", "-1") or data.get("has_more") is False:
                break
            if nxt == cursor:
                raise DataError("核销游标重复")
            cursor = nxt

        else:
            raise DataError("核销分页超限")
        if total is not None and total != len(seen):
            raise DataError("核销总数不符 %s/%s" % (len(seen), total))
