"""audit-forge v3.2 公開前監査で抽出した全セキュリティ・機能バグの恒久回帰テスト。"""
from __future__ import annotations

import json
import socket
import subprocess
import sys
import threading
import urllib.request
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "skills" / "seihon" / "scripts"
SEIHON_ROOT = Path(__file__).resolve().parent.parent / "skills" / "seihon"
CLI = str(SCRIPTS_DIR / "seihon_cli.py")
CHECK_DOC = str(SCRIPTS_DIR / "check_doc.py")
CHECK_TONE = str(SCRIPTS_DIR / "check_tone.py")

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
if str(SEIHON_ROOT) not in sys.path:
    sys.path.insert(0, str(SEIHON_ROOT))

from viewer.scanner import ProjectSpec, ViewerState, scan_project  # noqa: E402
from viewer.server import ViewerHTTPServer, create_server  # noqa: E402


def _run(args: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True)


def _init_git(repo: Path) -> None:
    _run(["git", "init", "-q"], cwd=repo)
    _run(["git", "config", "user.email", "test@example.com"], cwd=repo)
    _run(["git", "config", "user.name", "Test"], cwd=repo)


def _fetch_json(port: int, path: str) -> dict:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8"))


def test_c1_01_trace_diff_rejects_git_head_option_injection(tmp_path: Path) -> None:
    """C1-01: trace-index.json の不正 git_head で読取専用 trace diff が外部ファイルを上書きしないこと。"""
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git(repo)
    spec = repo / "spec.md"
    spec.write_text("# 仕様\n\n## REQ-01 要件\n本文\n", encoding="utf-8")
    _run(["git", "add", "spec.md"], cwd=repo)
    _run(["git", "commit", "-q", "-m", "init"], cwd=repo)
    assert _run([sys.executable, CLI, "trace", "build", str(repo), "--json"]).returncode == 0
    spec.write_text("# 仕様\n\n## REQ-01 要件\n本文変更\n", encoding="utf-8")

    victim = tmp_path / "outside_victim.txt"
    victim.write_text("SECRET", encoding="utf-8")

    idx_path = repo / ".seihon" / "trace-index.json"
    idx_data = json.loads(idx_path.read_text(encoding="utf-8"))
    idx_data["git_head"] = f"--output={victim}"
    idx_path.write_text(json.dumps(idx_data, ensure_ascii=False, indent=2), encoding="utf-8")

    res = _run([sys.executable, CLI, "trace", "diff", str(repo), "--json"])
    assert res.returncode == 2
    assert victim.read_text(encoding="utf-8") == "SECRET"


def test_c1_03_retire_resume_corrupted_retired_rel_no_name_error(tmp_path: Path) -> None:
    """C1-03: 終端検証で retired_rel が越境パスでも NameError(SeihonError) を起こさないこと。"""
    repo = tmp_path / "repo"
    (repo / "docs").mkdir(parents=True)
    _init_git(repo)
    (repo / "docs" / "srs.md").write_text("# 要件定義書\n\n本文\n", encoding="utf-8")
    r_ret = _run([sys.executable, CLI, "retire", str(repo / "docs" / "srs.md"), "--reason", "v1", "--json"])
    assert r_ret.returncode == 0
    tx_id = json.loads(r_ret.stdout)["tx_id"]

    tx_path = repo / ".seihon" / "tx" / tx_id / "tx.json"
    tx_data = json.loads(tx_path.read_text(encoding="utf-8"))
    tx_data["items"][0]["retired_rel"] = "../outside.md"
    tx_path.write_text(json.dumps(tx_data, ensure_ascii=False, indent=2), encoding="utf-8")

    r_res = _run([sys.executable, CLI, "retire", "--resume", tx_id, "--root", str(repo), "--json"])
    assert r_res.returncode == 2
    assert "NameError" not in r_res.stdout
    assert "NameError" not in r_res.stderr


