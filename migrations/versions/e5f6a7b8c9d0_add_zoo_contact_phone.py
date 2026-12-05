"""Add contact_phone column to zoos table for Establishment Profile & Visitor Park Info."""

from alembic import op
import sqlalchemy as sa


revision = "e5f6a7b8c9d0"
down_revision = "d4e5f6a7b8c9"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("zoos") as batch_op:
        batch_op.add_column(sa.Column("contact_phone", sa.String(length=40), nullable=True))

    op.execute(
        """
        UPDATE zoos
        SET contact_phone = COALESCE(
            (
                SELECT NULLIF(NULLIF(TRIM(er.establishment_contact_phone), ''), 'None')
                FROM establishment_registrations er
                WHERE er.zoo_id = zoos.id
                ORDER BY CASE WHEN er.status = 'approved' THEN 0 ELSE 1 END, er.id DESC
                LIMIT 1
            ),
            (
                SELECT NULLIF(NULLIF(TRIM(u.phone), ''), 'None')
                FROM users u
                WHERE u.zoo_id = zoos.id AND u.role = 'zoo_admin'
                ORDER BY u.id ASC
                LIMIT 1
            )
        )
        WHERE contact_phone IS NULL
        """
    )


def downgrade():
    with op.batch_alter_table("zoos") as batch_op:
        batch_op.drop_column("contact_phone")
