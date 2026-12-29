"""seihon v2 専用ローカル閲覧アプリ（読取専用 HTTP サーバー & 静的 UI）。"""
from __future__ import annotations

from .scanner import ProjectSnapshot, ViewerState, load_project_specs
from .server import ViewerHTTPServer, create_server, serve_viewer

__all__ = [
    "ProjectSnapshot",
    "ViewerHTTPServer",
    "ViewerState",
    "create_server",
    "load_project_specs",
    "serve_viewer",
]
