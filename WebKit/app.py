"""Application factory and server entry point for the web interface.

Provides image upload, analysis execution, result viewing, history browsing and
report export through server-rendered HTML pages. Core services (ingestion,
controller, storage) are injected from ``photoproof.core``; WebKit owns
presentation only.
"""

import io
import json
import logging
import tempfile
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import cast

import uvicorn
from fastapi import FastAPI, UploadFile
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, StreamingResponse
from starlette.staticfiles import StaticFiles
from starlette.templating import Jinja2Templates

from photoproof.contracts.analysis import AnalysisRequest, InputDescriptor
from photoproof.contracts.exceptions import ConfigurationError, InputRejectedError
from photoproof.core.bootstrap import Application
from photoproof.core.controller import AnalysisController
from photoproof.core.reporting import build_report, render_html, render_json, render_pdf
from photoproof.core.storage.store import BlobKind
from WebKit.components.status import StatusCache
from WebKit.security import SECURITY_HEADERS, WebSecurityMiddleware, is_loopback

_ASSETS = Path(__file__).resolve().parent
_LOG = logging.getLogger("photoproof.web")
NAVIGATION = (
    ("analyze", "Analyze"),
    ("compare", "Compare"),
    ("history", "History"),
    ("diagnostics", "Diagnostics"),
    ("about", "About"),
)
_COPY = {
    "analyze": ("Your investigation starts here.", "Analysis workspace"),
    "compare": ("A second perspective.", "Comparison workspace"),
    "history": ("A record you can return to.", "Analysis history"),
    "diagnostics": ("Know your environment.", "System diagnostics"),
    "about": ("Built for careful examination.", "About this application"),
}

MAX_UPLOAD_BYTES = 100 * 1024 * 1024  # 100 MiB, matches settings.resources.max_input_bytes


