"""Add message editing, deletion and idempotent sending."""

from alembic import op
import sqlalchemy as sa


revision = "6f8d23b17c4a"
down_revision = ("af1ce01ff314", "c4a8e1b9d270")
branch_labels = None
depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    columns = {column["name"] for column in inspector.get_columns("messages")}
    with op.batch_alter_table("messages") as batch:
        # Older installs may already have these fields added outside Alembic.
        if "reply_to_id" not in columns:
            batch.add_column(sa.Column("reply_to_id", sa.Integer(), nullable=True))
            batch.create_foreign_key("fk_messages_reply_to", "messages", ["reply_to_id"], ["id"], ondelete="SET NULL")
        if "chat_with" not in columns:
            batch.add_column(sa.Column("chat_with", sa.String(), nullable=True))
        batch.add_column(sa.Column("client_id", sa.String(36), nullable=True))
        batch.add_column(sa.Column("edited_at", sa.DateTime(timezone=True), nullable=True))
        if "deleted_at" not in columns:
            batch.add_column(sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True))
        batch.create_unique_constraint("uq_messages_sender_client_id", ["sender_email", "client_id"])
        batch.create_index("ix_messages_edited_at", ["edited_at"])
        batch.create_index("ix_messages_deleted_at", ["deleted_at"])
    reaction_indexes = {index["name"] for index in inspector.get_indexes("reactions")}
    if "ix_reactions_message_id" not in reaction_indexes:
        op.create_index("ix_reactions_message_id", "reactions", ["message_id"])


def downgrade():
    with op.batch_alter_table("messages") as batch:
        batch.drop_index("ix_messages_edited_at")
        batch.drop_index("ix_messages_deleted_at")
        batch.drop_constraint("uq_messages_sender_client_id", type_="unique")
        batch.drop_column("client_id")
        batch.drop_column("edited_at")
        # Keep deletion markers so a rollback does not restore erased messages.
