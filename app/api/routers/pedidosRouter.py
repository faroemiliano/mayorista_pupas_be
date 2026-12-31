from datetime import date
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.core.security import es_administrador, require_admin, require_cliente
from app.models.usuario import Usuario
from app.schemas.pedido_schemas import (
    PedidoCreateRequest,
    PedidoEstado,
    PedidoEstadoLoteRequest,
    PedidoEstadoRequest,
    PedidoListadoResponse,
    PedidoResponse,
    EnviarDuxRequest,
)
from app.services.dux_pedido_service import (
    DuxPedidoError,
    enviar_pedido_dux,
    enviar_pedido_dux_en_segundo_plano,
    envio_automatico_dux_habilitado,
)
from app.services.compra_meta_service import revocar_atribucion
from app.services.pedido_service import (
    PedidoError,
    IntentoIncompatible,
    ImportesActualizados,
    buscar_intento,
    actualizar_estado_pedido_service,
    actualizar_estados_pedidos_lote_service,
    crear_pedido_service,
    get_mis_pedidos_service,
    get_pedido_detalle_service,
    get_pedidos_admin_service,
)


router = APIRouter(prefix="/api/pedidos", tags=["Pedidos"])
admin_router = APIRouter(prefix="/api/admin/pedidos", tags=["Administración - Pedidos"], dependencies=[Depends(require_admin)])


@router.post("/", response_model=PedidoResponse, status_code=status.HTTP_201_CREATED)
def crear_pedido(
    data: PedidoCreateRequest,
    request: Request,
    response: Response,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(require_cliente),
):
    try:
        pedido, creado = crear_pedido_service(db, data, usuario, agente=request.headers.get("user-agent", ""))
        if not creado:
            response.status_code = status.HTTP_200_OK
            return pedido
        if envio_automatico_dux_habilitado():
            background_tasks.add_task(enviar_pedido_dux_en_segundo_plano, pedido.id)
        return pedido
    except (IntentoIncompatible, ImportesActualizados) as error:
        raise HTTPException(status_code=409, detail=error.detalle) from error
    except PedidoError as error:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=error.detalle) from error


@router.get("/intentos/{intento_id}", response_model=PedidoResponse)
def recuperar_intento(
    intento_id: UUID,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(require_cliente),
):
    pedido = buscar_intento(db, usuario.id, str(intento_id))
    if pedido is None:
        raise HTTPException(status_code=404, detail="Intento sin pedido registrado.")
    return pedido


@router.delete("/atribucion-meta", status_code=204)
def retirar_consentimiento(db: Session = Depends(get_db), usuario: Usuario = Depends(require_cliente)):
    revocar_atribucion(db, usuario.id)


@router.get("/mios", response_model=PedidoListadoResponse)
def listar_mis_pedidos(
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=10, ge=1, le=50),
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(require_cliente),
):
    return get_mis_pedidos_service(db, usuario.id, page, limit)


@router.get("/{referencia}", response_model=PedidoResponse)
def obtener_pedido(
    referencia: str,
    origen: Literal["tienda", "wordpress"] | None = Query(default=None),
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(require_cliente),
):
    pedido = get_pedido_detalle_service(
        db,
        referencia,
        usuario.id,
        origen=origen,
        puede_ver_todos=es_administrador(usuario),
    )
    if pedido is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Pedido no encontrado.")
    return pedido


@admin_router.get("/", response_model=PedidoListadoResponse)
def listar_pedidos_admin(
    estado: str | None = Query(default=None, max_length=40),
    tipo_aprobacion: Literal["automatica", "manual"] | None = None,
    origen: str = Query(default="todos", pattern="^(todos|tienda|wordpress)$"),
    buscar: str | None = Query(default=None, max_length=150),
    orden: Literal["fecha_desc", "total_desc", "total_asc", "unidades_desc", "unidades_asc"] = "fecha_desc",
    fecha_desde: date | None = None,
    fecha_hasta: date | None = None,
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
):
    try:
        return get_pedidos_admin_service(
            db, estado, page, limit,
            buscar=buscar,
            fecha_desde=fecha_desde,
            fecha_hasta=fecha_hasta,
            origen=origen,
            orden=orden,
            tipo_aprobacion=tipo_aprobacion,
        )
    except PedidoError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@admin_router.get("/{pedido_id}", response_model=PedidoResponse)
def obtener_pedido_admin(
    pedido_id: int,
    origen: Literal["tienda", "wordpress"] = Query(default="tienda"),
    db: Session = Depends(get_db),
):
    pedido = get_pedido_detalle_service(
        db,
        str(pedido_id),
        usuario_id=0,
        origen=origen,
        puede_ver_todos=True,
    )
    if pedido is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Pedido no encontrado.")
    return pedido


@admin_router.patch("/{pedido_id}/estado", response_model=PedidoResponse)
def actualizar_estado_pedido(
    pedido_id: int,
    data: PedidoEstadoRequest,
    db: Session = Depends(get_db),
):
    try:
        pedido = actualizar_estado_pedido_service(db, pedido_id, data.estado, data.origen, data.estado_anterior)
    except PedidoError as error:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(error)) from error
    if pedido is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Pedido no encontrado.")
    return pedido


@admin_router.patch("/estado-lote")
def actualizar_estado_pedidos_lote(
    data: PedidoEstadoLoteRequest,
    db: Session = Depends(get_db),
):
    try:
        return actualizar_estados_pedidos_lote_service(
            db,
            [(item.id, item.origen, item.estado_anterior) for item in data.pedidos],
            data.estado,
        )
    except PedidoError as error:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(error)) from error


@admin_router.post("/{pedido_id}/enviar-dux", response_model=PedidoResponse)
def enviar_a_dux(pedido_id: int, data: EnviarDuxRequest, db: Session = Depends(get_db)):
    try: return enviar_pedido_dux(db, pedido_id, data.id_personal)
    except DuxPedidoError as error: raise HTTPException(status_code=400, detail=str(error)) from error
