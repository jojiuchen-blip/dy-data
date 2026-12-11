from __future__ import annotations

from datetime import datetime, timezone
import json
from urllib.parse import parse_qs, urlsplit

import pytest
import requests

from src.dy_data.douyin_client import DouyinApiError, DouyinCredentials, DouyinOpenApiClient


class FakeResponse:
    def __init__(self, payload: dict, status_code: int = 200):
        self._payload = payload
        self.status_code = status_code
        self.text = str(payload)

    def json(self) -> dict:
        return self._payload


class FakeHttp:
    def __init__(self, responses: list[FakeResponse | Exception]):
        self.responses = responses
        self.calls: list[dict] = []

    def _next_response(self):
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def post(self, url: str, **kwargs):
        self.calls.append({"method": "POST", "url": url, **kwargs})
        return self._next_response()

    def get(self, url: str, **kwargs):
        self.calls.append({"method": "GET", "url": url, **kwargs})
        return self._next_response()


class RecordingGovernor:
    def __init__(self) -> None:
        self.endpoint_keys: list[str] = []

    def acquire(self, endpoint_key: str) -> None:
        self.endpoint_keys.append(endpoint_key)


def client_with(http: FakeHttp) -> DouyinOpenApiClient:
    return DouyinOpenApiClient(
        DouyinCredentials(app_id="app-1", app_secret="secret-1", account_id="acct-1"),
        http=http,
    )


def test_request_governor_acquires_before_each_transport_attempt() -> None:
    http = FakeHttp(
        [
            FakeResponse({"data": {"access_token": "token-1"}}),
            requests.ConnectionError("read timed out"),
            FakeResponse({"data": {"orders": [{"order_id": "o1"}]}}),
        ]
    )
    governor = RecordingGovernor()
    client = DouyinOpenApiClient(
        DouyinCredentials(app_id="app-1", app_secret="secret-1", account_id="acct-1"),
        http=http,
        request_governor=governor,
        retry_sleep_seconds=0,
        sleep=lambda _seconds: None,
    )

    client.query_orders(
        datetime(2026, 1, 1, tzinfo=timezone.utc),
        datetime(2026, 1, 2, tzinfo=timezone.utc),
    )

    assert governor.endpoint_keys == ["oauth_client_token", "orders", "orders"]


def test_client_token_request_uses_client_credentials():
    http = FakeHttp([FakeResponse({"data": {"access_token": "token-1"}})])
    client = client_with(http)

    assert client.get_client_token() == "token-1"


def test_coupon_ledger_query_rejects_authorization_errors_in_extra():
    http = FakeHttp([
        FakeResponse({"data": {"access_token": "token-1"}}),
        FakeResponse({"data": {"error_code": 0, "records": []}, "extra": {"error_code": 2190004}}),
    ])

    with pytest.raises(DouyinApiError, match="2190004"):
        client_with(http).query_coupon_ledgers(["cert-1", "cert-2"])

    assert http.calls[-1]["params"] == {"certificate_ids": "cert-1,cert-2"}
    assert http.calls[0]["json"] == {
        "client_key": "app-1",
        "client_secret": "secret-1",
        "grant_type": "client_credential",
    }


def test_order_query_sends_life_account_header_and_returns_raw_payload():
    http = FakeHttp(
        [
            FakeResponse({"data": {"access_token": "token-1"}}),
            FakeResponse({"data": {"orders": [{"order_id": "o1"}], "search_after": {"CursorValue": ["c1", "1"]}}}),
        ]
    )
    client = client_with(http)

    payload = client.query_orders(
        datetime(2026, 1, 1, tzinfo=timezone.utc),
        datetime(2026, 1, 2, tzinfo=timezone.utc),
        page_size=50,
    )

    assert payload["data"]["orders"] == [{"order_id": "o1"}]
    assert http.calls[1]["headers"]["Rpc-Transit-Life-Account"] == "acct-1"
    assert http.calls[1]["params"]["cursor"] == "0"
    assert "page_num" not in http.calls[1]["params"]


