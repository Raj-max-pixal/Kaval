"""Kavalan CoWork API.

    uvicorn backend.main:app --host 127.0.0.1 --port 8000
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from backend.admin import routes as admin_routes
from backend.analysis import routes as analysis_routes
from backend.auth import routes as auth_routes
from backend.cases import folders, routes as case_routes
from backend.chat import routes as chat_routes
from backend.config import get_settings
from backend.db.database import check_database_role
from backend.docs import routes as document_routes

settings = get_settings()


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    check_database_role()
    yield


# The /docs and /redoc pages load scripts from the internet, so they are off.
# /openapi.json still works offline and can be imported into any API client.
app = FastAPI(title="Kavalan CoWork", lifespan=lifespan, docs_url=None, redoc_url=None)


@app.middleware("http")
async def protect_responses(request: Request, call_next):
    """Reject changes sent from other websites, and never cache responses."""
    origin = request.headers.get("origin")
    own = f"{request.url.scheme}://{request.url.netloc}"
    if (request.method not in ("GET", "HEAD", "OPTIONS") and origin
            and origin != own and origin not in settings.frontend_origins):
        return JSONResponse({"detail": {"code": "BAD_ORIGIN", "message": "Unknown origin."}}, 403)
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


app.add_middleware(CORSMiddleware, allow_origins=settings.frontend_origins, allow_credentials=True,
                   allow_methods=["*"], allow_headers=["Content-Type"],
                   expose_headers=["Content-Disposition"])
app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


app.include_router(auth_routes.router)
app.include_router(admin_routes.router)
app.include_router(folders.router)
app.include_router(case_routes.router)
app.include_router(analysis_routes.router)
app.include_router(chat_routes.router)
app.include_router(document_routes.router)
