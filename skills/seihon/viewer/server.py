"""seihon v2 読取専用ローカル HTTP サーバー（127.0.0.1・Host/Origin許可リスト・厳格CSP・不透明ID）。"""
from __future__ import annotations

import json
import os
import stat
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from .scanner import ViewerState, load_project_specs

STATIC_DIR = Path(__file__).resolve().parent / "static"

# 配信許可する静的アセットの明示マップ（任意パス結合を排除する）
STATIC_FILES: dict[str, tuple[str, str]] = {
    "index.html": ("index.html", "text/html; charset=utf-8"),
    "tokens.css": ("tokens.css", "text/css; charset=utf-8"),
    "app.css": ("app.css", "text/css; charset=utf-8"),
    "app.js": ("app.js", "text/javascript; charset=utf-8"),
    "markdown.js": ("markdown.js", "text/javascript; charset=utf-8"),
    "icons.js": ("icons.js", "text/javascript; charset=utf-8"),
    "hint.js": ("hint.js", "text/javascript; charset=utf-8"),
}

HTML_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "object-src 'none'; "
    "base-uri 'none'; "
    "frame-ancestors 'none'"
)
SVG_ASSET_CSP = "sandbox; default-src 'none'; style-src 'unsafe-inline'"
_MAX_ASSET_BYTES = 10 * 1024 * 1024


class ViewerHTTPServer(ThreadingHTTPServer):
    """127.0.0.1 専用・読取専用スナップショットを保持する HTTP サーバー。"""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address: tuple[str, int], state: ViewerState) -> None:
        self.viewer_state = state
        super().__init__(server_address, ViewerRequestHandler)

    @property
    def bound_port(self) -> int:
        return int(self.server_address[1])

    @property
    def allowed_hosts(self) -> frozenset[str]:
        port = self.bound_port
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if port == 80:
            hosts.update({"127.0.0.1", "localhost"})
        return frozenset(hosts)

    @property
    def allowed_origins(self) -> frozenset[str]:
        port = self.bound_port
        origins = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}
        if port == 80:
            origins.update({"http://127.0.0.1", "http://localhost"})
        return frozenset(origins)


def _read_asset_bytes_safe(asset_path: Path, root_real: Path) -> bytes | None:
    """送信直前に実体包含・非symlink・通常ファイル・上限サイズを再検証してバイト列を返す。"""
    try:
        resolved = asset_path.resolve()
        if not resolved.is_relative_to(root_real):
            return None
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(str(resolved), flags)
    except OSError:
        return None
    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode) or fst.st_size > _MAX_ASSET_BYTES:
            return None
        with os.fdopen(fd, "rb") as f:
            fd = -1
            data = f.read(_MAX_ASSET_BYTES + 1)
        if len(data) > _MAX_ASSET_BYTES:
            return None
        return data
    except OSError:
        return None
    finally:
        if fd >= 0:
            os.close(fd)


