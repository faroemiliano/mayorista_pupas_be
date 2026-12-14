import base64
from io import BytesIO

import pytest
from PIL import Image

def test_visitante_no_puede_usar_carrito(public_client):
    response = public_client.post("/api/carrito/calcular", json={"items": []})
    assert response.status_code == 401


def test_visitante_no_puede_entrar_al_panel(public_client):
    assert public_client.get("/api/admin/pedidos/").status_code == 401
    assert public_client.get("/api/admin/productos/analitica").status_code == 401
    assert public_client.patch("/api/admin/pedidos/1/estado", json={"estado":"cancelado"}).status_code == 401


def test_visitante_no_puede_ver_mis_pedidos(public_client):
    assert public_client.get("/api/pedidos/mios").status_code == 401


def test_admin_operativo_no_accede_a_analitica_migracion_configuracion_ni_stock_por_talles(engine):
    from fastapi.testclient import TestClient
    from app.core.security import get_usuario_opcional
    from app.database.session import get_db
    from app.main import app
    from app.models.usuario import Usuario
    from sqlalchemy.orm import Session

    def override_get_db():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_usuario_opcional] = lambda: Usuario(
        id=2, email="operativa@test.local", nombre="Operativa", rol="admin_operativo", activo=True,
    )
    try:
        with TestClient(app) as operativa:
            assert operativa.get("/api/admin/pedidos/").status_code == 200
            assert operativa.get("/api/admin/productos/analitica").status_code == 403
            assert operativa.get("/api/admin/trafico").status_code == 403
            assert operativa.get("/api/admin/migracion-wordpress/resumen").status_code == 403
            assert operativa.patch("/api/admin/configuracion/dux/modo", json={"habilitado": True}).status_code == 403
            assert operativa.get("/api/admin/productos/stock-talles").status_code == 403
    finally:
        app.dependency_overrides.clear()


def test_admin_operativo_puede_cargar_foto_de_producto(engine, monkeypatch):
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import Session

    from app.core.security import get_usuario_opcional
    from app.database.session import get_db
    from app.main import app
    from app.models.producto import Producto
    from app.models.usuario import Usuario

    with Session(engine) as db:
        producto = Producto(
            dux_codigo="WEB-FOTO-OPERATIVA",
            nombre="Producto nuevo",
            slug="producto-nuevo-foto-operativa",
            origen="web",
        )
        db.add(producto)
        db.commit()
        producto_id = producto.id

    def override_get_db():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_usuario_opcional] = lambda: Usuario(
        id=2,
        email="operativa@test.local",
        nombre="Operativa",
        rol="admin_operativo",
        activo=True,
    )
    monkeypatch.setattr(
        "app.api.routers.adminProductosRouter.subir_imagen_producto",
        lambda **_kwargs: "https://imagenes.pupasmayorista.com.ar/foto.webp",
    )
    imagen = BytesIO()
    Image.new("RGB", (20, 20), "blue").save(imagen, format="PNG")

    try:
        with TestClient(app) as operativa:
            response = operativa.post(
                f"/api/admin/productos/{producto_id}/imagenes",
                json={
                    "nombre": "foto.png",
                    "media_type": "image/png",
                    "contenido_base64": base64.b64encode(imagen.getvalue()).decode(),
                    "principal": True,
                },
            )
        assert response.status_code == 201, response.text
    finally:
        app.dependency_overrides.clear()


def test_admin_tecnico_es_el_unico_que_accede_a_migracion_y_configuracion():
    from fastapi import HTTPException
    from app.core.security import require_admin_tecnico, require_admin_total
    from app.models.usuario import Usuario

    admin = Usuario(id=10, email="admin@test.local", nombre="Admin", rol="admin", activo=True)
    tecnico = Usuario(id=11, email="tecnico@test.local", nombre="Técnico", rol="admin_tecnico", activo=True)

    assert require_admin_total(admin) is admin
    assert require_admin_total(tecnico) is tecnico
    assert require_admin_tecnico(tecnico) is tecnico
    with pytest.raises(HTTPException) as error:
        require_admin_tecnico(admin)
    assert error.value.status_code == 403


