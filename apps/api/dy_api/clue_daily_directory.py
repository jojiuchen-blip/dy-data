"""Read the maintained service-store page without executing it or persisting contacts."""
from __future__ import annotations

from collections import Counter, defaultdict
from hashlib import sha256
from html.parser import HTMLParser
import http.client
import json
import os
import re

from .clue_daily import mail_summary

HOST = "sefd-aftersales.bydauto.com.cn"
SOURCE = re.compile(r"https://" + re.escape(HOST) + r"(/r/workspace-[\w-]+/html-report/?)", re.ASCII)
MAX_BYTES = 4 * 1024 * 1024
FIELDS = ("code", "company", "region", "area", "status", "email", "personEmail", "superEmail")
ACTIVE = {"完整服务新建店", "过渡服务新建店"}
ADDRESS = re.compile(r"[a-z0-9_+%-][a-z0-9._+%-]{0,63}(?<!\.)@(?:byd\.com|bydauto\.com\.cn)")


class DirectoryError(Exception):
    """Only safe operator-facing messages, never the source URL or contact data."""


def _download() -> bytes:
    source = SOURCE.fullmatch(os.getenv("DY_CLUE_DAILY_DIRECTORY_URL", "").strip())
    if not source:
        raise DirectoryError("请先检查服务店总表的后台地址配置。")
    # A direct HTTPS request to a single host. No credentials, redirects or client-supplied URLs.
    connection = http.client.HTTPSConnection(HOST, timeout=6)
    try:
        connection.request("GET", source[1], headers={"Accept": "text/html", "Cache-Control": "no-cache"})
        with connection.getresponse() as response:
            if response.status != 200 or response.headers.get_content_type() != "text/html":
                raise DirectoryError("服务店总表暂时不可用，请核对来源后重试。")
            raw = response.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise DirectoryError("服务店总表超过大小限制，请核对来源。")
            return raw
    except (OSError, http.client.HTTPException):
        raise DirectoryError("暂时无法连接服务店总表，请稍后重试。") from None
    finally:
        connection.close()


class _Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.payloads = []
        self.collect = False
        self.title = False
        self.source_date = None

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self.title = True
        if tag == "script" and dict(attrs).get("id") == "store-data":
            if dict(attrs).get("type") != "application/json":
                raise ValueError()
            self.payloads.append("")
            self.collect = True

    def handle_data(self, data):
        if self.collect:
            self.payloads[-1] += data
        if self.title and (match := re.search(r"\b\d{4}-\d{2}-\d{2}\b", data)):
            self.source_date = match[0]

    def handle_endtag(self, tag):
        if tag == "title":
            self.title = False
        elif tag == "script":
            self.collect = False


def _unique_keys(pairs):
    row = dict(pairs)
    if len(row) != len(pairs):
        raise ValueError()
    return row


def read_directory(*, with_names=False):
    raw = _download()
    page = _Page()
    try:
        page.feed(raw.decode("utf-8-sig"))
        page.close()
        payload, = page.payloads
        rows = json.loads(payload, object_pairs_hook=_unique_keys)
        if not isinstance(rows, list) or not rows or page.collect:
            raise ValueError()
        clean = []
        for row in rows:
            if not isinstance(row, dict) or any(
                key not in row or (row[key] is not None and not isinstance(row[key], str)) for key in FIELDS
            ):
                raise ValueError()
            item = {key: (row[key] or "").strip() for key in FIELDS}
            if with_names:
                for key in ("supervisor", "person"):
                    value = row.get(key)
                    item[key] = value.strip() if isinstance(value, str) else ""
            clean.append(item)
    except (ValueError, RecursionError, AssertionError):
        raise DirectoryError("无法识别服务店总表，请检查页面中的门店数据和字段。") from None
    return clean, page.source_date


def _valid(address):
    return ".." not in address and ADDRESS.fullmatch(address) is not None


def organization_owners(stores, rows):
    """Resolve names from all active stores, independently of email eligibility."""
    by_code = defaultdict(list)
    identities = defaultdict(set)
    for row in rows:
        by_code[row["code"].upper()].append(row)
        if row["status"] not in ACTIVE:
            continue
        for path, name, address in (
            ((row["region"],), "supervisor", "superEmail"),
            ((row["region"], row["area"]), "person", "personEmail"),
        ):
            identities[path].add((row.get(name, ""), row[address].lower()))
    counts = Counter(s["service_store_code"].upper() for s in stores)
    result = {}
    for store in stores:
        code = store["service_store_code"].upper()
        if not store.get("eligible") or not code or counts[code] != 1 or len(by_code[code]) != 1:
            continue
        entry = by_code[code][0]
        parts = store["region"].split(" / ")
        if (entry["status"] not in ACTIVE or not entry["company"] or entry["company"] != store["name"]
                or len(parts) != 3 or parts[1:] != [entry["region"], entry["area"]]):
            continue
        for depth in (2, 3):
            candidates = identities[tuple(parts[1:depth])]
            if len(candidates) != 1:
                continue
            name, address = next(iter(candidates))
            if (re.fullmatch(r"[\u3400-\u9fffA-Za-z· .-]{1,40}", name)
                    and _valid(address) and address.endswith("@byd.com")):
                result[" / ".join(parts[:depth])] = name
    return result


