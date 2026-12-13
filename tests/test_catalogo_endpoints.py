from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.categoria import Categoria
from app.models.marca import Marca
from app.models.imagen_producto import ImagenProducto
from app.models.precio_producto import PrecioProducto
from app.models.producto import Producto
from app.models.stock_producto import StockProducto
from app.models.stock_talle_producto import StockTalleProducto
from app.models.subcategoria import Subcategoria


def crear_catalogo(db: Session) -> dict[str, int]:
    categoria = Categoria(
        dux_id=10,
        nombre="Bebés",
        slug="bebes",
        activo=True,
    )
    categoria_inactiva = Categoria(
        dux_id=20,
        nombre="Inactiva",
        slug="inactiva",
        activo=False,
    )

    abrigos = Subcategoria(
        dux_id=11,
        nombre="Abrigos",
        slug="bebes-abrigos",
        activo=True,
    )
    zapatitos = Subcategoria(
        dux_id=12,
        nombre="Zapatitos",
        slug="bebes-zapatitos",
        activo=True,
    )
    subcategoria_inactiva = Subcategoria(
        dux_id=13,
        nombre="Oculta",
        slug="bebes-oculta",
        activo=False,
    )

    categoria.subcategorias.extend([
        zapatitos,
        abrigos,
        subcategoria_inactiva,
    ])

    marca = Marca(
        dux_id=30,
        nombre="Acme",
        slug="acme",
        activo=True,
    )
    marca_inactiva = Marca(
        dux_id=31,
        nombre="Oculta",
        slug="marca-oculta",
        activo=False,
    )

    producto = Producto(
        dux_codigo="P-001",
        nombre="Campera bebé",
        slug="campera-bebe-p-001",
        imagen_url=(
            "https://erp.duxsoftware.com.ar/"
            "servicioimagenes/images/?id=ITEM-TEST"
        ),
        habilitado=True,
        categoria=categoria,
        subcategoria=abrigos,
        marca=marca,
    )
    producto.stocks.append(
        StockProducto(
            dux_id_deposito=1,
            nombre_deposito="Central",
            stock_real=5,
            stock_reservado=1,
            stock_disponible=4,
        )
    )
    producto.precios.extend([
        PrecioProducto(
            dux_id_lista=4710,
            nombre_lista="MAYORISTA",
            precio=12000,
        ),
        PrecioProducto(
            dux_id_lista=43406,
            nombre_lista="24 PRODUCTOS",
            precio=10500,
        ),
        PrecioProducto(
            dux_id_lista=22702,
            nombre_lista="MINORISTA",
            precio=15000,
        ),
    ])

    producto_inactivo = Producto(
        dux_codigo="P-002",
        nombre="Producto oculto",
        slug="producto-oculto-p-002",
        habilitado=False,
        categoria=categoria,
        subcategoria=zapatitos,
        marca=marca,
    )

    db.add_all([
        categoria,
        categoria_inactiva,
        marca,
        marca_inactiva,
        producto,
        producto_inactivo,
    ])
    db.commit()

    return {
        "categoria_id": categoria.id,
        "subcategoria_id": abrigos.id,
        "marca_id": marca.id,
        "producto_id": producto.id,
    }


def test_listar_categorias_activas_con_subcategorias(
    client: TestClient,
    db: Session,
):
    crear_catalogo(db)

    response = client.get(
        "/api/categorias/"
    )

    assert response.status_code == 200

    categorias = response.json()

    assert len(categorias) == 1
    assert categorias[0]["nombre"] == "Bebés"
    assert [
        item["nombre"]
        for item in categorias[0]["subcategorias"]
    ] == ["Abrigos", "Zapatitos"]


