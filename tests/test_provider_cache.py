import asyncio
import os
import sys
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel, ValidationError
from rfc9457 import BadRequestProblem, NotFoundProblem
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from auction_api.api import AuctionApiClient, Endpoint
from auction_api.types.lot import BasicHistoryLot, BasicLot, CatalogLot, SaleHistoryItem
from auction_api.types.search import BasicManyHistoryLot
from auction_api.utils import get_lot_vin_or_lot_id
from database.db.session import get_async_db
from database.models.saved_lots import SavedLots
from dependencies.auction_api_service import get_auction_api_service
from main import app
from request_schemas.lot import LotByIDIn, LotByVINIn, StatisticsData, StatItem
from routers.v1.similar_archived_sales import prices_from_statistics
from schemas.vin_or_lot import VinOrLotIn
from services.http_cache import query_key_builder
from services.provider_cache import (
    TTL_CURRENT_LOT,
    TTL_SALE_HISTORY_UNSOLD,
    cache_key,
    cached_provider_call,
    catalog_lot_ttl,
    sale_history_ttl,
)
from services.redis_client import set_redis


class FakeRedis:
    def __init__(self):
        self.store: dict[str, bytes] = {}

    async def get(self, key):
        return self.store.get(key)

    async def set(self, key, value, ex=None, nx=False):
        if nx and key in self.store:
            return False
        if isinstance(value, str):
            value = value.encode()
        self.store[key] = value
        return True

    async def delete(self, key):
        self.store.pop(key, None)
        return 1

    async def aclose(self):
        return None


class _Request:
    def __init__(self, path, query):
        self.url = type("URL", (), {"path": path})()
        self.query_params = type("Query", (), {"multi_items": lambda self: query})()


class _LookupApi:
    def __init__(self, current_found: bool):
        self.current_found = current_found
        self.calls: list[str] = []
        self.GET_LOT_BY_ID_FOR_WEB = AuctionApiClient.GET_LOT_BY_ID_FOR_WEB
        self.GET_LOT_BY_VIN_FOR_CURRENT = AuctionApiClient.GET_LOT_BY_VIN_FOR_CURRENT
        self.GET_LOT_BY_VIN_FOR_ALL_TIME = AuctionApiClient.GET_LOT_BY_VIN_FOR_ALL_TIME

    async def request_with_schema(self, schema, data, **kwargs):
        self.calls.append(schema.endpoint.value)
        if schema.endpoint == Endpoint.LOT_BY_ID_WEB:
            return CatalogLot(
                lot_id=data.lot_id,
                site=1,
                make="Ford",
                sale_histories_count=1,
            )
        if schema.endpoint == Endpoint.LOT_BY_VIN_CURRENT and not self.current_found:
            raise NotFoundProblem("Lot not found")
        if schema.endpoint == Endpoint.LOT_BY_VIN_CURRENT:
            return BasicLot(lot_id=None, site=1, make="Ford")
        return BasicHistoryLot(
            lot_id=getattr(data, "lot_id", None), site=1, make="Ford"
        )


@pytest.fixture
def fake_redis(monkeypatch):
    fake = FakeRedis()

    async def init():
        set_redis(fake)
        return fake

    monkeypatch.setattr("services.redis_client.init_redis", init)
    set_redis(fake)
    yield fake
    set_redis(None)


def _history(lot_id=9, price=50):
    return BasicHistoryLot(
        lot_id=lot_id,
        site=1,
        purchase_price=price,
        sale_status="Sold",
        sale_date=datetime(2024, 1, 1, tzinfo=timezone.utc),
        sale_history=[
            SaleHistoryItem(
                lot_id=lot_id,
                site=1,
                vin="1HGCM82633A004352",
                sale_status="Sold",
                purchase_price=price,
            )
        ],
    )


