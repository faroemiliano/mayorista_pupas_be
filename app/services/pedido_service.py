from datetime import date, datetime, time, timedelta
from math import ceil
import hashlib
import json
import secrets
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.pedido import Pedido
from app.models.pedido_item import PedidoItem
from app.models.reserva_stock import ReservaStock
from app.models.usuario import Usuario
from app.repositories.pedido_repository import (
    estado_gestion_pedido_historico,
    get_pedido,
    get_pedido_by_codigo,
    get_pedido_historico,
    get_pedido_historico_by_codigo,
    get_conteos_estado_pedidos_admin,
    get_pedidos,
    get_pedidos_por_referencias,
    get_referencias_pedidos_admin,
    get_referencias_pedidos_usuario,
)
from app.schemas.carrito_schemas import CarritoCalcularRequest
from app.schemas.pedido_schemas import PedidoCreateRequest
from app.repositories.reserva_stock_repository import (
    bloquear_productos,
    liberar_reservas_pedido,
    liberar_reservas_carrito,
)
from app.services.carrito_guardado_service import CarritoModificado, consumir_carrito
from app.services.carrito_service import CarritoError, calcular_carrito_service
from app.services.notificacion_service import notificar


class PedidoError(ValueError):
    def __init__(self, mensaje: str, *, detalle: dict | str | None = None):
        super().__init__(mensaje)
        self.detalle = detalle if detalle is not None else mensaje


ESTADO_PEDIDO_ETIQUETAS = {
    "pendiente": "En espera",
    "contactado": "Procesado",
    "confirmado": "Completado",
    "cancelado": "Cancelado",
}

ESTADO_PEDIDO_DESCRIPCIONES = {
    "pendiente": "Recibimos tu pedido y se encuentra pendiente de revisión por nuestro equipo.",
    "contactado": "Nuestro equipo ya tomó contacto o está coordinando los detalles necesarios para continuar.",
    "confirmado": "Tu pedido fue confirmado y quedó preparado para continuar con el proceso comercial acordado.",
    "cancelado": "Tu pedido fue cancelado. Si necesitás más información, podés comunicarte con nuestro equipo.",
}


def _notificar_estado_pedido(db: Session, *, codigo: str, estado: str, nombre: str,
                             email: str | None, usuario_id: int | None, pedido_id: int | None) -> None:
    etiqueta = ESTADO_PEDIDO_ETIQUETAS[estado]
    asunto = f"Actualización de tu pedido {codigo} | Pupas Mayorista"
    mensaje = (
        f"Hola {nombre or 'cliente'},\n\n"
        f"Te informamos que el estado actual de tu pedido {codigo} es: {etiqueta}.\n\n"
        f"{ESTADO_PEDIDO_DESCRIPCIONES[estado]}\n\n"
        "Podés consultar el seguimiento desde el sector Mi cuenta de nuestra tienda. "
        "Ante cualquier duda, estamos a disposición para ayudarte.\n\n"
        "Saludos,\nEquipo de Pupas Mayorista"
    )
    notificar(
        db, audiencia="cliente", tipo="estado_pedido", titulo=asunto, mensaje=mensaje,
        usuario_id=usuario_id, pedido_id=pedido_id, email=email,
        enviar_email=False,
    )


def _notificar_reserva_pedido(db: Session, pedido: Pedido, usuario: Usuario) -> None:
    asunto = f"Recibimos tu reserva {pedido.codigo} | Pupas Mayorista"
    mensaje = (
        f"Hola {pedido.cliente_nombre or usuario.nombre},\n\n"
        f"Tu pedido {pedido.codigo} fue recibido correctamente y las unidades seleccionadas quedaron reservadas.\n\n"
        f"Reserva: {pedido.cantidad_unidades} prendas.\n"
        f"Total del pedido: ${pedido.total}.\n\n"
        "Nuestro equipo revisará la información y se comunicará si necesita confirmar algún detalle. "
        "Cuando Pupas confirme el pedido, recibirás las próximas actualizaciones por email "
        "para que puedas seguir su avance hasta la entrega de los productos.\n\n"
        "También podés consultar el estado en cualquier momento desde el sector Mi cuenta.\n\n"
        "Gracias por elegirnos.\nEquipo de Pupas Mayorista"
    )
    notificar(
        db, audiencia="cliente", tipo="reserva_pedido", titulo=asunto, mensaje=mensaje,
        usuario_id=usuario.id, pedido_id=pedido.id, email=pedido.cliente_email or usuario.email,
        enviar_email=False,
    )


