from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.orm import sessionmaker

from app.core.config import settings
from app.core.security import get_usuario_opcional
from app.main import app
from app.models.compra_meta import CompraMeta
from app.models.pedido import Pedido
from app.models.usuario import Usuario
from app.services import compra_meta_service as servicio
from tests.test_carrito import crear_producto
from tests.test_pedidos import pedido_payload

META = {"consentimiento": "v2", "fbp": "fb.1.1700000000000.12345", "ruta": "/producto/1/prueba"}


@pytest.fixture
def ventas(client, db, engine, monkeypatch):
    monkeypatch.setattr(settings, "META_PIXEL_ID", "123456")
    monkeypatch.setattr(settings, "META_ACCESS_TOKEN", "token-de-prueba")
    monkeypatch.setattr(settings, "META_ENVIOS_HABILITADOS", True)
    post = Mock(return_value=httpx.Response(200, json={"events_received": 1}))
    monkeypatch.setattr(servicio.httpx, "post", post)
    producto = crear_producto(db, 1)
    db.commit()
    admin = app.dependency_overrides[get_usuario_opcional]

    def comprar(meta=META, intento=None):
        app.dependency_overrides[get_usuario_opcional] = lambda: Usuario(id=1, rol="cliente", activo=True)
        try:
            payload = dict(pedido_payload(client, producto.id, 2), meta=meta, intento_id=intento)
            r = client.post("/api/pedidos/", json=payload, headers={"User-Agent": "Visita de prueba"})
            assert r.status_code in (200, 201), r.text
            assert "fbp" not in r.text
            return r.json()
        finally:
            app.dependency_overrides[get_usuario_opcional] = admin

    return comprar, post, lambda: servicio.enviar_siguiente(sessionmaker(engine))


def cambiar(client, pid, estado):
    r = client.patch(f"/api/admin/pedidos/{pid}/estado", json={"estado": estado})
    assert r.status_code == 200, r.text


def test_solo_envia_una_compra_pagada(client, ventas, db):
    comprar, post, procesar = ventas
    intento = str(uuid4())
    pedido = comprar(intento=intento)
    pid = pedido["id"]
    assert comprar(meta=None, intento=intento)["id"] == pid
    assert not procesar()
    cambiar(client, pid, "contactado")
    assert not procesar()
    cambiar(client, pid, "confirmado")
    cambiar(client, pid, "confirmado")
    post.assert_not_called()
    assert procesar()
    assert not procesar()
    evento = post.call_args.kwargs["json"]["data"][0]
    assert evento["event_name"] == "Purchase"
    assert evento["event_source_url"].endswith(META["ruta"])
    assert evento["user_data"] == {"client_user_agent": "Visita de prueba", "fbp": META["fbp"]}
    assert evento["custom_data"]["value"] == float(pedido["total"])
    assert evento["custom_data"]["currency"] == "ARS"
    assert evento["custom_data"]["contents"][0]["quantity"] == 2
    assert db.query(CompraMeta).count() == 0
    cambiar(client, pid, "contactado")
    cambiar(client, pid, "confirmado")
    assert not procesar()
    post.assert_called_once()


def test_lote_sin_permiso_y_cancelacion(client, ventas, db):
    comprar, post, procesar = ventas
    ids = [comprar(m)["id"] for m in (None, {}, {"fbp": META["fbp"]}, dict(META, fbp="mal"), META, META)]
    cambiar(client, ids.pop(), "cancelado")
    r = client.patch("/api/admin/pedidos/estado-lote", json={
        "estado": "confirmado", "pedidos": [{"id": pid} for pid in ids],
    })
    assert r.status_code == 200
    assert db.query(CompraMeta).count() == 1
    assert procesar() and not procesar()
    post.assert_called_once()


def test_revocar_pendientes_solo_de_la_cuenta(client, ventas, db):
    comprar, post, procesar = ventas
    pid = comprar()["id"]
    cambiar(client, pid, "confirmado")
    app.dependency_overrides[get_usuario_opcional] = lambda: Usuario(id=2, rol="cliente")
    assert client.delete("/api/pedidos/atribucion-meta").status_code == 204
    assert db.query(CompraMeta).count() == 1
    app.dependency_overrides[get_usuario_opcional] = lambda: Usuario(id=1, rol="cliente")
    assert client.delete("/api/pedidos/atribucion-meta").status_code == 204
    assert not procesar()
    post.assert_not_called()


def test_reintento_con_mismo_identificador_y_hora(client, ventas, db):
    comprar, post, procesar = ventas
    pid = comprar()["id"]
    post.side_effect = [httpx.ReadTimeout("prueba"), httpx.Response(200, json={"events_received": 1})]
    cambiar(client, pid, "confirmado")
    assert procesar() and not procesar()
    assert db.get(Pedido, pid).estado == "confirmado"
    db.get(CompraMeta, pid).proximo = 0
    db.commit()
    assert procesar() and not procesar()
    assert post.call_args_list[0] == post.call_args_list[1]


def test_sin_activacion_no_guarda_datos(ventas, monkeypatch, db):
    comprar, post, procesar = ventas
    monkeypatch.setattr(settings, "META_ENVIOS_HABILITADOS", False)
    comprar()
    assert not procesar()
    assert not db.query(CompraMeta).count()
    post.assert_not_called()


def test_error_de_meta_y_cancelacion_antes_del_reintento(client, ventas, db):
    comprar, post, procesar = ventas
    pid = comprar()["id"]
    post.return_value = httpx.Response(200, json={"events_received": 0})
    cambiar(client, pid, "confirmado")
    assert procesar()
    assert db.get(CompraMeta, pid).intentos == 1
    cambiar(client, pid, "cancelado")
    assert not procesar()
    assert db.query(CompraMeta).count() == 0
    post.assert_called_once()


def test_evento_vencido_no_se_envia(client, ventas, db):
    comprar, post, procesar = ventas
    pid = comprar()["id"]
    cambiar(client, pid, "confirmado")
    db.get(CompraMeta, pid).pagado -= 2 * servicio.DIA
    db.commit()
    assert procesar()
    post.assert_not_called()
    assert db.query(CompraMeta).count() == 0
