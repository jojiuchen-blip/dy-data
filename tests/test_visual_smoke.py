from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from collections import deque
from collections.abc import Generator
from datetime import date, datetime, timezone
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from threading import Thread

import pytest
from fastapi import HTTPException, Request
from playwright.sync_api import Browser, Page, expect, sync_playwright
from openpyxl import Workbook
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
import uvicorn


REPO_ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = REPO_ROOT / "apps" / "web"
DESIGN_SYSTEM_HTML = REPO_ROOT / "docs" / "design-system" / "index.html"
COMMISSION_MOCK_HTML = REPO_ROOT / "docs" / "commission-dashboard-navigation-mock.html"
HOST = "127.0.0.1"
VIEWPORTS = [
    (390, 844),
    (768, 1024),
    (1440, 900),
]

RUNTIME_SURFACES = [
    ("home", "/", "抖音经营数据引擎", "heading"),
    ("metrics-douyin-ranking", "/metrics/douyin-ranking", "抖音经营打榜看板", "heading"),
    ("ranking", "/ranking", "全国门店月度榜单", "heading"),
    ("sales", "/sales", "核销表现", "heading"),
    ("clues", "/clues", "经营线索概览", "text"),
    ("clue-details", "/clues/details", "线索跟进列表", "text"),
    ("settlement", "/settlement", "单店分账", "heading"),
    ("order-details", "/details", "推广费订单明细", "heading"),
    ("admin-home", "/admin", "抖音经营中枢后台", "heading"),
    ("admin-accounts", "/admin/accounts", "账号管理", "heading"),
    ("admin-rules", "/admin/rules", "商品分账规则管理", "heading"),
    ("admin-sync", "/admin/sync", "数据同步管理", "text"),
    ("admin-clue-allocation", "/admin/clue-allocation", "线索分配", "heading"),
    (
        "admin-clue-allocation-rules",
        "/admin/clue-allocation/rules",
        "线索分配",
        "heading",
    ),
    (
        "admin-clue-allocation-trial",
        "/admin/clue-allocation/trial",
        "线索分配",
        "heading",
    ),
    (
        "admin-clue-allocation-records",
        "/admin/clue-allocation/records",
        "线索分配",
        "heading",
    ),
    (
        "admin-clue-allocation-headquarters",
        "/admin/clue-allocation/headquarters",
        "线索分配",
        "heading",
    ),
    ("admin-feedback", "/admin/feedback", "用户建议", "heading"),
    (
        "admin-product-types",
        "/admin/product-types",
        "商品口径",
        "heading",
    ),
]


def stop_process_tree(process: subprocess.Popen[str]) -> None:
    """Stop Vite reliably on Windows without making fixture teardown fail."""
    if process.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    else:
        process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        try:
            process.kill()
        except OSError:
            pass
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass

sys.path.insert(0, str(REPO_ROOT / "apps" / "api"))
from publication_fixture_helpers import publish_fixture
from dy_api.auth import AuthContext, get_current_user  # noqa: E402
from dy_api.access_control import ALL_PAGE_KEYS, STORE_DEFAULT_PAGE_KEYS  # noqa: E402
from dy_api.main import create_app  # noqa: E402
from dy_api.routes import admin as admin_routes  # noqa: E402
from dy_api.routes._data import get_data_store, get_session_dependency  # noqa: E402


def browser_auth_context(request: Request, store_id: str) -> AuthContext:
    """Explicit synthetic identity and scope, independent of the admin role name."""
    identity = request.cookies.get("dy_e2e_role", "admin")
    if identity == "anonymous":
        raise HTTPException(status_code=401, detail="Synthetic expired session")
    is_store = identity == "store"
    scope = "specified" if identity in {"store", "admin_restricted"} else "none" if identity == "admin_none" else "all"
    return AuthContext(
        user_id=f"live-{identity}", username=f"live-{identity}", display_name=f"Live {identity}",
        role="store" if is_store else "admin", auth_type="user",
        store_scope_mode=scope, store_ids=(store_id,) if scope == "specified" else (),
        page_keys=tuple(STORE_DEFAULT_PAGE_KEYS) if is_store else tuple(ALL_PAGE_KEYS),
    )
from apps.api.dy_api.models import (  # noqa: E402
    Base,
    AggStoreRanking,
    DimSkuProductRule,
    DimStore,
    FinanceImportBatch,
    FinanceImportRow,
    InvoiceRecord,
    InvoiceStatusEvent,
    JobRun,
    PromotionInvoice,
    PromotionInvoiceAllocation,
    PromotionInvoiceNumberRegistry,
    SapSuggestion,
    SettlementDispute,
    SettlementDisputeOrder,
    SettlementFeeResult,
    SettlementFeeResultCurrent,
    SettlementStatement,
    SettlementStatementConfirmation,
    SettlementStatementEntry,
    SettlementStatementLine,
    StoreFinanceProfile,
)


class LiveSettlementStore:
    """Deterministic reporting source served through the real FastAPI stack."""

    stores = [
        {"store_id": "store_001", "store_name": "上海浦东体验中心"},
        {"store_id": "store_002", "store_name": "上海虹桥服务中心"},
    ]

    def list_stores(self, scope_store_ids=None):
        if scope_store_ids is None:
            return self.stores
        allowed = set(scope_store_ids)
        return [store for store in self.stores if store["store_id"] in allowed]

    def commission_rules_summary(self):
        return {"non_commission_owner_accounts": [], "commission_skus": []}

    def list_product_types(self, scope_store_ids=None):
        if scope_store_ids is not None and not self.list_stores(scope_store_ids):
            return ["all"]
        return ["all", "basic_service"]

    def list_product_scopes(self):
        return ["all", "精诚养车"]

    def product_scope_type_map(self):
        return {"精诚养车": ["basic_service"]}

    def list_sale_months(self):
        return ["2026-08"]

    def list_verify_months(self):
        return ["2026-08"]

    def list_statement_months(self):
        return ["2026-08"]

    def store_exists(self, store_id: str):
        return any(store["store_id"] == store_id for store in self.stores)

    def monthly_settlement_context_exists(self, store_id: str, month: str):
        return self.store_exists(store_id) and month == "2026-08"

    def store_ranking_report(self, filters: dict):
        row = {
            "rank": 1,
            "store_id": "store_001",
            "store_name": "上海浦东体验中心",
            "sales_order_count": 3,
            "sales_amount_cent": 30000,
            "verified_order_count": 2,
            "verified_amount_cent": 20000,
            "promotion_net_fee_cent": 1600,
            "management_net_fee_cent": 900,
            "net_settlement_reference_cent": 700,
        }
        return {
            "period_type": filters["period_type"],
            "period_key": filters["period_key"],
            "product_scope": filters["product_scope"],
            "product_type": filters["product_type"],
            "formal_period_start_month": "2026-08",
            "scope_mode": filters["scope_mode"],
            "totals": {key: value for key, value in row.items() if key not in {"rank", "store_id", "store_name"}},
            "list": [row],
            "total": 1,
            "page": filters["page"],
            "page_size": filters["page_size"],
        }

    def monthly_settlement_report(self, filters: dict):
        return {
            "store": {"store_id": filters["store_id"], "store_name": "上海浦东体验中心"},
            "month": filters["month"],
            "product_scope": filters["product_scope"],
            "product_type": filters["product_type"],
            "is_formal_period": True,
            "statement": None,
            "metrics": {
                "sales_order_count": 3,
                "sales_amount_cent": 30000,
                "verified_order_count": 2,
                "verified_amount_cent": 20000,
                "promotion_base_cent": 21000,
                "promotion_original_fee_cent": 1680,
                "promotion_adjustment_fee_cent": -80,
                "promotion_net_fee_cent": 1600,
                "management_base_cent": 10000,
                "management_original_fee_cent": 1000,
                "management_adjustment_fee_cent": -100,
                "management_net_fee_cent": 900,
                "net_settlement_reference_cent": 700,
            },
            "lines": [
                {
                    "statement_line_id": None,
                    "fee_direction": "PROMOTION",
                    "product_scope": "精诚养车",
                    "product_type": "basic_service",
                    "original_entry_count": 1,
                    "adjustment_entry_count": 1,
                    "original_base_cent": 22000,
                    "adjustment_base_cent": -1000,
                    "net_base_cent": 21000,
                    "original_fee_cent": 1680,
                    "adjustment_fee_cent": -80,
                    "net_fee_cent": 1600,
                    "min_fee_rate": "0.080000",
                    "max_fee_rate": "0.080000",
                    "rule_version_count": 1,
                    "fee_rates": ["0.080000"],
                    "rule_versions": ["rule-v1"],
                },
                {
                    "statement_line_id": None,
                    "fee_direction": "MANAGEMENT",
                    "product_scope": "精诚养车",
                    "product_type": "basic_service",
                    "original_entry_count": 1,
                    "adjustment_entry_count": 0,
                    "original_base_cent": 10000,
                    "adjustment_base_cent": 0,
                    "net_base_cent": 10000,
                    "original_fee_cent": 1000,
                    "adjustment_fee_cent": 0,
                    "net_fee_cent": 1000,
                    "min_fee_rate": "0.100000",
                    "max_fee_rate": "0.100000",
                    "rule_version_count": 1,
                    "fee_rates": ["0.100000"],
                    "rule_versions": ["rule-v1"],
                },
            ],
        }

    def order_fee_details(self, filters: dict):
        from fastapi import HTTPException

        if filters.get("statement_id") == "expired":
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "SOURCE_CONTEXT_EXPIRED",
                    "message": "来源上下文已过期",
                    "errors": [],
                    "requestId": "req-live-expired",
                },
            )
        rows = [] if filters.get("q") == "missing" else [{
            "fee_result_id": "fee-live-1",
            "statement_entry_id": None,
            "order_id": "ORDER-LIVE-001",
            "coupon_id": "COUPON-LIVE-001",
            "order_status": "paid",
            "coupon_status": "verified",
            "fee_direction": filters["fee_direction"],
            "original_business_month": "2026-08",
            "sale_month": "2026-08",
            "verify_month": "2026-08",
            "rule_match_date": "2026-08-02",
            "sale_time": "2026-08-02T08:00:00+08:00",
            "verify_time": "2026-08-03T08:00:00+08:00",
            "sale_store_id": "store_001",
            "sale_store_name": "上海浦东体验中心",
            "verify_store_id": "store_001",
            "verify_store_name": "上海浦东体验中心",
            "sku_id": "sku_live_001",
            "sku_name": "基础养护 SKU",
            "product_name": "基础养护",
            "product_scope": "精诚养车",
            "product_type": "basic_service",
            "sale_channel": "LIVE",
            "source_amount_cent": 10000,
            "refunded_amount_cent": 1000,
            "original_base_cent": 10000,
            "fee_rate": "0.080000",
            "original_fee_cent": 800,
            "adjustment_base_cent": -1000,
            "adjustment_fee_cent": -80,
            "adjusted_net_base_cent": 9000,
            "adjusted_net_fee_cent": 720,
            "rule_version": "rule-v1",
            "result_status": "VALID",
            "data_status": "ADJUSTED",
            "statement_id": None,
            "statement_line_id": None,
            "statement_status": None,
            "adjustments": [],
        }]
        return {
            "context": {
                "statement_id": filters.get("statement_id"),
                "statement_line_id": filters.get("statement_line_id"),
                "store_id": filters.get("store_id"),
                "month": filters.get("month"),
                "sale_month": filters.get("sale_month"),
                "verify_month": filters.get("verify_month"),
                "fee_direction": filters["fee_direction"],
                "product_scope": filters["product_scope"],
                "product_type": filters["product_type"],
                "fee_rates": filters.get("fee_rates", []),
                "rule_versions": filters.get("rule_versions", []),
                "data_status": filters.get("data_status"),
                "q": filters.get("q"),
                "statement_status": None,
            },
            "list": rows,
            "total": len(rows),
            "page": filters["page"],
            "page_size": filters["page_size"],
        }

    def order_fee_details_export_csv(self, filters: dict):
        if filters.get("q") == "export-empty":
            return ""
        return "订单ID,券ID,费用方向,规则版本\r\nORDER-LIVE-001,COUPON-LIVE-001,PROMOTION,rule-v1\r\n"

    def export_filter_header(self, filters: dict):
        return json.dumps(
            {key: value for key, value in filters.items() if value not in (None, "", "all") and key not in {"page", "page_size"}},
            ensure_ascii=True,
            sort_keys=True,
        )


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((HOST, 0))
        return int(sock.getsockname()[1])


def wait_for_url(url: str, timeout_seconds: float = 30.0) -> None:
    deadline = time.monotonic() + timeout_seconds
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                if response.status < 500:
                    return
        except Exception as error:  # pragma: no cover - only used for diagnostics
            last_error = error
        time.sleep(0.25)
    raise RuntimeError(f"Timed out waiting for {url}: {last_error}")


