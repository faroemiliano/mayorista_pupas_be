from datetime import datetime, timezone

from app.models.usuario import Usuario
from app.models.usuario_wordpress import UsuarioWordpress

URL = "/api/admin/usuarios/paginados"


def test_tipos_de_aprobacion_y_filtros(client, db):
    def crear(nombre, estado="aprobado", dia=15, **extra):
        usuario = Usuario(nombre=nombre, email=f"{nombre}@test.local", estado_registro=estado,
                          creado_en=datetime(2026, 12, dia, 12, tzinfo=timezone.utc), **extra)
        db.add(usuario)
        db.flush()
        return usuario.id

    manuel = crear("Manuel", "pendiente", dia=13)
    crear("Ana", password_hash="privado")
    crear("AnaDos", dia=16)
    crear("Anterior", dia=10)
    crear("Migrado", origen="wordpress")
    crear("Mixto", origen="web+wordpress")
    vinculado = crear("Vinculado")
    db.add(UsuarioWordpress(usuario_id=vinculado, wordpress_id=99, email_original="x@test.local"))
    crear("Pendiente", "pendiente")
    crear("Rechazo", "rechazado")
    crear("Admin", rol="admin")
    db.commit()

    def listar(**params):
        respuesta = client.get(URL, params=params)
        assert respuesta.status_code == 200, respuesta.text
        return respuesta.json()

    def actualizar(uid, estado):
        respuesta = client.patch(f"/api/admin/usuarios/{uid}/estado", json={"estado": estado})
        assert respuesta.status_code == 200

    actualizar(manuel, "aprobado")
    actualizar(manuel, "aprobado")
    todos = listar()
    assert todos["totales_aprobacion"] == {"manual": 1, "automatica": 2}
    assert todos["totales_estado"] == {"pendiente": 1, "rechazado": 1, "aprobado": 7}
    assert todos["total"] == 9
    assert all("password_hash" not in u for u in todos["items"])
    tipos = {u["nombre"]: u["tipo_aprobacion"] for u in todos["items"]}
    assert tipos["Migrado"] == tipos["Mixto"] == tipos["Vinculado"] == "wordpress"
    assert tipos["Pendiente"] is tipos["Anterior"] is tipos["Rechazo"] is None
    assert listar(tipo_aprobacion="manual")["items"][0]["id"] == manuel
    auto = listar(tipo_aprobacion="automatica", buscar="ana", page=2, limit=1)
    assert auto["total_paginas"] == auto["total"] == 2
    assert [u["nombre"] for u in auto["items"]] == ["Ana"]
    assert listar(tipo_aprobacion="manual", buscar="Ana")["total"] == 0
    assert listar(tipo_aprobacion="manual", estado="pendiente")["total"] == 0
    uid = auto["items"][0]["id"]
    actualizar(uid, "rechazado")
    assert listar(tipo_aprobacion="automatica")["total"] == 1
    actualizar(uid, "aprobado")
    assert listar()["totales_aprobacion"] == {"manual": 2, "automatica": 1}
    assert client.get(URL, params={"tipo_aprobacion": "invalido"}).status_code == 422


def test_pedidos_por_aprobacion_con_totales_y_paginacion(client, db):
    from decimal import Decimal
    from app.models.pedido import Pedido
    from tests.test_carrito import crear_producto
    from tests.test_pedidos import pedido_payload

    fecha = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)
    for uid, origen in [(1, "web"), (2, "web"), (3, "wordpress")]:
        db.add(Usuario(id=uid, nombre="Prueba", email=f"pedido{uid}@test.local",
                       origen=origen, creado_en=fecha, estado_registro="aprobado"))
    producto = crear_producto(db, 1)
    db.commit()
    assert client.patch(f"/api/admin/usuarios/2/estado", json={"estado": "aprobado"}).status_code == 200
    for cantidad, uid in enumerate([1, 1, 2, 3], start=1):
        r = client.post("/api/pedidos/", json=pedido_payload(client, producto.id, cantidad))
        assert r.status_code == 201, r.text
        pedido = db.get(Pedido, r.json()["id"])
        pedido.usuario_id = uid
        pedido.creado_en = fecha
        if cantidad == 2:
            pedido.estado = "confirmado"
        db.commit()

    def listar(**params):
        r = client.get("/api/admin/pedidos/", params=params)
        assert r.status_code == 200, r.text
        return r.json()

    assert listar()["total"] == 4
    auto = listar(tipo_aprobacion="automatica", orden="total_desc", limit=1, page=2)
    assert auto["total"] == auto["total_paginas"] == 2
    assert auto["conteos_estado"]["confirmado"] == auto["conteos_estado"]["pendiente"] == 1
    assert auto["items"][0]["cantidad_unidades"] == 1
    assert Decimal(auto["importe_total"]) == 300
    pagado = listar(tipo_aprobacion="automatica", estado="confirmado", buscar="Ana",
                    fecha_desde="2026-12-20", fecha_hasta="2026-12-20")
    assert pagado["total"] == 1 and Decimal(pagado["importe_total"]) == 200
    assert pagado["conteos_estado"] == auto["conteos_estado"]
    assert listar(tipo_aprobacion="automatica", fecha_desde="2026-12-21")["total"] == 0
    assert listar(tipo_aprobacion="automatica", buscar="Inexistente")["total"] == 0
    assert listar(tipo_aprobacion="manual")["items"][0]["usuario_id"] == 2
    assert listar(tipo_aprobacion="manual")["total"] == 1
    wp = listar(tipo_aprobacion="automatica", origen="wordpress")
    assert wp["total"] == sum(wp["conteos_estado"].values()) == 0
    assert client.get("/api/admin/pedidos/?tipo_aprobacion=invalido").status_code == 422
