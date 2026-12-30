"""What the pipeline's commands have in common."""

import hashlib
import json
import math
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path

import psycopg
from dotenv import load_dotenv


def storable(value):
    """PostgreSQL stores neither NUL, nor half of a surrogate pair, nor a number that is not finite."""
    if isinstance(value, dict):
        return {storable(name): storable(item) for name, item in value.items()}
    if isinstance(value, list):
        return [storable(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value.replace("\0", "").encode("utf-8", "replace").decode() if isinstance(value, str) else value


def sha256(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def milliseconds_since(started: float) -> int:
    return round((time.monotonic() - started) * 1000)


def write_report(folder: Path, name: str, report: dict) -> str:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.json"
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return str(path)


def run_command(name: str, env_file: str, work: Callable[[str], int]) -> int:
    """Call `work` with the private database address, and turn an expected problem into a message and code 2."""
    load_dotenv(env_file)
    try:
        dsn = os.environ.get("NEWS_DATABASE_URL")
        if not dsn:
            raise ValueError("Set NEWS_DATABASE_URL in an ignored environment file")
        return work(dsn)
    except (ValueError, OSError) as error:
        print(f"{name} stopped: {error}", file=sys.stderr)
    except psycopg.Error as error:
        # The driver's message can name the private database host.
        print(f"{name} stopped: database error {type(error).__name__}", file=sys.stderr)
    return 2