def test_c1_04_glossary_rejects_symlink(tmp_path: Path) -> None:
    """C1-04: --glossary は外向き symlink を終了コード2で拒否すること。"""
    outside = tmp_path / "outside_glossary.md"
    outside.write_text("# 用語集\n\n| 正名 | 非推奨の同義語 |\n|---|---|\n| 会員 | 顧客 |\n", encoding="utf-8")
    repo = tmp_path / "repo"
    (repo / "docs").mkdir(parents=True)
    _init_git(repo)
    srs = repo / "docs" / "srs.md"
    srs.write_text("# 要件\n\n## 概要\n顧客を管理する。\n", encoding="utf-8")
    link = repo / "docs" / "link.md"
    link.symlink_to(outside)

    r_treat = _run([sys.executable, CLI, "check", str(srs), "srs", "--root", str(repo), "--glossary", str(link), "--json"])
    assert r_treat.returncode == 2
    payload = json.loads(r_treat.stdout)
    assert payload["status"] == "error"

    # Control: 通常ファイルなら正常受理される
    real_gloss = tmp_path / "real_glossary.md"
    real_gloss.write_text("# 用語集\n\n| 正名 | 非推奨の同義語 |\n|---|---|\n| 会員 | 顧客 |\n", encoding="utf-8")
    r_ctrl = _run([sys.executable, CLI, "check", str(srs), "srs", "--root", str(repo), "--glossary", str(real_gloss), "--json"])
    assert r_ctrl.returncode in (0, 1)


def test_c1_05_doc_type_rejects_path_traversal(tmp_path: Path) -> None:
    """C1-05: doc_type 引数に絶対パスや相対脱出を渡しても外部 JSON を読まず fail-open skipped を返すこと。"""
    arr = tmp_path / "arr.json"
    arr.write_text('["/tmp/repo"]', encoding="utf-8")
    doc = tmp_path / "spec.md"
    doc.write_text("# 仕様\n\n## 概要\n本文\n", encoding="utf-8")

    r_doc = _run([sys.executable, CHECK_DOC, str(doc), str(tmp_path / "arr"), "--json"])
    assert r_doc.returncode == 0
    data_doc = json.loads(r_doc.stdout)
    assert data_doc["status"] == "skipped"

    r_cli = _run([sys.executable, CLI, "check", str(doc), "../../../../tmp/arr", "--root", str(tmp_path), "--json"])
    assert r_cli.returncode == 0
    data_cli = json.loads(r_cli.stdout)
    assert data_cli["status"] == "skipped"


def test_c1_06_viewer_excludes_active_outward_symlink_without_crash(tmp_path: Path) -> None:
    """C1-06: 現行ツリーに外向き symlink があっても閲覧サーバが落ちず 200 OK＋scan_issues 記録で除外すること。"""
    repo = tmp_path / "repo"
    (repo / "old").mkdir(parents=True)
    (repo / "README.md").write_text("# テスト\n\n本文\n", encoding="utf-8")
    outside = tmp_path / "secret.md"
    outside.write_text("# Secret\n", encoding="utf-8")

    state = ViewerState(specs=[ProjectSpec(project_id="p1", name="repo", root_real=repo.resolve())])
    srv = ViewerHTTPServer(("127.0.0.1", 0), state)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        (repo / "ext.md").symlink_to(outside)
        data = _fetch_json(port, "/api/projects?refresh=1")
        assert len(data["projects"]) == 1
        snap = scan_project(ProjectSpec(project_id="p1", name="repo", root_real=repo.resolve()))
        assert any(i.get("code") == "outward_symlink_excluded" for i in snap.scan_issues)
        assert all(d.rel_path != "ext.md" for d in snap.active_docs.values())
    finally:
        srv.shutdown()
        srv.server_close()


