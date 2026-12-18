from uuid import uuid4

from app.core.security import get_usuario_opcional
from app.main import app
from app.models.pedido import Pedido
from app.models.reserva_carrito import ReservaCarrito
from app.models.reserva_stock import ReservaStock
from app.models.usuario import Usuario
from tests.test_carrito import crear_producto
from tests.test_pedidos import pedido_payload


def sesion(id_usuario):
    app.dependency_overrides[get_usuario_opcional] = lambda: Usuario(
        id=id_usuario, nombre="Cliente", email=f"{id_usuario}@example.com", activo=True,
    )


def guardar(client, usuario, version, producto, cantidad):
    return client.put("/api/carrito/", json={
        "usuario_id": usuario, "version": version,
        "items": [{"producto_id": producto, "talle": "1", "cantidad": cantidad}] if cantidad else [],
    })


def test_sin_sesion_no_se_lee_ni_escribe(public_client):
    assert public_client.get("/api/carrito/").status_code == 401
    assert guardar(public_client, 1, 0, 1, 1).status_code == 401


def test_aislamiento_y_stock_solo_al_confirmar(client, db):
    producto = crear_producto(db, 1)
    producto.stocks_talles[0].cantidad = 10
    producto.stocks[0].stock_disponible = producto.stocks[0].stock_real = 10
    db.commit()
    assert guardar(client, 1, 0, producto.id, 8).status_code == 200
    sesion(2)
    assert client.get("/api/carrito/").json()["items"] == []
    assert guardar(client, 1, 1, producto.id, 1).status_code == 409
    assert guardar(client, 2, 0, producto.id, 6).json()["items"][0]["talles"][0]["disponible"] == 10
    assert db.query(ReservaCarrito).count() == db.query(ReservaStock).count() == 0
    datos = dict(pedido_payload(client, producto.id, 6), version_carrito=1,
                 usuario_carrito=2, intento_id=str(uuid4()))
    assert client.post("/api/pedidos/", json=datos).status_code == 201
    assert client.get("/api/carrito/").json()["items"] == []
    assert db.query(ReservaStock).one().cantidad == 6
    # Un reintento de un pedido anterior no debe borrar una compra nueva.
    assert guardar(client, 2, 2, producto.id, 1).status_code == 200
    assert client.post("/api/pedidos/", json=datos).status_code == 200
    assert client.get("/api/carrito/").json()["items"][0]["cantidad"] == 1
    sesion(1)
    respuesta = client.get("/api/carrito/")
    assert "no-store" in respuesta.headers["cache-control"]
    linea = respuesta.json()["items"][0]
    assert linea["cantidad"] == 8
    assert linea["stock_disponible"] == 4
    assert linea["talles"][0]["disponible"] == 4
    pedido = dict(pedido_payload(client, producto.id, 8), version_carrito=1, usuario_carrito=1)
    assert client.post("/api/pedidos/", json=pedido).status_code == 400
    assert client.get("/api/carrito/").json()["items"][0]["cantidad"] == 8
    assert db.query(Pedido).count() == 1


def test_version_desactualizada_no_pisa_ni_confirma_carrito(client, db):
    p = crear_producto(db, 2)
    db.commit()
    assert guardar(client, 1, 0, p.id, 3).json()["version"] == 1
    datos = dict(pedido_payload(client, p.id, 3), version_carrito=1, usuario_carrito=1)
    assert guardar(client, 1, 1, p.id, 5).json()["version"] == 2
    assert guardar(client, 1, 1, p.id, 0).status_code == 409
    for version in [1, 2, None]:
        r = client.post("/api/pedidos/", json=dict(datos, version_carrito=version))
        assert r.status_code == 409
        assert r.json()["detail"]["code"] == "CARRITO_MODIFICADO"
    assert db.query(Pedido).count() == db.query(ReservaStock).count() == 0
    assert client.get("/api/carrito/").json()["items"][0]["cantidad"] == 5
    assert guardar(client, 1, 2, p.id, 0).json()["items"] == []


