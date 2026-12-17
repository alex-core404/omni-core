"""Add reactions table.

Revision ID: af1ce01ff314
Revises: d2fe9905f72b
Create Date: 2026-10-23 18:19:20.558662
"""

from alembic import op
import sqlalchemy as sa


revision = "af1ce01ff314"
down_revision = "d2fe9905f72b"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table("reactions"):
        # Some installs already have this table outside Alembic.
        columns = {column["name"] for column in inspector.get_columns("reactions")}
        if not {"id", "message_id", "user_email", "emoji"}.issubset(columns):
            raise RuntimeError("Existing reactions table has an unexpected schema.")
    else:
        op.create_table(
            "reactions",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("message_id", sa.Integer(), nullable=False),
            sa.Column("user_email", sa.String(), nullable=False),
            sa.Column("emoji", sa.String(), nullable=False),
            sa.ForeignKeyConstraint(["message_id"], ["messages.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
    indexes = {index["name"] for index in inspector.get_indexes("reactions")}
    if "ix_reactions_id" not in indexes:
        op.create_index(op.f("ix_reactions_id"), "reactions", ["id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_reactions_id"), table_name="reactions")
    op.drop_table("reactions")
