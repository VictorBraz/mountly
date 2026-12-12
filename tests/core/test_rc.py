import json
import os
import socketserver
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler

from arch_drive.core.rc import RcClient, RcError, RcUnavailable

VFS = {
    "diskCache": {
        "bytesUsed": 1234, "erroredFiles": 2, "files": 5, "hashType": 1, "outOfSpace": True,
        "path": "/x/vfs/archdrive", "pathMeta": "/x/vfsMeta/archdrive", "uploadsInProgress": 1, "uploadsQueued": 3,
    },
    "fs": "archdrive:", "inUse": 1,
}


class FakeRcServer:
    def __init__(self, path, routes):
        outer = self
        self.requests = []

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(length)
                outer.requests.append((self.path, self.headers.get("Content-Type"), body))
                status, payload = routes.get(self.path, (404, {"error": "nope"}))
                raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = socketserver.ThreadingUnixStreamServer(path, Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()


class RcTest(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.sock = os.path.join(td.name, "rc.sock")

    def test_vfs_stats(self):
        with FakeRcServer(self.sock, {"/vfs/stats": (200, VFS)}) as srv:
            st = RcClient(self.sock).vfs_stats()
        self.assertEqual((st.bytes_used, st.files, st.uploads_in_progress, st.uploads_queued, st.errored_files, st.out_of_space),
                         (1234, 5, 1, 3, 2, True))
        path, ctype, body = srv.requests[0]
        self.assertEqual((path, ctype, json.loads(body)), ("/vfs/stats", "application/json", {}))

    def test_vfs_stats_none_cases(self):
        self.assertIsNone(RcClient(self.sock).vfs_stats())  # no socket
        routes = {"/vfs/stats": (500, {"error": "no VFS active"})}
        with FakeRcServer(self.sock, routes):
            self.assertIsNone(RcClient(self.sock).vfs_stats())

    def test_vfs_stats_bad_body(self):
        for payload in (b"not json", {"fs": "x"}, [1]):
            with self.subTest(payload=payload):
                if os.path.exists(self.sock):
                    os.unlink(self.sock)
                with FakeRcServer(self.sock, {"/vfs/stats": (200, payload)}):
                    self.assertIsNone(RcClient(self.sock).vfs_stats())

    def test_core_stats(self):
        with FakeRcServer(self.sock, {"/core/stats": (200, {"errors": 4, "transfers": 2, "bytes": 99, "speed": 1.5})}):
            cs = RcClient(self.sock).core_stats()
        self.assertEqual((cs.errors, cs.transfers, cs.bytes), (4, 2, 99))

    def test_call_errors(self):
        client = RcClient(self.sock)
        with self.assertRaises(RcUnavailable):
            client.call("core/version")
        with FakeRcServer(self.sock, {"/core/version": (403, {"error": "x"})}):
            with self.assertRaises(RcError):
                client.call("core/version")

    def test_non_allowlisted_method_rejected_before_io(self):
        client = RcClient(self.sock)  # socket does not exist: any I/O would raise RcUnavailable
        for method in ("operations/purge", "operations/list", "sync/copy", "core/quit", "vfs/forget", ""):
            with self.assertRaises(ValueError, msg=method):
                client.call(method)

    def test_hung_server_times_out(self):
        import socket

        srv = socket.socket(socket.AF_UNIX)
        srv.bind(self.sock)
        srv.listen(1)
        self.addCleanup(srv.close)
        with self.assertRaises(RcUnavailable):
            RcClient(self.sock, timeout=0.3).call("core/stats")


if __name__ == "__main__":
    unittest.main()
