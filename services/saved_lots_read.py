"""Read indexed lots from saved_lots, fetching a sold lot's sale history from the provider once."""

from datetime import datetime, timezone
from enum import Enum
from typing import get_args

from pydantic import HttpUrl, ValidationError
from rfc9457 import NotFoundProblem
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from auction_api.api import AuctionApiClient
from auction_api.types.common import SiteEnum
from auction_api.types.lot import BasicHistoryLot, FormGetType, SaleHistoryItem
from auction_api.utils import AuctionApiUtils
from core.logger import logger
from database.models.saved_lots import SavedLots
from request_schemas.lot import LotByIDIn
from schemas.sale_history import SaleHistoryOut
from services.provider_cache import cached_provider_call, sale_history_ttl


def _uses_http_url(annotation: object) -> bool:
    if annotation is HttpUrl:
        return True
    return any(_uses_http_url(arg) for arg in get_args(annotation))


_HTTP_URL_FIELDS = frozenset(
    name
    for name, field in BasicHistoryLot.model_fields.items()
    if _uses_http_url(field.annotation)
)


def site_number(site: object) -> int | None:
    if site is None or site == "":
        return None
    raw = site.value if isinstance(site, Enum) else site
    if raw is None or raw == "":
        return None
    text = str(raw).lower()
    if text in {SiteEnum.ALL.value, SiteEnum.ALL_NUM.value, "all", "3"}:
        return None
    normalized = AuctionApiUtils.normalize_auction_to_num(
        raw if isinstance(raw, int) else text
    )
    if normalized is None or normalized == AuctionApiUtils.AUCTION_NUM["all"]:
        return None
    return int(normalized)


async def find_saved_lot(
    db: AsyncSession, lot_id: int | str, site: object
) -> SavedLots | None:
    statement = select(SavedLots).where(SavedLots.lot_id == str(lot_id))
    site_num = site_number(site)
    if site_num is not None:
        statement = statement.where(SavedLots.site == site_num)
    statement = statement.order_by(SavedLots.is_deleted.asc(), SavedLots.id.desc())
    result = await db.execute(statement)
    return result.scalars().first()


async def find_saved_lots_by_vin(db: AsyncSession, vin: str) -> list[SavedLots]:
    result = await db.execute(
        select(SavedLots)
        .where(func.upper(SavedLots.vin) == vin.strip().upper())
        .order_by(
            SavedLots.is_deleted.asc(),
            SavedLots.auction_date.desc().nulls_last(),
            SavedLots.id.desc(),
        )
    )
    return list(result.scalars().all())


async def find_saved_vin_or_lot(
    db: AsyncSession, site: object, vin_or_lot: str
) -> list[SavedLots]:
    vin_or_lot = vin_or_lot.replace(" ", "").upper()
    if vin_or_lot.isdigit():
        statement = select(SavedLots).where(SavedLots.lot_id == vin_or_lot)
        site_num = site_number(site)
        if site_num is not None:
            statement = statement.where(SavedLots.site == site_num)
        statement = statement.order_by(
            SavedLots.is_deleted.asc(),
            SavedLots.auction_date.desc().nulls_last(),
            SavedLots.id.desc(),
        )
        result = await db.execute(statement)
        return list(result.scalars().all())

    rows = await find_saved_lots_by_vin(db, vin_or_lot)
    site_num = site_number(site)
    if site_num is not None:
        rows = [row for row in rows if row.site == site_num]
    return rows


def saved_lot_to_model(row: SavedLots) -> BasicHistoryLot:
    payload = {}
    for name in BasicHistoryLot.model_fields:
        if name == "form_get_type" or not hasattr(row, name):
            continue
        value = getattr(row, name)
        if value is not None:
            payload[name] = value

    lot_id = payload.get("lot_id")
    if isinstance(lot_id, str) and lot_id.isdigit():
        payload["lot_id"] = int(lot_id)
    if row.is_deleted:
        payload.pop("auction_date", None)
        payload["form_get_type"] = FormGetType.HISTORY

    try:
        lot = BasicHistoryLot.model_validate(payload)
    except ValidationError as exc:
        for name in _HTTP_URL_FIELDS:
            payload[name] = None
        logger.warning(
            "Dropped invalid URLs while mapping saved lot",
            extra={"lot_id": payload.get("lot_id"), "error": str(exc)},
        )
        lot = BasicHistoryLot.model_validate(payload)

    if row.is_deleted:
        lot.form_get_type = FormGetType.HISTORY
    return lot


def models_from_rows(rows: list[SavedLots]) -> list[BasicHistoryLot]:
    lots = []
    for row in rows:
        try:
            lots.append(saved_lot_to_model(row))
        except ValidationError:
            logger.exception(
                "Failed to map saved lot to BasicHistoryLot",
                extra={"lot_id": getattr(row, "lot_id", None)},
            )
    return lots


def sales_from_history(history: BasicHistoryLot | None) -> list[SaleHistoryOut]:
    if history is None:
        return []
    sales: list[SaleHistoryOut] = []
    for item in history.sale_history or []:
        record = (
            item
            if isinstance(item, SaleHistoryItem)
            else SaleHistoryItem.model_validate(item)
        )
        sales.append(
            SaleHistoryOut(
                auction=AuctionApiUtils.num_to_auction_name(record.site).upper()
                if record.site
                else None,
                buyer_country=record.buyer_country,
                date=record.sale_date,
                final_bid=record.purchase_price,
                lot_id=record.lot_id,
                status=record.sale_status,
                is_buy_now=record.is_buynow,
                vin=record.vin,
            )
        )
    return sales


def sales_from_row(row: SavedLots) -> list[SaleHistoryOut]:
    return sales_from_history(saved_lot_to_model(row))


async def ensure_sale_history(
    db: AsyncSession,
    api: AuctionApiClient,
    row: SavedLots,
) -> SavedLots:
    """Fetch sale-histories/lot-id once for a sold lot and store it on the row."""
    if not row.is_deleted or row.sale_history_fetched_at is not None:
        return row

    request = LotByIDIn(lot_id=int(row.lot_id), site=str(row.site))
    try:
        history = await cached_provider_call(
            api,
            AuctionApiClient.GET_LOT_HISTORY_BY_ID,
            request,
            ttl=sale_history_ttl,
        )
    except NotFoundProblem:
        history = None
    except Exception:
        logger.exception(
            "Sale history lookup failed for saved lot {} site {}",
            row.lot_id,
            row.site,
        )
        return row

    if history is None:
        row.sale_history = []
    else:
        items = history.sale_history or []
        row.sale_history = [
            item.model_dump(mode="json") if isinstance(item, SaleHistoryItem) else item
            for item in items
        ]
        row.sale_status = history.sale_status
        row.sale_date = history.sale_date
        row.purchase_price = history.purchase_price
        if row.purchase_price is None and items:
            row.purchase_price = items[0].purchase_price
            row.sale_status = row.sale_status or items[0].sale_status
            row.sale_date = row.sale_date or items[0].sale_date
    row.sale_history_fetched_at = datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(row)
    return row
