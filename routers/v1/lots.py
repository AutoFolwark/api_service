from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Query
from fastapi_cache.decorator import cache
from rfc9457 import NotFoundProblem
from sqlalchemy.ext.asyncio import AsyncSession

from auction_api.api import AuctionApiClient
from auction_api.types.common import DefinedSiteEnum
from auction_api.types.lot import BasicHistoryLot, BasicLot, CatalogLot
from auction_api.types.search import BasicManyCurrentLots, CurrentSearchParams
from auction_api.utils import get_lot_vin_or_lot_id
from core.logger import logger
from database.db.session import get_async_db
from dependencies.auction_api_service import get_auction_api_service
from request_schemas.lot import CurrentBidOut, LotByIDIn
from schemas.vin_or_lot import VinOrLotIn
from services.field_translations import get_locale, translate_lot_response
from services.http_cache import query_key_builder
from services.saved_lots_read import find_saved_vin_or_lot, models_from_rows
from services.search_query_decoder import apply_decoded_search, decode_search_query
from services.transform_slugs import transform_slugs

cars_router = APIRouter()


async def _get_lots_from_db(
    db: AsyncSession,
    site: DefinedSiteEnum | None,
    vin_or_lot: str,
) -> BasicLot | list[BasicLot] | list[BasicHistoryLot] | BasicHistoryLot | None:
    rows = await find_saved_vin_or_lot(db, site, vin_or_lot)
    if not rows:
        return None
    lots = models_from_rows(rows)
    # An empty list means the rows exist but none mapped. That is not a cache miss.
    return lots[0] if len(lots) == 1 else lots


@cars_router.get(
    "/vin-or-lot-id",
    response_model=(
        CatalogLot
        | BasicHistoryLot
        | BasicLot
        | list[CatalogLot]
        | list[BasicHistoryLot]
        | list[BasicLot]
    ),
    description="Get lot by vin or lot id",
)
@cache(expire=60 * 15, key_builder=query_key_builder)
async def get_by_lot_id_or_vin(
    data: VinOrLotIn = Query(...),
    api: AuctionApiClient = Depends(get_auction_api_service),
    db: AsyncSession = Depends(get_async_db),
    locale: str = Depends(get_locale),
):
    logger.debug(
        "New request to get lot by vin or lot",
        extra={"data": data.model_dump(mode="json")},
    )
    logger.debug("Looking up for lot in db first")

    vin_or_lot = data.vin_or_lot.replace(" ", "").upper()
    lots = await _get_lots_from_db(db, data.site, vin_or_lot)
    if lots is not None:
        if not lots:
            raise NotFoundProblem("Lot not found")
        return translate_lot_response(lots, locale)

    logger.debug(
        "Lot not found in db, requesting auction api", extra={"vin_or_lot": vin_or_lot}
    )
    return translate_lot_response(
        await get_lot_vin_or_lot_id(api, data.site, vin_or_lot), locale
    )


@cars_router.get(
    "/current-bid",
    response_model=CurrentBidOut,
    description="Get current bid for lot by its lot_id",
)
@cache(expire=60 * 5, key_builder=query_key_builder)
async def get_current_bid(
    data: LotByIDIn = Query(),
    api: AuctionApiClient = Depends(get_auction_api_service),
):
    logger.debug(
        "New request to get current bid by lot id",
        extra={"data": data.model_dump(mode="json")},
    )
    return await api.request_with_schema(api.GET_CURRENT_BID_FOR_LOT, data)


@cars_router.get("", response_model=BasicManyCurrentLots)
@cache(expire=60 * 60, key_builder=query_key_builder)
async def get_current_lots(
    api: AuctionApiClient = Depends(get_auction_api_service),
    db: AsyncSession = Depends(get_async_db),
    search_params: CurrentSearchParams = Query(...),
    locale: str = Depends(get_locale),
):
    decoded = None
    if search_params.search:
        decoded = await decode_search_query(
            search_params.search,
            db,
            vehicle_type=search_params.vehicle_type,
        )
        apply_decoded_search(search_params, decoded)
    if not search_params.auction_date_from:
        search_params.auction_date_from = datetime.now(UTC)

    data = await transform_slugs(search_params, db)
    logger.debug(
        "New request to get many current lots",
        extra={"data": data.model_dump(mode="json")},
    )
    result = await api.request_with_schema(api.GET_CURRENT_LOTS, data)
    result.decoded_search = decoded
    return translate_lot_response(result, locale)