class ViewerRequestHandler(BaseHTTPRequestHandler):
    """Host/Origin 厳格検証・GET 限定・厳格 CSP のリクエストハンドラ。"""

    server: ViewerHTTPServer
    protocol_version = "HTTP/1.1"
    timeout = 10.0

    def log_message(self, format: str, *args: Any) -> None:
        # テスト・CLI の標準エラー出力を汚染しないよう既定アクセスログを抑止する
        return

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        """標準の HTML エラー応答を抑制し、保護ヘッダ付き JSON 応答へ統一して接続を閉じる。"""
        # 構文エラー時は request_version が HTTP/0.9 になりヘッダ出力が抑止されるため明示補正する
        if not getattr(self, "request_version", "") or self.request_version == "HTTP/0.9":
            self.request_version = self.protocol_version
        self.close_connection = True
        try:
            status = HTTPStatus(code)
        except ValueError:
            status = HTTPStatus.BAD_REQUEST
        self._send_json(
            status,
            {"error": (message or status.phrase).lower().replace(" ", "_")},
            extra_headers={
                "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
                "Connection": "close",
            },
        )
        try:
            self.wfile.flush()
        except OSError:
            pass

    def handle_one_request(self) -> None:
        """未定義メソッド（CONNECT / PROPFIND 等）も含め GET 以外を 405 JSON へ統一する。"""
        try:
            self.raw_requestline = self.rfile.readline(65537)
            if len(self.raw_requestline) > 65536:
                self.requestline = ""
                self.request_version = self.protocol_version
                self.command = ""
                self.send_error(HTTPStatus.REQUEST_URI_TOO_LONG)
                return
            if not self.raw_requestline:
                self.close_connection = True
                return
            if not self.parse_request():
                self.close_connection = True
                return
            if self.command != "GET":
                self._reject_method()
                self.wfile.flush()
                return
            self.do_GET()
            self.wfile.flush()
        except TimeoutError:
            self.close_connection = True
        except OSError:
            self.close_connection = True
        except Exception:
            self.send_error(HTTPStatus.INTERNAL_SERVER_ERROR, "internal_server_error")

    def _validate_host_and_origin(self) -> bool:
        """DNS Rebinding とクロスオリジン読取を防ぐため Host / Origin / Sec-Fetch-Site を厳格検証する。"""
        host_headers = self.headers.get_all("Host")
        if not host_headers or len(host_headers) != 1:
            self.close_connection = True
            self._send_json(
                HTTPStatus.FORBIDDEN,
                {"error": "invalid_host"},
                extra_headers={"Connection": "close"},
            )
            return False
        host_val = host_headers[0].strip().lower()
        if host_val not in self.server.allowed_hosts:
            self.close_connection = True
            self._send_json(
                HTTPStatus.FORBIDDEN,
                {"error": "forbidden_host"},
                extra_headers={"Connection": "close"},
            )
            return False

        origin_headers = self.headers.get_all("Origin")
        if origin_headers is not None:
            if len(origin_headers) != 1:
                self.close_connection = True
                self._send_json(
                    HTTPStatus.FORBIDDEN,
                    {"error": "invalid_origin"},
                    extra_headers={"Connection": "close"},
                )
                return False
            origin_val = origin_headers[0].strip().lower()
            if origin_val not in self.server.allowed_origins:
                self.close_connection = True
                self._send_json(
                    HTTPStatus.FORBIDDEN,
                    {"error": "forbidden_origin"},
                    extra_headers={"Connection": "close"},
                )
                return False

        fetch_site = self.headers.get("Sec-Fetch-Site")
        if fetch_site is not None and fetch_site.strip().lower() == "cross-site":
            self.close_connection = True
            self._send_json(
                HTTPStatus.FORBIDDEN,
                {"error": "forbidden_fetch_site"},
                extra_headers={"Connection": "close"},
            )
            return False
        return True

    def _send_bytes(
        self,
        status: HTTPStatus,
        body: bytes,
        content_type: str,
        *,
        csp: str | None = None,
        extra_headers: dict[str, str] | None = None,
        head_only: bool = False,
    ) -> None:
        self.send_response(int(status))
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Cache-Control", "no-store")
        if csp:
            self.send_header("Content-Security-Policy", csp)
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        if not head_only and body:
            self.wfile.write(body)

    def _send_json(
        self,
        status: HTTPStatus,
        payload: Any,
        *,
        head_only: bool = False,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self._send_bytes(
            status,
            body,
            "application/json; charset=utf-8",
            head_only=head_only,
            extra_headers=extra_headers,
        )

    def _reject_method(self) -> None:
        # 持続接続上で未読ボディが次リクエストとして密輸されないよう必ず接続を閉じる
        self.close_connection = True
        if not self._validate_host_and_origin():
            return
        self._send_json(
            HTTPStatus.METHOD_NOT_ALLOWED,
            {"error": "method_not_allowed"},
            extra_headers={"Allow": "GET", "Connection": "close"},
        )

    def do_GET(self) -> None:
        self._handle_read(head_only=False)

    def _handle_read(self, *, head_only: bool) -> None:
        if not self._validate_host_and_origin():
            return
        if self.headers.get("Content-Length") is not None or self.headers.get("Transfer-Encoding") is not None:
            self.close_connection = True
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "request_body_not_allowed"},
                extra_headers={"Connection": "close"},
            )
            return

        parsed = urlsplit(self.path)
        raw_path = parsed.path
        query = parse_qs(parsed.query, keep_blank_values=False)

        if raw_path in ("/", "/index.html"):
            self._serve_static("index.html", head_only=head_only, csp=HTML_CSP)
            return

        if raw_path.startswith("/static/"):
            rel = raw_path[len("/static/") :]
            if "/" in rel or rel not in STATIC_FILES or rel == "index.html":
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"}, head_only=head_only)
                return
            self._serve_static(rel, head_only=head_only)
            return

        if raw_path == "/api/projects":
            if query.get("refresh") == ["1"]:
                self.server.viewer_state.refresh_all()
            self._send_json(
                HTTPStatus.OK,
                {"projects": self.server.viewer_state.list_projects_payload()},
                head_only=head_only,
            )
            return

        # /api/projects/<pid>/tree | /docs/<did> | /assets/<aid>
        segments = [seg for seg in raw_path.split("/") if seg]
        if len(segments) == 4 and segments[0] == "api" and segments[1] == "projects" and segments[3] == "tree":
            pid = segments[2]
            payload = self.server.viewer_state.get_tree_payload(pid)
            if payload is None:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "project_not_found"}, head_only=head_only)
                return
            self._send_json(HTTPStatus.OK, payload, head_only=head_only)
            return

        if len(segments) == 5 and segments[0] == "api" and segments[1] == "projects":
            pid, resource, item_id = segments[2], segments[3], segments[4]
            if resource == "docs":
                payload = self.server.viewer_state.get_doc_payload(pid, item_id)
                if payload is None:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "doc_not_found"}, head_only=head_only)
                    return
                self._send_json(HTTPStatus.OK, payload, head_only=head_only)
                return
            if resource == "assets":
                asset_info = self.server.viewer_state.get_asset(pid, item_id)
                if asset_info is None:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "asset_not_found"}, head_only=head_only)
                    return
                asset, root_real = asset_info
                data = _read_asset_bytes_safe(asset.resolved_path, root_real)
                if data is None:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "asset_unavailable"}, head_only=head_only)
                    return
                csp = SVG_ASSET_CSP if asset.content_type == "image/svg+xml" else None
                self._send_bytes(
                    HTTPStatus.OK,
                    data,
                    asset.content_type,
                    csp=csp,
                    head_only=head_only,
                )
                return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"}, head_only=head_only)

    def _serve_static(self, key: str, *, head_only: bool, csp: str | None = None) -> None:
        filename, content_type = STATIC_FILES[key]
        target = (STATIC_DIR / filename).resolve()
        if not target.is_relative_to(STATIC_DIR.resolve()) or not target.is_file():
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "static_not_found"}, head_only=head_only)
            return
        try:
            data = target.read_bytes()
        except OSError:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "static_read_error"}, head_only=head_only)
            return
        self._send_bytes(HTTPStatus.OK, data, content_type, csp=csp, head_only=head_only)