def test_c1_07_markdown_js_prototype_key_safety() -> None:
    """C1-07: markdown.js が assetsMap / docLinksMap 参照時に Object.prototype 衝突を防御していること。"""
    js_text = (SEIHON_ROOT / "viewer" / "static" / "markdown.js").read_text(encoding="utf-8")
    assert "hasOwnProperty.call" in js_text
    node_check = (
        "const m = {}; "
        "const fn = (map, k) => (map && typeof map === 'object' && Object.prototype.hasOwnProperty.call(map, k) && typeof map[k] === 'string') ? map[k] : null; "
        "if (fn(m, 'constructor') !== null || fn(m, 'toString') !== null) process.exit(1);"
    )
    assert _run(["node", "-e", node_check]).returncode == 0


def test_c1_08_viewer_resolves_percent_encoded_links_and_assets(tmp_path: Path) -> None:
    """C1-08: 閲覧アプリが %28/%29/%20 を含む符号化済み画像・文書リンクを解決すること。"""
    repo = tmp_path / "repo"
    (repo / "docs").mkdir(parents=True)
    (repo / "docs" / "fig(1).png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (repo / "docs" / "sub(1).md").write_text("# Sub\n", encoding="utf-8")
    (repo / "docs" / "treat.md").write_text(
        "# Treat\n\n![図](fig%281%29.png)\n[詳細](sub%281%29.md)\n",
        encoding="utf-8",
    )

    snap = scan_project(ProjectSpec(project_id="p1", name="repo", root_real=repo.resolve()))
    treat_doc = next(d for d in snap.active_docs.values() if d.rel_path == "docs/treat.md")
    assert "fig%281%29.png" in treat_doc.assets_map
    assert "sub%281%29.md" in treat_doc.doc_links_map


def test_c1_09_viewer_retired_header_and_yaml_comment_title(tmp_path: Path) -> None:
    """C1-09: 先頭 doc_type コメント・Setext H1 の退避ヘッダ抽出と YAML コメント非誤認を確認する。"""
    repo = tmp_path / "repo"
    (repo / "docs").mkdir(parents=True)
    _init_git(repo)
    comm = repo / "docs" / "comm.md"
    comm.write_text("<!-- seihon:doc_type: srs -->\n# コメント付き要件\n\n## 概要\n本文\n", encoding="utf-8")
    setext = repo / "docs" / "setext.md"
    setext.write_text("Setext要件\n==========\n\n## 概要\n本文\n", encoding="utf-8")
    yaml_doc = repo / "docs" / "yaml.md"
    yaml_doc.write_text("---\n# internal yaml note\ndoc_type: srs\n---\n# 正式タイトル\n\n## 概要\n本文\n", encoding="utf-8")

    assert _run([sys.executable, CLI, "retire", str(comm), "--reason", "認証刷新", "--json"]).returncode == 0
    assert _run([sys.executable, CLI, "retire", str(setext), "--reason", "設計更新", "--json"]).returncode == 0

    snap = scan_project(ProjectSpec(project_id="p1", name="repo", root_real=repo.resolve()))
    active_yaml = next(d for d in snap.active_docs.values() if d.rel_path == "docs/yaml.md")
    assert active_yaml.title == "正式タイトル"
    assert all(h["text"] != "internal yaml note" for h in active_yaml.headings)

    arch_comm = next(d for d in snap.archived_docs.values() if d.rel_path.endswith("-comm.md"))
    assert arch_comm.retired_meta["has_structured_header"] is True
    assert arch_comm.retired_meta["reasons"] == ["認証刷新"]

    arch_setext = next(d for d in snap.archived_docs.values() if d.rel_path.endswith("-setext.md"))
    assert arch_setext.retired_meta["has_structured_header"] is True
    assert arch_setext.retired_meta["reasons"] == ["設計更新"]


def test_c1_10_bom_markdown_parity_in_check(tmp_path: Path) -> None:
    """C1-10: UTF-8 BOM の有無で check_doc / seihon_cli check の判定結果が変化しないこと。"""
    gloss = tmp_path / "glossary.md"
    gloss.write_text("# 用語集\n\n| 正名 | 非推奨の同義語 |\n|---|---|\n| 会員 | 顧客 |\n", encoding="utf-8")
    content = (
        "# 顧客移行プロジェクト設計\n\n"
        "## Context\n会員を移行する。\n\n"
        "## Non-Goals\nなし。\n\n"
        "## Alternatives Considered\nなし。\n\n"
        "## Detailed Design\nなし。\n\n"
        "## トレーサビリティ\n| 要素 | 対応要件 ID |\n|---|---|\n| 移行器 | REQ-01 |\n"
    )
    ctrl = tmp_path / "ctrl.md"
    ctrl.write_text(content, encoding="utf-8")
    treat = tmp_path / "treat.md"
    treat.write_bytes(b"\xef\xbb\xbf" + content.encode("utf-8"))

    r_ctrl = _run([sys.executable, CLI, "check", str(ctrl), "design-doc", "--root", str(tmp_path), "--glossary", str(gloss), "--json"])
    r_treat = _run([sys.executable, CLI, "check", str(treat), "design-doc", "--root", str(tmp_path), "--glossary", str(gloss), "--json"])
    assert r_ctrl.returncode == 0
    assert r_treat.returncode == 0
    assert json.loads(r_ctrl.stdout)["status"] == "pass"
    assert json.loads(r_treat.stdout)["status"] == "pass"


def test_c2_01_viewer_blocks_http11_keepalive_request_smuggling(tmp_path: Path) -> None:
    """C2-01: 不正 Origin の POST ボディに密輸した GET が同一 TCP 接続で実行されないこと。"""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "README.md").write_text("# SecretSpec\n", encoding="utf-8")
    state = ViewerState(specs=[ProjectSpec(project_id="p1", name="secret-proj", root_real=repo.resolve())])
    srv = ViewerHTTPServer(("127.0.0.1", 0), state)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        smuggled = f"GET /api/projects HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n"
        req = (
            f"POST / HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
            f"Origin: http://example.invalid\r\nContent-Type: text/plain\r\n"
            f"Content-Length: {len(smuggled)}\r\n\r\n"
            + smuggled
        )
        with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            sock.sendall(req.encode())
            chunks: list[bytes] = []
            while True:
                data = sock.recv(8192)
                if not data:
                    break
                chunks.append(data)
            raw = b"".join(chunks).decode("utf-8", errors="replace")
        assert "403 Forbidden" in raw
        assert "200 OK" not in raw
        assert "secret-proj" not in raw
        assert "Cross-Origin-Resource-Policy: same-origin" in raw

        # Sec-Fetch-Site: cross-site も 403 拒否
        with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            sock.sendall(
                f"GET /api/projects HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
                f"Sec-Fetch-Site: cross-site\r\nConnection: close\r\n\r\n".encode()
            )
            cross_resp = sock.recv(8192).decode("utf-8", errors="replace")
        assert "403 Forbidden" in cross_resp
    finally:
        srv.shutdown()
        srv.server_close()


