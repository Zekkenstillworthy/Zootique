"""Add catalog_type and guest_rules columns to services table."""

from alembic import op
import sqlalchemy as sa


revision = "a2b3c4d5e6f7"
down_revision = "f6a7b8c9d0e1"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("services") as batch_op:
        batch_op.add_column(
            sa.Column(
                "catalog_type",
                sa.String(length=20),
                nullable=False,
                server_default="service",
            )
        )
        batch_op.add_column(sa.Column("guest_rules", sa.JSON(), nullable=True))


def downgrade():
    with op.batch_alter_table("services") as batch_op:
        batch_op.drop_column("guest_rules")
        batch_op.drop_column("catalog_type")
