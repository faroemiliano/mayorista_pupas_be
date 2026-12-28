import asyncio
import logging
import re
import time

import httpx
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.core.config import settings
from app.database.session import SessionLocal
from app.models.compra_meta import CompraMeta
from app.models.pedido import Pedido

log = logging.getLogger(__name__)
DIA = 86400
# Limitar reintentos ambiguos dentro de la ventana de deduplicación.
PLAZO_ENVIO = 47 * 3600


def habilitado() -> bool:
    return bool(settings.META_ENVIOS_HABILITADOS and settings.META_PIXEL_ID.isdigit()
                and settings.META_ACCESS_TOKEN.strip())


def guardar_atribucion(db: Session, pedido: Pedido, meta: dict | None, agente: str) -> None:
    if not habilitado() or not meta or meta.get("consentimiento") != "v2" or not agente:
        return
    # No guardar el formulario, el correo, la IP ni parámetros de la URL.
    datos = {}
    for nombre in ("fbp", "fbc"):
        valor = meta.get(nombre)
        if isinstance(valor, str) and re.fullmatch(r"fb\.\d+\.\d{10,14}\.[a-zA-Z0-9_.-]{1,500}", valor):
            datos[nombre] = valor
    if not datos:
        return
    ruta = meta.get("ruta")
    if not isinstance(ruta, str) or not re.fullmatch(r"/(?:catalogo|como-comprar|coleccion/[\w-]+|producto/\d+(?:/[\w-]+)?)?/?", ruta):
        ruta = "/"
    datos["client_user_agent"] = agente[:512]
    datos["event_source_url"] = "https://www.pupasmayorista.com.ar" + ruta[:300]
    db.add(CompraMeta(pedido_id=pedido.id, creado=int(time.time()), datos=datos))


def actualizar_compra_meta(db: Session, pedido_id: int, estado: str) -> None:
    if estado == "cancelado":
        db.execute(delete(CompraMeta).where(CompraMeta.pedido_id == pedido_id))
    elif estado == "confirmado":
        ahora = int(time.time())
        db.execute(update(CompraMeta).where(
            CompraMeta.pedido_id == pedido_id, CompraMeta.pagado.is_(None)
        ).values(pagado=ahora, proximo=ahora))


def revocar_atribucion(db: Session, usuario_id: int) -> None:
    propios = select(Pedido.id).where(Pedido.usuario_id == usuario_id)
    db.execute(delete(CompraMeta).where(CompraMeta.pedido_id.in_(propios)))
    db.commit()


def evento_compra(fila: CompraMeta, pedido: Pedido) -> dict:
    usuario = dict(fila.datos)
    url = usuario.pop("event_source_url")
    return {
        "event_name": "Purchase", "event_id": f"pupas-mayorista-{pedido.id}",
        "event_time": fila.pagado, "action_source": "website",
        "event_source_url": url, "user_data": usuario,
        "custom_data": {
            "currency": "ARS", "value": float(pedido.total), "order_id": pedido.codigo,
            "content_type": "product", "num_items": pedido.cantidad_unidades,
            "contents": [
                {"id": str(i.producto_id or i.dux_codigo), "quantity": i.cantidad,
                 "item_price": float(i.precio_unitario)} for i in pedido.items
            ],
        },
    }


def enviar_siguiente(sesiones=SessionLocal) -> bool:
    if not habilitado():
        return False
    ahora = int(time.time())
    with sesiones() as db:
        fila = db.scalar(select(CompraMeta).where(CompraMeta.proximo <= ahora)
                         .order_by(CompraMeta.proximo, CompraMeta.pedido_id)
                         .limit(1).with_for_update(skip_locked=True))
        if fila is None:
            return False
        pedido = db.get(Pedido, fila.pedido_id)
        if not pedido or pedido.estado == "cancelado" or not fila.pagado or ahora - fila.pagado >= PLAZO_ENVIO:
            log.warning("Compra Meta descartada por estado o vencimiento. Pedido %s", fila.pedido_id)
            db.delete(fila)
            db.commit()
            return True
        if pedido.estado != "confirmado":
            fila.proximo = ahora + 300
            db.commit()
            return True
        evento = evento_compra(fila, pedido)
        pedido_id = fila.pedido_id
        intento = fila.intentos + 1
        fila.intentos = intento
        # El plazo permite recuperar el trabajo si se interrumpe el proceso.
        fila.proximo = ahora + 120
        db.commit()

    # Ningún bloqueo ni conexión a la base durante la llamada externa.
    aceptado = False
    estado = None
    try:
        respuesta = httpx.post(
            f"https://graph.facebook.com/v25.0/{settings.META_PIXEL_ID}/events",
            headers={"Authorization": f"Bearer {settings.META_ACCESS_TOKEN.strip()}"},
            json={"data": [evento]}, timeout=6,
        )
        estado = respuesta.status_code
        aceptado = respuesta.is_success and respuesta.json().get("events_received") == 1
    except (httpx.HTTPError, ValueError, AttributeError):
        pass
    with sesiones() as db:
        condicion = (CompraMeta.pedido_id == pedido_id, CompraMeta.intentos == intento)
        if aceptado:
            db.execute(delete(CompraMeta).where(*condicion))
        else:
            log.warning("Meta Purchase pendiente. Pedido %s, intento %s, HTTP %s", pedido_id, intento, estado)
            demora = min(3600, 60 * 2 ** min(intento - 1, 6))
            db.execute(update(CompraMeta).where(*condicion).values(proximo=int(time.time()) + demora))
        db.commit()
    return True


def procesar_cola():
    with SessionLocal() as db:
        db.execute(delete(CompraMeta).where(CompraMeta.pagado.is_(None),
                                            CompraMeta.creado < int(time.time()) - 30 * DIA))
        db.commit()
    for _ in range(20):
        if not enviar_siguiente():
            break


async def procesar_compras():
    while True:
        try:
            await asyncio.to_thread(procesar_cola)
        except Exception as error:
            log.error("Error de cola Meta (%s)", type(error).__name__)
        await asyncio.sleep(30)
