"""The API says at startup when its database is behind its code."""

from sqlalchemy import text

from app.core.migrations import database_warning


async def test_an_up_to_date_database_raises_no_warning(db_session):
    assert await database_warning(await db_session.connection()) is None


async def test_a_database_behind_the_code_says_how_to_catch_up(db_session):
    connection = await db_session.connection()
    await connection.execute(text("UPDATE alembic_version SET version_num = :old"), {"old": first_revision()})

    warning = await database_warning(connection)

    assert warning is not None
    assert "behind" in warning and "alembic upgrade head" in warning


async def test_a_database_never_migrated_is_behind_too(db_session):
    connection = await db_session.connection()
    await connection.execute(text("DELETE FROM alembic_version"))

    assert "alembic upgrade head" in (await database_warning(connection) or "")


async def test_a_database_newer_than_the_code_is_told_apart(db_session):
    connection = await db_session.connection()
    await connection.execute(text("UPDATE alembic_version SET version_num = 'ffffffffffff'"))

    warning = await database_warning(connection)

    assert warning is not None and "unknown to this code" in warning


def first_revision() -> str:
    from app.core.migrations import migration_scripts

    return migration_scripts().get_base()
