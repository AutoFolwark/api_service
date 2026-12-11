import asyncio
import os
import sys
from datetime import datetime, timezone

import grpc
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastapi_cache import FastAPICache
from fastapi_cache.backends.inmemory import InMemoryBackend
from fastapi_problem.handler import add_exception_handler, new_exception_handler
from rfc9457 import BadRequestProblem, NotFoundProblem
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

sys.path.insert(
    0, os.path.join(os.path.dirname(__file__), "..", "rpc_server", "gen", "python")
)

from auction_api.api import AuctionApiClient
from auction_api.types.lot import BasicHistoryLot, BasicLot
from auction_api.types.search import CurrentSearchParams
from auction_api.utils import get_lot_vin_or_lot_id
from basic_api.base_client import ProviderUnavailableProblem, provider_params
from database.db.session import get_async_db
from database.models.saved_lots import SavedLots
from dependencies.auction_api_service import get_auction_api_service
from request_schemas.lot import LotByIDIn
from routers.v1.lots import cars_router
from rpc_server.gen.python.auction.v1 import lot_pb2
from rpc_server.lot_rpc import LotRpc
from services.saved_lots_read import find_saved_lots_by_vin, find_saved_vin_or_lot


class _Context:
    def __init__(self):
        self.code = None
        self.details = None

    def set_code(self, code):
        self.code = code

    def set_details(self, details):
        self.details = details


class RecordingApi:
    def __init__(self, handler):
        self.calls: list[tuple[str, dict]] = []
        self.handler = handler
        self.GET_LOT_BY_ID_FOR_WEB = AuctionApiClient.GET_LOT_BY_ID_FOR_WEB
        self.GET_LOT_BY_VIN_FOR_CURRENT = AuctionApiClient.GET_LOT_BY_VIN_FOR_CURRENT
        self.GET_LOT_BY_VIN_FOR_ALL_TIME = AuctionApiClient.GET_LOT_BY_VIN_FOR_ALL_TIME

    async def request_with_schema(self, schema, data):
        self.calls.append((schema.endpoint.value, data.model_dump(exclude_none=True)))
        return await self.handler(schema, data)


def _endpoints(api: RecordingApi) -> list[str]:
    return [endpoint for endpoint, _payload in api.calls]


def test_lot_id_calls_web_only(fake_redis):
    async def handler(schema, data):
        return AuctionApiClient().process_response(
            {"lot_id": data.lot_id, "site": 1, "vin": "WEB"},
            schema,
        )

    api = RecordingApi(handler)

    lot = asyncio.run(get_lot_vin_or_lot_id(api, "1", "21"))

    assert lot.lot_id == 21
    assert _endpoints(api) == ["cars/lot-id/web"]


def test_web_response_wrapped_in_data_is_unwrapped_with_sale_count():
    lot = AuctionApiClient().process_response(
        {
            "data": {"lot_id": 21, "site": 1, "vin": "WEB", "form_get_type": "active"},
            "sale_histories_count": 4,
        },
        AuctionApiClient.GET_LOT_BY_ID_FOR_WEB,
    )

    assert type(lot) is BasicLot
    assert lot.sale_count == 4
    assert lot.base_site == "copart"


def test_current_vin_hit_does_not_call_all_time(fake_redis):
    async def handler(schema, data):
        return BasicLot(lot_id=5, site=1, vin=data.vin)

    api = RecordingApi(handler)

    lot = asyncio.run(get_lot_vin_or_lot_id(api, "1", "1hgcm82633a004352"))

    assert lot.vin == "1HGCM82633A004352"
    assert _endpoints(api) == ["cars/vin"]
    assert "site" not in api.calls[0][1]


def test_vin_not_found_falls_through_to_all_time(fake_redis):
    async def handler(schema, data):
        if schema.endpoint.value == "cars/vin":
            raise NotFoundProblem("Lot not found")
        return BasicHistoryLot(lot_id=5, site=1, vin=data.vin)

    api = RecordingApi(handler)

    lot = asyncio.run(get_lot_vin_or_lot_id(api, "1", "1hgcm82633a004352"))

    assert lot.lot_id == 5
    assert _endpoints(api) == ["cars/vin", "cars/vin/all"]
    assert api.calls[1][1]["site"] == "1"


def test_lot_lookup_site_all_drops_site_for_the_provider():
    forwarded = provider_params(
        AuctionApiClient.GET_LOT_BY_ID_FOR_WEB, CurrentSearchParams(site="all")
    )
    assert "site" not in forwarded
    numbered = provider_params(
        AuctionApiClient.GET_LOT_BY_ID_FOR_WEB, CurrentSearchParams(site="3")
    )
    assert "site" not in numbered


def test_search_site_all_still_asks_both_auctions():
    payload = provider_params(
        AuctionApiClient.GET_CURRENT_LOTS, CurrentSearchParams(site="all")
    )
    assert payload["site"] == [1, 2]


