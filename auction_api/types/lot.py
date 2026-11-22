from datetime import UTC, datetime
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field, HttpUrl, model_validator


class FormGetType(str, Enum):
    HISTORY = "history"
    ACTIVE = "active"


class BasicLot(BaseModel):
    lot_id: Optional[int] = None
    site: Optional[int] = None
    base_site: Optional[str] = None
    salvage_id: Optional[int] = None
    odometer: Optional[int] = None
    price_new: Optional[int] = None
    price_future: Optional[int] = None
    price_reserve: Optional[int] = None
    current_bid: Optional[int] = None
    auction_date: Optional[datetime] = None
    cost_priced: Optional[int] = None
    cost_repair: Optional[int] = None
    year: Optional[int] = None
    cylinders: Optional[int] = None
    state: Optional[str] = None
    vehicle_type: Optional[str] = None
    auction_type: Optional[str] = None
    make: Optional[str] = None
    model: Optional[str] = None
    series: Optional[str] = None
    damage_pr: Optional[str] = None
    damage_sec: Optional[str] = None
    keys: Optional[str] = None
    odobrand: Optional[str] = None
    fuel: Optional[str] = None
    drive: Optional[str] = None
    transmission: Optional[str] = None
    color: Optional[str] = None
    status: Optional[str] = None
    title: Optional[str] = None
    vin: Optional[str] = None
    engine: Optional[str] = None
    engine_size: Optional[float] = None
    location: Optional[str] = None
    location_old: Optional[str] = None
    location_id: Optional[int] = None
    country: Optional[str] = None
    document: Optional[str] = None
    document_old: Optional[str] = None
    currency: Optional[str] = None
    seller: Optional[str] = None
    is_buynow: Optional[bool] = None
    iaai_360: Optional[str] = None
    copart_exterior_360: Optional[list[str]] = None
    copart_interior_360: Optional[str] = None
    video: Optional[str] = None
    link_img_hd: Optional[list[HttpUrl]] = None
    link_img_small: Optional[list[HttpUrl]] = None
    is_offsite: Optional[bool] = None
    location_offsite: Optional[str] = None
    link: Optional[HttpUrl] = None
    body_type: Optional[str] = None
    seller_type: Optional[str] = None
    vehicle_score: Optional[str] = None
    form_get_type: FormGetType = Field(default=FormGetType.HISTORY)
    form_get_type_explicit: bool = Field(default=False, exclude=True)

    @model_validator(mode="before")
    @classmethod
    def fill_missing_form_get_type(cls, data):
        if not isinstance(data, dict):
            return data
        data["form_get_type_explicit"] = bool(data.get("form_get_type"))
        if data.get("form_get_type"):
            return data
        auction_date = data.get("auction_date")
        if not auction_date:
            data["form_get_type"] = FormGetType.HISTORY
            return data
        if isinstance(auction_date, str):
            parsed = datetime.fromisoformat(auction_date.replace("Z", "+00:00"))
        else:
            parsed = auction_date
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        data["form_get_type"] = (
            FormGetType.ACTIVE if parsed > datetime.now(UTC) else FormGetType.HISTORY
        )
        return data


class SaleHistoryItem(BaseModel):
    lot_id: int | None = None
    site: int | None = None
    base_site: str | None = None
    vin: str | None = None
    sale_status: str | None = None
    sale_date: datetime | None = None
    purchase_price: int | None = None
    is_buynow: bool | None = None
    buyer_state: str | None = None
    buyer_country: str | None = None
    vehicle_type: str | None = None


class BasicHistoryLot(BasicLot):
    sale_history: Optional[list[SaleHistoryItem]] = None
    sale_date: Optional[datetime] = None
    sale_status: Optional[str] = None
    purchase_price: Optional[int] = None


class CatalogLot(BasicLot):
    """Lot from GET /cars/lot-id/web. The response is one lot and includes sale_histories_count."""

    sale_histories_count: Optional[int] = None
