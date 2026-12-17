from decimal import Decimal
from uuid import uuid4

import pytest

from app.models.pedido import Pedido
from app.models.reserva_stock import ReservaStock
from tests.test_carrito import crear_producto
from tests.test_pedidos import pedido_payload, version_carrito


def sin_pedido(db):
    assert db.query(Pedido).count() == 0
    assert db.query(ReservaStock).count() == 0


@pytest.mark.parametrize("precio", ["90.00", "100.01", "125.00"])
def test_revisar_cambio_de_precio_antes_de_reservar(client, db, precio):
    producto = crear_producto(db, 1)
    db.commit()
    datos = dict(pedido_payload(client, producto.id, 1), intento_id=str(uuid4()))
    producto.precios[0].precio = Decimal(precio)
    db.commit()
    rechazado = client.post("/api/pedidos/", json=datos)
    assert rechazado.status_code == 409
    assert rechazado.json()["detail"]["code"] == "IMPORTES_ACTUALIZADOS"
    sin_pedido(db)

    datos["version_importes"] = version_carrito(client, datos["items"])
    creado = client.post("/api/pedidos/", json=datos)
    assert creado.status_code == 201
    assert creado.json()["total"] == precio

    producto.precios[0].precio = Decimal("200")
    db.commit()
    reintento = client.post("/api/pedidos/", json=datos)
    assert reintento.status_code == 200
    assert reintento.json() == creado.json()
    assert db.query(ReservaStock).count() == 1


def test_perder_precio_24_exige_revisar_nuevamente(client, db):
    p = crear_producto(db, 2, Decimal("5100"), Decimal("4100"))
    db.commit()
    datos = pedido_payload(client, p.id, 24)
    p.stocks_talles[0].cantidad = 23
    db.commit()
    assert client.post("/api/pedidos/", json=datos).status_code == 400
    datos["items"][0]["cantidad"] = 23
    assert client.post("/api/pedidos/", json=datos).status_code == 409
    sin_pedido(db)
    datos["version_importes"] = version_carrito(client, datos["items"])
    pedido = client.post("/api/pedidos/", json=datos)
    assert pedido.status_code == 201
    assert pedido.json()["total"] == "117300.00"


def test_sin_version_y_precios_compensados_se_rechazan(client, db):
    a, b = crear_producto(db, 1), crear_producto(db, 2)
    db.commit()
    datos = pedido_payload(client, a.id, 1)
    datos.pop("version_importes")
    assert client.post("/api/pedidos/", json=datos).status_code == 409
    datos["items"].append({"producto_id": b.id, "cantidad": 1})
    datos["version_importes"] = version_carrito(client, datos["items"])
    a.precios[0].precio = Decimal("90")
    b.precios[0].precio = Decimal("110")
    db.commit()
    assert client.post("/api/pedidos/", json=datos).status_code == 409
    sin_pedido(db)