def test_query_key_ignores_request_objects():
    request = _Request("/public/v1/lot/current", [("site", "1"), ("make", "Ford")])
    first = query_key_builder(
        get_async_db, "ns", request=request, args=(), kwargs={"api": object()}
    )
    second = query_key_builder(
        get_async_db, "ns", request=request, args=(), kwargs={"db": object()}
    )
    other = query_key_builder(
        get_async_db,
        "ns",
        request=_Request("/public/v1/lot/current", [("make", "Ford"), ("site", "2")]),
        args=(),
        kwargs={},
    )

    assert first == second
    assert first != other


def test_query_key_includes_resolved_locale_only():
    request = _Request("/public/v1/lot/current", [("site", "1")])
    english = query_key_builder(
        get_async_db,
        "ns",
        request=request,
        args=(),
        kwargs={"locale": "en", "api": object()},
    )
    polish = query_key_builder(
        get_async_db,
        "ns",
        request=request,
        args=(),
        kwargs={"locale": "pl", "db": object()},
    )
    same_english = query_key_builder(
        get_async_db,
        "ns",
        request=request,
        args=(),
        kwargs={"locale": "en", "db": object()},
    )

    assert english == same_english
    assert english != polish


class _WidePayload(BaseModel):
    note: str


def test_provider_cache_key_is_a_fixed_hash():
    endpoint = "cars/vin"
    first = cache_key(endpoint, _WidePayload(note="1HGCM82633A004352"))
    second = cache_key(endpoint, _WidePayload(note="1HGCM82633A004352"))
    other = cache_key(endpoint, _WidePayload(note="1HGCM82633A004353"))
    huge = cache_key(endpoint, _WidePayload(note="A" * 10_000))

    prefix = f"prov:{endpoint}:"
    digest = first.removeprefix(prefix)
    assert first == second
    assert first != other
    assert len(first) == len(huge)
    assert first.startswith(prefix)
    assert len(digest) == 64
    assert all(char in "0123456789abcdef" for char in digest)


def test_identifiers_reject_overlong_values():
    with pytest.raises(ValidationError) as vin_or_lot:
        VinOrLotIn(vin_or_lot="A" * 65)
    with pytest.raises(ValidationError) as vin:
        LotByVINIn(vin="B" * 65, site="1")

    assert any(err["type"] == "string_too_long" for err in vin_or_lot.value.errors())
    assert any(err["type"] == "string_too_long" for err in vin.value.errors())
    assert VinOrLotIn(vin_or_lot="A" * 64).vin_or_lot == "A" * 64
    assert LotByVINIn(vin="1" * 64, site="1").vin == "1" * 64


def test_overlong_lot_id_is_rejected_before_provider(fake_redis):
    api = _LookupApi(current_found=True)

    async def run():
        await get_lot_vin_or_lot_id(api, "1", "1" * 65)

    with pytest.raises(BadRequestProblem):
        asyncio.run(run())
    assert api.calls == []


def test_identical_provider_calls_are_cached(fake_redis):
    calls = 0

    class Api:
        async def request_with_schema(self, schema, data, **kwargs):
            nonlocal calls
            calls += 1
            return _history()

    data = LotByIDIn(lot_id=9, site="1")

    async def run():
        first = await cached_provider_call(
            Api(),
            AuctionApiClient.GET_LOT_HISTORY_BY_ID,
            data,
            ttl=sale_history_ttl,
        )
        second = await cached_provider_call(
            Api(),
            AuctionApiClient.GET_LOT_HISTORY_BY_ID,
            data,
            ttl=sale_history_ttl,
        )
        return first, second

    first, second = asyncio.run(run())
    assert calls == 1
    assert first.purchase_price == second.purchase_price == 50


def test_not_found_is_cached(fake_redis):
    calls = 0

    class Api:
        async def request_with_schema(self, schema, data, **kwargs):
            nonlocal calls
            calls += 1
            raise NotFoundProblem("Lot not found")

    data = LotByIDIn(lot_id=9, site="1")

    async def run():
        with pytest.raises(NotFoundProblem):
            await cached_provider_call(
                Api(),
                AuctionApiClient.GET_LOT_HISTORY_BY_ID,
                data,
                ttl=sale_history_ttl,
            )
        with pytest.raises(NotFoundProblem):
            await cached_provider_call(
                Api(),
                AuctionApiClient.GET_LOT_HISTORY_BY_ID,
                data,
                ttl=sale_history_ttl,
            )

    asyncio.run(run())
    assert calls == 1