def test_listar_subcategorias_filtradas_por_categoria(
    client: TestClient,
    db: Session,
):
    ids = crear_catalogo(db)

    response = client.get(
        "/api/subcategorias/",
        params={
            "categoria_id": ids["categoria_id"],
        },
    )

    assert response.status_code == 200

    subcategorias = response.json()

    assert [
        item["nombre"]
        for item in subcategorias
    ] == ["Abrigos", "Zapatitos"]
    assert all(
        item["categoria"]["id"]
        == ids["categoria_id"]
        for item in subcategorias
    )


def test_listar_marcas_activas(
    client: TestClient,
    db: Session,
):
    crear_catalogo(db)

    response = client.get(
        "/api/marcas/"
    )

    assert response.status_code == 200
    assert [
        item["nombre"]
        for item in response.json()
    ] == ["Acme"]


def test_filtrar_productos_del_catalogo(
    client: TestClient,
    db: Session,
):
    ids = crear_catalogo(db)

    response = client.get(
        "/api/productos/",
        params={
            "categoria_id": ids["categoria_id"],
            "subcategoria_id": ids["subcategoria_id"],
            "marca_id": ids["marca_id"],
            "con_stock": True,
        },
    )

    assert response.status_code == 200

    resultado = response.json()

    assert resultado["total"] == 1
    assert resultado["stock_unidades_total"] == "4.00"
    assert resultado["items"][0]["dux_codigo"] == "P-001"
    assert resultado["items"][0]["precio_mayorista"] == "12000.00"
    assert resultado["items"][0]["precio_24_productos"] == "10500.00"
    assert resultado["items"][0]["stock_disponible"] == "4.00"
    assert resultado["items"][0]["tiene_stock"] is True
    assert "precios" not in resultado["items"][0]
    assert "costo" not in resultado["items"][0]


def test_catalogo_publico_oculta_agotados_y_los_muestra_al_reponer(
    public_client: TestClient,
    db: Session,
):
    ids = crear_catalogo(db)
    producto = db.get(Producto, ids["producto_id"])
    producto.stocks[0].stock_real = 0
    producto.stocks[0].stock_disponible = 0
    db.commit()

    agotados_publicos = public_client.get("/api/productos/")

    assert agotados_publicos.status_code == 200
    assert agotados_publicos.json()["total"] == 0

    producto.stocks[0].stock_real = 3
    producto.stocks[0].stock_disponible = 3
    db.commit()

    repuestos_publicos = public_client.get("/api/productos/")

    assert repuestos_publicos.status_code == 200
    assert repuestos_publicos.json()["total"] == 1
    assert repuestos_publicos.json()["items"][0]["id"] == producto.id
    assert repuestos_publicos.json()["items"][0]["stock_disponible"] == "3.00"


def test_visitante_puede_ver_precios_publicos_de_bikinis(
    public_client: TestClient,
    db: Session,
):
    categoria = Categoria(nombre="Bikinis", slug="bikinis", activo=True)
    producto = Producto(
        dux_codigo="BIKINI-PUBLICO",
        nombre="Bikini público",
        slug="bikini-publico",
        habilitado=True,
        categoria=categoria,
    )
    producto.stocks.append(StockProducto(
        dux_id_deposito=1,
        nombre_deposito="Central",
        stock_real=3,
        stock_reservado=0,
        stock_disponible=3,
    ))
    producto.precios.append(PrecioProducto(
        dux_id_lista=4710,
        nombre_lista="MAYORISTA",
        precio=12000,
    ))
    db.add(producto)
    db.commit()

    response = public_client.get("/api/productos/")

    assert response.status_code == 200
    assert response.json()["items"][0]["precio_mayorista"] == "12000.00"

    detalle = public_client.get(f"/api/productos/{producto.id}")

    assert detalle.status_code == 200
    assert detalle.json()["precio_mayorista"] == "12000.00"


