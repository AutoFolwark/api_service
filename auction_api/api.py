from enum import Enum
from typing import Literal, Optional

from pydantic import BaseModel, HttpUrl, ValidationError
from rfc9457 import BadRequestProblem, NotFoundProblem

from auction_api.types.db_lot import DBDeleteLot, DBUpdateLot
from auction_api.types.lot import BasicHistoryLot, BasicLot, CatalogLot
from auction_api.types.search import (
    BasicManyCurrentLots,
    BasicManyHistoryLot,
    CurrentSearchParams,
    DBManyDeletedLots,
    DBManyLots,
    HistorySearchParams,
)
from basic_api import BaseClient, BaseClientIn
from config import settings
from core.logger import logger
from request_schemas.db_save_schemas import (
    DBAllLotsIn,
    DBCurrentDeleteIn,
    DBCurrentUpdateIn,
)
from request_schemas.lot import (
    CurrentBidOut,
    GetAveragedPriceIn,
    LotByIDIn,
    LotByVINIn,
    SaleHistoryInfoIn,
    SaleHistoryInfoOut,
    StatisticsData,
)


class Endpoint(str, Enum):
    # current
    LOT_BY_ID_CURRENT = "cars/{lot_id}"
    LOT_BY_VIN_CURRENT = "cars/vin"
    LOTS_CURRENT = "cars"

    # catalog, not billed as a historical request
    LOT_BY_ID_WEB = "cars/lot-id/web"

    # all time
    LOT_BY_VIN_FOR_ALL_TIME = "cars/vin/all"

    # for lot
    CURRENT_BID_BY_ID = "cars/current-bid"

    # history
    HISTORY_LOTS = "history-cars"
    HISTORY_BY_ID = "sale-histories/lot-id"
    HISTORY_BY_VIN = "sale-histories/vin"
    SALE_HISTORY_INFO = "sale-histories/info"

    # average price
    AVERAGE_PRICE = "history-cars/statistic"

    # db creation
    DB_UPDATE_CURRENT = "db/cars/update"
    DB_DELETE_CURRENT = "db/cars/deleted"
    DB_GET_ALL = "db/cars/all"


class EndpointSchema(BaseModel):
    validation_schema: type[BaseModel]
    method: str = Literal["GET", "POST"]
    endpoint: Endpoint
    out_schema_default: type[BaseModel]
    is_pagination: Optional[bool] = False
    pagination_schema: Optional[type[BaseModel]] = None


