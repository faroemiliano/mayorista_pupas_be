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
