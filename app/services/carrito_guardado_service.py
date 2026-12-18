from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.carrito_guardado import CarritoGuardado
from app.models.usuario import Usuario
from app.repositories.carrito_repository import get_productos_carrito
from app.repositories.reserva_stock_repository import cantidades_reservadas, cantidades_reservadas_por_talle
from app.schemas.carrito_schemas import (
    CarritoItemRequest, GuardarCarritoRequest, CarritoCalcularRequest, ConfirmarRecuperacion,
)
from app.services.carrito_service import calcular_carrito_service
from app.services.producto_service import aplicar_datos_catalogo, _talles_catalogo


class CarritoModificado(ValueError):
    pass


def _bloquear(db: Session, usuario_id: int) -> CarritoGuardado | None:
    # También serializa dos primeras escrituras cuando todavía no hay carrito.
    db.execute(select(Usuario.id).where(Usuario.id == usuario_id).with_for_update()).all()
    return db.get(CarritoGuardado, usuario_id, populate_existing=True)


def obtener_carrito(db: Session, usuario_id: int) -> dict:
    carrito = db.get(CarritoGuardado, usuario_id)
    items = carrito.items if carrito else []
    ids = {item["producto_id"] for item in items}
    productos = {}
    if ids:
        reservadas = cantidades_reservadas(db, ids)
        por_talle = cantidades_reservadas_por_talle(db, ids)
        for producto in get_productos_carrito(db, ids):
            aplicar_datos_catalogo(producto, Decimal(reservadas.get(producto.id, 0)))
            productos[producto.id] = {
                "nombre": producto.nombre,
                "stock_disponible": int(producto.stock_disponible),
                "imagen_url": producto.imagen_url,
                "talles": _talles_catalogo(producto, por_talle),
            }

    # Conservar las líneas agotadas para que la persona decida si las quita.
    lineas = []
    for item in items:
        producto_id = item["producto_id"]
        detalle = productos.get(producto_id, {
            "nombre": f"Producto {producto_id} no disponible", "imagen_url": None, "talles": [], "stock_disponible": 0,
        })
        lineas.append({**item, **detalle})
    return {"usuario_id": usuario_id, "version": carrito.version if carrito else 0, "items": lineas}


def guardar_carrito(db: Session, usuario_id: int, data: GuardarCarritoRequest) -> dict:
    if usuario_id != data.usuario_id:
        raise CarritoModificado("Cambió la cuenta. Actualizá la página.")
    carrito = _bloquear(db, usuario_id)
    if data.version != (carrito.version if carrito else 0):
        raise CarritoModificado("El carrito cambió en otro dispositivo. Revisalo y repetí el cambio.")
    if carrito is None:
        carrito = CarritoGuardado(usuario_id=usuario_id)
        db.add(carrito)
    carrito.version = data.version + 1
    carrito.items = [item.model_dump() for item in data.items]
    db.flush()
    resultado = obtener_carrito(db, usuario_id)
    db.commit()
    return resultado


def consumir_carrito(db: Session, usuario_id: int, version: int | None,
                     items: list[CarritoItemRequest]) -> None:
    """Vaciar solo la versión confirmada, en la misma transacción que el pedido."""
    carrito = _bloquear(db, usuario_id)
    if carrito is None and version is None:
        # Compatibilidad con clientes anteriores que solo tienen carrito local.
        return
    if (carrito is None or version != carrito.version
            or carrito.items != [item.model_dump() for item in items]):
        raise CarritoModificado("El carrito cambió. Revisalo antes de confirmar.")
    carrito.items = []
    carrito.version += 1


def revisar_recuperacion(db: Session, usuario_id: int, data: GuardarCarritoRequest) -> dict:
    """Previsualizar sin guardar, sin confiar en precios ni stock del navegador."""
    if data.usuario_id != usuario_id:
        raise CarritoModificado("Cambió la sesión. Actualizá la página.")
    actual = db.get(CarritoGuardado, usuario_id)
    if data.version != (actual.version if actual else 0):
        raise CarritoModificado("El carrito cambió. Volvé a revisar la selección.")
    cantidades = {
        (item["producto_id"], item["talle"]): item["cantidad"]
        for item in (actual.items if actual else [])
    }
    ids = {item.producto_id for item in data.items}
    reservas = cantidades_reservadas(db, ids)
    por_talle = cantidades_reservadas_por_talle(db, ids)
    productos = {}
    disponibles = {}
    for producto in get_productos_carrito(db, ids):
        aplicar_datos_catalogo(producto, Decimal(reservas.get(producto.id, 0)))
        productos[producto.id] = producto
        disponibles[producto.id] = int(producto.stock_disponible) if producto.precio_mayorista else 0
    for (pid, _), cantidad in cantidades.items():
        disponibles[pid] = max(0, disponibles.get(pid, 0) - cantidad)

    lineas = []
    for item in data.items:
        pid = item.producto_id
        clave = (pid, item.talle)
        producto = productos.get(pid)
        anterior = cantidades.get(clave, 0)
        talles = _talles_catalogo(producto, por_talle) if producto else []
        stock = next((t["disponible"] for t in talles if t["talle"] == item.talle), 0)
        # Si ya existe esa variante, conservar la mayor cantidad en vez de sumar
        # dos veces la misma selección al reintentar una recuperación.
        agregar = max(0, min(item.cantidad - anterior, stock - anterior, disponibles.get(pid, 0)))
        if agregar:
            cantidades[clave] = anterior + agregar
            disponibles[pid] -= agregar
        lineas.append({
            **item.model_dump(),
            "nombre": producto.nombre if producto else f"Producto {pid} no disponible",
            "cantidad_cuenta": anterior,
            "cantidad_final": anterior + agregar,
        })

    items = [CarritoItemRequest(producto_id=pid, talle=talle, cantidad=cantidad)
             for (pid, talle), cantidad in cantidades.items()]
    calculo = calcular_carrito_service(db, CarritoCalcularRequest(items=items), usuario_id) if items else None
    precios = {(x["producto_id"], x["talle"]): x["precio_unitario"]
               for x in calculo["items"]} if calculo else {}
    for linea in lineas:
        linea["precio_unitario"] = precios.get((linea["producto_id"], linea["talle"]))
    return {
        "version": data.version, "items": lineas,
        "version_importes": calculo["version_importes"] if calculo else None,
        "total": calculo["total"] if calculo else None,
    }


def confirmar_recuperacion(db: Session, usuario_id: int, data: ConfirmarRecuperacion) -> dict:
    vista = revisar_recuperacion(db, usuario_id, data)
    if vista["version_importes"] != data.version_importes:
        raise CarritoModificado("Cambió el stock o el precio. Revisá de nuevo la selección.")
    actual = db.get(CarritoGuardado, usuario_id)
    combinado = {(x["producto_id"], x["talle"]): x for x in (actual.items if actual else [])}
    for linea in vista["items"]:
        if linea["cantidad_final"]:
            pid, talle = linea["producto_id"], linea["talle"]
            combinado[pid, talle] = dict(producto_id=pid, talle=talle, cantidad=linea["cantidad_final"])
    return guardar_carrito(db, usuario_id, GuardarCarritoRequest(
        usuario_id=usuario_id, version=data.version, items=list(combinado.values()),
    ))