def test_concurrent_callers_share_one_provider_request(fake_redis):
    calls = 0
    started = asyncio.Event()
    release = asyncio.Event()

    class Api:
        async def request_with_schema(self, schema, data, **kwargs):
            nonlocal calls
            calls += 1
            started.set()
            await release.wait()
            return _history()

    data = LotByIDIn(lot_id=9, site="1")

    async def run():
        first = asyncio.create_task(
            cached_provider_call(
                Api(),
                AuctionApiClient.GET_LOT_HISTORY_BY_ID,
                data,
                ttl=sale_history_ttl,
            )
        )
        await started.wait()
        second = asyncio.create_task(
            cached_provider_call(
                Api(),
                AuctionApiClient.GET_LOT_HISTORY_BY_ID,
                data,
                ttl=sale_history_ttl,
            )
        )
        await asyncio.sleep(0.05)
        release.set()
        return await first, await second

    first, second = asyncio.run(run())
    assert calls == 1
    assert second.purchase_price == first.purchase_price


def test_lot_id_lookup_uses_catalog_once(fake_redis):
    api = _LookupApi(current_found=True)

    async def run():
        return await get_lot_vin_or_lot_id(api, "1", "42")

    lot = asyncio.run(run())
    assert lot.make == "Ford"
    assert lot.sale_histories_count == 1
    assert api.calls == ["cars/lot-id/web"]


def test_catalog_lot_ttl_is_short_only_for_active_lots():
    active = CatalogLot(lot_id=1, form_get_type="active", sale_histories_count=2)
    past = CatalogLot(lot_id=1, form_get_type="history", sale_histories_count=2)
    assert catalog_lot_ttl(active) == TTL_CURRENT_LOT
    assert catalog_lot_ttl(past) == TTL_SALE_HISTORY_UNSOLD


def test_catalog_lot_ttl_is_short_when_date_and_form_are_omitted():
    omitted = CatalogLot(lot_id=1, sale_histories_count=0)
    past = CatalogLot(
        lot_id=1,
        auction_date=datetime(2020, 1, 1, tzinfo=timezone.utc),
        sale_histories_count=0,
    )
    explicit_history = CatalogLot(
        lot_id=1, form_get_type="history", sale_histories_count=0
    )
    assert catalog_lot_ttl(omitted) == TTL_CURRENT_LOT
    assert catalog_lot_ttl(past) == TTL_SALE_HISTORY_UNSOLD
    assert catalog_lot_ttl(explicit_history) == TTL_SALE_HISTORY_UNSOLD


def test_empty_catalog_list_is_not_found():
    with pytest.raises(NotFoundProblem):
        AuctionApiClient().process_response([], AuctionApiClient.GET_LOT_BY_ID_FOR_WEB)


def test_empty_catalog_list_is_cached_as_not_found(fake_redis):
    calls = 0

    class Api:
        async def request_with_schema(self, schema, data, **kwargs):
            nonlocal calls
            calls += 1
            return AuctionApiClient().process_response([], schema)

    data = LotByIDIn(lot_id=9, site="1")

    async def run():
        with pytest.raises(NotFoundProblem):
            await cached_provider_call(
                Api(),
                AuctionApiClient.GET_LOT_BY_ID_FOR_WEB,
                data,
                ttl=catalog_lot_ttl,
            )
        with pytest.raises(NotFoundProblem):
            await cached_provider_call(
                Api(),
                AuctionApiClient.GET_LOT_BY_ID_FOR_WEB,
                data,
                ttl=catalog_lot_ttl,
            )

    asyncio.run(run())
    assert calls == 1


def test_vin_hit_does_not_call_all_time(fake_redis):
    api = _LookupApi(current_found=True)

    async def run():
        return await get_lot_vin_or_lot_id(api, "1", "1HGCM82633A004352")

    lot = asyncio.run(run())
    assert lot.make == "Ford"
    assert api.calls == ["cars/vin"]