@pytest.fixture(scope="session")
def vite_base_url() -> Generator[str]:
    node = shutil.which("node")
    vite_script = WEB_DIR / "node_modules" / "vite" / "bin" / "vite.js"
    if node is None or not vite_script.exists():
        pytest.skip("Node.js and Vite are required for visual smoke tests")

    port = find_free_port()
    env = os.environ.copy()
    env["VITE_USE_MOCKS"] = "true"
    process = subprocess.Popen(
        [
            node,
            str(vite_script),
            "--host",
            HOST,
            "--port",
            str(port),
        ],
        cwd=WEB_DIR,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    output_lines: deque[str] = deque(maxlen=200)

    def drain_output() -> None:
        if process.stdout is None:
            return
        for line in process.stdout:
            output_lines.append(line.rstrip())

    output_thread = Thread(target=drain_output, name="vite-output-drain", daemon=True)
    output_thread.start()

    base_url = f"http://{HOST}:{port}"
    try:
        wait_for_url(base_url)
        yield base_url
    except Exception:
        output = "\n".join(output_lines)
        raise RuntimeError(f"Vite dev server did not start.\n{output}") from None
    finally:
        stop_process_tree(process)
        output_thread.join(timeout=1)


@pytest.fixture(scope="session")
def vite_real_api_base_url() -> Generator[str]:
    node = shutil.which("node")
    vite_script = WEB_DIR / "node_modules" / "vite" / "bin" / "vite.js"
    if node is None or not vite_script.exists():
        pytest.skip("Node.js and Vite are required for visual smoke tests")

    port = find_free_port()
    env = os.environ.copy()
    env["VITE_USE_MOCKS"] = "false"
    process = subprocess.Popen(
        [
            node,
            str(vite_script),
            "--host",
            HOST,
            "--port",
            str(port),
        ],
        cwd=WEB_DIR,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )

    base_url = f"http://{HOST}:{port}"
    try:
        wait_for_url(base_url)
        yield base_url
    except Exception:
        output = ""
        if process.stdout is not None:
            output = process.stdout.read()
        raise RuntimeError(f"Vite dev server did not start.\n{output}") from None
    finally:
        stop_process_tree(process)


@pytest.fixture(scope="session")
def vite_clue_demo_base_url() -> Generator[str]:
    node = shutil.which("node")
    vite_script = WEB_DIR / "node_modules" / "vite" / "bin" / "vite.js"
    if node is None or not vite_script.exists():
        pytest.skip("Node.js and Vite are required for clue demo browser tests")

    port = find_free_port()
    env = os.environ.copy()
    env["VITE_USE_MOCKS"] = "false"
    env["VITE_DEMO_MODE"] = "true"
    process = subprocess.Popen(
        [node, str(vite_script), "--host", HOST, "--port", str(port)],
        cwd=WEB_DIR,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    base_url = f"http://{HOST}:{port}"
    try:
        wait_for_url(base_url)
        yield base_url
    finally:
        stop_process_tree(process)


@pytest.fixture(scope="session")
def live_fastapi_base_url(tmp_path_factory) -> Generator[str]:
    from apps.api.dy_api.dashboard_publications import commission_monthly, finance

    port = find_free_port()
    previous_cors = os.environ.get("DY_API_CORS_ORIGINS")
    os.environ["DY_API_CORS_ORIGINS"] = "*"
    app = create_app()
    database_path = tmp_path_factory.mktemp("live-settlement-api") / "settlement.sqlite3"
    engine = create_engine(
        f"sqlite+pysqlite:///{database_path.as_posix()}",
        connect_args={"check_same_thread": False}, future=True,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False)
    seed_store = LiveSettlementStore()
    with factory() as session:
        session.add_all([DimStore(**row) for row in seed_store.stores])
        session.add(DimSkuProductRule(sku_id="sku-live", product_scope="精诚养车", product_type="basic_service"))
        for period_type, code in (("MONTHLY", 1), ("CUMULATIVE", 2)):
            report = seed_store.store_ranking_report({"period_type": period_type,
                "period_key": "2026-08", "product_scope": "all", "product_type": "all",
                "scope_mode": "AUTHORIZED", "page": 1, "page_size": 20})
            session.add_all([AggStoreRanking(
                period_type=code, period_key="2026-08", month="2026-08",
                product_scope="all", product_type="all",
                **{key: value for key, value in row.items() if key != "rank"},
            ) for row in report["list"]])

        def build_ranking(session, publication_id, cutoff):
            stats = finance.build_settlement(session, publication_id, cutoff)
            session.execute(commission_monthly.rows.insert().values(
                publication_id=publication_id, month="2026-08", store_id="store_001",
                store_name="上海浦东体验中心", product_type="basic_service", is_formal=True,
                sales_commission_base_cent=10000, verified_commission_base_cent=10000,
                promotion_month_fee_cent=800,
            ))
            return stats

        publish_fixture(session, "settlement", builder=build_ranking)

    def data_store():
        with factory() as session:
            store = LiveSettlementStore()
            store.session = session
            yield store

    def current_user(request: Request):
        return browser_auth_context(request, "store_001")

    app.dependency_overrides[get_current_user] = current_user
    app.dependency_overrides[get_data_store] = data_store
    config = uvicorn.Config(app, host=HOST, port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    base_url = f"http://{HOST}:{port}"
    try:
        wait_for_url(f"{base_url}/docs")
        yield base_url
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        app.dependency_overrides.clear()
        engine.dispose()
        if previous_cors is None:
            os.environ.pop("DY_API_CORS_ORIGINS", None)
        else:
            os.environ["DY_API_CORS_ORIGINS"] = previous_cors


@pytest.fixture(scope="session")
def vite_live_api_base_url(live_fastapi_base_url: str) -> Generator[str]:
    node = shutil.which("node")
    vite_script = WEB_DIR / "node_modules" / "vite" / "bin" / "vite.js"
    if node is None or not vite_script.exists():
        pytest.skip("Node.js and Vite are required for live API browser tests")

    port = find_free_port()
    env = os.environ.copy()
    env["VITE_USE_MOCKS"] = "false"
    env["VITE_API_BASE_URL"] = f"{live_fastapi_base_url}/api/v1"
    process = subprocess.Popen(
        [
            node,
            str(vite_script),
            "--host",
            HOST,
            "--port",
            str(port),
        ],
        cwd=WEB_DIR,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    base_url = f"http://{HOST}:{port}"
    try:
        wait_for_url(base_url)
        yield base_url
    finally:
        stop_process_tree(process)


LIVE_ADMIN_SESSION_FACTORIES: dict[str, sessionmaker] = {}


def _seed_live_admin_complete_billing_sources(session) -> None:
    """Complete synthetic protected bills without changing existing UI amounts.

    The two existing detail orders retain 128641/32000 cents. Their bill
    headers already included the remaining amounts below; independent source
    identities make that existing scope explicit without changing those orders.
    """
    for store_id, direction, fee in (
        ("store-1", 1, 12_735_409), ("store-1", 2, 288_000),
        ("store-2", 1, 7_642_000), ("store-2", 2, 230_000),
    ):
        name = "promotion" if direction == 1 else "management"
        identity = f"uat-bill-remainder-{store_id}-{name}"
        line_id = f"uat-line-{name}" + ("-store-2" if store_id == "store-2" else "")
        base = fee * 10
        session.add(SettlementFeeResult(
            fee_result_id=identity, coupon_id=identity, order_id=f"order-{identity}",
            fee_direction=direction, result_version=1, original_business_month="2026-08",
            rule_match_date=date(2026, 8, 5), sale_store_id=store_id, verify_store_id=store_id,
            sku_id=f"SKU-{identity}", product_scope="精诚养车", product_type="养车服务",
            sale_channel_normalized="LIVE", source_amount_cent=base, refunded_amount_cent=0,
            fee_base_cent=base, fee_rate=Decimal("0.100000"), fee_amount_cent=fee,
            rule_version="uat-rule-v1", scope_rule_version="uat-scope-v1", result_status=1,
            calculation_run_id=identity, calculated_at=datetime(2026, 8, 5, 9, tzinfo=timezone.utc),
        ))
        session.add(SettlementFeeResultCurrent(coupon_id=identity, fee_direction=direction, fee_result_id=identity))
        session.add(SettlementStatementEntry(
            statement_entry_id=f"entry-{identity}", statement_id=f"uat-statement-{store_id}",
            statement_line_id=line_id, source_type=1, source_record_id=identity, original_fee_result_id=identity,
            coupon_id=identity, order_id=f"order-{identity}", fee_direction=direction,
            original_business_month="2026-08", statement_posting_month="2026-08",
            product_scope="精诚养车", product_type="养车服务", base_amount_cent=base,
            fee_amount_cent=fee, rule_version="uat-rule-v1", product_name_snapshot="合成账单范围内其他费用",
            sku_id_snapshot=f"SKU-{identity}", received_amount_cent_snapshot=base,
            fee_rate_snapshot=Decimal("0.100000"), sale_store_id_snapshot=store_id,
            verify_store_id_snapshot=store_id, sale_channel_snapshot="live",
        ))
    session.flush()
    for store_id in ("store-1", "store-2"):
        statement_id = f"uat-statement-{store_id}"
        bill = session.scalar(select(SettlementStatement).where(SettlementStatement.statement_id == statement_id))
        for direction, name in ((1, "promotion"), (2, "management")):
            entries = list(session.scalars(select(SettlementStatementEntry).where(
                SettlementStatementEntry.statement_id == statement_id,
                SettlementStatementEntry.fee_direction == direction,
            )))
            fee = sum(entry.fee_amount_cent for entry in entries)
            base = sum(entry.base_amount_cent for entry in entries)
            assert fee == getattr(bill, f"{name}_original_fee_cent") == getattr(bill, f"{name}_net_fee_cent")
            assert getattr(bill, f"{name}_adjustment_fee_cent") == 0
            session.add(SettlementStatementLine(
                statement_line_id=entries[0].statement_line_id, statement_id=statement_id, fee_direction=direction,
                product_scope="精诚养车", product_type="养车服务", original_entry_count=len(entries),
                adjustment_entry_count=0, original_base_cent=base, adjustment_base_cent=0, net_base_cent=base,
                original_fee_cent=fee, adjustment_fee_cent=0, net_fee_cent=fee,
            ))
    session.commit()


@pytest.fixture(scope="session")
def live_admin_fastapi_base_url(tmp_path_factory) -> Generator[str]:
    port = find_free_port()
    previous_cors = os.environ.get("DY_API_CORS_ORIGINS")
    previous_test_mode = os.environ.get("DY_API_TEST_MODE")
    os.environ["DY_API_CORS_ORIGINS"] = "*"
    os.environ["DY_API_TEST_MODE"] = "true"
    # Browser pages issue concurrent API requests. Each session needs its own
    # connection; StaticPool shared one in-memory connection across threads.
    database_path = tmp_path_factory.mktemp("live-admin-api") / "admin.sqlite3"
    engine = create_engine(
        f"sqlite+pysqlite:///{database_path.as_posix()}",
        connect_args={"check_same_thread": False},
        future=True,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
    with factory() as session:
        session.add_all([
            DimSkuProductRule(
                sku_id=f"SKU-LIVE-ADMIN-{index:03d}",
                sku_name=f"真实联调保养 SKU {index}",
                product_id=f"PRODUCT-LIVE-{index:03d}",
                product_name=f"真实联调基础保养 {index}",
                spu_id=f"SPU-LIVE-{index:03d}",
                product_scope="正式产品范围" if index == 5 else "原产品范围",
                product_type="正式商品类型" if index == 5 else "原商品类型",
                is_service_product=False,
                creator_account_id="creator-live-001",
                creator_account_name="创建账号",
                owner_account_id="owner-live-001",
                owner_account_name="归属商户",
                product_status_normalized="ACTIVE",
                is_active_product=True,
            )
            for index in range(1, 6)
        ])
        session.add_all(
            [
                DimStore(
                    store_id="store-1",
                    store_name="深圳临港认证服务店",
                    is_active=True,
                ),
                DimStore(
                    store_id="store-2",
                    store_name="杭州滨江直营服务店",
                    is_active=True,
                ),
                FinanceImportBatch(
                    batch_id="uat-basic-info-import",
                    import_type=1,
                    statement_month="2026-08",
                    file_name="finance-basic-info-uat.csv",
                    file_sha256="a" * 64,
                    normalized_sha256="b" * 64,
                    read_version=0,
                    current_version=1,
                    batch_status=5,
                    total_rows=2,
                    success_rows=2,
                    error_rows=0,
                    content_changed=True,
                    submitted_by="uat-finance-admin",
                    committed_by="uat-finance-admin",
                    submitted_at=datetime(2026, 8, 8, 8, tzinfo=timezone.utc),
                    committed_at=datetime(2026, 8, 8, 8, 5, tzinfo=timezone.utc),
                ),
                StoreFinanceProfile(
                    profile_id="uat-store-1-finance-v1",
                    store_id="store-1",
                    profile_type=1,
                    source_type=1,
                    version_no=1,
                    is_current=True,
                    store_name_snapshot="深圳临港认证服务店",
                    sap_code="S1002846",
                    initial_sap_code="S1002846",
                    service_store_code="STORE-02846",
                    factory_confirmed=True,
                    confirmed_at=datetime(2026, 8, 8, 8, 5, tzinfo=timezone.utc),
                    import_batch_id="uat-basic-info-import",
                    created_at=datetime(2026, 8, 8, 8, 5, tzinfo=timezone.utc),
                    updated_at=datetime(2026, 8, 8, 8, 5, tzinfo=timezone.utc),
                ),
                StoreFinanceProfile(
                    profile_id="uat-store-2-finance-v1",
                    store_id="store-2",
                    profile_type=1,
                    source_type=1,
                    version_no=1,
                    is_current=True,
                    store_name_snapshot="杭州滨江直营服务店",
                    sap_code="S1003178",
                    initial_sap_code="S1003178",
                    service_store_code="STORE-03178",
                    factory_confirmed=True,
                    confirmed_at=datetime(2026, 8, 8, 8, 5, tzinfo=timezone.utc),
                    import_batch_id="uat-basic-info-import",
                    created_at=datetime(2026, 8, 8, 8, 5, tzinfo=timezone.utc),
                    updated_at=datetime(2026, 8, 8, 8, 5, tzinfo=timezone.utc),
                ),
                SapSuggestion(
                    suggestion_id="uat-store-1-sap-suggestion",
                    store_id="store-1",
                    version_no=1,
                    is_current=True,
                    suggested_sap_code="S1002999",
                    suggestion_note="门店维护值与财务导入值不一致",
                    suggestion_status=1,
                    submitted_by="uat-store-user",
                    submitted_at=datetime(2026, 8, 9, 8, tzinfo=timezone.utc),
                ),
                SettlementStatement(
                    statement_id="uat-statement-store-1",
                    store_id="store-1",
                    statement_month="2026-08",
                    version_no=1,
                    is_current=True,
                    statement_status=4,
                    promotion_original_fee_cent=12_864_050,
                    promotion_adjustment_fee_cent=0,
                    promotion_net_fee_cent=12_864_050,
                    management_original_fee_cent=320_000,
                    management_adjustment_fee_cent=0,
                    management_net_fee_cent=320_000,
                    store_name_snapshot="深圳临港认证服务店",
                    sap_code_snapshot="S1002846",
                    store_snapshot_status="LIVE_CAPTURED",
                    store_snapshot_profile_id="uat-store-1-finance-v1",
                    created_at=datetime(2026, 8, 5, tzinfo=timezone.utc),
                ),
                SettlementStatement(
                    statement_id="uat-statement-store-2",
                    store_id="store-2",
                    statement_month="2026-08",
                    version_no=1,
                    is_current=True,
                    statement_status=4,
                    promotion_original_fee_cent=7_642_000,
                    promotion_adjustment_fee_cent=0,
                    promotion_net_fee_cent=7_642_000,
                    management_original_fee_cent=230_000,
                    management_adjustment_fee_cent=0,
                    management_net_fee_cent=230_000,
                    store_name_snapshot="杭州滨江直营服务店",
                    sap_code_snapshot="S1003178",
                    store_snapshot_status="LIVE_CAPTURED",
                    store_snapshot_profile_id="uat-store-2-finance-v1",
                    created_at=datetime(2026, 8, 5, tzinfo=timezone.utc),
                ),
                SettlementStatementConfirmation(
                    confirmation_id="uat-store-1-promotion-confirmation",
                    statement_id="uat-statement-store-1",
                    fee_direction=1,
                    confirmation_status=1,
                    confirmed_amount_cent=12_864_050,
                    confirmed_by="uat-store-1-user",
                    confirmed_at=datetime(2026, 8, 6, tzinfo=timezone.utc),
                ),
                SettlementStatementConfirmation(
                    confirmation_id="uat-store-1-management-confirmation",
                    statement_id="uat-statement-store-1",
                    fee_direction=2,
                    confirmation_status=1,
                    confirmed_amount_cent=320_000,
                    confirmed_by="uat-store-1-user",
                    confirmed_at=datetime(2026, 8, 6, tzinfo=timezone.utc),
                ),
                SettlementStatementConfirmation(
                    confirmation_id="uat-store-2-promotion-confirmation",
                    statement_id="uat-statement-store-2",
                    fee_direction=1,
                    confirmation_status=1,
                    confirmed_amount_cent=7_642_000,
                    confirmed_by="uat-store-2-user",
                    confirmed_at=datetime(2026, 8, 6, tzinfo=timezone.utc),
                ),
                SettlementStatementConfirmation(
                    confirmation_id="uat-store-2-management-confirmation",
                    statement_id="uat-statement-store-2",
                    fee_direction=2,
                    confirmation_status=1,
                    confirmed_amount_cent=230_000,
                    confirmed_by="uat-store-2-user",
                    confirmed_at=datetime(2026, 8, 6, tzinfo=timezone.utc),
                ),
                PromotionInvoice(
                    invoice_id="uat-promotion-invoice-approved",
                    physical_invoice_id="uat-promotion-physical-approved",
                    store_id="store-1",
                    version_no=1,
                    version_kind=1,
                    is_current=True,
                    invoice_number="25322000001784352160",
                    invoice_date=date(2026, 8, 8),
                    invoice_amount_cent=12_864_050,
                    buyer_name="比亚迪汽车销售有限公司",
                    tax_rate_percent=6,
                    invoice_status=3,
                    registered_by="uat-store-1-user",
                    registered_at=datetime(2026, 8, 8, 8, 42, tzinfo=timezone.utc),
                ),
                PromotionInvoiceAllocation(
                    allocation_id="uat-promotion-allocation-approved",
                    invoice_id="uat-promotion-invoice-approved",
                    store_id="store-1",
                    statement_id="uat-statement-store-1",
                    statement_month="2026-08",
                    settlement_batch_month="2026-08",
                    allocated_amount_cent=12_864_050,
                    is_current=True,
                ),
                PromotionInvoice(
                    invoice_id="uat-promotion-invoice-rejected",
                    physical_invoice_id="uat-promotion-physical-rejected",
                    store_id="store-2",
                    version_no=1,
                    version_kind=1,
                    is_current=True,
                    invoice_number="25322000001784352171",
                    invoice_date=date(2026, 8, 9),
                    invoice_amount_cent=7_642_000,
                    buyer_name="比亚迪汽车销售有限公司",
                    tax_rate_percent=6,
                    invoice_status=4,
                    registered_by="uat-store-2-user",
                    registered_at=datetime(2026, 8, 9, 9, 5, tzinfo=timezone.utc),
                ),
                PromotionInvoiceAllocation(
                    allocation_id="uat-promotion-allocation-rejected",
                    invoice_id="uat-promotion-invoice-rejected",
                    store_id="store-2",
                    statement_id="uat-statement-store-2",
                    statement_month="2026-08",
                    settlement_batch_month="2026-09",
                    allocated_amount_cent=7_642_000,
                    is_current=True,
                ),
                InvoiceStatusEvent(
                    event_id="uat-promotion-approved-event",
                    invoice_id="uat-promotion-invoice-approved",
                    event_type=3,
                    from_status=2,
                    to_status=3,
                    operator_id="uat-finance-admin",
                    business_date=date(2026, 8, 12),
                    business_amount_cent=12_864_050,
                    occurred_at=datetime(2026, 8, 12, 1, tzinfo=timezone.utc),
                ),
                InvoiceStatusEvent(
                    event_id="uat-promotion-rejection-event",
                    invoice_id="uat-promotion-invoice-rejected",
                    event_type=4,
                    from_status=2,
                    to_status=4,
                    operator_id="uat-finance-admin",
                    result_reason="发票项目名称不符合开票要求",
                    occurred_at=datetime(2026, 8, 10, 1, tzinfo=timezone.utc),
                ),
                InvoiceRecord(
                    invoice_id="uat-management-invoice",
                    store_id="store-1",
                    statement_month="2026-08",
                    statement_id="uat-statement-store-1",
                    fee_direction=2,
                    version_no=1,
                    is_current=True,
                    invoice_number="12345678901234567891",
                    invoice_date=date(2026, 8, 10),
                    invoice_amount_cent=320_000,
                    invoice_status=3,
                    source_type=2,
                    factory_deduction_date=date(2026, 8, 21),
                    factory_deduction_amount_cent=320_000,
                    registered_by="uat-finance-admin",
                    registered_at=datetime(2026, 8, 12, 8, tzinfo=timezone.utc),
                ),
                SettlementStatementEntry(
                    statement_entry_id="uat-entry-promotion",
                    statement_id="uat-statement-store-1",
                    statement_line_id="uat-line-promotion",
                    source_type=1,
                    source_record_id="uat-fee-promotion",
                    original_fee_result_id="uat-fee-promotion",
                    coupon_id="uat-coupon-promotion",
                    order_id="DY2026071900842",
                    fee_direction=1,
                    original_business_month="2026-08",
                    statement_posting_month="2026-08",
                    product_scope="精诚养车",
                    product_type="养车服务",
                    base_amount_cent=1_286_405,
                    fee_amount_cent=128_641,
                    rule_version="uat-rule-v1",
                    order_status_snapshot="COMPLETED",
                    coupon_status_snapshot="USED",
                    product_name_snapshot="精诚养车国家级养护",
                    sku_id_snapshot="SKU-AC-008",
                    sku_name_snapshot="基础保养套餐",
                    sale_channel_snapshot="live",
                    sale_store_id_snapshot="store-1",
                    sale_store_snapshot="深圳临港认证服务店",
                    verify_store_id_snapshot="store-1",
                    verify_store_snapshot="深圳临港认证服务店",
                    sale_time_snapshot=datetime(2026, 8, 2, 8, tzinfo=timezone.utc),
                    verify_time_snapshot=datetime(2026, 8, 3, 9, tzinfo=timezone.utc),
                    received_amount_cent_snapshot=1_286_405,
                    fee_rate_snapshot=Decimal("0.100000"),
                ),
                SettlementStatementEntry(
                    statement_entry_id="uat-entry-management",
                    statement_id="uat-statement-store-1",
                    statement_line_id="uat-line-management",
                    source_type=1,
                    source_record_id="uat-fee-management",
                    original_fee_result_id="uat-fee-management",
                    coupon_id="uat-coupon-management",
                    order_id="DY20260622001935",
                    fee_direction=2,
                    original_business_month="2026-08",
                    statement_posting_month="2026-08",
                    product_scope="精诚养车",
                    product_type="养车服务",
                    base_amount_cent=320_000,
                    fee_amount_cent=32_000,
                    rule_version="uat-rule-v1",
                    order_status_snapshot="COMPLETED",
                    coupon_status_snapshot="USED",
                    product_name_snapshot="暑期轮胎焕新套餐",
                    sku_id_snapshot="SKU-TYRE-006",
                    sku_name_snapshot="暑期轮胎焕新套餐",
                    sale_channel_snapshot="short_video",
                    sale_store_id_snapshot="store-1",
                    sale_store_snapshot="深圳临港认证服务店",
                    verify_store_id_snapshot="store-1",
                    verify_store_snapshot="深圳临港认证服务店",
                    sale_time_snapshot=datetime(2026, 8, 4, 8, tzinfo=timezone.utc),
                    verify_time_snapshot=datetime(2026, 8, 5, 9, tzinfo=timezone.utc),
                    received_amount_cent_snapshot=320_000,
                    fee_rate_snapshot=Decimal("0.100000"),
                ),
                SettlementDispute(
                    dispute_id="uat-dispute-001",
                    statement_id="uat-statement-store-1",
                    store_id="store-1",
                    statement_month="2026-08",
                    fee_direction=1,
                    dispute_type=3,
                    status=1,
                    disputed_amount_cent=64_050,
                    description="门店申请核验账单金额与冻结订单范围",
                    contact_name="UAT 门店联系人",
                    contact_phone_ciphertext="invalid-uat-ciphertext",
                    evidence_json=[],
                    submitted_by="uat-store-1-user",
                    submitted_at=datetime(2026, 8, 20, tzinfo=timezone.utc),
                ),
                SettlementDisputeOrder(
                    dispute_id="uat-dispute-001",
                    order_id="DY2026071900842",
                    coupon_id="uat-coupon-promotion",
                    disputed_amount_cent=64_050,
                ),
                # --- DYDATA-97 导出浏览器回归所需的最小合成种子（非真实数据） ---
                # /details 需要可下钻的冻结费用事实（settlement_fee_result + current），
                # 否则门店/账期上下文成立但明细为空，导出按钮会被禁用。
                SettlementFeeResult(
                    fee_result_id="uat-fee-promotion",
                    coupon_id="uat-coupon-promotion",
                    order_id="DY2026071900842",
                    fee_direction=1,
                    result_version=1,
                    original_business_month="2026-08",
                    rule_match_date=date(2026, 8, 3),
                    sale_store_id="store-1",
                    verify_store_id="store-1",
                    sku_id="SKU-AC-008",
                    product_scope="精诚养车",
                    product_type="养车服务",
                    sale_channel_normalized="LIVE",
                    source_amount_cent=1_286_405,
                    refunded_amount_cent=0,
                    fee_base_cent=1_286_405,
                    fee_rate=Decimal("0.100000"),
                    fee_amount_cent=128_641,
                    rule_version="uat-rule-v1",
                    scope_rule_version="uat-scope-v1",
                    result_status=1,
                    calculation_run_id="uat-run-promotion",
                    calculated_at=datetime(2026, 8, 5, 9, tzinfo=timezone.utc),
                ),
                SettlementFeeResult(
                    fee_result_id="uat-fee-management",
                    coupon_id="uat-coupon-management",
                    order_id="DY20260622001935",
                    fee_direction=2,
                    result_version=1,
                    original_business_month="2026-08",
                    rule_match_date=date(2026, 8, 5),
                    sale_store_id="store-1",
                    verify_store_id="store-1",
                    sku_id="SKU-TYRE-006",
                    product_scope="精诚养车",
                    product_type="养车服务",
                    sale_channel_normalized="SHORT_VIDEO",
                    source_amount_cent=320_000,
                    refunded_amount_cent=0,
                    fee_base_cent=320_000,
                    fee_rate=Decimal("0.100000"),
                    fee_amount_cent=32_000,
                    rule_version="uat-rule-v1",
                    scope_rule_version="uat-scope-v1",
                    result_status=1,
                    calculation_run_id="uat-run-management",
                    calculated_at=datetime(2026, 8, 5, 9, tzinfo=timezone.utc),
                ),
                SettlementFeeResultCurrent(
                    coupon_id="uat-coupon-promotion",
                    fee_direction=1,
                    fee_result_id="uat-fee-promotion",
                ),
                SettlementFeeResultCurrent(
                    coupon_id="uat-coupon-management",
                    fee_direction=2,
                    fee_result_id="uat-fee-management",
                ),
                # 管理费历史版本行：验证 includeHistory 开/关时列表与导出行集一致。
                InvoiceRecord(
                    invoice_id="uat-management-invoice-history",
                    store_id="store-1",
                    statement_month="2026-08",
                    statement_id="uat-statement-store-1",
                    fee_direction=2,
                    version_no=0,
                    is_current=False,
                    invoice_number="12345678901234567800",
                    invoice_date=date(2026, 8, 2),
                    invoice_amount_cent=300_000,
                    invoice_status=4,
                    source_type=2,
                    factory_deduction_date=date(2026, 8, 20),
                    factory_deduction_amount_cent=300_000,
                    registered_by="uat-finance-admin",
                    registered_at=datetime(2026, 8, 2, 8, tzinfo=timezone.utc),
                ),
                # 合成失败导入批次：错误行下载成功链路 + 失败呈现（D4）。
                FinanceImportBatch(
                    batch_id="uat-error-import",
                    import_type=1,
                    statement_month="2026-08",
                    file_name="finance-basic-info-error-uat.csv",
                    file_sha256="c" * 64,
                    normalized_sha256="d" * 64,
                    read_version=1,
                    current_version=1,
                    batch_status=6,
                    total_rows=2,
                    success_rows=0,
                    error_rows=2,
                    content_changed=False,
                    submitted_by="uat-finance-admin",
                    submitted_at=datetime(2026, 8, 8, 8, tzinfo=timezone.utc),
                ),
                FinanceImportRow(
                    batch_id="uat-error-import",
                    row_number=2,
                    business_key="store-missing",
                    normalized_payload={
                        "storeId": "store-missing",
                        "statementMonth": "2026-08",
                    },
                    row_status=4,
                    validation_errors=[
                        {
                            "row_number": 2,
                            "business_key": "store-missing",
                            "field": "storeId",
                            "original_value": "store-missing",
                            "reason": "门店 ID 不存在",
                            "suggestion": "使用系统中存在的门店 ID",
                        }
                    ],
                ),
                FinanceImportRow(
                    batch_id="uat-error-import",
                    row_number=3,
                    business_key="store-1",
                    normalized_payload={
                        "storeId": "store-1",
                        "statementMonth": "2026-08",
                    },
                    row_status=4,
                    validation_errors=[
                        {
                            "row_number": 3,
                            "business_key": "store-1",
                            "field": "storeName",
                            "original_value": "错误门店名称",
                            "reason": "门店名称与门店 ID 不一致",
                            "suggestion": "以门店 ID 对应的系统门店名称为准",
                        }
                    ],
                ),
            ]
        )
        session.commit()
        # Real invoice writes need the same physical-invoice lock records as production.
        session.add_all([
            PromotionInvoiceNumberRegistry(invoice_number=number, physical_invoice_id=physical,
                first_invoice_id=invoice_id, store_id=store_id)
            for number, physical, invoice_id, store_id in (
                ("25322000001784352160", "uat-promotion-physical-approved", "uat-promotion-invoice-approved", "store-1"),
                ("25322000001784352171", "uat-promotion-physical-rejected", "uat-promotion-invoice-rejected", "store-2"),
            )
        ])
        session.commit()
        # Analytical browser reads share one explicit initial background publication.
        _seed_live_admin_complete_billing_sources(session)
        publish_fixture(session, "finance")
        publish_fixture(session, "settlement")

    original_product_sync_job = admin_routes.run_product_sync_job
    sync_threads: list[threading.Thread] = []

    def deterministic_product_sync_job(*, job_id: str) -> None:
        def finalize() -> None:
            time.sleep(0.35)
            with factory() as session:
                job = session.get(JobRun, job_id)
                if job is None:
                    return
                metadata = dict(job.metadata_json or {})
                reason = str(metadata.get("reason") or "")
                metadata.update({
                    "observed_count": 3,
                    "inserted_count": 1,
                    "updated_count": 1,
                    "unchanged_count": 1,
                    "phase_counts": {"fetch": 3, "validate": 3, "snapshot": 3, "current": 2},
                    "next_cursor_masked": "sha256:live-browser",
                })
                job.finished_at = datetime.now(timezone.utc)
                if "失败" in reason:
                    job.status = "failed"
                    job.failed_count = 3
                    job.error_message = "上游商品服务暂时不可用，请稍后重试"
                    metadata.update({"error_code": "DOUYIN_UPSTREAM_FAILED", "retryable": True})
                elif "部分" in reason:
                    job.status = "partial"
                    job.success_count = 2
                    job.failed_count = 1
                    job.error_message = "1 个 SKU 校验失败，其他快照已提交"
                    metadata.update({"error_code": "PRODUCT_SYNC_PARTIAL", "retryable": True})
                else:
                    job.status = "success"
                    job.success_count = 3
                    job.failed_count = 0
                    job.error_message = None
                    metadata.update({"error_code": None, "retryable": False})
                job.metadata_json = metadata
                session.commit()

        worker = threading.Thread(target=finalize, daemon=True)
        sync_threads.append(worker)
        worker.start()

    admin_routes.run_product_sync_job = deterministic_product_sync_job
    app = create_app()

    def current_user(request: Request):
        return browser_auth_context(request, "store-1")

    def session_dependency():
        with factory() as session:
            yield session

    app.dependency_overrides[get_current_user] = current_user
    app.dependency_overrides[get_session_dependency] = session_dependency
    config = uvicorn.Config(app, host=HOST, port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    base_url = f"http://{HOST}:{port}"
    LIVE_ADMIN_SESSION_FACTORIES[base_url] = factory
    try:
        wait_for_url(f"{base_url}/docs")
        yield base_url
    finally:
        LIVE_ADMIN_SESSION_FACTORIES.pop(base_url, None)
        server.should_exit = True
        thread.join(timeout=10)
        for sync_thread in sync_threads:
            sync_thread.join(timeout=5)
        admin_routes.run_product_sync_job = original_product_sync_job
        app.dependency_overrides.clear()
        engine.dispose()
        if previous_cors is None:
            os.environ.pop("DY_API_CORS_ORIGINS", None)
        else:
            os.environ["DY_API_CORS_ORIGINS"] = previous_cors
        if previous_test_mode is None:
            os.environ.pop("DY_API_TEST_MODE", None)
        else:
            os.environ["DY_API_TEST_MODE"] = previous_test_mode


@pytest.fixture(scope="session")
def vite_live_admin_api_base_url(live_admin_fastapi_base_url: str) -> Generator[str]:
    node = shutil.which("node")
    vite_script = WEB_DIR / "node_modules" / "vite" / "bin" / "vite.js"
    if node is None or not vite_script.exists():
        pytest.skip("Node.js and Vite are required for live admin API browser tests")
    port = find_free_port()
    env = os.environ.copy()
    env["VITE_USE_MOCKS"] = "false"
    env["VITE_API_BASE_URL"] = f"{live_admin_fastapi_base_url}/api/v1"
    process = subprocess.Popen(
        [node, str(vite_script), "--host", HOST, "--port", str(port)],
        cwd=WEB_DIR,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    base_url = f"http://{HOST}:{port}"
    try:
        wait_for_url(base_url)
        yield base_url
    finally:
        stop_process_tree(process)


@pytest.fixture(scope="module")
def browser() -> Generator[Browser]:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            yield browser
        finally:
            browser.close()


def api_payload(data: object, *, publication_module: str | None = None, task_metrics_contract: str | None = None) -> str:
    meta = {"generated_at": "2026-06-25T00:00:00Z", "source": "visual-smoke"}
    if publication_module is not None:
        meta["publication"] = {
            "id": f"visual-{publication_module}", "module": publication_module,
            "dataAsOf": None, "publishedAt": "2026-06-25T00:00:00Z",
            "status": "available", "nextRefreshAt": None,
        }
        if task_metrics_contract is not None:
            meta["publication"]["taskMetricsContract"] = task_metrics_contract
    return json.dumps({"data": data, "meta": meta}, ensure_ascii=False)


def record_console_error(message: object, errors: list[str]) -> None:
    message_type = getattr(message, "type", "")
    message_text = str(getattr(message, "text", ""))
    if message_type == "error" and not message_text.startswith(
        "Failed to load resource:",
    ):
        errors.append(message_text)


def record_unexpected_http_failure(response: object, errors: list[str]) -> None:
    status = int(getattr(response, "status", 0))
    url = str(getattr(response, "url", ""))
    if status >= 400 and "/api/v1/" not in url:
        errors.append(f"{status} {url}")


def rgb_channels(value: str) -> tuple[int, int, int]:
    channels = [int(part) for part in re.findall(r"\d+", value)[:3]]
    if len(channels) != 3:
        raise AssertionError(f"Expected an RGB color, received {value!r}")
    return channels[0], channels[1], channels[2]


def relative_luminance(value: str) -> float:
    def normalize(channel: int) -> float:
        component = channel / 255
        return component / 12.92 if component <= 0.04045 else ((component + 0.055) / 1.055) ** 2.4

    red, green, blue = rgb_channels(value)
    return 0.2126 * normalize(red) + 0.7152 * normalize(green) + 0.0722 * normalize(blue)


def contrast_ratio(first: str, second: str) -> float:
    lighter, darker = sorted(
        (relative_luminance(first), relative_luminance(second)),
        reverse=True,
    )
    return (lighter + 0.05) / (darker + 0.05)


def install_api_routes(page: Page) -> None:
    admin_user = {
        "username": "visual-admin",
        "user_id": "visual-admin",
        "display_name": "Visual Admin",
        "role": "admin",
        "is_highest_admin": True,
        "can_manage_accounts": True,
        "can_manage_global_settings": True,
        "status": "active",
        "is_initialized": True,
        "store_ids": [],
        "store_scope_mode": "all",
        "page_keys": [
            "A01", "A02", "A03", "B01", "B02", "B03", "C01",
            "D01", "D02", "D03", "D04", "D05", "D06", "D07", "D08", "D09", "D10",
            "FIN01", "FIN02", "FIN03", "FIN04", "FIN05", "FIN06",
        ],
    }
    empty_pagination = {
        "page": 1,
        "page_size": 50,
        "total": 0,
        "total_pages": 0,
    }
    sync_job = {
        "job_id": "visual-sync-001",
        "job_name": "orders",
        "status": "success",
        "started_at": "2026-06-25T08:00:00Z",
        "finished_at": "2026-06-25T08:05:00Z",
        "success_count": 128,
        "failed_count": 0,
        "error_message": None,
        "metadata_json": {
            "source_window": {
                "start": "2026-06-24T00:00:00Z",
                "end": "2026-06-25T00:00:00Z",
                "timezone": "Asia/Shanghai",
            },
            "phases": {
                "orders": {
                    "name": "orders",
                    "fetched": 128,
                    "upserted": 128,
                },
            },
        },
    }
    failed_sync_job = {
        **sync_job,
        "job_id": "visual-sync-002",
        "status": "failed",
        "success_count": 0,
        "failed_count": 1,
        "error_message": "open api returned 0 rows",
    }
    sync_admin = {
        "config": {
            "history_start": "2026-06-01",
            "history_end": "2026-06-25",
            "history_chunk_days": 7,
            "rolling_days": 30,
            "interval_seconds": 3600,
            "auto_sync_enabled": True,
            "backfill_skip_completed": True,
        },
        "progress": {
            "total_windows": 10,
            "completed_windows": 8,
            "running_jobs": 0,
            "failed_jobs": 0,
            "latest_completed_window": {
                "start": "2026-06-24T00:00:00Z",
                "end": "2026-06-25T00:00:00Z",
                "timezone": "Asia/Shanghai",
            },
        },
        "schedule": {
            "auto_sync_enabled": True,
            "latest_successful_sync_at": "2026-06-25T08:05:00Z",
            "next_scheduled_sync_at": "2026-06-25T09:05:00Z",
        },
        "worker_status": {
            "mode": "collect_and_settle",
            "auto_sync_enabled": True,
            "interval_seconds": 3600,
            "rolling_days": 30,
            "history_chunk_days": 7,
            "run_on_start": False,
            "run_once": False,
            "chunk_max_attempts": 3,
            "disabled_poll_seconds": 300,
            "active_job": None,
            "latest_success": sync_job,
            "latest_failure": failed_sync_job,
            "next_scheduled_sync_at": "2026-06-25T09:05:00Z",
        },
        "jobs": [sync_job, failed_sync_job],
    }
    sku_product = {
        "skuId": "SKU-VISUAL-001",
        "skuName": "基础保养 SKU",
        "productId": "PRODUCT-VISUAL-001",
        "productName": "精诚养车基础保养",
        "spuId": "SPU-VISUAL-001",
        "productScope": "精诚养车",
        "productType": "基础保养",
        "configurationStatus": "CONFIGURED",
        "isServiceProduct": True,
        "creatorAccountId": "creator-001",
        "creatorAccountName": "商品创建账号",
        "ownerAccountId": "owner-001",
        "ownerAccountName": "商品归属商户",
        "productStatus": "ACTIVE",
        "isActiveProduct": True,
        "lastSyncedAt": "2026-07-20T08:00:00Z",
        "manualModifiedAt": "2026-07-20T09:00:00Z",
        "manualModifiedBy": "visual-admin",
    }
    fee_rule = {
        "ruleVersion": "SFR-20260801-VISUAL",
        "skuId": "SKU-VISUAL-001",
        "skuName": "基础保养 SKU",
        "productScope": "精诚养车",
        "productType": "基础保养",
        "promotionServiceFeeRate": "0.080000",
        "managementServiceFeeRate": "0.100000",
        "effectiveDate": "2026-08-01",
        "effectiveAt": "2026-08-01T00:00:00+08:00",
        "ruleStatus": "ACTIVE",
        "previousRuleVersion": None,
        "createdBy": "visual-admin",
        "changeReason": "首批正式双费率",
        "publishedAt": "2026-07-20T10:00:00Z",
    }
    import_batch = {
        "batchId": "IMPORT-VISUAL-001",
        "fileName": "sku-fee-rules.csv",
        "batchStatus": "PENDING_COMMIT",
        "commitMode": "ATOMIC",
        "effectiveDate": "2026-08-01",
        "totalCount": 1,
        "validCount": 1,
        "successCount": 0,
        "failedCount": 0,
        "uploadedBy": "visual-admin",
        "validatedAt": "2026-07-20T10:10:00Z",
        "committedAt": None,
        "hasResultFile": True,
    }
    product_sync_run = {
        "syncRunId": "PRODUCT-SYNC-VISUAL-001",
        "mode": "INCREMENTAL",
        "status": "SUCCESS",
        "startedAt": "2026-07-20T08:00:00Z",
        "finishedAt": "2026-07-20T08:02:00Z",
        "observedCount": 12,
        "insertedCount": 2,
        "updatedCount": 5,
        "unchangedCount": 5,
        "failedCount": 0,
        "latestSuccessfulSyncedAt": "2026-07-20T08:02:00Z",
        "nextCursorMasked": "***next",
        "errorCode": None,
        "errorMessage": None,
    }

    page.route(
        "**/api/v1/auth/me",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=api_payload(admin_user),
        ),
    )
    page.route(
        "**/api/v1/admin/sync",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=api_payload(sync_admin),
        ),
    )
    page.route(
        "**/api/v1/admin/sku-products?*",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=api_payload({
                "list": [sku_product],
                "total": 1,
                "page": 1,
                "pageSize": 50,
                "statusCounts": {"unconfigured": 0, "partial": 0, "configured": 1},
            }),
        ),
    )
    page.route(
        "**/api/v1/admin/sku-rules?*",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=api_payload({
                "rows": [{
                    "sku_id": "SKU-VISUAL-001",
                    "product_name": "精诚养车基础保养",
                    "product_scope": "精诚养车",
                    "product_type": "基础保养",
                    "commission_rate": 0.1,
                    "is_service_product": True,
                    "order_count": 12,
                    "verified_coupon_count": 8,
                }],
                "pagination": {"page": 1, "page_size": 500, "total": 1, "total_pages": 1},
            }),
        ),
    )
    page.route(
        "**/api/v1/admin/sku-rules/lookup",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=api_payload({
                "rows": [{
                    "sku_id": "SKU-VISUAL-001",
                    "product_name": "精诚养车基础保养",
                    "product_scope": "精诚养车",
                    "product_type": "基础保养",
                    "commission_rate": 0.1,
                    "is_service_product": True,
                    "order_count": 12,
                    "verified_coupon_count": 8,
                }],
                "missing_sku_ids": [],
            }),
        ),
    )
    page.route(
        "**/api/v1/admin/non-commission-owner-accounts",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=api_payload({"rows": []}),
        ),
    )
    page.route(
        "**/api/v1/admin/sku-fee-rules?*",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=api_payload({"list": [fee_rule], "total": 1, "page": 1, "pageSize": 20}),
        ),
    )
    page.route(
        "**/api/v1/admin/sku-fee-rule-imports?*",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=api_payload({"list": [import_batch], "total": 1, "page": 1, "pageSize": 10}),
        ),
    )
    page.route(
        "**/api/v1/admin/product-sync-runs?*",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=api_payload({
                "list": [product_sync_run],
                "page": 1,
                "pageSize": 20,
                "total": 1,
            }),
        ),
    )
    page.route(
        "**/api/v1/admin/product-sync-runs/PRODUCT-SYNC-VISUAL-001",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=api_payload({
                "run": product_sync_run,
                "phaseCounts": {"fetch": 12, "snapshot": 12},
                "affectedSkuSample": ["SKU-VISUAL-001"],
                "dataQualityIssueCount": 0,
                "retryable": False,
            }),
        ),
    )
    for endpoint in (
        "eligible-leads",
        "headquarters-pool",
        "cycles",
        "audit-logs",
        "rules",
        "decisions",
    ):
        page.route(
            f"**/api/v1/admin/clue-allocation/{endpoint}*",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=api_payload({"rows": [], "pagination": empty_pagination}),
            ),
        )
    billing_metrics = {
        "statement_total_cent": 128000,
        "confirmed_amount_cent": 118000,
        "pending_invoice_amount_cent": 38000,
        "issued_amount_cent": 80000,
        "settled_or_deducted_amount_cent": 60000,
    }
    statement = {
        "statement_id": "STMT-VISUAL-001",
        "store_id": "store_001",
        "store_name": "上海浦东体验中心",
        "month": "2026-08",
        "version_no": 2,
        "is_current": True,
        "supersedes_statement_id": "STMT-VISUAL-000",
        "status": "CONFIRMED",
        "promotion_amount_cent": 38000,
        "management_amount_cent": 9000,
        "promotion_confirmation": {
            "confirmation_id": "CONF-VISUAL-001",
            "status": "CONFIRMED",
            "confirmed_amount_cent": 38000,
            "confirmed_at": "2026-08-06T10:00:00+08:00",
        },
        "management_confirmation": None,
        "promotion_invoice_status": "PENDING_INVOICE",
        "management_invoice_status": "PENDING_INVOICE",
    }
    invoice = {
        "invoice_id": "INV-VISUAL-001",
        "store_id": "store_001",
        "statement_id": "STMT-VISUAL-000",
        "statement_month": "2026-08",
        "fee_direction": "PROMOTION",
        "version_no": 1,
        "is_current": True,
        "supersedes_invoice_id": None,
        "invoice_number": "12345678901234567890",
        "invoice_date": "2026-08-08",
        "invoice_amount_cent": 80000,
        "allocated_amount_cent": 80000,
        "status": "SUBMITTED_PENDING_FACTORY_REVIEW",
        "registered_at": "2026-08-08T10:00:00+08:00",
        "settled_at": None,
    }
    billing_metrics = {
        "statementTotalCent": 128000,
        "confirmedAmountCent": 118000,
        "pendingInvoiceAmountCent": 38000,
        "issuedAmountCent": 80000,
        "settledOrDeductedAmountCent": 60000,
    }
    statement = {
        "statementId": "STMT-VISUAL-001",
        "storeId": "store_001",
        "storeName": "上海浦东体验中心",
        "month": "2026-08",
        "versionNo": 2,
        "isCurrent": True,
        "supersedesStatementId": "STMT-VISUAL-000",
        "status": "CONFIRMED",
        "promotionAmountCent": 38000,
        "managementAmountCent": 9000,
        "promotionConfirmation": {
            "confirmationId": "CONF-VISUAL-001",
            "status": "CONFIRMED",
            "confirmedAmountCent": 38000,
            "confirmedAt": "2026-08-06T10:00:00+08:00",
        },
        "managementConfirmation": None,
        "promotionInvoiceStatus": "PENDING_INVOICE",
        "promotionInvoiceableAmountCent": 38000,
        "promotionCarryforwardBalanceCent": 0,
        "promotionInvoiceGroupId": "promotion-group-visual-001",
        "promotionRequiredStatementIds": ["STMT-VISUAL-001"],
        "promotionPositiveAmountCent": 38000,
        "promotionNegativeAmountCent": 0,
        "managementInvoiceStatus": "PENDING_INVOICE",
    }
    invoice = {
        "invoiceId": "INV-VISUAL-001",
        "storeId": "store_001",
        "statementId": "STMT-VISUAL-000",
        "statementMonth": "2026-08",
        "feeDirection": "PROMOTION",
        "versionNo": 1,
        "isCurrent": True,
        "supersedesInvoiceId": None,
        "invoiceNumber": "12345678901234567890",
        "invoiceDate": "2026-08-08",
        "invoiceAmountCent": 80000,
        "buyerName": "比亚迪汽车销售有限公司",
        "taxRatePercent": 6,
        "allocatedAmountCent": 80000,
        "settlementBatchMonth": "2026-07",
        "status": "SUBMITTED_PENDING_FACTORY_REVIEW",
        "registeredAt": "2026-08-08T10:00:00+08:00",
        "settledAt": None,
    }
    page.route(
        "**/api/v1/store-settlements?*",
        lambda route: route.fulfill(status=200, content_type="application/json", body=api_payload({
            "list": [statement], "total": 1, "page": 1, "page_size": 50,
            "promotionInvoiceSummary": {"invoiceAmountCent": 38000, "netAmountCent": 35849, "taxAmountCent": 2151, "taxRatePercent": 6, "requiredStatementIds": ["STMT-VISUAL-001"]},
            "metric_scope": "MONTHLY", "metrics": billing_metrics,
            "pageSize": 50, "metricScope": "MONTH",
            "metrics": {"month": {"promotionAmountCent": 38000, "managementAmountCent": 9000}},
        })),
    )
    page.route(
        "**/api/v1/promotion-invoices?*",
        lambda route: route.fulfill(status=200, content_type="application/json", body=api_payload({
            "list": [invoice], "total": 1, "page": 1, "page_size": 50,
            "pageSize": 50,
        })),
    )
    page.route(
        "**/api/v1/admin/finance/summary?*",
        lambda route: route.fulfill(status=200, content_type="application/json", body=api_payload({
            "month": "2026-08", "store_id": None, "fee_direction": "PROMOTION",
            "metric_scope": "MONTHLY", "metrics": billing_metrics,
            "storeId": None, "feeDirection": "PROMOTION", "metricScope": "MONTH",
        }, publication_module="finance")),
    )
    page.route(
        "**/api/v1/admin/finance/invoices?*",
        lambda route: route.fulfill(status=200, content_type="application/json", body=api_payload({
            "list": [invoice], "total": 1, "page": 1, "page_size": 50,
            "pageSize": 50,
        }, publication_module="finance")),
    )
    page.route(
        "**/api/v1/admin/finance/order-details?*",
        lambda route: route.fulfill(status=200, content_type="application/json", body=api_payload({
            "list": [{
                "statement_entry_id": "ENTRY-VISUAL-001", "statement_id": "STMT-VISUAL-001",
                "store_id": "store_001", "statement_month": "2026-08", "fee_direction": "PROMOTION",
                "order_id": "ORDER-VISUAL-001", "coupon_id": "COUPON-VISUAL-001",
                "original_business_month": "2026-07", "statement_posting_month": "2026-08",
                "base_amount_cent": 10000, "fee_amount_cent": 800,
                "statementEntryId": "ENTRY-VISUAL-001", "statementId": "STMT-VISUAL-001",
                "storeId": "store_001", "statementMonth": "2026-08", "feeDirection": "PROMOTION",
                "orderId": "ORDER-VISUAL-001", "couponId": "COUPON-VISUAL-001",
                "originalBusinessMonth": "2026-07", "statementPostingMonth": "2026-08",
                "baseAmountCent": 10000, "feeAmountCent": 800,
            }], "total": 1, "page": 1, "page_size": 500,
            "pageSize": 500,
        })),
    )
    page.route(
        "**/api/v1/admin/finance/stores?*",
        lambda route: route.fulfill(status=200, content_type="application/json", body=api_payload({
            "list": [{
                "store_id": "store_001", "store_name": "上海浦东体验中心", "sap_code": "SAP-001",
                "updated_at": "2026-08-08T10:00:00+08:00", "summary": billing_metrics,
                "storeId": "store_001", "storeName": "上海浦东体验中心", "sapCode": "SAP-001",
                "updatedAt": "2026-08-08T10:00:00+08:00", **billing_metrics,
            }], "total": 1, "page": 1, "page_size": 50,
            "pageSize": 50,
        })),
    )
    page.route(
        "**/api/v1/admin/disputes?*",
        lambda route: route.fulfill(status=200, content_type="application/json", body=api_payload({
            "list": [{
                "dispute_id": "DSP-VISUAL-001", "statement_id": "STMT-VISUAL-001",
                "store_id": "store_001", "statement_month": "2026-08", "fee_direction": "PROMOTION",
                "dispute_type": "AMOUNT_ERROR", "status": "PENDING", "disputed_amount_cent": 800,
                "description": "订单金额与门店凭证不一致", "contact_name": "张先生",
                "contact_phone_masked": "138****0000", "evidence": ["evidence-001"], "orders": [],
                "submitted_at": "2026-08-08T10:00:00+08:00", "resolution_note": None,
                "result_statement_id": None,
                "disputeId": "DSP-VISUAL-001", "statementId": "STMT-VISUAL-001",
                "storeId": "store_001", "statementMonth": "2026-08", "feeDirection": "PROMOTION",
                "disputeType": "AMOUNT_ERROR", "disputedAmountCent": 800,
                "contactName": "张先生", "contactPhoneMasked": "138****0000",
                "submittedAt": "2026-08-08T10:00:00+08:00", "resolutionNote": None,
                "resultStatementId": None,
            }], "total": 1, "page": 1, "page_size": 50,
            "pageSize": 50,
        })),
    )
    page.route(
        "**/api/v1/admin/finance-imports?*",
        lambda route: route.fulfill(status=200, content_type="application/json", body=api_payload({
            "list": [{
                "batch_id": "FIN-IMPORT-VISUAL-001", "import_type": "PROMOTION_FACTORY_RESULT",
                "statement_month": "2026-08", "file_name": "promotion-review.csv", "scenario": "FIRST_IMPORT_READY",
                "read_version": 0, "current_version": 1, "content_changed": True,
                "total_rows": 120, "success_rows": 118, "error_rows": 2,
                "submitted_by": "visual-admin", "submitted_at": "2026-08-08T10:00:00+08:00",
                "committed_by": None, "committed_at": None,
                "batchId": "FIN-IMPORT-VISUAL-001", "importType": "PROMOTION_FACTORY_RESULT",
                "statementMonth": "2026-08", "fileName": "promotion-review.csv",
                "readVersion": 0, "currentVersion": 1, "contentChanged": True,
                "totalRows": 120, "successRows": 118, "errorRows": 2,
                "submittedBy": "visual-admin", "submittedAt": "2026-08-08T10:00:00+08:00",
                "committedBy": None, "committedAt": None,
            }], "total": 1, "page": 1, "page_size": 50,
            "pageSize": 50,
        })),
    )
    page.route(
        "**/api/v1/admin/clue-allocation/store-scores*",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=api_payload({"run": None, "rows": [], "pagination": empty_pagination}),
        ),
    )


