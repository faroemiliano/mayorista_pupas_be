import hashlib
import json
from collections import defaultdict
from decimal import Decimal

from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.producto import Producto
from app.repositories.carrito_repository import (
    get_productos_carrito,
)
from app.repositories.reserva_stock_repository import cantidades_reservadas, cantidades_reservadas_por_talle
from app.services.stock_fuente_service import sumar_stock_fuente_activa
from app.schemas.carrito_schemas import (
    CarritoCalcularRequest,
    CarritoReservaRequest,
)
from app.repositories.reserva_stock_repository import liberar_reservas_carrito


CANTIDAD_UNIDADES_PRECIO_ESPECIAL = 24


class CarritoError(ValueError):
    def __init__(
        self,
        mensaje: str,
        *,
        producto_id: int | None = None,
        talle: str | None = None,
        disponible: int | str | None = None,
        solicitada: int | None = None,
        recuperable: bool = False,
    ):
        super().__init__(mensaje)
        self.producto_id = producto_id
        self.talle = talle
        self.disponible = disponible
        self.solicitada = solicitada
        self.recuperable = recuperable

    def detalle(self) -> dict | str:
        if not self.recuperable or self.producto_id is None:
            return str(self)
        return {
            "code": "PRODUCTO_NO_DISPONIBLE",
            "message": str(self),
            "producto_id": self.producto_id,
            "talle": self.talle,
            "disponible": self.disponible,
            "solicitada": self.solicitada,
        }


def reservar_carrito_service(db: Session, carrito: CarritoReservaRequest, usuario_id: int) -> dict:
    # Compatibilidad temporal con frontends anteriores: el carrito ya no reserva
    # stock. También elimina cualquier reserva vieja que todavía tenga el usuario.
    del carrito
    liberar_reservas_carrito(db, usuario_id)
    db.commit()
    return {"items": [], "expira_en": None}


def _obtener_precio(
    producto: Producto,
    dux_id_lista: int,
) -> Decimal | None:

    for precio in producto.precios:
        if (
            precio.dux_id_lista == dux_id_lista
            and precio.precio > 0
        ):
            return Decimal(precio.precio)

    return None


# =========================================================
# CALCULAR CARRITO
# =========================================================

def _version_importes(items: list[dict], aplica_precio_24: bool) -> str:
    # Las líneas ya están agrupadas y ordenadas por producto y talle.
    # Cantidad y ambos precios determinan subtotales, descuento y total.
    lineas = [
        (item["producto_id"], item["talle"], item["cantidad"],
         str(item["precio_mayorista"].normalize()), str(item["precio_unitario"].normalize()))
        for item in items
    ]
    return hashlib.sha256(json.dumps([aplica_precio_24, lineas]).encode()).hexdigest()


