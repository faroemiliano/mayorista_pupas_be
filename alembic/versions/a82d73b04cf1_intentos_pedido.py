"""Identificar reintentos de compra por usuario."""
from alembic import op
import sqlalchemy as sa

revision = "a82d73b04cf1"
down_revision = "f41lm85qn908"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("pedidos", sa.Column("intento_id", sa.String(36), nullable=True))
    op.add_column("pedidos", sa.Column("intento_hash", sa.String(64), nullable=True))
    op.create_index("uq_pedidos_usuario_intento", "pedidos", ["usuario_id", "intento_id"], unique=True)


def downgrade():
    op.drop_index("uq_pedidos_usuario_intento", table_name="pedidos")
    op.drop_column("pedidos", "intento_hash")
    op.drop_column("pedidos", "intento_id")
