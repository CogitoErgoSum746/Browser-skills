from __future__ import annotations

import logging
import re
from ipaddress import ip_address
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel, Field

from backend.config import load_config
from backend.gemini_generate import generate_code
from backend.recorder_service import LLMRecorderService
from backend.script_runner import (
    run_python_script,
    validate_script_arguments,
    validate_script_environment,
)


logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

config = load_config()
config.recordings_dir.mkdir(parents=True, exist_ok=True)
config.scripts_dir.mkdir(parents=True, exist_ok=True)

app = FastAPI(
    title="Browser Skills API",
    version="1.1.0",
    description="Prototype API for local browser recording, Gemini code generation, and script execution.",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"] if "*" in config.allowed_origins else config.allowed_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)

recorder = LLMRecorderService(
    headless=config.playwright_headless,
    launch_args=config.playwright_launch_args,
)

SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
RESERVED_FRONTEND_PATHS = {
    "api",
    "api/v1",
    "docs",
    "redoc",
    "openapi.json",
    "healthz",
    "readyz",
}


class HealthResponse(BaseModel):
    status: str
    environment: str
    local_frontend_ready: bool


class StartRequest(BaseModel):
    goal: str = Field(min_length=3, max_length=2000)


class StopRequest(BaseModel):
    filename: str = Field(min_length=1, max_length=255)


class StopResponse(BaseModel):
    status: str
    recording_id: str
    json_path: str
    md_path: str


class GenerateRequest(BaseModel):
    goal: str = Field(min_length=3, max_length=2000)
    filename: str = Field(min_length=1, max_length=255)
    recording_id: Optional[str] = None
    json_path: Optional[str] = None
    md_path: Optional[str] = None


class GenerateResponse(BaseModel):
    status: str
    logic_summary: str
    code: str
    file_path: str
    run_command: str
    script_name: str
    download_url: str


class ScriptMetadata(BaseModel):
    name: str
    download_url: str


class ListScriptsResponse(BaseModel):
    scripts: list[ScriptMetadata]


class ExecuteScriptRequest(BaseModel):
    arguments: list[str] = Field(default_factory=list)
    environment: dict[str, str] = Field(default_factory=dict)
    stdin: Optional[str] = Field(default=None, max_length=20000)
    timeout_seconds: Optional[int] = Field(default=None, ge=1)


class ExecuteScriptResponse(BaseModel):
    status: str
    script_name: str
    command: list[str]
    exit_code: Optional[int]
    timed_out: bool
    duration_seconds: float
    stdout: str
    stderr: str


def _normalize_filename(value: str, default_stem: str) -> str:
    cleaned = SAFE_FILENAME_RE.sub("_", value.strip())
    cleaned = cleaned.replace("/", "_").replace("\\", "_").strip("._")
    return cleaned or default_stem


def _is_loopback_host(host: Optional[str]) -> bool:
    if not host:
        return False
    if host == "localhost":
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


def _is_local_request(request: Request) -> bool:
    client = request.client
    if client is None:
        return False
    return _is_loopback_host(client.host)


def _require_api_access(x_api_key: Optional[str]) -> None:
    if not config.backend_api_key:
        if config.app_env.lower() == "production":
            raise HTTPException(
                status_code=503,
                detail="Protected API access is disabled until BACKEND_API_KEY is configured.",
            )
        return

    if x_api_key != config.backend_api_key:
        raise HTTPException(status_code=401, detail="Invalid or missing X-API-Key header.")


def require_api_access(
    x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
) -> None:
    _require_api_access(x_api_key)


def _resolve_recording_pair(
    *,
    recording_id: Optional[str],
    json_path: Optional[str],
    md_path: Optional[str],
) -> tuple[Path, Path]:
    if recording_id:
        safe_id = _normalize_filename(recording_id, "recording")
        resolved_json = (config.recordings_dir / f"{safe_id}.json").resolve()
        resolved_md = (config.recordings_dir / f"{safe_id}.md").resolve()
    else:
        if not json_path or not md_path:
            raise HTTPException(
                status_code=400,
                detail="Provide either recording_id or both json_path and md_path.",
            )
        resolved_json = Path(json_path).expanduser().resolve()
        resolved_md = Path(md_path).expanduser().resolve()

    for resolved_path, expected_suffix in ((resolved_json, ".json"), (resolved_md, ".md")):
        if resolved_path.suffix != expected_suffix:
            raise HTTPException(status_code=400, detail=f"Expected a {expected_suffix} file.")
        if config.recordings_dir.resolve() not in resolved_path.parents:
            raise HTTPException(
                status_code=400,
                detail="Recording paths must stay under the recordings directory.",
            )
        if not resolved_path.is_file():
            raise HTTPException(
                status_code=404,
                detail=f"Recording artifact not found: {resolved_path.name}",
            )

    return resolved_json, resolved_md


def _resolve_script_path(script_name: str) -> Path:
    normalized_name = _normalize_filename(script_name, "script.py")
    if not normalized_name.endswith(".py"):
        normalized_name = f"{normalized_name}.py"

    resolved_path = (config.scripts_dir / normalized_name).resolve()
    if config.scripts_dir.resolve() not in resolved_path.parents:
        raise HTTPException(status_code=400, detail="Invalid script path.")
    if not resolved_path.is_file():
        raise HTTPException(status_code=404, detail="Script not found.")
    return resolved_path


def _frontend_index_path() -> Path:
    return config.frontend_dist_dir / "index.html"


def _ensure_local_frontend_access(request: Request) -> None:
    if not config.serve_local_frontend or not _is_local_request(request):
        raise HTTPException(status_code=404, detail="Not found.")


def _frontend_not_ready_response() -> PlainTextResponse:
    return PlainTextResponse(
        "Frontend build not found. Run `cd frontend && npm install && npm run build` on the EC2 machine first.\n",
        status_code=503,
    )


def _frontend_is_ready() -> bool:
    return _frontend_index_path().is_file()


api = APIRouter(prefix="/api/v1")
legacy_api = APIRouter(prefix="/api")
protected_api = APIRouter(prefix="/api/v1", dependencies=[Depends(require_api_access)])
protected_legacy_api = APIRouter(prefix="/api", dependencies=[Depends(require_api_access)])


@app.get("/healthz", response_model=HealthResponse)
@app.get("/readyz", response_model=HealthResponse)
async def healthcheck():
    return HealthResponse(
        status="ok",
        environment=config.app_env,
        local_frontend_ready=_frontend_is_ready(),
    )


@api.get("/healthz", response_model=HealthResponse)
@legacy_api.get("/healthz", response_model=HealthResponse)
async def api_healthcheck():
    return HealthResponse(
        status="ok",
        environment=config.app_env,
        local_frontend_ready=_frontend_is_ready(),
    )


@protected_api.post("/recording/start")
@protected_legacy_api.post("/recording/start")
async def start_recording(req: StartRequest):
    if recorder.is_recording:
        return {"status": "already_recording"}

    success = await recorder.start_session(req.goal)
    if not success:
        raise HTTPException(status_code=500, detail="Failed to start session.")

    logger.info("Recording session started")
    return {"status": "started"}


@protected_api.post("/recording/snapshot")
@protected_legacy_api.post("/recording/snapshot")
async def take_snapshot():
    if not recorder.is_recording:
        raise HTTPException(status_code=400, detail="No active recording.")

    await recorder.capture_dom_snapshot("manual_ui")
    return {"status": "snapshot_taken"}


@protected_api.post("/recording/stop", response_model=StopResponse)
@protected_legacy_api.post("/recording/stop", response_model=StopResponse)
async def stop_recording(req: StopRequest):
    if not recorder.is_recording:
        raise HTTPException(status_code=400, detail="No active recording.")

    recording_id = _normalize_filename(req.filename, "recording")
    json_path, md_path = await recorder.stop_session(str(config.recordings_dir), recording_id)

    logger.info("Recording session stopped: %s", recording_id)
    return StopResponse(
        status="stopped",
        recording_id=recording_id,
        json_path=str(Path(json_path).resolve()),
        md_path=str(Path(md_path).resolve()),
    )


@protected_api.post("/recording/generate", response_model=GenerateResponse)
@protected_legacy_api.post("/recording/generate", response_model=GenerateResponse)
async def generate(req: GenerateRequest):
    resolved_json, resolved_md = _resolve_recording_pair(
        recording_id=req.recording_id,
        json_path=req.json_path,
        md_path=req.md_path,
    )

    script_name = _normalize_filename(req.filename, "run_automation")
    if not script_name.endswith(".py"):
        script_name = f"{script_name}.py"
    script_path = (config.scripts_dir / script_name).resolve()

    if config.scripts_dir.resolve() not in script_path.parents:
        raise HTTPException(status_code=400, detail="Invalid script filename.")

    try:
        response_data = generate_code(str(resolved_json), str(resolved_md), req.goal)
        code = response_data["python_code"]
        logic_summary = response_data["logic_summary"]
    except Exception as exc:
        logger.exception("Code generation failed")
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    script_path.write_text(code, encoding="utf-8")

    logger.info("Script generated: %s", script_name)
    return GenerateResponse(
        status="generated",
        logic_summary=logic_summary,
        code=code,
        file_path=str(script_path),
        run_command=f"{config.script_python_bin} {script_path}",
        script_name=script_name,
        download_url=f"/api/v1/scripts/{script_name}",
    )


@protected_api.get("/scripts", response_model=ListScriptsResponse)
@protected_legacy_api.get("/scripts", response_model=ListScriptsResponse)
async def list_scripts():
    script_entries = [
        ScriptMetadata(
            name=path.name,
            download_url=f"/api/v1/scripts/{path.name}",
        )
        for path in sorted(config.scripts_dir.glob("*.py"))
    ]
    return ListScriptsResponse(scripts=script_entries)


@protected_api.get("/scripts/{script_name}")
@protected_legacy_api.get("/scripts/{script_name}")
async def download_script(script_name: str):
    script_path = _resolve_script_path(script_name)
    return FileResponse(
        path=script_path,
        media_type="text/x-python",
        filename=script_path.name,
    )


@protected_api.post("/scripts/{script_name}/run", response_model=ExecuteScriptResponse)
@protected_legacy_api.post("/scripts/{script_name}/run", response_model=ExecuteScriptResponse)
async def run_script(script_name: str, req: ExecuteScriptRequest):
    script_path = _resolve_script_path(script_name)
    timeout_seconds = req.timeout_seconds or config.default_script_timeout_seconds
    if timeout_seconds > config.max_script_timeout_seconds:
        raise HTTPException(
            status_code=400,
            detail=(
                f"timeout_seconds exceeds the configured maximum of "
                f"{config.max_script_timeout_seconds} seconds."
            ),
        )

    try:
        arguments = validate_script_arguments(req.arguments)
        environment = validate_script_environment(req.environment)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    result = await run_python_script(
        script_path=script_path,
        python_bin=config.script_python_bin,
        arguments=arguments,
        environment=environment,
        stdin_text=req.stdin,
        timeout_seconds=timeout_seconds,
        output_max_chars=config.script_output_max_chars,
    )

    if result.timed_out:
        status_value = "timed_out"
    elif result.exit_code == 0:
        status_value = "completed"
    else:
        status_value = "failed"

    logger.info(
        "Script run finished: %s status=%s exit_code=%s duration=%ss",
        result.script_name,
        status_value,
        result.exit_code,
        result.duration_seconds,
    )
    return ExecuteScriptResponse(
        status=status_value,
        script_name=result.script_name,
        command=result.command,
        exit_code=result.exit_code,
        timed_out=result.timed_out,
        duration_seconds=result.duration_seconds,
        stdout=result.stdout,
        stderr=result.stderr,
    )


app.include_router(api)
app.include_router(legacy_api)
app.include_router(protected_api)
app.include_router(protected_legacy_api)


@app.get("/", include_in_schema=False)
async def serve_local_frontend_index(request: Request):
    _ensure_local_frontend_access(request)
    index_path = _frontend_index_path()
    if not index_path.is_file():
        return _frontend_not_ready_response()
    return FileResponse(index_path)


@app.get("/{asset_path:path}", include_in_schema=False)
async def serve_local_frontend_asset(asset_path: str, request: Request):
    if not asset_path or asset_path in RESERVED_FRONTEND_PATHS or asset_path.startswith("api/"):
        raise HTTPException(status_code=404, detail="Not found.")

    _ensure_local_frontend_access(request)

    frontend_root = config.frontend_dist_dir.resolve()
    requested_path = (frontend_root / asset_path).resolve()

    if frontend_root not in requested_path.parents and requested_path != frontend_root:
        raise HTTPException(status_code=404, detail="Not found.")

    if requested_path.is_file():
        return FileResponse(requested_path)

    index_path = _frontend_index_path()
    if not index_path.is_file():
        return _frontend_not_ready_response()
    return FileResponse(index_path)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host=config.api_host, port=config.api_port)
