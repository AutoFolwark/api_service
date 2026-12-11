from starlette.requests import Request

from services.http_cache import query_key_builder


def _request(query: str, locale: str | None = None) -> Request:
    headers = []
    if locale is not None:
        headers.append((b"cookie", f"NEXT_LOCALE={locale}".encode()))
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/public/v1/lot/current",
            "query_string": query.encode(),
            "headers": headers,
        }
    )


def _handler():
    return None


def test_key_ignores_per_request_objects():
    request = _request("site=1&make=Ford")
    first = query_key_builder(
        _handler, "ns", request=request, args=(), kwargs={"api": object()}
    )
    second = query_key_builder(
        _handler, "ns", request=request, args=(), kwargs={"db": object()}
    )

    assert first == second


def test_key_ignores_query_order_but_not_values():
    first = query_key_builder(_handler, "ns", request=_request("site=1&make=Ford"))
    reordered = query_key_builder(_handler, "ns", request=_request("make=Ford&site=1"))
    other = query_key_builder(_handler, "ns", request=_request("make=Ford&site=2"))

    assert first == reordered
    assert first != other


def test_each_locale_gets_its_own_key():
    english = query_key_builder(_handler, "ns", request=_request("site=1", "en"))
    polish = query_key_builder(_handler, "ns", request=_request("site=1", "pl"))
    default = query_key_builder(_handler, "ns", request=_request("site=1"))
    unsupported = query_key_builder(_handler, "ns", request=_request("site=1", "xx"))

    assert english != polish
    assert default == english
    assert unsupported == english


def test_key_keeps_the_namespace():
    key = query_key_builder(_handler, "lot-lookup", request=_request("vin_or_lot=21"))

    assert key.startswith("lot-lookup:")