def test_iter_orders_uses_search_after_cursor_value():
    http = FakeHttp(
        [
            FakeResponse({"data": {"access_token": "token-1"}}),
            FakeResponse({"data": {"orders": [{"order_id": "o1"}], "search_after": {"CursorValue": ["c1", "1"]}}}),
            FakeResponse({"data": {"orders": [{"order_id": "o2"}], "search_after": {"CursorValue": ["c2", "2"]}}}),
            FakeResponse({"data": {"orders": []}}),
        ]
    )
    client = client_with(http)

    orders = list(
        client.iter_orders(
            datetime(2026, 1, 1, tzinfo=timezone.utc),
            datetime(2026, 1, 2, tzinfo=timezone.utc),
            page_size=1,
        )
    )

    assert orders == [{"order_id": "o1"}, {"order_id": "o2"}]
    assert http.calls[1]["params"]["cursor"] == "0"
    assert http.calls[2]["params"]["cursor"] == '["c1","1"]'
    assert http.calls[3]["params"]["cursor"] == '["c2","2"]'


def test_refund_query_uses_window_and_cursor_params():
    http = FakeHttp(
        [
            FakeResponse({"data": {"access_token": "token-1"}}),
            FakeResponse({"data": {"refunds": [{"refund_event_id": "r1"}], "has_more": False}}),
        ]
    )
    client = client_with(http)
    payload = client.query_refunds(
        datetime(2026, 8, 1, tzinfo=timezone.utc),
        datetime(2026, 8, 2, tzinfo=timezone.utc),
        cursor="cursor-1",
        page_size=30,
    )
    assert payload["data"]["refunds"] == [{"refund_event_id": "r1"}]
    assert http.calls[1]["params"]["cursor"] == "cursor-1"
    assert http.calls[1]["params"]["page_size"] == 30
    assert http.calls[1]["params"]["refund_done_start_time"] == int(datetime(2026, 8, 1, tzinfo=timezone.utc).timestamp())
    assert http.calls[1]["params"]["refund_done_end_time"] == int(datetime(2026, 8, 2, tzinfo=timezone.utc).timestamp())


def test_iter_refunds_stops_nonadvancing_cursor_with_auditable_error():
    http = FakeHttp(
        [
            FakeResponse({"data": {"access_token": "token-1"}}),
            FakeResponse({"data": {"refunds": [{"refund_event_id": "r1"}], "has_more": True, "next_cursor": "same"}}),
            FakeResponse({"data": {"refunds": [{"refund_event_id": "r2"}], "has_more": True, "next_cursor": "same"}}),
        ]
    )
    client = client_with(http)
    with pytest.raises(DouyinApiError, match="cursor did not advance"):
        list(client.iter_refunds(datetime(2026, 8, 1, tzinfo=timezone.utc), datetime(2026, 8, 2, tzinfo=timezone.utc)))


def test_iter_refunds_reads_after_sale_order_list_and_body_page_info_cursor():
    http = FakeHttp(
        [
            FakeResponse({"data": {"access_token": "token-1"}}),
            FakeResponse({"data": {"after_sale_order_list": [{"refund_event_id": "r1"}], "page_info": {"has_more": True, "cursor": "next-1"}}}),
            FakeResponse({"data": {"after_sale_order_list": [{"refund_event_id": "r2"}], "page_info": {"has_more": False}}}),
        ]
    )
    client = client_with(http)
    rows = list(client.iter_refunds(datetime(2026, 8, 1, tzinfo=timezone.utc), datetime(2026, 8, 2, tzinfo=timezone.utc)))
    assert rows == [{"refund_event_id": "r1"}, {"refund_event_id": "r2"}]
    assert http.calls[2]["params"]["cursor"] == "next-1"


