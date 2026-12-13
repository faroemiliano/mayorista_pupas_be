from math import ceil
from decimal import Decimal
from urllib.parse import urlsplit

import httpx
from sqlalchemy import select

from sqlalchemy.orm import Session

from app.core.config import settings
from app.integrations.dux.client import DuxClient
from app.integrations.woocommerce.urls import es_url_wordpress, url_desde_origen_wordpress
from app.models.producto import Producto
from app.models.imagen_producto import ImagenProducto

from app.repositories.producto_repository import (
    get_producto,
    get_producto_by_slug,
    get_imagen_producto_url,
    get_producto_imagen_url,
    get_productos,
)
from app.repositories.reserva_stock_repository import cantidades_reservadas, cantidades_reservadas_por_talle
from app.services.stock_fuente_service import sumar_stock_fuente_activa


def _orden_talle(talle: str) -> tuple[int, float, str]:
    try:
        return (0, float(talle.replace(",", ".")), "")
    except ValueError:
        orden_letras = {"S": 0, "M": 1, "L": 2, "XL": 3, "XXL": 4}
        normalizado = talle.strip().upper()
        return (1, float(orden_letras.get(normalizado, 999)), normalizado)


def _talles_catalogo(producto: Producto, reservas_talle: dict) -> list[dict]:
    limite_total = max(int(getattr(producto, "stock_disponible", 0)), 0)
    return [
        {
            "talle": item.talle,
            "cantidad": item.cantidad,
            "disponible": min(
                max(item.cantidad - reservas_talle.get((producto.id, item.talle), 0), 0),
                limite_total,
            ),
        }
        for item in sorted(producto.stocks_talles, key=lambda item: _orden_talle(item.talle))
    ]


def _obtener_imagen_catalogo(url: str) -> tuple[bytes, str]:
    parsed = urlsplit(url)
    cloud_name = urlsplit(settings.CLOUDINARY_URL).hostname if settings.CLOUDINARY_URL else None
    r2_host = urlsplit(settings.R2_PUBLIC_BASE_URL).hostname if settings.R2_PUBLIC_BASE_URL else None
    es_imagen_wordpress = es_url_wordpress(url)
    es_imagen_cloudinary = (
        parsed.scheme == "https"
        and parsed.hostname == "res.cloudinary.com"
        and cloud_name is not None
        and parsed.path.startswith(f"/{cloud_name}/")
    )
    es_imagen_r2 = (
        parsed.scheme == "https"
        and r2_host is not None
        and parsed.hostname == r2_host
    )
    if es_imagen_wordpress or es_imagen_cloudinary or es_imagen_r2:
        response = httpx.get(
            url_desde_origen_wordpress(url) if es_imagen_wordpress else url,
            timeout=30.0,
        )
        response.raise_for_status()
        contenido = response.content
        if len(contenido) > 15 * 1024 * 1024:
            raise ValueError("La imagen supera el tamaño permitido.")
        if contenido.startswith(b"\xff\xd8\xff"):
            media_type = "image/jpeg"
        elif contenido.startswith(b"\x89PNG\r\n\x1a\n"):
            media_type = "image/png"
        elif contenido.startswith((b"GIF87a", b"GIF89a")):
            media_type = "image/gif"
        elif contenido.startswith(b"RIFF") and contenido[8:12] == b"WEBP":
            media_type = "image/webp"
        else:
            raise ValueError("Formato de imagen remoto no soportado.")
        return contenido, media_type
    return DuxClient().get_imagen(url)


# =========================================================
# OBTENER IMAGEN PROTEGIDA DE DUX
# =========================================================

def get_producto_imagen_service(
    db: Session,
    producto_id: int,
) -> tuple[bytes, str] | None:

    imagen_url = get_producto_imagen_url(
        db=db,
        producto_id=producto_id,
    )

    if imagen_url is None:
        return None

    if imagen_url.startswith("db:"):
        imagen = db.get(ImagenProducto, int(imagen_url.removeprefix("db:")))
        if imagen is None or imagen.producto_id != producto_id or imagen.contenido is None:
            return None
        return imagen.contenido, imagen.media_type or "image/jpeg"

    return _obtener_imagen_catalogo(imagen_url)


def get_imagen_producto_service(
    db: Session,
    producto_id: int,
    imagen_id: int,
) -> tuple[bytes, str] | None:
    imagen = db.scalar(select(ImagenProducto).join(Producto).where(
        ImagenProducto.id == imagen_id,
        ImagenProducto.producto_id == producto_id,
        Producto.habilitado.is_(True),
        Producto.visible_tienda.is_(True),
    ))
    if imagen is None:
        return None
    if imagen.contenido is not None:
        return imagen.contenido, imagen.media_type or "image/jpeg"
    return _obtener_imagen_catalogo(imagen.url)