def match_recipients(stores, rows, source_date, lead_store_counts, coverage=None):
    """Build the mailing list and ranking together from the same confirmed stores."""
    by_code = defaultdict(list)
    owners = defaultdict(set)
    area_leads = defaultdict(set)
    supervisors = defaultdict(set)
    for row in rows:
        code = row["code"].upper()
        by_code[code].append(row)
        owners[row["email"].lower()].add(code)
        if row["status"] in ACTIVE:
            if row["personEmail"]:
                area_leads[row["region"], row["area"]].add(row["personEmail"].lower())
            if row["superEmail"]:
                supervisors[row["region"]].add(row["superEmail"].lower())

    # An inactive store sharing a code still makes the address ambiguous.
    counts = Counter(store["service_store_code"].upper() for store in stores)
    candidates = [store for store in stores if store["assigned"] > 0]
    confirmed = []
    issues = []
    branches, managers = set(), set()
    missing = 0
    for store in candidates:
        code = store["service_store_code"].upper()
        entries = by_code.get(code)
        if not code or not entries:
            reason = "引擎缺少服务店编码" if not code else "总表中没有此编码"
            missing += 1
        elif counts[code] != 1 or len(entries) != 1:
            reason = "服务店编码重复"
        else:
            row = entries[0]
            path = store["region"].split(" / ")
            branch, manager, supervisor = (row[key].lower() for key in ("email", "personEmail", "superEmail"))
            if row["status"] not in ACTIVE:
                reason = "售前撤销店，需核实" if row["status"] == "售前撤销店" else "服务店状态待核实"
            elif any(char in store["name"] for char in ("@", "＠", "\r", "\n", "://")):
                reason = "门店名称异常"
            elif not row["company"] or row["company"] != store["name"]:
                reason = "公司全称不一致"
            elif len(path) != 3 or not all(path) or path[1:] != [row["region"], row["area"]]:
                reason = "大区或区域归属不符"
            elif (not all(_valid(address) for address in (branch, manager, supervisor))
                  or not branch.endswith("@bydauto.com.cn")
                  or not all(address.endswith("@byd.com") for address in (manager, supervisor))):
                reason = "邮箱缺失、格式或域名异常"
            elif supervisor in owners or manager in owners:
                reason = "管理人员邮箱与门店邮箱冲突"
            elif len(owners[branch]) != 1 or branch.split("@")[0] != code.lower():
                reason = "门店邮箱与编码不符或被多店使用"
            elif (len(area_leads[row["region"], row["area"]]) != 1
                  or len(supervisors[row["region"]]) != 1):
                reason = "区域负责人或大区督导邮箱不一致"
            else:
                branches.add(branch)
                managers.update((manager, supervisor))
                confirmed.append(store)
                continue
        issues.append(dict(store_id=store["store_id"], reason=reason))

    # Version only the reconciliation fields. Unrelated phone or style changes are immaterial.
    version = sha256(json.dumps([source_date, rows], ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    result = dict(version=version, source_date=source_date, branches=sorted(branches), managers=sorted(managers),
                  matched=len(confirmed), missing=missing, issues=issues, mail=mail_summary(confirmed, coverage))
    candidate_ids = {store["store_id"] for store in candidates}
    return with_impact(result, (group for group in lead_store_counts if not candidate_ids.isdisjoint(group[0])))


def with_impact(result, lead_store_counts):
    """Count a transfer once per affected store but only once in the combined total."""
    uncovered = {issue["store_id"] for issue in result["issues"]}
    per_store = Counter()
    total = affected = 0
    for store_ids, count in lead_store_counts:
        total += count
        if not uncovered.isdisjoint(store_ids):
            affected += count
            for store_id in store_ids:
                per_store[store_id] += count
    issues = [dict(issue, lead_count=per_store[issue["store_id"]]) for issue in result["issues"]]
    issues.sort(key=lambda issue: (-issue["lead_count"], issue["store_id"]))
    return dict(result, issues=issues, affected_leads=affected, total_leads=total)