def test_iter_refunds_has_more_true_without_cursor_fails_closed():
    http = FakeHttp(
        [
            FakeResponse({"data": {"access_token": "token-1"}}),
            FakeResponse({"data": {"refunds": [], "has_more": "true"}}),
        ]
    )
    client = client_with(http)
    with pytest.raises(DouyinApiError, match="cursor"):
        list(
            client.iter_refunds(
                datetime(2026, 8, 1, tzinfo=timezone.utc),
                datetime(2026, 8, 2, tzinfo=timezone.utc),
            )
        )


def test_verify_and_shop_poi_queries_return_raw_payloads():
    http = FakeHttp(
        [
            FakeResponse({"data": {"access_token": "token-1"}}),
            FakeResponse({"data": {"verify_records": [{"verify_id": "v1"}]}}),
            FakeResponse({"data": {"pois": [{"poi_id": "p1"}]}}),
        ]
    )
    client = client_with(http)

    verify_payload = client.query_verify_records(
        datetime(2026, 1, 1, tzinfo=timezone.utc),
        datetime(2026, 1, 2, tzinfo=timezone.utc),
        poi_id="p1",
    )
    poi_payload = client.query_shop_pois(relation_type=0)

    assert verify_payload["data"]["verify_records"][0]["verify_id"] == "v1"
    assert poi_payload["data"]["pois"][0]["poi_id"] == "p1"
    assert http.calls[1]["params"]["size"] == 20
    assert http.calls[1]["params"]["cursor"] == "0"
    assert "start_time" in http.calls[1]["params"]
    assert "end_time" in http.calls[1]["params"]
    assert http.calls[1]["params"]["poi_ids"] == "p1"
    assert "verify_start_time" not in http.calls[1]["params"]
    assert "verify_end_time" not in http.calls[1]["params"]
    assert "poi_id" not in http.calls[1]["params"]
    assert "page_size" not in http.calls[1]["params"]


def test_clue_query_sends_expected_url_and_query_params():
    http = FakeHttp(
        [
            FakeResponse({"data": {"access_token": "token-1"}}),
            FakeResponse({"data": {"clue_data": [{"clue_id": "clue-1"}]}}),
        ]
    )
    client = client_with(http)

    payload = client.query_clues(
        datetime(2026, 6, 1, tzinfo=timezone.utc),
        datetime(2026, 6, 2, tzinfo=timezone.utc),
        page=3,
        page_size=80,
    )

    assert payload["data"]["clue_data"] == [{"clue_id": "clue-1"}]
    assert http.calls[1]["url"] == "https://open.douyin.com/goodlife/v1/open_api/crm/clue/query/"
    assert http.calls[1]["headers"]["Rpc-Transit-Life-Account"] == "acct-1"
    assert http.calls[1]["params"] == {
        "account_id": "acct-1",
        "page": 3,
        "page_size": 80,
        "start_time": "2026-06-01 00:00:00",
        "end_time": "2026-06-02 00:00:00",
    }


def test_decrypt_mask_cipher_texts_uses_official_batch_endpoint():
    http = FakeHttp(
        [
            FakeResponse({"data": {"access_token": "token-1"}}),
            FakeResponse(
                {
                    "data": {
                        "decrypt_result_list": [
                            {"cipher_text": "Enc.phone-1", "plain_text": "138****5678"},
                            {"cipher_text": "Enc.phone-2", "plain_text": "139****5678"},
                        ]
                    }
                }
            ),
        ]
    )
    client = client_with(http)

    result = client.decrypt_mask_cipher_texts(["Enc.phone-1", "Enc.phone-2"])

    assert result == {
        "Enc.phone-1": "138****5678",
        "Enc.phone-2": "139****5678",
    }
    assert http.calls[1]["method"] == "POST"
    assert (
        http.calls[1]["url"]
        == "https://open.douyin.com/goodlife/v1/open/common_biz/crypto/decrypt_mask/batch/"
    )
    assert http.calls[1]["headers"]["Rpc-Transit-Life-Account"] == "acct-1"
    assert http.calls[1]["json"] == {
        "account_id": "acct-1",
        "cipher_texts": ["Enc.phone-1", "Enc.phone-2"],
    }


