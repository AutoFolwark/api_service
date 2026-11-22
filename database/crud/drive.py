from sqlalchemy.ext.asyncio import AsyncSession

from database.crud.base import BaseService
from database.models.drive import Drive


class DriveService(BaseService[Drive]):
    def __init__(self, session: AsyncSession):
        super().__init__(Drive, session)