def create_app(*, services: Application) -> FastAPI:
    """Create routes around already-started injected core services; the caller owns them."""
    if not services.started:
        raise ConfigurationError(
            "WebKit requires started core services; run preflight and start first"
        )
    templates = Jinja2Templates(directory=str(_ASSETS))
    diagnostics = StatusCache()
    controller = AnalysisController(services)

    @asynccontextmanager
    async def lifespan(web: FastAPI) -> AsyncIterator[None]:
        web.state.services = services
        yield

    web = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None, debug=False)
    host = services.settings.ui.host
    web.add_middleware(WebSecurityMiddleware, host=host)
    web.mount(
        "/static", StaticFiles(directory=_ASSETS / "static", follow_symlink=False), name="static"
    )

    def render(
        request: Request,
        page: str,
        *,
        status: int = 200,
        extra: dict[str, object] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> HTMLResponse:
        core: Application = request.app.state.services
        context: dict[str, object] = {
            "identity": core.identity.application,
            "navigation": NAVIGATION,
            "page": page,
            "csrf_token": getattr(request.state, "csrf_token", ""),
            "title": _COPY.get(page, ("Page unavailable.", "Request error"))[0],
            "eyebrow": _COPY.get(page, ("", "Request error"))[1],
        }
        if extra:
            context.update(extra)
        return templates.TemplateResponse(
            request=request,
            name=f"pages/{page}.html",
            context=context,
            status_code=status,
            headers={**(headers or {}), **SECURITY_HEADERS},
        )

    # ------------------------------------------------------------------ index
    @web.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
    async def index(request: Request) -> RedirectResponse:
        return RedirectResponse(request.url_for("analyze"), status_code=303)

    # ------------------------------------------------------------------ page endpoints
    def endpoint(page: str) -> Callable[[Request], Awaitable[HTMLResponse]]:
        async def view(request: Request) -> HTMLResponse:
            extra = await diagnostics.get(services) if page == "diagnostics" else None
            return render(request, page, extra=extra)

        return view

    for page, _label in NAVIGATION:
        web.add_api_route(f"/{page}", endpoint(page), methods=["GET", "HEAD"], name=page)

    # ------------------------------------------------------------------ analyze: upload + run
    @web.api_route("/analyze", methods=["POST"], name="analyze_upload")
    async def analyze_upload(request: Request, file: UploadFile | None = None) -> HTMLResponse:
        """Accept an uploaded image, ingest it and submit analysis job."""
        core: Application = request.app.state.services

        if file is None or not file.filename:
            raise HTTPException(status_code=400, detail="No file provided")

        # Read uploaded file into memory (bounded by MAX_UPLOAD_BYTES)
        raw = await file.read()
        if len(raw) > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="File too large")

        # Write to a temp file for ingestion
        suffix = Path(file.filename).suffix.lower()
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
            tmp.write(raw)
            tmp_path = Path(tmp.name)

        try:
            # Ingest through the evidence store
            ingestion = core.ingestion()
            target, _ = ingestion.ingest_path(tmp_path, role="target")

            # Build analysis request
            request_obj = AnalysisRequest(
                target=InputDescriptor(
                    role="target",
                    sha256=target.sha256,
                    size=target.size,
                    media_format=target.media_format,
                ),
                profile=None,
                use_cache=False,
            )

            # Submit job to queue for asynchronous processing
            result = controller.submit(request_obj)

            # Return processing page
            return render(
                request,
                "processing",
                extra={
                    "run_id": result.run_id,
                },
            )
        except InputRejectedError as error:
            raise HTTPException(status_code=400, detail=str(error)) from None
        finally:
            tmp_path.unlink(missing_ok=True)

    @web.api_route(
        "/analyze/{run_id}/status",
        methods=["GET"],
        name="analyze_status",
        response_model=None,
    )
    async def analyze_status(request: Request, run_id: str) -> HTMLResponse | RedirectResponse:
        """Check job status and return progress."""
        core: Application = request.app.state.services

        # Read manifest to check status
        try:
            manifest = core.storage.read_json("manifests", f"{run_id}.json")
        except (FileNotFoundError, json.JSONDecodeError):
            raise HTTPException(status_code=404, detail="Run not found") from None

        if not isinstance(manifest, dict):
            raise HTTPException(status_code=500, detail="Invalid manifest format") from None

        status = manifest.get("status", "QUEUED")

        if status in ("COMPLETED", "FAILED", "ABORTED", "BLOCKED", "INCOMPLETE"):
            return RedirectResponse(
                request.url_for("analyze_results", run_id=run_id), status_code=303
            )

        return render(
            request,
            "processing",
            extra={
                "run_id": run_id,
                "status": status,
            },
        )

    @web.api_route("/jobs/{run_id}", methods=["GET"], name="job_status")
    async def job_status(request: Request, run_id: str) -> dict[str, object]:
        """Return JSON status of a job: run status and per-plugin execution states."""
        core: Application = request.app.state.services

        run = core.database().get_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Run not found") from None

        states = core.database().plugin_states(run_id)
        return {
            "run_id": run_id,
            "status": run.get("status", "CREATED"),
            "mode": run.get("mode", ""),
            "profile": run.get("profile", ""),
            "plugins": states,
            "finished_at": run.get("finished_at"),
        }

    @web.api_route("/compare", methods=["POST"], name="compare_upload")
    async def compare_upload(
        request: Request,
        reference_file: UploadFile | None = None,
        target_file: UploadFile | None = None,
    ) -> RedirectResponse:
        """Accept reference and target images, ingest them and run comparison analysis."""
        core: Application = request.app.state.services

        if reference_file is None or not reference_file.filename:
            raise HTTPException(status_code=400, detail="No reference file provided")
        if target_file is None or not target_file.filename:
            raise HTTPException(status_code=400, detail="No target file provided")

        # Read uploaded files into memory
        ref_raw = await reference_file.read()
        if len(ref_raw) > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="Reference file too large")

        target_raw = await target_file.read()
        if len(target_raw) > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="Target file too large")

        # Write to temp files for ingestion
        ref_suffix = Path(reference_file.filename).suffix.lower()
        target_suffix = Path(target_file.filename).suffix.lower()

        with tempfile.NamedTemporaryFile(delete=False, suffix=ref_suffix) as ref_tmp:
            ref_tmp.write(ref_raw)
            ref_tmp_path = Path(ref_tmp.name)

        with tempfile.NamedTemporaryFile(delete=False, suffix=target_suffix) as target_tmp:
            target_tmp.write(target_raw)
            target_tmp_path = Path(target_tmp.name)

        try:
            ingestion = core.ingestion()
            reference, _ = ingestion.ingest_path(ref_tmp_path, role="reference")
            target, _ = ingestion.ingest_path(target_tmp_path, role="target")

            request_obj = AnalysisRequest(
                target=InputDescriptor(
                    role="target",
                    sha256=target.sha256,
                    size=target.size,
                    media_format=target.media_format,
                ),
                reference=InputDescriptor(
                    role="reference",
                    sha256=reference.sha256,
                    size=reference.size,
                    media_format=reference.media_format,
                ),
                profile="comparison",
                use_cache=False,
            )

            result = controller.analyze(request_obj)

            return RedirectResponse(
                request.url_for("analyze_results", run_id=result.run_id), status_code=303
            )
        except InputRejectedError as error:
            raise HTTPException(status_code=400, detail=str(error)) from None
        finally:
            ref_tmp_path.unlink(missing_ok=True)
            target_tmp_path.unlink(missing_ok=True)

    @web.api_route("/analyze/{run_id}", methods=["GET", "HEAD"], name="analyze_results")
    async def analyze_results(request: Request, run_id: str) -> HTMLResponse:
        """Display analysis results for a run."""
        core: Application = request.app.state.services

        # Read manifest
        try:
            manifest = core.storage.read_json("manifests", f"{run_id}.json")
        except (FileNotFoundError, json.JSONDecodeError):
            raise HTTPException(status_code=404, detail="Run not found") from None

        if not isinstance(manifest, dict):
            raise HTTPException(status_code=500, detail="Invalid manifest format") from None

        # Build report
        try:
            report = build_report(manifest)
        except ValueError as error:
            raise HTTPException(status_code=500, detail=str(error)) from None

        return render(
            request,
            "results",
            extra={
                "run_id": run_id,
                "report": report,
                "manifest": manifest,
            },
        )

    # ------------------------------------------------------------------ history
    @web.api_route("/history", methods=["GET", "HEAD"], name="history_list")
    async def history_list(request: Request) -> HTMLResponse:
        """List previous analysis runs."""
        core: Application = request.app.state.services

        # List manifest files
        runs = []
        manifests_dir = core.storage.root / "manifests"
        if manifests_dir.is_dir():
            for manifest_file in sorted(manifests_dir.glob("*.json"), reverse=True):
                try:
                    manifest = json.loads(manifest_file.read_text())
                    runs.append(
                        {
                            "run_id": manifest.get("run_id", manifest_file.stem),
                            "status": manifest.get("status", "UNKNOWN"),
                            "profile": manifest.get("profile", "default"),
                            "created_at": manifest.get("created_at", ""),
                            "finished_at": manifest.get("finished_at", ""),
                        }
                    )
                except (json.JSONDecodeError, OSError):
                    continue

        return render(
            request,
            "history",
            extra={"runs": runs},
        )

    # ------------------------------------------------------------------ reports
    @web.api_route("/reports/{run_id}", methods=["GET", "HEAD"], name="report_view")
    async def report_view(request: Request, run_id: str) -> HTMLResponse:
        """View a forensic report for a run."""
        core: Application = request.app.state.services

        try:
            manifest = core.storage.read_json("manifests", f"{run_id}.json")
        except (FileNotFoundError, json.JSONDecodeError):
            raise HTTPException(status_code=404, detail="Run not found") from None

        if not isinstance(manifest, dict):
            raise HTTPException(status_code=500, detail="Invalid manifest format") from None

        try:
            report = build_report(manifest)
        except ValueError as error:
            raise HTTPException(status_code=500, detail=str(error)) from None

        return render(
            request,
            "report",
            extra={
                "run_id": run_id,
                "report": report,
                "manifest": manifest,
            },
        )

    @web.api_route("/reports/{run_id}/json", methods=["GET", "HEAD"], name="report_json")
    async def report_json(request: Request, run_id: str) -> StreamingResponse:
        """Export a forensic report as JSON."""
        core: Application = request.app.state.services

        try:
            manifest = core.storage.read_json("manifests", f"{run_id}.json")
        except (FileNotFoundError, json.JSONDecodeError):
            raise HTTPException(status_code=404, detail="Run not found") from None

        if not isinstance(manifest, dict):
            raise HTTPException(status_code=500, detail="Invalid manifest format") from None

        try:
            report = build_report(manifest)
            content = render_json(report)
        except ValueError as error:
            raise HTTPException(status_code=500, detail=str(error)) from None

        return StreamingResponse(
            io.StringIO(content),
            media_type="application/json",
            headers={
                "Content-Disposition": f'attachment; filename="report-{run_id}.json"',
                **SECURITY_HEADERS,
            },
        )

    @web.api_route("/reports/{run_id}/html", methods=["GET", "HEAD"], name="report_html")
    async def report_html_export(request: Request, run_id: str) -> StreamingResponse:
        """Export a forensic report as HTML."""
        core: Application = request.app.state.services

        try:
            manifest = core.storage.read_json("manifests", f"{run_id}.json")
        except (FileNotFoundError, json.JSONDecodeError):
            raise HTTPException(status_code=404, detail="Run not found") from None

        if not isinstance(manifest, dict):
            raise HTTPException(status_code=500, detail="Invalid manifest format") from None

        try:
            report = build_report(manifest)
            content = render_html(report)
        except ValueError as error:
            raise HTTPException(status_code=500, detail=str(error)) from None

        return StreamingResponse(
            io.StringIO(content),
            media_type="text/html",
            headers={
                "Content-Disposition": f'attachment; filename="report-{run_id}.html"',
                **SECURITY_HEADERS,
            },
        )

    @web.api_route("/reports/{run_id}/pdf", methods=["GET", "HEAD"], name="report_pdf")
    async def report_pdf_export(request: Request, run_id: str) -> StreamingResponse:
        """Export a forensic report as PDF."""
        core: Application = request.app.state.services

        try:
            manifest = core.storage.read_json("manifests", f"{run_id}.json")
        except (FileNotFoundError, json.JSONDecodeError):
            raise HTTPException(status_code=404, detail="Run not found") from None

        if not isinstance(manifest, dict):
            raise HTTPException(status_code=500, detail="Invalid manifest format") from None

        try:
            report = build_report(manifest)
            content = render_pdf(report)
        except ValueError as error:
            raise HTTPException(status_code=500, detail=str(error)) from None

        return StreamingResponse(
            io.BytesIO(content),
            media_type="application/pdf",
            headers={
                "Content-Disposition": f'attachment; filename="report-{run_id}.pdf"',
                **SECURITY_HEADERS,
            },
        )

    @web.api_route("/artifacts/{kind}/{sha256}", methods=["GET", "HEAD"], name="artifact_serve")
    async def artifact_serve(request: Request, kind: str, sha256: str) -> StreamingResponse:
        """Serve content-addressed artifacts from storage."""
        core: Application = request.app.state.services

        if kind not in ("artifacts", "objects"):
            raise HTTPException(status_code=400, detail="Invalid artifact kind")

        try:
            blob_path = core.storage.blob_path(cast(BlobKind, kind), sha256)
        except (ValueError, KeyError, OSError):
            raise HTTPException(status_code=404, detail="Artifact not found") from None

        if not blob_path.is_file():
            raise HTTPException(status_code=404, detail="Artifact not found") from None

        return StreamingResponse(
            blob_path.open("rb"),
            media_type="image/png",
            headers={
                **SECURITY_HEADERS,
            },
        )

    # ------------------------------------------------------------------ error handlers
    @web.exception_handler(HTTPException)
    async def http_error(request: Request, error: HTTPException) -> HTMLResponse:
        return render(request, "error", status=error.status_code, headers=error.headers)

    @web.exception_handler(Exception)
    async def server_error(request: Request, error: Exception) -> HTMLResponse:
        _LOG.error("Web request failed: %s", type(error).__name__, exc_info=error)
        return render(request, "error", status=500)

    return web


def serve(services: Application) -> None:
    """Run one local ASGI process using validated binding settings, without reload."""
    if not is_loopback(services.settings.ui.host):
        raise ConfigurationError("ui.host must remain loopback until authentication exists")
    server = uvicorn.Server(
        uvicorn.Config(
            create_app(services=services),
            host=services.settings.ui.host,
            port=services.settings.ui.port,
            proxy_headers=False,
            server_header=False,
            access_log=False,
        )
    )
    try:
        server.run()
    except SystemExit as error:
        if error.code not in {None, 0}:
            raise ConfigurationError(
                "cannot start web server; check ui.host/ui.port and local logs"
            ) from None
        raise
    if not server.started:
        raise ConfigurationError("cannot bind web server; change ui.port in settings.yaml")
