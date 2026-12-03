import asyncio
import logging
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
from sqlalchemy.orm import DeclarativeBase, Session
from typing import AsyncGenerator
from backend.core.config import settings

logger = logging.getLogger("backend.database")

class Base(DeclarativeBase):
    pass

db_url = settings.DATABASE_URL
# Automatically adapt Supabase pooler from session mode (port 5432, max 15 clients) to transaction mode (port 6543)
if "pooler.supabase.com:5432" in db_url:
    db_url = db_url.replace("pooler.supabase.com:5432", "pooler.supabase.com:6543")

if db_url.startswith("sqlite"):
    connect_args = {"check_same_thread": False, "timeout": 30}
else:
    connect_args = {"timeout": 15, "command_timeout": 15}
    db_url_lower = db_url.lower()
    if (
        "pooler.supabase.com" in db_url_lower
        or ":6543" in db_url_lower
        or "pgbouncer=true" in db_url_lower
    ):
        connect_args["statement_cache_size"] = 0

engine_kwargs = {
    "echo": False,
    "future": True,
    "connect_args": connect_args
}
if not db_url.startswith("sqlite"):
    engine_kwargs.update({
        "pool_pre_ping": True,
        "pool_size": 10,
        "max_overflow": 5,
        "pool_recycle": 300,
        "pool_timeout": 15,
        "isolation_level": "READ COMMITTED"
    })

engine = create_async_engine(
    db_url,
    **engine_kwargs
)

async_session_maker = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False
)

async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with async_session_maker() as session:
        try:
            yield session
        finally:
            await session.close()

async def init_db():
    """
    Initialize database schema. In development/test environments without full migration
    execution, Base.metadata.create_all creates any missing tables.
    In production and staging environments, DDL schema management is strictly managed by Alembic.
    """
    if getattr(settings, "ENVIRONMENT", "") in {"production", "staging"}:
        logger.info("Managed environment detected: Skipping automatic DDL schema creation. Alembic manages the schema.")
        return
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
