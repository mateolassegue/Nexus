"""Point d'entrée FastAPI — Tekhnica AI Cockpit."""

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.config import get_settings
from app.database import Base, SessionLocal, engine
from app.routers import archives, auth, catalog, chains, chef, cluster, connectors, inbound_api, rag, tenants
from app.security import decode_token
from app.seed import seed_database
from app.services.resource_manager import get_configured_orchestrator, get_network_info
from app.services.ws_manager import ws_manager

settings = get_settings()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    Base.metadata.create_all(bind=engine)
    if settings.seed_demo_data:
        db = SessionLocal()
        try:
            seed_database(db, clean_start=settings.clean_start)
        finally:
            db.close()
    # Précharge uniquement si un Orchestrateur a déjà été choisi (ou en mode démo historique)
    configured_orch = get_configured_orchestrator()
    preload_model = configured_orch or (None if settings.clean_start else "lfm3:1.7b")
    if preload_model:
        try:
            import httpx
            ep = (settings.embedding_endpoint or "http://127.0.0.1:11434/v1").strip().rstrip("/")
            ollama_root = ep[:-3] if ep.endswith("/v1") else ep
            async with httpx.AsyncClient(timeout=15.0, verify=False, trust_env=False) as client:
                await client.post(
                    f"{ollama_root}/api/generate",
                    json={"model": preload_model, "prompt": "", "keep_alive": -1},
                )
        except Exception:
            pass
    yield


app = FastAPI(
    title="Tekhnica AI Cockpit — API",
    description=(
        "Plateforme multi-entreprises sécurisée pour piloter, diagnostiquer et éditer "
        "des chaînes d'agents IA locales (llama.cpp, Ollama, MLX, vLLM, LiteLLM) "
        "connectées à Qdrant (BGE-M3) et au stockage NAS privé."
    ),
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url="/redoc",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_origin_regex=r"^(vscode-webview://.*|vscode-file://.*|https?://(localhost|127\.0\.0\.1)(:\d+)?|https://.*\.trycloudflare\.com)$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    if request.url.path.startswith("/api/auth/"):
        response.headers["Cache-Control"] = "no-store"
    return response

app.include_router(auth.router)
app.include_router(tenants.router)
app.include_router(chains.router)
app.include_router(connectors.router)
app.include_router(catalog.router)
app.include_router(chef.router)
app.include_router(rag.router)
app.include_router(cluster.router)
app.include_router(inbound_api.router)
app.include_router(archives.router)


@app.get("/api/health", tags=["Système"], summary="Vérification de disponibilité de l'API")
def health():
    net = get_network_info()
    return {
        "status": "ok",
        "service": settings.app_name,
        "demo_mode": settings.demo_mode,
        "embedding_model": settings.embedding_model,
        "offline_ready": True,
        "network": {
            "lan_ip": net["lan_ip"],
            "active_port": net["active_port"],
            "access_url": net["access_url"],
        },
    }


@app.websocket("/ws/tenant")
async def tenant_websocket(
    websocket: WebSocket,
    tenant_id: Optional[str] = Query(default=None),
):
    """Flux WebSocket temps réel strictement cloisonné par entreprise."""
    token = websocket.cookies.get(settings.cookie_name)
    if not token:
        auth_header = websocket.headers.get("authorization", "")
        if auth_header.lower().startswith("bearer "):
            token = auth_header[7:].strip()

    if not token:
        await websocket.close(code=4401)
        return

    try:
        payload = decode_token(token)
    except Exception:
        await websocket.close(code=4401)
        return

    role = payload.get("role")
    user_tid = payload.get("tenant_id")
    if role == "admin_plateforme":
        channel = tenant_id or "platform"
    else:
        if not user_tid or (tenant_id and tenant_id != user_tid):
            await websocket.close(code=4403)
            return
        channel = user_tid

    await ws_manager.connect(channel, websocket)
    try:
        await websocket.send_json({"type": "connected", "channel": channel})
        while True:
            _ = await websocket.receive_text()
    except WebSocketDisconnect:
        ws_manager.disconnect(channel, websocket)
    except Exception:
        ws_manager.disconnect(channel, websocket)


# Mode package client autonome (1 seul processus) : sert frontend/dist si compilé
_FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"
if _FRONTEND_DIST.is_dir() and (_FRONTEND_DIST / "index.html").is_file():
    _ASSETS_DIR = _FRONTEND_DIST / "assets"
    if _ASSETS_DIR.is_dir():
        app.mount("/assets", StaticFiles(directory=str(_ASSETS_DIR)), name="frontend-assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def serve_spa(full_path: str):
        candidate = _FRONTEND_DIST / full_path
        if full_path and candidate.is_file():
            return FileResponse(str(candidate))
        return FileResponse(str(_FRONTEND_DIST / "index.html"))
