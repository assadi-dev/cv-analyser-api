"""
Tells whether the database follows the code.

The API starts and /health answers "ok" with an outdated schema, then every page
fails: the startup says it instead.
"""

from pathlib import Path

from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy.ext.asyncio import AsyncConnection

ROOT = Path(__file__).resolve().parents[2]


def migration_scripts() -> ScriptDirectory:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    return ScriptDirectory.from_config(config)


async def database_warning(connection: AsyncConnection) -> str | None:
    """None when the database is at the latest migration, else what to do."""
    current = set(
        await connection.run_sync(lambda sync: MigrationContext.configure(sync).get_current_heads())
    )
    scripts = migration_scripts()
    heads = set(scripts.get_heads())
    if current == heads:
        return None

    known = {revision.revision for revision in scripts.walk_revisions()}
    if current - known:
        return (
            f"Database is at a migration unknown to this code ({', '.join(sorted(current - known))}): "
            "update the code."
        )
    return (
        f"Database is behind the code ({', '.join(sorted(current)) or 'never migrated'} "
        f"instead of {', '.join(sorted(heads))}): run `alembic upgrade head`."
    )
