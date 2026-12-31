from datetime import datetime, timezone

from sqlalchemy import case, or_, select
from sqlalchemy.orm import Session

from app.models.notificacion import Notificacion
from app.models.usuario import Usuario
from app.models.usuario_wordpress import UsuarioWordpress


def get_usuario_by_google_sub(db: Session, google_sub: str) -> Usuario | None:
    return db.scalar(select(Usuario).where(Usuario.google_sub == google_sub))


def get_usuario_by_id(db: Session, usuario_id: int) -> Usuario | None:
    return db.get(Usuario, usuario_id)


def get_usuario_by_email(db: Session, email: str) -> Usuario | None:
    return db.scalar(select(Usuario).where(Usuario.email == email.lower()))


def tipo_aprobacion_cliente():
    # Primer día completo de altas automáticas en Argentina. La única alta
    # del día de transición tiene un aviso de aprobación del administrador.
    inicio = datetime(2026, 12, 14, 3, tzinfo=timezone.utc)
    migrado = or_(
        Usuario.origen.in_(("wordpress", "web+wordpress")),
        Usuario.wordpress_id.is_not(None),
        Usuario.id.in_(select(UsuarioWordpress.usuario_id)),
    )
    manual = Usuario.id.in_(select(Notificacion.usuario_id).where(
        Notificacion.tipo == "registro_aprobado", Notificacion.usuario_id.is_not(None)
    ))
    return case(
        (Usuario.estado_registro != "aprobado", None),
        (migrado, "wordpress"),
        (Usuario.origen != "web", None),
        (manual, "manual"),
        (Usuario.creado_en >= inicio, "automatica"),
        else_=None,
    )