def test_single_site_is_forwarded_unchanged():
    payload = provider_params(
        AuctionApiClient.GET_LOT_BY_ID_FOR_WEB, LotByIDIn(lot_id=21, site="2")
    )
    assert payload == {"lot_id": 21, "site": "2"}


def test_overlong_identifier_makes_no_call(fake_redis):
    api = RecordingApi(handler=None)

    with pytest.raises(BadRequestProblem):
        asyncio.run(get_lot_vin_or_lot_id(api, "1", "A" * 65))
    assert api.calls == []


def test_empty_web_list_is_cached_not_found(fake_redis):
    async def handler(schema, data):
        return AuctionApiClient().process_response([], schema)

    api = RecordingApi(handler)

    async def run():
        with pytest.raises(NotFoundProblem):
            await get_lot_vin_or_lot_id(api, "1", "21")
        with pytest.raises(NotFoundProblem):
            await get_lot_vin_or_lot_id(api, "1", "21")

    asyncio.run(run())
    assert _endpoints(api) == ["cars/lot-id/web"]


def test_provider_failure_is_not_cached_as_not_found(fake_redis):
    outcomes = [ProviderUnavailableProblem(detail="HTTP 503")]

    async def handler(schema, data):
        if outcomes:
            raise outcomes.pop(0)
        return BasicLot(lot_id=21, site=1, vin="BACK", form_get_type="active")

    api = RecordingApi(handler)

    async def run():
        with pytest.raises(ProviderUnavailableProblem):
            await get_lot_vin_or_lot_id(api, "1", "21")
        cached_after_failure = [key for key in fake_redis.store if ":lock" not in key]
        return cached_after_failure, await get_lot_vin_or_lot_id(api, "1", "21")

    cached_after_failure, lot = asyncio.run(run())

    assert cached_after_failure == []
    assert lot.vin == "BACK"
    assert _endpoints(api) == ["cars/lot-id/web", "cars/lot-id/web"]


def test_vin_provider_failure_does_not_fall_through_to_all_time(fake_redis):
    async def handler(schema, data):
        raise ProviderUnavailableProblem(detail="HTTP 429")

    api = RecordingApi(handler)

    with pytest.raises(ProviderUnavailableProblem):
        asyncio.run(get_lot_vin_or_lot_id(api, "1", "1hgcm82633a004352"))
    assert _endpoints(api) == ["cars/vin"]


def _session_factory():
    engine = create_async_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    maker = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    async def prepare():
        async with engine.begin() as connection:
            await connection.run_sync(SavedLots.__table__.create)

    asyncio.run(prepare())
    return engine, maker


def _seed(maker, *rows):
    async def run():
        async with maker() as session:
            session.add_all(rows)
            await session.commit()

    asyncio.run(run())


def test_vin_rows_put_the_active_lot_first():
    engine, maker = _session_factory()
    _seed(
        maker,
        SavedLots(lot_id="1", site=1, vin="SHARED", is_deleted=True),
        SavedLots(lot_id="9", site=1, vin="SHARED", is_deleted=False),
    )

    async def read():
        async with maker() as session:
            rows = await find_saved_lots_by_vin(session, "shared")
            return [(row.lot_id, row.is_deleted) for row in rows]

    try:
        assert asyncio.run(read()) == [("9", False), ("1", True)]
    finally:
        asyncio.run(engine.dispose())


def test_exact_site_row_wins_over_catalog_copy():
    engine, maker = _session_factory()
    _seed(
        maker,
        SavedLots(lot_id="77", site=3, base_site="iaai", vin="CATALOG"),
        SavedLots(lot_id="77", site=2, base_site="iaai", vin="EXACT"),
    )

    async def read():
        async with maker() as session:
            rows = await find_saved_vin_or_lot(session, "2", "77")
            return [row.vin for row in rows]

    try:
        assert asyncio.run(read()) == ["EXACT"]
    finally:
        asyncio.run(engine.dispose())


@pytest.fixture
def lookup_client(fake_redis):
    engine, maker = _session_factory()
    backend = InMemoryBackend()
    # InMemoryBackend keeps its store on the class, shared across instances.
    backend._store.clear()
    FastAPICache.init(backend, prefix="test-cache")
    app = FastAPI()
    add_exception_handler(app, new_exception_handler())
    app.include_router(cars_router, prefix="/lot/current")

    async def db():
        async with maker() as session:
            yield session

    state = {"api": None}
    app.dependency_overrides[get_async_db] = db
    app.dependency_overrides[get_auction_api_service] = lambda: state["api"]
    try:
        yield TestClient(app), maker, state
    finally:
        app.dependency_overrides.clear()
        backend._store.clear()
        FastAPICache.reset()
        asyncio.run(engine.dispose())