def test_filtrar_por_nombre_de_categoria_incluye_variantes_migradas(
    client: TestClient,
    db: Session,
):
    """El filtro comercial debe incluir categorías que sólo difieren en mayúsculas."""
    ids = crear_catalogo(db)
    categoria_principal = db.get(Categoria, ids["categoria_id"])
    categoria_principal.nombre = "Bikinis"

    categoria_migrada = Categoria(
        dux_id=99,
        nombre="BIKINIS",
        slug="bikinis-migrada",
        activo=True,
    )
    producto_deshabilitado = Producto(
        dux_codigo="P-003",
        nombre="Bikini de migración",
        slug="bikini-migracion-p-003",
        habilitado=False,
        visible_tienda=False,
        categoria=categoria_migrada,
    )
    producto_deshabilitado.stocks.append(
        StockProducto(
            dux_id_deposito=1,
            nombre_deposito="Central",
            stock_real=6,
            stock_reservado=0,
            stock_disponible=6,
        )
    )
    db.add_all([categoria_migrada, producto_deshabilitado])
    db.commit()

    disponibles_web = client.get(
        "/api/productos/",
        params={
            "categoria_nombre": "bikinis",
            "con_stock": True,
        },
    )
    total_incluyendo_deshabilitados = client.get(
        "/api/productos/",
        params={
            "categoria_nombre": "bikinis",
            "con_stock": True,
            "solo_habilitados": False,
        },
    )

    assert disponibles_web.status_code == 200
    assert disponibles_web.json()["stock_unidades_total"] == "4.00"
    assert total_incluyendo_deshabilitados.status_code == 200
    assert total_incluyendo_deshabilitados.json()["stock_unidades_total"] == "10.00"


def test_catalogo_usa_solo_deposito_dux_al_activar_fuente_maestra(
    client: TestClient,
    db: Session,
    monkeypatch,
):
    from app.core.config import settings

    ids = crear_catalogo(db)
    producto = db.get(Producto, ids["producto_id"])
    producto.stocks[0].dux_id_deposito = -1
    producto.stocks[0].nombre_deposito = "WordPress temporal"
    producto.stocks.append(StockProducto(
        dux_id_deposito=2169,
        nombre_deposito="Depósito web",
        stock_real=3,
        stock_reservado=0,
        stock_disponible=3,
    ))
    producto.stocks.append(StockProducto(
        dux_id_deposito=9999,
        nombre_deposito="Otra sucursal",
        stock_real=40,
        stock_reservado=0,
        stock_disponible=40,
    ))
    db.commit()
    monkeypatch.setattr(settings, "DUX_SINCRONIZACION_HABILITADA", True)
    monkeypatch.setattr(settings, "DUX_ID_DEPOSITO", 2169)

    response = client.get("/api/productos/", params={"con_stock": True})

    assert response.status_code == 200
    assert response.json()["total"] == 1
    assert response.json()["items"][0]["stock_disponible"] == "3.00"


def test_catalogo_no_ofrece_stock_temporal_wordpress_en_modo_dux(
    client: TestClient,
    db: Session,
    monkeypatch,
):
    from app.core.config import settings

    ids = crear_catalogo(db)
    producto = db.get(Producto, ids["producto_id"])
    producto.origen = "wordpress"
    producto.dux_codigo = f"WP-{producto.wordpress_id or producto.id}"
    producto.stocks[0].dux_id_deposito = -1
    producto.stocks[0].nombre_deposito = "WordPress temporal"
    producto.stocks_talles.append(StockTalleProducto(
        talle="M",
        cantidad=4,
        origen="wordpress",
    ))
    db.commit()
    monkeypatch.setattr(settings, "DUX_SINCRONIZACION_HABILITADA", True)
    monkeypatch.setattr(settings, "DUX_ID_DEPOSITO", 2169)

    con_stock = client.get("/api/productos/", params={"con_stock": True}).json()
    detalle = client.get(f"/api/productos/{producto.id}").json()

    assert con_stock["total"] == 0
    assert detalle["stock_disponible"] == "0.00"
    assert detalle["tiene_stock"] is False
    assert detalle["talles"][0]["disponible"] == 0


