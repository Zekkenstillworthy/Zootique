"""Add bundle_id, booking_target, and service_id columns to promotions table."""

from alembic import op
import sqlalchemy as sa


revision = "f6a7b8c9d0e1"
down_revision = "e5f6a7b8c9d0"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("promotions") as batch_op:
        batch_op.add_column(sa.Column("bundle_id", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("booking_target", sa.String(length=160), nullable=True))
        batch_op.add_column(sa.Column("service_id", sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            "fk_promotions_bundle_id_booking_bundles",
            "booking_bundles",
            ["bundle_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_foreign_key(
            "fk_promotions_service_id_services",
            "services",
            ["service_id"],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade():
    with op.batch_alter_table("promotions") as batch_op:
        batch_op.drop_constraint("fk_promotions_service_id_services", type_="foreignkey")
        batch_op.drop_constraint("fk_promotions_bundle_id_booking_bundles", type_="foreignkey")
        batch_op.drop_column("service_id")
        batch_op.drop_column("booking_target")
        batch_op.drop_column("bundle_id")