def test_decrypt_cipher_texts_batches_fifty_cipher_values_per_request():
    cipher_texts = [f"Enc.phone-{index}" for index in range(51)]
    first_batch = [
        {"cipher_text": value, "plain_text": f"1380000{index:04d}"}
        for index, value in enumerate(cipher_texts[:50])
    ]
    second_batch = [{"cipher_text": cipher_texts[50], "plain_text": "13900000050"}]
    http = FakeHttp(
        [
            FakeResponse({"data": {"access_token": "token-1"}}),
            FakeResponse({"data": {"decrypt_result_list": first_batch}}),
            FakeResponse({"data": {"decrypt_result_list": second_batch}}),
        ]
    )
    client = client_with(http)

    result = client.decrypt_cipher_texts(cipher_texts)

    assert result[cipher_texts[0]] == "13800000000"
    assert result[cipher_texts[50]] == "13900000050"
    assert [len(call["json"]["cipher_texts"]) for call in http.calls[1:]] == [50, 1]
    assert all(
        call["url"]
        == "https://open.douyin.com/goodlife/v1/open/common_biz/crypto/decrypt/batch/"
        for call in http.calls[1:]
    )


def test_certificate_query_uses_order_id_and_returns_raw_payload():
    http = FakeHttp(
        [
            FakeResponse({"data": {"access_token": "token-1"}}),
            FakeResponse(
                {
                    "data": {
                        "certificates": [
                            {
                                "certificate_id": "coupon-1",
                                "verify_records": [{"verify_id": "verify-1", "poi_id": "poi-1"}],
                            }
                        ]
                    }
                }
            ),
        ]
    )
    client = client_with(http)

    payload = client.query_certificates(order_id="order-1")

    assert payload["data"]["certificates"][0]["certificate_id"] == "coupon-1"
    assert http.calls[1]["params"]["account_id"] == "acct-1"
    assert http.calls[1]["params"]["order_id"] == "order-1"


def test_api_error_sanitizes_secret_values():
    http = FakeHttp([FakeResponse({"error_code": 400, "description": "bad secret-1"}, status_code=400)])
    client = client_with(http)

    with pytest.raises(DouyinApiError) as exc_info:
        client.get_client_token()

    assert "secret-1" not in str(exc_info.value)
    assert "[redacted]" in str(exc_info.value)


def test_api_error_detects_nested_data_error_code():
    http = FakeHttp(
        [
            FakeResponse({"data": {"access_token": "token-1"}}),
            FakeResponse({"data": {"error_code": 2119005, "description": "应用未获商家授权"}}),
        ]
    )
    client = client_with(http)

    with pytest.raises(DouyinApiError) as exc_info:
        client.query_orders(
            datetime(2026, 1, 1, tzinfo=timezone.utc),
            datetime(2026, 1, 2, tzinfo=timezone.utc),
        )

    assert "应用未获商家授权" in str(exc_info.value)


def test_api_error_summary_does_not_include_raw_order_payload():
    http = FakeHttp(
        [
            FakeResponse({"data": {"access_token": "token-1"}}),
            FakeResponse(
                {
                    "data": {
                        "error_code": 5000001,
                        "description": "服务打瞌睡了，请稍后再试",
                        "orders": [{"order_id": "order-sensitive", "contacts": [{"phone": "phone-sensitive"}]}],
                    },
                    "extra": {"logid": "log-1"},
                }
            ),
        ]
    )
    client = DouyinOpenApiClient(
        DouyinCredentials(app_id="app-1", app_secret="secret-1", account_id="acct-1"),
        http=http,
        retry_attempts=1,
    )

    with pytest.raises(DouyinApiError) as exc_info:
        client.query_orders(
            datetime(2026, 1, 1, tzinfo=timezone.utc),
            datetime(2026, 1, 2, tzinfo=timezone.utc),
        )

    message = str(exc_info.value)
    assert "服务打瞌睡了" in message
    assert "order-sensitive" not in message
    assert "phone-sensitive" not in message