def test_obtener_recursos_por_slug_y_responder_404(
    client: TestClient,
    db: Session,
):
    crear_catalogo(db)

    assert client.get(
        "/api/categorias/slug/bebes"
    ).status_code == 200
    assert client.get(
        "/api/subcategorias/slug/bebes-abrigos"
    ).status_code == 200
    assert client.get(
        "/api/marcas/slug/acme"
    ).status_code == 200
    assert client.get(
        "/api/productos/slug/campera-bebe-p-001"
    ).status_code == 200
    assert client.get(
        "/api/productos/999999"
    ).status_code == 404


def test_incluir_entidades_inactivas_bajo_demanda(
    client: TestClient,
    db: Session,
):
    crear_catalogo(db)

    categorias = client.get(
        "/api/categorias/",
        params={"solo_activas": False},
    ).json()
    marcas = client.get(
        "/api/marcas/",
        params={"solo_activas": False},
    ).json()

    assert len(categorias) == 2
    assert len(marcas) == 2


def test_precio_24_invalido_conserva_precio_mayorista(
    client: TestClient,
    db: Session,
):
    ids = crear_catalogo(db)

    precio_24 = db.scalar(
        select(PrecioProducto).where(
            PrecioProducto.producto_id
            == ids["producto_id"],
            PrecioProducto.dux_id_lista
            == 43406,
        )
    )
    precio_24.precio = 0
    db.commit()

    producto = client.get(
        f"/api/productos/{ids['producto_id']}"
    ).json()

    assert producto["precio_mayorista"] == "12000.00"
    assert producto["precio_24_productos"] == "12000.00"


def test_obtener_filtros_publicos_del_catalogo(
    client: TestClient,
    db: Session,
):
    crear_catalogo(db)

    response = client.get(
        "/api/catalogo/filtros"
    )

    assert response.status_code == 200

    filtros = response.json()

    assert [
        categoria["nombre"]
        for categoria in filtros["categorias"]
    ] == ["Bebés"]
    assert [
        subcategoria["nombre"]
        for subcategoria
        in filtros["categorias"][0]["subcategorias"]
    ] == ["Abrigos"]
    assert [
        marca["nombre"]
        for marca in filtros["marcas"]
    ] == ["Acme"]


def test_obtener_imagen_protegida_del_producto(
    client: TestClient,
    db: Session,
    monkeypatch,
):
    ids = crear_catalogo(db)
    imagen = b"\xff\xd8\xffcontenido-jpeg"

    def fake_get_imagen(self, url):
        assert "erp.duxsoftware.com.ar" in url
        return imagen, "image/jpeg"

    monkeypatch.setattr(
        "app.services.producto_service."
        "DuxClient.get_imagen",
        fake_get_imagen,
    )

    response = client.get(
        f"/api/productos/{ids['producto_id']}/imagen"
    )

    assert response.status_code == 200
    assert response.content == imagen
    assert response.headers["content-type"] == "image/jpeg"
    assert "max-age=3600" in response.headers[
        "cache-control"
    ]


def test_obtener_imagen_adicional_del_producto(
    client: TestClient,
    db: Session,
    monkeypatch,
):
    ids = crear_catalogo(db)
    imagen_producto = ImagenProducto(
        producto_id=ids["producto_id"],
        url="https://erp.duxsoftware.com.ar/segunda-imagen",
        orden=1,
        principal=False,
    )
    db.add(imagen_producto)
    db.commit()
    db.refresh(imagen_producto)

    monkeypatch.setattr(
        "app.services.producto_service.DuxClient.get_imagen",
        lambda self, url: (b"imagen-adicional", "image/webp"),
    )

    response = client.get(
        f"/api/productos/{ids['producto_id']}/imagenes/{imagen_producto.id}"
    )

    assert response.status_code == 200
    assert response.content == b"imagen-adicional"
    assert response.headers["content-type"] == "image/webp"

    response_otro_producto = client.get(
        f"/api/productos/{ids['producto_id'] + 999}/imagenes/{imagen_producto.id}"
    )
    assert response_otro_producto.status_code == 404