def _generar_codigo(db: Session) -> str:
    while True:
        codigo = f"TMP-{secrets.token_hex(6).upper()}"
        if get_pedido_by_codigo(db, codigo) is None:
            return codigo


class ImportesActualizados(PedidoError):
    pass


class IntentoIncompatible(PedidoError):
    pass


def buscar_intento(db: Session, usuario_id: int, intento_id: str) -> Pedido | None:
    return db.scalar(select(Pedido).where(
        Pedido.usuario_id == usuario_id,
        Pedido.intento_id == intento_id,
    ))


def _huella_pedido(data: PedidoCreateRequest) -> str:
    datos = data.model_dump(mode="json", exclude={"intento_id", "version_importes", "version_carrito", "usuario_carrito"})
    datos["items"].sort(key=lambda item: (item["producto_id"], item["talle"], item["cantidad"]))
    return hashlib.sha256(json.dumps(datos, sort_keys=True).encode()).hexdigest()


def _reintento(pedido: Pedido, huella: str | None) -> tuple[Pedido, bool]:
    if pedido.intento_hash != huella:
        raise IntentoIncompatible("Este intento ya corresponde a otro pedido. Revisá Mis pedidos.")
    return pedido, False


def crear_pedido_service(db: Session, data: PedidoCreateRequest, usuario: Usuario) -> tuple[Pedido, bool]:
    """Devuelve el pedido y si esta solicitud lo creó."""
    usuario_id = usuario.id
    if data.version_carrito is not None and data.usuario_carrito != usuario_id:
        raise IntentoIncompatible("Cambió la sesión. Actualizá la página.")
    intento_id = str(data.intento_id) if data.intento_id else None
    huella = _huella_pedido(data) if intento_id else None
    producto_ids = {item.producto_id for item in data.items}
    # Serializa pedidos concurrentes sobre los mismos productos. La validación,
    # el pedido y sus reservas se confirman en una única transacción.
    bloquear_productos(db, producto_ids)
    # El primer envío puede haber reservado la última unidad disponible.
    if intento_id:
        anterior = buscar_intento(db, usuario_id, intento_id)
        if anterior:
            return _reintento(anterior, huella)
    try:
        calculo = calcular_carrito_service(
            db,
            CarritoCalcularRequest(items=data.items),
            usuario.id,
        )
    except CarritoError as error:
        raise PedidoError(str(error), detalle=error.detalle()) from error

    if data.version_importes != calculo["version_importes"]:
        mensaje = (
            "Los importes cambiaron. Revisá el carrito antes de confirmar."
            if data.version_importes else
            "Actualizá la página y revisá los importes antes de confirmar."
        )
        raise ImportesActualizados(mensaje, detalle={
            "code": "IMPORTES_ACTUALIZADOS",
            "message": mensaje,
        })

    try:
        consumir_carrito(db, usuario_id, data.version_carrito, data.items)
    except CarritoModificado as error:
        raise IntentoIncompatible(str(error), detalle={
            "code": "CARRITO_MODIFICADO", "message": str(error),
        }) from error

    pedido = Pedido(
        intento_id=intento_id,
        intento_hash=huella,
        usuario_id=usuario.id,
        codigo=_generar_codigo(db),
        estado="pendiente",
        cliente_nombre=data.cliente_nombre.strip(),
        cliente_telefono=data.cliente_telefono.strip(),
        cliente_email=data.cliente_email.strip() if data.cliente_email else None,
        provincia=data.provincia.strip(),
        localidad=data.localidad.strip(),
        direccion=data.direccion.strip(),
        observaciones=data.observaciones.strip() if data.observaciones else None,
        cantidad_productos_diferentes=calculo["cantidad_productos_diferentes"],
        cantidad_unidades=calculo["cantidad_unidades"],
        aplica_precio_24_productos=calculo["aplica_precio_24_productos"],
        subtotal_sin_descuento=calculo["subtotal_sin_descuento"],
        descuento_aplicado=calculo["descuento_aplicado"],
        total=calculo["total"],
    )

    for item in calculo["items"]:
        pedido.items.append(PedidoItem(
            producto_id=item["producto_id"],
            dux_codigo=item["dux_codigo"],
            producto_nombre=item["nombre"],
            cantidad=item["cantidad"],
            talle=item["talle"],
            precio_mayorista=item["precio_mayorista"],
            precio_unitario=item["precio_unitario"],
            subtotal_sin_descuento=item["subtotal_sin_descuento"],
            descuento_aplicado=item["descuento_aplicado"],
            subtotal=item["subtotal"],
        ))
        pedido.reservas_stock.append(ReservaStock(
            producto_id=item["producto_id"],
            cantidad=item["cantidad"],
            talle=item["talle"],
            estado="activa",
        ))

    db.add(pedido)
    try:
        db.flush()
    except IntegrityError:
        # Dos solicitudes con productos distintos no comparten el bloqueo.
        db.rollback()
        if intento_id:
            anterior = buscar_intento(db, usuario_id, intento_id)
            if anterior:
                return _reintento(anterior, huella)
        raise
    # Una vez asignado el ID interno, se usa como referencia corta y fácil de
    # comunicar. El temporal sólo existe dentro de esta transacción.
    pedido.codigo = f"PUP-{pedido.id}"
    liberar_reservas_carrito(db, usuario.id)
    db.commit()
    db.refresh(pedido)
    notificar(db,audiencia="admin",tipo="pedido_nuevo",titulo=f"Nuevo pedido {pedido.codigo}",
              mensaje=f"{pedido.cliente_nombre} realizó un pedido por ${pedido.total} con {pedido.cantidad_unidades} unidades.",
              pedido_id=pedido.id, enviar_email=False)
    pedido_guardado = get_pedido(db, pedido.id) or pedido
    _notificar_reserva_pedido(db, pedido_guardado, usuario)
    return pedido_guardado, True