def test_c2_02_retire_resume_recovers_after_post_swap_crash(tmp_path: Path) -> None:
    """C2-02: 原子交換直後かつ tx.json 更新前の中断から --resume で冪等完遂できること。"""
    repo = tmp_path / "repo"
    (repo / "docs").mkdir(parents=True)
    (repo / ".seihon" / "staging" / "cand").mkdir(parents=True)
    _init_git(repo)
    a = repo / "docs" / "a.md"
    b = repo / "docs" / "b.md"
    a.write_text("# Doc A v1\n\nOld A\n", encoding="utf-8")
    b.write_text("# Doc B v1\n\nOld B\n", encoding="utf-8")
    ca = repo / ".seihon" / "staging" / "cand" / "a.md"
    cb = repo / ".seihon" / "staging" / "cand" / "b.md"
    ca.write_text("# Doc A v2\n\nNew A\n", encoding="utf-8")
    cb.write_text("# Doc B v2\n\nNew B\n", encoding="utf-8")

    sim = f"""
import sys
sys.path.insert(0, {str(SCRIPTS_DIR)!r})
import retire_doc, seihon_cli
orig_ex = retire_doc._atomic_exchange_files
called = [0]
def wrapped(*args, **kwargs):
    res = orig_ex(*args, **kwargs)
    called[0] += 1
    if called[0] == 1:
        raise OSError("simulated crash right after atomic swap")
    return res
retire_doc._atomic_exchange_files = wrapped
sys.exit(seihon_cli.main([
    "retire", {str(a)!r}, {str(b)!r},
    "--root", {str(repo)!r}, "--reason", "refresh",
    "--replace-with", {str(ca)!r}, {str(cb)!r}, "--json"
]))
"""
    r_crash = _run([sys.executable, "-c", sim])
    assert r_crash.returncode == 1
    tx_id = json.loads(r_crash.stdout)["tx_id"]
    assert a.read_text(encoding="utf-8").startswith("# Doc A v2")

    r_resume = _run([sys.executable, CLI, "retire", "--resume", tx_id, "--root", str(repo), "--json"])
    assert r_resume.returncode == 0
    assert json.loads(r_resume.stdout)["status"] == "committed"
    assert a.read_text(encoding="utf-8").startswith("# Doc A v2")
    assert b.read_text(encoding="utf-8").startswith("# Doc B v2")