def settlement_filter_meta() -> dict[str, object]:
    return {
        "stores": [{"storeId": "store_001", "storeName": "上海浦东体验中心"}],
        "productScopes": ["all"],
        "productScopeTypeMap": {},
        "productTypes": ["all"],
        "defaultProductType": "all",
        "saleMonths": ["2026-08"],
        "verifyMonths": ["2026-08"],
        "statementMonths": ["2026-08"],
        "periodTypes": ["MONTHLY", "CUMULATIVE"],
        "feeDirections": ["PROMOTION", "MANAGEMENT"],
        "formalPeriodStartMonth": "2026-08",
        "timezone": "Asia/Shanghai",
    }


def settlement_monthly_data(
    store_id: str,
    store_name: str,
    month: str = "2026-08",
) -> dict[str, object]:
    return {
        "store": {"storeId": store_id, "storeName": store_name},
        "month": month,
        "productScope": "all",
        "productType": "all",
        "isFormalPeriod": True,
        "statement": {
            "statementId": f"STMT-{store_id}",
            "statementStatus": "PENDING_CONFIRMATION",
        },
        "metrics": {
            "salesOrderCount": 1,
            "salesAmountCent": 12800,
            "verifiedOrderCount": 1,
            "verifiedAmountCent": 12800,
            "promotionBaseCent": 12800,
            "promotionOriginalFeeCent": 1024,
            "promotionAdjustmentFeeCent": 0,
            "promotionNetFeeCent": 1024,
            "managementBaseCent": 12800,
            "managementOriginalFeeCent": 512,
            "managementAdjustmentFeeCent": 0,
            "managementNetFeeCent": 512,
            "netSettlementReferenceCent": 512,
        },
        "lines": [],
    }


def billing_statement_data(
    store_id: str,
    store_name: str,
    *,
    version: int = 2,
    management_amount_cent: int = 9000,
) -> dict[str, object]:
    return {
        "statementId": f"STMT-{store_id}-V{version}",
        "storeId": store_id,
        "storeName": store_name,
        "month": "2026-08",
        "versionNo": version,
        "isCurrent": True,
        "supersedesStatementId": None,
        "status": "PENDING_CONFIRMATION",
        "promotionAmountCent": 38000,
        "managementAmountCent": management_amount_cent,
        "promotionConfirmableAmountCent": 38000,
        "managementConfirmableAmountCent": management_amount_cent,
        "promotionConfirmation": None,
        "managementConfirmation": None,
        "promotionInvoiceStatus": "PENDING_INVOICE",
        "promotionInvoiceableAmountCent": 38000,
        "promotionCarryforwardBalanceCent": 0,
        "promotionInvoiceGroupId": None,
        "promotionRequiredStatementIds": [],
        "promotionPositiveAmountCent": 38000,
        "promotionNegativeAmountCent": 0,
        "managementInvoiceStatus": "PENDING_INVOICE",
    }


def order_fee_details_data(*, empty: bool = False) -> dict[str, object]:
    rows: list[dict[str, object]] = []
    if not empty:
        rows.append(
            {
                "feeResultId": "fee-visual-001",
                "orderId": "ORDER-VISUAL-001",
                "couponId": "COUPON-VISUAL-001",
                "feeDirection": "PROMOTION",
                "originalBusinessMonth": "2026-08",
                "saleMonth": "2026-08",
                "verifyMonth": "2026-08",
                "saleTime": "2026-08-12T10:00:00+08:00",
                "verifyTime": "2026-08-18T15:30:00+08:00",
                "saleStoreId": "store_001",
                "saleStoreName": "上海浦东体验中心",
                "verifyStoreId": "store_002",
                "verifyStoreName": "上海虹桥服务中心",
                "skuId": "SKU-VISUAL-001",
                "productName": "精诚养车基础保养服务",
                "productScope": "all",
                "productType": "all",
                "saleChannel": "LIVE",
                "sourceAmountCent": 12800,
                "refundedAmountCent": 0,
                "originalBaseCent": 12800,
                "feeRate": "0.080000",
                "originalFeeCent": 1024,
                "adjustmentBaseCent": 0,
                "adjustmentFeeCent": 0,
                "adjustedNetBaseCent": 12800,
                "adjustedNetFeeCent": 1024,
                "ruleVersion": "V2026.08.1",
                "resultStatus": "VALID",
                "dataStatus": "VALID",
                "adjustments": [],
            }
        )
    return {
        "context": {
            "storeId": "store_001",
            "month": "2026-08",
            "feeDirection": "PROMOTION",
            "productScope": "all",
            "productType": "all",
            "feeRates": ["0.080000"],
            "ruleVersions": ["V2026.08.1"],
        },
        "list": rows,
        "total": len(rows),
        "page": 1,
        "pageSize": 50,
    }


def install_settlement_user_route(page: Page, role: str) -> None:
    page.route(
        "**/api/v1/auth/me",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=api_payload(
                {
                    "username": f"visual-{role}",
                    "user_id": f"visual-{role}",
                    "display_name": f"Visual {role.title()}",
                    "role": role,
                    "is_highest_admin": role == "admin",
                    "can_manage_accounts": role == "admin",
                    "can_manage_global_settings": role == "admin",
                    "status": "active",
                    "is_initialized": True,
                    "store_ids": [] if role == "admin" else ["store_001"],
                    "store_scope_mode": "all" if role == "admin" else "specified",
                    "page_keys": ["B01", "B02", "B03"],
                }
            ),
        ),
    )


@pytest.mark.parametrize("width,height", VIEWPORTS)
@pytest.mark.parametrize(
    ("name", "url_path", "expected_text", "ready_target"),
    [
        ("store-invoice", "/settlement/invoice?storeId=store_001&month=2026-08", "开票确认", "heading"),
        ("finance-promotion", "/finance/promotion?month=2026-08", "推广服务费", "heading"),
        ("finance-management", "/finance/management?month=2026-08", "管理服务费", "heading"),
        ("finance-orders-promotion", "/finance/orders/promotion?month=2026-08", "推广服务费订单明细", "heading"),
        ("finance-orders-management", "/finance/orders/management?month=2026-08", "管理服务费订单明细", "heading"),
        ("finance-stores", "/finance/stores?month=2026-08", "门店基础信息", "heading"),
        ("finance-disputes", "/finance/disputes?month=2026-08", "账单异议", "heading"),
        ("finance-imports", "/finance/imports", "导入记录", "heading"),
        (
            "design-system",
            DESIGN_SYSTEM_HTML.as_uri(),
                "dy-data 界面设计规范 V0.2.1",
            "heading",
        ),
        (
            "commission-dashboard-mock",
            COMMISSION_MOCK_HTML.as_uri(),
            "全国门店榜单",
            "heading",
        ),
        ("home", "/", "抖音经营数据引擎", "heading"),
        ("ranking", "/ranking", "全国门店月度榜单", "heading"),
        ("sales", "/sales", "核销表现", "heading"),
        ("clues", "/clues", "经营线索概览", "text"),
        ("clue-details", "/clues/details", "线索跟进列表", "text"),
        ("settlement", "/settlement", "单店分账", "heading"),
        ("order-details", "/details", "推广费订单明细", "heading"),
        ("invoice", "/invoice", "开票确认", "heading"),
        ("admin-home", "/admin", "抖音经营中枢后台", "heading"),
        ("admin-accounts", "/admin/accounts", "账号管理", "heading"),
        ("admin-rules", "/admin/rules", "商品分账规则管理", "heading"),
        ("admin-sync", "/admin/sync", "数据同步管理", "text"),
        ("admin-clue-allocation", "/admin/clue-allocation", "线索分配", "heading"),
        (
            "admin-clue-allocation-rules",
            "/admin/clue-allocation/rules",
            "线索分配",
            "heading",
        ),
        (
            "admin-clue-allocation-trial",
            "/admin/clue-allocation/trial",
            "线索分配",
            "heading",
        ),
        (
            "admin-clue-allocation-records",
            "/admin/clue-allocation/records",
            "线索分配",
            "heading",
        ),
        (
            "admin-clue-allocation-headquarters",
            "/admin/clue-allocation/headquarters",
            "线索分配",
            "heading",
        ),
        ("admin-feedback", "/admin/feedback", "用户建议", "heading"),
        (
            "admin-product-types",
            "/admin/product-types",
            "商品口径",
            "heading",
        ),
    ],
)
def test_key_ui_surfaces_render_without_layout_smoke_failures(
    browser: Browser,
    vite_base_url: str,
    tmp_path: Path,
    name: str,
    url_path: str,
    expected_text: str,
    ready_target: str,
    width: int,
    height: int,
) -> None:
    context = browser.new_context(viewport={"width": width, "height": height})
    page = context.new_page()
    console_errors: list[str] = []
    page_errors: list[str] = []
    http_errors: list[str] = []
    page.on("console", lambda message: record_console_error(message, console_errors))
    page.on("pageerror", lambda error: page_errors.append(str(error)))
    page.on(
        "response",
        lambda response: record_unexpected_http_failure(response, http_errors),
    )

    try:
        install_api_routes(page)
        url = url_path if url_path.startswith("file:") else f"{vite_base_url}{url_path}"
        page.goto(url, wait_until="domcontentloaded")
        if ready_target == "heading":
            page.get_by_role(
                "heading", level=1, name=expected_text, exact=True
            ).wait_for(timeout=30000)
        else:
            page.get_by_text(expected_text, exact=False).first.wait_for(timeout=30000)
        page.screenshot(path=tmp_path / f"{name}-{width}.png", full_page=True)

        text_length = page.evaluate("() => document.body.innerText.trim().length")
        horizontal_overflow = page.evaluate(
            "() => Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - window.innerWidth",
        )

        assert text_length > 20
        assert horizontal_overflow <= 2
        assert page.locator("h1").count() == 1
        assert console_errors == []
        assert page_errors == []
        assert http_errors == []

        if name == "store-invoice" or name.startswith("finance-"):
            body_text = page.locator("body").inner_text()
            for internal_value in [
                "SUBMITTED_PENDING_FACTORY_REVIEW",
                "PROMOTION_FACTORY_RESULT",
                "MANAGEMENT_FACTORY_RESULT",
                "FIRST_IMPORT_READY",
                "PENDING_ADMIN_APPROVAL",
                "AMOUNT_ERROR",
            ]:
                assert internal_value not in body_text

        if width == 390:
            mobile_targets = page.locator(
                ".mobile-bottom-nav a, .mobile-bottom-nav button",
            )
            for index in range(mobile_targets.count()):
                box = mobile_targets.nth(index).bounding_box()
                assert box is not None
                assert box["height"] >= 44

            shared_buttons = page.locator(
                ".ui-button:visible, .ui-icon-button:visible",
            )
            for index in range(shared_buttons.count()):
                target = shared_buttons.nth(index)
                box = target.bounding_box()
                assert box is not None
                assert box["height"] >= 44
                if "ui-icon-button" in (target.get_attribute("class") or ""):
                    assert box["width"] >= 44
    finally:
        context.close()