def get_pedidos_service(
    db: Session,
    estado: str | None,
    page: int,
    limit: int,
    usuario_id: int | None = None,
    buscar: str | None = None,
    fecha_desde: date | None = None,
    fecha_hasta: date | None = None,
) -> dict:
    if fecha_desde and fecha_hasta and fecha_desde > fecha_hasta:
        raise PedidoError("La fecha desde no puede ser posterior a la fecha hasta.")
    zona_local = ZoneInfo("America/Argentina/Buenos_Aires")
    desde_dt = datetime.combine(fecha_desde, time.min, zona_local) if fecha_desde else None
    hasta_dt = datetime.combine(fecha_hasta + timedelta(days=1), time.min, zona_local) if fecha_hasta else None
    pedidos, total = get_pedidos(db, estado, page, limit, usuario_id, buscar, desde_dt, hasta_dt)
    return {
        "items": pedidos,
        "total": total,
        "page": page,
        "limit": limit,
        "total_paginas": ceil(total / limit) if total else 0,
    }


def _valor(datos: dict, clave: str, respaldo: str = "") -> str:
    return str(datos.get(clave) or respaldo or "")


def _talle_historico(metadatos: list) -> str | None:
    for dato in metadatos or []:
        nombre = str(dato.get("display_key") or dato.get("key") or "").lower()
        if any(token in nombre for token in ("talle", "talla", "size")):
            return str(dato.get("display_value") or dato.get("value") or "") or None
    return None


def _nombre_cliente_historico(pedido) -> tuple[str, str]:
    """Obtiene ambos campos aun cuando el pedido viejo no tenga billing."""
    facturacion = pedido.facturacion or {}
    envio = pedido.envio or {}
    usuario = pedido.usuario
    nombre = _valor(
        facturacion, "first_name",
        _valor(envio, "first_name", usuario.nombre if usuario else ""),
    ).strip()
    apellido = _valor(
        facturacion, "last_name",
        _valor(envio, "last_name", usuario.apellido if usuario else ""),
    ).strip()
    return nombre, apellido


def _serializar_pedido_historico(pedido) -> dict:
    facturacion = pedido.facturacion or {}
    envio = pedido.envio or {}
    usuario = pedido.usuario
    nombre, apellido = _nombre_cliente_historico(pedido)
    nombre_completo = " ".join(filter(None, [nombre, apellido])).strip()
    direccion = _valor(envio, "address_1", _valor(facturacion, "address_1"))
    localidad = _valor(envio, "city", _valor(facturacion, "city"))
    provincia = _valor(envio, "state", _valor(facturacion, "state"))
    items = [{
        "id": item.id,
        "producto_id": item.producto_id,
        "dux_codigo": item.sku or "",
        "producto_nombre": item.nombre,
        "cantidad": item.cantidad,
        "talle": _talle_historico(item.metadatos),
        "precio_mayorista": item.precio_unitario or 0,
        "precio_unitario": item.precio_unitario or 0,
        "subtotal_sin_descuento": item.subtotal,
        "descuento_aplicado": max(item.subtotal - item.total, 0),
        "subtotal": item.total,
    } for item in pedido.items]
    estado_gestion = estado_gestion_pedido_historico(pedido.estado, pedido.estado_gestion)
    return {
        "id": pedido.id, "usuario_id": pedido.usuario_id,
        "codigo": f"WP-{pedido.numero}", "estado": estado_gestion,
        "cliente_nombre": nombre_completo or "Cliente histórico",
        "cliente_primer_nombre": nombre or None,
        "cliente_apellido": apellido or None,
        "cliente_telefono": _valor(facturacion, "phone", usuario.telefono if usuario else ""),
        "cliente_email": _valor(facturacion, "email", usuario.email if usuario else "") or None,
        "provincia": provincia, "localidad": localidad, "direccion": direccion,
        "observaciones": None,
        "cantidad_productos_diferentes": len(items),
        "cantidad_unidades": sum(item["cantidad"] for item in items),
        "aplica_precio_24_productos": False,
        "subtotal_sin_descuento": sum(item["subtotal_sin_descuento"] for item in items),
        "descuento_aplicado": pedido.descuento_total,
        "total": pedido.total,
        "creado_en": pedido.creado_en_wordpress, "actualizado_en": pedido.creado_en_wordpress,
        "dux_id_pedido": None, "dux_nro_pedido": None, "dux_id_personal": None,
        "estado_sync_dux": "historico", "error_sync_dux": None, "sincronizado_dux_en": None,
        "items": items, "origen": "wordpress", "solo_lectura": False,
        "wordpress_id": pedido.wordpress_id, "estado_original": pedido.estado,
        "estado_gestion": estado_gestion,
    }


