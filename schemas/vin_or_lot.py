from pydantic import Field

from auction_api.types.common import DefinedSiteEnum
from request_schemas.lot import SiteIn


class VinOrLotIn(SiteIn):
    site: DefinedSiteEnum | None = Field(None, description="Auction of vehicle")
    vin_or_lot: str = Field(..., max_length=64)