def test_settlement_desktop_subnav_keeps_every_item_visible(
    browser: Browser,
    vite_base_url: str,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    try:
        install_api_routes(page)
        page.goto(f"{vite_base_url}/invoice", wait_until="domcontentloaded")
        nav = page.locator(".workspace-subnav--desktop")
        nav.wait_for(timeout=10000)

        assert nav.evaluate("node => node.scrollWidth <= node.clientWidth + 1")
        nav_box = nav.bounding_box()
        assert nav_box is not None
        links = nav.locator("a")
        assert links.count() == 4
        assert links.all_text_contents() == [
            "全国门店榜单",
            "单店分账",
            "开票确认",
            "发票状态查看",
        ]
        for index in range(links.count()):
            link_box = links.nth(index).bounding_box()
            assert link_box is not None
            assert link_box["x"] >= nav_box["x"] - 1
            assert link_box["x"] + link_box["width"] <= nav_box["x"] + nav_box["width"] + 1
    finally:
        context.close()


def test_admin_product_types_drawers_open_without_runtime_errors(
    browser: Browser,
    vite_base_url: str,
    tmp_path: Path,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    page_errors: list[str] = []
    page.on("pageerror", lambda error: page_errors.append(str(error)))
    try:
        install_api_routes(page)
        page.goto(f"{vite_base_url}/admin/product-types?view=configured", wait_until="domcontentloaded")
        page.get_by_role("heading", name="商品口径", exact=True).wait_for(timeout=10000)
        page.get_by_role("button", name="设置", exact=True).click()
        drawer = page.get_by_role("dialog", name="设置商品口径")
        drawer.wait_for(timeout=10000)
        expect(drawer.get_by_label("商品类型", exact=True)).to_be_visible()
        expect(drawer.get_by_label("产品范围", exact=True)).to_have_count(0)
        expect(drawer.get_by_text("保持原值", exact=True)).to_have_count(0)
        page.screenshot(path=tmp_path / "admin-product-types-drawer.png", full_page=True)
        page.get_by_role("button", name="取消", exact=True).click()
        page.get_by_role("button", name="批量导入", exact=True).click()
        page.get_by_role("dialog", name="批量导入商品口径").wait_for(timeout=10000)
        assert page.get_by_role("button", name="下载模板", exact=True).is_visible()
        assert page_errors == []
    finally:
        context.close()


def test_design_system_catalog_examples_render_and_table_allows_scroll_chaining(
    browser: Browser,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()

    try:
        page.goto(DESIGN_SYSTEM_HTML.as_uri(), wait_until="domcontentloaded")
        catalog_frame = page.locator("[data-runtime-catalog-frame]")
        catalog_frame.scroll_into_view_if_needed()
        catalog = page.frame_locator("[data-runtime-catalog-frame]")

        searchable = catalog.locator(
            "#catalog-searchable-store-select .searchable-store-select",
        )
        searchable.wait_for(timeout=10000)
        searchable_input = searchable.locator("input")
        searchable_box = searchable.bounding_box()
        input_box = searchable_input.bounding_box()
        assert searchable_box is not None
        assert input_box is not None
        assert input_box["width"] >= searchable_box["width"] - 2
        assert input_box["height"] >= 38

        text_fields = catalog.locator("#catalog-text-fields")
        text_fields.scroll_into_view_if_needed()
        assert text_fields.locator(".ui-field").count() >= 5
        assert text_fields.locator(".ui-checkbox-field").count() == 1
        assert text_fields.locator(".ui-field__control").count() >= 5

        selection_controls = catalog.locator("#catalog-selection-controls")
        selection_controls.scroll_into_view_if_needed()
        tabs = selection_controls.locator('[role="tablist"]')
        summary_filter = selection_controls.locator(".ui-summary-filter")
        assert tabs.count() >= 2
        assert summary_filter.count() == 1
        first_tab = tabs.first.locator('[role="tab"]').first
        second_tab = tabs.first.locator('[role="tab"]').nth(1)
        first_tab.focus()
        first_tab.press("ArrowRight")
        assert second_tab.get_attribute("aria-selected") == "true"

        theme_picker = catalog.locator("#catalog-theme-picker .theme-picker")
        theme_picker.scroll_into_view_if_needed()
        assert theme_picker.get_by_role("button").count() == 3

        table = catalog.locator("#catalog-data-table .table-wrap")
        table.scroll_into_view_if_needed()
        assert catalog.locator("#catalog-data-table tbody tr").count() >= 6
        table_box = table.bounding_box()
        assert table_box is not None

        catalog_body = catalog.locator("body")
        scroll_before = catalog_body.evaluate("() => window.scrollY")
        page.mouse.move(
            table_box["x"] + table_box["width"] / 2,
            table_box["y"] + min(120, table_box["height"] / 2),
        )
        page.mouse.wheel(0, 700)
        page.wait_for_timeout(250)
        scroll_after = catalog_body.evaluate("() => window.scrollY")

        assert scroll_after > scroll_before
    finally:
        context.close()


def test_design_system_chart_gallery_renders_without_nested_scroll_trap(
    browser: Browser,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()

    try:
        page.goto(DESIGN_SYSTEM_HTML.as_uri(), wait_until="domcontentloaded")
        gallery_frame = page.locator("[data-chart-gallery-frame]")
        gallery_frame.scroll_into_view_if_needed()
        page.wait_for_function(
            """() => {
              const frame = document.querySelector('[data-chart-gallery-frame]');
              return frame && frame.getBoundingClientRect().height > 3000;
            }""",
            timeout=15000,
        )

        gallery = page.frame_locator("[data-chart-gallery-frame]")
        gallery_handle = gallery_frame.element_handle()
        assert gallery_handle is not None
        gallery_page = gallery_handle.content_frame()
        assert gallery_page is not None
        gallery_page.wait_for_function(
            "() => document.querySelectorAll('svg > *').length >= 100",
            timeout=15000,
        )
        assert gallery.locator("svg > *").count() >= 100

        basics_button = page.locator(
            '[data-chart-gallery-page="basics-gallery.html"]'
        )
        basics_button.click()
        assert basics_button.get_attribute("aria-pressed") == "true"
        page.wait_for_function(
            """() => document.querySelector('[data-chart-gallery-frame]')
              ?.src.includes('basics-gallery.html')""",
            timeout=15000,
        )
        assert "v=20260727-1" in gallery_frame.get_attribute("src")
        gallery_page.wait_for_function(
            "() => document.querySelectorAll('svg > *').length >= 100",
            timeout=15000,
        )
        assert gallery.locator("svg > *").count() >= 100

        gallery_search = page.locator("#chart-gallery-search")
        gallery_search.fill("三十天")
        page.wait_for_function(
            """() => document.querySelector('#chart-gallery-count')
              ?.textContent.includes('1 / 12')""",
            timeout=15000,
        )

        frame_box = gallery_frame.bounding_box()
        assert frame_box is not None
        scroll_before = page.evaluate("() => window.scrollY")
        page.mouse.move(
            frame_box["x"] + frame_box["width"] / 2,
            max(40, min(450, frame_box["y"] + 240)),
        )
        page.mouse.wheel(0, 600)
        page.wait_for_timeout(250)
        scroll_after = page.evaluate("() => window.scrollY")

        assert scroll_after - scroll_before >= 500
    finally:
        context.close()


@pytest.mark.parametrize("width,height", VIEWPORTS)
def test_sales_charts_keep_keyboard_accessible_names_and_readable_type(
    browser: Browser,
    vite_base_url: str,
    width: int,
    height: int,
) -> None:
    context = browser.new_context(viewport={"width": width, "height": height})
    page = context.new_page()

    try:
        install_api_routes(page)
        page.goto(f"{vite_base_url}/sales", wait_until="domcontentloaded")
        page.get_by_role("heading", name="核销表现", exact=True).wait_for(timeout=10000)
        figures = page.locator(".sales-echart")
        expect(figures).to_have_count(2, timeout=10000)
        figures.nth(1).wait_for(timeout=10000)
        assert figures.count() == 2

        rainfall = figures.first
        accessible_name = rainfall.get_attribute("aria-label") or ""
        assert accessible_name == "月度下单与核销趋势图"
        assert "mock_sales" not in accessible_name
        assert len(accessible_name) < 40
        assert rainfall.get_attribute("aria-keyshortcuts") is not None

        rainfall.focus()
        page.keyboard.press("Enter")
        inspector = page.locator(".sales-chart-inspector").first
        assert "已锁定" in inspector.inner_text()

        initial_text = inspector.inner_text()
        page.keyboard.press("ArrowRight")
        assert inspector.inner_text() != initial_text
        page.keyboard.press("Escape")
        assert "方向键" in inspector.inner_text()

        font_sizes = figures.locator("svg text").evaluate_all(
            "elements => elements.map(element => parseFloat(getComputedStyle(element).fontSize))"
        )
        assert font_sizes
        assert min(font_sizes) >= 11
    finally:
        context.close()


def test_settlement_mock_filter_and_statement_use_the_same_store(
    browser: Browser,
    vite_base_url: str,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    try:
        install_api_routes(page)
        page.unroute("**/api/v1/store-settlements?*")

        def matching_statement(route) -> None:
            metric_scope = (
                "CUMULATIVE"
                if "metricScope=CUMULATIVE" in route.request.url
                else "MONTH"
            )
            route.fulfill(
                status=200,
                content_type="application/json",
                body=api_payload({
                    "list": [
                        billing_statement_data(
                            "ST-SH-001",
                            "上海浦东体验中心",
                        )
                    ],
                    "total": 1,
                    "page": 1,
                    "pageSize": 1,
                    "metricScope": metric_scope,
                    "metrics": {
                        metric_scope.lower(): {
                            "promotionAmountCent": 38000,
                            "managementAmountCent": 9000,
                        }
                    },
                }),
            )

        page.route("**/api/v1/store-settlements?*", matching_statement)
        # This store-matching fixture contains August bills. Keep its month
        # explicit so the last-complete-month default cannot select another bill.
        page.goto(f"{vite_base_url}/settlement?month=2026-08", wait_until="domcontentloaded")
        page.get_by_role("heading", name="单店分账", exact=True).wait_for(timeout=10000)

        expect(page.get_by_role("button", name="账期", exact=True)).to_have_text("2026-08")
        expect(page.get_by_role("combobox", name="门店")).to_have_value(
            "上海浦东体验中心",
            timeout=10000,
        )
        page.get_by_role(
            "button",
            name="确认管理服务费",
            exact=True,
        ).wait_for(timeout=10000)
    finally:
        context.close()


def test_settlement_keeps_default_month_visible_when_absent_from_published_options(
    browser: Browser,
    vite_real_api_base_url: str,
    tmp_path: Path,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    monthly_requests: list[str] = []
    try:
        page.clock.set_fixed_time("2026-10-20T02:00:00Z")
        install_settlement_user_route(page, "admin")
        page.route(
            "**/api/v1/dashboard/publications/settlement/filters*",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=api_payload(settlement_filter_meta(), publication_module="settlement"),
            ),
        )

        def fulfill_monthly(route) -> None:
            monthly_requests.append(route.request.url)
            data = settlement_monthly_data("store_001", "上海浦东体验中心", "2026-09")
            data["metrics"] = {key: 0 for key in data["metrics"]}
            route.fulfill(
                status=200,
                content_type="application/json",
                body=api_payload(data, publication_module="settlement"),
            )

        page.route("**/api/v1/stores/*/monthly-settlement?*", fulfill_monthly)
        page.route(
            "**/api/v1/store-settlements?*",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=api_payload({
                    "list": [billing_statement_data("store_001", "上海浦东体验中心")],
                    "total": 1, "page": 1, "pageSize": 1,
                    "metricScope": "MONTH", "metrics": {},
                }),
            ),
        )
        page.goto(f"{vite_real_api_base_url}/settlement", wait_until="domcontentloaded")
        expect(page.get_by_role("combobox", name="门店")).to_have_value("上海浦东体验中心")
        assert monthly_requests and all("month=2026-09" in url for url in monthly_requests)
        expect(page.get_by_role("button", name="账期", exact=True)).to_have_text("2026-09")
        expect(page.get_by_role("button", name="确认管理服务费", exact=True)).to_have_count(0)
        page.screenshot(path=str(tmp_path / "unpublished-default-month.png"), full_page=True)
    finally:
        context.close()


@pytest.mark.parametrize("filter_kind", ["store", "month"])
def test_settlement_does_not_offer_stale_statement_while_filter_refresh_is_pending(
    browser: Browser,
    vite_real_api_base_url: str,
    filter_kind: str,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    pending_billing_routes: list[object] = []
    try:
        install_settlement_user_route(page, "admin")
        meta = settlement_filter_meta()
        meta["stores"] = [
            {"storeId": "store_001", "storeName": "上海浦东体验中心"},
            {"storeId": "store_002", "storeName": "上海虹桥服务中心"},
        ]
        meta["statementMonths"] = ["2026-08", "2026-09"]
        page.route(
            "**/api/v1/dashboard/publications/settlement/filters*",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=api_payload(meta, publication_module="settlement"),
            ),
        )

        def fulfill_monthly(route) -> None:
            store_id = "store_002" if "/stores/store_002/" in route.request.url else "store_001"
            store_name = "上海虹桥服务中心" if store_id == "store_002" else "上海浦东体验中心"
            month = "2026-09" if "month=2026-09" in route.request.url else "2026-08"
            route.fulfill(
                status=200,
                content_type="application/json",
                body=api_payload(settlement_monthly_data(store_id, store_name, month), publication_module="settlement"),
            )

        def fulfill_billing(route) -> None:
            if "metricScope=CUMULATIVE" in route.request.url:
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=api_payload({
                        "list": [],
                        "total": 0,
                        "page": 1,
                        "pageSize": 1,
                        "metricScope": "CUMULATIVE",
                        "metrics": {
                            "cumulative": {
                                "promotionAmountCent": 38000,
                                "managementAmountCent": 9000,
                            }
                        },
                    }),
                )
                return
            if "storeId=store_002" in route.request.url or "month=2026-09" in route.request.url:
                pending_billing_routes.append(route)
                return
            route.fulfill(
                status=200,
                content_type="application/json",
                body=api_payload({
                    "list": [billing_statement_data("store_001", "上海浦东体验中心")],
                    "total": 1,
                    "page": 1,
                    "pageSize": 1,
                    "metricScope": "MONTH",
                    "metrics": {"month": {"promotionAmountCent": 38000, "managementAmountCent": 9000}},
                }),
            )

        page.route("**/api/v1/stores/*/monthly-settlement?*", fulfill_monthly)
        page.route("**/api/v1/store-settlements?*", fulfill_billing)
        page.goto(
            f"{vite_real_api_base_url}/settlement?storeId=store_001&month=2026-08",
            wait_until="domcontentloaded",
        )
        page.get_by_role("button", name="确认管理服务费", exact=True).wait_for(timeout=10000)

        if filter_kind == "store":
            store_filter = page.get_by_role("combobox", name="门店")
            store_filter.click()
            page.get_by_role("option", name="上海虹桥服务中心", exact=True).click()
        else:
            page.get_by_label("账期", exact=True).click()
            page.get_by_role("option", name="2026-09", exact=True).click()

        page.wait_for_timeout(100)
        assert len(pending_billing_routes) == 1

        assert page.get_by_role("button", name="确认管理服务费", exact=True).count() == 0
    finally:
        for pending_route in pending_billing_routes:
            pending_route.abort()
        context.close()


def test_settlement_version_conflict_closes_dialog_and_refreshes_statement(
    browser: Browser,
    vite_real_api_base_url: str,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    billing_requests = 0
    conflict_seen = False
    pending_billing_routes: list[object] = []
    try:
        install_settlement_user_route(page, "admin")
        page.route(
            "**/api/v1/dashboard/publications/settlement/filters*",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=api_payload(settlement_filter_meta(), publication_module="settlement"),
            ),
        )
        page.route(
            "**/api/v1/stores/store_001/monthly-settlement?*",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=api_payload(settlement_monthly_data("store_001", "上海浦东体验中心"), publication_module="settlement"),
            ),
        )

        def fulfill_billing(route) -> None:
            nonlocal billing_requests
            if "metricScope=CUMULATIVE" in route.request.url:
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=api_payload({
                        "list": [],
                        "total": 0,
                        "page": 1,
                        "pageSize": 1,
                        "metricScope": "CUMULATIVE",
                        "metrics": {
                            "cumulative": {
                                "promotionAmountCent": 38000,
                                "managementAmountCent": 9000,
                            }
                        },
                    }),
                )
                return
            billing_requests += 1
            if conflict_seen:
                pending_billing_routes.append(route)
                return
            version = 3 if conflict_seen else 2
            amount = 9000 if version == 2 else 9500
            route.fulfill(
                status=200,
                content_type="application/json",
                body=api_payload({
                    "list": [billing_statement_data(
                        "store_001",
                        "上海浦东体验中心",
                        version=version,
                        management_amount_cent=amount,
                    )],
                    "total": 1,
                    "page": 1,
                    "pageSize": 1,
                    "metricScope": "MONTH",
                    "metrics": {"month": {"promotionAmountCent": 38000, "managementAmountCent": amount}},
                }),
            )

        page.route("**/api/v1/store-settlements?*", fulfill_billing)

        def reject_confirmation(route) -> None:
            nonlocal conflict_seen
            conflict_seen = True
            route.fulfill(
                status=409,
                content_type="application/json",
                body=json.dumps({
                    "detail": {
                        "code": "VERSION_CONFLICT",
                        "message": "账单版本已变化",
                        "requestId": "req-confirm-409",
                    }
                }, ensure_ascii=False),
            )

        page.route(
            "**/api/v1/store-settlements/*/confirmations",
            reject_confirmation,
        )
        page.goto(
            f"{vite_real_api_base_url}/settlement?storeId=store_001&month=2026-08",
            wait_until="domcontentloaded",
        )
        page.get_by_role("button", name="确认管理服务费", exact=True).click()
        requests_before_confirmation = billing_requests
        dialog = page.get_by_role("dialog", name="确认管理服务费")
        with page.expect_response(
            lambda response: response.url.endswith("/confirmations"),
            timeout=10000,
        ) as conflict_response:
            dialog.get_by_role("button", name="确认提交", exact=True).click()

        assert conflict_response.value.status == 409
        expect(dialog).to_be_hidden(timeout=10000)
        page.wait_for_timeout(100)
        assert len(pending_billing_routes) == 1
        assert page.get_by_role("button", name="确认管理服务费", exact=True).count() == 0

        pending_billing_routes.pop().fulfill(
            status=200,
            content_type="application/json",
            body=api_payload({
                "list": [billing_statement_data(
                    "store_001",
                    "上海浦东体验中心",
                    version=3,
                    management_amount_cent=9500,
                )],
                "total": 1,
                "page": 1,
                "pageSize": 1,
                "metricScope": "MONTH",
                "metrics": {"month": {"promotionAmountCent": 38000, "managementAmountCent": 9500}},
            }),
        )
        management_card = page.locator("article").filter(has_text="管理服务费确认")
        expect(management_card.get_by_text("¥95.00", exact=True)).to_be_visible(
            timeout=10000,
        )
        assert billing_requests > requests_before_confirmation
    finally:
        for pending_route in pending_billing_routes:
            pending_route.abort()
        context.close()


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_sales_chart_tokens_keep_runtime_contrast(
    browser: Browser,
    vite_base_url: str,
    theme: str,
) -> None:
    context = browser.new_context(
        viewport={"width": 1440, "height": 900},
        color_scheme=theme,
    )
    context.add_init_script(
        f"window.localStorage.setItem('dydata.theme.preference', '{theme}')",
    )
    page = context.new_page()

    try:
        install_api_routes(page)
        page.goto(f"{vite_base_url}/sales", wait_until="domcontentloaded")
        page.locator(".sales-echart").first.wait_for(timeout=10000)
        colors = page.evaluate(
            """
            () => {
              const probe = document.createElement('span');
              document.body.append(probe);
              const read = (name) => {
                probe.style.color = `var(${name})`;
                return getComputedStyle(probe).color;
              };
              const result = {
                axisText: read('--chart-axis-text'),
                dataNeutralSoft: read('--chart-data-neutral-soft'),
                primary: read('--chart-primary'),
                surface: read('--chart-surface'),
              };
              probe.remove();
              return result;
            }
            """,
        )
        assert contrast_ratio(colors["axisText"], colors["surface"]) >= 4.5
        assert contrast_ratio(colors["dataNeutralSoft"], colors["surface"]) >= 3
        assert contrast_ratio(colors["primary"], colors["surface"]) >= 3
    finally:
        context.close()


@pytest.mark.parametrize("width", [390, 1440])
def test_douyin_board_dates_levels_and_auxiliary_follow(browser, vite_real_api_base_url, tmp_path, width):
    from urllib.parse import urlparse, parse_qs
    context = browser.new_context(viewport={"width": width, "height": 900})
    page = context.new_page()
    page_errors = []
    page.on("pageerror", lambda error: page_errors.append(str(error)))
    requested = []
    try:
        install_api_routes(page)

        def ranking_response(route):
            query = parse_qs(urlparse(route.request.url).query)
            requested.append(query)
            metrics = dict(storeCount=3, orderCount=10, orderAverage=3.333333,
                followNumerator=3, followDenominator=10, follow24hRate=.3,
                followRate=.4, followAnyRate=.4, followAnyNumerator=4, followAnyDenominator=10,
                verificationNumerator=2, verificationDenominator=10, verificationRate=.2,
                selfStoreVerificationCount=3)
            route.fulfill(status=200, content_type="application/json", body=api_payload(dict(
                dataMode="business", snapshotId="visual-sample", qualityJson={"followRoundsUnderObservation":449},
                periodStart=query["periodStart"][0], periodEnd=query["periodEnd"][0], level=query["level"][0],
                total=51, page=int(query["page"][0]), pageSize=50, totals=metrics,
                rows=[dict(metrics, key="visual-group", name="第二页门店" if query["page"] == ["2"] else "测试集团", rank=51 if query["page"] == ["2"] else 1)],
                latestObservedAt="2026-09-11T06:00:00Z", metricDefinitions={}), publication_module="douyin-ranking", task_metrics_contract="clue-task-v3"))

        page.route("**/api/v1/dashboard/douyin-ranking?*", ranking_response)
        page.goto(f"{vite_real_api_base_url}/metrics/douyin-ranking?periodStart=2026-09-07&periodEnd=2026-09-10",
                  wait_until="domcontentloaded")
        expect(page.get_by_role("heading", name="抖音经营打榜看板", exact=True)).to_be_visible()
        expect(page.get_by_role("link", name="测试集团", exact=True)).to_be_visible()
        expect(page.get_by_label("开始日期", exact=True)).to_have_value("2026-09-07")
        expect(page.get_by_label("结束日期", exact=True)).to_have_value("2026-09-10")
        expect(page.get_by_text("当前排名仅供参考", exact=False)).to_have_count(0)
        assert page.locator("small").filter(has_text="跟进率").count() >= 2
        follow_card = page.locator(".metric-card").filter(has_text="24小时跟进率")
        expect(follow_card.locator(".metric-card__value")).to_have_text("30%")
        expect(follow_card).to_contain_text("40%（4/10）")
        expect(page.locator(".metric-card").filter(has_text="抖音核销量（非考核）").locator(".metric-card__value")).to_have_text("3")
        page.get_by_label("结束日期", exact=True).fill("2026-09-09")
        expect(page.get_by_role("link", name="测试集团", exact=True)).to_have_attribute("href", re.compile("periodEnd=2026-09-09"))
        page.get_by_label("查看层级", exact=True).click()
        page.get_by_role("option", name="门店", exact=True).click()
        expect(page.get_by_role("heading", name="门店排名 · 抖音店均订单量", exact=True)).to_be_visible()
        names = page.get_by_text("测试集团", exact=True)
        # The heading changes before the asynchronous ranking rows arrive.
        expect(names.and_(page.locator(":visible")).first).to_be_visible()
        assert requested[-1]["level"] == ["store"]
        assert requested[-1]["periodEnd"] == ["2026-09-09"]
        page.get_by_role("button", name="下一页", exact=True).click()
        expect(page.get_by_role("button", name="下一页", exact=True)).to_be_disabled()
        names = page.get_by_text("第二页门店", exact=True)
        expect(names.first).to_be_attached()
        expect(names.and_(page.locator(":visible")).first).to_be_visible()
        assert requested[-1]["page"] == ["2"]
        page.get_by_label("结束日期", exact=True).fill("2026-09-08")
        expect(page.get_by_role("button", name="上一页", exact=True)).to_be_disabled()
        assert requested[-1]["page"] == ["1"]
        page.get_by_label("排名依据", exact=True).click()
        page.get_by_role("option", name="24小时跟进率（考核）", exact=True).click()
        expect(page.get_by_role("heading", name="门店排名 · 24小时跟进率（考核）", exact=True)).to_be_visible()
        assert requested[-1]["sortBy"] == ["follow_24h_rate"]
        assert requested[-1]["page"] == ["1"]
        page.get_by_role("button", name="导出排行", exact=True).click()
        dialog = page.get_by_role("dialog")
        expect(dialog).to_be_visible()
        expect(dialog.get_by_label("导出开始日期", exact=True)).to_have_value("2026-09-07")
        expect(dialog.get_by_label("导出结束日期", exact=True)).to_have_value("2026-09-08")
        dialog.get_by_role("checkbox", name="大区", exact=True).check()
        dialog.get_by_role("checkbox", name="区域", exact=True).check()
        dialog.get_by_role("checkbox", name="门店", exact=True).uncheck()
        expect(dialog.get_by_text("将生成 4 个工作表，每个工作表包含 2 张层级排行附表。", exact=False)).to_be_visible()
        # Published exports keep the page period immutable; an empty level selection is invalid.
        expect(dialog.get_by_label("导出开始日期", exact=True)).to_be_disabled()
        expect(dialog.get_by_label("导出结束日期", exact=True)).to_be_disabled()
        dialog.get_by_role("checkbox", name="大区", exact=True).uncheck()
        dialog.get_by_role("checkbox", name="区域", exact=True).uncheck()
        expect(dialog.get_by_role("button", name="导出 Excel", exact=True)).to_be_disabled()
        dialog.get_by_role("button", name="取消", exact=True).click()
        assert page.locator(".metric-card").evaluate_all(
            "nodes => nodes.every(node => { const r = node.getBoundingClientRect(); return r.left >= 0 && r.right <= innerWidth; })")
        assert page.evaluate("Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - innerWidth") <= 2
        assert page_errors == []
        page.screenshot(path=tmp_path / f"douyin-board-{width}.png", full_page=True)
    finally:
        context.close()


def test_ranking_uses_backend_enum_contract_and_last_complete_business_month(
    browser: Browser,
    vite_real_api_base_url: str,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    ranking_urls: list[str] = []
    try:
        page.clock.set_fixed_time("2026-10-20T02:00:00Z")
        install_settlement_user_route(page, "admin")
        meta = settlement_filter_meta()
        meta["saleMonths"] = ["2026-07"]
        meta["statementMonths"] = ["2026-08"]
        page.route(
            "**/api/v1/dashboard/publications/settlement/filters*",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=api_payload(meta, publication_module="settlement"),
            ),
        )

        def fulfill_ranking(route: object) -> None:
            request = getattr(route, "request")
            ranking_urls.append(str(request.url))
            getattr(route, "fulfill")(
                status=200,
                content_type="application/json",
                body=api_payload(
                    {
                        "periodKey": "2026-09",
                        "productType": "all",
                        "rankingBasis": "PROMOTION_FEE_MONTH",
                        "dataStatus": "READY",
                        "scopeMode": "AUTHORIZED",
                        "totals": {
                            "salesCommissionBaseCent": 0,
                            "verifiedCommissionBaseCent": 0,
                            "promotionMonthFeeCent": 0,
                        },
                        "list": [],
                        "total": 0,
                        "page": 1,
                        "pageSize": 20,
                    },
                    publication_module="settlement",
                ),
            )

        page.route("**/api/v1/dashboard/store-ranking/commission?*", fulfill_ranking)
        page.goto(f"{vite_real_api_base_url}/ranking", wait_until="domcontentloaded")
        page.get_by_text("当前筛选下没有门店结果。", exact=True).filter(visible=True).wait_for(timeout=10000)

        assert ranking_urls
        request_url = ranking_urls[-1]
        assert "periodKey=2026-09" in request_url
        assert "productScope=" not in request_url
        assert "sortBy=" not in request_url
        assert "sortOrder=" not in request_url
        assert "rankingBasis=PROMOTION_FEE_MONTH" in request_url
    finally:
        context.close()


def test_order_details_direct_url_loads_authorized_default_scope(
    browser: Browser,
    vite_real_api_base_url: str,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    order_detail_requests: list[str] = []
    try:
        page.clock.set_fixed_time("2026-10-20T02:00:00Z")
        install_settlement_user_route(page, "admin")
        page.route(
            "**/api/v1/dashboard/publications/settlement/filters*",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=api_payload(settlement_filter_meta()),
            ),
        )

        def record_request(route: object) -> None:
            request = getattr(route, "request")
            order_detail_requests.append(str(request.url))
            payload = order_fee_details_data(empty=True)
            payload["context"] = {
                **payload["context"],
                "storeId": None,
                "month": "2026-09",
            }
            getattr(route, "fulfill")(
                status=200,
                content_type="application/json",
                body=api_payload(payload),
            )

        page.route("**/api/v1/order-fee-details*", record_request)
        page.goto(
            f"{vite_real_api_base_url}/details?feeRates=0.990000&ruleVersions=stale-rule",
            wait_until="domcontentloaded",
        )
        page.get_by_text("当前筛选下没有费用记录。", exact=True).wait_for(timeout=10000)
        expect(page.get_by_text("2026-09 预览来源", exact=False).first).to_be_visible()
        assert page.get_by_role("button", name="返回单店分账", exact=True).count() == 0
        assert page.get_by_role("button", name="管理服务费", exact=True).is_enabled()
        assert order_detail_requests
        assert len(order_detail_requests) <= 2
        assert len(set(order_detail_requests)) == 1
        for request_url in order_detail_requests:
            assert "feeDirection=PROMOTION" in request_url
            assert "storeId=" not in request_url
            assert "month=2026-09" in request_url
            assert "feeRates=" not in request_url
            assert "ruleVersions=" not in request_url
    finally:
        context.close()


def test_order_details_direct_export_omits_source_rate_context(
    browser: Browser,
    vite_real_api_base_url: str,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    list_requests: list[str] = []
    export_requests: list[str] = []
    try:
        install_settlement_user_route(page, "admin")
        page.route(
            "**/api/v1/dashboard/publications/settlement/filters*",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=api_payload(settlement_filter_meta(), publication_module="settlement"),
            ),
        )

        def fulfill_export(route: object) -> None:
            request = getattr(route, "request")
            export_requests.append(str(request.url))
            getattr(route, "fulfill")(
                status=200,
                content_type="text/csv",
                headers={"Content-Disposition": 'attachment; filename="order-fees.csv"'},
                body="orderId,feeDirection\nORDER-VISUAL-001,PROMOTION\n",
            )

        def fulfill_details(route: object) -> None:
            list_requests.append(str(getattr(route, "request").url))
            payload = order_fee_details_data()
            payload["context"] = {
                **payload["context"],
                "storeId": None,
                "month": None,
            }
            getattr(route, "fulfill")(
                status=200,
                content_type="application/json",
                body=api_payload(payload, publication_module="settlement"),
            )

        page.route("**/api/v1/order-fee-details/export*", fulfill_export)
        page.route("**/api/v1/order-fee-details?*", fulfill_details)
        page.goto(f"{vite_real_api_base_url}/details", wait_until="domcontentloaded")
        page.get_by_text("ORDER-VISUAL-001", exact=True).first.wait_for(timeout=10000)

        with page.expect_download(timeout=10000):
            page.get_by_role("button", name="导出", exact=True).click()

        assert len(export_requests) == 1
        assert list_requests and all("publication_id=visual-settlement" in url for url in list_requests)
        assert "publication_id=visual-settlement" in export_requests[0]
        assert "storeId=" not in export_requests[0]
        assert "month=" not in export_requests[0]
        assert "feeRates=" not in export_requests[0]
        assert "ruleVersions=" not in export_requests[0]
    finally:
        context.close()


def test_order_fee_details_displays_structured_request_id(
    browser: Browser,
    vite_real_api_base_url: str,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    try:
        install_settlement_user_route(page, "admin")
        page.route(
            "**/api/v1/dashboard/publications/settlement/filters*",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=api_payload(settlement_filter_meta()),
            ),
        )
        page.route(
            "**/api/v1/order-fee-details*",
            lambda route: route.fulfill(
                status=422,
                content_type="application/json",
                body=json.dumps(
                    {
                        "detail": {
                            "code": "VALIDATION_FAILED",
                            "message": "请求字段校验失败",
                            "errors": [],
                            "requestId": "req-visual-422",
                        }
                    }
                ),
            ),
        )
        page.goto(
            f"{vite_real_api_base_url}/details?storeId=store_001&month=2026-08",
            wait_until="domcontentloaded",
        )
        page.get_by_text("请求编号：req-visual-422", exact=False).first.wait_for(timeout=10000)
    finally:
        context.close()


@pytest.mark.parametrize(
    ("status", "expected_text"),
    [
        (403, "当前账号没有查看或导出该门店明细的权限。"),
        (409, "当前筛选没有可导出的记录。"),
        (422, "来源上下文已变化，请返回单店分账重新进入。"),
    ],
)
def test_order_fee_details_exposes_real_api_error_states(
    browser: Browser,
    vite_real_api_base_url: str,
    status: int,
    expected_text: str,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    try:
        install_api_routes(page)
        page.route(
            "**/api/v1/dashboard/publications/settlement/filters*",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=api_payload(settlement_filter_meta()),
            ),
        )
        page.route(
            "**/api/v1/order-fee-details*",
            lambda route: route.fulfill(
                status=status,
                content_type="application/json",
                body=json.dumps({"detail": f"visual error {status}"}),
            ),
        )
        page.goto(
            f"{vite_real_api_base_url}/details?storeId=store_001&month=2026-08",
            wait_until="domcontentloaded",
        )

        page.locator("h1").wait_for(timeout=10000)
        page.wait_for_timeout(1500)
        body_text = page.locator("body").inner_text()
        assert expected_text in body_text, body_text
    finally:
        context.close()


@pytest.mark.parametrize("role", ["admin", "store"])
def test_order_fee_details_real_api_success_and_export_by_role(
    browser: Browser,
    vite_real_api_base_url: str,
    role: str,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    try:
        install_settlement_user_route(page, role)
        page.route(
            "**/api/v1/dashboard/publications/settlement/filters*",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=api_payload(settlement_filter_meta()),
            ),
        )
        page.route(
            "**/api/v1/order-fee-details/export*",
            lambda route: route.fulfill(
                status=200,
                content_type="text/csv",
                headers={"Content-Disposition": 'attachment; filename="order-fees.csv"'},
                body="orderId,feeDirection\nORDER-VISUAL-001,PROMOTION\n",
            ),
        )
        page.route(
            "**/api/v1/order-fee-details?*",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=api_payload(order_fee_details_data()),
            ),
        )
        page.goto(
            f"{vite_real_api_base_url}/details?storeId=store_001&month=2026-08",
            wait_until="domcontentloaded",
        )

        page.get_by_text("ORDER-VISUAL-001", exact=True).first.wait_for(timeout=10000)
        with page.expect_download(timeout=10000) as download_info:
            page.get_by_role("button", name="导出", exact=True).click()
        assert download_info.value.suggested_filename == "order-fees.csv"
    finally:
        context.close()