def test_registro_guarda_perfil_comercial(public_client, db):
    from app.models.usuario import Usuario
    from sqlalchemy import select

    response = public_client.post("/api/auth/registro", json={
        "nombre": "Tienda Prueba",
        "apellido": "García",
        "email": "tienda.prueba@test.local",
        "telefono": "3415551234",
        "password": "password-seguro",
        "confirmar_password": "password-seguro",
        "provincia": "Santa Fe",
        "localidad_partido": "Rosario",
        "domicilio": "Calle Prueba 123",
        "canal_venta": "ambos",
        "tienda_online_url": "https://tienda.example.com",
    })

    assert response.status_code == 201, response.text
    usuario = db.scalar(select(Usuario).where(Usuario.email == "tienda.prueba@test.local"))
    assert usuario is not None
    assert usuario.apellido == "García"
    assert usuario.provincia == "Santa Fe"
    assert usuario.localidad_partido == "Rosario"
    assert usuario.domicilio == "Calle Prueba 123"
    assert usuario.canal_venta == "ambos"
    assert usuario.tienda_online_url == "https://tienda.example.com"
    assert usuario.estado_registro == "aprobado"
    assert response.json() == {
        "mensaje": "Registro completado. Ya podés ingresar y realizar pedidos. La compra mínima es de 6 prendas.",
        "estado": "aprobado",
    }

    login = public_client.post("/api/auth/login", json={
        "email": "tienda.prueba@test.local",
        "password": "password-seguro",
    })
    assert login.status_code == 200, login.text
    assert login.json()["usuario"]["estado_registro"] == "aprobado"


def test_registro_indica_en_espanol_cuando_falta_apellido(public_client):
    response = public_client.post("/api/auth/registro", json={
        "nombre": "Tienda Prueba",
        "apellido": "",
        "email": "sin.apellido@test.local",
        "telefono": "3415551234",
        "password": "password-seguro",
        "confirmar_password": "password-seguro",
        "provincia": "Santa Fe",
        "localidad_partido": "Rosario",
        "domicilio": "Calle Prueba 123",
        "canal_venta": "ambos",
    })

    assert response.status_code == 422
    assert response.json()["detail"][0]["msg"] == "Ingresá tu apellido."


def test_admin_conserva_historial_de_registros(client, db):
    from app.models.usuario import Usuario

    for index, estado in enumerate(("pendiente", "aprobado", "rechazado"), start=1):
        db.add(Usuario(email=f"cliente{index}@test.local", nombre=f"Cliente {index}", rol="cliente", estado_registro=estado))
    db.commit()

    response = client.get("/api/admin/usuarios/")
    assert response.status_code == 200
    assert {usuario["estado_registro"] for usuario in response.json()} == {"pendiente", "aprobado", "rechazado"}


def test_visitante_puede_ver_precios(public_client, db):
    from app.models.producto import Producto
    from app.models.precio_producto import PrecioProducto
    from app.models.stock_producto import StockProducto
    producto = Producto(dux_codigo="PUBLICO", nombre="Público", slug="publico", habilitado=True)
    producto.precios.append(PrecioProducto(dux_id_lista=4710, nombre_lista="Mayorista", precio=1000))
    producto.stocks.append(StockProducto(
        dux_id_deposito=1,
        nombre_deposito="Central",
        stock_real=1,
        stock_reservado=0,
        stock_disponible=1,
    ))
    db.add(producto)
    db.commit()
    response = public_client.get("/api/productos/")
    assert response.status_code == 200
    assert response.json()["items"][0]["precio_mayorista"] == "1000.00"

    detalle = public_client.get(f"/api/productos/{producto.id}")
    assert detalle.status_code == 200
    assert detalle.json()["precio_mayorista"] == "1000.00"

    por_slug = public_client.get("/api/productos/slug/publico")
    assert por_slug.status_code == 200
    assert por_slug.json()["precio_mayorista"] == "1000.00"


def test_token_invalido_no_bloquea_usuario_opcional(db):
    from fastapi.security import HTTPAuthorizationCredentials
    from app.core.security import get_usuario_opcional

    credentials = HTTPAuthorizationCredentials(
        scheme="Bearer",
        credentials="token-vencido",
    )

    assert get_usuario_opcional(credentials=credentials, db=db) is None
import pytest