def create_server(
    *,
    project_root: str | None = None,
    registry_path: str | None = None,
    port: int = 8780,
    cwd: Path | None = None,
) -> ViewerHTTPServer:
    """読取専用 HTTP サーバーを構築して返す（テスト・CLI 共通エントリ）。"""
    if type(port) is not int or port < 0 or port > 65535:
        raise ValueError(f"port は 0〜65535 の整数を指定すること: {port!r}")
    specs = load_project_specs(
        project_root=project_root,
        registry_path=registry_path,
        cwd=cwd,
    )
    state = ViewerState(
        specs,
        project_root=project_root,
        registry_path=registry_path,
        cwd=cwd,
    )
    return ViewerHTTPServer(("127.0.0.1", port), state)


def serve_viewer(
    *,
    project_root: str | None = None,
    registry_path: str | None = None,
    port: int = 8780,
    cwd: Path | None = None,
) -> int:
    """ローカル閲覧アプリを起動し、Ctrl+C で安全停止する。"""
    server = create_server(
        project_root=project_root,
        registry_path=registry_path,
        port=port,
        cwd=cwd,
    )
    url = f"http://127.0.0.1:{server.bound_port}/"
    projects = server.viewer_state.list_projects_payload()
    print(f"seihon viewer listening on {url} (projects={len(projects)})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nseihon viewer stopped.", file=sys.stderr)
    finally:
        server.server_close()
    return 0
