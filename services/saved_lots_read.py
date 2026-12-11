"""Find indexed lots in saved_lots for the provider-error fallback."""

from collections.abc import Sequence

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from auction_api.types.common import SiteEnum
from auction_api.utils import AuctionApiUtils
from database.models.saved_lots import SavedLots


def site_number(site: object) -> int | None:
    if site is None:
        return None
    if isinstance(site, SiteEnum):
        if site in {SiteEnum.ALL, SiteEnum.ALL_NUM}:
            return None
        return int(site.value)
    normalized = str(getattr(site, "value", site))
    if normalized in {SiteEnum.ALL.value, SiteEnum.ALL_NUM.value, "all", "3"}:
        return None
    return int(AuctionApiUtils.normalize_auction_to_num(normalized))


def _auction_name(site_num: int) -> str | None:
    name = AuctionApiUtils.num_to_auction_name(site_num)
    return name if name in {"copart", "iaai"} else None


def site_match(site: object):
    """Rows for one auction. `all` and a missing site stay unfiltered.

    A catalog row can be stored with site 3 (`all`) while `base_site` names
    copart or iaai. The public lot URL uses `base_site`, so that row belongs
    to the named auction.
    """
    site_num = site_number(site)
    if site_num is None:
        return None
    clauses = [SavedLots.site == site_num]
    name = _auction_name(site_num)
    if name is not None:
        clauses.append(func.lower(func.trim(SavedLots.base_site)) == name)
    return or_(*clauses)


def prefer_canonical_rows(rows: Sequence[SavedLots], site: object) -> list[SavedLots]:
    """Keep the numeric auction row when a lot id is also stored under another site.

    Site 3 is the catalog copy used when copart or iaai has no row of its own.
    A second site number with the same ``base_site`` is a different vehicle, and
    the public page must not switch to it.
    """
    site_num = site_number(site)
    if site_num is None:
        return list(rows)
    exact_ids = {row.lot_id for row in rows if row.site == site_num}
    if not exact_ids:
        return list(rows)
    return [row for row in rows if row.site == site_num or row.lot_id not in exact_ids]


def row_matches_site(row: SavedLots, site: object) -> bool:
    site_num = site_number(site)
    if site_num is None:
        return True
    if row.site == site_num:
        return True
    name = _auction_name(site_num)
    base_site = (row.base_site or "").strip().lower()
    return name is not None and base_site == name


async def find_saved_lots_by_vin(db: AsyncSession, vin: str) -> list[SavedLots]:
    result = await db.execute(
        select(SavedLots)
        .where(func.upper(SavedLots.vin) == vin.strip().upper())
        .order_by(SavedLots.is_deleted.asc(), SavedLots.lot_id, SavedLots.site)
    )
    return list(result.scalars().all())


async def find_saved_vin_or_lot(
    db: AsyncSession, site: object, vin_or_lot: str
) -> list[SavedLots]:
    vin_or_lot = vin_or_lot.replace(" ", "").upper()
    if vin_or_lot.isdigit():
        statement = select(SavedLots).where(SavedLots.lot_id == vin_or_lot)
        match = site_match(site)
        if match is not None:
            statement = statement.where(match)
        statement = statement.order_by(
            SavedLots.is_deleted.asc(),
            SavedLots.auction_date.desc().nulls_last(),
            SavedLots.id.desc(),
        )
        result = await db.execute(statement)
        return prefer_canonical_rows(list(result.scalars().all()), site)

    rows = await find_saved_lots_by_vin(db, vin_or_lot)
    return prefer_canonical_rows(
        [row for row in rows if row_matches_site(row, site)], site
    )