def test_c2_03_git_diff_blocks_external_diff_and_ignores_color_config(tmp_path: Path) -> None:
    """C2-03: diff.external 実行を抑止し、color.diff=always でも git_hunk_overlap を維持すること。"""
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git(repo)
    (repo / "spec.md").write_text("# Spec\n\n## REQ-01 Auth\nAuth spec\n", encoding="utf-8")
    (repo / "app.py").write_text("# @seihon: REQ-01\ndef auth():\n    # old comment\n    return 1\n", encoding="utf-8")
    _run(["git", "add", "."], cwd=repo)
    _run(["git", "commit", "-q", "-m", "init"], cwd=repo)
    assert _run([sys.executable, CLI, "trace", "build", str(repo), "--json"]).returncode == 0
    (repo / "app.py").write_text("# @seihon: REQ-01\ndef auth():\n    # new comment\n    return 1\n", encoding="utf-8")

    marker = tmp_path / "ext_ran.txt"
    helper = tmp_path / "ext.sh"
    helper.write_text(f"#!/bin/sh\necho RAN > {marker}\n", encoding="utf-8")
    helper.chmod(0o755)
    _run(["git", "config", "diff.external", str(helper)], cwd=repo)
    _run(["git", "config", "color.diff", "always"], cwd=repo)

    res = _run([sys.executable, CLI, "trace", "diff", str(repo), "--include-cosmetic", "--json"])
    assert res.returncode == 0
    assert not marker.exists()
    changes = json.loads(res.stdout)["changes"]
    assert any(c.get("change_type") == "cosmetic_only" and c.get("git_hunk_overlap") is True for c in changes)


def test_c2_05_viewer_refresh_reloads_registry_file(tmp_path: Path) -> None:
    """C2-05: serve --registry 起動後に projects.json へ案件追加して ?refresh=1 で反映されること。"""
    pa = tmp_path / "projA"
    pa.mkdir()
    (pa / "a.md").write_text("# A\n", encoding="utf-8")
    pb = tmp_path / "projB"
    pb.mkdir()
    (pb / "b.md").write_text("# B\n", encoding="utf-8")
    reg_file = tmp_path / "projects.json"
    reg_file.write_text(json.dumps([{"name": "A", "path": str(pa)}]), encoding="utf-8")

    srv = create_server(project_root=None, registry_path=str(reg_file), port=0)
    port = srv.bound_port
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        before = [p["name"] for p in _fetch_json(port, "/api/projects")["projects"]]
        assert before == ["A"]
        reg_file.write_text(
            json.dumps([{"name": "A", "path": str(pa)}, {"name": "B", "path": str(pb)}]),
            encoding="utf-8",
        )
        after = [p["name"] for p in _fetch_json(port, "/api/projects?refresh=1")["projects"]]
        assert after == ["A", "B"]
    finally:
        srv.shutdown()
        srv.server_close()