def test_http_lookup_prefers_the_provider(lookup_client):
    client, maker, state = lookup_client
    _seed(maker, SavedLots(lot_id="21", site=1, vin="SAVED"))

    async def handler(schema, data):
        return BasicLot(lot_id=21, site=1, vin="PROVIDER", form_get_type="active")

    state["api"] = RecordingApi(handler)

    response = client.get("/lot/current/vin-or-lot-id", params={"vin_or_lot": "21"})

    assert response.status_code == 200
    assert response.json()["vin"] == "PROVIDER"
    assert _endpoints(state["api"]) == ["cars/lot-id/web"]


def test_http_lookup_falls_back_to_saved_lots_on_provider_error(lookup_client):
    client, maker, state = lookup_client
    _seed(
        maker,
        SavedLots(
            lot_id="21",
            site=1,
            vin="SAVED",
            is_deleted=True,
            deleted_at=datetime.now(timezone.utc),
        ),
    )

    async def handler(schema, data):
        raise BadRequestProblem(detail="Request to API failed")

    state["api"] = RecordingApi(handler)

    response = client.get("/lot/current/vin-or-lot-id", params={"vin_or_lot": "21"})

    assert response.status_code == 200
    assert response.json()["vin"] == "SAVED"


def test_http_lookup_reraises_provider_error_without_saved_row(lookup_client):
    client, _maker, state = lookup_client

    async def handler(schema, data):
        raise NotFoundProblem("Lot not found")

    state["api"] = RecordingApi(handler)

    response = client.get("/lot/current/vin-or-lot-id", params={"vin_or_lot": "21"})

    assert response.status_code == 404


def test_http_lookup_returns_502_when_provider_is_down(lookup_client):
    client, _maker, state = lookup_client

    async def handler(schema, data):
        raise ProviderUnavailableProblem(detail="Auction provider returned HTTP 503")

    state["api"] = RecordingApi(handler)

    response = client.get("/lot/current/vin-or-lot-id", params={"vin_or_lot": "21"})

    assert response.status_code == 502


def test_http_saved_lots_fallback_is_not_cached(lookup_client):
    client, maker, state = lookup_client
    _seed(maker, SavedLots(lot_id="21", site=1, vin="SAVED"))

    async def down(schema, data):
        raise ProviderUnavailableProblem(detail="HTTP 503")

    async def up(schema, data):
        return BasicLot(lot_id=21, site=1, vin="PROVIDER", form_get_type="active")

    state["api"] = RecordingApi(down)
    during = client.get("/lot/current/vin-or-lot-id", params={"vin_or_lot": "21"})
    state["api"] = RecordingApi(up)
    after = client.get("/lot/current/vin-or-lot-id", params={"vin_or_lot": "21"})

    assert during.json()["vin"] == "SAVED"
    assert after.json()["vin"] == "PROVIDER"
    assert _endpoints(state["api"]) == ["cars/lot-id/web"]


def test_http_lookup_repeat_is_served_from_cache(lookup_client):
    client, _maker, state = lookup_client

    async def handler(schema, data):
        return BasicLot(lot_id=21, site=1, vin="PROVIDER", form_get_type="active")

    state["api"] = RecordingApi(handler)

    first = client.get("/lot/current/vin-or-lot-id", params={"vin_or_lot": "21"})
    state["api"] = RecordingApi(handler)
    second = client.get("/lot/current/vin-or-lot-id", params={"vin_or_lot": "21"})

    assert first.json() == second.json()
    assert state["api"].calls == []


def test_grpc_get_lot_uses_web_lookup_and_drops_unknown_fields(fake_redis, monkeypatch):
    monkeypatch.setattr("rpc_server.lot_rpc.settings.REDIS_URL", "")

    async def handler(schema, data):
        return BasicHistoryLot(lot_id=21, site=1, vin="WEB", sale_count=3)

    api = RecordingApi(handler)
    rpc = LotRpc()
    rpc.api = api
    context = _Context()
    request = lot_pb2.GetLotRequest(lot_id=21, site="1")

    async def run():
        first = await rpc.GetLot(request, context)
        second = await rpc.GetLot(request, context)
        return first, second

    first, second = asyncio.run(run())

    assert context.code is None
    assert first.lot[0].vin == "WEB"
    assert len(second.lot) == 1
    assert _endpoints(api) == ["cars/lot-id/web"]


def test_grpc_reports_provider_outage_as_unavailable(fake_redis, monkeypatch):
    monkeypatch.setattr("rpc_server.lot_rpc.settings.REDIS_URL", "")

    async def handler(schema, data):
        raise ProviderUnavailableProblem(detail="HTTP 503")

    rpc = LotRpc()
    rpc.api = RecordingApi(handler)
    context = _Context()

    asyncio.run(rpc.GetLot(lot_pb2.GetLotRequest(lot_id=21, site="1"), context))

    assert context.code == grpc.StatusCode.UNAVAILABLE
