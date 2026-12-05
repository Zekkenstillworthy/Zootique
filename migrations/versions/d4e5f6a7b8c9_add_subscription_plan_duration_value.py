"""Add duration_value column to subscription_plans for days/weeks/months plans."""

from alembic import op
import sqlalchemy as sa


revision = "d4e5f6a7b8c9"
down_revision = "c2d3e4f5a6b7"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("subscription_plans") as batch_op:
        batch_op.add_column(
            sa.Column("duration_value", sa.Integer(), nullable=False, server_default="1")
        )
    op.execute(
        "UPDATE subscription_plans SET duration_value = 1 WHERE duration_value IS NULL"
    )
    with op.batch_alter_table("subscription_plans") as batch_op:
        batch_op.alter_column("duration_value", server_default=None)


def downgrade():
    with op.batch_alter_table("subscription_plans") as batch_op:
        batch_op.drop_column("duration_value")
