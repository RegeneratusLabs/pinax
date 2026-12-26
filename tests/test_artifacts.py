import hashlib
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from pinax.artifacts import ArtifactError, artifact_state, download, safe_join, verify_artifact

PAYLOAD = bytes(range(256)) * 4096  # 1 MiB, so a chunked read exercises the loop


class RangeHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        data = self.server.payload  # type: ignore[attr-defined]
        header = self.headers.get("Range")
        if header and header.startswith("bytes="):
            start = int(header.split("=", 1)[1].split("-", 1)[0])
            body = data[start:]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)


class ArtifactTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), RangeHandler)
        cls.httpd.payload = PAYLOAD
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = f"http://127.0.0.1:{cls.httpd.server_address[1]}/file.bin"
        cls.sha = hashlib.sha256(PAYLOAD).hexdigest()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def spec(self, **overrides):
        spec = {
            "id": "demo",
            "path": "models/file.bin",
            "bytes": len(PAYLOAD),
            "sha256": self.sha,
            "url": self.url,
        }
        spec.update(overrides)
        return spec

    def test_state_transitions(self):
        spec = self.spec()
        self.assertEqual(artifact_state(spec, self.root)["state"], "missing")
        target = self.root / "models/file.bin"
        target.parent.mkdir(parents=True)
        target.with_name("file.bin.part").write_bytes(PAYLOAD[:100])
        state = artifact_state(spec, self.root)
        self.assertEqual(state["state"], "partial")
        self.assertEqual(state["bytes"], 100)
        target.write_bytes(PAYLOAD)
        self.assertEqual(artifact_state(spec, self.root)["state"], "present")
        target.write_bytes(PAYLOAD[:10])
        self.assertEqual(artifact_state(spec, self.root)["state"], "wrong-size")

    def test_download_verifies_and_moves_into_place(self):
        seen = []
        result = download(self.spec(), self.root, progress=lambda done, total: seen.append((done, total)))
        self.assertEqual(result["state"], "present")
        self.assertEqual((self.root / "models/file.bin").read_bytes(), PAYLOAD)
        self.assertFalse((self.root / "models/file.bin.part").exists())
        self.assertEqual(seen[-1][0], len(PAYLOAD))

    def test_download_resumes_from_part(self):
        target = self.root / "models/file.bin"
        target.parent.mkdir(parents=True)
        half = len(PAYLOAD) // 2
        target.with_name("file.bin.part").write_bytes(PAYLOAD[:half])
        result = download(self.spec(), self.root)
        self.assertEqual(result["state"], "present")
        self.assertEqual(target.read_bytes(), PAYLOAD)

    def test_sha_mismatch_deletes_the_download(self):
        with self.assertRaises(ArtifactError):
            download(self.spec(sha256="0" * 64), self.root)
        self.assertFalse((self.root / "models/file.bin").exists())
        self.assertFalse((self.root / "models/file.bin.part").exists())

    def test_size_mismatch_keeps_the_part_for_resume(self):
        with self.assertRaises(ArtifactError):
            download(self.spec(bytes=len(PAYLOAD) + 1), self.root)
        self.assertTrue((self.root / "models/file.bin.part").exists())

    def test_download_replaces_a_same_size_but_wrong_file(self):
        target = self.root / "models/file.bin"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"\x00" * len(PAYLOAD))
        result = download(self.spec(), self.root)
        self.assertEqual(result["state"], "present")
        self.assertEqual(target.read_bytes(), PAYLOAD)

    def test_verify_artifact_reports_a_hash_mismatch(self):
        target = self.root / "models/file.bin"
        target.parent.mkdir(parents=True)
        target.write_bytes(PAYLOAD)
        ok, _detail = verify_artifact(self.spec(), self.root)
        self.assertTrue(ok)
        target.write_bytes(b"\x00" * len(PAYLOAD))
        ok, detail = verify_artifact(self.spec(), self.root)
        self.assertFalse(ok)
        self.assertIn("sha256 mismatch", detail)

    def test_path_traversal_is_refused(self):
        with self.assertRaises(ArtifactError):
            safe_join(self.root, "../outside.bin")
        with self.assertRaises(ArtifactError):
            download(self.spec(path="../outside.bin"), self.root)

    def test_plain_http_is_refused_off_loopback(self):
        with self.assertRaises(ArtifactError):
            download(self.spec(url="http://example.com/file.bin"), self.root)


if __name__ == "__main__":
    unittest.main()