def test_get_request_retries_transient_transport_error():
    http = FakeHttp(
        [
            FakeResponse({"data": {"access_token": "token-1"}}),
            requests.ConnectionError("read timed out"),
            FakeResponse({"data": {"orders": [{"order_id": "o1"}], "page": {"total": 1}}}),
        ]
    )
    client = DouyinOpenApiClient(
        DouyinCredentials(app_id="app-1", app_secret="secret-1", account_id="acct-1"),
        http=http,
        retry_sleep_seconds=0,
    )

    payload = client.query_orders(
        datetime(2026, 1, 1, tzinfo=timezone.utc),
        datetime(2026, 1, 2, tzinfo=timezone.utc),
    )

    assert payload["data"]["orders"] == [{"order_id": "o1"}]
    assert [call["method"] for call in http.calls] == ["POST", "GET", "GET"]


def test_get_request_retries_transient_api_error():
    http = FakeHttp(
        [
            FakeResponse({"data": {"access_token": "token-1"}}),
            FakeResponse({"data": {"error_code": 5000001, "description": "服务打瞌睡了，请稍后再试"}}),
            FakeResponse({"data": {"orders": [{"order_id": "o1"}], "search_after": {"CursorValue": ["c1", "1"]}}}),
        ]
    )
    client = DouyinOpenApiClient(
        DouyinCredentials(app_id="app-1", app_secret="secret-1", account_id="acct-1"),
        http=http,
        retry_sleep_seconds=0,
    )

    payload = client.query_orders(
        datetime(2026, 1, 1, tzinfo=timezone.utc),
        datetime(2026, 1, 2, tzinfo=timezone.utc),
    )

    assert payload["data"]["orders"] == [{"order_id": "o1"}]
    assert [call["method"] for call in http.calls] == ["POST", "GET", "GET"]


def test_get_request_retries_system_busy_api_error():
    http = FakeHttp(
        [
            FakeResponse({"data": {"access_token": "token-1"}}),
            FakeResponse({"data": {"error_code": 2100004, "description": "系统繁忙，此时请开发者稍候再试"}}),
            FakeResponse({"data": {"clue_data": [{"clue_id": "c1"}]}}),
        ]
    )
    client = DouyinOpenApiClient(
        DouyinCredentials(app_id="app-1", app_secret="secret-1", account_id="acct-1"),
        http=http,
        retry_sleep_seconds=0,
    )

    payload = client.query_clues(
        datetime(2026, 6, 1, tzinfo=timezone.utc),
        datetime(2026, 6, 2, tzinfo=timezone.utc),
    )

    assert payload["data"]["clue_data"] == [{"clue_id": "c1"}]
    assert [call["method"] for call in http.calls] == ["POST", "GET", "GET"]


def test_get_request_retries_rate_limit_with_longer_backoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    http = FakeHttp(
        [
            FakeResponse({"data": {"access_token": "token-1"}}),
            FakeResponse(
                {
                    "error_code": 2119003,
                    "description": "请求太过频繁，请稍后再试",
                }
            ),
            FakeResponse({"data": {"refunds": [], "has_more": False}}),
        ]
    )
    sleeps: list[float] = []
    monkeypatch.setattr(
        "src.dy_data.douyin_client.time.sleep",
        lambda seconds: sleeps.append(seconds),
    )
    client = DouyinOpenApiClient(
        DouyinCredentials(
            app_id="app-1",
            app_secret="secret-1",
            account_id="acct-1",
        ),
        http=http,
        retry_sleep_seconds=1,
        rate_limit_retry_sleep_seconds=60,
    )

    payload = client.query_refunds(
        datetime(2026, 8, 1, tzinfo=timezone.utc),
        datetime(2026, 8, 2, tzinfo=timezone.utc),
    )

    assert payload["data"]["refunds"] == []
    assert [call["method"] for call in http.calls] == ["POST", "GET", "GET"]
    assert sleeps == [60]


