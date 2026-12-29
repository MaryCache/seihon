"""seihon v2 Phase 4 専用ローカル閲覧アプリ（viewer）のセキュリティ・機能回帰テスト。"""
from __future__ import annotations

import http.client
import json
import os
import re
import socket
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SKILL_DIR = REPO_ROOT / "skills" / "seihon"
SCRIPTS_DIR = SKILL_DIR / "scripts"
STATIC_DIR = SKILL_DIR / "viewer" / "static"

if str(SKILL_DIR) not in sys.path:
    sys.path.insert(0, str(SKILL_DIR))
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import seihon_cli
from viewer.doc_types import DOC_TYPE_CATALOG, classify_doc_type, extract_headings, make_heading_slug
from viewer.scanner import load_project_specs
from viewer.server import HTML_CSP, SVG_ASSET_CSP, create_server


def _raw_http_request(
    port: int,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    raw_request: bytes | None = None,
) -> tuple[int, dict[str, str], bytes]:
    """Host や重複ヘッダを自由制御できる低レベル HTTP クライアント。"""
    if raw_request is not None:
        with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            sock.sendall(raw_request)
            chunks: list[bytes] = []
            while True:
                data = sock.recv(65536)
                if not data:
                    break
                chunks.append(data)
        blob = b"".join(chunks)
        head, _, body = blob.partition(b"\r\n\r\n")
        head_lines = head.decode("iso-8859-1").split("\r\n")
        status_code = int(head_lines[0].split(" ", 2)[1])
        resp_headers: dict[str, str] = {}
        for line in head_lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                resp_headers[k.strip().lower()] = v.strip()
        return status_code, resp_headers, body

    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        req_headers = dict(headers) if headers is not None else {"Host": f"127.0.0.1:{port}"}
        conn.putrequest(method, path, skip_host=True)
        for k, v in req_headers.items():
            conn.putheader(k, v)
        conn.endheaders()
        resp = conn.getresponse()
        body = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, resp_headers, body
    finally:
        conn.close()