def test_order_fee_details_real_api_empty_state(
    browser: Browser,
    vite_real_api_base_url: str,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    try:
        install_settlement_user_route(page, "store")
        page.route(
            "**/api/v1/dashboard/publications/settlement/filters*",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=api_payload(settlement_filter_meta()),
            ),
        )
        page.route(
            "**/api/v1/order-fee-details?*",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=api_payload(order_fee_details_data(empty=True)),
            ),
        )
        page.goto(
            f"{vite_real_api_base_url}/details?storeId=store_001&month=2026-08",
            wait_until="domcontentloaded",
        )

        page.get_by_text("当前筛选下没有费用记录。", exact=True).wait_for(timeout=10000)
        assert page.get_by_role("button", name="导出", exact=True).is_disabled()
    finally:
        context.close()


def test_order_fee_details_export_surfaces_conflict(
    browser: Browser,
    vite_real_api_base_url: str,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    try:
        install_settlement_user_route(page, "admin")
        page.route(
            "**/api/v1/dashboard/publications/settlement/filters*",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=api_payload(settlement_filter_meta()),
            ),
        )
        page.route(
            "**/api/v1/order-fee-details/export*",
            lambda route: route.fulfill(
                status=409,
                content_type="application/json",
                body=json.dumps({"detail": "no export rows"}),
            ),
        )
        page.route(
            "**/api/v1/order-fee-details?*",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=api_payload(order_fee_details_data()),
            ),
        )
        page.goto(
            f"{vite_real_api_base_url}/details?storeId=store_001&month=2026-08",
            wait_until="domcontentloaded",
        )

        page.get_by_text("ORDER-VISUAL-001", exact=True).first.wait_for(timeout=10000)
        page.get_by_role("button", name="导出", exact=True).click()
        page.get_by_text("当前筛选没有可导出的记录。", exact=True).wait_for(timeout=10000)
    finally:
        context.close()


def test_settlement_pages_connect_to_live_fastapi_for_roles_and_error_states(
    browser: Browser,
    vite_live_api_base_url: str,
    live_fastapi_base_url: str,
) -> None:
    admin_context = browser.new_context(viewport={"width": 1440, "height": 900})
    admin_context.add_cookies(
        [{"name": "dy_e2e_role", "value": "admin", "url": live_fastapi_base_url}]
    )
    admin_page = admin_context.new_page()
    try:
        # This role/error fixture has August facts; keep its period explicit.
        admin_page.goto(f"{vite_live_api_base_url}/ranking?periodKey=2026-08", wait_until="domcontentloaded")
        admin_page.get_by_text("上海浦东体验中心", exact=True).first.wait_for(timeout=10000)
        assert "全国门店月度榜单" in admin_page.locator("body").inner_text()
    finally:
        admin_context.close()

    store_context = browser.new_context(viewport={"width": 1440, "height": 900})
    store_context.add_cookies(
        [{"name": "dy_e2e_role", "value": "store", "url": live_fastapi_base_url}]
    )
    page = store_context.new_page()
    try:
        details_url = f"{vite_live_api_base_url}/details?storeId=store_001&month=2026-08"
        page.goto(details_url, wait_until="domcontentloaded")
        page.get_by_text("ORDER-LIVE-001", exact=True).first.wait_for(timeout=10000)
        page.get_by_text("已支付 / 已核销", exact=True).first.wait_for(timeout=10000)
        with page.expect_download(timeout=10000):
            page.get_by_role("button", name="导出", exact=True).click()

        page.goto(f"{details_url}&q=missing", wait_until="domcontentloaded")
        page.get_by_text("当前筛选下没有费用记录。", exact=True).wait_for(timeout=10000)

        page.goto(
            f"{vite_live_api_base_url}/details?storeId=store_002&month=2026-08",
            wait_until="domcontentloaded",
        )
        page.get_by_text("当前账号没有查看或导出该门店明细的权限。", exact=False).first.wait_for(timeout=10000)

        page.goto(
            f"{vite_live_api_base_url}/details?statementId=expired&statementLineId=line-live-1&feeDirection=PROMOTION",
            wait_until="domcontentloaded",
        )
        page.get_by_text("请求编号：req-live-expired", exact=False).first.wait_for(timeout=10000)

        page.goto(f"{details_url}&q=export-empty", wait_until="domcontentloaded")
        page.get_by_text("ORDER-LIVE-001", exact=True).first.wait_for(timeout=10000)
        with page.expect_response(
            lambda response: response.url.split("?", 1)[0].endswith("/api/v1/order-fee-details/export"),
            timeout=10000,
        ) as export_response:
            page.get_by_role("button", name="导出", exact=True).click()
        assert export_response.value.status == 409
        page.get_by_text("当前筛选没有可导出的记录。", exact=False).first.wait_for(timeout=10000)
    finally:
        store_context.close()


@pytest.mark.parametrize("width,height", VIEWPORTS)
@pytest.mark.parametrize(
    ("name", "url_path", "expected_text", "ready_target"),
    RUNTIME_SURFACES,
)
def test_all_runtime_surfaces_render_in_dark_theme(
    browser: Browser,
    vite_base_url: str,
    tmp_path: Path,
    name: str,
    url_path: str,
    expected_text: str,
    ready_target: str,
    width: int,
    height: int,
) -> None:
    context = browser.new_context(
        viewport={"width": width, "height": height},
        color_scheme="dark",
    )
    context.add_init_script(
        "window.localStorage.setItem('dydata.theme.preference', 'dark')",
    )
    page = context.new_page()
    console_errors: list[str] = []
    page_errors: list[str] = []
    http_errors: list[str] = []
    page.on("console", lambda message: record_console_error(message, console_errors))
    page.on("pageerror", lambda error: page_errors.append(str(error)))
    page.on(
        "response",
        lambda response: record_unexpected_http_failure(response, http_errors),
    )

    try:
        install_api_routes(page)
        page.goto(f"{vite_base_url}{url_path}", wait_until="domcontentloaded")
        if ready_target == "heading":
            page.get_by_role("heading", name=expected_text, exact=True).wait_for(
                timeout=10000,
            )
        else:
            page.get_by_text(expected_text, exact=False).first.wait_for(timeout=10000)

        page.screenshot(
            path=tmp_path / f"{name}-dark-{width}.png",
            full_page=True,
        )
        metrics = page.evaluate(
            """() => ({
              bodyBackground: getComputedStyle(document.body).backgroundColor,
              horizontalOverflow:
                Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) -
                window.innerWidth,
              textLength: document.body.innerText.trim().length,
              theme: document.documentElement.dataset.theme,
              preference: document.documentElement.dataset.themePreference,
            })""",
        )

        assert metrics["theme"] == "dark"
        assert metrics["preference"] == "dark"
        assert metrics["bodyBackground"] == "rgb(16, 17, 15)"
        assert metrics["textLength"] > 20
        assert metrics["horizontalOverflow"] <= 2
        assert page.locator("h1").count() == 1
        assert console_errors == []
        assert page_errors == []
        assert http_errors == []
    finally:
        context.close()


@pytest.mark.parametrize("width,height", VIEWPORTS)
def test_commission_dashboard_mock_peer_routes_and_cumulative_state(
    browser: Browser,
    width: int,
    height: int,
) -> None:
    context = browser.new_context(viewport={"width": width, "height": height})
    page = context.new_page()
    console_errors: list[str] = []
    page_errors: list[str] = []
    page.on("console", lambda message: record_console_error(message, console_errors))
    page.on("pageerror", lambda error: page_errors.append(str(error)))

    try:
        page.goto(COMMISSION_MOCK_HTML.as_uri(), wait_until="domcontentloaded")
        for route, heading in (
            ("ranking", "全国门店榜单"),
            ("store", "单店分账"),
            ("orders", "订单费用明细"),
            ("invoice", "开票确认"),
        ):
            page.locator(f'.peer-nav a[data-route="{route}"]').click()
            page.get_by_role("heading", name=heading, exact=True).wait_for()
            assert (
                page.locator(f'.peer-nav a[data-route="{route}"]')
                .get_attribute("aria-current")
                == "page"
            )
            horizontal_overflow = page.evaluate(
                "() => Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - window.innerWidth"
            )
            assert horizontal_overflow <= 2

        page.locator('.peer-nav a[data-route="ranking"]').click()
        page.get_by_label("日期范围").select_option("all")
        page.get_by_role("heading", name="全国门店累计销售情况榜单").wait_for()
        page.get_by_text("累计排名将在 2026-08 正式账期启用", exact=False).wait_for()
        assert console_errors == []
        assert page_errors == []
    finally:
        context.close()