def test_grpc_catalog_lot_drops_sale_histories_count():
    gen = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "rpc_server", "gen", "python")
    )
    sys.path.insert(0, gen)
    from rpc_server.lot_rpc import LotRpc

    lot = CatalogLot(
        lot_id=9,
        site=1,
        make="Ford",
        vin="1HGCM82633A004352",
        form_get_type="active",
        sale_histories_count=2,
    )
    proto = object.__new__(LotRpc)._convert_to_lot_proto(lot)
    assert proto.lot_id == 9
    assert proto.make == "Ford"
    assert proto.vin == "1HGCM82633A004352"
    assert proto.form_get_type == "active"
    assert "sale_histories_count" not in {
        field.name for field in proto.DESCRIPTOR.fields
    }


def test_bad_image_url_fails_on_current_and_catalog_schemas():
    body = {"lot_id": 9, "site": 1, "link": "not-a-url"}
    api = AuctionApiClient()
    with pytest.raises(BadRequestProblem):
        api.process_response(body, AuctionApiClient.GET_LOT_BY_ID_FOR_CURRENT)
    with pytest.raises(BadRequestProblem):
        api.process_response([body], AuctionApiClient.GET_LOT_BY_ID_FOR_WEB)


def test_archive_lookup_runs_only_after_current_miss(fake_redis):
    api = _LookupApi(current_found=False)

    async def run():
        return await get_lot_vin_or_lot_id(api, "1", "1HGCM82633A004352")

    lot = asyncio.run(run())
    assert lot.make == "Ford"
    assert api.calls == ["cars/vin", "cars/vin/all"]


def test_vin_all_keeps_each_lots_form_and_sale_history():
    lots = AuctionApiClient().process_response(
        [
            {
                "lot_id": 1,
                "form_get_type": "history",
                "sale_history": [{"lot_id": 1, "site": 1, "base_site": "copart"}],
            },
            {
                "lot_id": 2,
                "form_get_type": "active",
                "auction_date": "2026-11-23T15:00:00.000Z",
                "sale_history": [{"lot_id": 2, "site": 1, "base_site": "copart"}],
            },
        ],
        AuctionApiClient.GET_LOT_BY_VIN_FOR_ALL_TIME,
    )
    assert [lot.form_get_type for lot in lots] == ["history", "active"]
    assert all(lot.sale_history for lot in lots)


def test_sale_history_body_is_the_data_lot():
    lot = AuctionApiClient().process_response(
        {
            "status": True,
            "data": {
                "lot_id": 9,
                "sale_status": "sold",
                "purchase_price": 1400,
                "sale_history": [{"lot_id": 9, "site": 1, "base_site": "copart"}],
            },
        },
        AuctionApiClient.GET_LOT_HISTORY_BY_ID,
    )
    assert lot.lot_id == 9
    assert lot.purchase_price == 1400
    assert lot.sale_history[0].base_site == "copart"


def test_catalog_body_is_one_lot_with_sale_histories_count():
    lot = AuctionApiClient().process_response(
        [{"lot_id": 9, "make": "Ford", "site": 1, "sale_histories_count": 2}],
        AuctionApiClient.GET_LOT_BY_ID_FOR_WEB,
    )
    assert lot.lot_id == 9
    assert lot.make == "Ford"
    assert lot.sale_histories_count == 2


def test_statistic_total_is_the_average():
    prices = prices_from_statistics(
        StatisticsData.model_validate(
            {"1": {"total": 2779, "min": 60, "max": 15700, "count": 728}}
        )
    )
    assert prices.min_price == 60
    assert prices.avg_price == 2779
    assert prices.max_price == 15700
    assert prices.processed_lots == 728


def test_statistic_total_is_not_divided_by_count():
    prices = prices_from_statistics(
        StatisticsData.model_validate(
            {"1": StatItem(total=10000, min=500, max=2000, count=10)}
        )
    )
    assert prices.avg_price == 10000
    assert prices.processed_lots == 10