def test_get_request_refreshes_token_when_access_token_expires():
    http = FakeHttp(
        [
            FakeResponse({"data": {"access_token": "token-1"}}),
            FakeResponse({"data": {"error_code": 2190008, "description": "access_token过期,请刷新或重新授权"}}),
            FakeResponse({"data": {"access_token": "token-2"}}),
            FakeResponse({"data": {"clue_data": [{"clue_id": "c1"}]}}),
        ]
    )
    client = DouyinOpenApiClient(
        DouyinCredentials(app_id="app-1", app_secret="secret-1", account_id="acct-1"),
        http=http,
        retry_sleep_seconds=0,
    )

    payload = client.query_clues(
        datetime(2026, 6, 1, tzinfo=timezone.utc),
        datetime(2026, 6, 2, tzinfo=timezone.utc),
    )

    assert payload["data"]["clue_data"] == [{"clue_id": "c1"}]
    assert [call["method"] for call in http.calls] == ["POST", "GET", "POST", "GET"]
    assert http.calls[1]["headers"]["access-token"] == "token-1"
    assert http.calls[3]["headers"]["access-token"] == "token-2"


def test_product_page_transport_uses_injected_url_and_params_without_freezing_external_contract():
    http = FakeHttp(
        [
            FakeResponse({"data": {"access_token": "token-1"}}),
            FakeResponse({"data": {"items": [{"skuId": "sku-1"}], "hasMore": False}}),
        ]
    )
    client = client_with(http)

    payload = client.query_product_page(
        url="https://example.invalid/product-fixture",
        params={"opaque_cursor": "cursor-1", "limit": 50},
    )

    assert payload["data"]["items"] == [{"skuId": "sku-1"}]
    assert http.calls[1]["url"] == "https://example.invalid/product-fixture"
    assert http.calls[1]["params"] == {"opaque_cursor": "cursor-1", "limit": 50}
    assert http.calls[1]["headers"]["Rpc-Transit-Life-Account"] == "acct-1"


def test_product_page_transport_reuses_rate_limit_retry_and_sanitizes_error_payload():
    http = FakeHttp(
        [
            FakeResponse({"data": {"access_token": "token-1"}}),
            FakeResponse(
                {
                    "data": {
                        "error_code": 2100004,
                        "description": "系统繁忙，此时请开发者稍候再试",
                        "items": [{"skuId": "sensitive-sku"}],
                    }
                }
            ),
            FakeResponse({"data": {"items": [], "hasMore": False}}),
        ]
    )
    client = DouyinOpenApiClient(
        DouyinCredentials(app_id="app-1", app_secret="secret-1", account_id="acct-1"),
        http=http,
        retry_sleep_seconds=0,
    )

    payload = client.query_product_page(
        url="https://example.invalid/product-fixture",
        params={"cursor": "cursor-1"},
    )

    assert payload["data"]["items"] == []
    assert [call["method"] for call in http.calls] == ["POST", "GET", "GET"]


def test_query_online_products_uses_official_list_contract():
    http = FakeHttp(
        [
            FakeResponse({"data": {"access_token": "token-1"}}),
            FakeResponse(
                {
                    "data": {
                        "products": [],
                        "has_more": False,
                        "next_cursor": "",
                    }
                }
            ),
        ]
    )
    client = client_with(http)

    payload = client.query_online_products(
        status=3,
        cursor="cursor-1",
        count=50,
        goods_query_type=2,
    )

    assert payload["data"]["products"] == []
    assert http.calls[1]["url"].endswith("/goodlife/v1/goods/product/online/query/")
    assert http.calls[1]["params"] == {
        "account_id": "acct-1",
        "count": 50,
        "goods_query_type": 2,
        "status": 3,
        "cursor": "cursor-1",
    }


