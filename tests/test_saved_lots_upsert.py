import asyncio
from datetime import datetime, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import aws_lambda_functions.lots_seo_lambda_handler as lots_sync
import aws_lambda_functions.saved_lots_upsert as upsert
from auction_api.types.db_lot import DBDeleteLot, DBUpdateLot
from database.models import Base, SavedLots

OLD = datetime(2026, 10, 1, tzinfo=timezone.utc)
MID = datetime(2026, 10, 15, tzinfo=timezone.utc)
NEW = datetime(2026, 11, 1, tzinfo=timezone.utc)


@pytest.fixture
def db(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'lots.sqlite'}")
    session_factory = async_sessionmaker(
        engine, expire_on_commit=False, class_=AsyncSession
    )

    async def create_schema():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(create_schema())
    monkeypatch.setattr(upsert, "AsyncSessionLocal", session_factory)
    monkeypatch.setattr(lots_sync, "AsyncSessionLocal", session_factory)
    yield engine, session_factory
    asyncio.run(engine.dispose())


def _rows(session_factory) -> dict[tuple[str, int], SavedLots]:
    async def fetch():
        async with session_factory() as session:
            rows = (await session.execute(select(SavedLots))).scalars().all()
            return {(row.lot_id, row.site): row for row in rows}

    return asyncio.run(fetch())


def _deleted(lot_id: int, site: int, at: datetime) -> DBDeleteLot:
    return DBDeleteLot(id="x", lot_id=lot_id, site=site, created_at=OLD, updated_at=at)


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def test_save_lots_inserts_and_skips_stale_updates(db):
    engine, session_factory = db
    fresh = DBUpdateLot(lot_id=1, site=1, vin="NEW", updated_at=NEW)
    stale = DBUpdateLot(lot_id=1, site=1, vin="OLD", updated_at=OLD)

    assert asyncio.run(upsert.save_lots([fresh], engine=engine)) == 1
    assert asyncio.run(upsert.save_lots([stale], engine=engine)) == 0

    row = _rows(session_factory)[("1", 1)]
    assert row.vin == "NEW"
    assert row.is_deleted is False


def test_newer_update_clears_is_deleted_after_the_event_left_the_window(db):
    engine, session_factory = db
    key = ("2", 2)
    asyncio.run(
        upsert.save_lots([DBUpdateLot(lot_id=2, site=2, updated_at=OLD)], engine=engine)
    )
    _, marked = asyncio.run(lots_sync._mark_deleted_lots([_deleted(2, 2, MID)]))
    assert marked == 1
    assert _rows(session_factory)[key].is_deleted is True

    later = DBUpdateLot(lot_id=2, site=2, vin="AGAIN", updated_at=NEW)
    assert asyncio.run(upsert.save_lots([later], engine=engine)) == 1
    row = _rows(session_factory)[key]
    assert (row.is_deleted, row.vin, row.deleted_at) == (False, "AGAIN", None)


def test_marking_deleted_keeps_the_feed_timestamp(db):
    engine, session_factory = db
    asyncio.run(
        upsert.save_lots([DBUpdateLot(lot_id=3, site=1, updated_at=OLD)], engine=engine)
    )

    asyncio.run(lots_sync._mark_deleted_lots([_deleted(3, 1, MID)]))

    row = _rows(session_factory)[("3", 1)]
    assert row.is_deleted is True
    assert _as_utc(row.updated_at) == OLD


def test_delete_event_older_than_the_row_is_ignored(db):
    engine, session_factory = db
    asyncio.run(
        upsert.save_lots([DBUpdateLot(lot_id=4, site=1, updated_at=NEW)], engine=engine)
    )

    _, marked = asyncio.run(lots_sync._mark_deleted_lots([_deleted(4, 1, MID)]))

    assert marked == 0
    assert _rows(session_factory)[("4", 1)].is_deleted is False


def test_newest_delete_event_wins():
    times = lots_sync._delete_times([_deleted(5, 1, NEW), _deleted(5, 1, OLD)])

    assert times == {("5", 1): NEW}


def test_update_older_than_this_runs_delete_event_is_skipped(db):
    engine, session_factory = db
    asyncio.run(
        upsert.save_lots([DBUpdateLot(lot_id=6, site=1, updated_at=OLD)], engine=engine)
    )
    deleted_at_by_key, _ = asyncio.run(
        lots_sync._mark_deleted_lots([_deleted(6, 1, MID)])
    )

    stale = DBUpdateLot(lot_id=6, site=1, vin="STALE", updated_at=OLD)
    asyncio.run(upsert.save_lots([stale], deleted_at_by_key, engine=engine))

    assert _rows(session_factory)[("6", 1)].is_deleted is True


def test_update_as_old_as_the_delete_event_revives_the_lot(db):
    engine, session_factory = db
    asyncio.run(
        upsert.save_lots([DBUpdateLot(lot_id=7, site=1, updated_at=MID)], engine=engine)
    )
    deleted_at_by_key, _ = asyncio.run(
        lots_sync._mark_deleted_lots([_deleted(7, 1, MID)])
    )

    same_age = DBUpdateLot(lot_id=7, site=1, vin="BACK", updated_at=MID)
    asyncio.run(upsert.save_lots([same_age], deleted_at_by_key, engine=engine))

    row = _rows(session_factory)[("7", 1)]
    assert (row.is_deleted, row.vin) == (False, "BACK")


def test_verify_clears_is_deleted_with_an_unchanged_timestamp(db):
    engine, session_factory = db
    asyncio.run(
        upsert.save_lots(
            [DBUpdateLot(lot_id=8, site=1, vin="KEEP", updated_at=MID)], engine=engine
        )
    )
    asyncio.run(lots_sync._mark_deleted_lots([_deleted(8, 1, NEW)]))
    assert _rows(session_factory)[("8", 1)].is_deleted is True

    unchanged = DBUpdateLot(lot_id=8, site=1, vin="IGNORED", updated_at=MID)
    asyncio.run(upsert.save_lots([unchanged], engine=engine, undelete=True))

    row = _rows(session_factory)[("8", 1)]
    assert (row.is_deleted, row.deleted_at, row.vin) == (False, None, "KEEP")


def test_verify_copies_newer_feed_columns(db):
    engine, session_factory = db
    asyncio.run(
        upsert.save_lots(
            [DBUpdateLot(lot_id=9, site=1, vin="OLD", updated_at=OLD)], engine=engine
        )
    )

    newer = DBUpdateLot(lot_id=9, site=1, vin="NEW", updated_at=NEW)
    asyncio.run(upsert.save_lots([newer], engine=engine, undelete=True))

    assert _rows(session_factory)[("9", 1)].vin == "NEW"


def test_postgres_merges_clear_is_deleted():
    assert "is_deleted IS FALSE" not in upsert._MERGE_SQL
    assert '"is_deleted" = FALSE' in upsert._MERGE_SQL
    assert "EXCLUDED.updated_at >=" in upsert._MERGE_REVIVE_SQL
    assert '"saved_lots".is_deleted IS TRUE OR' in upsert._MERGE_UNDELETE_SQL
    with pytest.raises(ValueError):
        upsert._merge_sql(True, undelete=True)