def test_commission_dashboard_mock_fee_links_keep_context_and_focus_workbench(
    browser: Browser,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    page_errors: list[str] = []
    page.on("pageerror", lambda error: page_errors.append(str(error)))
    try:
        page.goto(
            f"{COMMISSION_MOCK_HTML.as_uri()}#/store",
            wait_until="domcontentloaded",
        )
        promotion_link = page.get_by_role("link", name="查看订单").first
        promotion_link.click()
        page.get_by_role("heading", name="推广费订单明细", exact=True).wait_for()
        assert page.locator('button[data-direction="promotion"]').get_attribute(
            "aria-pressed"
        ) == "true"
        for key in (
            "month=2026-07",
            "store=ST-SH-001",
            "product_scope=",
            "product_type=",
            "direction=promotion",
            "ratio=",
            "version=V2026.07.1",
            "focus=workbench",
        ):
            assert key in page.url
        page.wait_for_function("() => window.scrollY > 0")
        assert page.evaluate("() => window.scrollY") > 0

        page.goto(
            f"{COMMISSION_MOCK_HTML.as_uri()}#/store",
            wait_until="domcontentloaded",
        )
        management_link = page.get_by_role("link", name="查看订单").last
        management_link.click()
        page.get_by_role("heading", name="管理服务费订单明细", exact=True).wait_for()
        assert page.locator('button[data-direction="management"]').get_attribute(
            "aria-pressed"
        ) == "true"
        assert "direction=management" in page.url

        page.goto(
            f"{COMMISSION_MOCK_HTML.as_uri()}#/orders?month=%22%5D&direction=management&focus=workbench",
            wait_until="domcontentloaded",
        )
        page.get_by_role("heading", name="管理服务费订单明细", exact=True).wait_for()
        assert page.locator('button[data-direction="management"]').get_attribute(
            "aria-pressed"
        ) == "true"
        assert page_errors == []
    finally:
        context.close()


@pytest.mark.parametrize(
    ("url_path", "current_label"),
    [
        ("/admin/clue-allocation/rules", "分配规则"),
        ("/admin/clue-allocation/trial", "分配试运行"),
        ("/admin/clue-allocation/records", "分配记录"),
        ("/admin/clue-allocation/headquarters", "总部线索池"),
    ],
)
def test_clue_allocation_tertiary_navigation_uses_stable_routes_and_v02_state(
    browser: Browser,
    vite_base_url: str,
    url_path: str,
    current_label: str,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()

    try:
        install_api_routes(page)
        page.goto(f"{vite_base_url}{url_path}", wait_until="domcontentloaded")
        page.get_by_role("heading", name="线索分配", exact=True).wait_for(timeout=10000)

        navigation = page.get_by_role("navigation", name="线索分配功能")
        links = navigation.locator("a.tertiary-nav__item")
        links.first.wait_for(state="visible", timeout=10000)
        current = navigation.locator('a.tertiary-nav__item[aria-current="page"]')
        assert links.count() == 4
        assert navigation.locator("svg").count() == 0
        assert current.inner_text() == current_label
        assert current.get_attribute("aria-current") == "page"

        metrics = current.evaluate(
            """(node) => {
              const style = getComputedStyle(node);
              const rect = node.getBoundingClientRect();
              return {
                borderBottomColor: style.borderBottomColor,
                height: rect.height,
              };
            }"""
        )
        assert metrics["borderBottomColor"] == "rgb(254, 82, 5)"
        assert metrics["height"] >= 38
    finally:
        context.close()


@pytest.mark.parametrize(
    "url_path,current_label",
    [
        ("/admin/clue-allocation/rules", "分配规则"),
        ("/admin/clue-allocation/trial", "分配试运行"),
        ("/admin/clue-allocation/records", "分配记录"),
        ("/admin/clue-allocation/headquarters", "总部线索池"),
    ],
)
def test_clue_demo_admin_allocation_uses_demo_identity_without_api_requests(
    browser: Browser,
    vite_clue_demo_base_url: str,
    url_path: str,
    current_label: str,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    api_requests: list[str] = []
    page.on(
        "request",
        lambda request: api_requests.append(request.url)
        if "/api/v1/" in request.url
        else None,
    )
    page.route("**/api/v1/**", lambda route: route.abort())
    try:
        page.goto(
            f"{vite_clue_demo_base_url}{url_path}",
            wait_until="domcontentloaded",
        )
        page.get_by_role("heading", name="线索分配", exact=True).wait_for(timeout=10000)
        page.get_by_role("navigation", name="线索分配功能").get_by_role(
            "link",
            name=current_label,
            exact=True,
        ).wait_for(timeout=10000)
        assert api_requests == []
    finally:
        context.close()


def test_clue_allocation_real_mode_requests_pages_and_renders_server_totals(
    browser: Browser,
    vite_real_api_base_url: str,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()

    def allocation_payload(data: object) -> str:
        return api_payload(data)

    def eligible_route(route: object) -> None:
        request = route.request
        page_no = 2 if "page=2" in request.url else 1
        route.fulfill(
            status=200,
            content_type="application/json",
            body=allocation_payload(
                {
                    "rows": [
                        {
                            "lead_key": f"LEAD-VISUAL-{page_no}",
                            "canonical_clue_id": f"CLUE-VISUAL-{page_no}",
                            "order_id": f"ORDER-VISUAL-{page_no}",
                            "allocation_state": "pending_allocation",
                            "pool_location": "pending_allocation",
                            "anchor_store_id": "store_001",
                            "anchor_city": "上海",
                            "anchor_city_code": "SH",
                            "updated_at": "2026-09-07T10:00:00Z",
                        }
                    ],
                    "pagination": {
                        "page": page_no,
                        "page_size": 50,
                        "total": 51,
                        "total_pages": 2,
                    },
                }
            ),
        )

    def cycles_route(route: object) -> None:
        request = route.request
        page_no = 2 if "page=2" in request.url else 1
        route.fulfill(
            status=200,
            content_type="application/json",
            body=allocation_payload(
                {
                    "rows": [],
                    "pagination": {
                        "page": page_no,
                        "page_size": 50,
                        "total": 51,
                        "total_pages": 2,
                    },
                }
            ),
        )

    try:
        install_api_routes(page)
        page.route("**/api/v1/admin/clue-allocation/eligible-leads?*", eligible_route)
        page.route("**/api/v1/admin/clue-allocation/cycles?*", cycles_route)
        page.goto(
            f"{vite_real_api_base_url}/admin/clue-allocation/trial",
            wait_until="domcontentloaded",
        )
        page.get_by_role("heading", name="线索分配", exact=True).wait_for(timeout=10000)
        page.get_by_text("共 51 条", exact=False).first.wait_for(timeout=10000)
        assert page.locator("section.clue-allocation-control .data-table").count() == 1
        pagination = page.locator("section.clue-allocation-control .table-pagination")
        pagination.get_by_role("button", name="下一页").wait_for(state="visible")
        with page.expect_request("**/api/v1/admin/clue-allocation/eligible-leads?*") as request_info:
            pagination.get_by_role("button", name="下一页").click()
        assert "page=2" in request_info.value.url
        assert "page_size=50" in request_info.value.url
        page.get_by_text("CLUE-VISUAL-2", exact=True).first.wait_for(timeout=10000)
    finally:
        context.close()


@pytest.mark.parametrize(
    "failure_mode,expected_message",
    [
        ("404", "未找到相关数据，请刷新后重试。"),
        ("500", "服务暂时不可用，请稍后重试。"),
        ("network", "网络连接异常，请检查网络后重试。"),
    ],
)
def test_clue_order_detail_real_errors_are_visible_without_mock_fallback(
    browser: Browser,
    vite_real_api_base_url: str,
    failure_mode: str,
    expected_message: str,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    order_id = "ORDER-F09-REAL-DETAIL"
    round_row = {
        "assignment_round_id": "ROUND-F09-REAL-DETAIL",
        "order_id": order_id,
        "round_no": 1,
        "store_display_status": "active_unfollowed",
        "lead_status": "active",
        "order_current_status": "paid",
        "current_assignment_round_id": "ROUND-F09-REAL-DETAIL",
        "current_round_no": 1,
        "current_round_status": "active_unfollowed",
        "current_assigned_store_id": "store_001",
        "current_assigned_store_name": "F09 真实门店",
        "is_current_round": True,
        "round_effective_status": "active",
        "can_operate_current_round": True,
        "timing_state": "active",
        "status_reason": "active_unfollowed",
        "round_status": "active_unfollowed",
        "assigned_at": "2026-09-07T00:00:00Z",
        "expires_at": None,
        "remaining_reassign_seconds": None,
        "assigned_store_id": "store_001",
        "assigned_store_name": "F09 真实门店",
        "phone_masked": "138****0000",
        "product_name": "F09 真实详情订单",
        "product_type": "service",
        "author_nickname": "F09",
        "followed_at": None,
        "follow_result": "further_follow_up",
        "reassign_reason": None,
        "reassigned_at": None,
        "verified_store_id": None,
        "verified_store_name": None,
        "verified_at": None,
        "is_self_store_verified": False,
    }

    def filters_route(route: object) -> None:
        route.fulfill(
            status=200,
            content_type="application/json",
            body=api_payload(
                {
                    "assigned_stores": [
                        {"store_id": "store_001", "store_name": "F09 真实门店"}
                    ],
                    "assigned_provinces": ["上海"],
                    "assigned_cities": ["上海"],
                    "product_types": ["service"],
                    "default_product_type": "service",
                    "lead_statuses": ["active"],
                    "round_statuses": ["active_unfollowed"],
                    "verification_statuses": ["unverified"],
                }
            ),
        )

    def rounds_route(route: object) -> None:
        route.fulfill(
            status=200,
            content_type="application/json",
            body=api_payload(
                {
                    "rows": [round_row],
                    "pagination": {
                        "page": 1,
                        "page_size": 50,
                        "total": 1,
                        "total_pages": 1,
                    },
                }
            ),
        )

    def detail_route(route: object) -> None:
        if failure_mode == "network":
            route.abort()
            return
        route.fulfill(
            status=int(failure_mode),
            content_type="application/json",
            body=json.dumps({"detail": f"F09 real detail {failure_mode}"}),
        )

    try:
        install_api_routes(page)
        page.route("**/api/v1/clues/filters*", filters_route)
        page.route("**/api/v1/clues/assignment-rounds?*", rounds_route)
        page.route(
            f"**/api/v1/clues/orders/{order_id}",
            detail_route,
        )
        page.goto(
            f"{vite_real_api_base_url}/clues/details",
            wait_until="domcontentloaded",
        )
        page.get_by_text("线索跟进列表", exact=False).first.wait_for(timeout=10000)
        with page.expect_request(f"**/api/v1/clues/orders/{order_id}"):
            page.get_by_role("button", name="查看详情", exact=True).first.click()
        dialog = page.get_by_role("dialog", name="线索跟进详情")
        dialog.wait_for(timeout=10000)
        alert = dialog.get_by_role("alert")
        alert.wait_for(timeout=10000)
        alert_text = alert.inner_text()
        assert "线索详情暂不可用：" in alert_text
        assert expected_message in alert_text
        assert dialog.locator(".clue-followup-detail__grid").count() == 0
        assert "F09 真实详情订单" not in dialog.inner_text()
    finally:
        context.close()


@pytest.mark.parametrize(
    "url_path,section_heading,endpoint",
    [
        (
            "/admin/clue-allocation/trial",
            "待试运行线索",
            "/admin/clue-allocation/eligible-leads",
        ),
        (
            "/admin/clue-allocation/trial",
            "预览与重建",
            "/admin/clue-allocation/cycles",
        ),
        (
            "/admin/clue-allocation/records",
            "最近分配决策",
            "/admin/clue-allocation/decisions",
        ),
        (
            "/admin/clue-allocation/records",
            "门店评分快照",
            "/admin/clue-allocation/store-scores",
        ),
        (
            "/admin/clue-allocation/records",
            "试运行记录",
            "/admin/clue-allocation/cycles",
        ),
        (
            "/admin/clue-allocation/records",
            "审计记录",
            "/admin/clue-allocation/audit-logs",
        ),
        (
            "/admin/clue-allocation/rules",
            "规则范围与版本",
            "/admin/clue-allocation/rules",
        ),
    ],
)
def test_clue_allocation_each_paginated_resource_can_turn_page(
    browser: Browser,
    vite_real_api_base_url: str,
    url_path: str,
    section_heading: str,
    endpoint: str,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()

    def paginated_route(route: object) -> None:
        page_no = 2 if "page=2" in route.request.url else 1
        route.fulfill(
            status=200,
            content_type="application/json",
            body=api_payload(
                {
                    "rows": [],
                    "pagination": {
                        "page": page_no,
                        "page_size": 50,
                        "total": 51,
                        "total_pages": 2,
                    },
                }
            ),
        )

    try:
        install_api_routes(page)
        page.route(f"**/api/v1{endpoint}?*", paginated_route)
        page.goto(
            f"{vite_real_api_base_url}{url_path}",
            wait_until="domcontentloaded",
        )
        section = page.get_by_role("heading", name=section_heading, exact=True).locator(
            "xpath=ancestor::section"
        )
        section.wait_for(timeout=10000)
        pagination = section.locator(".table-pagination")
        pagination.get_by_role("button", name="下一页").wait_for(state="visible")
        with page.expect_request(f"**/api/v1{endpoint}?*") as request_info:
            pagination.get_by_role("button", name="下一页").click()
        assert "page=2" in request_info.value.url
        assert "page_size=50" in request_info.value.url
        pagination.get_by_text("第 2 / 2 页", exact=True).wait_for(timeout=10000)
    finally:
        context.close()


@pytest.mark.parametrize(
    "url_path",
    ["/finance/promotion", "/settlement", "/admin/accounts"],
)
def test_clue_demo_keeps_non_clue_routes_on_live_identity_and_api(
    browser: Browser,
    vite_clue_demo_base_url: str,
    url_path: str,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    page.route("**/api/v1/auth/me", lambda route: route.abort())
    try:
        with page.expect_request("**/api/v1/auth/me", timeout=10000):
            page.goto(
                f"{vite_clue_demo_base_url}{url_path}",
                wait_until="domcontentloaded",
            )
    finally:
        context.close()


def test_clue_secondary_navigation_marks_only_the_most_specific_route_current(
    browser: Browser,
    vite_base_url: str,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()

    try:
        install_api_routes(page)
        page.goto(f"{vite_base_url}/clues/details", wait_until="domcontentloaded")
        page.get_by_text("线索跟进列表", exact=False).first.wait_for(timeout=10000)

        navigation = page.get_by_role("navigation", name="线索中心导航")
        current_links = navigation.locator('a[aria-current="page"]')

        current_links.first.wait_for(timeout=10000)
        assert current_links.count() == 1
        assert current_links.first.inner_text() == "线索明细"
        assert (
            navigation.get_by_role("link", name="线索看板", exact=True).get_attribute(
                "aria-current"
            )
            is None
        )
    finally:
        context.close()


@pytest.mark.parametrize("width,height", [*VIEWPORTS, (949, 466)])
def test_finance_primary_navigation_precedes_admin_and_has_exclusive_current_state(
    browser: Browser,
    vite_base_url: str,
    tmp_path: Path,
    width: int,
    height: int,
) -> None:
    context = browser.new_context(viewport={"width": width, "height": height})
    page = context.new_page()

    try:
        page.set_default_navigation_timeout(60000)
        install_api_routes(page)
        page.goto(f"{vite_base_url}/finance/promotion", wait_until="domcontentloaded")
        page.get_by_role("heading", name="推广服务费", exact=True).wait_for(timeout=30000)

        navigation_name = "一级导航" if width <= 920 else None
        navigation = (
            page.get_by_role("navigation", name=navigation_name)
            if navigation_name
            else page.locator(".rail-nav")
        )
        # Desktop links also contain descriptions; route identity is stable
        # across responsive text wrapping and expanded/collapsed navigation.
        for href, label in (("/finance/promotion", "财务"), ("/admin", "后台")):
            link = navigation.locator(f'a[href="{href}"]')
            expect(link).to_be_visible()
            expect(link).to_contain_text(label)
        links = navigation.locator("a")
        destinations = links.evaluate_all("nodes => nodes.map(node => node.getAttribute('href'))")
        assert destinations.index("/finance/promotion") + 1 == destinations.index("/admin")
        for href in ("/finance/promotion", "/admin"):
            link_box = navigation.locator(f'a[href="{href}"]').bounding_box()
            assert link_box is not None
            assert link_box["y"] >= 0
            assert link_box["y"] + link_box["height"] <= height
        current_links = navigation.locator('a[aria-current="page"]')
        expect(current_links).to_have_count(1)
        expect(current_links).to_have_attribute("href", "/finance/promotion")
        page.screenshot(
            path=tmp_path / f"dydata-81-finance-navigation-{width}x{height}.png",
            full_page=False,
        )

        page.goto(f"{vite_base_url}/admin", wait_until="domcontentloaded")
        page.get_by_role("heading", name="抖音经营中枢后台", exact=True).wait_for(timeout=30000)
        expect(current_links).to_have_count(1)
        expect(current_links).to_have_attribute("href", "/admin")
    finally:
        context.close()


def test_store_navigation_hides_finance_and_sap_and_direct_finance_store_is_forbidden(
    browser: Browser,
    vite_base_url: str,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()

    try:
        install_settlement_user_route(page, "store")
        page.goto(f"{vite_base_url}/settlement", wait_until="domcontentloaded")
        primary_navigation = page.locator(".rail-nav")
        primary_navigation.wait_for(timeout=10000)
        assert primary_navigation.get_by_role("link", name="财务", exact=True).count() == 0

        settlement_navigation = page.get_by_role(
            "navigation",
            name="订单分佣结算中心导航",
        )
        assert settlement_navigation.get_by_role("link", name="SAP 建议", exact=True).count() == 0

        page.goto(f"{vite_base_url}/finance/stores", wait_until="domcontentloaded")
        page.get_by_role(
            "heading",
            name="当前账号没有此页面权限",
            exact=True,
        ).wait_for(timeout=10000)
        assert primary_navigation.get_by_role("link", name="财务", exact=True).count() == 0
    finally:
        context.close()


def test_audited_internal_values_are_presented_as_user_facing_chinese(
    browser: Browser,
    vite_base_url: str,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()

    try:
        install_api_routes(page)
        page.goto(f"{vite_base_url}/admin/sync", wait_until="domcontentloaded")
        page.get_by_text("订单数据同步", exact=True).first.wait_for(timeout=10000)
        sync_text = page.locator("body").inner_text()
        assert "订单数据同步" in sync_text
        assert "订单数据：拉取" in sync_text
        assert "开放接口未返回数据" in sync_text
        assert "open api returned 0 rows" not in sync_text
        assert "Worker" not in sync_text
        assert "worker" not in sync_text
        assert not re.search(r"\borders\b", sync_text)

        page.goto(f"{vite_base_url}/clues/details", wait_until="domcontentloaded")
        page.get_by_text("线索跟进列表", exact=False).first.wait_for(timeout=10000)
        page.get_by_role("button", name="查看详情").first.click()
        dialog = page.get_by_role("dialog", name="线索跟进详情")
        dialog.wait_for(timeout=10000)
        detail_text = dialog.inner_text()
        assert "履约中" in detail_text
        assert "fulfilling" not in detail_text
        assert not re.search(r"\bactive\b", detail_text)
        assert "protected" not in detail_text

        dialog.get_by_role("button", name="下一条线索").click()
        dialog.get_by_text("跟进有效期内", exact=True).wait_for(timeout=10000)
        next_detail_text = dialog.inner_text()
        assert "跟进保护期内" in next_detail_text
        assert "核销保护期内" in next_detail_text
        assert "fulfilling" not in next_detail_text
        assert not re.search(r"\bactive\b", next_detail_text)
        assert "protected" not in next_detail_text
    finally:
        context.close()


def test_admin_rules_renders_product_fee_and_atomic_import_workflow(
    browser: Browser,
    vite_base_url: str,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    try:
        install_api_routes(page)
        page.goto(f"{vite_base_url}/admin/rules", wait_until="domcontentloaded")
        page.get_by_role("heading", name="商品分账规则管理", exact=True).wait_for(timeout=10000)
        page.get_by_role("heading", name="1. SKU 查询与批量选择", exact=True).wait_for(timeout=10000)
        body = page.locator("body").inner_text()
        assert "商品人工分类" not in body
        assert "旧单费率兼容区" not in body
        assert "SKU-ID分佣比例确认" in body
        expect(page.get_by_label("两项费率一致", exact=True)).to_be_checked()
        expect(page.get_by_label("推广服务费比例（%）", exact=True)).to_have_value("8")
        expect(page.get_by_label("管理服务费比例（%）", exact=True)).to_have_value("8")
        expect(page.get_by_label("管理服务费比例（%）", exact=True)).to_be_disabled()
        # New-entry defaults must not rewrite the immutable 8% / 10% fixture.
        published_row = page.locator(".admin-rule-table tbody tr").filter(has_text="SKU-VISUAL-001")
        expect(published_row).to_contain_text("推广 8% / 管理 10%")
        assert "已启用分佣商品列表" in body
        page.get_by_role("button", name="批量导入设置", exact=True).click()
        page.get_by_role("heading", name="批量导入设置", exact=True).wait_for(timeout=10000)
        assert "待原子提交" in page.locator("body").inner_text()
        assert "PENDING_COMMIT" not in body
    finally:
        context.close()


@pytest.mark.parametrize(
    ("path", "open_label", "input_label", "preview_label", "upload_path"),
    [
        pytest.param(
            "/finance/promotion?month=2026-08",
            "导入推广服务费厂家信息",
            "文件",
            "上传并预览",
            "/api/v1/admin/finance-imports",
            id="finance",
        ),
        pytest.param(
            "/admin/rules",
            "批量导入设置",
            "CSV / XLSX 文件",
            "上传并预校验",
            "/api/v1/admin/sku-fee-rule-imports",
            id="sku",
        ),
    ],
)
def test_import_dropzone_keeps_the_selected_file_and_supports_keyboard(
    browser: Browser,
    vite_base_url: str,
    tmp_path: Path,
    path: str,
    open_label: str,
    input_label: str,
    preview_label: str,
    upload_path: str,
) -> None:
    selected_path = tmp_path / "first.csv"
    selected_content = "skuId,rate\nSKU-FIRST,0.03\n"
    selected_path.write_bytes(selected_content.encode("utf-8"))
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()

    try:
        install_api_routes(page)
        page.route(
            f"**{upload_path}",
            lambda route: route.fulfill(status=422, json={"detail": "Test preview response"}),
        )
        page.add_init_script(
            """const originalFetch = window.fetch.bind(window);
            window.fetch = async (resource, options) => {
              const body = options?.body;
              if (body instanceof FormData) {
                const file = body.get("file");
                if (file instanceof File) {
                  window.previewFile = {name: file.name, content: await file.text()};
                }
              }
              return originalFetch(resource, options);
            };"""
        )
        page.goto(f"{vite_base_url}{path}", wait_until="domcontentloaded")
        page.get_by_role("button", name=open_label, exact=True).click()
        file_input = page.get_by_label(input_label, exact=True)
        zone = page.locator(".ui-file-dropzone").filter(has=file_input)
        surface = zone.locator(".ui-file-dropzone__surface")
        filename = zone.locator(".ui-file-dropzone__primary")
        alert = zone.get_by_role("alert")

        def drop_file(name: str) -> None:
            transfer = page.evaluate_handle(
                """name => {
                  const data = new DataTransfer();
                  data.items.add(new File(["dragged file"], name));
                  return data;
                }""",
                name,
            )
            try:
                surface.dispatch_event("drop", {"dataTransfer": transfer})
            finally:
                transfer.dispose()

        file_input.focus()
        page.keyboard.press("Shift+Tab")
        expect(file_input).not_to_be_focused()
        expect(surface).to_have_css("box-shadow", "none")
        page.keyboard.press("Tab")
        expect(file_input).to_be_focused()
        expect(surface).not_to_have_css("box-shadow", "none")

        with page.expect_file_chooser() as first_choice:
            page.keyboard.press("Space")
        first_choice.value.set_files(selected_path)
        expect(filename).to_have_text("first.csv")

        drop_file("unsupported.txt")
        expect(alert).to_contain_text("文件格式不支持")
        expect(filename).to_have_text("first.csv")
        drop_file("second.XLSX")
        expect(filename).to_have_text("second.XLSX")
        expect(alert).to_have_count(0)

        with page.expect_file_chooser() as repeated_choice:
            file_input.press("Space")
        repeated_choice.value.set_files(selected_path)
        expect(filename).to_have_text("first.csv")

        file_input.set_input_files(
            {"name": "unsupported.txt", "mimeType": "text/plain", "buffer": b"invalid"}
        )
        expect(alert).to_contain_text("文件格式不支持")
        expect(filename).to_have_text("first.csv")
        with page.expect_request(
            lambda request: request.method == "POST" and request.url.endswith(upload_path)
        ):
            page.get_by_role("button", name=preview_label, exact=True).click()
        assert page.evaluate("window.previewFile") == {
            "name": "first.csv",
            "content": selected_content,
        }
    finally:
        context.close()


def test_admin_rules_invalid_import_explains_atomic_zero_write(
    browser: Browser,
    vite_base_url: str,
    tmp_path: Path,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    invalid_batch = {
        "batchId": "IMPORT-VISUAL-INVALID",
        "fileName": "invalid.csv",
        "batchStatus": "VALIDATION_FAILED",
        "commitMode": "ATOMIC",
        "effectiveDate": "2026-08-01",
        "totalCount": 1,
        "validCount": 0,
        "successCount": 0,
        "failedCount": 1,
        "uploadedBy": "visual-admin",
        "validatedAt": "2026-07-20T10:10:00Z",
        "committedAt": None,
        "hasResultFile": True,
    }
    try:
        install_api_routes(page)
        page.route(
            "**/api/v1/admin/sku-fee-rule-imports",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=api_payload({
                    "batch": invalid_batch,
                    "errorPreview": [{
                        "rowNumber": 2,
                        "skuName": "错误商品",
                        "skuId": "SKU-INVALID",
                        "promotionServiceFeeRate": "2",
                        "managementServiceFeeRate": None,
                        "validationStatus": "INVALID",
                        "errors": [
                            {"field": "promotionServiceFeeRate", "code": "OUT_OF_RANGE", "message": "必须在 0 到 1 之间"},
                            {"field": "managementServiceFeeRate", "code": "REQUIRED", "message": "不能为空"},
                        ],
                        "createdRuleVersion": None,
                    }],
                    "hasMoreErrors": False,
                }),
            ),
        )
        file_path = tmp_path / "invalid.csv"
        file_path.write_text(
            "skuName,skuId,promotionServiceFeeRate,managementServiceFeeRate\n错误商品,SKU-INVALID,2,\n",
            encoding="utf-8",
        )
        page.goto(f"{vite_base_url}/admin/rules", wait_until="domcontentloaded")
        page.get_by_role("button", name="批量导入设置", exact=True).click()
        page.get_by_role("heading", name="批量导入设置", exact=True).wait_for(timeout=10000)
        page.locator('input[type="file"]').set_input_files(str(file_path))
        page.get_by_role("button", name="上传并预校验", exact=True).click()
        page.get_by_text("整批未写入", exact=False).first.wait_for(timeout=10000)
        body = page.locator("body").inner_text()
        assert "第 2 行" in body
        assert "promotionServiceFeeRate：必须在 0 到 1 之间" in body
        assert "managementServiceFeeRate：不能为空" in body
        assert page.get_by_role("button", name="确认原子提交", exact=True).is_disabled()
    finally:
        context.close()


def test_admin_rules_switching_import_batch_replaces_stale_row_errors(
    browser: Browser,
    vite_base_url: str,
    tmp_path: Path,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    uploaded_batch = {
        "batchId": "IMPORT-UPLOADED-INVALID",
        "fileName": "uploaded-invalid.csv",
        "batchStatus": "VALIDATION_FAILED",
        "commitMode": "ATOMIC",
        "effectiveDate": "2026-08-01",
        "totalCount": 1,
        "validCount": 0,
        "successCount": 0,
        "failedCount": 1,
        "uploadedBy": "visual-admin",
        "validatedAt": "2026-07-20T10:10:00Z",
        "committedAt": None,
        "hasResultFile": True,
    }
    historical_batch = {
        **uploaded_batch,
        "batchId": "IMPORT-HISTORICAL-INVALID",
        "fileName": "historical-invalid.csv",
    }
    try:
        install_api_routes(page)
        page.route(
            "**/api/v1/admin/sku-fee-rule-imports",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=api_payload({
                    "batch": uploaded_batch,
                    "errorPreview": [{
                        "rowNumber": 2,
                        "skuName": "旧错误商品",
                        "skuId": "SKU-OLD-ERROR",
                        "promotionServiceFeeRate": "2",
                        "managementServiceFeeRate": "0.1",
                        "validationStatus": "INVALID",
                        "errors": [{"field": "skuId", "code": "OLD_ERROR", "message": "旧批次错误"}],
                        "createdRuleVersion": None,
                    }],
                    "hasMoreErrors": False,
                }),
            ),
        )
        page.route(
            "**/api/v1/admin/sku-fee-rule-imports?*",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=api_payload({"list": [historical_batch], "total": 1, "page": 1, "pageSize": 10}),
            ) if route.request.method == "GET" else route.fallback(),
        )
        page.route(
            "**/api/v1/admin/sku-fee-rule-imports/IMPORT-HISTORICAL-INVALID?*",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=api_payload({
                    "batch": historical_batch,
                    "rows": {
                        "list": [{
                            "rowNumber": 7,
                            "skuName": "新错误商品",
                            "skuId": "SKU-NEW-ERROR",
                            "promotionServiceFeeRate": "0.08",
                            "managementServiceFeeRate": None,
                            "validationStatus": "INVALID",
                            "errors": [{"field": "managementServiceFeeRate", "code": "NEW_ERROR", "message": "新批次错误"}],
                            "createdRuleVersion": None,
                        }],
                        "total": 1,
                        "page": 1,
                        "pageSize": 200,
                    },
                }),
            ),
        )
        file_path = tmp_path / "uploaded-invalid.csv"
        file_path.write_text(
            "skuName,skuId,promotionServiceFeeRate,managementServiceFeeRate\n旧错误商品,SKU-OLD-ERROR,2,0.1\n",
            encoding="utf-8",
        )
        page.goto(f"{vite_base_url}/admin/rules", wait_until="domcontentloaded")
        page.get_by_role("button", name="批量导入设置", exact=True).click()
        page.locator('input[type="file"]').set_input_files(str(file_path))
        page.get_by_role("button", name="上传并预校验", exact=True).click()
        page.get_by_text("旧批次错误", exact=False).wait_for(timeout=10000)
        page.get_by_role("button", name="historical-invalid.csv", exact=False).click()
        page.get_by_text("新批次错误", exact=False).wait_for(timeout=10000)
        assert page.get_by_text("旧批次错误", exact=False).count() == 0
    finally:
        context.close()


def test_admin_fee_publish_reuses_idempotency_key_after_uncertain_network_failure(
    browser: Browser,
    vite_base_url: str,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    observed_keys: list[str] = []
    rebuild_requests = 0
    attempts = 0

    def handle_publish(route) -> None:
        nonlocal attempts
        attempts += 1
        observed_keys.append(route.request.headers.get("idempotency-key", ""))
        if attempts == 1:
            route.abort("timedout")
            return
        route.fulfill(
            status=200,
            content_type="application/json",
            body=api_payload({
                "ruleVersion": "SFR-RETRY-VISUAL",
                "skuId": "SKU-VISUAL-001",
                "skuName": "精诚养车基础保养",
                "productScope": "精诚养车",
                "productType": "基础保养",
                "promotionServiceFeeRate": "0.080000",
                "managementServiceFeeRate": "0.100000",
                "effectiveDate": "2026-08-02",
                "effectiveAt": "2026-08-02T00:00:00+08:00",
                "ruleStatus": "ACTIVE",
                "previousRuleVersion": "SFR-20260801-VISUAL",
                "createdBy": "visual-admin",
                "changeReason": "网络不确定重试",
                "publishedAt": "2026-07-20T10:20:00Z",
            }),
        )

    def handle_rebuild(route) -> None:
        nonlocal rebuild_requests
        rebuild_requests += 1
        route.fulfill(
            status=200,
            content_type="application/json",
            body=api_payload({
                "jobId": "admin-sku-fee-rules-rebuild-visual",
                "rebuildStatus": "queued",
            }),
        )

    try:
        install_api_routes(page)
        page.route("**/api/v1/admin/sku-fee-rules", handle_publish)
        page.route("**/api/v1/admin/sku-fee-rules/rebuild", handle_rebuild)
        page.goto(f"{vite_base_url}/admin/rules", wait_until="domcontentloaded")
        selection_section = page.get_by_role(
            "heading", name="1. SKU 查询与批量选择", exact=True
        ).locator("xpath=ancestor::section")
        selection_section.get_by_label("SKU ID", exact=True).fill("SKU-VISUAL-001")
        selection_section.get_by_role("button", name="查询并选择", exact=True).click()
        section = page.get_by_role("heading", name="2. SKU-ID分佣比例确认", exact=True).locator("xpath=ancestor::section")
        section.get_by_label("两项费率一致", exact=True).uncheck()
        section.get_by_label("推广服务费比例（%）", exact=True).fill("8")
        section.get_by_label("管理服务费比例（%）", exact=True).fill("10")
        section.get_by_label("生效日期", exact=True).fill("2026-08-02")
        section.get_by_label("变更原因", exact=True).fill("网络不确定重试")
        section.get_by_role("button", name="应用比例并检查预选", exact=True).click()
        page.get_by_role("button", name="确认发布", exact=True).first.click()
        dialog = page.get_by_role("dialog", name="分佣规则发布确认")
        dialog.get_by_role("button", name="确认发布", exact=True).click()
        page.get_by_text("发布中断", exact=False).wait_for(timeout=10000)
        dialog.get_by_role("button", name="确认发布", exact=True).click()
        page.get_by_text("已发布 1 个 SKU", exact=False).wait_for(timeout=10000)
        assert len(observed_keys) == 2
        assert len(observed_keys[0]) >= 16
        assert observed_keys[0] == observed_keys[1]
        page.get_by_text("结算重算任务已自动排队", exact=False).wait_for(timeout=10000)
        # Rule persistence now queues the rebuild atomically in the API;
        # browser retries must not add a second, separate rebuild request.
        assert rebuild_requests == 0
    finally:
        context.close()


def test_admin_sync_renders_safe_product_sync_history(
    browser: Browser,
    vite_base_url: str,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    try:
        install_api_routes(page)
        page.goto(f"{vite_base_url}/admin/sync", wait_until="domcontentloaded")
        page.get_by_role("heading", name="商品主数据同步", exact=True).wait_for(timeout=10000)
        page.get_by_role("button", name="查看详情", exact=True).click()
        page.get_by_role("heading", name="运行详情", exact=True).wait_for(timeout=10000)
        body = page.locator("body").inner_text()
        assert "增量同步" in body
        assert "成功" in body
        assert "最近成功同步" in body
        assert "数据质量问题" in body
        assert "受影响 SKU 样例" in body
        assert "nextCursorMasked" not in body
        assert "cookie" not in body.lower()
        assert "token" not in body.lower()
    finally:
        context.close()


def test_admin_sync_displays_stable_code_and_sanitized_error_summary(
    browser: Browser,
    vite_base_url: str,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    failed_run = {
        "syncRunId": "PRODUCT-SYNC-VISUAL-FAILED",
        "mode": "INCREMENTAL",
        "status": "FAILED",
        "startedAt": "2026-07-20T08:00:00Z",
        "finishedAt": "2026-07-20T08:01:00Z",
        "observedCount": 3,
        "insertedCount": 0,
        "updatedCount": 0,
        "unchangedCount": 0,
        "failedCount": 3,
        "latestSuccessfulSyncedAt": "2026-07-19T08:00:00Z",
        "nextCursorMasked": None,
        "errorCode": "DOUYIN_UPSTREAM_FAILED",
        "errorMessage": "上游商品服务暂时不可用，请稍后重试",
    }
    try:
        install_api_routes(page)
        page.route(
            "**/api/v1/admin/product-sync-runs?*",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=api_payload({"list": [failed_run], "total": 1, "page": 1, "pageSize": 20}),
            ),
        )
        page.route(
            "**/api/v1/admin/product-sync-runs/PRODUCT-SYNC-VISUAL-FAILED",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=api_payload({
                    "run": failed_run,
                    "phaseCounts": {"fetch": 3},
                    "affectedSkuSample": [],
                    "dataQualityIssueCount": 3,
                    "retryable": True,
                }),
            ),
        )
        page.goto(f"{vite_base_url}/admin/sync", wait_until="domcontentloaded")
        page.get_by_role("button", name="查看详情", exact=True).click()
        page.get_by_text("DOUYIN_UPSTREAM_FAILED", exact=True).wait_for(timeout=10000)
        page.get_by_text("上游商品服务暂时不可用，请稍后重试", exact=True).wait_for(timeout=10000)
        body = page.locator("body").inner_text().lower()
        assert "cookie" not in body
        assert "token" not in body
    finally:
        context.close()


def test_admin_rules_uses_live_fastapi_for_save_reload_publish_and_conflict(
    browser: Browser,
    vite_live_admin_api_base_url: str,
    live_admin_fastapi_base_url: str,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    context.add_cookies(
        [{"name": "dy_e2e_role", "value": "admin", "url": live_admin_fastapi_base_url}]
    )
    page = context.new_page()
    try:
        page.goto(
            f"{vite_live_admin_api_base_url}/admin/rules",
            wait_until="domcontentloaded",
        )
        page.get_by_role("tab", name="未启用分佣商品列表", exact=False).click()
        selection_section = page.get_by_role(
            "heading", name="1. SKU 查询与批量选择", exact=True
        ).locator("xpath=ancestor::section")
        selection_section.get_by_label("SKU ID", exact=True).fill("SKU-LIVE-ADMIN-001")
        selection_section.get_by_role("button", name="查询并选择", exact=True).click()
        fee_section = page.get_by_role(
            "heading", name="2. SKU-ID分佣比例确认", exact=True
        ).locator("xpath=ancestor::section")
        fee_section.get_by_label("两项费率一致", exact=True).uncheck()
        fee_section.get_by_label("推广服务费比例（%）", exact=True).fill("8")
        fee_section.get_by_label("管理服务费比例（%）", exact=True).fill("10")
        fee_section.get_by_label("生效日期", exact=True).fill("2026-08-02")
        fee_section.get_by_label("变更原因", exact=True).fill("真实 FastAPI 首次发布")
        fee_section.get_by_role("button", name="应用比例并检查预选", exact=True).click()
        page.get_by_role("button", name="确认发布", exact=True).first.click()
        dialog = page.get_by_role("dialog", name="分佣规则发布确认")
        dialog.get_by_role("button", name="确认发布", exact=True).click()
        page.get_by_text("已发布 1 个 SKU", exact=False).wait_for(timeout=10000)

        page.get_by_role("tab", name="已启用分佣商品列表", exact=False).click()
        selection_section.get_by_role("button", name="查询并选择", exact=True).click()
        fee_section.get_by_label("变更原因", exact=True).fill("重复生效日冲突验证")
        fee_section.get_by_role("button", name="应用比例并检查预选", exact=True).click()
        page.get_by_role("button", name="确认发布", exact=True).first.click()
        dialog = page.get_by_role("dialog", name="分佣规则发布确认")
        with page.expect_response(lambda response: response.request.method == "POST"
                                  and response.url.endswith("/api/v1/admin/sku-fee-rules")) as conflict:
            dialog.get_by_role("button", name="确认发布", exact=True).click()
        assert conflict.value.status == 409, conflict.value.text()
        detail = conflict.value.json()["detail"]
        assert detail["code"] == "SKU_FEE_RULE_DATE_CONFLICT"
        expect(page.get_by_text(detail["message"], exact=False)).to_be_visible()
        expect(page.get_by_text("错误码：SKU_FEE_RULE_DATE_CONFLICT", exact=False)).to_be_visible()
        rules = context.request.get(
            f"{live_admin_fastapi_base_url}/api/v1/admin/sku-fee-rules?skuId=SKU-LIVE-ADMIN-001"
        )
        assert rules.status == 200
        assert sum(row["effectiveDate"] == "2026-08-02" for row in rules.json()["data"]["list"]) == 1
    finally:
        context.close()


def _write_fee_import_file(
    path: Path,
    rows: list[tuple[str, str, str, str]],
) -> None:
    headers = [
        "skuName",
        "skuId",
        "promotionServiceFeeRate",
        "managementServiceFeeRate",
    ]
    if path.suffix == ".csv":
        lines = [",".join(headers)]
        lines.extend(",".join(row) for row in rows)
        path.write_text("\ufeff" + "\n".join(lines) + "\n", encoding="utf-8")
        return
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(headers)
    for row in rows:
        sheet.append(list(row))
    output = BytesIO()
    workbook.save(output)
    path.write_bytes(output.getvalue())


@pytest.mark.parametrize(
    ("extension", "valid_index", "invalid_index", "effective_date"),
    [
        (".csv", 2, 4, "2026-08-03"),
        (".xlsx", 3, 5, "2026-08-04"),
    ],
)
def test_admin_rules_uses_live_fastapi_for_atomic_import_and_result_file(
    browser: Browser,
    vite_live_admin_api_base_url: str,
    live_admin_fastapi_base_url: str,
    tmp_path: Path,
    extension: str,
    valid_index: int,
    invalid_index: int,
    effective_date: str,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    context.add_cookies(
        [{"name": "dy_e2e_role", "value": "admin", "url": live_admin_fastapi_base_url}]
    )
    page = context.new_page()
    valid_sku = f"SKU-LIVE-ADMIN-{valid_index:03d}"
    invalid_sku = f"SKU-LIVE-ADMIN-{invalid_index:03d}"
    try:
        page.goto(
            f"{vite_live_admin_api_base_url}/admin/rules",
            wait_until="domcontentloaded",
        )
        page.get_by_role("button", name="批量导入设置", exact=True).click()
        section = page.get_by_role("dialog", name="批量导入设置")
        valid_file = tmp_path / f"valid{extension}"
        _write_fee_import_file(
            valid_file,
            [(f"真实联调保养 SKU {valid_index}", valid_sku, "0.08", "0.10")],
        )
        section.get_by_label("整批生效日期", exact=True).fill(effective_date)
        section.locator('input[type="file"]').set_input_files(str(valid_file))
        section.get_by_role("button", name="上传并预校验", exact=True).click()
        page.get_by_text("全量预校验通过", exact=False).wait_for(timeout=10000)
        section.get_by_label("提交变更原因", exact=True).fill(f"真实 {extension} 原子导入")
        section.get_by_role("button", name="确认原子提交", exact=True).click()
        page.get_by_text("整批已原子写入 1 条规则", exact=False).wait_for(timeout=10000)

        invalid_file = tmp_path / f"invalid{extension}"
        _write_fee_import_file(
            invalid_file,
            [(f"真实联调保养 SKU {invalid_index}", invalid_sku, "2", "0.10")],
        )
        section.get_by_label("整批生效日期", exact=True).fill(effective_date)
        section.locator('input[type="file"]').set_input_files(str(invalid_file))
        section.get_by_role("button", name="上传并预校验", exact=True).click()
        page.get_by_text("整批未写入", exact=False).first.wait_for(timeout=10000)
        assert section.get_by_role("button", name="确认原子提交", exact=True).is_disabled()
        with page.expect_download(timeout=10000):
            section.get_by_role("button", name="下载结果文件", exact=True).click()

        valid_response = json.loads(
            urllib.request.urlopen(
                f"{live_admin_fastapi_base_url}/api/v1/admin/sku-fee-rules?skuId={valid_sku}",
                timeout=10,
            ).read()
        )
        invalid_response = json.loads(
            urllib.request.urlopen(
                f"{live_admin_fastapi_base_url}/api/v1/admin/sku-fee-rules?skuId={invalid_sku}",
                timeout=10,
            ).read()
        )
        assert valid_response["data"]["total"] == 1
        assert invalid_response["data"]["total"] == 0
    finally:
        context.close()


def test_admin_sync_uses_live_fastapi_for_queued_success_failed_and_partial(
    browser: Browser,
    vite_live_admin_api_base_url: str,
    live_admin_fastapi_base_url: str,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    context.add_cookies(
        [{"name": "dy_e2e_role", "value": "admin", "url": live_admin_fastapi_base_url}]
    )
    page = context.new_page()
    try:
        page.goto(
            f"{vite_live_admin_api_base_url}/admin/sync",
            wait_until="domcontentloaded",
        )
        section = page.get_by_role(
            "heading", name="商品主数据同步", exact=True
        ).locator("xpath=ancestor::section")

        section.get_by_label("触发原因", exact=True).fill("真实浏览器成功同步")
        section.get_by_role("button", name="触发商品同步", exact=True).click()
        section.locator(".resource-notice").get_by_text("已入队", exact=False).wait_for(timeout=10000)
        section.get_by_text("成功", exact=True).first.wait_for(timeout=15000)

        section.get_by_label("触发原因", exact=True).fill("真实浏览器失败同步")
        section.get_by_role("button", name="触发商品同步", exact=True).click()
        section.locator(".resource-notice").get_by_text("已入队", exact=False).wait_for(timeout=10000)
        section.get_by_text("失败", exact=True).first.wait_for(timeout=15000)
        section.get_by_role("button", name="查看详情", exact=True).first.click()
        section.get_by_text("DOUYIN_UPSTREAM_FAILED", exact=True).wait_for(timeout=10000)
        section.get_by_text("上游商品服务暂时不可用，请稍后重试", exact=True).wait_for(timeout=10000)

        section.get_by_label("触发原因", exact=True).fill("真实浏览器部分同步")
        section.get_by_role("button", name="触发商品同步", exact=True).click()
        section.locator(".resource-notice").get_by_text("已入队", exact=False).wait_for(timeout=10000)
        section.get_by_text("部分成功", exact=True).first.wait_for(timeout=15000)
        section.get_by_role("button", name="查看详情", exact=True).first.click()
        section.get_by_text("PRODUCT_SYNC_PARTIAL", exact=True).wait_for(timeout=10000)
        section.get_by_text("1 个 SKU 校验失败，其他快照已提交", exact=True).wait_for(timeout=10000)

        body = section.inner_text().lower()
        assert "cookie" not in body
        assert "token" not in body
        assert "raw_payload" not in body
    finally:
        context.close()


@pytest.mark.parametrize("width,height", [(390, 844), (1440, 900)])
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_activation_guide_reminder_flow(
    browser: Browser, vite_base_url: str, tmp_path: Path,
    width: int, height: int, theme: str,
) -> None:
    context = browser.new_context(viewport={"width": width, "height": height})
    context.add_init_script(f"localStorage.setItem('dydata.theme.preference', '{theme}')")
    page = context.new_page()
    try:
        install_unauthenticated_route(page)
        page.route("**/api/v1/auth/activation-status", lambda route: route.fulfill(
            content_type="application/json", body=json.dumps({"data": {"status": "ready"}}),
        ))
        page.goto(f"{vite_base_url}/auth/activate")
        dialog = page.get_by_role("dialog", name="激活前，请先阅读账号激活指南")
        expect(dialog).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.screenshot(path=tmp_path / f"activation-reminder-{width}-{theme}.png")
        with page.expect_popup() as popup_info:
            dialog.get_by_role("button", name="先看激活指南").click()
        guide = popup_info.value
        guide.wait_for_load_state()
        assert "/account-activation-guide/index.html" in guide.url
        expect(guide.get_by_text("导出后先检查账号类型和认证状态", exact=True)).to_be_visible()
        assert guide.evaluate("window.opener === null")
        guide.close()
        dialog.get_by_role("button", name="已了解，继续激活").click()
        expect(dialog).not_to_be_visible()
        page.get_by_placeholder("输入导出数据中的账户所属ID").fill("123456")
        page.get_by_placeholder("输入导出数据中的所属账户关联 POI ID").fill("654321")
        page.get_by_role("button", name="激活状态核验", exact=True).click()
        expect(page.get_by_placeholder("仅输入数字和英文字母")).to_be_visible()
        expect(dialog).not_to_be_visible()
        page.get_by_role("button", name="返回修改门店信息").click()
        expect(page.get_by_placeholder("输入导出数据中的账户所属ID")).to_have_value("123456")
        expect(dialog).not_to_be_visible()
        page.get_by_role("tab", name="账号登录", exact=True).click()
        expect(dialog).not_to_be_visible()
        page.get_by_role("tab", name="账号激活", exact=True).click()
        expect(dialog).to_be_visible()
        page.keyboard.press("Escape")
        expect(dialog).not_to_be_visible()
        page.reload()
        expect(dialog).to_be_visible()
        page.goto(f"{vite_base_url}/auth/reset-password")
        expect(page.get_by_role("heading", name="重置密码", exact=True)).to_be_visible()
        expect(dialog).not_to_be_visible()
    finally:
        context.close()


def install_unauthenticated_route(page: Page) -> None:
    page.route(
        "**/api/v1/auth/me",
        lambda route: route.fulfill(
            status=401,
            content_type="application/json",
            body=json.dumps({"detail": "Not authenticated"}),
        ),
    )


@pytest.mark.parametrize("width,height", VIEWPORTS)
@pytest.mark.parametrize(
    ("url_path", "expected_heading"),
    [
        ("/login", "账号登录"),
        ("/auth/activate", "账号激活"),
        ("/auth/reset-password", "重置密码"),
    ],
)
def test_auth_surfaces_follow_the_v02_visual_contract(
    browser: Browser,
    vite_base_url: str,
    url_path: str,
    expected_heading: str,
    width: int,
    height: int,
) -> None:
    context = browser.new_context(viewport={"width": width, "height": height})
    page = context.new_page()
    console_errors: list[str] = []
    page_errors: list[str] = []
    http_errors: list[str] = []
    page.on("console", lambda message: record_console_error(message, console_errors))
    page.on("pageerror", lambda error: page_errors.append(str(error)))
    page.on(
        "response",
        lambda response: record_unexpected_http_failure(response, http_errors),
    )

    try:
        install_unauthenticated_route(page)
        page.goto(f"{vite_base_url}{url_path}", wait_until="domcontentloaded")
        if url_path == "/auth/activate":
            page.get_by_role("button", name="已了解，继续激活").click()
        page.get_by_role("heading", name=expected_heading, exact=True).wait_for(
            timeout=10000,
        )

        horizontal_overflow = page.evaluate(
            "() => Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - window.innerWidth",
        )
        assert page.locator("h1").count() == 1
        assert horizontal_overflow <= 2
        assert console_errors == []
        assert page_errors == []
        assert http_errors == []
    finally:
        context.close()


@pytest.mark.parametrize("width,height", VIEWPORTS)
@pytest.mark.parametrize(
    ("url_path", "expected_heading", "authenticated"),
    [
        ("/login", "账号登录", False),
        ("/auth/activate", "账号激活", False),
        ("/auth/reset-password", "重置密码", False),
        ("/auth/cli/authorize", "缺少授权码", True),
        ("/auth/mcp/authorize", "无法继续授权", True),
    ],
)
def test_auth_and_authorization_surfaces_render_dark_signature_contract(
    browser: Browser,
    vite_base_url: str,
    tmp_path: Path,
    url_path: str,
    expected_heading: str,
    authenticated: bool,
    width: int,
    height: int,
) -> None:
    context = browser.new_context(
        viewport={"width": width, "height": height},
        color_scheme="dark",
    )
    context.add_init_script(
        "window.localStorage.setItem('dydata.theme.preference', 'dark')",
    )
    page = context.new_page()

    try:
        if authenticated:
            install_api_routes(page)
        else:
            install_unauthenticated_route(page)

        page.goto(f"{vite_base_url}{url_path}", wait_until="domcontentloaded")
        if url_path == "/auth/activate":
            page.get_by_role("button", name="已了解，继续激活").click()
        page.get_by_role("heading", name=expected_heading, exact=True).wait_for(
            timeout=10000,
        )
        signature = page.get_by_role("img", name="Powered by SPACE AI Native")
        signature.wait_for(timeout=10000)
        signature_contract = signature.evaluate(
            """(node) => {
              const copy = node.querySelector(
                '.dc-brand-attribution__copy .dc-brand-attribution__glyph',
              );
              const native = node.querySelector(
                '.dc-brand-attribution__native .dc-brand-attribution__glyph',
              );
              const ai = node.querySelector(
                '.dc-brand-attribution__ai .dc-brand-attribution__glyph',
              );
              const identity = node.querySelector('.dc-brand-attribution__mark');
              return {
                copyMask: copy ? getComputedStyle(copy).webkitMaskImage : "",
                nativeMask: native ? getComputedStyle(native).webkitMaskImage : "",
                aiColor: ai ? getComputedStyle(ai).backgroundColor : "",
                nativeColor: native ? getComputedStyle(native).backgroundColor : "",
                identityWidth: identity ? Math.round(identity.getBoundingClientRect().width) : 0,
                material: node.dataset.material ?? "",
                accentScope: node.dataset.accentScope ?? "",
                variant: node.dataset.variant ?? "",
                textContent: node.textContent?.trim() ?? "",
              };
            }""",
        )
        horizontal_overflow = page.evaluate(
            "() => Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - window.innerWidth",
        )

        page.screenshot(
            path=tmp_path / f"auth-dark-{expected_heading}-{width}.png",
            full_page=True,
        )
        assert page.locator("html").get_attribute("data-theme") == "dark"
        assert signature_contract["textContent"] == ""
        assert signature_contract["copyMask"] != "none"
        assert signature_contract["nativeMask"] != "none"
        assert signature_contract["aiColor"] == "rgb(254, 82, 5)"
        assert signature_contract["nativeColor"] == "rgb(183, 185, 177)"
        assert signature_contract["identityWidth"] == 108
        assert signature_contract["material"] == "flat"
        assert signature_contract["accentScope"] == "orbit-only"
        assert signature_contract["variant"] == "compact-horizontal"
        assert horizontal_overflow <= 2
        assert page.locator("h1").count() == 1
    finally:
        context.close()


@pytest.mark.parametrize(
    ("url_path", "expected_text", "selector", "expected_rows"),
    [
        ("/clues/details", "线索跟进列表", ".clue-filter-bar", 2),
        ("/details", "推广费订单明细", ".detail-filter-bar--single-line", 1),
    ],
)
def test_detail_filter_bars_fit_desktop_without_overlap(
    browser: Browser,
    vite_base_url: str,
    url_path: str,
    expected_text: str,
    selector: str,
    expected_rows: int,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()

    try:
        install_api_routes(page)
        page.goto(f"{vite_base_url}{url_path}", wait_until="domcontentloaded")
        page.get_by_text(expected_text, exact=False).first.wait_for(timeout=10000)

        metrics = page.locator(selector).evaluate(
            """(node) => {
              const children = Array.from(node.children).filter(
                (child) => getComputedStyle(child).display !== "none",
              );
              const rows = new Set(
                children.map((child) => Math.round(child.getBoundingClientRect().bottom)),
              );
              const boxes = children.map((child) => child.getBoundingClientRect());
              const overlaps = boxes.flatMap((box, index) => boxes.slice(index + 1)
                .filter((other) => Math.min(box.right, other.right) - Math.max(box.left, other.left) > 1
                  && Math.min(box.bottom, other.bottom) - Math.max(box.top, other.top) > 1));
              return {
                childCount: children.length,
                clientWidth: node.clientWidth,
                rowCount: rows.size,
                scrollWidth: node.scrollWidth,
                overlapCount: overlaps.length,
                pageWidth: Math.max(document.documentElement.scrollWidth, document.body.scrollWidth),
                viewportWidth: window.innerWidth,
              };
            }""",
        )

        assert metrics["childCount"] > 0
        assert metrics["rowCount"] == expected_rows
        assert metrics["scrollWidth"] - metrics["clientWidth"] <= 2
        assert metrics["overlapCount"] == 0
        assert metrics["pageWidth"] - metrics["viewportWidth"] <= 2
    finally:
        context.close()


def test_clue_filter_collapse_action_is_hidden_in_desktop_layout(
    browser: Browser,
    vite_base_url: str,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()

    try:
        install_api_routes(page)
        page.goto(f"{vite_base_url}/clues/details", wait_until="domcontentloaded")
        page.get_by_text("线索跟进列表", exact=False).first.wait_for(timeout=10000)

        assert not page.get_by_role("button", name="收起筛选", exact=True).is_visible()
    finally:
        context.close()


def test_clue_filter_collapse_action_closes_the_narrow_filter_panel(
    browser: Browser,
    vite_base_url: str,
) -> None:
    context = browser.new_context(viewport={"width": 390, "height": 844})
    page = context.new_page()

    try:
        install_api_routes(page)
        page.goto(f"{vite_base_url}/clues/details", wait_until="domcontentloaded")
        page.get_by_text("线索跟进列表", exact=False).first.wait_for(timeout=10000)

        toggle = page.locator(".clue-filter-toggle")
        panel = page.locator("#clue-filter-panel")
        collapse = page.get_by_role("button", name="收起筛选", exact=True)

        assert toggle.get_attribute("aria-expanded") == "false"
        assert not panel.is_visible()
        toggle.click()
        assert toggle.get_attribute("aria-expanded") == "true"
        assert panel.is_visible()
        assert collapse.is_visible()

        collapse.click()
        assert toggle.get_attribute("aria-expanded") == "false"
        assert not panel.is_visible()
    finally:
        context.close()


def test_sales_metric_cards_share_one_white_card_treatment(
    browser: Browser,
    vite_base_url: str,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()

    try:
        install_api_routes(page)
        page.goto(f"{vite_base_url}/sales", wait_until="domcontentloaded")
        page.get_by_role("heading", name="核销表现", exact=True).wait_for(timeout=10000)

        cards = page.locator(".metric-card")
        expect(cards).to_have_count(6, timeout=30000)
        treatments = cards.evaluate_all(
            """(nodes) => nodes.map((node) => {
              const style = getComputedStyle(node);
              const accent = getComputedStyle(node, "::before");
              return {
                backgroundColor: style.backgroundColor,
                borderColor: style.borderColor,
                borderRadius: style.borderRadius,
                boxShadow: style.boxShadow,
                accentContent: accent.content,
                accentHeight: accent.height,
              };
            })""",
        )

        assert {item["backgroundColor"] for item in treatments} == {"rgb(255, 255, 255)"}
        assert len({item["borderColor"] for item in treatments}) == 1
        assert {item["borderRadius"] for item in treatments} == {"8px"}
        assert len({item["boxShadow"] for item in treatments}) == 1
        assert {item["accentContent"] for item in treatments} == {"none"}
        assert {item["accentHeight"] for item in treatments} == {"auto"}
    finally:
        context.close()


def test_workspace_global_actions_stay_at_the_topbar_inline_end(
    browser: Browser,
    vite_base_url: str,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()

    try:
        install_api_routes(page)
        page.goto(f"{vite_base_url}/sales", wait_until="domcontentloaded")
        page.get_by_role("heading", name="核销表现", exact=True).wait_for(timeout=10000)

        topbar = page.locator(".workspace-topbar")
        actions = page.locator(".workspace-actions")
        identity = page.locator(".account-cluster__identity")
        command_buttons = page.locator(".account-cluster .utility-button")
        topbar_box = topbar.bounding_box()
        actions_box = actions.bounding_box()

        assert topbar_box is not None
        assert actions_box is not None
        assert actions_box["x"] > topbar_box["x"] + topbar_box["width"] / 2
        assert abs(
            (actions_box["x"] + actions_box["width"])
            - (topbar_box["x"] + topbar_box["width"] - 28)
        ) <= 1

        identity_treatment = identity.evaluate(
            """(node) => {
              const style = getComputedStyle(node);
              return { height: style.height, borderRadius: style.borderRadius };
            }""",
        )
        command_treatments = command_buttons.evaluate_all(
            """(nodes) => nodes.map((node) => {
              const style = getComputedStyle(node);
              return { height: style.height, borderRadius: style.borderRadius };
            })""",
        )

        assert identity_treatment == {"height": "38px", "borderRadius": "6px"}
        assert command_treatments
        assert all(
            treatment == identity_treatment for treatment in command_treatments
        )
    finally:
        context.close()


@pytest.mark.parametrize(
    ("url_path", "expected_text"),
    [
        ("/clues/details", "线索跟进列表"),
        ("/details?storeId=ST-SH-001&month=2026-08", "推广费订单明细"),
    ],
)
def test_desktop_detail_pages_keep_pagination_visible_and_scroll_table_region(
    browser: Browser,
    vite_base_url: str,
    url_path: str,
    expected_text: str,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()

    try:
        install_api_routes(page)
        page.goto(f"{vite_base_url}{url_path}", wait_until="domcontentloaded")
        page.get_by_text(expected_text, exact=False).first.wait_for(timeout=10000)
        page.locator(
            ".content-section--data-workspace .table-wrap--contained-sticky"
        ).wait_for(timeout=10000)
        page.locator(
            ".content-section--data-workspace .table-pagination"
        ).wait_for(timeout=10000)

        metrics = page.evaluate(
            """() => {
              const frame = document.querySelector(".page-frame--data-workspace");
              const section = document.querySelector(".content-section--data-workspace");
              const tableWrap = document.querySelector(
                ".content-section--data-workspace .table-wrap--contained-sticky",
              );
              const pagination = document.querySelector(
                ".content-section--data-workspace .table-pagination",
              );
              if (!frame || !section || !tableWrap || !pagination) {
                return null;
              }
              const frameRect = frame.getBoundingClientRect();
              const sectionRect = section.getBoundingClientRect();
              const tableRect = tableWrap.getBoundingClientRect();
              const paginationRect = pagination.getBoundingClientRect();
              return {
                frameWidth: frameRect.width,
                rootVerticalOverflow:
                  Math.max(document.documentElement.scrollHeight, document.body.scrollHeight) -
                  window.innerHeight,
                sectionBottom: sectionRect.bottom,
                tableHeight: tableRect.height,
                paginationBottom: paginationRect.bottom,
                viewportWidth: window.innerWidth,
                viewportHeight: window.innerHeight,
              };
            }""",
        )

        assert metrics is not None
        assert metrics["frameWidth"] >= metrics["viewportWidth"] - 120
        assert metrics["rootVerticalOverflow"] <= 2
        assert metrics["tableHeight"] >= 180
        assert metrics["paginationBottom"] <= metrics["viewportHeight"]
        assert metrics["sectionBottom"] <= metrics["viewportHeight"]
    finally:
        context.close()


def test_finance_pages_use_live_fastapi_for_admin_formal_data_and_store_forbidden(
    browser: Browser,
    vite_live_admin_api_base_url: str,
    live_admin_fastapi_base_url: str,
) -> None:
    admin_context = browser.new_context(viewport={"width": 1440, "height": 900})
    admin_page = admin_context.new_page()
    finance_responses: list[int] = []
    admin_page.on(
        "response",
        lambda response: finance_responses.append(response.status)
        if "/api/v1/admin/finance/" in response.url
        else None,
    )
    try:
        admin_page.goto(
            f"{vite_live_admin_api_base_url}/finance/promotion?month=2026-08",
            wait_until="domcontentloaded",
        )
        admin_page.get_by_role("heading", name="推广服务费", exact=True).wait_for(timeout=10000)
        admin_page.get_by_text("深圳临港认证服务店", exact=True).first.wait_for(timeout=10000)
        assert finance_responses and all(status == 200 for status in finance_responses)
        assert admin_page.locator(".resource-notice--error").count() == 0
    finally:
        admin_context.close()

    store_context = browser.new_context(viewport={"width": 1440, "height": 900})
    try:
        store_context.add_cookies([
            {
                "name": "dy_e2e_role",
                "value": "store",
                "url": live_admin_fastapi_base_url,
            }
        ])
        forbidden = store_context.request.get(
            f"{live_admin_fastapi_base_url}/api/v1/admin/finance/summary",
            params={
                "month": "2026-08",
                "feeDirection": "PROMOTION",
                "metricScope": "MONTH",
            },
        )
        assert forbidden.status == 403
        assert forbidden.json()["detail"]["code"] == "DATA_SCOPE_FORBIDDEN"
    finally:
        store_context.close()


@pytest.mark.parametrize("width,height", VIEWPORTS)
def test_dydata_81_finance_uat_uses_real_fastapi_at_three_viewports(
    browser: Browser,
    vite_live_admin_api_base_url: str,
    width: int,
    height: int,
) -> None:
    context = browser.new_context(viewport={"width": width, "height": height})
    page = context.new_page()
    console_errors: list[str] = []
    page_errors: list[str] = []
    api_failures: list[str] = []
    page.on("console", lambda message: record_console_error(message, console_errors))
    page.on("pageerror", lambda error: page_errors.append(str(error)))
    page.on(
        "response",
        lambda response: api_failures.append(f"{response.status} {response.url}")
        if "/api/v1/admin/" in response.url and response.status >= 400
        else None,
    )
    surfaces = [
        (
            "promotion",
            "/finance/promotion?month=2026-08",
            "推广服务费",
            "深圳临港认证服务店",
            None,
        ),
        (
            "management",
            "/finance/management?month=2026-08",
            "管理服务费",
            "杭州滨江直营服务店",
            None,
        ),
        (
            "orders-promotion",
            "/finance/orders/promotion?month=2026-08",
            "推广服务费订单明细",
            "DY2026071900842",
            None,
        ),
        (
            "orders-management",
            "/finance/orders/management?month=2026-08",
            "管理服务费订单明细",
            "DY20260622001935",
            None,
        ),
        (
            "stores",
            "/finance/stores?month=2026-08",
            "门店基础信息",
            "深圳临港认证服务店",
            None,
        ),
        (
            "stores-sap",
            "/finance/stores?month=2026-08",
            "门店基础信息",
            "uat-store-1-sap-suggestion",
            "SAP异议处理",
        ),
        (
            "disputes",
            "/finance/disputes?month=2026-08",
            "账单异议",
            "uat-dispute-001",
            None,
        ),
        (
            "imports",
            "/finance/imports",
            "导入记录",
            "uat-basic-info-import",
            None,
        ),
    ]
    output_dir = (
        REPO_ROOT
        / "output"
        / "playwright"
        / "dydata-81-g5"
        / f"{width}x{height}"
    )
    output_dir.mkdir(parents=True, exist_ok=True)
    try:
        for name, path, heading, ready_text, tab_name in surfaces:
            page.goto(
                f"{vite_live_admin_api_base_url}{path}",
                wait_until="domcontentloaded",
            )
            page.get_by_role("heading", name=heading, exact=True, level=1).wait_for(
                timeout=15000
            )
            if tab_name is not None:
                page.get_by_role("tab", name=tab_name, exact=True).click()
            ready_locator = page.get_by_text(ready_text, exact=True)
            (ready_locator.last if width <= 920 else ready_locator.first).wait_for(
                timeout=15000
            )
            assert page.locator(".resource-notice--error").count() == 0
            horizontal_overflow = page.evaluate(
                "() => Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - window.innerWidth"
            )
            assert horizontal_overflow <= 2, f"{name} overflowed by {horizontal_overflow}px"
            if name.startswith("orders-"):
                layout = page.locator(".finance-order-filters").evaluate(
                    """(root) => {
                      const nodes = Array.from(
                        root.querySelectorAll('.finance-order-filters__row > *'),
                      ).filter((node) => {
                        const style = getComputedStyle(node);
                        const rect = node.getBoundingClientRect();
                        return style.display !== 'none' && rect.width > 0 && rect.height > 0;
                      });
                      const boxes = nodes.map((node) => node.getBoundingClientRect());
                      const overlaps = [];
                      for (let left = 0; left < boxes.length; left += 1) {
                        for (let right = left + 1; right < boxes.length; right += 1) {
                          const a = boxes[left];
                          const b = boxes[right];
                          const overlapX = Math.min(a.right, b.right) - Math.max(a.left, b.left);
                          const overlapY = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
                          if (overlapX > 1 && overlapY > 1) overlaps.push([left, right]);
                        }
                      }
                      const actions = root.querySelector('.finance-order-filter-actions')?.getBoundingClientRect();
                      const rootRect = root.getBoundingClientRect();
                      return {
                        overlaps,
                        actionsInside:
                          !!actions &&
                          actions.left >= rootRect.left - 1 &&
                          actions.right <= rootRect.right + 1,
                      };
                    }"""
                )
                assert layout["overlaps"] == []
                assert layout["actionsInside"] is True
            page.screenshot(path=output_dir / f"{name}.png", full_page=True)
            if name in {"promotion", "management"}:
                import_label = (
                    "导入推广服务费厂家信息"
                    if name == "promotion"
                    else "导入管理服务费厂家信息"
                )
                page.get_by_role("button", name=import_label, exact=True).click()
                page.get_by_role(
                    "heading", name="导入财务数据", exact=True, level=2
                ).wait_for(timeout=10000)
                module_order = page.evaluate(
                    """() => {
                      const metrics = document.querySelector('.finance-metric-grid');
                      const panel = Array.from(document.querySelectorAll('h2')).find(
                        (node) => node.textContent?.trim() === '导入财务数据',
                      )?.closest('section');
                      if (!metrics || !panel) return null;
                      return {
                        metricBottom: metrics.getBoundingClientRect().bottom + window.scrollY,
                        panelTop: panel.getBoundingClientRect().top + window.scrollY,
                      };
                    }"""
                )
                assert module_order is not None
                assert module_order["metricBottom"] <= module_order["panelTop"] + 1
                page.screenshot(
                    path=output_dir / f"{name}-import-open.png",
                    full_page=True,
                )
        assert console_errors == []
        assert page_errors == []
        assert api_failures == []
    finally:
        context.close()


def test_dydata_81_dispute_detection_persists_through_real_api_and_refresh(
    browser: Browser,
    vite_live_admin_api_base_url: str,
    live_admin_fastapi_base_url: str,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    try:
        page.goto(
            f"{vite_live_admin_api_base_url}/finance/disputes?month=2026-08",
            wait_until="domcontentloaded",
        )
        page.get_by_text("uat-dispute-001", exact=True).first.wait_for(timeout=15000)
        page.get_by_role("button", name="处理", exact=True).click()
        page.get_by_role("button", name="启动系统检测", exact=True).click()
        page.get_by_text("系统检测完成", exact=True).wait_for(timeout=15000)
        page.get_by_text("正式数据库一致性检查通过", exact=True).first.wait_for(
            timeout=15000
        )

        latest = context.request.get(
            f"{live_admin_fastapi_base_url}/api/v1/admin/disputes/uat-dispute-001/detections/latest"
        )
        assert latest.status == 200
        detection = latest.json()["data"]
        assert detection["status"] == "SUCCEEDED"
        assert detection["progressPercent"] == 100
        assert detection["resultSummary"] == "正式数据库一致性检查通过"

        page.reload(wait_until="domcontentloaded")
        page.get_by_text("uat-dispute-001", exact=True).first.wait_for(timeout=15000)
        page.get_by_role("button", name="处理", exact=True).click()
        page.get_by_text("系统检测完成", exact=True).wait_for(timeout=10000)
        page.get_by_text("正式数据库一致性检查通过", exact=True).first.wait_for(
            timeout=10000
        )
        output_dir = REPO_ROOT / "output" / "playwright" / "dydata-81-g5" / "1440x900"
        output_dir.mkdir(parents=True, exist_ok=True)
        page.screenshot(
            path=output_dir / "dispute-detection-persisted.png",
            full_page=True,
        )
    finally:
        context.close()


@pytest.mark.parametrize("width,height", VIEWPORTS)
def test_dydata_81_store_dispute_entry_stays_collapsed_until_confirmation(
    browser: Browser,
    vite_live_admin_api_base_url: str,
    live_admin_fastapi_base_url: str,
    width: int,
    height: int,
) -> None:
    context = browser.new_context(viewport={"width": width, "height": height})
    context.add_cookies(
        [{"name": "dy_e2e_role", "value": "store", "url": live_admin_fastapi_base_url}]
    )
    page = context.new_page()
    try:
        page.goto(
            f"{vite_live_admin_api_base_url}/settlement?storeId=store-1&month=2026-08",
            wait_until="domcontentloaded",
        )
        page.get_by_role("heading", name="单店分账", exact=True, level=1).wait_for(
            timeout=15000
        )
        entry = page.get_by_role("button", name="发起账单异议", exact=True)
        expect(entry).to_be_visible()
        entry.click()
        confirmation = page.get_by_role("dialog")
        confirmation.get_by_role("heading", name="确认发起账单异议", exact=True).wait_for()
        confirmation.get_by_role("button", name="确认发起", exact=True).click()
        dialog = page.get_by_role("dialog")
        dialog.get_by_role("heading", name="发起账单异议", exact=True).wait_for()
        for label in ("异议类型", "争议金额（元）", "费用方向", "联系人", "手机号", "争议订单", "问题说明"):
            expect(dialog.get_by_text(label, exact=True)).to_be_visible()
        expect(dialog.locator('input[type="file"]')).to_have_count(0)
        expect(dialog.get_by_text("证明材料", exact=True)).to_have_count(0)
        expect(dialog).to_contain_text("无需附件")
        submit = dialog.get_by_role("button", name="提交异议并开始检测", exact=True)
        expect(submit).to_be_enabled()
        submissions = []
        page.on("request", lambda request: submissions.append(request) if request.method == "POST" and request.url.endswith("/disputes") else None)
        submit.click()
        expect(dialog.get_by_role("alert")).to_contain_text("请填写理由、联系人、11 位手机号和正数争议金额")
        assert submissions == []
        description = f"无附件账单核验 {width}x{height}"
        dialog.get_by_label("争议金额（元）", exact=True).fill("1.23")
        dialog.get_by_label("联系人", exact=True).fill("视觉测试联系人")
        dialog.get_by_label("手机号", exact=True).fill("13812345678")
        dialog.get_by_label("争议订单", exact=True).fill("DY2026071900842")
        dialog.get_by_label("问题说明", exact=True).fill(description)
        with page.expect_response(lambda response: response.request.method == "POST" and response.url.endswith("/disputes")) as submitted:
            submit.click()
        response = submitted.value
        assert response.status == 200, response.text()
        dispute = response.json()["data"]
        assert len(submissions) == 1
        payload = submissions[0].post_data_json
        assert payload["evidence"] == []
        assert payload["disputedAmountCent"] == 123
        assert payload["orders"] == [{"orderId": "DY2026071900842", "disputedAmountCent": 123}]
        assert payload["readVersion"] == 1
        assert dispute["status"] == "PENDING"
        assert dispute["description"] == description
        assert dispute["evidence"] == []
        expect(page.get_by_role("dialog")).to_have_count(0)
        expect(page.get_by_role("status").filter(has_text="异议已提交。")).to_be_visible()
        persisted = context.request.get(f"{live_admin_fastapi_base_url}/api/v1/store-settlements/uat-statement-store-1/disputes")
        assert persisted.status == 200, persisted.text()
        saved = [item for item in persisted.json()["data"]["list"] if item["disputeId"] == dispute["disputeId"]]
        assert len(saved) == 1
        assert saved[0]["description"] == description and saved[0]["evidence"] == []
        output_dir = (
            REPO_ROOT
            / "output"
            / "playwright"
            / "dydata-81-g5"
            / "dispute-entry"
            / f"{width}x{height}"
        )
        output_dir.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=output_dir / "store-settlement-dispute-entry.png", full_page=True)
    finally:
        context.close()


def test_dydata_81_finance_sibling_navigation_resets_direction_state(
    browser: Browser,
    vite_live_admin_api_base_url: str,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    try:
        page.goto(
            f"{vite_live_admin_api_base_url}/finance/promotion?month=2026-08",
            wait_until="domcontentloaded",
        )
        page.get_by_role("heading", name="推广服务费", exact=True, level=1).wait_for(
            timeout=15000
        )
        page.get_by_role(
            "button", name="导入推广服务费厂家信息", exact=True
        ).click()
        page.get_by_role("heading", name="导入财务数据", exact=True, level=2).wait_for(
            timeout=10000
        )

        page.get_by_role("link", name="管理服务费", exact=True).click()
        page.get_by_role("heading", name="管理服务费", exact=True, level=1).wait_for(
            timeout=15000
        )
        assert page.get_by_role(
            "heading", name="导入财务数据", exact=True, level=2
        ).count() == 0
        page.get_by_role(
            "button", name="导入管理服务费厂家信息", exact=True
        ).click()
        management_import_panel = page.get_by_role(
            "heading", name="导入财务数据", exact=True, level=2
        ).locator("xpath=ancestor::section[1]")
        expect(management_import_panel.get_by_role("combobox")).to_have_value(
            "管理服务费厂家结果"
        )

        page.get_by_role("button", name="查看管理服务费订单明细", exact=True).click()
        page.get_by_role(
            "heading", name="管理服务费订单明细", exact=True, level=1
        ).wait_for(timeout=15000)
        page.get_by_text("DY20260622001935", exact=True).first.wait_for(timeout=15000)
        page.get_by_role("link", name="推广服务费明细", exact=True).click()
        page.get_by_role(
            "heading", name="推广服务费订单明细", exact=True, level=1
        ).wait_for(timeout=15000)
        page.get_by_text("DY2026071900842", exact=True).first.wait_for(timeout=15000)
        assert page.get_by_text("DY20260622001935", exact=True).count() == 0
    finally:
        context.close()


def test_dydata_81_imports_same_path_navigation_resets_query_bound_state(
    browser: Browser,
    vite_live_admin_api_base_url: str,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    try:
        page.goto(
            f"{vite_live_admin_api_base_url}/finance/promotion?month=2026-08",
            wait_until="domcontentloaded",
        )
        page.get_by_role("button", name="导入推广服务费厂家信息", exact=True).click()
        page.get_by_role("link", name="查看导入记录", exact=True).click()
        page.get_by_role("heading", name="导入记录", exact=True, level=1).wait_for(
            timeout=15000
        )
        expect(page).to_have_url(
            re.compile(
                r"/finance/imports\?importType=PROMOTION_FACTORY_RESULT&month=2026-08$"
            )
        )
        expect(page.get_by_role("combobox").first).to_have_value(
            "推广服务费厂家结果"
        )

        page.get_by_role("link", name="导入记录", exact=True).click()

        expect(page).to_have_url(re.compile(r"/finance/imports$"))
        expect(page.get_by_role("combobox").first).to_have_value("全部类型")
        assert page.get_by_role("heading", name="批次详情", exact=True).count() == 0
    finally:
        context.close()


def test_dydata_81_single_sap_correction_updates_effective_value_via_real_api(
    browser: Browser,
    vite_live_admin_api_base_url: str,
    live_admin_fastapi_base_url: str,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    try:
        page.goto(
            f"{vite_live_admin_api_base_url}/finance/stores?month=2026-08",
            wait_until="domcontentloaded",
        )
        page.get_by_role("tab", name="SAP异议处理", exact=True).click()
        page.get_by_text("uat-store-1-sap-suggestion", exact=True).first.wait_for(
            timeout=15000
        )
        page.get_by_role("button", name="查看详情", exact=True).click()
        page.get_by_role("heading", name="单条矫正有效 SAP", exact=True).wait_for(
            timeout=10000
        )
        page.get_by_label("最终有效 SAP", exact=True).fill("S1002888")
        page.get_by_label("矫正原因", exact=True).fill("UAT 单条矫正验证")
        output_dir = REPO_ROOT / "output" / "playwright" / "dydata-81-g5" / "1440x900"
        output_dir.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=output_dir / "sap-single-correction.png", full_page=True)
        page.get_by_role(
            "button", name="确认矫正并生成新版本", exact=True
        ).click()
        page.get_by_text(
            "有效 SAP 已生成新版本；门店原值、财务导入值、操作人和时间继续保留。历史账单与订单快照不回写。",
            exact=True,
        ).wait_for(timeout=15000)

        refreshed = context.request.get(
            f"{live_admin_fastapi_base_url}/api/v1/admin/finance/stores",
            params={
                "month": "2026-08",
                "feeDirection": "PROMOTION",
                "metricScope": "MONTH",
                "q": "store-1",
            },
        )
        assert refreshed.status == 200
        row = refreshed.json()["data"]["list"][0]
        assert row["storeMaintainedSapCode"] == "S1002999"
        assert row["financeImportedSapCode"] == "S1002888"
        assert row["effectiveSapCode"] == "S1002888"
        assert row["effectiveSapVersion"] == 2
        assert row["effectiveSapUpdatedBy"] == "live-admin"
    finally:
        context.close()


def test_management_pending_invoice_row_rechecks_live_record_and_cannot_submit_after_404(
    browser: Browser,
    vite_base_url: str,
) -> None:
    """A pending analytical row rechecks live facts; 404 never enables correction."""
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    install_api_routes(page)
    pending_row = {
        "invoiceId": None,
        "storeId": "store-pending-001",
        "storeName": "财务待开票门店",
        "effectiveSapCode": "SAP-PENDING-001",
        "statementId": "statement-pending-001",
        "statementMonth": "2026-08",
        "statementAmountCent": 2300,
        "confirmedAmountCent": 2300,
        "feeDirection": "MANAGEMENT",
        "versionNo": None,
        "isCurrent": None,
        "invoiceNumber": None,
        "invoiceDate": None,
        "invoiceAmountCent": None,
        "status": "PENDING_INVOICE",
        "sourceType": None,
        "importBatchId": None,
        "registeredAt": None,
        "settlementBatchMonth": None,
        "rejectionReason": None,
        "factoryDeductionDate": None,
        "factoryDeductionAmountCent": None,
        "settledAt": None,
    }
    page.route(
        "**/api/v1/admin/finance/summary?*",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=api_payload({
                "month": "2026-08",
                "storeId": None,
                "feeDirection": "MANAGEMENT",
                "metricScope": "MONTH",
                "metrics": {
                    "statementTotalCent": 2300,
                    "confirmedAmountCent": 2300,
                    "pendingInvoiceAmountCent": 2300,
                    "issuedAmountCent": 0,
                    "settledOrDeductedAmountCent": 0,
                },
            }, publication_module="finance"),
        ),
    )
    page.route(
        "**/api/v1/admin/finance/invoices?*",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=api_payload({
                "list": [pending_row],
                "total": 1,
                "page": 1,
                "pageSize": 50,
            }, publication_module="finance"),
        ),
    )
    current_reads: list[str] = []

    def missing_current_record(route) -> None:
        current_reads.append(route.request.url)
        route.fulfill(status=404, content_type="application/json", body=json.dumps({
            "detail": {"code": "RESOURCE_NOT_FOUND", "message": "当前没有管理费发票记录"},
        }, ensure_ascii=False))

    page.route("**/api/v1/admin/finance/management-invoices/store-pending-001/2026-08/current", missing_current_record)
    try:
        page.goto(
            f"{vite_base_url}/finance/management?month=2026-08",
            wait_until="domcontentloaded",
        )
        pending_store = page.get_by_text("财务待开票门店", exact=True).first
        pending_store.wait_for(timeout=10000)
        expect(page.get_by_text("SAP-PENDING-001", exact=True).first).to_be_visible()
        expect(page.locator("table").get_by_text("待开票", exact=True)).to_be_visible()
        assert page.get_by_role("button", name="更正", exact=True).count() == 0
        pending_store.dblclick()
        expect(page.get_by_role("alert").filter(has_text="未找到相关数据，请刷新后重试。")).to_be_visible()
        assert len(current_reads) == 1
        expect(page.get_by_label("发票号码", exact=True)).to_have_count(0)
        expect(page.get_by_label("发票金额（分）", exact=True)).to_have_count(0)
        expect(page.get_by_role("button", name="确认更正", exact=True)).to_be_disabled()
    finally:
        context.close()


def query_param_value(url: str, name: str) -> str | None:
    match = re.search(rf"[?&]{re.escape(name)}=([^&]*)", url)
    return match.group(1) if match else None


def test_dydata_97_management_history_filter_matches_list_and_export(
    browser: Browser,
    vite_base_url: str,
) -> None:
    """管理费勾选历史后，列表与导出必须共用同一个 includeHistory 筛选。

    接口响应用 route 模拟，覆盖的是前端筛选对象与下载链路，
    不代表真实后端联调。
    """
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    install_api_routes(page)
    list_requests: list[str] = []
    export_requests: list[str] = []
    current_row = {
        "invoiceId": "invoice-current-097",
        "storeId": "store-current-097",
        "storeName": "当前版本校准门店",
        "effectiveSapCode": "SAP-CURRENT-097",
        "statementId": "statement-current-097",
        "statementMonth": "2026-08",
        "statementAmountCent": 320000,
        "confirmedAmountCent": 320000,
        "feeDirection": "MANAGEMENT",
        "versionNo": 2,
        "isCurrent": True,
        "invoiceNumber": "12345678901234567891",
        "invoiceDate": "2026-08-10",
        "invoiceAmountCent": 320000,
        "status": "APPROVED_SETTLED",
        "sourceType": 2,
        "importBatchId": None,
        "registeredAt": "2026-08-12T08:00:00+08:00",
        "settlementBatchMonth": "2026-08",
        "rejectionReason": None,
        "factoryDeductionDate": "2026-08-21",
        "factoryDeductionAmountCent": 320000,
        "settledAt": None,
    }
    history_row = {
        **current_row,
        "invoiceId": "invoice-history-097",
        "storeName": "历史版本校准门店",
        "effectiveSapCode": "SAP-HISTORY-097",
        "versionNo": 1,
        "isCurrent": False,
        "invoiceNumber": "12345678901234567890",
        "invoiceAmountCent": 300000,
    }

    def fulfill_finance_invoice_request(route: object) -> None:
        url = str(getattr(getattr(route, "request"), "url"))
        if "/admin/finance/invoices/export" in url:
            export_requests.append(url)
            csv_lines = [
                "门店,SAP,账期,发票号码",
                "当前版本校准门店,SAP-CURRENT-097,2026-08,12345678901234567891",
            ]
            if query_param_value(url, "includeHistory") == "true":
                csv_lines.append(
                    "历史版本校准门店,SAP-HISTORY-097,2026-08,12345678901234567890"
                )
            getattr(route, "fulfill")(
                status=200,
                content_type="text/csv; charset=utf-8",
                headers={
                    "Content-Disposition": 'attachment; filename="management-invoices.csv"'
                },
                body="\r\n".join(csv_lines) + "\r\n",
            )
            return
        list_requests.append(url)
        rows = [current_row]
        if query_param_value(url, "includeHistory") == "true":
            rows = [current_row, history_row]
        getattr(route, "fulfill")(
            status=200,
            content_type="application/json",
            body=api_payload({
                "list": rows,
                "total": len(rows),
                "page": 1,
                "pageSize": 50,
            }, publication_module="finance"),
        )

    page.route(
        "**/api/v1/admin/finance/summary?*",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=api_payload({
                "month": "2026-08",
                "storeId": None,
                "feeDirection": "MANAGEMENT",
                "metricScope": "MONTH",
                "metrics": {
                    "statementTotalCent": 620000,
                    "confirmedAmountCent": 620000,
                    "pendingInvoiceAmountCent": 0,
                    "issuedAmountCent": 620000,
                    "settledOrDeductedAmountCent": 620000,
                },
            }, publication_module="finance"),
        ),
    )
    page.route(
        "**/api/v1/admin/finance/invoices**",
        fulfill_finance_invoice_request,
    )
    try:
        page.goto(
            f"{vite_base_url}/finance/management?month=2026-08",
            wait_until="domcontentloaded",
        )
        page.get_by_role("heading", name="管理服务费", exact=True, level=1).wait_for(
            timeout=10000
        )
        expect(
            page.get_by_text("SAP-CURRENT-097", exact=True).first
        ).to_be_visible()
        expect(page.get_by_text("SAP-HISTORY-097", exact=True)).to_have_count(0)
        assert list_requests
        assert query_param_value(list_requests[-1], "includeHistory") == "false"

        page.get_by_role("button", name="查看历史版本", exact=True).click()
        expect(
            page.get_by_text("SAP-HISTORY-097", exact=True).first
        ).to_be_visible()
        assert query_param_value(list_requests[-1], "includeHistory") == "true"

        with page.expect_download(timeout=10000) as history_download:
            page.get_by_role(
                "button", name="导出当前筛选结果", exact=True
            ).click()
        assert query_param_value(export_requests[-1], "includeHistory") == "true"
        history_csv = Path(history_download.value.path()).read_text(encoding="utf-8")
        assert "SAP-HISTORY-097" in history_csv
        assert "SAP-CURRENT-097" in history_csv

        with page.expect_response(lambda response: "/admin/finance/invoices?" in response.url
                                  and query_param_value(response.url, "includeHistory") == "false") as current_response:
            page.get_by_role("button", name="仅看当前版本", exact=True).click()
        assert current_response.value.status == 200
        expect(page.get_by_text("SAP-CURRENT-097", exact=True).first).to_be_visible()
        expect(page.get_by_text("SAP-HISTORY-097", exact=True)).to_have_count(0)
        assert query_param_value(list_requests[-1], "includeHistory") == "false"

        with page.expect_download(timeout=10000) as current_download:
            page.get_by_role(
                "button", name="导出当前筛选结果", exact=True
            ).click()
        assert query_param_value(export_requests[-1], "includeHistory") == "false"
        current_csv = Path(current_download.value.path()).read_text(encoding="utf-8")
        assert "SAP-HISTORY-097" not in current_csv

        page.goto(
            f"{vite_base_url}/finance/promotion?month=2026-08",
            wait_until="domcontentloaded",
        )
        page.get_by_role(
            "heading", name="推广服务费", exact=True, level=1
        ).wait_for(timeout=10000)
        with page.expect_download(timeout=10000):
            page.get_by_role(
                "button", name="导出当前筛选结果", exact=True
            ).click()
        promotion_history_flag = query_param_value(
            export_requests[-1], "includeHistory"
        )
        assert promotion_history_flag in (None, "false")
    finally:
        context.close()


def test_store_invoice_preserves_422_input_then_reads_back_success(
    browser: Browser,
    vite_base_url: str,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    posted_payloads: list[dict[str, object]] = []
    attempts = 0

    def register_invoice(route) -> None:
        nonlocal attempts
        attempts += 1
        posted_payloads.append(route.request.post_data_json)
        if attempts == 1:
            route.fulfill(
                status=422,
                content_type="application/json",
                body=json.dumps({
                    "detail": {
                        "code": "VALIDATION_FAILED",
                        "message": "发票信息校验失败，请核对后重试",
                        "errors": [{"field": "invoiceNumber", "reason": "发票号码已存在"}],
                        "requestId": "req-invoice-422",
                    }
                }, ensure_ascii=False),
            )
            return
        route.fulfill(
            status=200,
            content_type="application/json",
            body=api_payload({
                "invoiceId": "INV-REGISTERED-001",
                "storeId": "store_001",
                "versionNo": 1,
                "isCurrent": True,
                "supersedesInvoiceId": None,
                "invoiceNumber": "12345678901234567890",
                "invoiceDate": "2026-08-08",
                "invoiceAmountCent": 38000,
                "buyerName": "比亚迪汽车销售有限公司",
                "taxRatePercent": 6,
                "status": "SUBMITTED_PENDING_FACTORY_REVIEW",
                "registeredAt": "2026-08-08T10:00:00+08:00",
                "statementId": "STMT-VISUAL-001",
                "statementMonth": "2026-08",
                "settlementBatchMonth": "2026-07",
                "allocatedAmountCent": 38000,
            }),
        )

    try:
        install_api_routes(page)
        page.route("**/api/v1/promotion-invoices", register_invoice)
        page.goto(
            f"{vite_base_url}/settlement/invoice?storeId=store_001&month=2026-08",
            wait_until="domcontentloaded",
        )
        page.get_by_label("填写人电话").fill("13800000000")
        number = page.get_by_label("20 位数电专票号码")
        invoice_date = page.get_by_label("开票日期")
        number.fill("12345678901234567891")
        invoice_date.fill("2026-08-08")
        page.get_by_role("button", name="校验并登记发票").click()
        page.get_by_text(
            "提交内容未通过校验，请检查后重试。",
            exact=True,
        ).wait_for(timeout=10000)
        assert number.input_value() == "12345678901234567891"
        assert invoice_date.input_value() == "2026-08-08"

        page.get_by_role("button", name="校验并登记发票").click()
        page.get_by_text("发票信息已登记，状态已更新。", exact=True).wait_for(timeout=10000)
        assert page.get_by_label("20 位数电专票号码").input_value() == ""
        assert not {"buyerName", "taxRatePercent", "netAmountCent", "taxAmountCent", "invoiceAmountCent"}.intersection(posted_payloads[-1])
        assert posted_payloads[-1]["allocations"][0]["readVersion"] == 2
    finally:
        context.close()


def test_store_invoice_recovers_terminated_history_and_refreshes_chain_after_replacement(
    browser: Browser,
    vite_base_url: str,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    page.set_default_timeout(60000)
    registered_payloads: list[dict[str, object]] = []
    store_user = {
        "username": "store_001-user",
        "user_id": "store_001-user",
        "display_name": "Store User",
        "role": "store",
        "is_highest_admin": False,
        "status": "active",
        "is_initialized": True,
        "store_ids": ["store_001"],
        "store_scope_mode": "assigned",
        "page_keys": ["A01", "B01", "B02", "D01", "D02", "D03"],
    }
    statement = {
        "statementId": "STMT-VISUAL-001",
        "storeId": "store_001",
        "storeName": "上海浦东体验中心",
        "month": "2026-08",
        "versionNo": 2,
        "isCurrent": True,
        "supersedesStatementId": "STMT-VISUAL-000",
        "status": "CONFIRMED",
        "promotionAmountCent": 38000,
        "managementAmountCent": 9000,
        "promotionConfirmation": {
            "confirmationId": "CONF-VISUAL-001",
            "status": "CONFIRMED",
            "confirmedAmountCent": 38000,
            "confirmedAt": "2026-08-06T10:00:00+08:00",
        },
        "managementConfirmation": None,
        "promotionInvoiceStatus": "REJECTED_REUPLOAD",
        "promotionInvoiceableAmountCent": 38000,
        "promotionCarryforwardBalanceCent": 0,
        "promotionInvoiceGroupId": "promotion-group-visual-001",
        "promotionRequiredStatementIds": ["STMT-VISUAL-001"],
        "promotionPositiveAmountCent": 38000,
        "promotionNegativeAmountCent": 0,
        "managementInvoiceStatus": "PENDING_INVOICE",
    }
    old_header = {
        "invoiceId": "INV-TERMINATED-001",
        "physicalInvoiceId": "PHYSICAL-TERMINATED-001",
        "storeId": "store_001",
        "versionNo": 1,
        "versionKind": "REGISTRATION",
        "isCurrent": False,
        "supersedesInvoiceId": None,
        "replacesInvoiceId": None,
        "invoiceNumber": "12345678901234567890",
        "invoiceDate": "2026-08-08",
        "invoiceAmountCent": 38000,
        "buyerName": "比亚迪汽车销售有限公司",
        "taxRatePercent": 6,
        "status": "REJECTED_REUPLOAD",
        "registeredAt": "2026-08-08T10:00:00+08:00",
    }
    lifecycle_event = {
        "lifecycleEventId": "LIFECYCLE-001",
        "physicalInvoiceId": "PHYSICAL-TERMINATED-001",
        "invoiceId": "INV-TERMINATED-001",
        "invoiceVersion": 1,
        "eventType": "VOIDED",
        "reason": "系统外已作废",
        "readVersion": 1,
        "isCurrent": True,
        "operatorId": "store_001-user",
        "occurredAt": "2026-08-20T10:00:00+08:00",
    }

    def register_replacement(route) -> None:
        registered_payloads.append(route.request.post_data_json)
        route.fulfill(
            status=200,
            content_type="application/json",
            body=api_payload({
                **old_header,
                "invoiceId": "INV-REPLACEMENT-001",
                "physicalInvoiceId": "PHYSICAL-REPLACEMENT-001",
                "isCurrent": True,
                "replacesInvoiceId": "INV-TERMINATED-001",
                "invoiceNumber": "12345678901234567891",
                "invoiceDate": "2026-08-21",
                "status": "SUBMITTED_PENDING_FACTORY_REVIEW",
                "allocations": [{
                    "statementId": "STMT-VISUAL-001",
                    "statementMonth": "2026-08",
                    "settlementBatchMonth": "2026-08",
                    "allocatedAmountCent": 38000,
                }],
            }),
        )

    try:
        install_api_routes(page)
        page.unroute("**/api/v1/auth/me")
        page.unroute("**/api/v1/store-settlements?*")
        page.unroute("**/api/v1/promotion-invoices?*")
        page.route(
            "**/api/v1/auth/me",
            lambda route: route.fulfill(
                status=200, content_type="application/json", body=api_payload(store_user),
            ),
        )
        page.route(
            "**/api/v1/store-settlements?*",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=api_payload({
                    "list": [statement], "total": 1, "page": 1, "pageSize": 50,
                    "promotionInvoiceSummary": {"invoiceAmountCent": 38000, "netAmountCent": 35849, "taxAmountCent": 2151, "taxRatePercent": 6, "requiredStatementIds": ["STMT-VISUAL-001"]},
                    "metricScope": "MONTH",
                    "metrics": {"month": {"promotionAmountCent": 38000, "managementAmountCent": 9000}},
                }),
            ),
        )
        page.route(
            "**/api/v1/promotion-invoices/replacement-candidates?*",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=api_payload({
                    "list": [{
                        "invoice": old_header,
                        "lifecycleEvent": lifecycle_event,
                        "releasedStatementMonths": ["2026-08"],
                    }],
                    "total": 1,
                }),
            ),
        )
        page.route(
            "**/api/v1/promotion-invoices/INV-TERMINATED-001",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=api_payload({
                    **old_header,
                    "versions": [old_header],
                    "allocations": [],
                    "statusEvents": [],
                    "lifecycleEvents": [lifecycle_event],
                    "replacements": [{
                        **old_header,
                        "invoiceId": "INV-REPLACEMENT-001",
                        "physicalInvoiceId": "PHYSICAL-REPLACEMENT-001",
                        "invoiceNumber": "12345678901234567891",
                        "replacesInvoiceId": "INV-TERMINATED-001",
                    }],
                    "replacementChain": [old_header, {
                        **old_header,
                        "invoiceId": "INV-REPLACEMENT-001",
                        "physicalInvoiceId": "PHYSICAL-REPLACEMENT-001",
                        "invoiceNumber": "12345678901234567891",
                        "replacesInvoiceId": "INV-TERMINATED-001",
                    }],
                }),
            ),
        )
        page.route("**/api/v1/promotion-invoices", register_replacement)
        page.goto(
            f"{vite_base_url}/settlement/invoice?storeId=store_001&month=2026-08",
            wait_until="domcontentloaded",
        )
        page.get_by_role("button", name="恢复替换").click()
        page.get_by_text("替换原发票 12345678901234567890", exact=False).wait_for()
        page.reload(wait_until="domcontentloaded")
        page.get_by_text("替换原发票 12345678901234567890", exact=False).wait_for()
        page.get_by_label("填写人电话").fill("13800000000")
        page.get_by_label("20 位数电专票号码").fill("12345678901234567891")
        page.get_by_label("开票日期").fill("2026-08-21")
        page.get_by_role("button", name="校验并登记发票").click()
        page.get_by_text("发票信息已登记，状态已更新。", exact=True).wait_for()
        assert registered_payloads[-1]["replacesInvoiceId"] == "INV-TERMINATED-001"
    finally:
        context.close()


def test_finance_import_clears_stale_preview_after_409(
    browser: Browser,
    vite_base_url: str,
) -> None:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    commit_attempts = 0

    def upload_preview(route) -> None:
        route.fulfill(
            status=200,
            content_type="application/json",
            body=api_payload({
                "batchId": "FIN-PREVIEW-001",
                "importType": "PROMOTION_FACTORY_RESULT",
                "statementMonth": "2026-08",
                "fileName": "promotion-review.csv",
                "scenario": "FIRST_IMPORT_READY",
                "readVersion": 0,
                "currentVersion": 0,
                "contentChanged": True,
                "totalRows": 1,
                "successRows": 1,
                "errorRows": 0,
                "submittedBy": "visual-admin",
                "submittedAt": "2026-08-08T10:00:00+08:00",
                "committedBy": None,
                "committedAt": None,
            }),
        )

    def commit_preview(route) -> None:
        nonlocal commit_attempts
        commit_attempts += 1
        if commit_attempts == 1:
            route.fulfill(
                status=409,
                content_type="application/json",
                body=json.dumps({
                    "detail": {
                        "code": "VERSION_CONFLICT",
                        "message": "预览版本已过期，请刷新后重新预览",
                        "errors": [],
                        "requestId": "req-import-409",
                    }
                }, ensure_ascii=False),
            )
            return
        route.fulfill(
            status=200,
            content_type="application/json",
            body=api_payload({
                "batchId": "FIN-PREVIEW-001",
                "status": "COMMITTED",
                "readVersion": 0,
                "currentVersion": 1,
                "totalRows": 1,
                "successRows": 1,
                "errorRows": 0,
                "committedBy": "visual-admin",
                "committedAt": "2026-08-08T10:01:00+08:00",
            }),
        )

    try:
        install_api_routes(page)
        page.route("**/api/v1/admin/finance-imports", upload_preview)
        page.route("**/api/v1/admin/finance-imports/FIN-PREVIEW-001/rows?*", lambda route: route.fulfill(
            status=200, content_type="application/json", body=api_payload({
                "list": [{"rowNumber": 2, "businessKey": "12345678901234567890", "rowStatus": 1,
                    "preview": {"available": True, "schemaVersion": 1,
                        "capturedAt": "2026-08-08T10:00:00+08:00", "targetType": "PROMOTION_INVOICE",
                        "targetRecordId": "INV-PREVIEW-001", "targetVersion": 1,
                        "before": {"invoiceNumber": "12345678901234567890", "reviewResult": "SUBMITTED_PENDING_FACTORY_REVIEW",
                            "rejectionReason": None, "settlementDate": None, "settlementAmountCent": None},
                        "after": {"invoiceNumber": "12345678901234567890", "reviewResult": "APPROVED_SETTLED",
                            "rejectionReason": None, "settlementDate": "2026-08-08", "settlementAmountCent": 38000},
                        "stateTransition": {"fromState": "SUBMITTED_PENDING_FACTORY_REVIEW", "toState": "APPROVED_SETTLED", "allowed": True},
                        "allowedChanges": ["更新厂家审核及结算结果"], "blockedReasons": []}}],
                "total": 1, "page": 1, "pageSize": 50,
                "previewSummary": {"frozenAvailable": True, "blockedRowCount": 0, "totalRows": 1},
            }),
        ))
        page.route("**/api/v1/admin/finance-imports/FIN-PREVIEW-001/commits", commit_preview)
        page.goto(
            f"{vite_base_url}/finance/promotion?month=2026-08",
            wait_until="domcontentloaded",
        )
        page.get_by_role(
            "button", name="导入推广服务费厂家信息", exact=True
        ).click()
        file_input = page.get_by_label("文件")
        file_input.wait_for(state="visible", timeout=10000)
        file_input.set_input_files({
            "name": "promotion-review.csv",
            "mimeType": "text/csv",
            "buffer": b"invoiceNumber,reviewResult,rejectionReason,settlementDate,settlementAmountCent\n12345678901234567890,APPROVED_SETTLED,,2026-08-08,38000\n",
        })
        upload_button = page.get_by_role("button", name="上传并预览")
        expect(upload_button).to_be_enabled(timeout=10000)
        upload_button.click()
        page.get_by_text("整批校验通过，请核对版本和变更原因后提交。", exact=True).wait_for(timeout=10000)
        page.get_by_role("button", name="确认提交").click()
        page.get_by_text("数据已发生变化，请刷新后重新操作。", exact=True).wait_for(timeout=10000)
        assert page.get_by_text("首次导入，待确认", exact=True).count() == 0
        assert commit_attempts == 1
        expect(page.get_by_role("region", name="逐行字段预览", exact=True)).to_have_count(0)
        expect(upload_button).to_be_disabled()
        page.get_by_label("文件").set_input_files({
            "name": "promotion-review-retry.csv", "mimeType": "text/csv",
            "buffer": b"invoiceNumber,reviewResult,rejectionReason,settlementDate,settlementAmountCent\n12345678901234567890,APPROVED_SETTLED,,2026-08-08,38000\n",
        })
        upload_button.click()
        expect(page.get_by_role("region", name="逐行字段预览", exact=True)).to_contain_text("380.00")
        page.get_by_role("button", name="确认提交").click()
        page.get_by_text("导入已提交，正在重新读取正式数据；厂家结果的导入时间作为审核通过或结算完成时间。", exact=True).wait_for(timeout=10000)
        assert commit_attempts == 2
    finally:
        context.close()