def test_query_online_products_omits_first_page_cursor_and_validates_limits():
    http = FakeHttp(
        [
            FakeResponse({"data": {"access_token": "token-1"}}),
            FakeResponse({"data": {"products": [], "has_more": False}}),
        ]
    )
    client = client_with(http)

    client.query_online_products(status=1)

    assert "cursor" not in http.calls[1]["params"]
    with pytest.raises(ValueError, match="status"):
        client.query_online_products(status=4)
    with pytest.raises(ValueError, match="count"):
        client.query_online_products(status=1, count=51)


def test_query_online_products_by_id_batches_at_ten():
    http = FakeHttp(
        [
            FakeResponse({"data": {"access_token": "token-1"}}),
            FakeResponse({"data": {"product_onlines": []}}),
        ]
    )
    client = client_with(http)

    payload = client.query_online_products_by_id(["product-1", "product-2"])

    assert payload["data"]["product_onlines"] == []
    assert http.calls[1]["url"].endswith("/goodlife/v1/goods/product/online/get/")
    assert http.calls[1]["params"] == {
        "account_id": "acct-1",
        "product_ids": '["product-1","product-2"]',
    }
    with pytest.raises(ValueError, match="at most 10"):
        client.query_online_products_by_id([str(index) for index in range(11)])


@pytest.mark.parametrize("transport_retry", [False, True])
def test_product_details_prepares_one_json_array_query_with_auth_and_governor(
    transport_retry: bool,
) -> None:
    class PreparedTransport(requests.adapters.BaseAdapter):
        def __init__(self) -> None:
            self.prepared: list[requests.PreparedRequest] = []
            self.fail_next_detail = transport_retry

        def send(self, request, **kwargs):
            self.prepared.append(request)
            if request.method == "POST":
                payload = {"data": {"access_token": "test-token"}}
            else:
                if self.fail_next_detail:
                    self.fail_next_detail = False
                    raise requests.ConnectionError("transient transport failure")
                payload = {"data": {"product_onlines": []}}
            response = requests.Response()
            response.status_code = 200
            response._content = json.dumps(payload).encode("utf-8")
            response.request = request
            response.url = request.url
            return response

        def close(self) -> None:
            pass

    transport = PreparedTransport()
    governor = RecordingGovernor()
    with requests.Session() as http:
        http.trust_env = False
        http.mount("https://", transport)
        client = DouyinOpenApiClient(
            DouyinCredentials("app-1", "test-secret", "account-1"),
            http=http,
            request_governor=governor,
            sleep=lambda _seconds: None,
        )
        client.query_online_products_by_id([" product-1 ", "product&2", "product-1", ""])
    detail_requests = [request for request in transport.prepared if request.method == "GET"]
    assert len(detail_requests) == (2 if transport_retry else 1)
    for prepared in detail_requests:
        query = parse_qs(urlsplit(prepared.url).query)
        assert query["account_id"] == ["account-1"]
        assert query["product_ids"] == ['["product-1","product&2"]']
        assert json.loads(query["product_ids"][0]) == ["product-1", "product&2"]
        assert prepared.headers["access-token"] == "test-token"
        assert prepared.headers["Rpc-Transit-Life-Account"] == "account-1"
    assert governor.endpoint_keys == ["oauth_client_token"] + ["product_detail"] * len(detail_requests)

def test_modified_order_pagination_keeps_window_and_governor():
    http = FakeHttp([
        FakeResponse({'data': {'access_token': 'token'}}),
        FakeResponse({'data': {'orders': [{'order_id': 'a'}], 'search_after': {'CursorValue': ['next']}}}),
        FakeResponse({'data': {'orders': []}}),
    ])
    governor = RecordingGovernor()
    client = DouyinOpenApiClient(DouyinCredentials('app', 'secret', 'account'), http=http, request_governor=governor)
    start = datetime(2026, 9, 8, tzinfo=timezone.utc)
    end = datetime(2026, 9, 9, tzinfo=timezone.utc)
    assert list(client.iter_order_updates(start, end, page_size=1)) == [{'order_id': 'a'}]
    for call in http.calls[1:]:
        assert call['params']['update_order_start_time'] == int(start.timestamp())
        assert call['params']['update_order_end_time'] == int(end.timestamp())
        assert 'create_order_start_time' not in call['params']
    assert http.calls[-1]['params']['cursor'] == '["next"]'
    assert governor.endpoint_keys == ['oauth_client_token', 'orders', 'orders']


