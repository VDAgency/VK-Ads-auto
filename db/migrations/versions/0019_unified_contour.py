"""unified contour

Revision ID: 0019_unified_contour
Revises: 0018_key_requests
Create Date: 2027-01-02

Единая миграция блока «Единый контур» (spec 2027-01-02-unified-contour-design, §4 и §14а).

Почта клиентов приводится к нижнему регистру без пробелов по краям. Если после этого
две строки совпали бы, обе остаются как есть: их объединит оператор. Назад эта часть
не возвращается. Откат удаляет строки, которых старая схема не вмещает: запросы ключей
без анкеты или номера кабинета и чат вида `personal`.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0019_unified_contour"
down_revision: str | None = "0018_key_requests"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _datetime(name: str) -> sa.Column[sa.DateTime]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=True)


def _created_at() -> sa.Column[sa.DateTime]:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


def _tours_seen() -> sa.Column[sa.JSON]:
    return sa.Column("tours_seen", sa.JSON(), server_default=sa.text("'[]'"), nullable=False)


def upgrade() -> None:
    op.execute(
        """
        UPDATE client SET email = lower(trim(email))
        WHERE email IS NOT NULL AND email <> lower(trim(email))
          AND NOT EXISTS (
            SELECT 1 FROM client AS other
            WHERE other.account_id = client.account_id AND other.id <> client.id
              AND lower(trim(other.email)) = lower(trim(client.email))
          )
        """
    )

    with op.batch_alter_table("client") as batch:
        batch.add_column(sa.Column("tax_id", sa.String(length=16), nullable=True))
        batch.add_column(sa.Column("connection_method", sa.String(length=16), nullable=True))
        batch.add_column(
            sa.Column("connection_attempt", sa.Integer(), server_default="0", nullable=False)
        )
        batch.add_column(_datetime("archived_at"))
        batch.add_column(sa.Column("possible_duplicate_of_id", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("telegram_user_id", sa.BigInteger(), nullable=True))
        batch.add_column(sa.Column("telegram_link_hash", sa.String(length=64), nullable=True))
        batch.add_column(_datetime("telegram_link_expires_at"))
        batch.add_column(_datetime("email_confirmed_at"))
        batch.add_column(_datetime("links_valid_from"))
        batch.add_column(_datetime("login_link_sent_at"))
        batch.add_column(sa.Column("oauth_state_hash", sa.String(length=64), nullable=True))
        batch.add_column(_datetime("oauth_state_expires_at"))
        batch.add_column(_tours_seen())
        batch.create_foreign_key(
            "fk_client_possible_duplicate_of_id", "client", ["possible_duplicate_of_id"], ["id"]
        )
    op.create_index("ix_client_possible_duplicate_of_id", "client", ["possible_duplicate_of_id"])
    op.create_index(
        "uq_client_account_telegram_user", "client", ["account_id", "telegram_user_id"], unique=True
    )
    # Пароль до сих пор ставился только по ссылке, поэтому такие клиенты уже подтверждены.
    op.execute(
        "UPDATE client SET email_confirmed_at = CURRENT_TIMESTAMP "
        "WHERE password_hash IS NOT NULL AND email IS NOT NULL"
    )

    with op.batch_alter_table("operator") as batch:
        batch.add_column(sa.Column("email", sa.String(length=255), nullable=True))
        batch.add_column(sa.Column("email_pending", sa.String(length=255), nullable=True))
        batch.add_column(sa.Column("password_reset_hash", sa.String(length=64), nullable=True))
        batch.add_column(_datetime("password_reset_expires_at"))
        batch.add_column(_tours_seen())
    op.create_index("uq_operator_account_email", "operator", ["account_id", "email"], unique=True)

    with op.batch_alter_table("integration_config") as batch:
        batch.add_column(
            sa.Column(
                "default_connection_method",
                sa.String(length=16),
                server_default="kotbot",
                nullable=False,
            )
        )
    op.create_index(
        "uq_integration_config_account", "integration_config", ["account_id"], unique=True
    )

    op.create_table(
        "client_material",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("account_id", sa.Integer(), sa.ForeignKey("account.id"), nullable=False),
        sa.Column("client_id", sa.Integer(), sa.ForeignKey("client.id"), nullable=False),
        sa.Column("brief_id", sa.Integer(), sa.ForeignKey("brief.id"), nullable=True),
        sa.Column("media_type", sa.String(length=16), nullable=False),
        sa.Column("file_path", sa.String(length=500), nullable=False),
        sa.Column("original_name", sa.String(length=255), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        _created_at(),
    )
    op.create_index("ix_client_material_account_id", "client_material", ["account_id"])
    op.create_index("ix_client_material_client_id", "client_material", ["client_id"])
    op.create_index("ix_client_material_brief_id", "client_material", ["brief_id"])

    with op.batch_alter_table("creative") as batch:
        batch.add_column(sa.Column("material_id", sa.Integer(), nullable=True))
        batch.create_foreign_key(
            "fk_creative_material_id", "client_material", ["material_id"], ["id"]
        )
    op.create_index("ix_creative_material_id", "creative", ["material_id"])

    op.create_table(
        "client_notification",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("account_id", sa.Integer(), sa.ForeignKey("account.id"), nullable=False),
        sa.Column("client_id", sa.Integer(), sa.ForeignKey("client.id"), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("entity_id", sa.Integer(), nullable=False),
        sa.Column("channel", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("last_error", sa.String(length=255), nullable=True),
        _created_at(),
        sa.UniqueConstraint(
            "account_id", "client_id", "kind", "entity_id", name="uq_client_notification_event"
        ),
    )
    op.create_index("ix_client_notification_account_id", "client_notification", ["account_id"])
    op.create_index("ix_client_notification_client_id", "client_notification", ["client_id"])

    with op.batch_alter_table("key_request") as batch:
        batch.alter_column("brief_id", existing_type=sa.Integer(), nullable=True)
        batch.alter_column("cabinet_ref", existing_type=sa.String(length=128), nullable=True)
        batch.add_column(sa.Column("cabinet_title", sa.String(length=255), nullable=True))
        batch.add_column(_datetime("warned_at"))
        batch.add_column(_datetime("repeated_at"))

    op.drop_index("uq_kotbot_chat_account", table_name="kotbot_chat")
    with op.batch_alter_table("kotbot_chat") as batch:
        batch.add_column(
            sa.Column("kind", sa.String(length=16), server_default="community", nullable=False)
        )
        batch.alter_column("token_encrypted", existing_type=sa.Text(), nullable=True)
        batch.alter_column("community_id", existing_type=sa.String(length=64), nullable=True)
    op.create_index(
        "uq_kotbot_chat_account_kind", "kotbot_chat", ["account_id", "kind"], unique=True
    )

    with op.batch_alter_table("discount") as batch:
        batch.add_column(_datetime("applied_at"))


def downgrade() -> None:
    with op.batch_alter_table("discount") as batch:
        batch.drop_column("applied_at")

    op.execute("DELETE FROM kotbot_chat WHERE kind <> 'community'")
    op.drop_index("uq_kotbot_chat_account_kind", table_name="kotbot_chat")
    with op.batch_alter_table("kotbot_chat") as batch:
        batch.alter_column("community_id", existing_type=sa.String(length=64), nullable=False)
        batch.alter_column("token_encrypted", existing_type=sa.Text(), nullable=False)
        batch.drop_column("kind")
    op.create_index("uq_kotbot_chat_account", "kotbot_chat", ["account_id"], unique=True)

    op.execute("DELETE FROM key_request WHERE brief_id IS NULL OR cabinet_ref IS NULL")
    with op.batch_alter_table("key_request") as batch:
        batch.drop_column("repeated_at")
        batch.drop_column("warned_at")
        batch.drop_column("cabinet_title")
        batch.alter_column("cabinet_ref", existing_type=sa.String(length=128), nullable=False)
        batch.alter_column("brief_id", existing_type=sa.Integer(), nullable=False)

    op.drop_table("client_notification")

    op.drop_index("ix_creative_material_id", table_name="creative")
    with op.batch_alter_table("creative") as batch:
        batch.drop_constraint("fk_creative_material_id", type_="foreignkey")
        batch.drop_column("material_id")
    op.drop_table("client_material")

    op.drop_index("uq_integration_config_account", table_name="integration_config")
    with op.batch_alter_table("integration_config") as batch:
        batch.drop_column("default_connection_method")

    op.drop_index("uq_operator_account_email", table_name="operator")
    with op.batch_alter_table("operator") as batch:
        for name in (
            "tours_seen",
            "password_reset_expires_at",
            "password_reset_hash",
            "email_pending",
            "email",
        ):
            batch.drop_column(name)

    op.drop_index("uq_client_account_telegram_user", table_name="client")
    op.drop_index("ix_client_possible_duplicate_of_id", table_name="client")
    with op.batch_alter_table("client") as batch:
        batch.drop_constraint("fk_client_possible_duplicate_of_id", type_="foreignkey")
        for name in (
            "tours_seen",
            "oauth_state_expires_at",
            "oauth_state_hash",
            "login_link_sent_at",
            "links_valid_from",
            "email_confirmed_at",
            "telegram_link_expires_at",
            "telegram_link_hash",
            "telegram_user_id",
            "possible_duplicate_of_id",
            "archived_at",
            "connection_attempt",
            "connection_method",
            "tax_id",
        ):
            batch.drop_column(name)
