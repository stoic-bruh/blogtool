from __future__ import annotations

import subprocess
import sys

import pytest
from sqlalchemy import inspect, text

from tests.conftest import ALEMBIC_INI_PATH

EXPECTED_TABLES = {
    "clinics",
    "source_documents",
    "source_chunks",
    "content_plans",
    "plan_items",
    "posts",
    "post_versions",
    "jobs",
    "notifications",
    "publish_logs",
    "llm_usage",
}


def _run_alembic(*args: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "alembic", "-c", str(ALEMBIC_INI_PATH), *args],
        env=env,
        cwd=str(ALEMBIC_INI_PATH.parent),
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.usefixtures("db_engine")
def test_migrations_upgrade_downgrade_and_reupgrade(
    db_engine: object,
    migration_env: dict[str, str],
) -> None:
    """Verify migrations apply cleanly, roll back to base, and re-apply to head."""
    downgrade_base = _run_alembic("downgrade", "base", env=migration_env)
    assert downgrade_base.returncode == 0, downgrade_base.stderr

    upgrade_head = _run_alembic("upgrade", "head", env=migration_env)
    assert upgrade_head.returncode == 0, upgrade_head.stderr

    inspector = inspect(db_engine)
    tables_after_up = set(inspector.get_table_names())
    assert EXPECTED_TABLES.issubset(tables_after_up)

    with db_engine.connect() as conn:  # type: ignore[attr-defined]
        ext_row = conn.execute(
            text("SELECT extname FROM pg_extension WHERE extname = 'vector'")
        ).first()
        assert ext_row is not None

    downgrade_again = _run_alembic("downgrade", "base", env=migration_env)
    assert downgrade_again.returncode == 0, downgrade_again.stderr

    tables_after_down = set(inspect(db_engine).get_table_names())
    assert EXPECTED_TABLES.isdisjoint(tables_after_down)

    restore_head = _run_alembic("upgrade", "head", env=migration_env)
    assert restore_head.returncode == 0, restore_head.stderr
