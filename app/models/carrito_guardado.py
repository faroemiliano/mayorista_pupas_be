from sqlalchemy import ForeignKey, JSON
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class CarritoGuardado(Base):
    """Selección de compra, independiente de las reservas de inventario."""

    __tablename__ = "carritos_guardados"

    usuario_id: Mapped[int] = mapped_column(
        ForeignKey("usuarios.id", ondelete="CASCADE"), primary_key=True
    )
    version: Mapped[int]
    items: Mapped[list[dict]] = mapped_column(JSON)