def test_new_catalog_and_sale_count_endpoints_are_declared():
    assert (
        AuctionApiClient.GET_LOT_BY_VIN_FOR_CURRENT.endpoint
        == Endpoint.LOT_BY_VIN_CURRENT
    )
    assert AuctionApiClient.GET_LOT_BY_ID_FOR_WEB.endpoint.value == "cars/lot-id/web"
    assert AuctionApiClient.GET_SALE_HISTORY_INFO.method == "POST"
    assert (
        AuctionApiClient.GET_SALE_HISTORY_INFO.endpoint.value == "sale-histories/info"
    )


@pytest.fixture
def client(fake_redis):
    engine = create_async_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    async def prepare():
        async with engine.begin() as connection:
            await connection.run_sync(SavedLots.__table__.create)

    asyncio.run(prepare())
    maker = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    calls: list[str] = []

    async def override_db():
        async with maker() as session:
            yield session

    class Stub(AuctionApiClient):
        async def request_with_schema(self, schema, data, **kwargs):
            calls.append(schema.endpoint.value)
            if schema.endpoint == Endpoint.AVERAGE_PRICE:
                return StatisticsData.model_validate(
                    {"all": {"total": 1000, "min": 500, "max": 2000, "count": 4}}
                )
            if schema.is_pagination:
                return BasicManyHistoryLot(
                    size=10,
                    page=1,
                    pages=1,
                    count=1,
                    data=[_history(price=80)],
                )
            if schema.endpoint == Endpoint.LOT_BY_ID_WEB:
                return CatalogLot(
                    lot_id=getattr(data, "lot_id", 9),
                    site=1,
                    make="Ford",
                    sale_histories_count=0,
                )
            return _history(lot_id=getattr(data, "lot_id", 9))

    app.dependency_overrides[get_async_db] = override_db
    app.dependency_overrides[get_auction_api_service] = lambda: Stub()
    with TestClient(app) as test_client:
        yield test_client, calls, maker
    app.dependency_overrides.pop(get_async_db, None)
    app.dependency_overrides.pop(get_auction_api_service, None)
    asyncio.run(engine.dispose())


def test_sales_history_uses_saved_lot_after_one_fetch(client):
    test_client, calls, maker = client

    async def seed():
        async with maker() as session:
            session.add(
                SavedLots(
                    lot_id="9",
                    site=1,
                    is_deleted=True,
                    make="Ford",
                    model="F150",
                    vin="1HGCM82633A004352",
                )
            )
            await session.commit()

    asyncio.run(seed())
    first = test_client.get(
        "/public/v1/lot/sales-history", params={"lot_id": 9, "site": 1}
    )
    second = test_client.get(
        "/public/v1/lot/history/lot-id", params={"lot_id": 9, "site": 1}
    )

    assert first.status_code == 200
    assert second.status_code == 200
    assert calls == ["sale-histories/lot-id"]
    assert first.json()[0]["final_bid"] == 50
    assert second.json()["purchase_price"] == 50


def test_saved_sold_lot_skips_the_provider(client):
    test_client, calls, maker = client

    async def seed():
        async with maker() as session:
            session.add(
                SavedLots(
                    lot_id="42",
                    site=1,
                    is_deleted=True,
                    make="Mazda",
                    model="6",
                    vin="JM1BM1V70E1100001",
                    sale_history_fetched_at=datetime(2024, 1, 1, tzinfo=timezone.utc),
                    purchase_price=900,
                )
            )
            await session.commit()

    asyncio.run(seed())
    response = test_client.get(
        "/public/v1/lot/current/vin-or-lot-id",
        params={"vin_or_lot": "42", "site": 1},
    )

    assert response.status_code == 200
    assert response.json()["make"] == "Mazda"
    assert calls == []


def test_similar_prices_call_statistic_not_history_list(client):
    test_client, calls, _maker = client
    params = {"site": 1, "make": "Ford", "model": "F150", "year": 2018}
    prices = test_client.get("/public/v1/lot/similar-sales/prices", params=params)

    assert prices.status_code == 200
    assert prices.json()["avg_price"] == 1000
    assert prices.json()["min_price"] == 500
    assert calls == ["history-cars/statistic"]