# =========================================================
# PRECIOS DEL CATÁLOGO MAYORISTA
# =========================================================

def _precios_publicos_para_producto(producto: Producto) -> bool:
    """Permite mostrar precios sin sesión sólo para la colección Bikinis."""
    categoria = producto.categoria
    if categoria is None:
        return False
    return categoria.slug.casefold() == "bikinis" or categoria.nombre.strip().casefold() == "bikinis"

def aplicar_datos_catalogo(
    producto: Producto,
    mostrar_precios: bool = True,
    reserva_local: Decimal = Decimal("0.00"),
) -> Producto:

    precios_por_lista = {
        precio.dux_id_lista: precio.precio
        for precio in producto.precios
        if precio.precio > 0
    }

    precio_mayorista: Decimal | None = (
        precios_por_lista.get(
            settings.DUX_LISTA_PRECIO_MAYORISTA_ID
        )
    )

    precio_24_productos: Decimal | None = (
        precios_por_lista.get(
            settings.DUX_LISTA_PRECIO_24_ID
        )
        or precio_mayorista
    )

    precios_visibles = mostrar_precios or _precios_publicos_para_producto(producto)
    producto.precio_mayorista = precio_mayorista if precios_visibles else None
    producto.precio_24_productos = (
        precio_24_productos if precios_visibles else None
    )

    stock_disponible = sumar_stock_fuente_activa(producto.stocks)

    producto.stock_disponible = max(
        stock_disponible - reserva_local,
        Decimal("0.00"),
    )
    producto.tiene_stock = (
        producto.stock_disponible > 0
    )

    return producto


# =========================================================
# OBTENER PRODUCTO POR ID
# =========================================================

def get_producto_service(
    db: Session,
    producto_id: int,
    mostrar_precios: bool = True,
) -> Producto | None:

    producto = get_producto(
        db,
        producto_id,
    )

    if producto is None:
        return None

    producto = aplicar_datos_catalogo(
        producto,
        mostrar_precios,
        Decimal(cantidades_reservadas(db, {producto.id}).get(producto.id, 0)),
    )
    reservas_talle = cantidades_reservadas_por_talle(db, {producto.id})
    producto.talles = _talles_catalogo(producto, reservas_talle)
    return producto


# =========================================================
# OBTENER PRODUCTO POR SLUG
# =========================================================

def get_producto_by_slug_service(
    db: Session,
    slug: str,
    mostrar_precios: bool = True,
) -> Producto | None:

    producto = get_producto_by_slug(
        db,
        slug,
    )

    if producto is None:
        return None

    producto = aplicar_datos_catalogo(
        producto,
        mostrar_precios,
        Decimal(cantidades_reservadas(db, {producto.id}).get(producto.id, 0)),
    )
    reservas_talle = cantidades_reservadas_por_talle(db, {producto.id})
    producto.talles = _talles_catalogo(producto, reservas_talle)
    return producto


# =========================================================
# LISTAR PRODUCTOS
# =========================================================

def get_productos_service(
    db: Session,
    buscar: str | None = None,
    categoria_id: int | None = None,
    categoria_nombre: str | None = None,
    subcategoria_id: int | None = None,
    marca_id: int | None = None,
    solo_habilitados: bool = True,
    con_stock: bool | None = None,
    solo_destacados: bool = False,
    page: int = 1,
    limit: int = 20,
    orden: str = "nombre_asc",
    mostrar_precios: bool = True,
) -> dict:

    productos, total, stock_unidades_total = get_productos(
        db=db,
        buscar=buscar,
        categoria_id=categoria_id,
        categoria_nombre=categoria_nombre,
        subcategoria_id=subcategoria_id,
        marca_id=marca_id,
        solo_habilitados=solo_habilitados,
        con_stock=con_stock,
        solo_destacados=solo_destacados,
        page=page,
        limit=limit,
        orden=orden,
    )

    reservas = cantidades_reservadas(db, {producto.id for producto in productos})
    reservas_talle = cantidades_reservadas_por_talle(db, {producto.id for producto in productos})
    for producto in productos:
        aplicar_datos_catalogo(
            producto,
            mostrar_precios,
            Decimal(reservas.get(producto.id, 0)),
        )
        producto.talles = _talles_catalogo(producto, reservas_talle)

    total_paginas = (
        ceil(total / limit)
        if total > 0
        else 0
    )

    return {
        "items": productos,
        "total": total,
        "page": page,
        "limit": limit,
        "total_paginas": total_paginas,
        "stock_unidades_total": stock_unidades_total,
    }
