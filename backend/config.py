from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Union

import dotenv


BASE_DIR = Path(__file__).resolve().parent
PROJECT_DIR = BASE_DIR.parent

dotenv.load_dotenv(BASE_DIR / ".env")
dotenv.load_dotenv()


def _get_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _get_list(name: str, default: list[str]) -> list[str]:
    value = os.getenv(name)
    if not value:
        return default
    return [item.strip() for item in value.split(",") if item.strip()]


def _resolve_path(value: Union[str, Path]) -> Path:
    path = Path(value).expanduser()
    if path.is_absolute():
        return path.resolve()
    return (PROJECT_DIR / path).resolve()


@dataclass(frozen=True)
class AppConfig:
    app_env: str
    api_host: str
    api_port: int
    backend_api_key: str
    allowed_origins: list[str]
    recordings_dir: Path
    scripts_dir: Path
    frontend_dist_dir: Path
    serve_local_frontend: bool
    gemini_model: str
    playwright_headless: bool
    playwright_launch_args: list[str]
    script_python_bin: str
    default_script_timeout_seconds: int
    max_script_timeout_seconds: int
    script_output_max_chars: int


def load_config() -> AppConfig:
    recordings_dir = _resolve_path(os.getenv("RECORDINGS_DIR", BASE_DIR / "recordings"))
    scripts_dir = _resolve_path(os.getenv("SCRIPTS_DIR", BASE_DIR / "scripts"))
    frontend_dist_dir = _resolve_path(os.getenv("FRONTEND_DIST_DIR", PROJECT_DIR / "frontend" / "dist"))

    return AppConfig(
        app_env=os.getenv("APP_ENV", "development"),
        api_host=os.getenv("API_HOST", "0.0.0.0"),
        api_port=int(os.getenv("API_PORT", "8000")),
        backend_api_key=os.getenv("BACKEND_API_KEY", "").strip(),
        allowed_origins=_get_list("ALLOWED_ORIGINS", ["http://localhost:5173", "http://127.0.0.1:5173"]),
        recordings_dir=recordings_dir,
        scripts_dir=scripts_dir,
        frontend_dist_dir=frontend_dist_dir,
        serve_local_frontend=_get_bool("SERVE_LOCAL_FRONTEND", True),
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-3-flash"),
        playwright_headless=_get_bool("PLAYWRIGHT_HEADLESS", False),
        playwright_launch_args=_get_list("PLAYWRIGHT_LAUNCH_ARGS", []),
        script_python_bin=os.getenv("SCRIPT_PYTHON_BIN", sys.executable or "python3"),
        default_script_timeout_seconds=max(1, int(os.getenv("SCRIPT_TIMEOUT_SECONDS", "120"))),
        max_script_timeout_seconds=max(1, int(os.getenv("MAX_SCRIPT_TIMEOUT_SECONDS", "600"))),
        script_output_max_chars=max(1000, int(os.getenv("SCRIPT_OUTPUT_MAX_CHARS", "50000"))),
    )
