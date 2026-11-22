from sqlalchemy.ext.asyncio import AsyncSession

from database.crud.base import BaseService
from database.models import Damage


class DamageService(BaseService[Damage]):
    def __init__(self, session: AsyncSession):
        super().__init__(Damage, session)
