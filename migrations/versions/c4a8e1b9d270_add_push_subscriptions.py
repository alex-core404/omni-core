"""add push subscriptions

Revision ID: c4a8e1b9d270
Revises: d2fe9905f72b
Create Date: 2026-11-23 01:25:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c4a8e1b9d270"
down_revision: Union[str, Sequence[str], None] = "d2fe9905f72b"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    table = "push_subscriptions"
    if inspector.has_table(table):
        # Preserve subscriptions created when push was deployed separately.
        columns = {column["name"] for column in inspector.get_columns(table)}
        if not {"id", "user_email", "endpoint", "p256dh", "auth"}.issubset(columns):
            raise RuntimeError("Existing push_subscriptions table has an unexpected schema.")
        endpoints = inspector.get_unique_constraints(table)
        if not any(constraint["column_names"] == ["endpoint"] for constraint in endpoints):
            indexes = inspector.get_indexes(table)
            if not any(index["unique"] and index["column_names"] == ["endpoint"] for index in indexes):
                with op.batch_alter_table(table) as batch:
                    batch.create_unique_constraint("uq_push_subscriptions_endpoint", ["endpoint"])
    else:
        op.create_table(
            table,
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("user_email", sa.String(), nullable=True),
            sa.Column("endpoint", sa.Text(), nullable=True),
            sa.Column("p256dh", sa.Text(), nullable=True),
            sa.Column("auth", sa.Text(), nullable=True),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("endpoint"),
        )
    indexes = {index["name"] for index in inspector.get_indexes(table)}
    for column in ("id", "user_email"):
        name = f"ix_push_subscriptions_{column}"
        if name not in indexes:
            op.create_index(op.f(name), table, [column], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_push_subscriptions_user_email"), table_name="push_subscriptions")
    op.drop_index(op.f("ix_push_subscriptions_id"), table_name="push_subscriptions")
    op.drop_table("push_subscriptions")