def get_mis_pedidos_service(db: Session, usuario_id: int, page: int, limit: int) -> dict:
    referencias, total = get_referencias_pedidos_usuario(db, usuario_id, page, limit)
    pedidos = get_pedidos_por_referencias(db, referencias)
    items = [
        _serializar_pedido_historico(pedido) if referencia[0] == "wordpress" else pedido
        for referencia, pedido in zip(referencias, pedidos)
    ]
    return {
        "items": items,
        "total": total,
        "page": page,
        "limit": limit,
        "total_paginas": ceil(total / limit) if total else 0,
    }


def get_pedido_detalle_service(
    db: Session,
    referencia: str,
    usuario_id: int,
    origen: str | None = None,
    puede_ver_todos: bool = False,
):
    origen_resuelto = origen or ("wordpress" if referencia.startswith("WP-") else "tienda")
    usuario_scope = None if puede_ver_todos else usuario_id

    if origen_resuelto == "wordpress":
        if origen is not None and referencia.isdecimal():
            pedido_historico = get_pedido_historico(db, int(referencia), usuario_scope)
        else:
            pedido_historico = get_pedido_historico_by_codigo(db, referencia, usuario_scope)
        return _serializar_pedido_historico(pedido_historico) if pedido_historico else None

    if origen is not None and referencia.isdecimal():
        pedido = get_pedido(db, int(referencia))
    else:
        pedido = get_pedido_by_codigo(db, referencia)
    if pedido is None or (usuario_scope is not None and pedido.usuario_id != usuario_scope):
        return None
    return pedido


def get_pedidos_admin_service(
    db: Session, estado: str | None, page: int, limit: int, buscar: str | None = None,
    fecha_desde: date | None = None, fecha_hasta: date | None = None, origen: str = "todos",
    orden: str = "fecha_desc",
) -> dict:
    if fecha_desde and fecha_hasta and fecha_desde > fecha_hasta:
        raise PedidoError("La fecha desde no puede ser posterior a la fecha hasta.")
    if origen not in {"todos", "tienda", "wordpress"}:
        raise PedidoError("El origen de pedidos no es válido.")
    if orden not in {"fecha_desc", "total_desc", "total_asc", "unidades_desc", "unidades_asc"}:
        raise PedidoError("El orden de pedidos no es válido.")
    zona_local = ZoneInfo("America/Argentina/Buenos_Aires")
    desde_dt = datetime.combine(fecha_desde, time.min, zona_local) if fecha_desde else None
    hasta_dt = datetime.combine(fecha_hasta + timedelta(days=1), time.min, zona_local) if fecha_hasta else None
    referencias, total, importe_total = get_referencias_pedidos_admin(
        db, estado, page, limit, buscar, desde_dt, hasta_dt, origen, orden,
    )
    conteos_estado = get_conteos_estado_pedidos_admin(
        db, buscar, desde_dt, hasta_dt, origen,
    )
    pedidos = get_pedidos_por_referencias(db, referencias)
    items = [
        _serializar_pedido_historico(pedido) if referencia[0] == "wordpress" else pedido
        for referencia, pedido in zip(referencias, pedidos)
    ]
    return {"items": items, "total": total, "importe_total": importe_total, "page": page, "limit": limit,
            "conteos_estado": conteos_estado,
            "total_paginas": ceil(total / limit) if total else 0}


