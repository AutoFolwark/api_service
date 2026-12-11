from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from auction_api.api import AuctionApiClient
from auction_api.types.lot import BasicHistoryLot
from auction_api.types.search import BasicManyHistoryLot, HistorySearchParams
from core.logger import logger
from database.db.session import get_async_db
from dependencies.auction_api_service import get_auction_api_service
from request_schemas.lot import LotByIDIn, LotByVINIn
from services.field_translations import get_locale, translate_lot_response
from services.provider_cache import (
    TTL_HISTORY_CARS_LISTING,
    cached_provider_call,
    sale_history_ttl,
)
from services.search_query_decoder import apply_decoded_search, decode_search_query
from services.transform_slugs import transform_slugs

history_cars_router = APIRouter()
HISTORY_PAGE_SIZE_CAP = 25


@history_cars_router.get(
    "/vin",
    response_model=BasicHistoryLot | list[BasicHistoryLot],
    description="Get history lot by vin",
)
async def get_history_by_vin(
    data: LotByVINIn = Query(...),
    api: AuctionApiClient = Depends(get_auction_api_service),
    locale: str = Depends(get_locale),
):
    logger.debug(
        "New request to get history lot by vin",
        extra={"data": data.model_dump(mode="json")},
    )
    result = await cached_provider_call(
        api,
        AuctionApiClient.GET_LOT_HISTORY_BY_VIN,
        data,
        ttl=sale_history_ttl,
    )
    return translate_lot_response(result, locale)


@history_cars_router.get(
    "/lot-id", response_model=BasicHistoryLot, description="Get history lot by lot id"
)
async def get_history_by_lot_id(
    data: LotByIDIn = Query(...),
    api: AuctionApiClient = Depends(get_auction_api_service),
    locale: str = Depends(get_locale),
):
    logger.debug(
        "New request to get history lot by lot id",
        extra={"data": data.model_dump(mode="json")},
    )
    result = await cached_provider_call(
        api,
        AuctionApiClient.GET_LOT_HISTORY_BY_ID,
        data,
        ttl=sale_history_ttl,
    )
    return translate_lot_response(result, locale)


@history_cars_router.get(
    "", response_model=BasicManyHistoryLot, description="Get history lots"
)
async def get_history_lots(
    data: HistorySearchParams = Query(...),
    db: AsyncSession = Depends(get_async_db),
    api: AuctionApiClient = Depends(get_auction_api_service),
    locale: str = Depends(get_locale),
):
    decoded = None
    if data.search:
        decoded = await decode_search_query(
            data.search, db, vehicle_type=data.vehicle_type
        )
        apply_decoded_search(data, decoded)

    data = await transform_slugs(data, db)
    if data.size is not None and data.size > HISTORY_PAGE_SIZE_CAP:
        data.size = HISTORY_PAGE_SIZE_CAP
    logger.debug(
        "New request to get many history lots",
        extra={"data": data.model_dump(mode="json")},
    )
    result = await cached_provider_call(
        api,
        AuctionApiClient.GET_HISTORY_LOTS,
        data,
        ttl=TTL_HISTORY_CARS_LISTING,
    )
    result.decoded_search = decoded
    return translate_lot_response(result, locale)
