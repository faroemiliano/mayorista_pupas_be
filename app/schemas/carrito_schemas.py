from decimal import Decimal

from pydantic import BaseModel, Field, field_validator


class CarritoItemRequest(BaseModel):
    producto_id: int = Field(gt=0)
    talle: str = Field(default="1", min_length=1, max_length=30)
    cantidad: int = Field(gt=0)

    @field_validator("talle", mode="before")
    @classmethod
    def normalizar_talle(cls, valor):
        return str(valor).strip()


class CarritoCalcularRequest(BaseModel):
    items: list[CarritoItemRequest] = Field(
        min_length=1,
    )


class CarritoReservaRequest(BaseModel):
    items: list[CarritoItemRequest] = Field(default_factory=list, max_length=100)


class CarritoReservaResponse(BaseModel):
    items: list[CarritoItemRequest]
    expira_en: str | None


class CarritoItemResponse(BaseModel):
    producto_id: int
    dux_codigo: str
    nombre: str
    slug: str
    imagen_url: str | None
    cantidad: int
    talle: str
    precio_mayorista: Decimal
    precio_unitario: Decimal
    subtotal_sin_descuento: Decimal
    descuento_aplicado: Decimal
    subtotal: Decimal


class CarritoCalcularResponse(BaseModel):
    version_importes: str
    items: list[CarritoItemResponse]
    cantidad_productos_diferentes: int
    cantidad_unidades: int
    aplica_precio_24_productos: bool
    faltantes_para_precio_24: int
    subtotal_sin_descuento: Decimal
    descuento_aplicado: Decimal
    total: Decimal


class GuardarCarritoRequest(BaseModel):
    # Permite detectar un cambio de sesión en otra pestaña. La identidad
    # autorizada proviene siempre del token.
    usuario_id: int = Field(gt=0)
    version: int = Field(ge=0)
    items: list[CarritoItemRequest]

    @field_validator("items")
    @classmethod
    def lineas_unicas(cls, items):
        if len({(item.producto_id, item.talle) for item in items}) != len(items):
            raise ValueError("Hay productos repetidos para el mismo talle.")
        return items


class LineaGuardada(CarritoItemRequest):
    stock_disponible: int
    nombre: str
    imagen_url: str | None
    talles: list[dict]


class CarritoGuardadoResponse(BaseModel):
    usuario_id: int
    version: int
    items: list[LineaGuardada]


class LineaRecuperacion(CarritoItemRequest):
    nombre: str
    cantidad_cuenta: int
    cantidad_final: int
    precio_unitario: Decimal | None


class VistaRecuperacion(BaseModel):
    version: int
    items: list[LineaRecuperacion]
    version_importes: str | None
    total: Decimal | None


class ConfirmarRecuperacion(GuardarCarritoRequest):
    version_importes: str = Field(min_length=64, max_length=64)
