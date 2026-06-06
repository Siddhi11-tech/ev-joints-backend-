from typing import AsyncGenerator
from sqlalchemy.ext.asyncio import AsyncSession
from .engine import AsyncSessionLocal


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with AsyncSessionLocal() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        # session.close() is handled by the AsyncSessionLocal context manager on exit
