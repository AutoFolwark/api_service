import asyncio
from datetime import datetime, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastapi_problem.handler import add_exception_handler, new_exception_handler
from rfc9457 import NotFoundProblem

from auction_api.api import AuctionApiClient, Endpoint
from auction_api.types.lot import (
    BasicHistoryLot,
    BasicLot,
    FormGetType,
    SaleHistoryItem,
)
from auction_api.types.search import BasicManyHistoryLot
from database.db.session import get_async_db
from dependencies.auction_api_service import get_auction_api_service
from request_schemas.lot import LotByIDIn, StatisticsData
from routers.v1.history_lots import history_cars_router
from routers.v1.sales_history import sales_history_router
from routers.v1.similar_archived_sales import similar_sales_router
from services.provider_cache import (
    TTL_CURRENT_LOT,
    TTL_SALE_HISTORY_SOLD,
    TTL_SALE_HISTORY_UNSOLD,
    cached_provider_call,
    catalog_lot_ttl,
    sale_history_ttl,
)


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


def test_only_a_sold_status_gets_the_sold_ttl():
    sold_at = datetime(2024, 1, 1, tzinfo=timezone.utc)
    not_sold = BasicHistoryLot(
        lot_id=1,
        site=1,
        sale_status="Not sold",
        sale_date=sold_at,
        purchase_price=5000,
        sale_history=[
            SaleHistoryItem(
                lot_id=1, site=1, sale_status="Not sold", purchase_price=5000
            )
        ],
    )
    from_attempts = BasicHistoryLot(
        lot_id=2,
        site=1,
        sale_history=[
            SaleHistoryItem(lot_id=2, site=1, sale_status="Sold", purchase_price=7000),
            SaleHistoryItem(
                lot_id=2, site=1, sale_status="Not sold", purchase_price=4000
            ),
        ],
    )

    assert sale_history_ttl(_history()) == TTL_SALE_HISTORY_SOLD
    assert sale_history_ttl(not_sold) == TTL_SALE_HISTORY_UNSOLD
    assert sale_history_ttl(from_attempts) == TTL_SALE_HISTORY_SOLD
    assert sale_history_ttl([not_sold, _history()]) == TTL_SALE_HISTORY_SOLD
    assert (
        sale_history_ttl(BasicHistoryLot(lot_id=4, site=1)) == TTL_SALE_HISTORY_UNSOLD
    )


def test_identical_provider_calls_are_cached(fake_redis):
    calls = 0

    class Api:
        async def request_with_schema(self, schema, data):
            nonlocal calls
            calls += 1
            return _history()

    data = LotByIDIn(lot_id=9, site="1")

    async def run():
        first = await cached_provider_call(
            Api(), AuctionApiClient.GET_LOT_HISTORY_BY_ID, data, ttl=sale_history_ttl
        )
        second = await cached_provider_call(
            Api(), AuctionApiClient.GET_LOT_HISTORY_BY_ID, data, ttl=sale_history_ttl
        )
        return first, second

    first, second = asyncio.run(run())
    assert calls == 1
    assert first.purchase_price == second.purchase_price == 50


def test_not_found_is_cached(fake_redis):
    calls = 0

    class Api:
        async def request_with_schema(self, schema, data):
            nonlocal calls
            calls += 1
            raise NotFoundProblem("Lot not found")

    data = LotByIDIn(lot_id=9, site="1")

    async def run():
        for _ in range(2):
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

    async def run():
        started = asyncio.Event()
        release = asyncio.Event()

        class Api:
            async def request_with_schema(self, schema, data):
                nonlocal calls
                calls += 1
                started.set()
                await release.wait()
                return _history()

        data = LotByIDIn(lot_id=9, site="1")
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


def test_without_redis_every_call_reaches_the_provider():
    calls = 0

    class Api:
        async def request_with_schema(self, schema, data):
            nonlocal calls
            calls += 1
            return _history()

    data = LotByIDIn(lot_id=9, site="1")

    async def run():
        for _ in range(2):
            await cached_provider_call(
                Api(),
                AuctionApiClient.GET_LOT_HISTORY_BY_ID,
                data,
                ttl=sale_history_ttl,
            )

    asyncio.run(run())
    assert calls == 2


