from sqlalchemy.ext.asyncio import AsyncSession

from database.crud.base import BaseService
from database.models.document import Document


class DocumentService(BaseService[Document]):
    def __init__(self, session: AsyncSession):
        super().__init__(Document, session)
