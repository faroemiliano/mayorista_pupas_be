from uuid import uuid4

from app.core.security import get_usuario_opcional
from app.main import app
from app.models.notificacion import Notificacion
from app.models.pedido import Pedido
from app.models.reserva_stock import ReservaStock
from app.models.usuario import Usuario
from tests.test_carrito import crear_producto
from tests.test_pedidos import pedido_payload, version_carrito


def test_reintento_recupera_ultima_unidad_sin_duplicar_efectos(client, db):
    producto = crear_producto(db, 1)
    db.commit()
    intento = str(uuid4())
    datos = dict(pedido_payload(client, producto.id, 100), intento_id=intento)
    primero = client.post("/api/pedidos/", json=datos)
    assert primero.status_code == 201
    avisos = db.query(Notificacion).count()
    segundo = client.post("/api/pedidos/", json=datos)
    assert segundo.status_code == 200
    assert segundo.json() == primero.json()
    assert client.get(f"/api/pedidos/intentos/{intento}").json() == primero.json()
    assert db.query(Pedido).count() == db.query(ReservaStock).count() == 1
    assert db.query(Notificacion).count() == avisos > 0
    datos["items"][0]["cantidad"] = 1
    assert client.post("/api/pedidos/", json=datos).status_code == 409


def test_nueva_compra_e_intentos_aislados_por_usuario(client, db):
    producto = crear_producto(db, 1)
    db.commit()
    datos = dict(pedido_payload(client, producto.id, 2), intento_id=str(uuid4()))
    primero = client.post("/api/pedidos/", json=datos)
    otro = client.post("/api/pedidos/", json=dict(datos, intento_id=str(uuid4())))
    assert primero.status_code == otro.status_code == 201
    assert primero.json()["codigo"] != otro.json()["codigo"]
    app.dependency_overrides[get_usuario_opcional] = lambda: Usuario(
        id=2, nombre="Otra", email="otra@example.com", rol="cliente", activo=True,
    )
    assert client.get(f"/api/pedidos/intentos/{datos['intento_id']}").status_code == 404
    assert client.post("/api/pedidos/", json=datos).status_code == 201
    assert db.query(ReservaStock).count() == 3


def test_error_de_stock_no_consume_intento(client, db):
    producto = crear_producto(db, 1)
    db.commit()
    datos = dict(pedido_payload(client, producto.id, 101), intento_id=str(uuid4()))
    assert client.post("/api/pedidos/", json=datos).status_code == 400
    datos["items"][0]["cantidad"] = 1
    datos["version_importes"] = version_carrito(client, datos["items"])
    assert client.post("/api/pedidos/", json=datos).status_code == 201
