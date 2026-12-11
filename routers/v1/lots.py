from datetime import UTC, datetime
from typing import get_args

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi_cache.decorator import cache
from pydantic import HttpUrl, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from auction_api.api import AuctionApiClient
from auction_api.types.common import DefinedSiteEnum
from auction_api.types.lot import BasicHistoryLot, BasicLot
from auction_api.types.search import BasicManyCurrentLots, CurrentSearchParams
from auction_api.utils import get_lot_vin_or_lot_id
from core.logger import logger
from database.db.session import get_async_db
from database.models.saved_lots import SavedLots
from dependencies.auction_api_service import get_auction_api_service
from request_schemas.lot import CurrentBidOut, LotByIDIn
from schemas.vin_or_lot import VinOrLotIn
from services.field_translations import get_locale, translate_lot_response
from services.http_cache import query_key_builder
from services.saved_lots_read import find_saved_vin_or_lot
from services.search_query_decoder import apply_decoded_search, decode_search_query
from services.transform_slugs import transform_slugs

cars_router = APIRouter()

_SAVED_LOT_RESPONSE_FIELDS = frozenset(BasicLot.model_fields) & {
    column.name for column in SavedLots.__table__.columns
}


def _uses_http_url(annotation: object) -> bool:
    if annotation is HttpUrl:
        return True
    return any(_uses_http_url(arg) for arg in get_args(annotation))


_HTTP_URL_FIELDS = frozenset(
    name
    for name, field in BasicLot.model_fields.items()
    if name in _SAVED_LOT_RESPONSE_FIELDS and _uses_http_url(field.annotation)
)


def saved_lot_to_basic(row: object) -> BasicLot | None:
    payload = {name: getattr(row, name, None) for name in _SAVED_LOT_RESPONSE_FIELDS}
    try:
        return BasicLot.model_validate(payload)
    except ValidationError as exc:
        for name in _HTTP_URL_FIELDS:
            payload[name] = None
        logger.warning(
            "Dropped invalid URLs while mapping saved lot",
            extra={"lot_id": payload.get("lot_id"), "error": str(exc)},
        )
    try:
        return BasicLot.model_validate(payload)
    except ValidationError:
        logger.exception(
            "Failed to map saved lot to BasicLot",
            extra={"lot_id": payload.get("lot_id")},
        )
        return None


async def _get_lots_from_db(
    db: AsyncSession,
    site: DefinedSiteEnum | None,
    vin_or_lot: str,
) -> BasicLot | list[BasicLot] | None:
    rows = await find_saved_vin_or_lot(db, site, vin_or_lot)
    if not rows:
        return None
    lots = []
    for row in rows:
        lot = saved_lot_to_basic(row)
        if lot is not None:
            lots.append(lot)
    # An empty list means the rows exist but none mapped.
    return lots[0] if len(lots) == 1 else lots


@cache(expire=60 * 15, namespace="lot-lookup", key_builder=query_key_builder)
async def _provider_lookup(
    *,
    request: Request,
    response: Response,
    data: VinOrLotIn,
    api: AuctionApiClient,
    locale: str,
):
    lots = await get_lot_vin_or_lot_id(api, data.site, data.vin_or_lot)
    return translate_lot_response(lots, locale)


@cars_router.get(
    "/vin-or-lot-id",
    response_model=list[BasicLot] | list[BasicHistoryLot] | BasicLot | BasicHistoryLot,
    description="Get lot by vin or lot id",
)
async def get_by_lot_id_or_vin(
    request: Request,
    response: Response,
    data: VinOrLotIn = Query(...),
    api: AuctionApiClient = Depends(get_auction_api_service),
    db: AsyncSession = Depends(get_async_db),
    locale: str = Depends(get_locale),
):
    logger.debug(
        "New request to get lot by vin or lot",
        extra={"data": data.model_dump(mode="json")},
    )

    # Only the provider answer is cached. A saved-lots answer is a stand-in for an
    # outage or a miss and must not outlive it.
    try:
        return await _provider_lookup(
            request=request, response=response, data=data, api=api, locale=locale
        )
    except Exception as error:
        provider_error = error

    logger.info(
        "Provider lookup failed, reading saved lots",
        extra={
            "vin_or_lot": data.vin_or_lot,
            "site": data.site,
            "error": str(provider_error),
        },
    )
    lots = await _get_lots_from_db(db, data.site, data.vin_or_lot)
    if not lots:
        raise provider_error
    return translate_lot_response(lots, locale)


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