def calcular_carrito_service(
    db: Session,
    carrito: CarritoCalcularRequest,
    usuario_id: int | None = None,
) -> dict:

    cantidades: dict[tuple[int, str], int] = defaultdict(int)

    for item in carrito.items:
        cantidades[(item.producto_id, item.talle.strip())] += (
            item.cantidad
        )

    cantidades_por_producto: dict[int, int] = defaultdict(int)
    for (producto_id, _talle), cantidad in cantidades.items():
        cantidades_por_producto[producto_id] += cantidad

    producto_ids = {producto_id for producto_id, _ in cantidades}
    productos = get_productos_carrito(
        db=db,
        producto_ids=producto_ids,
    )
    productos_por_id = {
        producto.id: producto
        for producto in productos
    }
    reservas_por_producto = cantidades_reservadas(db, producto_ids, usuario_id)
    reservas_por_talle = cantidades_reservadas_por_talle(db, producto_ids, usuario_id)

    productos_no_disponibles = sorted(
        producto_ids - set(productos_por_id)
    )

    if productos_no_disponibles:
        ids = ", ".join(
            str(producto_id)
            for producto_id
            in productos_no_disponibles
        )
        producto_id = productos_no_disponibles[0]
        talle = next(
            (item.talle for item in carrito.items if item.producto_id == producto_id),
            None,
        )
        raise CarritoError(
            "Productos inexistentes o no habilitados: "
            f"{ids}.",
            producto_id=producto_id,
            talle=talle,
            disponible=0,
            solicitada=next(
                (item.cantidad for item in carrito.items if item.producto_id == producto_id),
                None,
            ),
            recuperable=True,
        )

    cantidad_diferentes = len(producto_ids)
    cantidad_unidades = sum(cantidades.values())
    aplica_precio_24 = (
        cantidad_unidades
        >= CANTIDAD_UNIDADES_PRECIO_ESPECIAL
    )

    items_resultado = []
    total = Decimal("0.00")
    subtotal_sin_descuento = Decimal("0.00")

    for producto_id, talle in sorted(cantidades):
        producto = productos_por_id[producto_id]

        precio_mayorista = _obtener_precio(
            producto,
            settings.DUX_LISTA_PRECIO_MAYORISTA_ID,
        )

        if precio_mayorista is None:
            raise CarritoError(
                f"El producto {producto.id} no tiene "
                "un precio mayorista válido."
            )

        precio_unitario = precio_mayorista

        if aplica_precio_24:
            precio_24 = _obtener_precio(
                producto,
                settings.DUX_LISTA_PRECIO_24_ID,
            )

            if precio_24 is not None:
                precio_unitario = precio_24

        cantidad = cantidades[(producto_id, talle)]
        stock_talle = next((item.cantidad for item in producto.stocks_talles if item.talle == talle), None)
        if stock_talle is None:
            raise CarritoError(
                f"El producto {producto.id} no tiene configurado el talle {talle}.",
                producto_id=producto.id,
                talle=talle,
                disponible=0,
                solicitada=cantidad,
                recuperable=True,
            )
        disponible_talle = max(stock_talle - reservas_por_talle.get((producto_id, talle), 0), 0)
        if cantidad > disponible_talle:
            raise CarritoError(
                f"El producto {producto.id}, talle {talle}, tiene {disponible_talle} unidades disponibles.",
                producto_id=producto.id,
                talle=talle,
                disponible=disponible_talle,
                solicitada=cantidad,
                recuperable=True,
            )

        stock_dux = max(
            sumar_stock_fuente_activa(producto.stocks),
            Decimal("0.00"),
        )
        stock_disponible = max(
            stock_dux - Decimal(reservas_por_producto.get(producto_id, 0)),
            Decimal("0.00"),
        )

        cantidad_total_producto = cantidades_por_producto[producto_id]
        if cantidad_total_producto > stock_disponible:
            raise CarritoError(
                f"El producto {producto.id} tiene "
                f"{stock_disponible} unidades disponibles.",
                producto_id=producto.id,
                talle=None,
                disponible=str(stock_disponible),
                solicitada=cantidad_total_producto,
                recuperable=True,
            )

        subtotal = precio_unitario * cantidad
        subtotal_mayorista = (
            precio_mayorista * cantidad
        )
        descuento_item = (
            subtotal_mayorista - subtotal
        )
        total += subtotal
        subtotal_sin_descuento += (
            subtotal_mayorista
        )

        items_resultado.append({
            "producto_id": producto.id,
            "dux_codigo": producto.dux_codigo,
            "nombre": producto.nombre,
            "slug": producto.slug,
            "imagen_url": producto.imagen_url,
            "cantidad": cantidad,
            "talle": talle,
            "precio_mayorista": precio_mayorista,
            "precio_unitario": precio_unitario,
            "subtotal_sin_descuento": (
                subtotal_mayorista
            ),
            "descuento_aplicado": descuento_item,
            "subtotal": subtotal,
        })

    return {
        "version_importes": _version_importes(items_resultado, aplica_precio_24),
        "items": items_resultado,
        "cantidad_productos_diferentes": (
            cantidad_diferentes
        ),
        "cantidad_unidades": cantidad_unidades,
        "aplica_precio_24_productos": (
            aplica_precio_24
        ),
        "faltantes_para_precio_24": max(
            CANTIDAD_UNIDADES_PRECIO_ESPECIAL
            - cantidad_unidades,
            0,
        ),
        "subtotal_sin_descuento": (
            subtotal_sin_descuento
        ),
        "descuento_aplicado": (
            subtotal_sin_descuento - total
        ),
        "total": total,
    }