class AuctionApiClient(BaseClient):
    GET_LOT_BY_VIN_FOR_ALL_TIME = EndpointSchema(
        validation_schema=LotByVINIn,
        method="GET",
        endpoint=Endpoint.LOT_BY_VIN_FOR_ALL_TIME,
        out_schema_default=BasicHistoryLot,
        is_pagination=False,
    )

    GET_LOT_BY_ID_FOR_CURRENT = EndpointSchema(
        validation_schema=LotByIDIn,
        method="GET",
        endpoint=Endpoint.LOT_BY_ID_CURRENT,
        out_schema_default=BasicLot,
        is_pagination=False,
    )

    GET_LOT_BY_VIN_FOR_CURRENT = EndpointSchema(
        validation_schema=LotByVINIn,
        method="GET",
        endpoint=Endpoint.LOT_BY_VIN_CURRENT,
        out_schema_default=BasicLot,
        is_pagination=False,
    )

    GET_LOT_BY_ID_FOR_WEB = EndpointSchema(
        validation_schema=LotByIDIn,
        method="GET",
        endpoint=Endpoint.LOT_BY_ID_WEB,
        out_schema_default=CatalogLot,
        is_pagination=False,
    )

    GET_CURRENT_BID_FOR_LOT = EndpointSchema(
        validation_schema=LotByIDIn,
        method="GET",
        endpoint=Endpoint.CURRENT_BID_BY_ID,
        out_schema_default=CurrentBidOut,
        is_pagination=False,
    )
    GET_LOT_HISTORY_BY_ID = EndpointSchema(
        validation_schema=LotByIDIn,
        method="GET",
        endpoint=Endpoint.HISTORY_BY_ID,
        out_schema_default=BasicHistoryLot,
        is_pagination=False,
    )

    GET_LOT_HISTORY_BY_VIN = EndpointSchema(
        validation_schema=LotByVINIn,
        method="GET",
        endpoint=Endpoint.HISTORY_BY_VIN,
        out_schema_default=BasicHistoryLot,
    )

    GET_SALE_HISTORY_INFO = EndpointSchema(
        validation_schema=SaleHistoryInfoIn,
        method="POST",
        endpoint=Endpoint.SALE_HISTORY_INFO,
        out_schema_default=SaleHistoryInfoOut,
        is_pagination=False,
    )

    GET_CURRENT_LOTS = EndpointSchema(
        validation_schema=CurrentSearchParams,
        method="GET",
        endpoint=Endpoint.LOTS_CURRENT,
        out_schema_default=BasicLot,
        is_pagination=True,
        pagination_schema=BasicManyCurrentLots,
    )

    GET_HISTORY_LOTS = EndpointSchema(
        validation_schema=HistorySearchParams,
        method="GET",
        endpoint=Endpoint.HISTORY_LOTS,
        out_schema_default=BasicHistoryLot,
        is_pagination=True,
        pagination_schema=BasicManyHistoryLot,
    )

    GET_AVERAGES_FOR_LOT = EndpointSchema(
        validation_schema=GetAveragedPriceIn,
        method="GET",
        endpoint=Endpoint.AVERAGE_PRICE,
        out_schema_default=StatisticsData,
        is_pagination=False,
    )

    GET_DB_UPDATED_LOTS = EndpointSchema(
        validation_schema=DBCurrentUpdateIn,
        method="GET",
        endpoint=Endpoint.DB_UPDATE_CURRENT,
        out_schema_default=DBUpdateLot,
        is_pagination=True,
        pagination_schema=DBManyLots,
    )

    GET_DB_DELETED_LOTS = EndpointSchema(
        validation_schema=DBCurrentDeleteIn,
        method="GET",
        endpoint=Endpoint.DB_DELETE_CURRENT,
        out_schema_default=DBDeleteLot,
        is_pagination=True,
        pagination_schema=DBManyDeletedLots,
    )

    GET_DB_ALL_LOTS = EndpointSchema(
        validation_schema=DBAllLotsIn,
        method="GET",
        endpoint=Endpoint.DB_GET_ALL,
        out_schema_default=DBUpdateLot,
        is_pagination=True,
        pagination_schema=DBManyLots,
    )

    def __init__(self):
        data = BaseClientIn(
            base_url=HttpUrl("https://api.apicar.store/api"),
            api_key=settings.AUCTION_API_KEY,
            header_name="api-key",
        )
        super().__init__(data)

    def process_response(self, response_data: dict | list, schema: EndpointSchema):
        if response_data is None:
            logger.error('No data from API, "response_data" is None"')
            raise BadRequestProblem(detail="Not data from API")
        if isinstance(response_data, dict):
            response_items = response_data.get("data")
            logger.debug(
                "Processing API response",
                endpoint=schema.endpoint.value,
                page=response_data.get("page"),
                pages=response_data.get("pages"),
                count=response_data.get("count"),
                item_count=len(response_items)
                if isinstance(response_items, list)
                else None,
            )
        elif isinstance(response_data, list):
            logger.debug(
                "Processing API response",
                endpoint=schema.endpoint.value,
                item_count=len(response_data),
            )
        else:
            logger.debug(
                "Processing API response",
                endpoint=schema.endpoint.value,
                response_type=type(response_data).__name__,
            )
        if schema.is_pagination and schema.pagination_schema:
            if isinstance(response_data, dict) and "data" in response_data:
                try:
                    processed_items = [
                        schema.out_schema_default.model_validate(item)
                        for item in response_data["data"]
                    ]

                    paginated_response = {
                        "size": response_data.get("size"),
                        "page": response_data.get("page"),
                        "pages": response_data.get("pages", 1000),
                        "count": response_data.get("count", 1000000),
                        "data": processed_items,
                    }
                    return schema.pagination_schema.model_validate(paginated_response)
                except ValidationError as e:
                    logger.error(
                        f"Validation error in pagination schema: {str(e)[:1000]}",
                        extra={
                            "endpoint": schema.endpoint.value,
                            "error": str(e)[:1000],
                        },
                    )
                    raise BadRequestProblem(detail="Validation error in data from API")

        if schema.endpoint in (Endpoint.HISTORY_BY_VIN, Endpoint.HISTORY_BY_ID):
            response_data = response_data["data"]
        if schema.endpoint == Endpoint.LOT_BY_ID_WEB and isinstance(
            response_data, list
        ):
            if len(response_data) == 0:
                raise NotFoundProblem("Lot not found")
            if len(response_data) == 1:
                response_data = response_data[0]
        try:
            if isinstance(response_data, list):
                items = [
                    schema.out_schema_default.model_validate(item)
                    for item in response_data
                ]
                return items[0] if len(items) == 1 else items

            return schema.out_schema_default.model_validate(response_data)
        except ValidationError as e:
            logger.error(
                f"Validation error in schema: {str(e)[:1000]}",
                extra={
                    "endpoint": schema.endpoint.value,
                    "schema": schema.out_schema_default.__name__,
                    "error": str(e)[:1000],
                },
            )
            raise BadRequestProblem(detail="Validation error in data from API")