@pytest.fixture()
def sample_project(tmp_path: Path) -> Path:
    """現行文書・old/ 履歴・追跡索引・画像・除外対象・非UTF-8 を備えたテスト用プロジェクト。"""
    proj = tmp_path / "demo-project"
    (proj / ".git").mkdir(parents=True)
    (proj / "docs" / "adr").mkdir(parents=True)
    (proj / "docs" / "old").mkdir(parents=True)
    (proj / "docs" / "old" / "old").mkdir(parents=True)
    (proj / "docs" / "img").mkdir(parents=True)
    (proj / "docs" / "draft.md.tsuzuri").mkdir(parents=True)
    (proj / ".seihon").mkdir(parents=True)

    # 現行文書: SRS と ADR と設計書
    (proj / "docs" / "srs.md").write_text(
        "# システム要件定義書\n\n"
        "## 機能要件\n\n"
        "- `REQ-001`: ユーザー認証\n"
        "- 参照: [ADR-0001](adr/0001-auth.md)\n"
        "- ローカル図: ![構成図](img/arch.png)\n"
        "- ローカルSVG: ![ベクター](img/vec.svg)\n"
        "- 外部画像: ![外部](https://evil.example/pixel.png)\n"
        "- 生HTML: <script>alert(1)</script>\n"
        "- 危険リンク: [クリック](javascript:alert(1))\n",
        encoding="utf-8",
    )
    (proj / "docs" / "adr" / "0001-auth.md").write_text(
        "# ADR-0001: 認証方式の選定\n\n## コンテキスト\n\n背景。\n\n## 決定\n\nセッション方式。\n",
        encoding="utf-8",
    )

    # 除外対象ディレクトリ（現行ツリーへ出してはいけない）
    (proj / "docs" / "draft.md.tsuzuri" / "memo.md").write_text("# 内部メモ\n", encoding="utf-8")

    # 退避済み履歴（retire_doc.py 準拠ヘッダ）
    (proj / "docs" / "old" / "srs.gen-20261229-a1b2c3d4.md").write_text(
        "<!-- seihon:retired:start -->\n"
        "> **退避済み（Archived）**\n"
        "> - `generation_id`: `gen-20261229-a1b2c3d4`\n"
        "> - `retired_at`: `2026-12-29T10:00:00Z`\n"
        "> - `source_path`: `docs/srs.md`\n"
        "> - `doc_sha256`: `deadbeef`\n"
        "> - `code_hashes`: `{}`\n"
        "> - 陳腐化理由:\n"
        ">   - 認証方式を OAuth からセッション方式へ変更したため\n"
        "<!-- seihon:retired:end -->\n\n"
        "# 旧システム要件定義書\n\n旧本文。\n",
        encoding="utf-8",
    )
    # 入れ子 old/old/（仕様により拒否・除外必須）
    (proj / "docs" / "old" / "old" / "nested.md").write_text("# 入れ子\n", encoding="utf-8")

    # プロジェクト外ファイルを指す old/ 内 symlink（越境拒否必須）
    outside_md = tmp_path / "secret.md"
    outside_md.write_text("# 外部秘密\n", encoding="utf-8")
    os.symlink(outside_md, proj / "docs" / "old" / "escape.md")

    # 非 UTF-8 ファイル（クラッシュせず skipped に記録）
    (proj / "docs" / "broken-encoding.md").write_bytes(b"\xff\xfe\x80\x81invalid")

    # ローカル画像資産（最小 1x1 PNG と SVG）
    tiny_png = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc```\x00\x00\x00\x04\x00\x01"
        b"\xf6\x178U\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    (proj / "docs" / "img" / "arch.png").write_bytes(tiny_png)
    (proj / "docs" / "img" / "vec.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><rect width="10" height="10"/></svg>',
        encoding="utf-8",
    )

    # 読取専用 .seihon/trace-index.json
    trace_data = {
        "schema_version": 1,
        "normalizer_version": 1,
        "parser_versions": {"python": "1"},
        "definitions": {
            "REQ-001": {"path": "docs/srs.md", "line": 5, "kind": "requirement"},
        },
        "references": [],
        "bindings": [
            {
                "path": "src/auth.py",
                "symbol": "authenticate",
                "start_line": 10,
                "end_line": 28,
                "shape_hash": "abc",
                "language": "python",
                "parse_mode": "ast",
                "ids": ["REQ-001"],
            }
        ],
        "unparseable_files": {},
    }
    (proj / ".seihon" / "trace-index.json").write_text(
        json.dumps(trace_data, ensure_ascii=False), encoding="utf-8"
    )
    return proj


@pytest.fixture()
def running_server(sample_project: Path):
    server = create_server(project_root=str(sample_project), port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server, server.bound_port
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_security_host_origin_method_and_csp(running_server) -> None:
    _server, port = running_server

    # 正常系: 127.0.0.1:<port> と localhost:<port>
    st, hdrs, body = _raw_http_request(port, "GET", "/", headers={"Host": f"127.0.0.1:{port}"})
    assert st == 200
    assert hdrs.get("content-security-policy") == HTML_CSP
    assert hdrs.get("x-content-type-options") == "nosniff"
    assert hdrs.get("referrer-policy") == "no-referrer"
    assert "access-control-allow-origin" not in hdrs
    assert b"seihon" in body

    st_loc, _, _ = _raw_http_request(port, "GET", "/api/projects", headers={"Host": f"localhost:{port}"})
    assert st_loc == 200

    # DNS Rebinding 対策: 不正 Host / 欠落 Host / 重複 Host は 403
    st_evil, hdrs_evil, _ = _raw_http_request(port, "GET", "/api/projects", headers={"Host": f"evil.com:{port}"})
    assert st_evil == 403
    assert "access-control-allow-origin" not in hdrs_evil

    st_wrong_port, _, _ = _raw_http_request(port, "GET", "/api/projects", headers={"Host": "127.0.0.1:9999"})
    assert st_wrong_port == 403

    st_no_host, _, _ = _raw_http_request(
        port,
        "GET",
        "/api/projects",
        raw_request=b"GET /api/projects HTTP/1.1\r\nConnection: close\r\n\r\n",
    )
    assert st_no_host == 403

    st_dup_host, _, _ = _raw_http_request(
        port,
        "GET",
        "/api/projects",
        raw_request=(
            f"GET /api/projects HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{port}\r\n"
            f"Host: evil.com:{port}\r\n"
            f"Connection: close\r\n\r\n"
        ).encode("ascii"),
    )
    assert st_dup_host == 403

    # Origin 検証: 自ホスト一致は 200、不一致は 403・CORS 許可ヘッダ無し
    st_ok_origin, hdrs_ok, _ = _raw_http_request(
        port,
        "GET",
        "/api/projects",
        headers={"Host": f"127.0.0.1:{port}", "Origin": f"http://localhost:{port}"},
    )
    assert st_ok_origin == 200
    assert "access-control-allow-origin" not in hdrs_ok

    for bad_origin in ("http://evil.example", f"https://127.0.0.1:{port}", "null"):
        st_bad, hdrs_bad, _ = _raw_http_request(
            port,
            "GET",
            "/api/projects",
            headers={"Host": f"127.0.0.1:{port}", "Origin": bad_origin},
        )
        assert st_bad == 403
        assert "access-control-allow-origin" not in hdrs_bad

    # GET 以外は未定義メソッド（CONNECT / PROPFIND）と HEAD を含め 405 JSON へ統一する
    for method in ("HEAD", "POST", "PUT", "DELETE", "PATCH", "OPTIONS", "TRACE", "CONNECT", "PROPFIND"):
        st_m, hdrs_m, body_m = _raw_http_request(port, method, "/api/projects")
        assert st_m == 405, f"expected 405 for {method}, got {st_m}"
        assert hdrs_m.get("allow") == "GET"
        assert hdrs_m.get("x-content-type-options") == "nosniff"
        assert hdrs_m.get("content-type", "").startswith("application/json")
        if method != "HEAD":
            assert json.loads(body_m)["error"] == "method_not_allowed"


def test_tree_history_separation_assets_and_opaque_ids(running_server) -> None:
    _server, port = running_server

    st, _, raw = _raw_http_request(port, "GET", "/api/projects")
    assert st == 200
    projects = json.loads(raw)["projects"]
    assert len(projects) == 1
    pid = projects[0]["id"]
    assert projects[0]["active_count"] == 2
    assert projects[0]["archived_count"] == 1
    assert projects[0]["skipped_count"] == 1
    assert projects[0]["trace_status"] == "loaded"

    # ツリー取得: 現行と old/ が完全分離され、tsuzuri・old/old・symlink が除外される
    st_t, _, raw_t = _raw_http_request(port, "GET", f"/api/projects/{pid}/tree")
    assert st_t == 200
    tree = json.loads(raw_t)
    active_rels = [d["rel_path"] for d in tree["active_docs"]]
    archived_rels = [d["rel_path"] for d in tree["archived_docs"]]
    assert active_rels == ["docs/adr/0001-auth.md", "docs/srs.md"]
    assert archived_rels == ["docs/old/srs.gen-20261229-a1b2c3d4.md"]
    assert all("tsuzuri" not in p for p in active_rels + archived_rels)
    assert all("old/old" not in p for p in archived_rels)
    assert all("escape.md" not in p for p in archived_rels)

    # 非 UTF-8 は encoding_error として skipped に記録
    assert any(s["rel_path"] == "docs/broken-encoding.md" and s["reason"] == "encoding_error" for s in tree["skipped"])
    # 入れ子 old/old と symlink 越境の拒否記録
    issue_codes = {i["code"] for i in tree["scan_issues"]}
    assert "nested_old_rejected" in issue_codes
    assert "history_symlink_rejected" in issue_codes

    # 現行 SRS の詳細: 定義ID・コード対応・履歴世代・ローカル画像マップ・外部画像非登録
    srs_item = next(d for d in tree["active_docs"] if d["rel_path"] == "docs/srs.md")
    assert srs_item["doc_type"] == "srs"
    assert srs_item["history_count"] == 1

    st_d, _, raw_d = _raw_http_request(port, "GET", f"/api/projects/{pid}/docs/{srs_item['id']}")
    assert st_d == 200
    srs_doc = json.loads(raw_d)
    assert srs_doc["archived"] is False
    assert len(srs_doc["definitions"]) == 1
    assert srs_doc["definitions"][0]["id"] == "REQ-001"
    assert srs_doc["bindings"][0]["symbol"] == "authenticate"
    assert len(srs_doc["history_generations"]) == 1
    assert "img/arch.png" in srs_doc["assets_map"]
    assert "img/vec.svg" in srs_doc["assets_map"]
    assert "https://evil.example/pixel.png" not in srs_doc["assets_map"]
    assert "adr/0001-auth.md" in srs_doc["doc_links_map"]

    # ローカル画像資産の不透明 ID 配信と SVG サンドボックス CSP
    st_png, hdrs_png, png_bytes = _raw_http_request(port, "GET", srs_doc["assets_map"]["img/arch.png"])
    assert st_png == 200
    assert hdrs_png["content-type"] == "image/png"
    assert png_bytes.startswith(b"\x89PNG")

    st_svg, hdrs_svg, _ = _raw_http_request(port, "GET", srs_doc["assets_map"]["img/vec.svg"])
    assert st_svg == 200
    assert hdrs_svg["content-type"] == "image/svg+xml"
    assert hdrs_svg.get("content-security-policy") == SVG_ASSET_CSP

    # 退避履歴ドキュメントの詳細: archived=True・退避理由・親現行リンク・追跡定義なし
    arch_item = tree["archived_docs"][0]
    st_a, _, raw_a = _raw_http_request(port, "GET", f"/api/projects/{pid}/docs/{arch_item['id']}")
    assert st_a == 200
    arch_doc = json.loads(raw_a)
    assert arch_doc["archived"] is True
    assert arch_doc["generation_id"] == "gen-20261229-a1b2c3d4"
    assert arch_doc["parent_active_doc_id"] == srs_item["id"]
    assert arch_doc["definitions"] == []
    assert "認証方式を OAuth からセッション方式へ変更したため" in arch_doc["retired_meta"]["reasons"]

    # 未知 ID・生パス指定・静的トラバーサルはすべて 404
    for bad_path in (
        f"/api/projects/{pid}/docs/unknown-id",
        f"/api/projects/{pid}/docs/docs/srs.md",
        f"/api/projects/{pid}/assets/../../secret.md",
        "/api/projects/unknown/tree",
        "/static/../server.py",
        "/static/index.html",
    ):
        st_bad, _, _ = _raw_http_request(port, "GET", bad_path)
        assert st_bad == 404, f"expected 404 for {bad_path}, got {st_bad}"


def test_registry_loading_and_symlink_rejection(tmp_path: Path, sample_project: Path) -> None:
    proj2 = tmp_path / "second-proj"
    (proj2 / ".seihon").mkdir(parents=True)
    (proj2 / "README.md").write_text("# Second\n", encoding="utf-8")

    reg = tmp_path / "projects.json"
    reg.write_text(
        json.dumps(
            {
                "projects": [
                    {"name": "Demo One", "path": str(sample_project)},
                    {"name": "Second Two", "path": str(proj2)},
                ]
            }
        ),
        encoding="utf-8",
    )
    specs = load_project_specs(registry_path=str(reg))
    assert [s.name for s in specs] == ["Demo One", "Second Two"]

    # symlink レジストリは拒否（v2-contracts.md §7）
    reg_link = tmp_path / "projects-link.json"
    os.symlink(reg, reg_link)
    with pytest.raises(Exception):
        load_project_specs(registry_path=str(reg_link))

    # ディレクトリ指定も拒否
    with pytest.raises(Exception):
        load_project_specs(registry_path=str(tmp_path))


def test_cli_serve_missing_root_exits_2_with_project_root_hint(tmp_path: Path) -> None:
    isolated = tmp_path / "no-git-here"
    isolated.mkdir()
    env = dict(os.environ)
    env["SEIHON_ROOT_CEILING"] = str(tmp_path)
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "seihon_cli.py"), "serve"],
        cwd=str(isolated),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 2
    assert "<project_root>" in proc.stderr


def test_all_21_doc_type_icons_and_zero_innerhtml() -> None:
    icons_js = (STATIC_DIR / "icons.js").read_text(encoding="utf-8")
    for dtype in DOC_TYPE_CATALOG:
        assert (f'"{dtype}":' in icons_js) or (f" {dtype}:" in icons_js) or (f"\n  {dtype}:" in icons_js), (
            f"icon definition missing for doc_type={dtype}"
        )
    assert 'viewBox: "0 0 24 24"' in icons_js

    # 全静的 JS に innerHTML / outerHTML / document.write が含まれないこと（XSS 防御）
    for js_file in STATIC_DIR.glob("*.js"):
        src = js_file.read_text(encoding="utf-8")
        # コメント以外のコードに innerHTML 代入が無いことを確認
        code_only = re.sub(r"/\*.*?\*/", "", src, flags=re.DOTALL)
        code_only = re.sub(r"//.*", "", code_only)
        assert "innerHTML" not in code_only, f"innerHTML found in {js_file.name}"
        assert "outerHTML" not in code_only, f"outerHTML found in {js_file.name}"
        assert "document.write" not in code_only, f"document.write found in {js_file.name}"

    # 外部 CDN URL が HTML / CSS に含まれないこと（完全オフライン要件）
    for asset in (*STATIC_DIR.glob("*.html"), *STATIC_DIR.glob("*.css")):
        text = asset.read_text(encoding="utf-8")
        assert "https://" not in text and "http://" not in text, f"external URL found in {asset.name}"


def test_doc_type_classifier_frontmatter_and_headings() -> None:
    assert classify_doc_type("docs/anything.md", "---\ndoc_type: pr-faq\n---\n# Title\n") == "pr-faq"
    assert classify_doc_type("docs/adr/0003-viewer.md", "# ADR-0003\n") == "adr"
    assert classify_doc_type("docs/glossary.md", "# 用語集\n") == "glossary"
    assert classify_doc_type("docs/notes.md", "# 雑記\n\nただのメモ。\n") == "unknown"
    # 全角英数字の見出しスラグは NFKC 正規化で JS 側と一致する
    assert make_heading_slug("ＡＰＩ 概要", 1) == "api-概要"
    hs = extract_headings("# タイトル\n\n## ＡＰＩ 概要\n")
    assert hs[1]["slug"] == "api-概要"


def test_real_retire_cli_to_viewer_integration(tmp_path: Path) -> None:
    """実際の seihon_cli.py retire 出力（日付接頭辞・H1直下ヘッダ）を viewer が正しく分類・描画する。"""
    proj = tmp_path / "real-retire"
    (proj / ".git").mkdir(parents=True)
    (proj / ".pytest_cache").mkdir(parents=True)
    (proj / ".pytest_cache" / "README.md").write_text("# pytest cache\n", encoding="utf-8")
    (proj / "srs.md").write_text("# 仕様\n\n## REQ-001 認証\n\n旧本文。\n", encoding="utf-8")

    proc_ret = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "seihon_cli.py"), "retire", "srs.md", "--root", str(proj), "--reason", "認証方式更新", "--json"],
        cwd=str(proj),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_ret.returncode == 0, proc_ret.stderr + proc_ret.stdout
    # 現行文書を再配置し追跡索引を構築
    (proj / "srs.md").write_text("# 新仕様\n\n## REQ-001 認証\n\n新本文。\n", encoding="utf-8")
    proc_tr = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "seihon_cli.py"), "trace", "build", str(proj), "--json"],
        cwd=str(proj),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_tr.returncode == 0, proc_tr.stderr + proc_tr.stdout

    server = create_server(project_root=str(proj), port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.bound_port
        st, _, raw = _raw_http_request(port, "GET", "/api/projects")
        assert st == 200
        pid = json.loads(raw)["projects"][0]["id"]
        st_t, _, raw_t = _raw_http_request(port, "GET", f"/api/projects/{pid}/tree")
        assert st_t == 200
        tree = json.loads(raw_t)
        # .pytest_cache は閲覧ツリーから除外される
        assert [d["rel_path"] for d in tree["active_docs"]] == ["srs.md"]
        assert len(tree["archived_docs"]) == 1
        arch = tree["archived_docs"][0]
        assert arch["doc_type"] == "srs"
        assert arch["parent_active_doc_id"] == tree["active_docs"][0]["id"]

        st_d, _, raw_d = _raw_http_request(port, "GET", f"/api/projects/{pid}/docs/{arch['id']}")
        assert st_d == 200
        doc = json.loads(raw_d)
        assert "seihon:retired:start" not in doc["content"]
        assert "code_hashes" not in doc["content"]
        assert "旧本文。" in doc["content"]
        assert "認証方式更新" in doc["retired_meta"]["reasons"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_invalid_trace_index_non_dict_fails_open(tmp_path: Path) -> None:
    """配列など非 dict 型の .seihon/trace-index.json でも起動クラッシュせず閲覧継続する。"""
    proj = tmp_path / "bad-trace"
    (proj / ".seihon").mkdir(parents=True)
    (proj / ".seihon" / "trace-index.json").write_text("[]", encoding="utf-8")
    (proj / "README.md").write_text("# 正常文書\n\n読める。\n", encoding="utf-8")

    server = create_server(project_root=str(proj), port=0)
    try:
        projects = server.viewer_state.list_projects_payload()
        assert len(projects) == 1
        assert projects[0]["trace_status"] == "invalid"
        assert projects[0]["active_count"] == 1
    finally:
        server.server_close()


def test_malformed_http_and_excess_headers_return_single_protected_json(running_server) -> None:
    """不正リクエスト行および過剰ヘッダ時も HTTP/1.1 ステータス行・保護ヘッダ・単一 JSON のみを返す。"""
    _server, port = running_server

    # 不正リクエスト行（HTTP/0.9 落下防止）
    st_bad, hdrs_bad, body_bad = _raw_http_request(
        port,
        "GET",
        "/",
        raw_request=b"BADLINE\r\n\r\n",
    )
    assert st_bad == 400
    assert hdrs_bad.get("x-content-type-options") == "nosniff"
    assert hdrs_bad.get("content-security-policy") == "default-src 'none'; frame-ancestors 'none'"
    assert hdrs_bad.get("connection") == "close"
    assert json.loads(body_bad)["error"]

    # 過剰ヘッダ（110件 → 431 単一 JSON のみ・後続 JSON の二重連結無し）
    excess_headers = "".join(f"X-Pad-{i}: v\r\n" for i in range(110))
    raw_excess = f"GET /api/projects HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n{excess_headers}\r\n".encode("ascii")
    st_431, hdrs_431, body_431 = _raw_http_request(port, "GET", "/api/projects", raw_request=raw_excess)
    assert st_431 == 431
    assert hdrs_431.get("x-content-type-options") == "nosniff"
    assert hdrs_431.get("connection") == "close"
    assert len(body_431) == int(hdrs_431["content-length"])
    assert json.loads(body_431)["error"]


def test_manual_archived_doc_code_fence_example_not_stripped(tmp_path: Path) -> None:
    """手動退避文書のコードフェンス内退避ヘッダ記述例を退避メタデータと誤認しない。"""
    proj = tmp_path / "manual-old"
    (proj / ".git").mkdir(parents=True)
    (proj / "docs" / "old").mkdir(parents=True)
    (proj / "docs" / "old" / "manual-note.md").write_text(
        "# 手動退避メモ\n\n"
        "退避ヘッダの記法例:\n\n"
        "```markdown\n"
        "<!-- seihon:retired:start -->\n"
        "> **退避済み（Archived）**\n"
        "> - `generation_id`: `gen-20260101-12345678`\n"
        "> - 陳腐化理由:\n"
        ">   - サンプル理由\n"
        "<!-- seihon:retired:end -->\n"
        "```\n",
        encoding="utf-8",
    )
    server = create_server(project_root=str(proj), port=0)
    try:
        pid = server.viewer_state.list_projects_payload()[0]["id"]
        tree = server.viewer_state.get_tree_payload(pid)
        assert tree is not None and len(tree["archived_docs"]) == 1
        doc_id = tree["archived_docs"][0]["id"]
        doc = server.viewer_state.get_doc_payload(pid, doc_id)
        assert doc is not None
        assert doc["retired_meta"]["has_structured_header"] is False
        assert doc["retired_meta"]["reasons"] == []
        assert "サンプル理由" in doc["content"]
        assert "seihon:retired:start" in doc["content"]
    finally:
        server.server_close()
