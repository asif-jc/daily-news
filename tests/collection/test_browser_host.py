"""Check the real native messaging framing without a desktop or a signed-in account."""

import json
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4


class NativeReader(unittest.TestCase):
    def test_only_matching_response_is_returned(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            queue = root / "queue"
            queue.mkdir()
            host = Path(__file__).resolve().parents[2] / "deploy/02-browser/host.py"
            shutil.copy(host, root)
            key = str(uuid4())
            url = "https://x.com/example"
            (queue / f"{key}.request").write_text(json.dumps({"url": url, "expires": 4102444800}))
            response = {"id": key, "html": "<article>Sample</article>"}
            data = json.dumps(response).encode()
            pipe = subprocess.run(
                [sys.executable, str(root / "host.py")], input=struct.pack("=I", len(data)) + data,
                capture_output=True, check=True, timeout=5,
            )
            self.assertEqual(struct.unpack("=I", pipe.stdout[:4]), (len(pipe.stdout) - 4,))
            self.assertEqual(json.loads(pipe.stdout[4:]), {"id": key, "url": url})
            self.assertEqual(json.loads((queue / f"{key}.result").read_bytes()), response)
