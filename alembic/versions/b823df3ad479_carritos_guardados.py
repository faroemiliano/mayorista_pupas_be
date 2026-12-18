"""Guardar la selección de compra por cuenta sin reservar stock."""
from alembic import op
import sqlalchemy as sa

revision = "b823df3ad479"
down_revision = "a82d73b04cf1"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "carritos_guardados",
        sa.Column("usuario_id", sa.Integer(), sa.ForeignKey("usuarios.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("items", sa.JSON(), nullable=False),
    )


def downgrade():
    op.drop_table("carritos_guardados")
