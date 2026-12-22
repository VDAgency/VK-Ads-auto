"""key_requests

Revision ID: 0018_key_requests
Revises: 0017_brief_object_id
Create Date: 2026-12-22

Запрос пары ключей кабинета клиента через чат kotbot (spec
2026-12-22-kotbot-key-requests): таблицы `kotbot_chat` и `key_request`, а также
собственная пара ключей и срок токена у `ad_account`. Все секреты — шифротекст.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0018_key_requests"
down_revision: str | None = "0017_brief_object_id"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("ad_account", sa.Column("oauth_client_id_encrypted", sa.Text(), nullable=True))
    op.add_column(
        "ad_account", sa.Column("oauth_client_secret_encrypted", sa.Text(), nullable=True)
    )
    op.add_column(
        "ad_account", sa.Column("token_expires_at", sa.DateTime(timezone=True), nullable=True)
    )

    op.create_table(
        "kotbot_chat",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("account_id", sa.Integer(), sa.ForeignKey("account.id"), nullable=False),
        sa.Column("token_encrypted", sa.Text(), nullable=False),
        sa.Column("community_id", sa.String(length=64), nullable=False),
        sa.Column("community_name", sa.String(length=255), nullable=False),
        sa.Column("peer_id", sa.BigInteger(), nullable=True),
        sa.Column("peer_title", sa.String(length=255), nullable=True),
        sa.Column("last_seen_cmid", sa.Integer(), nullable=False),
        sa.Column("stuck_polls", sa.Integer(), nullable=False),
        sa.Column("last_error", sa.String(length=255), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index("ix_kotbot_chat_account_id", "kotbot_chat", ["account_id"])
    op.create_index("uq_kotbot_chat_account", "kotbot_chat", ["account_id"], unique=True)

    op.create_table(
        "key_request",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("account_id", sa.Integer(), sa.ForeignKey("account.id"), nullable=False),
        sa.Column("client_id", sa.Integer(), sa.ForeignKey("client.id"), nullable=False),
        sa.Column("brief_id", sa.Integer(), sa.ForeignKey("brief.id"), nullable=False),
        sa.Column("cabinet_ref", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("channel", sa.String(length=16), nullable=False),
        sa.Column("message_text", sa.Text(), nullable=False),
        sa.Column("random_id", sa.Integer(), nullable=False),
        sa.Column("sent_cmid", sa.Integer(), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_reminded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("found_external_id", sa.String(length=64), nullable=True),
        sa.Column("found_title", sa.String(length=255), nullable=True),
        sa.Column("credentials_encrypted", sa.Text(), nullable=True),
        sa.Column("ad_account_id", sa.Integer(), sa.ForeignKey("ad_account.id"), nullable=True),
        sa.Column("last_error", sa.String(length=255), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_key_request_account_id", "key_request", ["account_id"])
    op.create_index("ix_key_request_client_id", "key_request", ["client_id"])
    op.create_index("ix_key_request_brief_id", "key_request", ["brief_id"])
    op.create_index("ix_key_request_tenant", "key_request", ["account_id", "status"])


def downgrade() -> None:
    op.drop_table("key_request")
    op.drop_table("kotbot_chat")
    op.drop_column("ad_account", "token_expires_at")
    op.drop_column("ad_account", "oauth_client_secret_encrypted")
    op.drop_column("ad_account", "oauth_client_id_encrypted")
