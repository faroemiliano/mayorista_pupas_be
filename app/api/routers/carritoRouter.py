from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Response,
    status,
)
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.core.security import require_cliente
from app.models.usuario import Usuario
from app.schemas.carrito_schemas import (
    CarritoGuardadoResponse,
    ConfirmarRecuperacion,
    VistaRecuperacion,
    GuardarCarritoRequest,
    CarritoCalcularRequest,
    CarritoCalcularResponse,
    CarritoReservaRequest,
    CarritoReservaResponse,
)
from app.services.carrito_guardado_service import (
    CarritoModificado, guardar_carrito, obtener_carrito, revisar_recuperacion, confirmar_recuperacion,
)
from app.services.carrito_service import (
    CarritoError,
    calcular_carrito_service,
    reservar_carrito_service,
)


router = APIRouter(
    prefix="/api/carrito",
    tags=["Carrito"],
)


@router.get("/", response_model=CarritoGuardadoResponse)
def leer_carrito(response: Response, db: Session = Depends(get_db), usuario: Usuario = Depends(require_cliente)):
    response.headers["Cache-Control"] = "private, no-store"
    return obtener_carrito(db, usuario.id)


@router.put("/", response_model=CarritoGuardadoResponse)
def actualizar_carrito(data: GuardarCarritoRequest, db: Session = Depends(get_db),
                       usuario: Usuario = Depends(require_cliente)):
    try:
        return guardar_carrito(db, usuario.id, data)
    except CarritoModificado as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@router.put("/reserva", response_model=CarritoReservaResponse)
def reservar_carrito(carrito: CarritoReservaRequest, db: Session = Depends(get_db), usuario: Usuario = Depends(require_cliente)):
    try:
        return reservar_carrito_service(db, carrito, usuario.id)
    except CarritoError as error:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(error)) from error


# =========================================================
# CALCULAR CARRITO
# =========================================================

@router.post(
    "/calcular",
    response_model=CarritoCalcularResponse,
)
def calcular_carrito(
    carrito: CarritoCalcularRequest,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(require_cliente),
):

    try:
        return calcular_carrito_service(
            db=db,
            carrito=carrito,
            usuario_id=usuario.id,
        )

    except CarritoError as error:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=error.detalle(),
        ) from error


@router.post("/recuperacion", response_model=VistaRecuperacion)
def revisar_seleccion(data: GuardarCarritoRequest, db: Session = Depends(get_db),
                      usuario: Usuario = Depends(require_cliente)):
    try:
        return revisar_recuperacion(db, usuario.id, data)
    except CarritoModificado as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except CarritoError as error:
        raise HTTPException(status_code=400, detail=f"Revisá primero tu carrito actual. {error}") from error


@router.put("/recuperacion", response_model=CarritoGuardadoResponse)
def recuperar_seleccion(data: ConfirmarRecuperacion, db: Session = Depends(get_db),
                        usuario: Usuario = Depends(require_cliente)):
    try:
        return confirmar_recuperacion(db, usuario.id, data)
    except (CarritoModificado, CarritoError) as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
