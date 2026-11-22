from sqlalchemy.ext.asyncio import AsyncSession

from database.crud.base import BaseService
from database.models.status import Status


class StatusService(BaseService[Status]):
    def __init__(self, session: AsyncSession):
        super().__init__(Status, session)
