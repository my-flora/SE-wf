"""FastAPI entry point for a locally delivered Web application."""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .config import APP_SLUG, APP_VERSION, PRODUCT_NAME
from .db import init_db

HERE = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(HERE / "templates"))


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    yield


app = FastAPI(
    title=PRODUCT_NAME,
    version=APP_VERSION,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=lifespan,
)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])
app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")


@app.middleware("http")
async def same_origin_mutations(request, call_next):
    """Reject cross-site form posts against a local-only service.

    There is no login, so a malicious page in the same browser must not be
    able to make writes on the user's behalf.  Browsers send Origin for
    cross-site POST/PUT/PATCH/DELETE; non-browser local clients may omit it.
    """
    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        origin = request.headers.get("origin", "")
        host = request.headers.get("host", "")
        if origin and urlsplit(origin).netloc.lower() != host.lower():
            return JSONResponse({"ok": False, "error": "拒绝跨站写入"}, status_code=403)
    return await call_next(request)


@app.get("/health")
def health():
    return {"ok": True, "app": APP_SLUG, "version": APP_VERSION}


@app.get("/")
def home(request):
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={"product_name": PRODUCT_NAME, "app_version": APP_VERSION},
    )