def test_cambio_de_precio_conserva_carrito_y_producto_oculto_se_puede_quitar(client, db):
    p = crear_producto(db, 3)
    db.commit()
    guardar(client, 1, 0, p.id, 2)
    datos = dict(pedido_payload(client, p.id, 2), version_carrito=1, usuario_carrito=1)
    p.precios[0].precio *= 2
    db.commit()
    assert client.post("/api/pedidos/", json=datos).status_code == 409
    assert client.get("/api/carrito/").json()["version"] == 1
    p.visible_tienda = False
    db.commit()
    assert client.get("/api/carrito/").json()["items"][0]["talles"] == []
    assert guardar(client, 1, 1, p.id, 0).status_code == 200


RECUPERACION = "/api/carrito/recuperacion"


def test_recuperacion_voluntaria_sin_duplicar_ni_reservar(client, db):
    p = crear_producto(db, 1)
    otro = crear_producto(db, 2)
    db.commit()
    guardar(client, 1, 0, p.id, 3)
    datos = {"usuario_id": 1, "version": 1, "items": [
        {"producto_id": p.id, "talle": "1", "cantidad": 5},
        {"producto_id": otro.id, "talle": "1", "cantidad": 19},
        {"producto_id": 99999, "talle": "M", "cantidad": 1},
    ]}
    vista = client.post(RECUPERACION, json=datos).json()
    assert [linea["cantidad_final"] for linea in vista["items"]] == [5, 19, 0]
    assert vista["total"] == "1920.00"
    assert vista["items"][0]["precio_unitario"] == "80.00"
    assert client.get("/api/carrito/").json()["items"][0]["cantidad"] == 3
    datos["version_importes"] = vista["version_importes"]
    r = client.put(RECUPERACION, json=datos)
    assert r.status_code == 200
    assert [x["cantidad"] for x in r.json()["items"]] == [5, 19]
    assert client.put(RECUPERACION, json=datos).status_code == 409
    assert db.query(Pedido).count() == db.query(ReservaStock).count() == 0
    assert db.query(ReservaCarrito).count() == 0


def test_recuperacion_exige_stock_precio_y_sesion_vigentes(client, db):
    p = crear_producto(db, 1)
    db.commit()
    datos = {"usuario_id": 1, "version": 0, "items": [
        {"producto_id": p.id, "talle": "1", "cantidad": 10},
    ]}
    datos["version_importes"] = client.post(RECUPERACION, json=datos).json()["version_importes"]
    p.stocks_talles[0].cantidad = 4
    db.commit()
    assert client.put(RECUPERACION, json=datos).status_code == 409
    vista = client.post(RECUPERACION, json=datos).json()
    assert vista["items"][0]["cantidad_final"] == 4
    datos["version_importes"] = vista["version_importes"]
    p.precios[0].precio *= 2
    db.commit()
    assert client.put(RECUPERACION, json=datos).status_code == 409
    assert not client.get("/api/carrito/").json()["items"]
    sesion(2)
    assert client.post(RECUPERACION, json=datos).status_code == 409
    assert client.put(RECUPERACION, json=datos).status_code == 409
    assert not client.get("/api/carrito/").json()["items"]


def test_recuperacion_no_requiere_cambiar_cantidades_ya_guardadas(client, db):
    p = crear_producto(db, 1)
    db.commit()
    guardar(client, 1, 0, p.id, 6)
    datos = {"usuario_id": 1, "version": 1, "items": [
        {"producto_id": p.id, "talle": "1", "cantidad": 2},
    ]}
    vista = client.post(RECUPERACION, json=datos).json()
    assert vista["items"][0]["cantidad_final"] == 6
    guardar(client, 1, 1, p.id, 7)
    datos["version_importes"] = vista["version_importes"]
    assert client.put(RECUPERACION, json=datos).status_code == 409
    assert client.get("/api/carrito/").json()["items"][0]["cantidad"] == 7