def test_invalid_order_window_type_does_not_send_request():
    http = FakeHttp([])
    client = client_with(http)
    with pytest.raises(ValueError):
        client.query_orders(datetime.now(timezone.utc), datetime.now(timezone.utc), time_field='unknown')
    assert http.calls == []


def test_product_skus_uses_real_requests_transport_auth_json_array_and_retry(monkeypatch):
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from urllib.parse import parse_qs, urlsplit
    import src.dy_data.douyin_client as client_module

    calls = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def reply(self, payload):
            body = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.reply({"data": {"access_token": "synthetic-token"}})
        def do_GET(self):
            calls.append({"query": parse_qs(urlsplit(self.path).query),
                          "token": self.headers.get("access-token"),
                          "account": self.headers.get("Rpc-Transit-Life-Account")})
            if len(calls) == 1:
                self.reply({"data": {"error_code": 2119003, "description": "rate limited"}})
            else:
                self.reply({"data": {"error_code": 0, "skus": [{"sku_id": "sku-a", "status": 1}]}})

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}"
        monkeypatch.setattr(client_module, "TOKEN_URL", base + "/oauth/client_token/")
        monkeypatch.setattr(client_module, "PRODUCT_SKUS_GET_URL", base + "/goodlife/v1/goods/sku/get/")
        governor = RecordingGovernor()
        http = requests.Session(); http.trust_env = False
        try:
            client = DouyinOpenApiClient(DouyinCredentials("synthetic-app", "synthetic-secret", "synthetic-account"),
                http=http, request_governor=governor, retry_attempts=2, sleep=lambda seconds: None)
            assert client.query_product_skus("product-a", ["sku-a"])["data"]["skus"][0]["sku_id"] == "sku-a"
            assert len(calls) == 2
            assert all(call["query"] == {"account_id": ["synthetic-account"], "product_id": ["product-a"], "sku_ids": ['["sku-a"]']} for call in calls)
            assert all(call["token"] == "synthetic-token" and call["account"] == "synthetic-account" for call in calls)
            assert governor.endpoint_keys == ["oauth_client_token", "product_skus", "product_skus"]
        finally:
            http.close(); server.shutdown(); thread.join(timeout=5)


@pytest.mark.parametrize("ids", [[], [""], ["same", "same"], [str(index) for index in range(51)]])
def test_product_skus_invalid_local_batch_never_reaches_transport(ids):
    http = FakeHttp([])
    with pytest.raises(ValueError):
        client_with(http).query_product_skus("product-a", ids)
    assert http.calls == []


def test_product_skus_configured_daily_budget_is_reserved_before_transport():
    from src.dy_data.douyin_rate_limits import DouyinEndpointProfile, EndpointLimit, InMemoryDailyQuotaStore, RequestGovernor, DouyinQuotaExceeded
    store = InMemoryDailyQuotaStore()
    governor = RequestGovernor(DouyinEndpointProfile("synthetic-app", {"product_skus": EndpointLimit(20, 1, daily_quota=1)}),
        app_id="synthetic-app", account_id="synthetic-account", quota_store=store, sleep=lambda seconds: None)
    http = FakeHttp([FakeResponse({"data": {"access_token": "synthetic-token"}}), FakeResponse({"data": {"skus": []}})])
    client = DouyinOpenApiClient(DouyinCredentials("synthetic-app", "synthetic-secret", "synthetic-account"), http=http, request_governor=governor)
    client.query_product_skus("product-a", ["sku-a"])
    with pytest.raises(DouyinQuotaExceeded): client.query_product_skus("product-a", ["sku-a"])
    assert len(http.calls) == 2
