import asyncio
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routers.carritoRouter import router as carrito_router
from app.api.routers.catalogoRouter import router as catalogo_router
from app.api.routers.categoriasRouter import router as categorias_router
from app.api.routers.marcasRouter import router as marcas_router
from app.api.routers.pedidosRouter import admin_router as pedidos_admin_router
from app.api.routers.adminProductosRouter import router as admin_productos_router
from app.api.routers.adminImagenesRouter import router as admin_imagenes_router
from app.api.routers.authRouter import router as auth_router
from app.api.routers.adminUsuariosRouter import router as admin_usuarios_router
from app.api.routers.adminClientesDuxRouter import router as admin_clientes_dux_router
from app.api.routers.adminConfiguracionRouter import router as admin_configuracion_router
from app.api.routers.adminMigracionWordpressRouter import router as admin_migracion_wordpress_router
from app.api.routers.adminTraficoRouter import router as admin_trafico_router
from app.api.routers.notificacionesRouter import router as notificaciones_router
from app.api.routers.resenasRouter import router as resenas_router
from app.api.routers.configuracionPublicaRouter import router as configuracion_publica_router
from app.api.routers.portadaInicioRouter import admin_router as portada_admin_router, public_router as portada_public_router
from app.api.routers.materialesClientesRouter import router as materiales_clientes_router, admin_router as materiales_clientes_admin_router
from app.api.routers.pedidosRouter import router as pedidos_router
from app.api.routers.productosRouter import router as productos_router
from app.api.routers.subcategoriasRouter import router as subcategorias_router
from app.core.config import settings
from app.services.compra_meta_service import habilitado as meta_habilitado, procesar_compras


@asynccontextmanager
async def lifespan(app: FastAPI):
    tarea = asyncio.create_task(procesar_compras()) if meta_habilitado() else None
    try:
        yield
    finally:
        if tarea:
            tarea.cancel()
            with suppress(asyncio.CancelledError):
                await tarea


app = FastAPI(
    lifespan=lifespan,
    title="Pupas Mayorista API",
    version="1.0.0",
)


app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    # El navegador puede reutilizar la autorización CORS durante un día y no
    # necesita enviar OPTIONS antes de cada consulta al catálogo.
    max_age=86_400,
)


app.include_router(
    productos_router
)
app.include_router(auth_router)
app.include_router(admin_usuarios_router)
app.include_router(admin_clientes_dux_router)
app.include_router(admin_configuracion_router)
app.include_router(admin_migracion_wordpress_router)
app.include_router(admin_trafico_router)
app.include_router(notificaciones_router)
app.include_router(resenas_router)
app.include_router(configuracion_publica_router)
app.include_router(portada_public_router)
app.include_router(portada_admin_router)
app.include_router(materiales_clientes_router)
app.include_router(materiales_clientes_admin_router)

app.include_router(
    categorias_router
)

app.include_router(
    subcategorias_router
)

app.include_router(
    marcas_router
)

app.include_router(
    catalogo_router
)

app.include_router(
    carrito_router
)

app.include_router(
    pedidos_router
)

app.include_router(
    pedidos_admin_router
)
app.include_router(
    admin_productos_router
)
app.include_router(admin_imagenes_router)


@app.get("/")
def root():
    return {
        "mensaje": "Pupas Mayorista API funcionando"
    }


@app.get("/api/health")
def health():
    return {
        "status": "ok"
    }
