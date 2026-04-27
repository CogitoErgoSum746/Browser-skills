from __future__ import annotations

import asyncio
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
MAX_ARGUMENTS = 20
MAX_ARGUMENT_LENGTH = 512
MAX_ENV_VARS = 20
MAX_ENV_VALUE_LENGTH = 4000


@dataclass(frozen=True)
class ScriptRunResult:
    script_name: str
    command: list[str]
    exit_code: Optional[int]
    timed_out: bool
    duration_seconds: float
    stdout: str
    stderr: str


def validate_script_arguments(arguments: list[str]) -> list[str]:
    if len(arguments) > MAX_ARGUMENTS:
        raise ValueError(f"Too many arguments. Maximum allowed is {MAX_ARGUMENTS}.")

    cleaned_arguments = []
    for value in arguments:
        text = str(value)
        if len(text) > MAX_ARGUMENT_LENGTH:
            raise ValueError(f"Argument exceeds {MAX_ARGUMENT_LENGTH} characters.")
        cleaned_arguments.append(text)

    return cleaned_arguments


def validate_script_environment(environment: dict[str, str]) -> dict[str, str]:
    if len(environment) > MAX_ENV_VARS:
        raise ValueError(f"Too many environment variables. Maximum allowed is {MAX_ENV_VARS}.")

    cleaned_environment = {}
    for key, value in environment.items():
        key_text = str(key)
        value_text = str(value)
        if not ENV_KEY_RE.match(key_text):
            raise ValueError(f"Invalid environment variable name: {key_text}")
        if len(value_text) > MAX_ENV_VALUE_LENGTH:
            raise ValueError(
                f"Environment variable '{key_text}' exceeds {MAX_ENV_VALUE_LENGTH} characters."
            )
        cleaned_environment[key_text] = value_text

    return cleaned_environment


def truncate_output(value: str, max_chars: int) -> str:
    if len(value) <= max_chars:
        return value

    suffix = f"\n...[truncated to {max_chars} characters]"
    return value[: max_chars - len(suffix)] + suffix


async def run_python_script(
    *,
    script_path: Path,
    python_bin: str,
    arguments: list[str],
    environment: dict[str, str],
    stdin_text: Optional[str],
    timeout_seconds: int,
    output_max_chars: int,
) -> ScriptRunResult:
    started_at = time.perf_counter()
    command = [python_bin, str(script_path), *arguments]
    process_environment = os.environ.copy()
    process_environment.update(environment)
    process_environment["PYTHONUNBUFFERED"] = "1"

    process = await asyncio.create_subprocess_exec(
        *command,
        cwd=str(script_path.parent),
        env=process_environment,
        stdin=asyncio.subprocess.PIPE if stdin_text is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    input_bytes = stdin_text.encode("utf-8") if stdin_text is not None else None

    try:
        stdout_bytes, stderr_bytes = await asyncio.wait_for(
            process.communicate(input_bytes),
            timeout=timeout_seconds,
        )
        timed_out = False
    except asyncio.TimeoutError:
        process.kill()
        stdout_bytes, stderr_bytes = await process.communicate()
        timed_out = True

    duration_seconds = round(time.perf_counter() - started_at, 3)
    stdout_text = truncate_output(stdout_bytes.decode("utf-8", errors="replace"), output_max_chars)
    stderr_text = truncate_output(stderr_bytes.decode("utf-8", errors="replace"), output_max_chars)

    return ScriptRunResult(
        script_name=script_path.name,
        command=command,
        exit_code=process.returncode,
        timed_out=timed_out,
        duration_seconds=duration_seconds,
        stdout=stdout_text,
        stderr=stderr_text,
    )
