from sqlalchemy.ext.asyncio import AsyncSession

from database.crud.base import BaseService
from database.models.transmission import Transmission


class TransmissionService(BaseService[Transmission]):
    def __init__(self, session: AsyncSession):
        super().__init__(Transmission, session)
