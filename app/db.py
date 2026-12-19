"""Database engine and session management."""

from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings


class Base(DeclarativeBase):
    pass


@lru_cache
def get_engine() -> Engine:
    return create_engine(get_settings().database_url, pool_pre_ping=True, pool_size=5)


@lru_cache
def get_sessionmaker() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(), expire_on_commit=False)


def get_session() -> Iterator[Session]:
    with get_sessionmaker()() as session:
        yield session


def ping() -> bool:
    try:
        with get_engine().connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


ALEMBIC_INI = Path(__file__).resolve().parent.parent / "alembic.ini"


@lru_cache
def _script_directory():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    return ScriptDirectory.from_config(Config(str(ALEMBIC_INI)))


def migration_head() -> str | None:
    return _script_directory().get_current_head()


def schema_state(current: str | None) -> str:
    """'current' | 'behind' (pending migrations) | 'ahead' (newer release migrated; rollback)."""
    head = migration_head()
    if current == head:
        return "current"
    known = {rev.revision for rev in _script_directory().walk_revisions()}
    if current is None or current in known:
        return "behind"
    # Unknown revision => written by a newer release. Migrations are expand/contract, so an older
    # build keeps working; this is exactly the state right after an automatic rollback.
    return "ahead"


def migration_current() -> str | None:
    try:
        with get_engine().connect() as conn:
            return conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
    except Exception:
        return None