def actualizar_estado_pedido_service(db: Session, pedido_id: int, estado: str, origen: str = "tienda"):
    if origen == "wordpress":
        from app.models.pedido_historico_wordpress import PedidoHistoricoWordpress
        pedido = db.scalar(select(PedidoHistoricoWordpress).where(PedidoHistoricoWordpress.id == pedido_id).with_for_update())
        if pedido is None:
            return None
        estado_actual = _serializar_pedido_historico(pedido)["estado"]
        if estado_actual == estado:
            return _serializar_pedido_historico(pedido)
        pedido.estado_gestion = estado
        db.commit();db.refresh(pedido)
        facturacion = pedido.facturacion or {}
        usuario = db.get(Usuario,pedido.usuario_id) if pedido.usuario_id else None
        nombre = " ".join(filter(None,[facturacion.get("first_name"),facturacion.get("last_name")])).strip()
        _notificar_estado_pedido(db,codigo=f"WP-{pedido.numero}",estado=estado,nombre=nombre or (usuario.nombre if usuario else "cliente"),
                                 usuario_id=pedido.usuario_id,pedido_id=None,
                                 email=facturacion.get("email") or (usuario.email if usuario else None))
        return _serializar_pedido_historico(pedido)
    pedido = get_pedido(db, pedido_id)
    if pedido is None:
        return None
    if pedido.estado == estado:
        return pedido
    if pedido.estado == "cancelado" and estado != "cancelado":
        raise PedidoError("Un pedido cancelado no puede reabrirse porque su stock ya fue liberado.")
    if estado == "cancelado":
        if pedido.dux_id_pedido is not None:
            raise PedidoError("El pedido ya fue enviado. Cancelalo primero en Dux y luego sincronizá el catálogo.")
        liberar_reservas_pedido(db, pedido.id)
    pedido.estado = estado
    db.commit()
    db.refresh(pedido)
    usuario = db.get(Usuario,pedido.usuario_id) if pedido.usuario_id else None
    _notificar_estado_pedido(db,codigo=pedido.codigo,estado=estado,nombre=pedido.cliente_nombre,
                             usuario_id=pedido.usuario_id,pedido_id=pedido.id,
                             email=pedido.cliente_email or (usuario.email if usuario else None))
    return pedido


def actualizar_estados_pedidos_lote_service(
    db: Session,
    pedidos: list[tuple[int, str]],
    estado: str,
) -> dict:
    """Valida todo el lote antes de cambiar estados uno a uno.

    Cada cambio conserva exactamente la misma lógica de reservas y avisos que
    la acción individual. La validación previa evita dejar un lote a medias por
    un pedido inexistente o cancelado que no puede reabrirse.
    """
    from app.models.pedido_historico_wordpress import PedidoHistoricoWordpress

    vistos: set[tuple[int, str]] = set()
    validados: list[tuple[int, str, str]] = []
    for pedido_id, origen in pedidos:
        referencia = (pedido_id, origen)
        if referencia in vistos:
            continue
        vistos.add(referencia)
        if origen == "wordpress":
            pedido = db.scalar(select(PedidoHistoricoWordpress).where(PedidoHistoricoWordpress.id == pedido_id))
            if pedido is None:
                raise PedidoError(f"El pedido histórico {pedido_id} no existe.")
            actual = _serializar_pedido_historico(pedido)["estado"]
        else:
            pedido = get_pedido(db, pedido_id)
            if pedido is None:
                raise PedidoError(f"El pedido {pedido_id} no existe.")
            actual = pedido.estado
            if actual == "cancelado" and estado != "cancelado":
                raise PedidoError(f"El pedido {pedido.codigo} está cancelado y no puede reabrirse.")
            if estado == "cancelado" and pedido.dux_id_pedido is not None:
                raise PedidoError(f"El pedido {pedido.codigo} ya fue enviado a Dux y no puede cancelarse desde aquí.")
        validados.append((pedido_id, origen, actual))

    actualizados: list[dict[str, str | int]] = []
    sin_cambios = 0
    for pedido_id, origen, actual in validados:
        if actual == estado:
            sin_cambios += 1
            continue
        pedido_actualizado = actualizar_estado_pedido_service(db, pedido_id, estado, origen)
        if pedido_actualizado is not None:
            codigo = pedido_actualizado["codigo"] if isinstance(pedido_actualizado, dict) else pedido_actualizado.codigo
            actualizados.append({"id": pedido_id, "origen": origen, "codigo": codigo})
    return {"actualizados": len(actualizados), "sin_cambios": sin_cambios, "pedidos": actualizados}
