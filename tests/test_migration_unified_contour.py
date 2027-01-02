"""Миграция 0019 вперёд и назад с данными (AC38).

Здесь SQLite: проверяются перенос данных и обратимость. Специфику PostgreSQL
проверяет отдельный прогон alembic на живой базе перед выкаткой.
"""

from __future__ import annotations

import importlib
import pkgutil
from types import ModuleType
from typing import Any

import pytest
from alembic.ddl.sqlite import SQLiteImpl
from alembic.migration import MigrationContext
from alembic.operations import Operations
from db import models  # noqa: F401 -- регистрирует модели в Base.metadata
from db.base import Base
from db.migrations import versions
from sqlalchemy import Connection, create_engine, inspect, text


def _migrations() -> list[ModuleType]:
    names = sorted(item.name for item in pkgutil.iter_modules(versions.__path__))
    return [importlib.import_module(f"{versions.__name__}.{name}") for name in names]


def _columns(connection: Connection) -> dict[str, set[str]]:
    inspector = inspect(connection)
    return {
        table: {column["name"] for column in inspector.get_columns(table)}
        for table in inspector.get_table_names()
    }


_SEED = (
    "INSERT INTO account (id, name) VALUES (2, 'b')",
    "INSERT INTO operator (id, account_id, telegram_id) VALUES (1, 1, 555)",
    "INSERT INTO client (id, account_id, email, is_self, password_hash) VALUES "
    "(1, 1, ' One@Example.com ', false, 'x'), "
    "(2, 1, 'Two@example.com', false, NULL), (3, 1, 'two@example.com', false, NULL), "
    "(4, 2, 'ONE@example.com', false, NULL), (5, 1, NULL, false, NULL)",
    "INSERT INTO brief (id, account_id, client_id, variant, status, source, payload) VALUES "
    "(1, 1, 1, 'individual', 'received', 'web', '{}')",
    "INSERT INTO key_request (id, account_id, client_id, brief_id, cabinet_ref, status, channel, "
    "message_text, random_id) VALUES (1, 1, 1, 1, '111', 'sent', 'manual', 't', 1)",
    "INSERT INTO kotbot_chat (id, account_id, token_encrypted, community_id, community_name, "
    "last_seen_cmid, stuck_polls) VALUES (1, 1, 'enc', '5', 'c', 0, 0)",
)

_NEW_ROWS = (
    "INSERT INTO key_request (id, account_id, client_id, status, channel, message_text, random_id)"
    " VALUES (2, 1, 1, 'creating', 'vk_personal', '', 2)",
    "INSERT INTO kotbot_chat (id, account_id, kind, community_name, last_seen_cmid, stuck_polls)"
    " VALUES (2, 1, 'personal', '', 0, 0)",
    "INSERT INTO client_material (id, account_id, client_id, media_type, file_path, original_name,"
    " size_bytes) VALUES (1, 1, 1, 'photo', 'p', 'n', 1)",
    "INSERT INTO client_notification (id, account_id, client_id, kind, entity_id, channel, status,"
    " attempts) VALUES (1, 1, 1, 'brief_received', 1, 'email', 'sent', 1)",
)


def test_upgrade_and_downgrade_keep_data(monkeypatch: pytest.MonkeyPatch) -> None:
    *previous, target = _migrations()
    assert target.revision == "0019_unified_contour"
    assert target.down_revision == previous[-1].revision

    engine = create_engine("sqlite://")
    with engine.connect() as connection:
        context = MigrationContext.configure(connection)
        with Operations.context(context):
            # Старые миграции добавляют внешние ключи через ALTER, SQLite этого не умеет.
            with monkeypatch.context() as patch:
                patch.setattr(SQLiteImpl, "add_constraint", lambda *_: None)
                for migration in previous:
                    migration.upgrade()
            for statement in _SEED:
                connection.execute(text(statement))
            before = _columns(connection)

            target.upgrade()

            expected = {name: set(t.columns.keys()) for name, t in Base.metadata.tables.items()}
            assert _columns(connection) == expected
            emails: dict[int, Any] = {
                row.id: row.email
                for row in connection.execute(text("SELECT id, email FROM client"))
            }
            # Пара 2 и 3 конфликтует и остаётся как была, чужой тенант не мешает.
            assert emails == {
                1: "one@example.com",
                2: "Two@example.com",
                3: "two@example.com",
                4: "one@example.com",
                5: None,
            }
            confirmed = connection.execute(
                text("SELECT id FROM client WHERE email_confirmed_at IS NOT NULL")
            )
            assert [row.id for row in confirmed] == [1]
            row = connection.execute(
                text("SELECT tours_seen, connection_attempt FROM client WHERE id = 1")
            ).one()
            assert tuple(row) == ("[]", 0)
            for statement in _NEW_ROWS:
                connection.execute(text(statement))

            target.downgrade()

            assert _columns(connection) == before
            for table in ("key_request", "kotbot_chat"):
                ids = connection.execute(text(f"SELECT id FROM {table}")).scalars().all()
                assert list(ids) == [1]
            assert connection.execute(text("SELECT count(*) FROM client")).scalar_one() == 5

            target.upgrade()
            assert _columns(connection) == expected
    engine.dispose()