def test_cached_web_lot_stays_an_active_lot(fake_redis):
    calls = 0

    class Api:
        async def request_with_schema(self, schema, data):
            nonlocal calls
            calls += 1
            return AuctionApiClient().process_response(
                {
                    "lot_id": 9,
                    "site": 1,
                    "vin": "LIVE",
                    "form_get_type": "active",
                    "sale_count": 2,
                },
                schema,
            )

    data = LotByIDIn(lot_id=9, site="1")

    async def run():
        first = await cached_provider_call(
            Api(), AuctionApiClient.GET_LOT_BY_ID_FOR_WEB, data, ttl=catalog_lot_ttl
        )
        second = await cached_provider_call(
            Api(), AuctionApiClient.GET_LOT_BY_ID_FOR_WEB, data, ttl=catalog_lot_ttl
        )
        return first, second

    first, second = asyncio.run(run())
    assert calls == 1
    assert type(first) is BasicLot
    assert type(second) is BasicLot
    assert second.form_get_type is FormGetType.ACTIVE
    assert second.form_get_type_explicit is True
    assert second.sale_count == 2


def test_cached_web_lot_keeps_an_implicit_form_get_type(fake_redis):
    class Api:
        async def request_with_schema(self, schema, data):
            return AuctionApiClient().process_response(
                {"lot_id": 9, "site": 1, "vin": "PLAIN"},
                schema,
            )

    data = LotByIDIn(lot_id=9, site="1")

    async def run():
        await cached_provider_call(
            Api(), AuctionApiClient.GET_LOT_BY_ID_FOR_WEB, data, ttl=catalog_lot_ttl
        )
        return await cached_provider_call(
            Api(), AuctionApiClient.GET_LOT_BY_ID_FOR_WEB, data, ttl=catalog_lot_ttl
        )

    lot = asyncio.run(run())
    assert lot.form_get_type_explicit is False
    assert catalog_lot_ttl(lot) == TTL_CURRENT_LOT


def test_current_lot_json_leaves_out_a_missing_sale_count():
    assert "sale_count" not in BasicLot(lot_id=1, site=1).model_dump()
    assert "sale_count" in BasicHistoryLot(lot_id=1, site=1).model_dump()


@pytest.fixture
def client(fake_redis, monkeypatch):
    calls: list[str] = []
    seen_sizes: list[int | None] = []

    class Stub(AuctionApiClient):
        async def request_with_schema(self, schema, data):
            calls.append(schema.endpoint.value)
            if schema.endpoint == Endpoint.AVERAGE_PRICE:
                return StatisticsData.model_validate(
                    {"all": {"total": 80, "min": 70, "max": 90, "count": 4}}
                )
            if schema.is_pagination:
                seen_sizes.append(data.size)
                return BasicManyHistoryLot(
                    size=10,
                    page=1,
                    pages=1,
                    count=1,
                    data=[_history(price=80)],
                )
            return _history(lot_id=getattr(data, "lot_id", 9))

    async def no_db():
        yield None

    async def passthrough(data, db):
        return data

    app = FastAPI()
    add_exception_handler(app, new_exception_handler())
    app.include_router(history_cars_router, prefix="/lot/history")
    app.include_router(sales_history_router, prefix="/lot/sales-history")
    app.include_router(similar_sales_router, prefix="/lot/similar-sales")
    app.dependency_overrides[get_async_db] = no_db
    app.dependency_overrides[get_auction_api_service] = lambda: Stub()
    monkeypatch.setattr("routers.v1.history_lots.transform_slugs", passthrough)
    return TestClient(app), calls, seen_sizes


def test_sales_history_and_history_lot_share_one_call(client):
    test_client, calls, _sizes = client
    by_id = test_client.get("/lot/history/lot-id", params={"lot_id": 9, "site": 1})
    sales = test_client.get("/lot/sales-history", params={"lot_id": 9, "site": 1})

    assert by_id.status_code == 200
    assert sales.status_code == 200
    assert calls == ["sale-histories/lot-id"]
    assert sales.json()[0]["final_bid"] == 50


def test_similar_sales_prices_use_statistic(client):
    test_client, calls, _sizes = client
    params = {"site": 1, "make": "Ford", "model": "F150", "year": 2018}
    listing = test_client.get("/lot/similar-sales", params=params)
    prices = test_client.get("/lot/similar-sales/prices", params=params)

    assert listing.status_code == 200
    assert prices.status_code == 200
    assert prices.json() == {
        "min_price": 70,
        "avg_price": 80.0,
        "max_price": 90,
        "processed_lots": 4,
    }
    assert calls == ["history-cars", "history-cars/statistic"]


def test_similar_prices_without_model_skip_the_provider(client):
    test_client, calls, _sizes = client
    prices = test_client.get(
        "/lot/similar-sales/prices", params={"site": 1, "make": "Ford"}
    )

    assert prices.status_code == 200
    assert prices.json()["processed_lots"] == 0
    assert calls == []


def test_history_listing_clamps_size_to_25(client):
    test_client, calls, sizes = client
    response = test_client.get("/lot/history", params={"site": 1, "size": 30})

    assert response.status_code == 200
    assert sizes == [25]
    assert calls == ["history-cars"]
