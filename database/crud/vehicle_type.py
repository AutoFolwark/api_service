from sqlalchemy.ext.asyncio import AsyncSession

from database.crud.base import BaseService
from database.models import VehicleType


class VehicleTypeService(BaseService[VehicleType]):
    def __init__(self, session: AsyncSession):
        super().__init__(VehicleType, session)
