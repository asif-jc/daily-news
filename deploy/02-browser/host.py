#!/usr/bin/env python3
"""Exchange one listing at a time over Chromium's native messaging pipe."""

import json
import select
import struct
import sys
import time
from pathlib import Path
from uuid import UUID

QUEUE = Path(__file__).resolve().parent / "queue"


def serve():
    while True:
        for request in QUEUE.glob("*.request"):
            try:
                key = str(UUID(request.stem))
                job = json.loads(request.read_bytes())
            except (ValueError, FileNotFoundError):
                continue
            result = QUEUE / f"{key}.result"
            if result.exists() or time.time() > job["expires"]:
                continue
            data = json.dumps({"id": key, "url": job["url"]}).encode()
            sys.stdout.buffer.write(struct.pack("=I", len(data)) + data)
            sys.stdout.buffer.flush()
            header = sys.stdin.buffer.read(4)
            if not header:
                return
            size, = struct.unpack("=I", header)
            if size > 4_000_000:
                return
            response = json.loads(sys.stdin.buffer.read(size))
            if response.get("id") == key and request.exists():
                temp = result.with_suffix(".tmp")
                temp.write_text(json.dumps(response, ensure_ascii=False))
                temp.replace(result)
        # Chromium closes stdin when the user exits or reloads the extension.
        if select.select([sys.stdin.buffer], [], [], 0.5)[0]:
            return


if __name__ == "__main__":
    serve()
