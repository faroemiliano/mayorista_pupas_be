"""Cola de compras de la tienda con consentimiento para Meta."""
from alembic import op
import sqlalchemy as sa

revision = "c934ea4be580"
down_revision = "b823df3ad479"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "compras_meta",
        sa.Column("pedido_id", sa.Integer(), sa.ForeignKey("pedidos.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("datos", sa.JSON(), nullable=False),
        sa.Column("creado", sa.BigInteger(), nullable=False),
        sa.Column("pagado", sa.BigInteger()),
        sa.Column("proximo", sa.BigInteger()),
        sa.Column("intentos", sa.Integer(), nullable=False),
    )
    op.create_index("ix_compras_meta_proximo", "compras_meta", ["proximo"])


def downgrade():
    op.drop_table("compras_meta")
