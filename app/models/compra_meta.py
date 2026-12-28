from sqlalchemy import BigInteger, ForeignKey, JSON
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class CompraMeta(Base):
    """Una fila por pedido con permiso. Se elimina al enviar, cancelar o vencer."""

    __tablename__ = "compras_meta"
    pedido_id: Mapped[int] = mapped_column(ForeignKey("pedidos.id", ondelete="CASCADE"), primary_key=True)
    datos: Mapped[dict] = mapped_column(JSON)
    creado: Mapped[int] = mapped_column(BigInteger)
    pagado: Mapped[int | None] = mapped_column(BigInteger)
    proximo: Mapped[int | None] = mapped_column(BigInteger, index=True)
    intentos: Mapped[int] = mapped_column(default=0)