def test_c2_06_extract_skeleton_handles_deep_python_recursion_error(tmp_path: Path) -> None:
    """C2-06: 深い加算式を含む .py でも reverse が RecursionError(exit 2) でクラッシュせず診断へ閉じ込めること。"""
    repo = tmp_path / "repo"
    (repo / "docs").mkdir(parents=True)
    _init_git(repo)
    spec = repo / "docs" / "spec.md"
    spec.write_text("# 詳細設計\n", encoding="utf-8")
    (repo / "deep.py").write_text("x = " + " + ".join(["1"] * 1200) + "\n", encoding="utf-8")
    (repo / "ok.py").write_text("def healthy_func():\n    return 42\n", encoding="utf-8")

    res = _run([sys.executable, CLI, "reverse", str(spec), "detailed-design-process", "--root", str(repo), "--json"])
    assert res.returncode == 1
    data = json.loads(res.stdout)
    assert any(d.get("code") == "python_parse_error" and "RecursionError" in d.get("message", "") for d in data["diagnostics"])
    assert any(
        f.get("provenance") == "observed_from_code" and f.get("source", {}).get("symbol") == "healthy_func"
        for f in data["facts"]
    )


def test_c2_07_check_tone_invalid_dict_shapes_fail_open(tmp_path: Path) -> None:
    """C2-07: check_tone --dict に JSON 配列や null ルールを渡しても fail-open(skipped, exit 0) になること。"""
    doc = tmp_path / "doc.md"
    doc.write_text("# 仕様\n\n本文です。\n", encoding="utf-8")
    arr = tmp_path / "arr.json"
    arr.write_text("[]", encoding="utf-8")
    null_rules = tmp_path / "null_rules.json"
    null_rules.write_text('{"rules": null}', encoding="utf-8")

    for bad_dict in (arr, null_rules):
        res = _run([sys.executable, CHECK_TONE, str(doc), "--dict", str(bad_dict), "--json"])
        assert res.returncode == 0
        assert json.loads(res.stdout)["status"] == "skipped"


def test_c2_08_check_glossary_context_canonical_and_non_prose_masking(tmp_path: Path) -> None:
    """C2-08: --context 指定時の自コンテキスト正名保護、複バッククォート・~~~フェンス・HTMLコメント除外を確認する。"""
    gloss = tmp_path / "glossary.md"
    gloss.write_text(
        "# 用語集\n\n| 正名 | コンテキスト | 非推奨の同義語 |\n|---|---|---|\n"
        "| 顧客 | | クライアント |\n"
        "| クライアント | 認証 | OAuthアプリ |\n"
        "| 会員 | - | user |\n",
        encoding="utf-8",
    )
    doc1 = tmp_path / "doc1.md"
    doc1.write_text("# 認証\n\n認証クライアントを登録する。\n", encoding="utf-8")
    doc2 = tmp_path / "doc2.md"
    doc2.write_text(
        "# コード\n\n``SELECT `user` FROM members``\n\n~~~sql\nSELECT user FROM members;\n~~~\n\n<!-- 旧user移行 -->\n",
        encoding="utf-8",
    )

    r1 = _run([sys.executable, CLI, "check", str(doc1), "srs", "--root", str(tmp_path), "--glossary", str(gloss), "--context", "認証", "--json"])
    assert json.loads(r1.stdout)["checks"]["glossary"]["status"] == "pass"

    r2 = _run([sys.executable, CLI, "check", str(doc2), "srs", "--root", str(tmp_path), "--glossary", str(gloss), "--json"])
    assert json.loads(r2.stdout)["checks"]["glossary"]["status"] == "pass"
