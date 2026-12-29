"""seihon v2 Phase 1（seihon_fs / trace_index 二層アーキテクチャ / seihon_cli）の単体・結合テスト。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import conftest  # noqa: F401  # sys.path に skills/seihon/scripts を登録するため import する
import check_doc
import seihon_cli
import seihon_fs
import trace_index as ti

CLI_SCRIPT = Path(seihon_cli.__file__).resolve()


def _run_cli(
    *args: str, cwd: Path | None = None, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CLI_SCRIPT), *args],
        cwd=str(cwd) if cwd is not None else None,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def _loads_strict_json(raw_json: str) -> dict:
    """重複キーが存在しない単一の妥当なJSONオブジェクトであることを検証してパースする。"""
    def _reject_dup(pairs: list[tuple[str, object]]) -> dict[str, object]:
        obj: dict[str, object] = {}
        for k, v in pairs:
            assert k not in obj, f"JSON出力に重複キーが存在する: {k!r}"
            obj[k] = v
        return obj

    parsed = json.loads(raw_json, object_pairs_hook=_reject_dup)
    assert isinstance(parsed, dict)
    return parsed


def _setup_minimal_project(root: Path) -> None:
    (root / "docs").mkdir(parents=True, exist_ok=True)
    (root / "src").mkdir(parents=True, exist_ok=True)
    (root / "docs" / "srs.md").write_text(
        "# 要件定義書\n\n"
        "## 機能要件一覧\n\n"
        "| 要件 ID | 内容 |\n"
        "|---|---|\n"
        "| `REQ-V2-01` | 受注を作成する |\n"
        "| REQ-V2-02 | 在庫を引き当てる |\n\n"
        "### [NFR-SEC-01] 入力検証\n"
        "REQ-V2-01 と REQ-V2-02 の入力を検証する。\n\n"
        "## トレーサビリティ\n\n"
        "| 要件 ID | 上位要求 ID |\n"
        "|---|---|\n"
        "| REQ-V2-01 | BIZ-01 |\n",
        encoding="utf-8",
    )
    (root / "src" / "order.py").write_text(
        "# @seihon: REQ-V2-01\n"
        "def create_order(amount: int) -> int:\n"
        '    """受注を作成する。"""\n'
        "    return amount + 1\n",
        encoding="utf-8",
    )
    (root / "src" / "stock.ts").write_text(
        "// @seihon-start: REQ-V2-02, NFR-SEC-01\n"
        "export function reserveStock(qty: number): number {\n"
        "  return qty;\n"
        "}\n"
        "// @seihon-end: REQ-V2-02, NFR-SEC-01\n",
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# 1. Markdown ID文法・宣言と参照の分離
# ---------------------------------------------------------------------------


def test_doc_id_declaration_and_reference_separation():
    md = (
        "# タイトル REQ-TITLE-01\n\n"
        "```markdown\n"
        "## REQ-FENCE-01: コードフェンス内は宣言しない\n"
        "```\n\n"
        "<!-- ## REQ-COMMENT-01: HTMLコメント内も宣言しない -->\n\n"
        "## [REQ-HEAD-01] 見出し宣言（参照: REQ-REF-01）\n"
        "地の文の req-lower-01 や SINGLE や REQ-PROSE-01 は宣言にならない。\n\n"
        "## 機能要件\n\n"
        "| 要件 ID | 関連 ID |\n"
        "|---|---|\n"
        "| `REQ-TBL-01` | REQ-COL2-01 |\n"
        "| REQ-V2-02 | - |\n\n"
        "| 対応要件 ID | 備考 |\n"
        "|---|---|\n"
        "| REQ-NOT-DEF-01 | 除外語「対応」を含む第1列は定義表ではない |\n\n"
        "## トレーサビリティ\n\n"
        "| 要件 ID | 上位要求 ID |\n"
        "|---|---|\n"
        "| REQ-TRACE-01 | BIZ-01 |\n"
    )
    decls, refs = ti.extract_doc_ids(md, "docs/sample.md")
    decl_ids = [d["id"] for d in decls]
    ref_ids = {r["id"] for r in refs}

    assert decl_ids == ["REQ-HEAD-01", "REQ-TBL-01", "REQ-V2-02"]
    assert "REQ-FENCE-01" not in decl_ids and "REQ-FENCE-01" not in ref_ids
    assert "REQ-COMMENT-01" not in decl_ids and "REQ-COMMENT-01" not in ref_ids
    assert "req-lower-01" not in ref_ids
    assert "SINGLE" not in ref_ids
    assert {
        "REQ-TITLE-01",
        "REQ-REF-01",
        "REQ-PROSE-01",
        "REQ-COL2-01",
        "REQ-NOT-DEF-01",
        "REQ-TRACE-01",
        "BIZ-01",
    }.issubset(ref_ids)


def test_heading_exact_match_trace_section_boundary_and_html_comment_fence():
    md1 = (
        "## REQ-01-lower\n"
        "## REQ-01-\n"
        "## REQ-02 - 正常見出し\n"
        "## Traceability\n\n"
        "### A-1 節配下のH3宣言\n\n"
        "| 要件 ID | 上位要求 ID |\n"
        "|---|---|\n"
        "| TBL-REF-01 | BIZ-01 |\n"
    )
    decls1, _ = ti.extract_doc_ids(md1, "doc1.md")
    assert [d["id"] for d in decls1] == ["REQ-02", "A-1"]

    md2 = (
        "# Traceability\n\n"
        "| 要件 ID | 上位要求 ID |\n"
        "|---|---|\n"
        "| TBL-H1-REF | BIZ-01 |\n"
    )
    decls2, refs2 = ti.extract_doc_ids(md2, "doc2.md")
    assert decls2 == []
    assert "TBL-H1-REF" in {r["id"] for r in refs2}

    md_comment_fence = "<!--\n```\n-->\n## A-1 title\n"
    decls3, _ = ti.extract_doc_ids(md_comment_fence, "doc3.md")
    assert [d["id"] for d in decls3] == ["A-1"]


def test_duplicate_declaration_error_and_excluded_dirs_ignored(tmp_path):
    _setup_minimal_project(tmp_path)
    for excluded in ("old", ".seihon", "docs.tsuzuri", "node_modules"):
        d = tmp_path / excluded
        d.mkdir(parents=True, exist_ok=True)
        (d / "dup.md").write_text("## REQ-V2-01: 退避済み重複\n", encoding="utf-8")

    res_ok, code_ok = ti.run_trace_build(tmp_path)
    assert code_ok == 0
    assert res_ok["baseline_updated"] is True

    index_path = tmp_path / ti.INDEX_REL_PATH
    before_bytes = index_path.read_bytes()
    (tmp_path / "docs" / "other.md").write_text("## REQ-V2-01: 現行重複\n", encoding="utf-8")

    res_dup, code_dup = ti.run_trace_build(tmp_path)
    assert code_dup == 1
    assert res_dup["baseline_updated"] is False
    assert any(
        d["code"] == "duplicate_declaration" and d["severity"] == "error"
        for d in res_dup["diagnostics"]
    )
    assert index_path.read_bytes() == before_bytes


def test_undeclared_reference_warn_vs_strict_error(tmp_path):
    _setup_minimal_project(tmp_path)
    res_warn, code_warn = ti.run_trace_build(tmp_path, strict=False)
    assert code_warn == 0
    assert any(
        d["code"] == "undeclared_reference" and d["severity"] == "warn" and d["id"] == "BIZ-01"
        for d in res_warn["diagnostics"]
    )

    res_strict, code_strict = ti.run_trace_build(tmp_path, strict=True)
    assert code_strict == 1
    assert res_strict["baseline_updated"] is False
    assert any(
        d["code"] == "undeclared_reference" and d["severity"] == "error" and d["id"] == "BIZ-01"
        for d in res_strict["diagnostics"]
    )


# ---------------------------------------------------------------------------
# 2. Layer 1: Python 言語認識パーサー（@seihon: AST / @seihon-start..end / @seihon-file:）
# ---------------------------------------------------------------------------


def test_python_ast_anchors_compound_statements_orphaned_and_triple_quote_unparseable():
    src = (
        "# @seihon-file: FILE-01\n"
        'FAKE_LITERAL = "# @seihon: FAKE-99"\n\n'
        "# @seihon: CLS-01\n"
        "# @seihon: CLS-02\n"
        "class OrderService:\n"
        "    # @seihon: MTH-01\n"
        "    # 説明コメントを挟む\n"
        "    @staticmethod\n"
        "    def run(x: int) -> int:\n"
        "        return x * 2\n\n"
        "if True:\n"
        "    # @seihon: COND-01\n"
        "    def branch_fn() -> int:\n"
        "        return 1\n"
        "try:\n"
        "    # @seihon: TRY-01\n"
        "    def guarded_fn() -> int:\n"
        "        return 2\n"
        "except Exception:\n"
        "    pass\n"
    )
    bnds, diags, is_unp = ti.analyze_python_file(src, src.encode("utf-8"), "src/svc.py")
    assert not is_unp
    assert diags == []

    by_sym = {b["symbol"]: b for b in bnds}
    assert set(by_sym.keys()) == {
        "<file>",
        "OrderService",
        "OrderService.run",
        "branch_fn",
        "guarded_fn",
    }
    assert by_sym["<file>"]["ids"] == ["FILE-01"]
    assert by_sym["OrderService"]["ids"] == ["CLS-01", "CLS-02"]
    assert by_sym["OrderService.run"]["ids"] == ["MTH-01"]
    assert all("FAKE-99" not in b["ids"] for b in bnds)
    assert by_sym["OrderService"]["shape_hash"] != by_sym["OrderService.run"]["shape_hash"]

    # 後続シンボル無しの @seihon: は自動昇格せず orphaned_anchor (error)
    orphan_src = "x = 1\n# @seihon: ORPHAN-01\n"
    bnds_o, diags_o, _ = ti.analyze_python_file(
        orphan_src, orphan_src.encode("utf-8"), "src/o.py"
    )
    assert bnds_o == []
    assert any(d["code"] == "orphaned_anchor" and d["severity"] == "error" for d in diags_o)

    # 構文エラー時でも三重引用符内の擬似アンカーは抽出しない
    py_broken = 'S = """\n# @seihon: FAKE-02\n"""\ndef broken(:\n'
    pb, _, is_unp_b = ti.analyze_python_file(py_broken, py_broken.encode("utf-8"), "broken.py")
    assert is_unp_b is True
    assert pb == []


def test_python_explicit_range_markers_partial_function_and_relative_indent():
    py_base = (
        "def calculate(items: list[int]) -> int:\n"
        "    header = len(items)\n"
        "    # @seihon-start: REQ-CALC-01\n"
        "    total = 0\n"
        "    for item in items:\n"
        "        if item > 0:\n"
        "            total += item * 2\n"
        "    # @seihon-end: REQ-CALC-01\n"
        "    return total + header\n"
    )
    # 範囲外のコード変更 + 範囲内のコメント・空行・連続空白変更 -> shape_hash 不変
    py_cosmetic_and_outside = (
        "def calculate(items: list[int]) -> int:\n"
        "    header = len(items) + 999\n"
        "    # @seihon-start: REQ-CALC-01\n"
        "    # 範囲内メモ追加\n\n"
        "    total =   0\n"
        "    for item in items:\n"
        "        if item > 0:\n"
        "            total +=   item * 2  # inline\n"
        "    # @seihon-end: REQ-CALC-01\n"
        "    return total + header\n"
    )
    # クラスメソッドへ移動して全体字下げが +4 増えても相対構造が同じなら同一 shape_hash
    py_reindented = (
        "class Calculator:\n"
        "    def calculate(self, items: list[int]) -> int:\n"
        "        # @seihon-start: REQ-CALC-01\n"
        "        total = 0\n"
        "        for item in items:\n"
        "            if item > 0:\n"
        "                total += item * 2\n"
        "        # @seihon-end: REQ-CALC-01\n"
        "        return total\n"
    )
    # 相対インデント変化（if の外へ文が出た制御フロー変化）は必ず別ハッシュになる
    py_dedent_bug = (
        "def calculate(items: list[int]) -> int:\n"
        "    # @seihon-start: REQ-CALC-01\n"
        "    total = 0\n"
        "    for item in items:\n"
        "        if item > 0:\n"
        "            pass\n"
        "        total += item * 2\n"
        "    # @seihon-end: REQ-CALC-01\n"
        "    return total\n"
    )
    b1, d1, u1 = ti.analyze_python_file(py_base, py_base.encode("utf-8"), "calc.py")
    b2, d2, u2 = ti.analyze_python_file(
        py_cosmetic_and_outside, py_cosmetic_and_outside.encode("utf-8"), "calc.py"
    )
    b3, d3, u3 = ti.analyze_python_file(
        py_reindented, py_reindented.encode("utf-8"), "calc.py"
    )
    b4, d4, u4 = ti.analyze_python_file(
        py_dedent_bug, py_dedent_bug.encode("utf-8"), "calc.py"
    )
    assert not (u1 or u2 or u3 or u4)
    assert d1 == [] and d2 == [] and d3 == [] and d4 == []
    assert b1[0]["scope"] == "range" and b1[0]["ids"] == ["REQ-CALC-01"]
    assert b1[0]["shape_hash"] == b2[0]["shape_hash"]
    assert b1[0]["shape_hash"] == b3[0]["shape_hash"]
    assert b1[0]["shape_hash"] != b4[0]["shape_hash"]


# ---------------------------------------------------------------------------
# 3. Layer 2: 非Python正常系（TS複雑型・分割代入・ASI・多言語字句分離・範囲ネスト）
# ---------------------------------------------------------------------------


def test_non_python_ts_complex_types_destructuring_and_asi_changes_detected():
    """旧自前パーサーで6巡問題となったTS条件型・分割代入・セミコロン無しASIの変更を100%検知する。"""
    ts_v1 = (
        "// @seihon-start: REQ-TS-01\n"
        "export function check<T>(v: unknown): {} extends T ? { a: number } : string {\n"
        "  const { x } = { x: 1 }\n"
        "  const total = x\n"
        "    // 途中コメント\n"
        "    + 10\n"
        "  return total as any\n"
        "}\n"
        "// @seihon-end: REQ-TS-01\n"
    )
    # Layer 2B (TS/JS): 範囲外へのコメント追加・行移動はハッシュ不変（moved）、範囲内の変更は生テキスト比較で確実に検知する
    ts_outside_moved = "// 範囲外コメント追加\n\n" + ts_v1
    ts_edit_destruct = ts_v1.replace("{ x: 1 }", "{ x: 2 }")
    ts_edit_asi = ts_v1.replace("+ 10", "+ 20")

    b1, d1, u1 = ti.analyze_generic_file(ts_v1, ts_v1.encode("utf-8"), "a.ts", ".ts")
    bm, dm, um = ti.analyze_generic_file(ts_outside_moved, ts_outside_moved.encode("utf-8"), "a.ts", ".ts")
    bd, _, _ = ti.analyze_generic_file(
        ts_edit_destruct, ts_edit_destruct.encode("utf-8"), "a.ts", ".ts"
    )
    ba, _, _ = ti.analyze_generic_file(ts_edit_asi, ts_edit_asi.encode("utf-8"), "a.ts", ".ts")

    assert not u1 and not um and d1 == [] and dm == []
    assert b1[0]["shape_hash"] == bm[0]["shape_hash"]
    assert b1[0]["shape_hash"] != bd[0]["shape_hash"]
    assert b1[0]["shape_hash"] != ba[0]["shape_hash"]

    # JS ASI 改行差・文字列空白保持・コメント後正規表現リテラル・単独CR改行
    js_ret_same = "// @seihon-start: JS-01\nfunction calc() {\n  return 1\n}\n// @seihon-end: JS-01\n"
    js_ret_asi = "// @seihon-start: JS-01\nfunction calc() {\n  return\n  1\n}\n// @seihon-end: JS-01\n"
    js_re1 = "// @seihon-start: JS-01\nfunction f(s) { return /*a*/ /a  b/.test(s); }\n// @seihon-end: JS-01\n"
    js_re2 = "// @seihon-start: JS-01\nfunction f(s) { return /*a*/ /a b/.test(s); }\n// @seihon-end: JS-01\n"
    js_cr = "// @seihon-start: JS-01\nfunction calc() {\n  return\r1\n}\n// @seihon-end: JS-01\n"

    h_same = ti.analyze_generic_file(js_ret_same, js_ret_same.encode(), "c.js", ".js")[0][0]["shape_hash"]
    h_asi = ti.analyze_generic_file(js_ret_asi, js_ret_asi.encode(), "c.js", ".js")[0][0]["shape_hash"]
    h_cr = ti.analyze_generic_file(js_cr, js_cr.encode(), "c.js", ".js")[0][0]["shape_hash"]
    h_re1 = ti.analyze_generic_file(js_re1, js_re1.encode(), "r.js", ".js")[0][0]["shape_hash"]
    h_re2 = ti.analyze_generic_file(js_re2, js_re2.encode(), "r.js", ".js")[0][0]["shape_hash"]

    assert h_same != h_asi
    assert h_same != h_cr
    assert h_re1 != h_re2


def test_multilanguage_fake_anchor_exclusion_and_semantic_ranges():
    """Rust（Layer 2B）・Go・SQL・YAML・Shell・HTML の偽アンカー除外と範囲マーカー抽出を検証する。"""
    # Rust（Layer 2B）: 専用コメント行の明示範囲とコード行内生テキストの非誤認
    rs_src = (
        'const FAKE: &str = r#"// @seihon-file: FAKE-RS"#;\n'
        "// @seihon-start: RS-01\n"
        "pub fn pick<'a>(x: &'a str, sep: char) -> &'a str {\n"
        "    if sep == ',' { x } else { x }\n"
        "}\n"
        "// @seihon-end: RS-01\n"
    )
    rb, rd, ru = ti.analyze_generic_file(rs_src, rs_src.encode("utf-8"), "lib.rs", ".rs")
    assert not ru and rd == [] and len(rb) == 1 and rb[0]["ids"] == ["RS-01"] and rb[0]["parse_mode"] == "range_raw"

    # Go: raw string literal 内の偽アンカー除外
    go_src = (
        "package main\n"
        "const q = `\n// @seihon-start: FAKE-GO\n`\n"
        "// @seihon-start: GO-01\n"
        "func Value() interface{} { return 1 }\n"
        "// @seihon-end: GO-01\n"
    )
    gb, gd, gu = ti.analyze_generic_file(go_src, go_src.encode("utf-8"), "main.go", ".go")
    assert not gu and gd == [] and len(gb) == 1 and gb[0]["ids"] == ["GO-01"]

    # SQL (Layer 2B): 専用コメント行の範囲抽出 + LF正規化生テキスト比較（方言矛盾回避のため安全側検知）
    sql_src = (
        "-- @seihon-start: SQL-01\n"
        "CREATE TABLE orders (\n"
        "  id INT PRIMARY KEY\n"
        ");\n"
        "-- @seihon-end: SQL-01\n"
    )
    sql_crlf = sql_src.replace("\n", "\r\n")
    sql_chg = sql_src.replace("id INT PRIMARY KEY", "id BIGINT PRIMARY KEY")
    sb1, sd1, su1 = ti.analyze_generic_file(sql_src, sql_src.encode("utf-8"), "s.sql", ".sql")
    sb2, _, _ = ti.analyze_generic_file(sql_crlf, sql_crlf.encode("utf-8"), "s.sql", ".sql")
    sb3, _, _ = ti.analyze_generic_file(sql_chg, sql_chg.encode("utf-8"), "s.sql", ".sql")
    assert not su1 and sd1 == [] and len(sb1) == 1 and sb1[0]["ids"] == ["SQL-01"]
    assert sb1[0]["parse_mode"] == "range_raw"
    assert sb1[0]["shape_hash"] == sb2[0]["shape_hash"]
    assert sb1[0]["shape_hash"] != sb3[0]["shape_hash"]

    # XML: タグ属性文字列・CDATA内偽アンカー除外と `<!-- @seihon-start -->` 抽出（Layer 2A）
    xml_src = (
        '<div data-note="<!-- @seihon-file: FAKE-XML-1 -->">Don\'t panic</div>\n'
        "<![CDATA[\n<!-- @seihon-start: FAKE-XML-2 -->\n]]>\n"
        "<!-- @seihon-start: UI-01 -->\n"
        "<button type=\"button\">Submit</button>\n"
        "<!-- @seihon-end: UI-01 -->\n"
    )
    hb, hd, hu = ti.analyze_generic_file(xml_src, xml_src.encode("utf-8"), "v.xml", ".xml")
    assert not hu and hd == [] and len(hb) == 1 and hb[0]["ids"] == ["UI-01"]


def test_range_nesting_multi_id_group_order_and_same_id_multiple_ranges(tmp_path):
    """包含ネスト・複数IDグループ（順不同／連続個別終了）・同一ID複数範囲・部分削除照合を検証する。"""
    src = (
        "// @seihon-start: OUTER-01\n"
        "export function workflow(x: number): number {\n"
        "  const step1 = x + 1;\n"
        "  // @seihon-start: INNER-01, INNER-02\n"
        "  const step2 = step1 * 2;\n"
        "  // @seihon-end: INNER-02, INNER-01\n"
        "  return step2;\n"
        "}\n"
        "// @seihon-end: OUTER-01\n\n"
        "// @seihon-start: GRP-01, GRP-02\n"
        "export const LIMIT = 100;\n"
        "// @seihon-end: GRP-01\n"
        "// @seihon-end: GRP-02\n\n"
        "// @seihon-start: MULTI-01\n"
        "export const PART_A = 1;\n"
        "// @seihon-end: MULTI-01\n\n"
        "// @seihon-start: MULTI-01\n"
        "export const PART_B = 2;\n"
        "// @seihon-end: MULTI-01\n"
    )
    bnds, diags, is_unp = ti.analyze_generic_file(src, src.encode("utf-8"), "wf.ts", ".ts")
    assert not is_unp
    assert diags == []
    # OUTER-01(1), INNERshared(1), GRP-01(1), GRP-02(1), MULTI-01(2) = 6 bindings
    assert len(bnds) == 6
    inner_bnd = [b for b in bnds if b["ids"] == ["INNER-01", "INNER-02"]]
    assert len(inner_bnd) == 1

    # 外側のみ変更したとき INNER-01/INNER-02 のハッシュは不変で OUTER-01 のみ変化する
    src_outer_edited = src.replace("const step1 = x + 1;", "const step1 = x + 99;")
    bnds2, _, _ = ti.analyze_generic_file(
        src_outer_edited, src_outer_edited.encode("utf-8"), "wf.ts", ".ts"
    )
    outer1 = [b for b in bnds if b["ids"] == ["OUTER-01"]][0]
    outer2 = [b for b in bnds2 if b["ids"] == ["OUTER-01"]][0]
    inner2 = [b for b in bnds2 if b["ids"] == ["INNER-01", "INNER-02"]][0]
    assert outer1["shape_hash"] != outer2["shape_hash"]
    assert inner_bnd[0]["shape_hash"] == inner2["shape_hash"]

    # 同一ファイル内の複数範囲のうち先頭範囲を削除した際、後続の無変更別ID範囲は moved として正しく分離照合される
    (tmp_path / "docs").mkdir()
    (tmp_path / "src").mkdir()
    (tmp_path / "docs" / "srs.md").write_text(
        "## REQ-A-01: A\n## REQ-B-01: B\n", encoding="utf-8"
    )
    (tmp_path / "src" / "two.ts").write_text(
        "// @seihon-start: REQ-A-01\n"
        "export const A = 1;\n"
        "// @seihon-end: REQ-A-01\n\n"
        "// @seihon-start: REQ-B-01\n"
        "export const B = 2;\n"
        "// @seihon-end: REQ-B-01\n",
        encoding="utf-8",
    )
    _, rc_b = ti.run_trace_build(tmp_path)
    assert rc_b == 0

    (tmp_path / "src" / "two.ts").write_text(
        "// @seihon-start: REQ-B-01\n"
        "export const B = 2;\n"
        "// @seihon-end: REQ-B-01\n",
        encoding="utf-8",
    )
    res_d, rc_d = ti.run_trace_diff(tmp_path, include_cosmetic=True)
    assert rc_d == 1
    assert res_d["impacted_ids"] == ["REQ-A-01"]
    by_type = {(c["change_type"], tuple(c["ids"])) for c in res_d["changes"]}
    assert ("deleted", ("REQ-A-01",)) in by_type
    assert ("moved", ("REQ-B-01",)) in by_type


# ---------------------------------------------------------------------------
# 4. Layer 2: 非Python Fail-Closed 異常系（6診断すべて error・基準保持・全体フォールバック禁止）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("bad_ts", "expected_code"),
    [
        (
            "// @seihon: REQ-V2-02\nexport function f() { return 1; }\n",
            "unsupported_anchor_scope",
        ),
        (
            "// @seihon-start: REQ-V2-02\nexport function f() { return 1; }\n",
            "unclosed_range_marker",
        ),
        (
            "export function f() { return 1; }\n// @seihon-end: REQ-V2-02\n",
            "unmatched_end_marker",
        ),
        (
            "// @seihon-start: REQ-V2-01\nconst a = 1;\n"
            "// @seihon-start: REQ-V2-02\nconst b = 2;\n"
            "// @seihon-end: REQ-V2-01\nconst c = 3;\n"
            "// @seihon-end: REQ-V2-02\n",
            "crossing_range_marker",
        ),
        (
            "// @seihon-start: REQ-V2-02\nconst a = 1;\n"
            "// @seihon-start: REQ-V2-02\nconst b = 2;\n"
            "// @seihon-end: REQ-V2-02\n"
            "// @seihon-end: REQ-V2-02\n",
            "nested_duplicate_range_marker",
        ),
        (
            "// @seihon-start: REQ-V2-02\nconst a = 1;\n"
            "// @seihon-start: REQ-V2-02\nconst b = 2;\n"
            "// @seihon-end: REQ-V2-02\n",
            "nested_duplicate_range_marker",
        ),
        (
            "// @seihon-start: REQ-V2-02\n   \n\t\n// @seihon-end: REQ-V2-02\n",
            "empty_range_marker",
        ),
        (
            "// @seihon-start: REQ-V2-02\n// @seihon-end: REQ-V2-02\n",
            "empty_range_marker",
        ),
    ],
)
def test_non_python_fail_closed_diagnostics_prevent_fallback_and_preserve_baseline(
    tmp_path, bad_ts: str, expected_code: str
):
    _setup_minimal_project(tmp_path)
    _, rc_init = ti.run_trace_build(tmp_path)
    assert rc_init == 0
    index_path = tmp_path / ti.INDEX_REL_PATH
    before_bytes = index_path.read_bytes()

    (tmp_path / "src" / "stock.ts").write_text(bad_ts, encoding="utf-8")

    # 1. 単体解析: 期待する error 診断が出て、ファイル全体 `<file>` へのフォールバックが一切無いこと
    bnds, diags, is_unp = ti.analyze_generic_file(
        bad_ts, bad_ts.encode("utf-8"), "src/stock.ts", ".ts"
    )
    assert not is_unp
    matching_diags = [d for d in diags if d["code"] == expected_code and d["severity"] == "error"]
    assert len(matching_diags) >= 1
    if expected_code == "unsupported_anchor_scope":
        assert "@seihon-start: <ID>" in matching_diags[0]["message"]
        assert "@seihon-end: <ID>" in matching_diags[0]["message"]
        assert "@seihon-file: <ID>" in matching_diags[0]["message"]
    assert bnds == []

    # 2. trace diff --update-baseline: status=error, exit 1, baseline_updated=False, 基準無傷
    res_diff, rc_diff = ti.run_trace_diff(tmp_path, update_baseline=True)
    assert rc_diff == 1
    assert res_diff["status"] == "error"
    assert res_diff["baseline_updated"] is False
    assert any(d["code"] == expected_code for d in res_diff["diagnostics"])
    assert index_path.read_bytes() == before_bytes

    # 3. trace build: status=failed, exit 1, baseline_updated=False, 基準無傷
    res_build, rc_build = ti.run_trace_build(tmp_path)
    assert rc_build == 1
    assert res_build["status"] == "failed"
    assert res_build["baseline_updated"] is False
    assert index_path.read_bytes() == before_bytes


def test_valid_sibling_range_preserved_when_later_range_is_unclosed():
    """同一ファイル内の別位置にある正常範囲は保持しつつ、未閉範囲のみ Fail-Closed 拒否する。"""
    ts_src = (
        "// @seihon-start: REQ-OK-01\n"
        "export const OK = 1;\n"
        "// @seihon-end: REQ-OK-01\n\n"
        "// @seihon-start: REQ-BAD-02\n"
        "export const BAD = 2;\n"
    )
    bnds, diags, is_unp = ti.analyze_generic_file(
        ts_src, ts_src.encode("utf-8"), "mix.ts", ".ts"
    )
    assert not is_unp
    assert [b["ids"] for b in bnds] == [["REQ-OK-01"]]
    assert [d["code"] for d in diags] == ["unclosed_range_marker"]
    assert diags[0]["ids"] == ["REQ-BAD-02"]


# ---------------------------------------------------------------------------
# 5. Pass 6 指摘4件の完全検証（Shell M-21 / YAML M-22 / YAML M-25 / CLI M-26）
# ---------------------------------------------------------------------------


def test_pass6_m21_shell_multiline_arithmetic_shift_does_not_swallow_anchors():
    """Layer 2B（Shell）: 複数行算術式やヒアドキュメントの後続でも専用行マーカーで範囲抽出し生テキスト変更を検知する。"""
    sh_src = (
        "#!/usr/bin/env bash\n"
        "x=$((1\n"
        "  << 2))\n"
        "(( y = (1 + 2)\n"
        "  << (3 - 1) ))\n"
        'cat <<< "hello"\n'
        "cat <<'END-TEXT'\n"
        "body line\n"
        "END-TEXT\n"
        "# @seihon-start: REQ-SH-01\n"
        'run_task() { echo "$x $y"; }\n'
        "# @seihon-end: REQ-SH-01\n"
    )
    bnds, diags, is_unp = ti.analyze_generic_file(
        sh_src, sh_src.encode("utf-8"), "run.sh", ".sh"
    )
    assert not is_unp
    assert diags == []
    assert len(bnds) == 1
    assert bnds[0]["ids"] == ["REQ-SH-01"]
    assert bnds[0]["parse_mode"] == "range_raw"


def test_pass6_yaml_layer2b_dedicated_comment_and_inline_ignore():
    """YAML は Layer 2B（専用コメント行マーカー＋LF正規化生テキストハッシュ）で扱う。"""
    yaml_src = (
        "title: rock, 'n roll # @seihon-file: FAKE-INLINE-01\n"
        "# @seihon-start: REQ-YAML-01\n"
        "timeout_sec: 30\n"
        "# @seihon-end: REQ-YAML-01\n"
    )
    b_res, d_res, u_res = ti.analyze_generic_file(
        yaml_src, yaml_src.encode("utf-8"), "cfg.yaml", ".yaml"
    )
    assert not u_res
    assert d_res == []
    assert len(b_res) == 1
    assert b_res[0]["ids"] == ["REQ-YAML-01"]
    assert b_res[0]["parse_mode"] == "range_raw"

    # インライン混在コメントは専用行でないため無視され、専用行アンカーのみ抽出される
    yml_src = (
        'text: &msg "hello # @seihon-file: FAKE-INLINE-02"\n'
        "# @seihon-file: REQ-YAML-02\n"
        "enabled: true\n"
    )
    b2, d2, u2 = ti.analyze_generic_file(
        yml_src, yml_src.encode("utf-8"), "msg.yml", ".yml"
    )
    assert not u2
    assert d2 == []
    assert len(b2) == 1
    assert b2[0]["ids"] == ["REQ-YAML-02"]
    assert b2[0]["parse_mode"] == "generic_raw_range"


def test_pass6_m26_streaming_single_json_commit_success_and_oserror_rollback(
    tmp_path, monkeypatch, capsys
):
    """M-26: ストリーミング単一JSON出力で commit 成功／OSError 失敗の両方とも単一妥当JSONかつ実態一致になる。"""
    _setup_minimal_project(tmp_path)
    _, rc_b = ti.run_trace_build(tmp_path)
    assert rc_b == 0
    index_path = tmp_path / ti.INDEX_REL_PATH
    before_bytes = index_path.read_bytes()

    (tmp_path / "src" / "order.py").write_text(
        "# @seihon: REQ-V2-01\n"
        "def create_order(amount: int) -> int:\n"
        "    return amount + 55\n",
        encoding="utf-8",
    )

    # 1. commit() が OSError で失敗した場合:
    # stdout は1つの妥当なJSONとしてパースでき、baseline_updated=False, status="error", exit 2 かつ基準無傷
    events: list[str] = []
    orig_stage = ti.stage_baseline_index
    orig_write = seihon_cli._write_and_flush_stdout

    def _stage_with_failing_commit(root: Path, cand: dict):
        events.append("stage")
        handle = orig_stage(root, cand)

        def _boom_commit() -> None:
            events.append("commit_attempt")
            raise OSError("simulated replace permission error")

        handle.commit = _boom_commit  # type: ignore[method-assign]
        return handle

    def _record_write(chunk: str) -> None:
        events.append("stdout_chunk")
        orig_write(chunk)

    monkeypatch.setattr(ti, "stage_baseline_index", _stage_with_failing_commit)
    monkeypatch.setattr(seihon_cli, "_write_and_flush_stdout", _record_write)

    rc_fail = seihon_cli.main(["trace", "diff", str(tmp_path), "--update-baseline", "--json"])
    cap_fail = capsys.readouterr()

    assert rc_fail == 2
    assert events == ["stage", "stdout_chunk", "commit_attempt", "stdout_chunk"]
    payload_fail = _loads_strict_json(cap_fail.out)
    assert payload_fail["baseline_updated"] is False
    assert payload_fail["status"] == "error"
    assert "simulated replace permission error" in payload_fail["error"]
    assert payload_fail["impacted_ids"] == ["REQ-V2-01"]
    assert index_path.read_bytes() == before_bytes
    # 一時ファイル（.seihon-tmp-*）が確実に掃除されていること
    leftover_tmps = list((tmp_path / ".seihon").glob(".seihon-tmp-*"))
    assert leftover_tmps == []

    # 2. stage_baseline_index 自体が失敗した場合も単一エラーJSON・exit 2・基準無傷
    def _fail_stage(root: Path, cand: dict):
        raise OSError("disk full during stage")

    monkeypatch.setattr(ti, "stage_baseline_index", _fail_stage)
    rc_stage_fail = seihon_cli.main(
        ["trace", "diff", str(tmp_path), "--update-baseline", "--json"]
    )
    cap_stage_fail = capsys.readouterr()
    assert rc_stage_fail == 2
    payload_stage_fail = _loads_strict_json(cap_stage_fail.out)
    assert payload_stage_fail["baseline_updated"] is False
    assert payload_stage_fail["status"] == "error"
    assert index_path.read_bytes() == before_bytes

    # 3. 正常 commit 時は順序 stage -> stdout前半 -> replace -> stdout後半 で baseline_updated=True
    events.clear()

    def _stage_ok(root: Path, cand: dict):
        events.append("stage")
        handle = orig_stage(root, cand)
        orig_commit = handle.commit

        def _ok_commit() -> None:
            events.append("replace")
            orig_commit()

        handle.commit = _ok_commit  # type: ignore[method-assign]
        return handle

    monkeypatch.setattr(ti, "stage_baseline_index", _stage_ok)
    rc_ok = seihon_cli.main(["trace", "diff", str(tmp_path), "--update-baseline", "--json"])
    cap_ok = capsys.readouterr()

    assert rc_ok == 1
    assert events == ["stage", "stdout_chunk", "replace", "stdout_chunk"]
    payload_ok = _loads_strict_json(cap_ok.out)
    assert payload_ok["baseline_updated"] is True
    assert payload_ok["status"] == "impacted"
    assert payload_ok["impacted_ids"] == ["REQ-V2-01"]
    assert index_path.read_bytes() != before_bytes


# ---------------------------------------------------------------------------
# 6. 決定表・バージョン互換性・決定論ソート・パイプ/エンコード保護・FSセキュリティ
# ---------------------------------------------------------------------------


def test_trace_diff_decision_table_cosmetic_moved_move_with_edit_and_link_changed(tmp_path):
    _setup_minimal_project(tmp_path)
    # Layer 2A (Go) の範囲内コメント変更 cosmetic_only も併せて検証する
    (tmp_path / "src" / "ledger.go").write_text(
        "// @seihon-start: REQ-V2-02\n"
        "func Reserve(qty int) int {\n"
        "  return qty\n"
        "}\n"
        "// @seihon-end: REQ-V2-02\n",
        encoding="utf-8",
    )
    _, code_b = ti.run_trace_build(tmp_path)
    assert code_b == 0

    # 1. Python docstring・コメント変更と Go (Layer 2A) 範囲内コメント追加 -> cosmetic_only (exit 0)
    (tmp_path / "src" / "order.py").write_text(
        "# @seihon: REQ-V2-01\n"
        "def create_order(amount: int) -> int:\n"
        '    """新しいドキュメントコメント。"""\n'
        "    # メモ追加\n"
        "    return amount + 1\n",
        encoding="utf-8",
    )
    (tmp_path / "src" / "ledger.go").write_text(
        "// @seihon-start: REQ-V2-02\n"
        "// Go範囲内コメント追加\n"
        "func Reserve(qty int) int {\n"
        "  return   qty\n"
        "}\n"
        "// @seihon-end: REQ-V2-02\n",
        encoding="utf-8",
    )
    res_cos, code_cos = ti.run_trace_diff(tmp_path)
    assert code_cos == 0
    assert res_cos["impacted_ids"] == []
    assert res_cos["changes"] == []

    res_cos_inc, code_cos_inc = ti.run_trace_diff(tmp_path, include_cosmetic=True)
    assert code_cos_inc == 0
    assert {c["path"] for c in res_cos_inc["changes"] if c["change_type"] == "cosmetic_only"} == {
        "src/order.py",
        "src/ledger.go",
    }

    # 2. TS ファイル移動（外形ハッシュ不変） -> moved (exit 0)
    (tmp_path / "src" / "stock_moved.ts").write_text(
        (tmp_path / "src" / "stock.ts").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (tmp_path / "src" / "stock.ts").unlink()
    res_mov, code_mov = ti.run_trace_diff(tmp_path, include_cosmetic=True)
    assert code_mov == 0
    assert any(
        c["change_type"] == "moved" and c["path"] == "src/stock_moved.ts"
        for c in res_mov["changes"]
    )

    # 3. TS ファイル移動 + コード変更 -> content_changed (exit 1, previous_path 保持)
    (tmp_path / "src" / "stock_moved.ts").write_text(
        "// @seihon-start: REQ-V2-02, NFR-SEC-01\n"
        "export function reserveStock(qty: number): number {\n"
        "  return qty - 1;\n"
        "}\n"
        "// @seihon-end: REQ-V2-02, NFR-SEC-01\n",
        encoding="utf-8",
    )
    res_mv_ed, code_mv_ed = ti.run_trace_diff(tmp_path, update_baseline=True)
    assert code_mv_ed == 1
    assert res_mv_ed["baseline_updated"] is True
    assert any(
        c["change_type"] == "content_changed"
        and c["path"] == "src/stock_moved.ts"
        and c["previous_path"] == "src/stock.ts"
        for c in res_mv_ed["changes"]
    )

    # 4. 外形ハッシュ不変で ID 集合のみ変化 -> link_changed + binding_drop_alert
    (tmp_path / "src" / "stock_moved.ts").write_text(
        "// @seihon-start: REQ-V2-02\n"
        "export function reserveStock(qty: number): number {\n"
        "  return qty - 1;\n"
        "}\n"
        "// @seihon-end: REQ-V2-02\n",
        encoding="utf-8",
    )
    res_lnk, code_lnk = ti.run_trace_diff(tmp_path)
    assert code_lnk == 1
    assert any(c["change_type"] == "link_changed" for c in res_lnk["changes"])
    assert any(
        d["code"] == "binding_drop_alert" and d["id"] == "NFR-SEC-01"
        for d in res_lnk["diagnostics"]
    )


def test_version_incompatibility_unparseable_and_deterministic_sort(tmp_path):
    _setup_minimal_project(tmp_path)

    # 基準不在 -> baseline_missing (exit 2)
    res_miss, code_miss = ti.run_trace_diff(tmp_path)
    assert code_miss == 2 and res_miss["status"] == "baseline_missing"

    _, code_b = ti.run_trace_build(tmp_path)
    assert code_b == 0
    idx_path = tmp_path / ti.INDEX_REL_PATH
    base_data = json.loads(idx_path.read_text(encoding="utf-8"))
    assert base_data["parser_versions"]["generic_range"] == "2"

    # 旧パーサバージョンや破損レコードは baseline_incompatible (exit 2)
    old_ver_data = dict(base_data)
    old_ver_data["parser_versions"] = {"python": "stdlib-ast-1", "brace": "two-pass-mask-1"}
    idx_path.write_text(json.dumps(old_ver_data), encoding="utf-8")
    res_inc, code_inc = ti.run_trace_diff(tmp_path, update_baseline=True)
    assert code_inc == 2 and res_inc["status"] == "baseline_incompatible"

    corrupt_data = dict(base_data)
    corrupt_data["bindings"] = [{"scope": []}]
    idx_path.write_text(json.dumps(corrupt_data), encoding="utf-8")
    proc_cor = _run_cli("trace", "diff", str(tmp_path), "--json")
    assert proc_cor.returncode == 2
    assert _loads_strict_json(proc_cor.stdout)["status"] == "baseline_incompatible"

    # 正常基準を再構築し、Layer 2A (.java) 未閉文字列で unparseable フォールバックを検証
    (tmp_path / "src" / "Stock.java").write_text(
        "// @seihon-file: REQ-V2-02\nclass Stock { String s = \"ok\"; }\n",
        encoding="utf-8",
    )
    _, code_b2 = ti.run_trace_build(tmp_path)
    assert code_b2 == 0
    good_bytes = idx_path.read_bytes()

    (tmp_path / "src" / "Stock.java").write_text(
        "// @seihon-file: REQ-V2-02\nclass Stock { String s = \"unterminated; }\n",
        encoding="utf-8",
    )
    res_unp, code_unp = ti.run_trace_diff(tmp_path, update_baseline=True)
    assert code_unp == 1
    assert res_unp["baseline_updated"] is False
    assert "REQ-V2-02" in res_unp["impacted_ids"]
    assert any(c["change_type"] == "unparseable" for c in res_unp["changes"])
    assert idx_path.read_bytes() == good_bytes

    res_b_block, rc_b_block = ti.run_trace_build(tmp_path)
    assert rc_b_block == 1 and res_b_block["baseline_updated"] is False
    res_b_allow, rc_b_allow = ti.run_trace_build(tmp_path, allow_unparseable=True)
    assert rc_b_allow == 0 and res_b_allow["baseline_updated"] is True

    # Layer 2A 同一行複数コメントアンカーの決定論列順ソート検証（Sphinx-CodeLinks #2150 教訓）
    same_row_java = (
        "/* @seihon-start: REQ-B-02 */ /* @seihon-start: REQ-A-01 */\n"
        "int X = 1;\n"
        "/* @seihon-end: REQ-A-01 */ /* @seihon-end: REQ-B-02 */\n"
    )
    b_row, d_row, u_row = ti.analyze_generic_file(
        same_row_java, same_row_java.encode("utf-8"), "Row.java", ".java"
    )
    assert not u_row and d_row == []
    assert [b["ids"] for b in b_row] == [["REQ-A-01"], ["REQ-B-02"]]


def test_external_links_git_hunk_pipe_ascii_and_fs_security_guards(tmp_path):
    proj = tmp_path / "proj"
    outside = tmp_path / "outside"
    proj.mkdir()
    outside.mkdir()
    _setup_minimal_project(proj)

    # Git 初期化 + external-links.json
    (proj / "config").mkdir()
    (proj / "config" / "limits.json").write_text('{"max": 10}\n', encoding="utf-8")
    (proj / ".seihon").mkdir()
    (proj / ".seihon" / "external-links.json").write_text(
        json.dumps({"schema_version": 1, "links": [{"id": "NFR-SEC-01", "path": "config/limits.json"}]}),
        encoding="utf-8",
    )
    subprocess.run(["git", "init", "-q"], cwd=proj, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=proj, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=proj, check=True)
    subprocess.run(["git", "add", "."], cwd=proj, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=proj, check=True)

    _, code_b = ti.run_trace_build(proj)
    assert code_b == 0
    index_path = proj / ti.INDEX_REL_PATH
    before_bytes = index_path.read_bytes()

    # Git hunk 交差検出
    (proj / "src" / "stock.ts").write_text(
        "// @seihon-start: REQ-V2-02, NFR-SEC-01\n"
        "export function reserveStock(qty: number): number {\n"
        "  return qty + 5;\n"
        "}\n"
        "// @seihon-end: REQ-V2-02, NFR-SEC-01\n",
        encoding="utf-8",
    )
    res_git, rc_git = ti.run_trace_diff(proj)
    assert rc_git == 1
    assert any(
        c["path"] == "src/stock.ts" and c["git_hunk_overlap"] is True for c in res_git["changes"]
    )

    # ASCII 標準出力失敗時および実OS閉鎖パイプ時の基準保護（exit 2）
    ascii_env = {**os.environ, "PYTHONIOENCODING": "ascii", "LC_ALL": "C", "LANG": "C"}
    proc_ascii = subprocess.run(
        [sys.executable, str(CLI_SCRIPT), "trace", "diff", str(proj), "--update-baseline", "--json"],
        env=ascii_env,
        capture_output=True,
        text=True,
    )
    assert proc_ascii.returncode == 2
    assert index_path.read_bytes() == before_bytes

    r_fd, w_fd = os.pipe()
    os.close(r_fd)
    try:
        proc_pipe = subprocess.Popen(
            [sys.executable, str(CLI_SCRIPT), "trace", "diff", str(proj), "--update-baseline", "--json"],
            stdout=w_fd,
            stderr=subprocess.PIPE,
        )
    finally:
        os.close(w_fd)
    proc_pipe.communicate(timeout=10)
    assert proc_pipe.returncode == 2
    assert index_path.read_bytes() == before_bytes

    # external-links.json のバイトハッシュ変更は保守的 unparseable として基準更新を拒否する
    (proj / "src" / "stock.ts").write_text(
        "// @seihon-start: REQ-V2-02, NFR-SEC-01\n"
        "export function reserveStock(qty: number): number {\n"
        "  return qty;\n"
        "}\n"
        "// @seihon-end: REQ-V2-02, NFR-SEC-01\n",
        encoding="utf-8",
    )
    (proj / "config" / "limits.json").write_text('{"max": 20}\n', encoding="utf-8")
    res_ext, rc_ext = ti.run_trace_diff(proj, update_baseline=True)
    assert rc_ext == 1
    assert res_ext["baseline_updated"] is False
    assert index_path.read_bytes() == before_bytes

    # CLI check パリティ・外部用語集・越境拒否・略記禁止・Bidi拒否・上限サイズ
    glossary = outside / "glossary.md"
    glossary.write_text(
        "# 用語集\n\n## 用語定義\n\n| 正名 | 非推奨の同義語 |\n|---|---|\n| 会員 | ユーザー |\n\n## コンテキスト境界\n単一。\n",
        encoding="utf-8",
    )
    srs = proj / "srs_check.md"
    srs.write_text(
        "# 要件定義書\n\n## 機能要件\n会員が登録できる。\n\n## 非機能要件\n応答1秒以内。\n\n## トレーサビリティ\n\n| 要件 ID | 上位要求 ID |\n|---|---|\n| FR-01 | BIZ-01 |\n",
        encoding="utf-8",
    )
    proc_chk = _run_cli(
        "check", str(srs), "srs", "--root", str(proj), "--glossary", str(glossary), "--json"
    )
    assert proc_chk.returncode == 0
    assert _loads_strict_json(proc_chk.stdout) == check_doc.run_all(
        str(srs.resolve()), "srs", str(glossary.resolve())
    )

    secret = outside / "secret.md"
    secret.write_text("## SEC-01: 外部\n", encoding="utf-8")
    assert _run_cli("check", str(proj / ".." / "outside" / "secret.md"), "srs", "--root", str(proj)).returncode == 2

    esc = proj / "docs" / "escape.md"
    os.symlink(secret, esc)
    assert _run_cli("trace", "build", str(proj), "--json").returncode == 2
    esc.unlink()

    assert _run_cli("trace", "build", str(proj), "--js").returncode == 2
    with pytest.raises(seihon_fs.SeihonPathError):
        seihon_fs.validate_path_chars("docs/evil\u202emd")
    assert seihon_fs.validate_path_chars("docs/team\u200dnotes.md") == "docs/team\u200dnotes.md"

    # old/・.seihon/staging/ への内向き symlink 除外と external-links 拒否
    (proj / "old").mkdir()
    (proj / "old" / "old.md").write_text("## REQ-V2-01: 旧\n", encoding="utf-8")
    os.symlink(proj / "old" / "old.md", proj / "docs" / "link_old.md")
    (proj / ".seihon" / "external-links.json").write_text(
        json.dumps({"links": [{"id": "REQ-V2-01", "path": "old/old.md"}]}),
        encoding="utf-8",
    )
    assert _run_cli("trace", "build", str(proj), "--json").returncode == 2

    with pytest.raises(seihon_fs.SeihonJsonError):
        seihon_fs.atomic_write_json(
            proj / ".seihon" / "too_big.json",
            {"big": "x" * 2048},
            proj,
            max_bytes=512,
        )


def test_audit_regressions_unparseable_yaml_html_sql_build_match_symlink_comment_git(tmp_path, monkeypatch):
    # B-01: 解析不能時でも非Pythonの禁止アンカー・範囲不整合をファイル全体へ昇格させない
    for idx, (marker_line, expected_code) in enumerate(
        [
            ("// @seihon: REQ-A-01\n", "unsupported_anchor_scope"),
            ("// @seihon-start: REQ-A-01\n", "unclosed_range_marker"),
            ("// @seihon-end: REQ-A-01\n", "unmatched_end_marker"),
        ]
    ):
        proj_b1 = tmp_path / f"b01_{idx}"
        (proj_b1 / "docs").mkdir(parents=True)
        (proj_b1 / "src").mkdir(parents=True)
        (proj_b1 / "docs" / "spec.md").write_text("# 仕様\n\n## REQ-A-01: 要件\n本文。\n", encoding="utf-8")
        (proj_b1 / "src" / "x.ts").write_text(marker_line + 'const s="\n', encoding="utf-8")
        res_b1, rc_b1 = ti.run_trace_build(proj_b1, allow_unparseable=True)
        assert rc_b1 == 1
        assert res_b1["baseline_updated"] is False
        assert res_b1["counts"]["bindings"] == 0
        assert any(
            d["code"] == expected_code and d["severity"] == "error"
            for d in res_b1["diagnostics"]
        )

    # B-01 派生: Python SyntaxError 内の未閉 @seihon-start も昇格せず unclosed_range_marker (error)
    py_unclosed = "# @seihon-start: REQ-A-01\ndef broken(:\n"
    pb_u, pd_u, is_unp_py = ti.analyze_python_file(py_unclosed, py_unclosed.encode("utf-8"), "b.py")
    assert is_unp_py is True
    assert pb_u == []
    assert any(d["code"] == "unclosed_range_marker" and d["severity"] == "error" for d in pd_u)

    # B-02: YAML シーケンス内マッピングのブロックスカラー終了後に兄弟キーと範囲を正しく認識する
    proj_b2 = tmp_path / "b02"
    (proj_b2 / "docs").mkdir(parents=True)
    (proj_b2 / "cfg").mkdir(parents=True)
    (proj_b2 / "docs" / "spec.md").write_text("# 仕様\n\n## REQ-A-01: 要件\n本文。\n", encoding="utf-8")
    yaml_file = proj_b2 / "cfg" / "app.yaml"
    yaml_file.write_text(
        "- text: |\n"
        "    hello\n"
        "  # @seihon-start: REQ-A-01\n"
        "  x: 1\n"
        "  # @seihon-end: REQ-A-01\n",
        encoding="utf-8",
    )
    res_y_b, rc_y_b = ti.run_trace_build(proj_b2)
    assert rc_y_b == 0
    assert res_y_b["counts"]["bindings"] == 1
    assert res_y_b["counts"]["unparseable_files"] == 0

    yaml_file.write_text(
        "- text: |\n"
        "    hello\n"
        "  # @seihon-start: REQ-A-01\n"
        "  x: 2\n"
        "  # @seihon-end: REQ-A-01\n",
        encoding="utf-8",
    )
    res_y_d, rc_y_d = ti.run_trace_diff(proj_b2)
    assert rc_y_d == 1
    assert res_y_d["status"] == "impacted"
    assert res_y_d["impacted_ids"] == ["REQ-A-01"]
    assert any(c["change_type"] == "content_changed" for c in res_y_d["changes"])

    # B-02 派生: ネストしたシーケンス内マッピングの専用コメント行範囲マーカー（Layer 2B）
    yaml_nested = (
        "- - text: |2\n"
        "      hello\n"
        "    # @seihon-start: REQ-A-01\n"
        "    y: 1\n"
        "    # @seihon-end: REQ-A-01\n"
    )
    yb_n, yd_n, yu_n = ti.analyze_generic_file(yaml_nested, yaml_nested.encode("utf-8"), "n.yaml", ".yaml")
    assert not yu_n and yd_n == []
    assert len(yb_n) == 1 and yb_n[0]["ids"] == ["REQ-A-01"] and yb_n[0]["parse_mode"] == "range_raw"

    # B-03: HTML <script> / <style> / <textarea> 内の文字列をコメント扱いせず偽アンカーも抽出しない
    proj_b3 = tmp_path / "b03"
    (proj_b3 / "docs").mkdir(parents=True)
    (proj_b3 / "web").mkdir(parents=True)
    (proj_b3 / "docs" / "spec.md").write_text("# 仕様\n\n## REQ-A-01: 要件\n本文。\n", encoding="utf-8")
    html_file = proj_b3 / "web" / "index.html"
    html_file.write_text(
        '<!-- @seihon-file: REQ-A-01 -->\n'
        '<script>const s="<!-- x -->";</script>\n',
        encoding="utf-8",
    )
    assert ti.run_trace_build(proj_b3)[1] == 0
    html_file.write_text(
        '<!-- @seihon-file: REQ-A-01 -->\n'
        '<script>const s="<!-- y -->";</script>\n',
        encoding="utf-8",
    )
    res_h_d, rc_h_d = ti.run_trace_diff(proj_b3)
    assert rc_h_d == 1
    assert res_h_d["impacted_ids"] == ["REQ-A-01"]
    assert any(c["change_type"] == "content_changed" for c in res_h_d["changes"])

    fake_html = (
        '<script>const s="<!-- @seihon-file: FAKE-01 -->";</script>\n'
        '<style>.a{content:"<!-- @seihon-file: FAKE-02 -->";}</style>\n'
        '<textarea><!-- @seihon-file: FAKE-03 --></textarea>\n'
        '<script type="application/json">{"k":"<!-- @seihon-file: FAKE-04 -->"}</script>\n'
    )
    hb_f, hd_f, hu_f = ti.analyze_generic_file(fake_html, fake_html.encode("utf-8"), "f.html", ".html")
    assert not hu_f and hd_f == [] and hb_f == []

    # M-01: SQL PostgreSQL E'...' / e'...' エスケープ文字列内の変更を正しく検知する
    proj_m1 = tmp_path / "m01"
    (proj_m1 / "docs").mkdir(parents=True)
    (proj_m1 / "sql").mkdir(parents=True)
    (proj_m1 / "docs" / "spec.md").write_text("# 仕様\n\n## REQ-A-01: 要件\n本文。\n", encoding="utf-8")
    sql_file = proj_m1 / "sql" / "q.sql"
    sql_file.write_text("-- @seihon-file: REQ-A-01\nSELECT E'it\\'s -- x';\n", encoding="utf-8")
    assert ti.run_trace_build(proj_m1)[1] == 0
    sql_file.write_text("-- @seihon-file: REQ-A-01\nSELECT E'it\\'s -- y';\n", encoding="utf-8")
    res_s_d, rc_s_d = ti.run_trace_diff(proj_m1)
    assert rc_s_d == 1
    assert res_s_d["impacted_ids"] == ["REQ-A-01"]
    assert any(c["change_type"] == "content_changed" for c in res_s_d["changes"])

    # M-02: trace build --json の ASCII stdout / 閉鎖パイプで既存基準が破壊されず単一JSON・exit 2を保つ
    proj_m2 = tmp_path / "m02"
    (proj_m2 / "docs").mkdir(parents=True)
    (proj_m2 / "src").mkdir(parents=True)
    (proj_m2 / "docs" / "spec.md").write_text(
        "# 仕様\n\n## REQ-A-01: 要件\n本文。\n\n## REQ-UNLINKED-01: 未紐付\n本文。\n",
        encoding="utf-8",
    )
    (proj_m2 / "src" / "a.ts").write_text(
        "// @seihon-file: REQ-A-01\nexport const V = 1;\n",
        encoding="utf-8",
    )
    assert ti.run_trace_build(proj_m2)[1] == 0
    idx_m2 = proj_m2 / ti.INDEX_REL_PATH
    before_m2 = idx_m2.read_bytes()

    (proj_m2 / "src" / "a.ts").write_text(
        "// @seihon-file: REQ-A-01\nexport const V = 2;\n",
        encoding="utf-8",
    )
    ascii_env = {**os.environ, "PYTHONIOENCODING": "ascii", "LC_ALL": "C", "LANG": "C"}
    proc_b_ascii = subprocess.run(
        [sys.executable, str(CLI_SCRIPT), "trace", "build", str(proj_m2), "--json"],
        env=ascii_env,
        capture_output=True,
        text=True,
    )
    assert proc_b_ascii.returncode == 2
    assert idx_m2.read_bytes() == before_m2
    parsed_b_ascii = _loads_strict_json(proc_b_ascii.stdout)
    assert parsed_b_ascii["status"] == "error" and parsed_b_ascii["baseline_updated"] is False

    # trace diff --update-baseline --json も ASCII stdout で単一エラーJSON＋基準保持
    proc_d_ascii = subprocess.run(
        [sys.executable, str(CLI_SCRIPT), "trace", "diff", str(proj_m2), "--update-baseline", "--json"],
        env=ascii_env,
        capture_output=True,
        text=True,
    )
    assert proc_d_ascii.returncode == 2
    assert idx_m2.read_bytes() == before_m2
    parsed_d_ascii = _loads_strict_json(proc_d_ascii.stdout)
    assert parsed_d_ascii["status"] == "error" and parsed_d_ascii["baseline_updated"] is False

    # 閉鎖OSパイプでも trace build は exit 2（120 でない）かつ基準保持
    r_fd, w_fd = os.pipe()
    os.close(r_fd)
    try:
        proc_b_pipe = subprocess.Popen(
            [sys.executable, str(CLI_SCRIPT), "trace", "build", str(proj_m2), "--json"],
            stdout=w_fd,
            stderr=subprocess.PIPE,
        )
    finally:
        os.close(w_fd)
    proc_b_pipe.communicate(timeout=10)
    assert proc_b_pipe.returncode == 2
    assert idx_m2.read_bytes() == before_m2

    # M-03: 匿名範囲の ID 交換は content_changed ではなく link_changed に分類される
    proj_m3 = tmp_path / "m03"
    (proj_m3 / "docs").mkdir(parents=True)
    (proj_m3 / "src").mkdir(parents=True)
    (proj_m3 / "docs" / "spec.md").write_text(
        "# 仕様\n\n## REQ-A-01: A\n\n## REQ-B-01: B\n",
        encoding="utf-8",
    )
    swap_file = proj_m3 / "src" / "swap.ts"
    swap_file.write_text(
        "// @seihon-start: REQ-A-01\nfoo();\n// @seihon-end: REQ-A-01\n"
        "// @seihon-start: REQ-B-01\nbar();\n// @seihon-end: REQ-B-01\n",
        encoding="utf-8",
    )
    assert ti.run_trace_build(proj_m3)[1] == 0
    swap_file.write_text(
        "// @seihon-start: REQ-B-01\nfoo();\n// @seihon-end: REQ-B-01\n"
        "// @seihon-start: REQ-A-01\nbar();\n// @seihon-end: REQ-A-01\n",
        encoding="utf-8",
    )
    res_m3, rc_m3 = ti.run_trace_diff(proj_m3)
    assert rc_m3 == 1
    assert res_m3["impacted_ids"] == ["REQ-A-01", "REQ-B-01"]
    assert len(res_m3["changes"]) == 2
    assert all(c["change_type"] == "link_changed" for c in res_m3["changes"])

    # M-04: 外向きの壊れた external-links.json / trace-index.json symlink を exit 2 で拒否する
    proj_m4 = tmp_path / "m04"
    (proj_m4 / "docs").mkdir(parents=True)
    (proj_m4 / ".seihon").mkdir(parents=True)
    (proj_m4 / "docs" / "spec.md").write_text("# 仕様\n\n## REQ-A-01: 要件\n本文。\n", encoding="utf-8")
    broken_outside = tmp_path / "nonexistent_outside.json"
    os.symlink(broken_outside, proj_m4 / ".seihon" / "external-links.json")
    proc_m4 = _run_cli("trace", "build", str(proj_m4), "--json")
    assert proc_m4.returncode == 2
    assert not (proj_m4 / ti.INDEX_REL_PATH).exists()
    (proj_m4 / ".seihon" / "external-links.json").unlink()

    os.symlink(broken_outside, proj_m4 / ti.INDEX_REL_PATH)
    proc_m4_idx = _run_cli("trace", "diff", str(proj_m4), "--json")
    assert proc_m4_idx.returncode == 2

    # m-01: 非プリプロセッサ言語（Java）では演算子周辺のインラインコメント追加で不要空白を生まず、C/C++では空白付きコメント追加を cosmetic 維持しつつ単語・演算子癒合を防ぐ
    proj_mi1 = tmp_path / "mi01"
    (proj_mi1 / "docs").mkdir(parents=True)
    (proj_mi1 / "src").mkdir(parents=True)
    (proj_mi1 / "docs" / "spec.md").write_text("# 仕様\n\n## REQ-A-01: 要件\n本文。\n", encoding="utf-8")
    jm_file = proj_mi1 / "src" / "Expr.java"
    jm_file.write_text("// @seihon-file: REQ-A-01\nint x=1+2;\n", encoding="utf-8")
    assert ti.run_trace_build(proj_mi1)[1] == 0
    jm_file.write_text("// @seihon-file: REQ-A-01\nint x=1+/*comment*/2;\n", encoding="utf-8")
    res_mi1, rc_mi1 = ti.run_trace_diff(proj_mi1, include_cosmetic=True)
    assert rc_mi1 == 0
    assert res_mi1["impacted_ids"] == []
    assert any(c["change_type"] == "cosmetic_only" for c in res_mi1["changes"])

    # Layer 2A 単語癒合（return/*c*/1 != return1）と演算子癒合（a+/*c*/+b != a++b）の安全確認（Java）
    b_r1, _, _ = ti.analyze_generic_file("// @seihon-file: A-1\nreturn/*c*/1;\n", b"", "R.java", ".java")
    b_r2, _, _ = ti.analyze_generic_file("// @seihon-file: A-1\nreturn1;\n", b"", "R.java", ".java")
    b_r3, _, _ = ti.analyze_generic_file("// @seihon-file: A-1\nreturn 1;\n", b"", "R.java", ".java")
    assert b_r1[0]["shape_hash"] == b_r3[0]["shape_hash"]
    assert b_r1[0]["shape_hash"] != b_r2[0]["shape_hash"]
    b_o1, _, _ = ti.analyze_generic_file("// @seihon-file: A-1\na+/*c*/+b;\n", b"", "O.java", ".java")
    b_o2, _, _ = ti.analyze_generic_file("// @seihon-file: A-1\na++b;\n", b"", "O.java", ".java")
    assert b_o1[0]["shape_hash"] != b_o2[0]["shape_hash"]

    # m-02: Git の C 形式引用パス（8進エスケープ）をハンク解析できる
    class _DummyProc:
        returncode = 0
        stdout = '+++ "b/\\346\\227\\245.ts"\n@@ -1 +1 @@\n+x\n'

    monkeypatch.setattr(ti.subprocess, "run", lambda *a, **kw: _DummyProc())
    hunks = ti._get_git_diff_hunks(tmp_path, None)
    assert hunks == {"日.ts": [(1, 1)]}


def test_audit_pass2_regressions_post_error_anchors_php_heredoc_sql_nested_and_c_literals(tmp_path):
    # B-01 残存: 字句エラーより後続にある禁止アンカー・未閉範囲・孤立終了を --allow-unparseable でも拒否する
    for idx, (marker_line, expected_code) in enumerate(
        [
            ("// @seihon: REQ-A-01\n", "unsupported_anchor_scope"),
            ("// @seihon-start: REQ-A-01\n", "unclosed_range_marker"),
            ("// @seihon-end: REQ-A-01\n", "unmatched_end_marker"),
        ]
    ):
        proj = tmp_path / f"post_err_{idx}"
        (proj / "docs").mkdir(parents=True)
        (proj / "src").mkdir(parents=True)
        (proj / "docs" / "spec.md").write_text("# 仕様\n\n## REQ-A-01: 要件\n本文。\n", encoding="utf-8")
        (proj / "src" / "x.go").write_text(
            's := "\nok := 1\n' + marker_line + "foo()\n",
            encoding="utf-8",
        )
        res, rc = ti.run_trace_build(proj, allow_unparseable=True)
        assert rc == 1
        assert res["baseline_updated"] is False
        assert res["counts"]["bindings"] == 0
        assert any(
            d["code"] == expected_code and d["severity"] == "error"
            for d in res["diagnostics"]
        )

    # B-01 派生: Layer 2A (Go) 未閉生文字列後の偽 @seihon-file はバインディングへ昇格させない
    fake_post_raw = "s := `unterminated\n// @seihon-file: FAKE-01\n"
    fb, fd, fu = ti.analyze_generic_file(fake_post_raw, fake_post_raw.encode("utf-8"), "t.go", ".go")
    assert fu is True and fb == []

    # B-01 派生: Python TokenError より後続の未閉 @seihon-start も error 検出する
    py_post_err = 's = "\n# @seihon-start: REQ-A-01\nx = 1\n'
    pb, pd, pu = ti.analyze_python_file(py_post_err, py_post_err.encode("utf-8"), "p.py")
    assert pu is True and pb == []
    assert any(d["code"] == "unclosed_range_marker" and d["severity"] == "error" for d in pd)

    # Layer 2B (PHP): heredoc 内の変更検知・HTML 混在部 URL 変更検知（B-08）
    proj_php = tmp_path / "php_hd"
    (proj_php / "docs").mkdir(parents=True)
    (proj_php / "src").mkdir(parents=True)
    (proj_php / "docs" / "spec.md").write_text("# 仕様\n\n## REQ-A-01: 要件\n本文。\n", encoding="utf-8")
    php_file = proj_php / "src" / "mail.php"
    php_file.write_text(
        "<?php\n// @seihon-file: REQ-A-01\n$s = <<<TXT\n// x\nTXT;\n?>\n<a href=https://example.org/one>Link</a>\n",
        encoding="utf-8",
    )
    res_pb, rc_pb = ti.run_trace_build(proj_php)
    assert rc_pb == 0 and res_pb["counts"]["bindings"] == 1 and res_pb["counts"]["unparseable_files"] == 0

    php_file.write_text(
        "<?php\n// @seihon-file: REQ-A-01\n$s = <<<TXT\n// x\nTXT;\n?>\n<a href=https://example.org/two>Link</a>\n",
        encoding="utf-8",
    )
    res_pd, rc_pd = ti.run_trace_diff(proj_php)
    assert rc_pd == 1
    assert res_pd["impacted_ids"] == ["REQ-A-01"]
    assert any(c["change_type"] == "content_changed" for c in res_pd["changes"])

    # SQL (Layer 2B 移管後): 方言差のあるブロックコメント・MySQL実行コメントも安全側で content_changed 検知する
    proj_sql = tmp_path / "sql_layer2b"
    (proj_sql / "docs").mkdir(parents=True)
    (proj_sql / "sql").mkdir(parents=True)
    (proj_sql / "docs" / "spec.md").write_text("# 仕様\n\n## REQ-A-01: 要件\n本文。\n", encoding="utf-8")
    sql_f = proj_sql / "sql" / "q.sql"
    sql_f.write_text("-- @seihon-file: REQ-A-01\nSELECT 1; /*!50000 SELECT 2 */\n", encoding="utf-8")
    res_sb_ok, rc_sb_ok = ti.run_trace_build(proj_sql)
    assert rc_sb_ok == 0 and res_sb_ok["counts"]["unparseable_files"] == 0
    sql_f.write_text("-- @seihon-file: REQ-A-01\nSELECT 1; /*!50000 SELECT 3 */\n", encoding="utf-8")
    res_sd_sql, rc_sd_sql = ti.run_trace_diff(proj_sql)
    assert rc_sd_sql == 1 and res_sd_sql["impacted_ids"] == ["REQ-A-01"]
    assert any(c["change_type"] == "content_changed" for c in res_sd_sql["changes"])

    # 補強: Java テキストブロック・C# 逐語/生文字列・C++ 生文字列の偽アンカー除外と内容変更検知
    java_a = '// @seihon-file: A-1\nString s = """\n// x\n""";\n'
    java_b = '// @seihon-file: A-1\nString s = """\n// y\n""";\n'
    jb_a, _, ju_a = ti.analyze_generic_file(java_a, java_a.encode("utf-8"), "A.java", ".java")
    jb_b, _, ju_b = ti.analyze_generic_file(java_b, java_b.encode("utf-8"), "A.java", ".java")
    assert not ju_a and not ju_b and jb_a[0]["shape_hash"] != jb_b[0]["shape_hash"]

    cs_a = '// @seihon-file: A-1\nvar s = @"C:\\\\ // x";\n'
    cs_b = '// @seihon-file: A-1\nvar s = @"C:\\\\ // y";\n'
    cb_a, _, cu_a = ti.analyze_generic_file(cs_a, cs_a.encode("utf-8"), "A.cs", ".cs")
    cb_b, _, cu_b = ti.analyze_generic_file(cs_b, cs_b.encode("utf-8"), "A.cs", ".cs")
    assert not cu_a and not cu_b and cb_a[0]["shape_hash"] != cb_b[0]["shape_hash"]

    cpp_a = '// @seihon-file: A-1\nconst char* s = R"d(// x)d";\n'
    cpp_b = '// @seihon-file: A-1\nconst char* s = R"d(// y)d";\n'
    pb_a, _, pu_a = ti.analyze_generic_file(cpp_a, cpp_a.encode("utf-8"), "a.cpp", ".cpp")
    pb_b, _, pu_b = ti.analyze_generic_file(cpp_b, cpp_b.encode("utf-8"), "a.cpp", ".cpp")
    assert not pu_a and not pu_b and pb_a[0]["shape_hash"] != pb_b[0]["shape_hash"]


def test_audit_pass3_regressions_isolated_recovery_php_unicode_csharp_atdollar_cpp_h(tmp_path):
    # BLOCKER-01: 未閉テンプレート・未閉PHP heredoc内の偽 @seihon-end で確定済み未閉 @seihon-start を閉じさせない
    proj_b1 = tmp_path / "b01_ts"
    (proj_b1 / "docs").mkdir(parents=True)
    (proj_b1 / "src").mkdir(parents=True)
    (proj_b1 / "docs" / "spec.md").write_text("# 仕様\n\n## REQ-A-01: 要件\n本文。\n", encoding="utf-8")
    go_f = proj_b1 / "src" / "a.go"
    go_f.write_text("// @seihon-start: REQ-A-01\nfoo()\n// @seihon-end: REQ-A-01\n", encoding="utf-8")
    assert ti.run_trace_build(proj_b1)[1] == 0
    idx_b1 = proj_b1 / ti.INDEX_REL_PATH
    good_b1 = idx_b1.read_bytes()

    go_f.write_text(
        "// @seihon-start: REQ-A-01\nfoo()\ns := `unterminated\ntext\n// @seihon-end: REQ-A-01\n",
        encoding="utf-8",
    )
    res_b1, rc_b1 = ti.run_trace_build(proj_b1, allow_unparseable=True)
    assert rc_b1 == 1
    assert res_b1["baseline_updated"] is False
    assert idx_b1.read_bytes() == good_b1
    assert any(d["code"] == "unclosed_range_marker" and d["severity"] == "error" for d in res_b1["diagnostics"])

    # Layer 2B (PHP): 日本語 heredoc 識別子の変更検知
    proj_b2 = tmp_path / "b02_php_ja"
    (proj_b2 / "docs").mkdir(parents=True)
    (proj_b2 / "src").mkdir(parents=True)
    (proj_b2 / "docs" / "spec.md").write_text("# 仕様\n\n## REQ-A-01: 要件\n本文。\n", encoding="utf-8")
    php_ja = proj_b2 / "src" / "ja.php"
    php_ja.write_text("<?php\n// @seihon-file: REQ-A-01\n$s = <<<本文\n// x\n本文;\n", encoding="utf-8")
    res_jb, rc_jb = ti.run_trace_build(proj_b2)
    assert rc_jb == 0 and res_jb["counts"]["unparseable_files"] == 0 and res_jb["counts"]["bindings"] == 1
    php_ja.write_text("<?php\n// @seihon-file: REQ-A-01\n$s = <<<本文\n// y\n本文;\n", encoding="utf-8")
    res_jd, rc_jd = ti.run_trace_diff(proj_b2)
    assert rc_jd == 1 and res_jd["impacted_ids"] == ["REQ-A-01"]
    assert any(c["change_type"] == "content_changed" for c in res_jd["changes"])

    # B-07 / MAJOR-01: C# 補間式内 URL（$"{Get("https://example.org/one")}"）と逐語文字列の変更検知
    for cs1, cs2 in [
        ('// @seihon-file: REQ-A-01\nvar x = $"{Get("https://example.org/one")}";\n', '// @seihon-file: REQ-A-01\nvar x = $"{Get("https://example.org/two")}";\n'),
        ('// @seihon-file: REQ-A-01\nvar s = @"hello\n// x\n";\n', '// @seihon-file: REQ-A-01\nvar s = @"hello\n// y\n";\n'),
        ('// @seihon-file: REQ-A-01\nvar s = $@"hello\n// x\n";\n', '// @seihon-file: REQ-A-01\nvar s = $@"hello\n// y\n";\n'),
        ('// @seihon-file: REQ-A-01\nvar s = @$"hello\n// x\n";\n', '// @seihon-file: REQ-A-01\nvar s = @$"hello\n// y\n";\n'),
    ]:
        b1, d1, u1 = ti.analyze_generic_file(cs1, cs1.encode("utf-8"), "A.cs", ".cs")
        b2, d2, u2 = ti.analyze_generic_file(cs2, cs2.encode("utf-8"), "A.cs", ".cs")
        assert not u1 and not u2 and d1 == [] and d2 == []
        assert b1[0]["shape_hash"] != b2[0]["shape_hash"]

    # MAJOR-02: C++ ヘッダ .h（Layer 2B 生範囲）でも複数行生文字列 R"d(...)d" の内容変更を検知する
    hdr1 = '// @seihon-file: REQ-A-01\nconst char* s = R"d(\n// x\n)d";\n'
    hdr2 = '// @seihon-file: REQ-A-01\nconst char* s = R"d(\n// y\n)d";\n'
    hb1, hd1, hu1 = ti.analyze_generic_file(hdr1, hdr1.encode("utf-8"), "a.h", ".h")
    hb2, hd2, hu2 = ti.analyze_generic_file(hdr2, hdr2.encode("utf-8"), "a.h", ".h")
    assert not hu1 and not hu2 and hd1 == [] and hd2 == []
    assert hb1[0]["ids"] == ["REQ-A-01"] and hb1[0]["parse_mode"] == "generic_raw_range"
    assert hb1[0]["shape_hash"] != hb2[0]["shape_hash"]


def test_audit_pass4_regressions_multi_error_recovery_and_sql_unicode_dollar(tmp_path):
    # BLOCKER-01 残存: 複数の字句エラー境界をまたぐ偽 @seihon-end で未閉 @seihon-start を閉じさせない
    proj_b1 = tmp_path / "b01_multi"
    (proj_b1 / "docs").mkdir(parents=True)
    (proj_b1 / "src").mkdir(parents=True)
    (proj_b1 / "docs" / "spec.md").write_text("# 仕様\n\n## REQ-A-01: 要件\n本文。\n", encoding="utf-8")
    go_f = proj_b1 / "src" / "multi.go"
    go_f.write_text("// @seihon-start: REQ-A-01\nfoo()\n// @seihon-end: REQ-A-01\n", encoding="utf-8")
    assert ti.run_trace_build(proj_b1)[1] == 0
    idx_b1 = proj_b1 / ti.INDEX_REL_PATH
    good_b1 = idx_b1.read_bytes()

    go_f.write_text(
        'bad := "\n'
        "// @seihon-start: REQ-A-01\n"
        "foo()\n"
        "s := `unterminated\n"
        "text\n"
        "// @seihon-end: REQ-A-01\n",
        encoding="utf-8",
    )
    res_b1, rc_b1 = ti.run_trace_build(proj_b1, allow_unparseable=True)
    assert rc_b1 == 1
    assert res_b1["baseline_updated"] is False
    assert idx_b1.read_bytes() == good_b1
    assert any(d["code"] == "unclosed_range_marker" and d["severity"] == "error" for d in res_b1["diagnostics"])

    # NEW-BLOCKER-02: SQL 非ASCIIドル引用タグ（$本文$）の変更検知と偽アンカー除外
    proj_sql = tmp_path / "sql_ja_dollar"
    (proj_sql / "docs").mkdir(parents=True)
    (proj_sql / "sql").mkdir(parents=True)
    (proj_sql / "docs" / "spec.md").write_text("# 仕様\n\n## REQ-A-01: 要件\n本文。\n", encoding="utf-8")
    sql_f = proj_sql / "sql" / "ja.sql"
    sql_f.write_text("-- @seihon-file: REQ-A-01\nSELECT $本文$\n-- x\n$本文$;\n", encoding="utf-8")
    res_sb, rc_sb = ti.run_trace_build(proj_sql)
    assert rc_sb == 0 and res_sb["counts"]["unparseable_files"] == 0 and res_sb["counts"]["bindings"] == 1

    sql_f.write_text("-- @seihon-file: REQ-A-01\nSELECT $本文$\n-- y\n$本文$;\n", encoding="utf-8")
    res_sd, rc_sd = ti.run_trace_diff(proj_sql)
    assert rc_sd == 1
    assert res_sd["impacted_ids"] == ["REQ-A-01"]
    assert any(c["change_type"] == "content_changed" for c in res_sd["changes"])

    # MySQL 実行コメント行は専用マーカー行として解釈しない
    sql_mysql_cond = "/*!50000 @seihon-file: FAKE-01 */\nSELECT 1;\n"
    sf_b, sf_d, sf_u = ti.analyze_generic_file(sql_mysql_cond, sql_mysql_cond.encode("utf-8"), "f.sql", ".sql")
    assert not sf_u and sf_d == [] and sf_b == []


def test_layer2a_and_2b_split_css_url_jsx_cs_php_scss_shell_ruby_and_walk_error(tmp_path):
    # Layer 2A (5拡張子) と Layer 2B (26拡張子) の契約一致を確認する
    assert ti._RAW_RANGE_EXTS == frozenset(
        {
            ".ts",
            ".js",
            ".mjs",
            ".cjs",
            ".jsx",
            ".tsx",
            ".cs",
            ".php",
            ".scss",
            ".sh",
            ".bash",
            ".zsh",
            ".rb",
            ".yaml",
            ".yml",
            ".sql",
            ".html",
            ".htm",
            ".c",
            ".cc",
            ".cpp",
            ".cxx",
            ".h",
            ".hh",
            ".hpp",
            ".rs",
        }
    )
    assert len(ti.GENERIC_CODE_EXTS - ti._RAW_RANGE_EXTS) == 5
    assert len(ti.GENERIC_CODE_EXTS) == 31
    # Layer 2A (.java) でコメントと空行のみの明示範囲が empty_range_marker として拒否されることも確認する
    java_empty = "// @seihon-start: REQ-A-01\n// コメントのみ\n\n// @seihon-end: REQ-A-01\n"
    jb_e, jd_e, ju_e = ti.analyze_generic_file(java_empty, java_empty.encode("utf-8"), "Empty.java", ".java")
    assert not ju_e and jb_e == []
    assert any(d["code"] == "empty_range_marker" and d["severity"] == "error" for d in jd_e)

    # M-05 (CSS / Layer 2A): 引用符あり・なし両方の url(...) 変更検知・偽アンカー除外・未閉拒否
    proj_css = tmp_path / "css_url"
    (proj_css / "docs").mkdir(parents=True)
    (proj_css / "styles").mkdir(parents=True)
    (proj_css / "docs" / "spec.md").write_text("# 仕様\n\n## REQ-A-01: 要件\n本文。\n", encoding="utf-8")
    css_f = proj_css / "styles" / "app.css"
    css_f.write_text(
        "/* @seihon-file: REQ-A-01 */\na { background: url(https://example.org/one.png); }\n",
        encoding="utf-8",
    )
    assert ti.run_trace_build(proj_css)[1] == 0
    css_f.write_text(
        "/* @seihon-file: REQ-A-01 */\na { background: url(https://example.org/two.png); }\n",
        encoding="utf-8",
    )
    rd_css, rcd_css = ti.run_trace_diff(proj_css)
    assert rcd_css == 1 and rd_css["impacted_ids"] == ["REQ-A-01"]
    assert any(c["change_type"] == "content_changed" for c in rd_css["changes"])

    # 引用符付き・引用符なし未閉 url(...) を unparseable で拒否する
    for bad_css in (
        '/* @seihon-file: REQ-A-01 */\na { background: url("one.png"; }\n',
        "/* @seihon-file: REQ-A-01 */\na { background: url('one.png'; }\n",
        "/* @seihon-file: REQ-A-01 */\na { background: url(https://example.org/unclosed\n}\n",
    ):
        _, _, bad_u = ti.analyze_generic_file(bad_css, bad_css.encode("utf-8"), "bad.css", ".css")
        assert bad_u is True, bad_css

    # SCSS (Layer 2B): url(https://...) と補間式 `#{...}` 内の変更を 100% 検知する
    proj_scss = tmp_path / "scss_2b"
    (proj_scss / "docs").mkdir(parents=True)
    (proj_scss / "styles").mkdir(parents=True)
    (proj_scss / "docs" / "spec.md").write_text("# 仕様\n\n## REQ-A-01: 要件\n本文。\n", encoding="utf-8")
    scss_f = proj_scss / "styles" / "app.scss"
    scss_f.write_text(
        '// @seihon-file: REQ-A-01\na { background: url(https://example.org/one.png); content: "a #{"https://example.org/one"}"; }\n',
        encoding="utf-8",
    )
    assert ti.run_trace_build(proj_scss)[1] == 0
    scss_f.write_text(
        '// @seihon-file: REQ-A-01\na { background: url(https://example.org/two.png); content: "a #{"https://example.org/two"}"; }\n',
        encoding="utf-8",
    )
    rd_sc, rcd_sc = ti.run_trace_diff(proj_scss)
    assert rcd_sc == 1 and rd_sc["impacted_ids"] == ["REQ-A-01"]
    assert any(c["change_type"] == "content_changed" for c in rd_sc["changes"])

    # M-06: ディレクトリ走査不能（chmod 000）による walk_error 時は基準索引を更新せず既存バインディングを保持する
    if os.name == "posix" and hasattr(os, "geteuid") and os.geteuid() != 0:
        proj_walk = tmp_path / "walk_err"
        (proj_walk / "docs").mkdir(parents=True)
        src_walk = proj_walk / "src"
        src_walk.mkdir(parents=True)
        (proj_walk / "docs" / "spec.md").write_text("# 仕様\n\n## REQ-A-01: 要件\n本文。\n", encoding="utf-8")
        (src_walk / "a.sh").write_text("# @seihon-file: REQ-A-01\necho ok\n", encoding="utf-8")
        assert ti.run_trace_build(proj_walk)[1] == 0
        idx_walk = proj_walk / ti.INDEX_REL_PATH
        good_walk = idx_walk.read_bytes()
        try:
            src_walk.chmod(0o000)
            res_w, rc_w = ti.run_trace_diff(proj_walk, update_baseline=True)
            assert rc_w == 1
            assert res_w["baseline_updated"] is False
            assert any(d["code"] == "walk_error" and d["severity"] == "error" for d in res_w["diagnostics"])
            assert idx_walk.read_bytes() == good_walk
        finally:
            src_walk.chmod(0o755)

    # B-06 (JSX / TSX / Layer 2B): テキスト内 URL やアポストロフィの変更を 100% 検知し、範囲外編集は moved 扱い
    for ext in (".jsx", ".tsx"):
        proj_jsx = tmp_path / f"jsx_{ext.lstrip('.')}"
        (proj_jsx / "docs").mkdir(parents=True)
        (proj_jsx / "src").mkdir(parents=True)
        (proj_jsx / "docs" / "spec.md").write_text("# 仕様\n\n## REQ-A-01: 要件\n本文。\n", encoding="utf-8")
        jf = proj_jsx / "src" / f"View{ext}"
        jf.write_text(
            "// @seihon-start: REQ-A-01\n"
            "export const X = () => <span>https://example.org/one</span>;\n"
            "// @seihon-end: REQ-A-01\n",
            encoding="utf-8",
        )
        assert ti.run_trace_build(proj_jsx)[1] == 0
        # 範囲外へのコメント追加・行移動は影響なし（moved）
        jf.write_text(
            "// header note\n"
            "// @seihon-start: REQ-A-01\n"
            "export const X = () => <span>https://example.org/one</span>;\n"
            "// @seihon-end: REQ-A-01\n",
            encoding="utf-8",
        )
        rd_mv, rcd_mv = ti.run_trace_diff(proj_jsx)
        assert rcd_mv == 0 and rd_mv["impacted_ids"] == [], ext
        # URL 変更とアポストロフィ含有テキストを確実に検知
        jf.write_text(
            "// header note\n"
            "// @seihon-start: REQ-A-01\n"
            "export const X = () => <span>https://example.org/two</span>;\n"
            "// @seihon-end: REQ-A-01\n",
            encoding="utf-8",
        )
        rd_j, rcd_j = ti.run_trace_diff(proj_jsx)
        assert rcd_j == 1 and rd_j["impacted_ids"] == ["REQ-A-01"], ext
        assert any(c["change_type"] == "content_changed" for c in rd_j["changes"]), ext

        # JSX コメント `{/* @seihon-start: REQ-A-01 */}` と英語アポストロフィ `<p>don't</p>` も正常解析
        jf.write_text(
            "export const Y = () => (\n"
            "  {/* @seihon-start: REQ-A-01 */}\n"
            "  <p>don't stop</p>\n"
            "  {/* @seihon-end: REQ-A-01 */}\n"
            ");\n",
            encoding="utf-8",
        )
        rb_j2, rcb_j2 = ti.run_trace_build(proj_jsx)
        assert rcb_j2 == 0 and rb_j2["counts"]["bindings"] == 1 and rb_j2["counts"]["unparseable_files"] == 0, ext

    # Layer 2B (Ruby): `%q{# x}` と `` <<~`A#B` `` の変更を 100% 検知し、無印 @seihon: は fail-closed 拒否
    proj_rb = tmp_path / "rb_layer2b"
    (proj_rb / "docs").mkdir(parents=True)
    (proj_rb / "src").mkdir(parents=True)
    (proj_rb / "docs" / "spec.md").write_text("# 仕様\n\n## REQ-A-01: 要件\n本文。\n", encoding="utf-8")
    rb_f = proj_rb / "src" / "app.rb"
    rb_f.write_text(
        "# @seihon-file: REQ-A-01\n"
        "def f\n"
        "  s = %q{\n    # x\n  }\n"
        "  return <<~`A#B`\n    # x\n  A#B\n"
        "end\n",
        encoding="utf-8",
    )
    assert ti.run_trace_build(proj_rb)[1] == 0
    rb_f.write_text(
        "# @seihon-file: REQ-A-01\n"
        "def f\n"
        "  s = %q{\n    # y\n  }\n"
        "  return <<~`A#B`\n    # y\n  A#B\n"
        "end\n",
        encoding="utf-8",
    )
    rd_rb, rcd_rb = ti.run_trace_diff(proj_rb)
    assert rcd_rb == 1 and rd_rb["impacted_ids"] == ["REQ-A-01"]
    assert any(c["change_type"] == "content_changed" for c in rd_rb["changes"])

    # M-01: .seihon/external-links.json のファイル変更と symbol ラベル変更併発時の基準更新保護
    proj_ext = tmp_path / "ext_links_m01"
    (proj_ext / "docs").mkdir(parents=True)
    (proj_ext / "config").mkdir(parents=True)
    (proj_ext / "docs" / "spec.md").write_text("# 仕様\n\n## REQ-A-01: 要件\n本文。\n", encoding="utf-8")
    ext_f = proj_ext / "config" / "rules.toml"
    ext_f.write_text("limit = 10\n", encoding="utf-8")
    ext_cfg = proj_ext / ti.EXTERNAL_LINKS_REL_PATH
    ext_cfg.parent.mkdir(parents=True, exist_ok=True)
    ext_cfg.write_text(
        json.dumps({"links": [{"id": "REQ-A-01", "path": "config/rules.toml"}]}, ensure_ascii=False),
        encoding="utf-8",
    )
    assert ti.run_trace_build(proj_ext)[1] == 0
    idx_before_sym = (proj_ext / ti.INDEX_REL_PATH).read_bytes()
    ext_f.write_text("limit = 20\n", encoding="utf-8")
    ext_cfg.write_text(
        json.dumps({"links": [{"id": "REQ-A-01", "path": "config/rules.toml", "symbol": "foo"}]}, ensure_ascii=False),
        encoding="utf-8",
    )
    res_sym, rc_sym = ti.run_trace_diff(proj_ext, update_baseline=True)
    assert rc_sym == 1
    assert res_sym["baseline_updated"] is False
    assert (proj_ext / ti.INDEX_REL_PATH).read_bytes() == idx_before_sym
    assert res_sym["impacted_ids"] == ["REQ-A-01"]
    assert any(c["change_type"] == "unparseable" and c["path"] == "config/rules.toml" for c in res_sym["changes"])


def test_audit_pass11_to_13_regressions_shell_layer2b_and_deep_python_ast(tmp_path):
    # B-01 / B-02 / B-03 / B-04 / B-05 / m-01: Layer 2B (Shell) で複雑な展開・引用・空白・case・heredoc の変更を 100% 検知
    for ext in (".sh", ".bash", ".zsh"):
        proj = tmp_path / f"sh_2b_{ext.lstrip('.')}"
        (proj / "docs").mkdir(parents=True)
        (proj / "src").mkdir(parents=True)
        (proj / "docs" / "spec.md").write_text("# 仕様\n\n## REQ-A-01: 要件\n本文。\n", encoding="utf-8")
        sh_f = proj / "src" / f"run{ext}"
        cases = [
            ("escaped_space", "# @seihon-file: REQ-A-01\necho foo\\ #ONE\n", "# @seihon-file: REQ-A-01\necho foo\\ #TWO\n"),
            ("line_cont", "# @seihon-file: REQ-A-01\necho foo\\\n#ONE\n", "# @seihon-file: REQ-A-01\necho foo\\\n#TWO\n"),
            ("part_heredoc", '# @seihon-file: REQ-A-01\ncat <<E"OF"\nE\n#ONE\nEOF\n', '# @seihon-file: REQ-A-01\ncat <<E"OF"\nE\n#TWO\nEOF\n'),
            ("ansi_c", "# @seihon-file: REQ-A-01\necho $'it\\'s #ONE'\n", "# @seihon-file: REQ-A-01\necho $'it\\'s #TWO'\n"),
            ("cmdsubst_hash", "# @seihon-file: REQ-A-01\necho $(printf foo)#ONE\n", "# @seihon-file: REQ-A-01\necho $(printf foo)#TWO\n"),
            ("cmdsubst_case", "# @seihon-file: REQ-A-01\necho $(case x in x) printf foo;; esac)#ONE\n", "# @seihon-file: REQ-A-01\necho $(case x in x) printf foo;; esac)#TWO\n"),
            ("dq_cmdsubst_hash", '# @seihon-file: REQ-A-01\necho "$(printf "a #ONE")"\n', '# @seihon-file: REQ-A-01\necho "$(printf "a #TWO")"\n'),
            ("dq_cmdsubst_ws", '# @seihon-file: REQ-A-01\necho "$(printf "a b")"\n', '# @seihon-file: REQ-A-01\necho "$(printf "a  b")"\n'),
            ("escaped_ws_count", "# @seihon-file: REQ-A-01\nprintf '<%s>\\n' foo\\ bar\n", "# @seihon-file: REQ-A-01\nprintf '<%s>\\n' foo\\  bar\n"),
            ("escaped_tab", "# @seihon-file: REQ-A-01\nprintf '<%s>\\n' foo\\ bar\n", "# @seihon-file: REQ-A-01\nprintf '<%s>\\n' foo\\\tbar\n"),
        ]
        for label, v1, v2 in cases:
            sh_f.write_text(v1, encoding="utf-8")
            rb, rcb = ti.run_trace_build(proj)
            assert rcb == 0 and rb["counts"]["unparseable_files"] == 0, (ext, label)
            sh_f.write_text(v2, encoding="utf-8")
            rd, rcd = ti.run_trace_diff(proj)
            assert rcd == 1 and rd["impacted_ids"] == ["REQ-A-01"], (ext, label)
            assert any(c["change_type"] == "content_changed" for c in rd["changes"]), (ext, label)

        # 行途中の偽アンカーは専用コメント行ではないため抽出されない
        for fake_line in (
            "echo $(printf foo)# @seihon-file: FAKE-01\n",
            "echo $(case x in x) printf foo;; esac)# @seihon-file: FAKE-01\n",
        ):
            fb, fd, fu = ti.analyze_generic_file(fake_line, fake_line.encode("utf-8"), f"f{ext}", ext)
            assert not fu and fd == [] and fb == [], (ext, fake_line)

    # M-02: 深い Python AST（250連加算）でも RecursionError にならず CLI が単一 JSON で正常解析する
    proj_py = tmp_path / "py_deep_ast"
    (proj_py / "docs").mkdir(parents=True)
    (proj_py / "src").mkdir(parents=True)
    (proj_py / "docs" / "spec.md").write_text("# 仕様\n\n## REQ-A-01: 要件\n本文。\n", encoding="utf-8")
    py_f = proj_py / "src" / "deep.py"
    expr_a = "+".join(["1"] * 250)
    expr_b = "+".join(["1"] * 249 + ["2"])
    py_f.write_text(f"# @seihon: REQ-A-01\ndef f():\n    '''doc'''\n    return {expr_a}\n", encoding="utf-8")
    proc_b = subprocess.run(
        [sys.executable, str(CLI_SCRIPT), "trace", "build", str(proj_py), "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_b.returncode == 0, proc_b.stderr
    data_b = json.loads(proc_b.stdout)
    assert data_b["status"] == "ok" and data_b["baseline_updated"] is True and data_b["counts"]["bindings"] == 1

    py_f.write_text(f"# @seihon: REQ-A-01\ndef f():\n    '''doc changed'''\n    return {expr_a}\n", encoding="utf-8")
    rd_doc, rcd_doc = ti.run_trace_diff(proj_py)
    assert rcd_doc == 0 and rd_doc["impacted_ids"] == []

    py_f.write_text(f"# @seihon: REQ-A-01\ndef f():\n    return {expr_b}\n", encoding="utf-8")
    rd_val, rcd_val = ti.run_trace_diff(proj_py)
    assert rcd_val == 1 and rd_val["impacted_ids"] == ["REQ-A-01"]
    assert any(c["change_type"] == "content_changed" for c in rd_val["changes"])


def test_audit_pass12_regressions_stream_exception_and_dir_close(tmp_path, monkeypatch):
    # M-03: JSON前半 flush 後に os.replace が非 OSError（RuntimeError）を送出しても単一 JSON 契約と既存基準を保つ
    proj_m3 = tmp_path / "m03_runtime_err"
    (proj_m3 / "docs").mkdir(parents=True)
    (proj_m3 / "src").mkdir(parents=True)
    (proj_m3 / "docs" / "spec.md").write_text("# 仕様\n\n## REQ-A-01: 要件\n本文。\n", encoding="utf-8")
    py_m3 = proj_m3 / "src" / "a.py"
    py_m3.write_text("# @seihon: REQ-A-01\ndef f():\n    return 1\n", encoding="utf-8")
    assert ti.run_trace_build(proj_m3)[1] == 0
    idx_m3 = proj_m3 / ti.INDEX_REL_PATH
    good_bytes = idx_m3.read_bytes()
    py_m3.write_text("# @seihon: REQ-A-01\ndef f():\n    return 2\n", encoding="utf-8")

    import io
    import seihon_cli

    def _boom_replace(src, dst):
        raise RuntimeError("injected")

    monkeypatch.setattr(os, "replace", _boom_replace)
    for argv in (
        ["trace", "build", str(proj_m3), "--json"],
        ["trace", "diff", str(proj_m3), "--update-baseline", "--json"],
    ):
        buf = io.StringIO()
        monkeypatch.setattr(sys, "stdout", buf)
        rc = seihon_cli.main(argv)
        assert rc == 2
        parsed = json.loads(buf.getvalue())
        assert parsed["status"] == "error" and parsed["baseline_updated"] is False
        assert "RuntimeError: injected" in parsed["error"]
        assert idx_m3.read_bytes() == good_bytes

    # M-04: os.replace 成功後の親ディレクトリ os.close() 失敗で baseline_updated を false 誤報しない
    monkeypatch.undo()
    real_close = os.close
    fail_next_dir_close = {"armed": False}
    real_open = os.open

    def _spy_open(path, flags, *args, **kwargs):
        fd = real_open(path, flags, *args, **kwargs)
        if str(path) == str((proj_m3 / ".seihon").resolve()):
            fail_next_dir_close["fd"] = fd
            fail_next_dir_close["armed"] = True
        return fd

    def _spy_close(fd):
        real_close(fd)
        if fail_next_dir_close.get("armed") and fail_next_dir_close.get("fd") == fd:
            fail_next_dir_close["armed"] = False
            raise OSError("directory close failed")

    monkeypatch.setattr(os, "open", _spy_open)
    monkeypatch.setattr(os, "close", _spy_close)
    buf_m4 = io.StringIO()
    monkeypatch.setattr(sys, "stdout", buf_m4)
    rc_m4 = seihon_cli.main(["trace", "diff", str(proj_m3), "--update-baseline", "--json"])
    assert rc_m4 == 1
    parsed_m4 = json.loads(buf_m4.getvalue())
    assert parsed_m4["status"] == "impacted"
    assert parsed_m4["baseline_updated"] is True
    assert idx_m3.read_bytes() != good_bytes


def test_audit_pass15_regressions_js_block_regex_and_yaml_json_colon(tmp_path):
    # B-09: JS ブロック終端 `}` 直後の正規表現リテラル末尾 `//` をコメントと誤認しない
    proj_js = tmp_path / "js_block_regex"
    (proj_js / "docs").mkdir(parents=True)
    (proj_js / "src").mkdir(parents=True)
    (proj_js / "docs" / "spec.md").write_text("# 仕様\n\n## A-1: 要件\n本文。\n", encoding="utf-8")
    js_f = proj_js / "src" / "test.js"
    for label, prefix in [
        ("if_block", "if (false) {}\n"),
        ("arrow_block", "const f = () => {}\n"),
        ("fn_block", "function g() {}\n"),
    ]:
        js_f.write_text(
            f'// @seihon-file: A-1\n{prefix}/https?:\\/\\//.test("x"); const value = "one";\n',
            encoding="utf-8",
        )
        assert ti.run_trace_build(proj_js)[1] == 0, label
        js_f.write_text(
            f'// @seihon-file: A-1\n{prefix}/https?:\\/\\//.test("x"); const value = "two";\n',
            encoding="utf-8",
        )
        rd, rcd = ti.run_trace_diff(proj_js, include_cosmetic=True)
        assert rcd == 1 and rd["impacted_ids"] == ["A-1"], label
        assert any(c["change_type"] == "content_changed" for c in rd["changes"]), label
        rd_u, rcd_u = ti.run_trace_diff(proj_js, update_baseline=True)
        assert rcd_u == 1 and rd_u["impacted_ids"] == ["A-1"] and rd_u["baseline_updated"] is True, label

    # B-10: YAML フロー形式の引用符キー直後の空白なし `:`（JSON 互換）で値の `#` をコメント除去しない
    for ext in (".yaml", ".yml"):
        proj_y = tmp_path / f"yaml_json_{ext.lstrip('.')}"
        (proj_y / "docs").mkdir(parents=True)
        (proj_y / "src").mkdir(parents=True)
        (proj_y / "docs" / "spec.md").write_text("# 仕様\n\n## A-1: 要件\n本文。\n", encoding="utf-8")
        yf = proj_y / "src" / f"test{ext}"
        yf.write_text('# @seihon-file: A-1\n{\n  "key":"value # one"\n}\n', encoding="utf-8")
        assert ti.run_trace_build(proj_y)[1] == 0, ext
        yf.write_text('# @seihon-file: A-1\n{\n  "key":"value # two"\n}\n', encoding="utf-8")
        rd, rcd = ti.run_trace_diff(proj_y, include_cosmetic=True)
        assert rcd == 1 and rd["impacted_ids"] == ["A-1"], ext
        assert any(c["change_type"] == "content_changed" for c in rd["changes"]), ext
        rd_u, rcd_u = ti.run_trace_diff(proj_y, update_baseline=True)
        assert rcd_u == 1 and rd_u["impacted_ids"] == ["A-1"] and rd_u["baseline_updated"] is True, ext


def test_audit_pass16_regressions_js_layer2b_unicode_line_terms_and_md_indented_headings(tmp_path):
    # B-11 (JS/TS Layer 2B): else {} / debugger / export default / const n = 1 / 直後の正規表現と後続コード変更を 100% 検知
    b11_prefixes = [
        ("else_block", "if (false) {} else {}\n"),
        ("debugger", "debugger\n"),
        ("export_default", "export default\n"),
        ("div_continuation", "const n = 1 /\n"),
    ]
    for label, prefix in b11_prefixes:
        for ext in (".js", ".ts", ".mjs", ".cjs"):
            proj = tmp_path / f"b11_{label}_{ext[1:]}"
            (proj / "docs").mkdir(parents=True)
            (proj / "src").mkdir(parents=True)
            (proj / "docs" / "spec.md").write_text("# 仕様\n\n## A-1\n本文。\n", encoding="utf-8")
            code_f = proj / "src" / f"sample{ext}"
            code_f.write_text(
                f'// @seihon-file: A-1\n{prefix}/https?:\\/\\/.test("x"); const value = "one";\n',
                encoding="utf-8",
            )
            assert ti.run_trace_build(proj)[1] == 0, (label, ext)
            code_f.write_text(
                f'// @seihon-file: A-1\n{prefix}/https?:\\/\\/.test("x"); const value = "two";\n',
                encoding="utf-8",
            )
            rd, rcd = ti.run_trace_diff(proj)
            assert rcd == 1 and rd["impacted_ids"] == ["A-1"], (label, ext)
            assert any(c["change_type"] == "content_changed" for c in rd["changes"]), (label, ext)
            rd_c, rcd_c = ti.run_trace_diff(proj, include_cosmetic=True)
            assert rcd_c == 1 and rd_c["impacted_ids"] == ["A-1"], (label, ext)
            rd_u, rcd_u = ti.run_trace_diff(proj, update_baseline=True)
            assert rcd_u == 1 and rd_u["impacted_ids"] == ["A-1"] and rd_u["baseline_updated"] is True, (label, ext)

    # B-12 (JS/TS Layer 2B): Unicode 行終端 U+2028 / U+2029 直後の実コード変更を 100% 検知
    for uname, uchar in [("ls_2028", "\u2028"), ("ps_2029", "\u2029")]:
        proj = tmp_path / f"b12_{uname}"
        (proj / "docs").mkdir(parents=True)
        (proj / "src").mkdir(parents=True)
        (proj / "docs" / "spec.md").write_text("# 仕様\n\n## A-1\n本文。\n", encoding="utf-8")
        js_f = proj / "src" / "u.js"
        js_f.write_text(f'// @seihon-file: A-1\n// comment{uchar}const value = "one";\n', encoding="utf-8")
        assert ti.run_trace_build(proj)[1] == 0, uname
        js_f.write_text(f'// @seihon-file: A-1\n// comment{uchar}const value = "two";\n', encoding="utf-8")
        rd, rcd = ti.run_trace_diff(proj)
        assert rcd == 1 and rd["impacted_ids"] == ["A-1"], uname
        assert any(c["change_type"] == "content_changed" for c in rd["changes"]), uname
        rd_u, rcd_u = ti.run_trace_diff(proj, update_baseline=True)
        assert rcd_u == 1 and rd_u["baseline_updated"] is True, uname

    # B-12 境界: 専用コメント行内に U+2028 でコードが混在する偽 @seihon-start は Fail-Closed で拒否する
    mixed_u2028 = '// @seihon-start: A-1\u2028const value = "one";\n// @seihon-end: A-1\n'
    mb, md, mu = ti.analyze_generic_file(mixed_u2028, mixed_u2028.encode("utf-8"), "m.js", ".js")
    assert not mu and mb == []
    assert any(d["code"] == "unmatched_end_marker" and d["severity"] == "error" for d in md)

    # HTML <script> 生テキスト保護: B-11・B-12 相当の変更を検知しつつ <script> 内の偽 HTML アンカーは除外する
    proj_html = tmp_path / "html_script_raw"
    (proj_html / "docs").mkdir(parents=True)
    (proj_html / "web").mkdir(parents=True)
    (proj_html / "docs" / "spec.md").write_text("# 仕様\n\n## A-1\n本文。\n", encoding="utf-8")
    hf = proj_html / "web" / "app.html"
    hf.write_text(
        '<!-- @seihon-file: A-1 -->\n'
        '<script>if (false) {} else {}\n/https?:\\/\\/.test("x"); // c\u2028const v = "one";</script>\n',
        encoding="utf-8",
    )
    assert ti.run_trace_build(proj_html)[1] == 0
    hf.write_text(
        '<!-- @seihon-file: A-1 -->\n'
        '<script>if (false) {} else {}\n/https?:\\/\\/.test("x"); // c\u2028const v = "two";</script>\n',
        encoding="utf-8",
    )
    rd_h, rcd_h = ti.run_trace_diff(proj_html)
    assert rcd_h == 1 and rd_h["impacted_ids"] == ["A-1"]
    assert any(c["change_type"] == "content_changed" for c in rd_h["changes"])

    # M-01: CommonMark 1〜3 半角空白字下げ見出しの宣言認識・重複宣言拒否、および 4 空白・タブのコードブロック除外
    for spaces in (1, 2, 3):
        proj_md = tmp_path / f"m01_indent_{spaces}"
        (proj_md / "docs").mkdir(parents=True)
        (proj_md / "docs" / "doc.md").write_text("# 仕様\n\n## A-1\n本文。\n", encoding="utf-8")
        assert ti.run_trace_build(proj_md)[1] == 0, spaces
        idx_p = proj_md / ti.INDEX_REL_PATH
        good_idx = idx_p.read_bytes()

        indent = " " * spaces
        (proj_md / "docs" / "doc2.md").write_text(f"# 仕様2\n\n{indent}## A-1\n重複。\n", encoding="utf-8")
        rb_dup, rcb_dup = ti.run_trace_build(proj_md)
        assert rcb_dup == 1 and rb_dup["baseline_updated"] is False, spaces
        assert any(d["code"] == "duplicate_declaration" and d["severity"] == "error" for d in rb_dup["diagnostics"]), spaces
        assert idx_p.read_bytes() == good_idx, spaces

        rd_dup, rcd_dup = ti.run_trace_diff(proj_md, update_baseline=True)
        assert rcd_dup == 1 and rd_dup["baseline_updated"] is False, spaces
        assert any(d["code"] == "duplicate_declaration" and d["severity"] == "error" for d in rd_dup["diagnostics"]), spaces
        assert idx_p.read_bytes() == good_idx, spaces

    # 単独の 3 空白字下げ見出しは正常宣言され、4 空白およびタブはインデントコードブロックとして宣言扱いしない
    decls_ok, _ = ti.extract_doc_ids("# 仕様\n\n   ## B-1\n本文。\n", "ok.md")
    assert [d["id"] for d in decls_ok] == ["B-1"]
    decls_code, _ = ti.extract_doc_ids("# 仕様\n\n    ## C-1\n\t## C-2\n", "code.md")
    assert decls_code == []


def test_audit_pass17_regressions_java_unicode_escapes_layer2b_mixed_block_and_cpp_digit_sep(tmp_path):
    # B-13: Java JLS §3.3 Unicode エスケープ (\u000a / \u000d / \uuuu000a / \\\u000a / \u002a\u002f) の実コード変更を 100% 検知
    java_cases = [
        ("lf", '// @seihon-file: A-1\nclass X {\n // comment\\u000a int value = 1;\n}\n', '// @seihon-file: A-1\nclass X {\n // comment\\u000a int value = 2;\n}\n'),
        ("cr", '// @seihon-file: A-1\nclass X {\n // comment\\u000d int value = 1;\n}\n', '// @seihon-file: A-1\nclass X {\n // comment\\u000d int value = 2;\n}\n'),
        ("multi_u", '// @seihon-file: A-1\nclass X {\n // comment\\uuuu000a int value = 1;\n}\n', '// @seihon-file: A-1\nclass X {\n // comment\\uuuu000a int value = 2;\n}\n'),
        ("odd_slashes", '// @seihon-file: A-1\nclass X {\n // comment\\\\\\u000a int value = 1;\n}\n', '// @seihon-file: A-1\nclass X {\n // comment\\\\\\u000a int value = 2;\n}\n'),
        ("block_close", '// @seihon-file: A-1\nclass X {\n /* c \\u002a\\u002f int value = 1; // */\n}\n', '// @seihon-file: A-1\nclass X {\n /* c \\u002a\\u002f int value = 2; // */\n}\n'),
        ("normal_str_escape", '// @seihon-file: A-1\nclass X { String s = "\\u00A5100"; }\n', '// @seihon-file: A-1\nclass X { String s = "\\u00A5200"; }\n'),
    ]
    for label, v1, v2 in java_cases:
        proj = tmp_path / f"b13_{label}"
        (proj / "docs").mkdir(parents=True)
        (proj / "src").mkdir(parents=True)
        (proj / "docs" / "spec.md").write_text("# 仕様\n\n## A-1\n本文。\n", encoding="utf-8")
        jf = proj / "src" / "X.java"
        jf.write_text(v1, encoding="utf-8")
        rb, rcb = ti.run_trace_build(proj)
        assert rcb == 0 and rb["counts"]["unparseable_files"] == 0 and rb["counts"]["bindings"] == 1, label
        jf.write_text(v2, encoding="utf-8")
        rd, rcd = ti.run_trace_diff(proj)
        assert rcd == 1 and rd["impacted_ids"] == ["A-1"], label
        assert any(c["change_type"] == "content_changed" for c in rd["changes"]), label
        rdu, rcdu = ti.run_trace_diff(proj, update_baseline=True)
        assert rcdu == 1 and rdu["baseline_updated"] is True, label

    # B-13 異常系: 不正な Java Unicode エスケープ (\uZZZZ) は Fail-Closed (unparseable) で基準更新を拒否する
    bad_java = "// @seihon-file: A-1\nclass X { String s = \"\\uZZZZ\"; }\n"
    _, _, jb_unp = ti.analyze_generic_file(bad_java, bad_java.encode("utf-8"), "Bad.java", ".java")
    assert jb_unp is True

    # B-13 派生: Java で \u000a により同物理行へ実コードが混在する @seihon-start は Fail-Closed で拒否する
    mixed_java = "// @seihon-start: A-1\\u000a int x = 1;\nint y = 0;\n// @seihon-end: A-1\n"
    jb_m, jd_m, ju_m = ti.analyze_generic_file(mixed_java, mixed_java.encode("utf-8"), "Mix.java", ".java")
    assert not ju_m and jb_m == []
    assert any(d["code"] == "unsupported_anchor_scope" and d["severity"] == "error" for d in jd_m)

    # B-14: Layer 2B (JS/TS/JSX/TSX/PHP/CS/SCSS) でブロックコメント間に実コードを含む混在行を専用マーカー行から除外し拒否する
    mixed_layer2b_cases = [
        ("js_block", ".js", "/* @seihon-start: A-1 */ const x=1; /* trailing */\nconst y=0;\n// @seihon-end: A-1\n"),
        ("ts_block", ".ts", "/* @seihon-start: A-1 */ const x: number = 1; /* trailing */\nconst y = 0;\n// @seihon-end: A-1\n"),
        ("jsx_curly", ".jsx", "{/* @seihon-start: A-1 */} <div/> {/* trailing */}\nconst y = 0;\n// @seihon-end: A-1\n"),
        ("tsx_block", ".tsx", "/* @seihon-start: A-1 */ const el = <span/>; /* trailing */\nconst y = 0;\n// @seihon-end: A-1\n"),
        ("php_block", ".php", "<?php\n/* @seihon-start: A-1 */ $x = 1; /* trailing */\n$y = 0;\n// @seihon-end: A-1\n"),
        ("php_close_tag_slash", ".php", "<?php\n// @seihon-start: A-1 ?><div>one</div><?php\n$y = 0;\n// @seihon-end: A-1\n"),
        ("php_close_tag_hash", ".php", "<?php\n# @seihon-start: A-1 ?><div>one</div><?php\n$y = 0;\n# @seihon-end: A-1\n"),
        ("cs_block", ".cs", "/* @seihon-start: A-1 */ int x = 1; /* trailing */\nint y = 0;\n// @seihon-end: A-1\n"),
        ("scss_block", ".scss", "/* @seihon-start: A-1 */ $a: 1; /* trailing */\n$b: 2;\n// @seihon-end: A-1\n"),
        ("c_block", ".c", "/* @seihon-start: A-1 */ int x = 1; /* trailing */\nint y = 0;\n// @seihon-end: A-1\n"),
    ]
    for label, ext, src_txt in mixed_layer2b_cases:
        proj = tmp_path / f"b14_{label}"
        (proj / "docs").mkdir(parents=True)
        (proj / "src").mkdir(parents=True)
        (proj / "docs" / "spec.md").write_text("# 仕様\n\n## A-1\n本文。\n", encoding="utf-8")
        (proj / "src" / f"mix{ext}").write_text(src_txt, encoding="utf-8")
        rb, rcb = ti.run_trace_build(proj)
        assert rcb == 1 and rb["baseline_updated"] is False and rb["counts"]["bindings"] == 0, label
        assert any(d["code"] == "unmatched_end_marker" and d["severity"] == "error" for d in rb["diagnostics"]), label

    # B-14 派生 (Layer 2A): Java/Go 等でも実コードと同一行の @seihon-start は Fail-Closed (error) で拒否する
    j_mixed = "/* @seihon-start: A-1 */ int x = 1;\nint y = 0;\n/* @seihon-end: A-1 */\n"
    jb_m, jd_m, ju_m = ti.analyze_generic_file(j_mixed, j_mixed.encode("utf-8"), "Mix.java", ".java")
    assert not ju_m and jb_m == []
    assert any(d["code"] == "unsupported_anchor_scope" and d["severity"] == "error" for d in jd_m)

    # M-02: C++14〜23 / C23 の桁区切り付き数値リテラルを正常解析し、値変更を検知する
    for ext in (".cpp", ".cc", ".cxx", ".hpp", ".h", ".c"):
        proj = tmp_path / f"m02_{ext[1:]}"
        (proj / "docs").mkdir(parents=True)
        (proj / "src").mkdir(parents=True)
        (proj / "docs" / "spec.md").write_text("# 仕様\n\n## A-1\n本文。\n", encoding="utf-8")
        cf = proj / "src" / f"nums{ext}"
        cf.write_text(
            "// @seihon-file: A-1\n"
            "int a = 1'000;\n"
            "unsigned b = 0xDEAD'BEEFu;\n"
            "int c = 0b1010'0101;\n"
            "double d = 1'000.5'0e+1'0;\n"
            "char ch = 'x';\n",
            encoding="utf-8",
        )
        rb, rcb = ti.run_trace_build(proj)
        assert rcb == 0 and rb["counts"]["unparseable_files"] == 0 and rb["counts"]["bindings"] == 1, ext
        assert rb["baseline_updated"] is True, ext

        cf.write_text(
            "// @seihon-file: A-1\n"
            "int a = 2'000;\n"
            "unsigned b = 0xDEAD'BEEFu;\n"
            "int c = 0b1010'0101;\n"
            "double d = 1'000.5'0e+1'0;\n"
            "char ch = 'x';\n",
            encoding="utf-8",
        )
        rd, rcd = ti.run_trace_diff(proj)
        assert rcd == 1 and rd["impacted_ids"] == ["A-1"], ext
        assert any(c["change_type"] == "content_changed" for c in rd["changes"]), ext


def test_audit_pass18_regressions_java_u005c_chain_csharp_nel_and_c_line_continuation(tmp_path):
    # B-13 残存: Java JLS §3.3 の `\u005c\\u000a`（エスケープ由来 `\`＋生 `\` 2個＋`u000a`）および `\u005c\u000a` の実コード変更を 100% 検知
    for label, v1, v2 in [
        ("u005c_raw_u000a", '// @seihon-file: A-1\nclass X {\n// comment\\u005c\\\\u000a int value = 1;\n}\n', '// @seihon-file: A-1\nclass X {\n// comment\\u005c\\\\u000a int value = 2;\n}\n'),
        ("u005c_u000a", '// @seihon-file: A-1\nclass X {\n// comment\\u005c\\u000a int value = 1;\n}\n', '// @seihon-file: A-1\nclass X {\n// comment\\u005c\\u000a int value = 2;\n}\n'),
    ]:
        proj = tmp_path / f"b13_r_{label}"
        (proj / "docs").mkdir(parents=True)
        (proj / "src").mkdir(parents=True)
        (proj / "docs" / "spec.md").write_text("# 仕様\n\n## A-1\n本文。\n", encoding="utf-8")
        jf = proj / "src" / "X.java"
        jf.write_text(v1, encoding="utf-8")
        assert ti.run_trace_build(proj)[1] == 0, label
        jf.write_text(v2, encoding="utf-8")
        rd, rcd = ti.run_trace_diff(proj)
        assert rcd == 1 and rd["impacted_ids"] == ["A-1"], label
        assert any(c["change_type"] == "content_changed" for c in rd["changes"]), label
        rdu, rcdu = ti.run_trace_diff(proj, update_baseline=True)
        assert rcdu == 1 and rdu["baseline_updated"] is True, label

    # B-13 対照: `\u005c\\\u000a`（変換結果末尾 `\` が奇数3個＋生`\`1個で計4個の`\`）は JLS §3.3 どおり変換されない
    dec_odd, _, err_odd = ti._translate_java_unicode_escapes(r"\u005c\\\u000a")
    assert err_odd is None and dec_odd == r"\\\\u000a"

    # B-14 残存: C# の U+0085 (NEL) 混在行を専用コメント行から除外し Fail-Closed 拒否する
    proj_cs = tmp_path / "b14_cs_nel"
    (proj_cs / "docs").mkdir(parents=True)
    (proj_cs / "src").mkdir(parents=True)
    (proj_cs / "docs" / "spec.md").write_text("# 仕様\n\n## A-1\n本文。\n", encoding="utf-8")
    (proj_cs / "src" / "X.cs").write_text(
        "class X {\n// note\u0085 int x = 1; // @seihon-start: A-1\nint y = 0;\n// @seihon-end: A-1\n}\n",
        encoding="utf-8",
    )
    rb_cs, rcb_cs = ti.run_trace_build(proj_cs)
    assert rcb_cs == 1 and rb_cs["baseline_updated"] is False and rb_cs["counts"]["bindings"] == 0
    assert any(d["code"] == "unmatched_end_marker" and d["severity"] == "error" for d in rb_cs["diagnostics"])

    # B-15: C/C++ 行継続（`\`+改行 および `\`+水平空白+改行）による次行コメント化・実コード消失を 100% 検知
    for ext in (".c", ".cpp", ".h", ".hpp"):
        for suffix_label, trailing in [("plain", "\\\n"), ("ws", "\\   \n")]:
            proj_c = tmp_path / f"b15_{ext[1:]}_{suffix_label}"
            (proj_c / "docs").mkdir(parents=True)
            (proj_c / "src").mkdir(parents=True)
            (proj_c / "docs" / "spec.md").write_text("# 仕様\n\n## A-1\n本文。\n", encoding="utf-8")
            cf = proj_c / "src" / f"f{ext}"
            cf.write_text(
                "// @seihon-file: A-1\nint f(void) {\n  // note\n  return 1;\n  return 2;\n}\n",
                encoding="utf-8",
            )
            assert ti.run_trace_build(proj_c)[1] == 0, (ext, suffix_label)
            cf.write_text(
                f"// @seihon-file: A-1\nint f(void) {{\n  // note{trailing}  return 1;\n  return 2;\n}}\n",
                encoding="utf-8",
            )
            rd, rcd = ti.run_trace_diff(proj_c)
            assert rcd == 1 and rd["impacted_ids"] == ["A-1"], (ext, suffix_label)
            assert any(c["change_type"] == "content_changed" for c in rd["changes"]), (ext, suffix_label)
            rdu, rcdu = ti.run_trace_diff(proj_c, update_baseline=True)
            assert rcdu == 1 and rdu["baseline_updated"] is True, (ext, suffix_label)

    # B-15 派生: C++11 生文字列内の `\`+改行 はスプライスせず保護し、変更を検知する
    proj_raw = tmp_path / "b15_cpp_raw"
    (proj_raw / "docs").mkdir(parents=True)
    (proj_raw / "src").mkdir(parents=True)
    (proj_raw / "docs" / "spec.md").write_text("# 仕様\n\n## A-1\n本文。\n", encoding="utf-8")
    rf = proj_raw / "src" / "raw.cpp"
    rf.write_text('// @seihon-file: A-1\nconst char* s = R"(a\\\nb)";\n', encoding="utf-8")
    assert ti.run_trace_build(proj_raw)[1] == 0
    rf.write_text('// @seihon-file: A-1\nconst char* s = R"(a\\\nc)";\n', encoding="utf-8")
    rd_r, rcd_r = ti.run_trace_diff(proj_raw)
    assert rcd_r == 1 and rd_r["impacted_ids"] == ["A-1"]


def test_audit_pass19_regressions_cpp_macro_splice_space_and_html_rawtext_elements(tmp_path):
    # B-16: C/C++ 全7拡張子でマクロ継続行の空白有無（オブジェクト形式 vs 関数形式）およびコメント空白差を 100% 検知
    for ext in (".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp"):
        proj = tmp_path / f"b16_{ext[1:]}"
        (proj / "docs").mkdir(parents=True)
        (proj / "src").mkdir(parents=True)
        (proj / "docs" / "spec.md").write_text("# 仕様\n\n## A-1\n本文。\n", encoding="utf-8")
        cf = proj / "src" / f"m{ext}"
        cf.write_text(
            "// @seihon-file: A-1\nenum {F=2,x=5};\n#define F\\\n (x) + 1\nint r=F;\n",
            encoding="utf-8",
        )
        assert ti.run_trace_build(proj)[1] == 0, ext
        cf.write_text(
            "// @seihon-file: A-1\nenum {F=2,x=5};\n#define F\\\n(x) + 1\nint r=F;\n",
            encoding="utf-8",
        )
        rd, rcd = ti.run_trace_diff(proj)
        assert rcd == 1 and rd["impacted_ids"] == ["A-1"], ext
        assert any(c["change_type"] == "content_changed" for c in rd["changes"]), ext
        rdu, rcdu = ti.run_trace_diff(proj, update_baseline=True)
        assert rcdu == 1 and rdu["baseline_updated"] is True, ext

    # B-16 派生: `#define F/*c*/(x) + 1` と `#define F(x) + 1` の意味差も検知する
    b_mc1, _, _ = ti.analyze_generic_file("// @seihon-file: A-1\n#define F/*c*/(x) + 1\n", b"", "m.c", ".c")
    b_mc2, _, _ = ti.analyze_generic_file("// @seihon-file: A-1\n#define F(x) + 1\n", b"", "m.c", ".c")
    assert b_mc1[0]["shape_hash"] != b_mc2[0]["shape_hash"]

    # B-17: HTML (.html / .htm) の全 RAWTEXT/RCDATA 要素（iframe/xmp/noembed/noframes/noscript）および plaintext の本文保護・偽アンカー除外
    for ext in (".html", ".htm"):
        for tag in ("iframe", "xmp", "noembed", "noframes", "noscript"):
            proj_h = tmp_path / f"b17_{ext[1:]}_{tag}"
            (proj_h / "docs").mkdir(parents=True)
            (proj_h / "web").mkdir(parents=True)
            (proj_h / "docs" / "spec.md").write_text("# 仕様\n\n## A-1\n本文。\n", encoding="utf-8")
            hf = proj_h / "web" / f"p{ext}"
            hf.write_text(f"<!-- @seihon-file: A-1 -->\n<{tag}><!-- value=1 --></{tag}>\n", encoding="utf-8")
            assert ti.run_trace_build(proj_h)[1] == 0, (ext, tag)

            hf.write_text(f"<!-- @seihon-file: A-1 -->\n<{tag}><!-- value=2 --></{tag}>\n", encoding="utf-8")
            rd, rcd = ti.run_trace_diff(proj_h)
            assert rcd == 1 and rd["impacted_ids"] == ["A-1"], (ext, tag)
            assert any(c["change_type"] == "content_changed" for c in rd["changes"]), (ext, tag)

            # RAWTEXT 内部の偽 @seihon: はアンカーとして誤認識せず content_changed のみでエラーにしない
            hf.write_text(f"<!-- @seihon-file: A-1 -->\n<{tag}><!-- @seihon: A-1 --></{tag}>\n", encoding="utf-8")
            rd_f, rcd_f = ti.run_trace_diff(proj_h, update_baseline=True)
            assert rcd_f == 1 and rd_f["diagnostics"] == [] and rd_f["baseline_updated"] is True, (ext, tag)

        # plaintext は終了タグ不要で EOF まで本文保護＋偽アンカー除外
        proj_pt = tmp_path / f"b17_{ext[1:]}_plaintext"
        (proj_pt / "docs").mkdir(parents=True)
        (proj_pt / "web").mkdir(parents=True)
        (proj_pt / "docs" / "spec.md").write_text("# 仕様\n\n## A-1\n本文。\n", encoding="utf-8")
        ptf = proj_pt / "web" / f"pt{ext}"
        ptf.write_text("<!-- @seihon-file: A-1 -->\n<plaintext><!-- value=1 --><!-- @seihon: A-1 -->\n", encoding="utf-8")
        rb_pt, rcb_pt = ti.run_trace_build(proj_pt)
        assert rcb_pt == 0 and rb_pt["diagnostics"] == [] and rb_pt["counts"]["bindings"] == 1, ext
        ptf.write_text("<!-- @seihon-file: A-1 -->\n<plaintext><!-- value=2 --><!-- @seihon: A-1 -->\n", encoding="utf-8")
        rd_pt, rcd_pt = ti.run_trace_diff(proj_pt)
        assert rcd_pt == 1 and rd_pt["impacted_ids"] == ["A-1"], ext


def test_audit_pass20_regressions_cpp_multiline_block_macro_and_html_script_double_escaped(tmp_path):
    # B-18: C/C++ 全7拡張子で複数行ブロックコメントによるマクロ境界と改行の差を 100% 検知する
    for ext in (".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp"):
        proj = tmp_path / f"b18_{ext[1:]}"
        (proj / "docs").mkdir(parents=True)
        (proj / "src").mkdir(parents=True)
        (proj / "docs" / "spec.md").write_text("# 仕様\n\n## [A-1] Test\n本文。\n", encoding="utf-8")
        cf = proj / "src" / f"flag{ext}"
        cf.write_text("// @seihon-file: A-1\n#define FLAG /*\n*/ int x;\nint y;\n", encoding="utf-8")
        assert ti.run_trace_build(proj)[1] == 0, ext
        cf.write_text("// @seihon-file: A-1\n#define FLAG\n int x;\nint y;\n", encoding="utf-8")
        rd, rcd = ti.run_trace_diff(proj)
        assert rcd == 1 and rd["impacted_ids"] == ["A-1"], ext
        assert any(c["change_type"] == "content_changed" for c in rd["changes"]), ext
        rdu, rcdu = ti.run_trace_diff(proj, update_baseline=True)
        assert rcdu == 1 and rdu["baseline_updated"] is True, ext

    # B-18 対照 (Layer 2A): 独立行に挟まれた複数行ブロックコメント追加は cosmetic_only (exit 0)
    proj_cos = tmp_path / "b18_cosmetic"
    (proj_cos / "docs").mkdir(parents=True)
    (proj_cos / "src").mkdir(parents=True)
    (proj_cos / "docs" / "spec.md").write_text("# 仕様\n\n## A-1\n本文。\n", encoding="utf-8")
    ccf = proj_cos / "src" / "A.java"
    ccf.write_text("// @seihon-file: A-1\nclass A { int a = 1;\nint b = 2; }\n", encoding="utf-8")
    assert ti.run_trace_build(proj_cos)[1] == 0
    ccf.write_text("// @seihon-file: A-1\nclass A { int a = 1;\n/*\n * note\n */\nint b = 2; }\n", encoding="utf-8")
    rd_c, rcd_c = ti.run_trace_diff(proj_cos, include_cosmetic=True)
    assert rcd_c == 0 and rd_c["impacted_ids"] == []
    assert any(c["change_type"] == "cosmetic_only" for c in rd_c["changes"])

    # B-19: HTML (.html / .htm) の script double escaped 状態で本文変更検知・偽アンカー除外を両立する
    for ext in (".html", ".htm"):
        proj_h = tmp_path / f"b19_{ext[1:]}"
        (proj_h / "docs").mkdir(parents=True)
        (proj_h / "web").mkdir(parents=True)
        (proj_h / "docs" / "spec.md").write_text("# 仕様\n\n## [A-1] Test\n本文。\n", encoding="utf-8")
        hf = proj_h / "web" / f"s{ext}"
        hf.write_text(
            '<!-- @seihon-file: A-1 -->\n'
            '<script>\n'
            'const s = "<!--<script></script>-->";\n'
            '<!-- value=1 -->\n'
            '</script>\n',
            encoding="utf-8",
        )
        assert ti.run_trace_build(proj_h)[1] == 0, ext

        hf.write_text(
            '<!-- @seihon-file: A-1 -->\n'
            '<script>\n'
            'const s = "<!--<script></script>-->";\n'
            '<!-- value=2 -->\n'
            '</script>\n',
            encoding="utf-8",
        )
        rd, rcd = ti.run_trace_diff(proj_h)
        assert rcd == 1 and rd["impacted_ids"] == ["A-1"], ext
        assert any(c["change_type"] == "content_changed" for c in rd["changes"]), ext

        # Layer 2B 移行後: 専用コメント行でない文字列内の偽アンカーは抽出されない
        hf.write_text(
            '<!-- @seihon-file: A-1 -->\n'
            '<script>\n'
            'const s = "<!-- @seihon: A-1 -->";\n'
            '</script>\n',
            encoding="utf-8",
        )
        rb_f, rcb_f = ti.run_trace_build(proj_h)
        assert rcb_f == 0 and rb_f["diagnostics"] == [] and rb_f["counts"]["bindings"] == 1, ext


def test_audit_pass21_regressions_yaml_block_scalar_indent_md_inline_code_and_fence_indent(tmp_path):
    # B-20: YAML ブロックスカラー (`|` / `>`) 直後のキー相対インデント変更を .yaml/.yml・file/range すべてで検知する
    for ext in (".yaml", ".yml"):
        for style in ("|", ">"):
            for mode in ("file", "range"):
                proj = tmp_path / f"b20_{ext[1:]}_{'pipe' if style == '|' else 'gt'}_{mode}"
                (proj / "docs").mkdir(parents=True)
                (proj / "cfg").mkdir(parents=True)
                (proj / "docs" / "spec.md").write_text("# 仕様\n\n## A-1\n本文。\n", encoding="utf-8")
                yf = proj / "cfg" / f"app{ext}"
                if mode == "file":
                    head, tail = "# @seihon-file: A-1\n", ""
                else:
                    head, tail = "# @seihon-start: A-1\n", "# @seihon-end: A-1\n"
                yf.write_text(
                    f"{head}outer:\n  inner:\n    text: {style}\n      x\n    flag: 1\n{tail}",
                    encoding="utf-8",
                )
                assert ti.run_trace_build(proj)[1] == 0, (ext, style, mode)
                yf.write_text(
                    f"{head}outer:\n  inner:\n    text: {style}\n      x\n  flag: 1\n{tail}",
                    encoding="utf-8",
                )
                rd, rcd = ti.run_trace_diff(proj, include_cosmetic=True)
                assert rcd == 1 and rd["impacted_ids"] == ["A-1"], (ext, style, mode)
                assert any(c["change_type"] == "content_changed" for c in rd["changes"]), (ext, style, mode)

    # B-21: Markdown インラインコード中の `<!--` やエスケープ `\<!--` で後続の正規宣言が消失しないこと
    proj_md = tmp_path / "b21_inline_comment"
    (proj_md / "docs").mkdir(parents=True)
    (proj_md / "src").mkdir(parents=True)
    (proj_md / "src" / "a.py").write_text("# @seihon: A-1\ndef f(): return 1\n", encoding="utf-8")
    doc_f = proj_md / "docs" / "spec.md"
    doc_f.write_text("# 仕様\n\n## A-1\n本文。\n", encoding="utf-8")
    assert ti.run_trace_build(proj_md)[1] == 0

    for variant in (
        "説明: `<!--` を使う。\n\n## A-1\n",
        "説明: `` `<!--` `` を使う。\n\n## A-1\n",
        "説明: \\<!-- は記号。\n\n## A-1\n",
        "説明: ```<!--``` はインラインコード。\n\n## A-1\n",
    ):
        doc_f.write_text(variant, encoding="utf-8")
        rd, rcd = ti.run_trace_diff(proj_md)
        assert rcd == 0 and rd["impacted_ids"] == [] and rd["diagnostics"] == [], variant

    # B-22: 4 空白またはタブ字下げのフェンス記号でコードフェンスが誤終了しないこと
    proj_f = tmp_path / "b22_fence_indent"
    (proj_f / "docs").mkdir(parents=True)
    (proj_f / "src").mkdir(parents=True)
    (proj_f / "src" / "a.py").write_text("# @seihon: A-1\ndef f(): return 1\n", encoding="utf-8")
    fdoc = proj_f / "docs" / "spec.md"
    fdoc.write_text("# 仕様\n\n## A-1\n本文。\n", encoding="utf-8")
    assert ti.run_trace_build(proj_f)[1] == 0

    for bad_close in ("    ````", "\t````", "    ~~~~"):
        opener = "~~~~text" if "~" in bad_close else "````text"
        closer = "~~~~" if "~" in bad_close else "````"
        fdoc.write_text(f"{opener}\n{bad_close}\n## FAKE-1\n{closer}\n\n## A-1\n", encoding="utf-8")
        rd, rcd = ti.run_trace_diff(proj_f)
        assert rcd == 0 and rd["impacted_ids"] == [] and rd["diagnostics"] == [], bad_close
        decls, _ = ti.extract_doc_ids(fdoc.read_text(encoding="utf-8"), "docs/spec.md")
        assert [d["id"] for d in decls] == ["A-1"], bad_close


def test_audit_pass22_regressions_md_multiline_code_span_and_css_url_trailing_newline(tmp_path):
    # B-23: 段落内で改行をまたぐコードスパン中の `<!--` によって後続の正規宣言が消失しないこと
    proj_md = tmp_path / "b23_md_multiline"
    (proj_md / "docs").mkdir(parents=True)
    (proj_md / "src").mkdir(parents=True)
    (proj_md / "src" / "a.py").write_text("# @seihon: A-1\ndef f(): return 1\n", encoding="utf-8")
    doc_f = proj_md / "docs" / "spec.md"
    doc_f.write_text("## A-1\n", encoding="utf-8")
    assert ti.run_trace_build(proj_md)[1] == 0

    for variant in (
        "text `<!--\nlast`\n\n## A-1\n",
        "text ``<!--\n`mid`\nlast``\n\n## A-1\n",
    ):
        doc_f.write_text(variant, encoding="utf-8")
        rd, rcd = ti.run_trace_diff(proj_md)
        assert rcd == 0 and rd["impacted_ids"] == [] and rd["diagnostics"] == [], variant
        rb, rcb = ti.run_trace_build(proj_md, strict=True)
        assert rcb == 0 and rb["counts"]["definitions"] == 1 and rb["diagnostics"] == [], variant

    # B-23 対照: 閉じ記号のないバッククォート後に空行を挟んだ本物の HTML コメントは正常にマスクする
    decls_real, _ = ti.extract_doc_ids("unclosed `tick\n\n<!--\n## HIDDEN-1\n-->\n## A-1\n", "docs/spec.md")
    assert [d["id"] for d in decls_real] == ["A-1"]

    # B-24: W3C CSS Syntax §4.3.6 準拠で閉じ括弧直前に改行・空白を含む引用符なし url(...) を正常構築し、不正改行は拒否する
    css_cases = [
        ("css_file", ".css", "/* @seihon-file: A-1 */\na{background:url(icon.png\n)}\n", "/* @seihon-file: A-1 */\na{background:url(icon2.png\n)}\n"),
        ("css_range", ".css", "/* @seihon-start: A-1 */\na{background:url(icon.png\r\n  )}\n/* @seihon-end: A-1 */\n", "/* @seihon-start: A-1 */\na{background:url(icon2.png\r\n  )}\n/* @seihon-end: A-1 */\n"),
        ("html_file", ".html", "<!-- @seihon-file: A-1 -->\n<style>a{background:url(icon.png\n)}</style>\n", "<!-- @seihon-file: A-1 -->\n<style>a{background:url(icon2.png\n)}</style>\n"),
        ("html_range", ".html", "<!-- @seihon-start: A-1 -->\n<style>a{background:url(icon.png\n)}</style>\n<!-- @seihon-end: A-1 -->\n", "<!-- @seihon-start: A-1 -->\n<style>a{background:url(icon2.png\n)}</style>\n<!-- @seihon-end: A-1 -->\n"),
        ("htm_file", ".htm", "<!-- @seihon-file: A-1 -->\n<style>a{background:url(icon.png\n)}</style>\n", "<!-- @seihon-file: A-1 -->\n<style>a{background:url(icon2.png\n)}</style>\n"),
        ("htm_range", ".htm", "<!-- @seihon-start: A-1 -->\n<style>a{background:url(icon.png\n)}</style>\n<!-- @seihon-end: A-1 -->\n", "<!-- @seihon-start: A-1 -->\n<style>a{background:url(icon2.png\n)}</style>\n<!-- @seihon-end: A-1 -->\n"),
    ]
    for label, ext, v1, v2 in css_cases:
        proj = tmp_path / f"b24_{label}"
        (proj / "docs").mkdir(parents=True)
        (proj / "web").mkdir(parents=True)
        (proj / "docs" / "spec.md").write_text("# 仕様\n\n## A-1\n本文。\n", encoding="utf-8")
        cf = proj / "web" / f"p{ext}"
        cf.write_text(v1, encoding="utf-8")
        rb, rcb = ti.run_trace_build(proj)
        assert rcb == 0 and rb["counts"]["unparseable_files"] == 0 and rb["counts"]["bindings"] == 1, label
        cf.write_text(v2, encoding="utf-8")
        rd, rcd = ti.run_trace_diff(proj)
        assert rcd == 1 and rd["impacted_ids"] == ["A-1"], label
        assert any(c["change_type"] == "content_changed" for c in rd["changes"]), label

    # B-24 異常系: URL 途中の不正改行や閉じ括弧欠落は引き続き unparseable で拒否する
    for bad_css in (
        "/* @seihon-file: A-1 */\na{background:url(icon\n.png)}\n",
        "/* @seihon-file: A-1 */\na{background:url(icon.png\n;}\n",
    ):
        _, _, is_unp = ti.analyze_generic_file(bad_css, bad_css.encode("utf-8"), "bad.css", ".css")
        assert is_unp is True, bad_css


def test_audit_pass23_regressions_gfm_table_followed_by_pipe_heading_and_css_hex_escape(tmp_path):
    # B-25: 表直後に空行なしでパイプを含む見出し (`## A-1 | API`) が続いても表行に吸収せず重複宣言を検知する
    proj_t = tmp_path / "b25_table_heading"
    (proj_t / "docs").mkdir(parents=True)
    (proj_t / "src").mkdir(parents=True)
    (proj_t / "src" / "a.py").write_text("# @seihon: A-1\ndef f(): return 1\n", encoding="utf-8")
    doc_f = proj_t / "docs" / "a.md"
    doc_f.write_text("## A-1\n\n| key | value |\n| --- | --- |\n| foo | bar |\n", encoding="utf-8")
    assert ti.run_trace_build(proj_t, strict=True)[1] == 0
    idx_p = proj_t / ti.INDEX_REL_PATH
    good_idx = idx_p.read_bytes()

    doc_f.write_text("## A-1\n\n| key | value |\n| --- | --- |\n| foo | bar |\n## A-1 | API\n", encoding="utf-8")
    rb, rcb = ti.run_trace_build(proj_t, strict=True)
    assert rcb == 1 and rb["baseline_updated"] is False
    assert any(d["code"] == "duplicate_declaration" and d["severity"] == "error" for d in rb["diagnostics"])
    assert idx_p.read_bytes() == good_idx

    rd, rcd = ti.run_trace_diff(proj_t, strict=True, update_baseline=True)
    assert rcd == 1 and rd["baseline_updated"] is False
    assert any(d["code"] == "duplicate_declaration" and d["severity"] == "error" for d in rd["diagnostics"])
    assert idx_p.read_bytes() == good_idx

    # M-26: W3C CSS Syntax §4.3.7 の 1〜6 桁 16 進エスケープ＋任意終端空白1文字を 3 拡張子×両スコープで正常処理する
    css_hex_cases = [
        ("css_file", ".css", "/* @seihon-file: A-1 */\na{background:url(\\61 b.png)}\n", "/* @seihon-file: A-1 */\na{background:url(\\62 b.png)}\n"),
        ("css_range", ".css", "/* @seihon-start: A-1 */\na{background:url(\\000061\r\nb.png)}\n/* @seihon-end: A-1 */\n", "/* @seihon-start: A-1 */\na{background:url(\\000062\r\nb.png)}\n/* @seihon-end: A-1 */\n"),
        ("html_file", ".html", "<!-- @seihon-file: A-1 -->\n<style>a{background:url(\\61 b.png)}</style>\n", "<!-- @seihon-file: A-1 -->\n<style>a{background:url(\\62 b.png)}</style>\n"),
        ("html_range", ".html", "<!-- @seihon-start: A-1 -->\n<style>a{background:url(\\61 b.png)}</style>\n<!-- @seihon-end: A-1 -->\n", "<!-- @seihon-start: A-1 -->\n<style>a{background:url(\\62 b.png)}</style>\n<!-- @seihon-end: A-1 -->\n"),
        ("htm_file", ".htm", "<!-- @seihon-file: A-1 -->\n<style>a{background:url(\\61 b.png)}</style>\n", "<!-- @seihon-file: A-1 -->\n<style>a{background:url(\\62 b.png)}</style>\n"),
        ("htm_range", ".htm", "<!-- @seihon-start: A-1 -->\n<style>a{background:url(\\61 b.png)}</style>\n<!-- @seihon-end: A-1 -->\n", "<!-- @seihon-start: A-1 -->\n<style>a{background:url(\\62 b.png)}</style>\n<!-- @seihon-end: A-1 -->\n"),
    ]
    for label, ext, v1, v2 in css_hex_cases:
        proj = tmp_path / f"m26_{label}"
        (proj / "docs").mkdir(parents=True)
        (proj / "web").mkdir(parents=True)
        (proj / "docs" / "spec.md").write_text("# 仕様\n\n## A-1\n本文。\n", encoding="utf-8")
        cf = proj / "web" / f"p{ext}"
        cf.write_text(v1, encoding="utf-8")
        rb_c, rcb_c = ti.run_trace_build(proj, strict=True)
        assert rcb_c == 0 and rb_c["counts"]["unparseable_files"] == 0 and rb_c["counts"]["bindings"] == 1, label
        cf.write_text(v2, encoding="utf-8")
        rd_c, rcd_c = ti.run_trace_diff(proj)
        assert rcd_c == 1 and rd_c["impacted_ids"] == ["A-1"], label
        assert any(c["change_type"] == "content_changed" for c in rd_c["changes"]), label

    # M-26 異常系: 終端空白の後にさらに空白が続いて `)` でない場合は不正 URL として拒否する
    _, _, is_unp_double_ws = ti.analyze_generic_file(
        "/* @seihon-file: A-1 */\na{background:url(\\61  b.png)}\n", b"", "bad.css", ".css"
    )
    assert is_unp_double_ws is True


def test_pass24_gfm_short_table_row_and_yaml_flow_bracket_mismatch(tmp_path: Path) -> None:
    """B-26: GFM列不足本体行の重複宣言検知と M-27: YAML異種閉じ括弧の未閉鎖拒否を検証する。"""
    # B-26: 列不足行 `A-1` を表本体第1列として抽出し、重複宣言時に基準更新を拒否する
    p_b26 = tmp_path / "b26_short_row"
    (p_b26 / "docs").mkdir(parents=True)
    (p_b26 / "src").mkdir(parents=True)
    spec = p_b26 / "docs" / "spec.md"
    spec.write_text("| ID | name |\n|---|---|\nA-1 | one\n", encoding="utf-8")
    (p_b26 / "src" / "app.py").write_text("# @seihon: A-1\ndef f():\n    return 1\n", encoding="utf-8")

    rb, rcb = ti.run_trace_build(p_b26, strict=True)
    assert rcb == 0 and rb["counts"]["definitions"] == 1
    idx_path = p_b26 / ".seihon" / "trace-index.json"
    good_idx = idx_path.read_bytes()

    spec.write_text("| ID | name |\n|---|---|\nA-1 | one\nA-1\n", encoding="utf-8")
    rd, rcd = ti.run_trace_diff(p_b26, update_baseline=True)
    assert rcd == 1 and rd["baseline_updated"] is False
    assert any(d["code"] == "duplicate_declaration" for d in rd["diagnostics"])
    assert idx_path.read_bytes() == good_idx

    rb2, rcb2 = ti.run_trace_build(p_b26, strict=True)
    assert rcb2 == 1 and rb2["baseline_updated"] is False
    assert any(d["code"] == "duplicate_declaration" for d in rb2["diagnostics"])
    assert idx_path.read_bytes() == good_idx

    # B-26 対照: 表直後のリスト・テーマ区切り・見出し・引用は表を終了する
    spec.write_text(
        "| ID | name |\n|---|---|\nA-1 | one\n- A-1\n---\n> A-1\n## B-1 | API\n",
        encoding="utf-8",
    )
    decls, refs = ti.extract_doc_ids(spec.read_text(encoding="utf-8"), "docs/spec.md")
    assert [(d["id"], d["kind"]) for d in decls] == [("A-1", "table"), ("B-1", "heading")]
    assert [r["id"] for r in refs] == ["A-1", "A-1"]

    # Layer 2B の YAML は構文依存生範囲として、任意の変更（フロー変更・インデント変更・別行ブロックスカラー変更）を確実に検知する
    for ext in (".yaml", ".yml"):
        proj_ok = tmp_path / f"l2b_yaml_basic_{ext[1:]}"
        (proj_ok / "docs").mkdir(parents=True)
        (proj_ok / "cfg").mkdir(parents=True)
        (proj_ok / "docs" / "spec.md").write_text("# 仕様\n\n## A-1\n本文。\n", encoding="utf-8")
        yf_ok = proj_ok / "cfg" / f"ok{ext}"
        yf_ok.write_text(
            "# @seihon-file: A-1\nurl: https://example.com/{id}\nplain: 1}\nflow: [1, {a: 2}]\n",
            encoding="utf-8",
        )
        rb_ok, rcb_ok = ti.run_trace_build(proj_ok, strict=True)
        assert rcb_ok == 0 and rb_ok["counts"]["unparseable_files"] == 0, ext
        yf_ok.write_text(
            "# @seihon-file: A-1\nurl: https://example.com/{user_id}\nplain: 1}\nflow: [1, {a: 2}]\n",
            encoding="utf-8",
        )
        rd_ok, rcd_ok = ti.run_trace_diff(proj_ok)
        assert rcd_ok == 1 and any(c["change_type"] == "content_changed" for c in rd_ok["changes"]), ext


def test_pass25_gfm_empty_cell_row_and_yaml_layer2b_multiline_and_indented_block(tmp_path: Path) -> None:
    """B-27: GFM表内の空セル行継続による重複宣言検知と、YAML Layer 2B移管後の M-29残存・M-31 回帰を検証する。"""
    # B-27: 空セル行・ハイフンセル行・区切り形行を挟んでも表本体を継続し、重複宣言で基準更新を拒否する
    for label, mid_row in (
        ("empty_cells", "| | |"),
        ("dash_cells", "| - | - |"),
        ("sep_like", "|---|---|"),
    ):
        proj = tmp_path / f"b27_{label}"
        (proj / "docs").mkdir(parents=True)
        (proj / "src").mkdir(parents=True)
        spec = proj / "docs" / "spec.md"
        spec.write_text("ID | Title\n---|---\nA-1 | Alpha\n", encoding="utf-8")
        (proj / "src" / "app.py").write_text("# @seihon: A-1\ndef f():\n    return 1\n", encoding="utf-8")

        rb, rcb = ti.run_trace_build(proj, strict=True)
        assert rcb == 0 and rb["counts"]["definitions"] == 1, label
        idx_p = proj / ".seihon" / "trace-index.json"
        good_idx = idx_p.read_bytes()

        spec.write_text(f"ID | Title\n---|---\nA-1 | Alpha\n{mid_row}\nA-1 | Second\n", encoding="utf-8")
        rd, rcd = ti.run_trace_diff(proj, update_baseline=True)
        assert rcd == 1 and rd["baseline_updated"] is False, label
        assert any(d["code"] == "duplicate_declaration" for d in rd["diagnostics"]), label
        assert idx_p.read_bytes() == good_idx, label

        rb2, rcb2 = ti.run_trace_build(proj, strict=True)
        assert rcb2 == 1 and rb2["baseline_updated"] is False, label
        assert any(d["code"] == "duplicate_declaration" for d in rb2["diagnostics"]), label
        assert idx_p.read_bytes() == good_idx, label

    # M-29（単一行および複数行プレーンスカラー末尾 `>`/`|`）と B-28（暗黙インデント後アンカー）で
    # Layer 2B 移管後に正規アンカーが消失せず変更検知されることを .yaml / .yml 双方で検証する
    for ext in (".yaml", ".yml"):
        for label, v1, v2 in (
            (
                "implicit_block_then_anchor",
                "banner: |\n    hello\n  # @seihon-file: A-1\nx: 1\n",
                "banner: |\n    hello\n  # @seihon-file: A-1\nx: 2\n",
            ),
            (
                "plain_gt",
                "banner: shell >\n  # @seihon-file: A-1\nx: 1\n",
                "banner: shell >\n  # @seihon-file: A-1\nx: 2\n",
            ),
            (
                "plain_pipe",
                "banner: a | b |\n  # @seihon-file: A-1\nx: 1\n",
                "banner: a | b |\n  # @seihon-file: A-1\nx: 2\n",
            ),
            (
                "multiline_plain_gt",
                "banner: shell\n  >\n    # @seihon-file: A-1\nx: 1\n",
                "banner: shell\n  >\n    # @seihon-file: A-1\nx: 2\n",
            ),
            (
                "multiline_plain_pipe",
                "banner: shell\n  |\n    # @seihon-file: A-1\nx: 1\n",
                "banner: shell\n  |\n    # @seihon-file: A-1\nx: 2\n",
            ),
            (
                "m31_nextline_block_scalar",
                "# @seihon-file: A-1\nbanner:\n  |\n  # alpha\n  body\nx: 1\n",
                "# @seihon-file: A-1\nbanner:\n  |\n  # beta\n  body\nx: 1\n",
            ),
        ):
            proj = tmp_path / f"l2b_yaml_{ext[1:]}_{label}"
            (proj / "docs").mkdir(parents=True)
            (proj / "cfg").mkdir(parents=True)
            (proj / "docs" / "spec.md").write_text("# 仕様\n\n## A-1\n本文。\n", encoding="utf-8")
            yf = proj / "cfg" / f"app{ext}"
            yf.write_text(v1, encoding="utf-8")

            rb_y, rcb_y = ti.run_trace_build(proj, strict=True)
            assert rcb_y == 0 and rb_y["counts"]["bindings"] == 1 and rb_y["counts"]["errors"] == 0, (ext, label)

            yf.write_text(v2, encoding="utf-8")
            rd_y, rcd_y = ti.run_trace_diff(proj, update_baseline=True)
            assert rcd_y == 1 and rd_y["impacted_ids"] == ["A-1"] and rd_y["baseline_updated"] is True, (ext, label)
            assert any(c["change_type"] == "content_changed" for c in rd_y["changes"]), (ext, label)

    # Layer 2B 境界: 非UTF-8 YAML は引き続き unparseable 扱いとし、ECMAScript行終端・NEL混在行のマーカーは除外する
    proj_bin = tmp_path / "l2b_yaml_non_utf8"
    (proj_bin / "docs").mkdir(parents=True)
    (proj_bin / "cfg").mkdir(parents=True)
    (proj_bin / "docs" / "spec.md").write_text("# 仕様\n\n## A-1\n本文。\n", encoding="utf-8")
    (proj_bin / "cfg" / "bad.yaml").write_bytes(b"\xff\xfe# @seihon-file: A-1\nx: 1\n")
    rb_bin, rcb_bin = ti.run_trace_build(proj_bin, strict=True)
    assert rcb_bin == 1 and rb_bin["counts"]["unparseable_files"] == 1

    b_nel, d_nel, u_nel = ti.analyze_generic_file(
        "# @seihon-file: A-1\u0085x: 1\n", b"", "nel.yaml", ".yaml"
    )
    assert u_nel is False and d_nel == [] and b_nel == []


def test_pass28_setext_empty_atx_headings_and_css_escaped_url_function(tmp_path: Path) -> None:
    """B-28（Setext H2・空ATX H2による重複宣言検知）と M-32（CSSエスケープurl関数保護）を検証する。"""
    # B-28 ケースA: Setext H2 見出しの重複宣言を拒否し基準索引を保持する
    for label, dup_doc in (
        ("setext_h2", "## A-1\n\nA-1 Example\n---\n"),
        (
            "empty_atx_h2_ends_trace",
            "## A-1\n\n## トレーサビリティ\n\n##\n\n| ID | 内容 |\n|---|---|\n| A-1 | x |\n",
        ),
        (
            "setext_h2_ends_trace",
            "## A-1\n\n## トレーサビリティ\n\n別節\n---\n\n| ID | 内容 |\n|---|---|\n| A-1 | x |\n",
        ),
    ):
        proj = tmp_path / f"b28_{label}"
        (proj / "docs").mkdir(parents=True)
        (proj / "src").mkdir(parents=True)
        doc_f = proj / "docs" / "doc.md"
        doc_f.write_text("## A-1\n", encoding="utf-8")
        (proj / "src" / "a.py").write_text("# @seihon: A-1\ndef f():\n    pass\n", encoding="utf-8")

        rb, rcb = ti.run_trace_build(proj, strict=True)
        assert rcb == 0 and rb["counts"]["definitions"] == 1, label
        idx_p = proj / ".seihon" / "trace-index.json"
        good_idx = idx_p.read_bytes()

        doc_f.write_text(dup_doc, encoding="utf-8")
        rd, rcd = ti.run_trace_diff(proj, strict=True, update_baseline=True)
        assert rcd == 1 and rd["baseline_updated"] is False, label
        assert any(d["code"] == "duplicate_declaration" for d in rd["diagnostics"]), label
        assert idx_p.read_bytes() == good_idx, label

        rb2, rcb2 = ti.run_trace_build(proj, strict=True)
        assert rcb2 == 1 and rb2["baseline_updated"] is False, label
        assert any(d["code"] == "duplicate_declaration" for d in rb2["diagnostics"]), label
        assert idx_p.read_bytes() == good_idx, label

    # B-28 対照: 引用・リスト・参照定義直後の `---` はテーマ区切りであり Setext 見出しにしない
    decls_ctrl, refs_ctrl = ti.extract_doc_ids(
        "## A-1\n\n> A-1\n---\n\n- A-1\n---\n\n[A-1]: https://example.org\n---\n",
        "docs/ctrl.md",
    )
    assert [(d["id"], d["kind"]) for d in decls_ctrl] == [("A-1", "heading")]
    assert [r["id"] for r in refs_ctrl] == ["A-1", "A-1"]

    # M-32: CSS エスケープ識別子（u\72l / \75\72\6c / \u\r\l / u\72 l）を url(...) として保護する
    for label, fn_expr in (
        ("hex_r", r"u\72l"),
        ("hex_r_ws", r"u\72 l"),
        ("all_hex", r"\75\72\6c"),
        ("non_hex_esc", r"\u\r\l"),
        ("upper_hex", r"U\52 L"),
    ):
        for ext, wrap_open, wrap_close in (
            (".css", "/* @seihon-file: A-1 */\n", ""),
            (".html", "<!-- @seihon-file: A-1 -->\n<style>\n", "</style>\n"),
        ):
            proj = tmp_path / f"m32_{label}_{ext[1:]}"
            (proj / "docs").mkdir(parents=True)
            (proj / "web").mkdir(parents=True)
            (proj / "docs" / "doc.md").write_text("## A-1\n", encoding="utf-8")
            cf = proj / "web" / f"a{ext}"
            cf.write_text(
                f"{wrap_open}a {{ background: {fn_expr}(https://example.org/a/*alpha*/b.png); }}\n{wrap_close}",
                encoding="utf-8",
            )
            rb_c, rcb_c = ti.run_trace_build(proj, strict=True)
            assert rcb_c == 0 and rb_c["counts"]["unparseable_files"] == 0, (label, ext)

            cf.write_text(
                f"{wrap_open}a {{ background: {fn_expr}(https://example.org/a/*beta*/b.png); }}\n{wrap_close}",
                encoding="utf-8",
            )
            rd_c, rcd_c = ti.run_trace_diff(proj, update_baseline=True)
            assert rcd_c == 1 and rd_c["impacted_ids"] == ["A-1"], (label, ext)
            assert any(c["change_type"] == "content_changed" for c in rd_c["changes"]), (label, ext)

    # M-32 異常系・対照: エスケープ済み url( の未閉鎖は unparseable、myurl( は通常コメント除去対象
    _, _, is_unp_esc = ti.analyze_generic_file(
        "/* @seihon-file: A-1 */\na { background: u\\72l(https://example.org/a.png; }\n",
        b"",
        "bad.css",
        ".css",
    )
    assert is_unp_esc is True
    b_my1, _, u_my1 = ti.analyze_generic_file(
        "/* @seihon-file: A-1 */\na { x: myurl(/*c1*/1); }\n", b"", "m.css", ".css"
    )
    b_my2, _, u_my2 = ti.analyze_generic_file(
        "/* @seihon-file: A-1 */\na { x: myurl(/*c2*/1); }\n", b"", "m.css", ".css"
    )
    assert not u_my1 and not u_my2 and b_my1[0]["shape_hash"] == b_my2[0]["shape_hash"]


def test_pass29_multiline_ref_def_hr_and_quoted_css_url_comment(tmp_path: Path) -> None:
    """B-28残存（複数行参照定義直後の水平線）と M-34（引用符付きCSS URLの文字列外コメント）を検証する。"""
    # B-28残存: 複数行リンク参照定義直後の `---` を水平線として扱い、トレーサビリティ節を誤終了しない
    for label, ref_block in (
        ("dest_nextline", "[ref]:\n  https://example.org\n---"),
        ("title_nextline", '[ref]: https://example.org\n  "Title"\n---'),
        ("multiline_title", '[ref]: https://example.org\n  "Line 1\n  Line 2"\n---'),
    ):
        proj = tmp_path / f"b28_ref_{label}"
        (proj / "docs").mkdir(parents=True)
        (proj / "src").mkdir(parents=True)
        (proj / "src" / "a.py").write_text("# @seihon: A-1\ndef f():\n    pass\n", encoding="utf-8")
        (proj / "docs" / "doc.md").write_text(
            f"## A-1\n\n## トレーサビリティ\n\n{ref_block}\n\n| ID | 内容 |\n|---|---|\n| A-1 | x |\n",
            encoding="utf-8",
        )
        rb, rcb = ti.run_trace_build(proj, strict=True)
        assert rcb == 0 and rb["counts"]["definitions"] == 1 and rb["diagnostics"] == [], label

    # M-34: 引用符付き CSS URL（url / u\72l）の文字列終了後コメントを cosmetic 扱いとする
    for fn_expr in ("url", r"u\72l"):
        for ext, w_open, w_close in (
            (".css", "/* @seihon-file: A-1 */\n", ""),
        ):
            proj = tmp_path / f"m34_{fn_expr.replace(chr(92), '_')}_{ext[1:]}"
            (proj / "docs").mkdir(parents=True)
            (proj / "web").mkdir(parents=True)
            (proj / "docs" / "doc.md").write_text("## A-1\n", encoding="utf-8")
            cf = proj / "web" / f"a{ext}"
            cf.write_text(f'{w_open}a{{background:{fn_expr}("x.png")}}\n{w_close}', encoding="utf-8")
            rb_c, rcb_c = ti.run_trace_build(proj, strict=True)
            assert rcb_c == 0 and rb_c["counts"]["unparseable_files"] == 0, (fn_expr, ext)

            cf.write_text(f'{w_open}a{{background:{fn_expr}("x.png"/*note*/)}}\n{w_close}', encoding="utf-8")
            rd_c, rcd_c = ti.run_trace_diff(proj, strict=True, update_baseline=True)
            assert rcd_c == 0 and rd_c["impacted_ids"] == [] and rd_c["baseline_updated"] is True, (fn_expr, ext)

            # 文字列内容変更は引き続き content_changed として検知される
            cf.write_text(f'{w_open}a{{background:{fn_expr}("y.png"/*note*/)}}\n{w_close}', encoding="utf-8")
            rd_c2, rcd_c2 = ti.run_trace_diff(proj, strict=True)
            assert rcd_c2 == 1 and rd_c2["impacted_ids"] == ["A-1"], (fn_expr, ext)
            assert any(c["change_type"] == "content_changed" for c in rd_c2["changes"]), (fn_expr, ext)

    # M-34 異常系: 未閉コメント・未閉括弧は引き続き unparseable として拒否する
    for bad_css in (
        '/* @seihon-file: A-1 */\na{background:url("x.png"/*unclosed)}\n',
        '/* @seihon-file: A-1 */\na{background:url("x.png"/*ok*/}\n',
    ):
        _, _, is_unp = ti.analyze_generic_file(bad_css, b"", "bad.css", ".css")
        assert is_unp is True, bad_css


def test_pass30_python_cr_unicode_line_sep_and_gfm_trailing_pipe_only_table(tmp_path: Path) -> None:
    """B-29（CR改行Python）・M-35（Python内U+2028/FF）・M-36（左端パイプ省略GFM表）を検証する。"""
    # B-29: 単独 CR 改行の Python でもアンカー帰属と実装変更検知が正常動作する
    p_cr = tmp_path / "b29_py_cr"
    (p_cr / "docs").mkdir(parents=True)
    (p_cr / "src").mkdir(parents=True)
    (p_cr / "docs" / "spec.md").write_text("## R-1\n", encoding="utf-8")
    py_cr = p_cr / "src" / "x.py"
    py_cr.write_bytes(b"x=0\r# @seihon: R-1\rdef f(): return 1\r")

    rb_cr, rcb_cr = ti.run_trace_build(p_cr, strict=True)
    assert rcb_cr == 0 and rb_cr["counts"]["bindings"] == 1 and rb_cr["diagnostics"] == []

    py_cr.write_bytes(b"x=0\r# @seihon: R-1\rdef f(): return 2\r")
    rd_cr, rcd_cr = ti.run_trace_diff(p_cr, strict=True, update_baseline=True)
    assert rcd_cr == 1 and rd_cr["impacted_ids"] == ["R-1"] and rd_cr["baseline_updated"] is True
    assert any(c["change_type"] == "content_changed" for c in rd_cr["changes"])

    # M-35: Python 文字列中の U+2028・U+2029・フォームフィードで行番号がズレず正常帰属する
    for label, sep_ch in (("u2028", "\u2028"), ("u2029", "\u2029"), ("formfeed", "\x0c")):
        p_uni = tmp_path / f"m35_{label}"
        (p_uni / "docs").mkdir(parents=True)
        (p_uni / "src").mkdir(parents=True)
        (p_uni / "docs" / "spec.md").write_text("## R-1\n", encoding="utf-8")
        pf = p_uni / "src" / "x.py"
        pf.write_text(f's="a{sep_ch}b"\n# @seihon: R-1\n\ndef f(): return 1\n', encoding="utf-8")
        rb_u, rcb_u = ti.run_trace_build(p_uni, strict=True)
        assert rcb_u == 0 and rb_u["counts"]["bindings"] == 1 and rb_u["diagnostics"] == [], label
        pf.write_text(f's="a{sep_ch}b"\n# @seihon: R-1\n\ndef f(): return 2\n', encoding="utf-8")
        rd_u, rcd_u = ti.run_trace_diff(p_uni, strict=True)
        assert rcd_u == 1 and rd_u["impacted_ids"] == ["R-1"], label

    # M-36: 左端パイプを省略し右端パイプを残した GFM 定義表から ID 宣言を正常抽出する
    p_m36 = tmp_path / "m36_def_table"
    (p_m36 / "docs").mkdir(parents=True)
    (p_m36 / "src").mkdir(parents=True)
    (p_m36 / "docs" / "spec.md").write_text("ID | 内容 |\n|---|---|\n| R-1 | 内容 |\n", encoding="utf-8")
    (p_m36 / "src" / "x.py").write_text("# @seihon: R-1\ndef f(): return 1\n", encoding="utf-8")
    rb_m36, rcb_m36 = ti.run_trace_build(p_m36, strict=True)
    assert rcb_m36 == 0 and rb_m36["counts"]["definitions"] == 1 and rb_m36["diagnostics"] == []


def test_pass31_cpp_spliced_raw_string_and_html_style_no_fake_anchor(tmp_path: Path) -> None:
    """B-30（C++行継続付き生文字列接頭辞）と M-37（HTML <style>内の偽アンカー除外）を検証する。"""
    # B-30: `R\` + 改行 + `"(...)"` および `u8\` + 改行 + `R\` + 改行 + `"(...)"` の内容変更を確実に検知する
    for label, prefix in (
        ("r_splice", "R\\\n"),
        ("u8r_splice", "u\\\n8\\\nR\\\n"),
        ("lr_splice", "L\\\nR\\\n"),
    ):
        proj = tmp_path / f"b30_{label}"
        (proj / "docs").mkdir(parents=True)
        (proj / "src").mkdir(parents=True)
        (proj / "docs" / "a.md").write_text("## R-1\n", encoding="utf-8")
        cpp_f = proj / "src" / "x.cpp"
        cpp_f.write_text(
            f'// @seihon-file: R-1\nconst auto *s = {prefix}"(hello" // one )";\n',
            encoding="utf-8",
        )
        rb, rcb = ti.run_trace_build(proj, strict=True)
        assert rcb == 0 and rb["counts"]["bindings"] == 1 and rb["diagnostics"] == [], label

        cpp_f.write_text(
            f'// @seihon-file: R-1\nconst auto *s = {prefix}"(hello" // two )";\n',
            encoding="utf-8",
        )
        rd, rcd = ti.run_trace_diff(proj, strict=True, update_baseline=True)
        assert rcd == 1 and rd["impacted_ids"] == ["R-1"] and rd["baseline_updated"] is True, label
        assert any(c["change_type"] == "content_changed" for c in rd["changes"]), label

    # M-37: HTML `<style>` 内の CSS コメントはアンカー抽出せず、HTML 側正規アンカーのみを有効とする
    p_m37a = tmp_path / "m37_with_html_anchor"
    (p_m37a / "docs").mkdir(parents=True)
    (p_m37a / "web").mkdir(parents=True)
    (p_m37a / "docs" / "a.md").write_text("## R-1\n", encoding="utf-8")
    (p_m37a / "web" / "x.html").write_text(
        "<!-- @seihon-file: R-1 -->\n<style>/* @seihon: Z-9 */ body {color:red}</style>\n",
        encoding="utf-8",
    )
    rb_a, rcb_a = ti.run_trace_build(p_m37a, strict=True)
    assert rcb_a == 0 and rb_a["counts"]["bindings"] == 1 and rb_a["diagnostics"] == []

    # M-37 独立ケース: HTML 側にアンカーが無ければ `<style>` 内コメントで紐づけない
    p_m37b = tmp_path / "m37_style_only"
    (p_m37b / "docs").mkdir(parents=True)
    (p_m37b / "web").mkdir(parents=True)
    (p_m37b / "docs" / "a.md").write_text("## R-1\n", encoding="utf-8")
    (p_m37b / "web" / "x.html").write_text(
        "<style>/* @seihon-file: R-1 */ body {color:red}</style>\n",
        encoding="utf-8",
    )
    rb_b, rcb_b = ti.run_trace_build(p_m37b, strict=True)
    assert rcb_b == 0 and rb_b["counts"]["bindings"] == 0


def test_pass32_pg_multiline_escape_oversized_hash_and_cpp_double_bs_splice(tmp_path: Path) -> None:
    """B-31（PG複数行エスケープ文字列）・B-32（上限超過バイトハッシュ）・M-38（C++`\\\\`行継続）を検証する。"""
    # B-31: PostgreSQL §4.1.2.2 の複数行継続エスケープ文字列および SQLite バッククォート識別子の変更を検知する
    p_sql = tmp_path / "b31_sql"
    (p_sql / "docs").mkdir(parents=True)
    (p_sql / "sql").mkdir(parents=True)
    (p_sql / "docs" / "spec.md").write_text("## R-1 Title\n", encoding="utf-8")
    sql_f = p_sql / "sql" / "a.sql"
    sql_f.write_text("-- @seihon-file: R-1\nSELECT E'abc'\n'def\\' -- one';\n", encoding="utf-8")
    assert ti.run_trace_build(p_sql, strict=True)[1] == 0
    sql_f.write_text("-- @seihon-file: R-1\nSELECT E'abc'\n'def\\' -- two';\n", encoding="utf-8")
    rd_s, rcd_s = ti.run_trace_diff(p_sql, strict=True, update_baseline=True)
    assert rcd_s == 1 and rd_s["impacted_ids"] == ["R-1"] and rd_s["baseline_updated"] is True
    assert any(c["change_type"] == "content_changed" for c in rd_s["changes"])

    # 補足観測: SQLite/MySQL バッククォート識別子内の `--` 文字列変更も検知する
    sql_f.write_text("-- @seihon-file: R-1\nSELECT 1 AS `x -- one`;\n", encoding="utf-8")
    assert ti.run_trace_build(p_sql, strict=True)[1] == 0
    sql_f.write_text("-- @seihon-file: R-1\nSELECT 1 AS `x -- two`;\n", encoding="utf-8")
    rd_bq, rcd_bq = ti.run_trace_diff(p_sql, strict=True)
    assert rcd_bq == 1 and rd_bq["impacted_ids"] == ["R-1"]

    # B-32: 10 MiB 超過ファイルの変更を Git 未初期化でもストリーミング SHA-256 で unparseable 影響あり検知する
    p_big = tmp_path / "b32_oversized"
    (p_big / "docs").mkdir(parents=True)
    (p_big / "src").mkdir(parents=True)
    (p_big / "docs" / "spec.md").write_text("## R-1\n", encoding="utf-8")
    big_f = p_big / "src" / "a.js"
    pad = b"a" * 10485760
    big_f.write_bytes(b"// @seihon-file: R-1\nconst x = 1;\n//" + pad)
    rb_big, rcb_big = ti.run_trace_build(p_big, strict=True, allow_unparseable=True)
    assert rcb_big == 0 and rb_big["counts"]["unparseable_files"] == 1
    big_f.write_bytes(b"// @seihon-file: R-1\nconst x = 2;\n//" + pad)
    rd_big, rcd_big = ti.run_trace_diff(p_big, strict=True, update_baseline=True)
    assert rcd_big == 1 and rd_big["status"] == "impacted" and rd_big["baseline_updated"] is False
    assert any(c["change_type"] == "unparseable" and c["path"] == "src/a.js" for c in rd_big["changes"])

    # M-38: C++ 通常文字列末尾の `\\` + 改行（Phase 2 行継続後に 1 文字目 `\` が次行 `"` をエスケープ）を正常処理する
    p_cpp = tmp_path / "m38_cpp_bs"
    (p_cpp / "docs").mkdir(parents=True)
    (p_cpp / "src").mkdir(parents=True)
    (p_cpp / "docs" / "spec.md").write_text("## R-1\n", encoding="utf-8")
    cpp_f = p_cpp / "src" / "a.cpp"
    cpp_f.write_text('// @seihon-file: R-1\nconst char *s = "hello\\\\\n" // one ";\n', encoding="utf-8")
    rb_c, rcb_c = ti.run_trace_build(p_cpp, strict=True)
    assert rcb_c == 0 and rb_c["counts"]["unparseable_files"] == 0 and rb_c["counts"]["bindings"] == 1
    cpp_f.write_text('// @seihon-file: R-1\nconst char *s = "hello\\\\\n" // two ";\n', encoding="utf-8")
    rd_c, rcd_c = ti.run_trace_diff(p_cpp, strict=True, update_baseline=True)
    assert rcd_c == 1 and rd_c["impacted_ids"] == ["R-1"] and rd_c["baseline_updated"] is True
    assert any(c["change_type"] == "content_changed" for c in rd_c["changes"])


def test_audit_pass33_regressions_sql_layer2b_and_unparseable_transitions(tmp_path):
    """B-33（SQL方言のLayer 2B移管）とB-34（解析不能ファイルの正常化・消失遷移）を検証する。"""
    # B-33: SQLite 角括弧識別子および MySQL 通常文字列エスケープの変更を content_changed で検知する
    p_sql = tmp_path / "b33_sql"
    (p_sql / "docs").mkdir(parents=True)
    (p_sql / "sql").mkdir(parents=True)
    (p_sql / "docs" / "spec.md").write_text("## R-1 Title\n", encoding="utf-8")
    sql_f = p_sql / "sql" / "a.sql"

    for before, after in (
        ("-- @seihon-file: R-1\nSELECT 1 AS [x -- one];\n", "-- @seihon-file: R-1\nSELECT 1 AS [x -- two];\n"),
        ("-- @seihon-file: R-1\nSELECT 'it\\'s -- one';\n", "-- @seihon-file: R-1\nSELECT 'it\\'s -- two';\n"),
        ("/* @seihon-file: R-1 */\nSELECT q'[foo -- one]';\n", "/* @seihon-file: R-1 */\nSELECT q'[foo -- two]';\n"),
    ):
        sql_f.write_text(before, encoding="utf-8")
        rb, rcb = ti.run_trace_build(p_sql, strict=True)
        assert rcb == 0 and rb["counts"]["unparseable_files"] == 0 and rb["counts"]["bindings"] == 1
        sql_f.write_text(after, encoding="utf-8")
        rd, rcd = ti.run_trace_diff(p_sql, strict=True, update_baseline=True)
        assert rcd == 1 and rd["status"] == "impacted" and rd["impacted_ids"] == ["R-1"]
        assert any(c["change_type"] == "content_changed" for c in rd["changes"])

    # B-34: 基準側でのみ解析不能だったファイルの正常化・削除・上限超過解消を影響ありで検知する
    # 1) 非UTF-8 → 正常UTF-8（アンカーなし）
    p_u1 = tmp_path / "b34_recover"
    (p_u1 / "docs").mkdir(parents=True)
    (p_u1 / "src").mkdir(parents=True)
    (p_u1 / "docs" / "spec.md").write_text("## R-1\n", encoding="utf-8")
    js1 = p_u1 / "src" / "a.js"
    js1.write_bytes(b"// @seihon-file: R-1\n\xff")
    assert ti.run_trace_build(p_u1, strict=True, allow_unparseable=True)[1] == 0
    js1.write_text("const x = 2;\n", encoding="utf-8")
    rd1, rcd1 = ti.run_trace_diff(p_u1, strict=True, update_baseline=True)
    assert rcd1 == 1 and rd1["status"] == "impacted" and rd1["baseline_updated"] is True
    assert any(
        c["change_type"] == "content_changed"
        and c["path"] == "src/a.js"
        and c.get("transition") == "recovered_from_unparseable"
        for c in rd1["changes"]
    )
    # 更新後の再実行は unchanged
    rd1_next, rcd1_next = ti.run_trace_diff(p_u1, strict=True)
    assert rcd1_next == 0 and rd1_next["status"] == "unchanged"

    # 2) 非UTF-8 → 削除
    p_u2 = tmp_path / "b34_delete"
    (p_u2 / "docs").mkdir(parents=True)
    (p_u2 / "src").mkdir(parents=True)
    (p_u2 / "docs" / "spec.md").write_text("## R-1\n", encoding="utf-8")
    js2 = p_u2 / "src" / "a.js"
    js2.write_bytes(b"// @seihon-file: R-1\n\xff")
    assert ti.run_trace_build(p_u2, strict=True, allow_unparseable=True)[1] == 0
    js2.unlink()
    rd2, rcd2 = ti.run_trace_diff(p_u2, strict=True, update_baseline=True)
    assert rcd2 == 1 and rd2["status"] == "impacted" and rd2["baseline_updated"] is True
    assert any(
        c["change_type"] == "deleted"
        and c["path"] == "src/a.js"
        and c.get("transition") == "deleted_unparseable"
        for c in rd2["changes"]
    )

    # 3) 10 MiB 超過 → 正常小容量ファイル
    p_u3 = tmp_path / "b34_oversized_recover"
    (p_u3 / "docs").mkdir(parents=True)
    (p_u3 / "src").mkdir(parents=True)
    (p_u3 / "docs" / "spec.md").write_text("## R-1\n", encoding="utf-8")
    js3 = p_u3 / "src" / "a.js"
    js3.write_bytes(b"// @seihon-file: R-1\nconst x = 1;\n//" + b"a" * 10485760)
    assert ti.run_trace_build(p_u3, strict=True, allow_unparseable=True)[1] == 0
    js3.write_text("const x = 2;\n", encoding="utf-8")
    rd3, rcd3 = ti.run_trace_diff(p_u3, strict=True, update_baseline=True)
    assert rcd3 == 1 and rd3["status"] == "impacted" and rd3["baseline_updated"] is True
    assert any(c["change_type"] == "content_changed" and c["path"] == "src/a.js" for c in rd3["changes"])

    # 4) 基準側 byte_hash 欠落状態からの正常化・削除でも unchanged にしない
    p_u4 = tmp_path / "b34_missing_hash"
    (p_u4 / "docs").mkdir(parents=True)
    (p_u4 / "src").mkdir(parents=True)
    (p_u4 / "docs" / "spec.md").write_text("## R-1\n", encoding="utf-8")
    js4 = p_u4 / "src" / "a.js"
    js4.write_bytes(b"\xff")
    assert ti.run_trace_build(p_u4, strict=True, allow_unparseable=True)[1] == 0
    idx_file = p_u4 / ".seihon" / "trace-index.json"
    idx_data = json.loads(idx_file.read_text(encoding="utf-8"))
    idx_data["unparseable_files"]["src/a.js"]["byte_hash"] = ""
    idx_file.write_text(json.dumps(idx_data), encoding="utf-8")
    js4.write_text("const x = 2;\n", encoding="utf-8")
    rd4, rcd4 = ti.run_trace_diff(p_u4, strict=True)
    assert rcd4 == 1 and rd4["status"] == "impacted"


def test_audit_pass34_regressions_multiline_empty_end_python_decorators_and_fifo(tmp_path):
    """M-39（複数行コメント内空ID終了）・M-40（複数デコレータ間アンカー）・M-41（FIFO非ブロッキング拒否）を検証する。"""
    # M-39: Layer 2A の複数行ブロックコメントおよびXMLコメント内の空ID `@seihon-end:` を unmatched_end_marker で拒否する
    for fname, content in (
        ("X.java", "/*\n * @seihon-end:\n */\nclass X {}\n"),
        ("y.go", "/*\n * @seihon-end\n */\npackage y\n"),
        ("z.xml", "<!--\n  @seihon-end:\n-->\n<root>ok</root>\n"),
    ):
        p_m39 = tmp_path / f"m39_{fname.replace('.', '_')}"
        (p_m39 / "docs").mkdir(parents=True)
        (p_m39 / "src").mkdir(parents=True)
        (p_m39 / "docs" / "spec.md").write_text("## R-1\n", encoding="utf-8")
        (p_m39 / "src" / fname).write_text(content, encoding="utf-8")
        rb, rcb = ti.run_trace_build(p_m39, strict=True)
        assert rcb == 1 and rb["baseline_updated"] is False, fname
        assert any(d["code"] == "unmatched_end_marker" and d["severity"] == "error" for d in rb["diagnostics"]), fname

    # M-40: Python 複数デコレータ（複数行引数を含む）の間に置いた `@seihon:` が直後シンボルへ帰属する
    p_m40 = tmp_path / "m40_py_dec"
    (p_m40 / "docs").mkdir(parents=True)
    (p_m40 / "src").mkdir(parents=True)
    (p_m40 / "docs" / "spec.md").write_text("## R-1\n", encoding="utf-8")
    (p_m40 / "src" / "x.py").write_text(
        "@outer\n"
        "# @seihon: R-1\n"
        "@inner(\n"
        "    1,\n"
        ")\n"
        "def f():\n"
        "    return 1\n",
        encoding="utf-8",
    )
    rb40, rcb40 = ti.run_trace_build(p_m40, strict=True)
    assert rcb40 == 0 and rb40["baseline_updated"] is True and rb40["counts"]["bindings"] == 1

    # M-41: 固定JSONパスが FIFO の場合にブロックせず即座に終了コード2＋単一JSONで失敗する
    if hasattr(os, "mkfifo"):
        p_fifo1 = tmp_path / "m41_fifo_index"
        (p_fifo1 / ".seihon").mkdir(parents=True)
        (p_fifo1 / "docs").mkdir(parents=True)
        (p_fifo1 / "docs" / "spec.md").write_text("## R-1\n", encoding="utf-8")
        os.mkfifo(p_fifo1 / ".seihon" / "trace-index.json")
        proc1 = subprocess.run(
            [sys.executable, str(CLI_SCRIPT), "trace", "diff", str(p_fifo1), "--json", "--strict"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        assert proc1.returncode == 2
        d1 = json.loads(proc1.stdout)
        assert d1["status"] == "baseline_incompatible" and d1["baseline_updated"] is False

        p_fifo2 = tmp_path / "m41_fifo_ext"
        (p_fifo2 / ".seihon").mkdir(parents=True)
        (p_fifo2 / "docs").mkdir(parents=True)
        (p_fifo2 / "docs" / "spec.md").write_text("## R-1\n", encoding="utf-8")
        os.mkfifo(p_fifo2 / ".seihon" / "external-links.json")
        proc2 = subprocess.run(
            [sys.executable, str(CLI_SCRIPT), "trace", "build", str(p_fifo2), "--json", "--strict"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        assert proc2.returncode == 2
        d2 = json.loads(proc2.stdout)
        assert d2["status"] == "error" and d2["baseline_updated"] is False


def test_audit_pass35_regressions_c_stringizing_comment_and_python_nested_paren_decorator(tmp_path):
    """MAJOR-35-01（Cマクロ文字列化のコメント空白）とMAJOR-35-02（多重括弧デコレータ）を検証する。"""
    p_c = tmp_path / "m35_01_c_str"
    (p_c / "docs").mkdir(parents=True)
    (p_c / "src").mkdir(parents=True)
    (p_c / "docs" / "spec.md").write_text("## R-1\n", encoding="utf-8")
    c_f = p_c / "src" / "a.c"
    c_f.write_text("// @seihon-file: R-1\n#define STR(x) #x\nconst char *s = STR(a/**/+b);\n", encoding="utf-8")
    assert ti.run_trace_build(p_c, strict=True)[1] == 0
    # C/C++ は Layer 2B（生範囲ハッシュ）のため、マクロ内コメント変更も安全側 content_changed として検知する
    c_f.write_text("// @seihon-file: R-1\n#define STR(x) #x\nconst char *s = STR(a/*note*/+b);\n", encoding="utf-8")
    rd_c1, rcd_c1 = ti.run_trace_diff(p_c, strict=True, update_baseline=True)
    assert rcd_c1 == 1 and rd_c1["status"] == "impacted" and rd_c1["impacted_ids"] == ["R-1"]
    c_f.write_text("// @seihon-file: R-1\n#define STR(x) #x\nconst char *s = STR(a+b);\n", encoding="utf-8")
    rd_chg, rcd_chg = ti.run_trace_diff(p_c, strict=True, update_baseline=True)
    assert rcd_chg == 1 and rd_chg["status"] == "impacted" and rd_chg["impacted_ids"] == ["R-1"]
    assert any(c["change_type"] == "content_changed" for c in rd_chg["changes"])

    p_py = tmp_path / "m35_02_py_dec"
    (p_py / "docs").mkdir(parents=True)
    (p_py / "src").mkdir(parents=True)
    (p_py / "docs" / "spec.md").write_text("## R-1\n", encoding="utf-8")
    (p_py / "src" / "a.py").write_text(
        "@outer\n"
        "# @seihon: R-1\n"
        "@(\n"
        "    (\n"
        "        inner\n"
        "    )\n"
        ")\n"
        "def f():\n"
        "    return 1\n",
        encoding="utf-8",
    )
    rb_py, rcb_py = ti.run_trace_build(p_py, strict=True)
    assert rcb_py == 0 and rb_py["baseline_updated"] is True and rb_py["counts"]["bindings"] == 1


def test_audit_pass36_regressions_markdown_container_fences(tmp_path):
    """MAJOR-36-01（リスト・引用コンテナ内のコードフェンス）の偽宣言除外と後続宣言検知を検証する。"""
    cases = [
        ("list_tilde", "- ~~~md\n  ## R-1\n  ~~~\n\n## R-2\n"),
        ("list_backtick", "- ```md\n  ## R-1\n  ```\n\n## R-2\n"),
        ("ordered_list", "1. ```md\n   ## R-1\n   ```\n\n## R-2\n"),
        ("blockquote", "> ```md\n> ## R-1\n> ```\n\n## R-2\n"),
        ("nested_list_quote", "- > ~~~md\n  > ## R-1\n  > ~~~\n\n## R-2\n"),
        ("list_unclosed_exit", "- ~~~md\n  ## R-1\n\n## R-2\n"),
        ("list_next_line_fence", "- item\n  ```md\n  ## R-1\n  ```\n\n## R-2\n"),
        ("list_tab_indent", "-\t```md\n\t## R-1\n\t```\n\n## R-2\n"),
    ]
    for label, content in cases:
        proj = tmp_path / f"m36_{label}"
        proj.mkdir(parents=True)
        doc = proj / "x.md"
        doc.write_text(content, encoding="utf-8")
        rb, rcb = ti.run_trace_build(proj, strict=True)
        assert rcb == 0 and rb["counts"]["definitions"] == 1, (label, rb)
        unlinked_ids = [d["id"] for d in rb["diagnostics"] if d["code"] == "unlinked_definition"]
        assert unlinked_ids == ["R-2"], (label, unlinked_ids)

        doc.write_text(content.replace("## R-2", "## R-3"), encoding="utf-8")
        rd, rcd = ti.run_trace_diff(proj, strict=True)
        assert rcd == 1 and rd["status"] == "impacted" and rd["impacted_ids"] == ["R-2", "R-3"], (label, rd)
        ctypes = {(c["change_type"], tuple(c["ids"])) for c in rd["changes"]}
        assert ("deleted", ("R-2",)) in ctypes and ("added", ("R-3",)) in ctypes, (label, ctypes)


def test_audit_pass37_regressions_lazy_list_tab_fence_backtick_and_blockquote_heading(tmp_path):
    """第37巡の残存A〜C（字下げ省略継続・タブ字下げフェンス・先行未閉バッククォート）とMAJOR-37-01（引用内見出し）を検証する。"""
    cases = [
        ("lazy_list_fence", "- item\ncontinued\n  ~~~md\n  ## R-1\n\n## R-2\n"),
        ("tab_close_fence", "- ~~~md\n  ## R-1\n  \t~~~\n  ## R-2\n"),
        ("tab_open_fence", "- item\n  \t~~~md\n  ## R-1\n  ~~~\n\n## R-2\n"),
        ("unmatched_backticks_before_list", "Example ```\n- ```md\n  ## R-1\n  ```\n\n## R-2\n"),
        ("blockquote_heading", "> ## R-2\n"),
        ("nested_blockquote_heading", "> > ## R-2\n"),
        ("list_heading", "- ## R-2\n"),
    ]
    for label, content in cases:
        proj = tmp_path / f"m37_{label}"
        proj.mkdir(parents=True)
        doc = proj / "x.md"
        doc.write_text(content, encoding="utf-8")
        rb, rcb = ti.run_trace_build(proj, strict=True)
        assert rcb == 0 and rb["counts"]["definitions"] == 1 and rb["counts"]["references"] == 0, (label, rb)
        unlinked_ids = [d["id"] for d in rb["diagnostics"] if d["code"] == "unlinked_definition"]
        assert unlinked_ids == ["R-2"], (label, unlinked_ids)

        doc.write_text(content.replace("R-2", "R-3"), encoding="utf-8")
        rd, rcd = ti.run_trace_diff(proj, strict=True)
        assert rcd == 1 and rd["status"] == "impacted" and rd["impacted_ids"] == ["R-2", "R-3"], (label, rd)


        ctypes = {(c["change_type"], tuple(c["ids"])) for c in rd["changes"]}
        assert ("deleted", ("R-2",)) in ctypes and ("added", ("R-3",)) in ctypes, (label, ctypes)

    # 対照: リスト直後の `---` はコンテナが異なるため Setext 見出しへ誤認しない
    p_sep = tmp_path / "m37_list_hr"
    p_sep.mkdir(parents=True)
    (p_sep / "x.md").write_text("- R-2\n---\n", encoding="utf-8")
    rb_sep, _ = ti.run_trace_build(p_sep)
    assert rb_sep["counts"]["definitions"] == 0


def test_audit_pass38_regressions_setext_list_indented_code_link_ref_and_table_header(tmp_path):
    """MAJOR-38-01〜04（Setext単一`-`・段落内`2.`非リスト・4桁字下げ`<!--`・越境リンク参照定義・表ヘッダID）を検証する。"""
    # MAJOR-38-01A/B, MAJOR-38-02, MAJOR-38-03: 正規 H2 宣言 R-2 が消失せず R-2 -> R-3 の差分を検知する
    for label, content in (
        ("setext_single_dash", "R-2\n-\n"),
        ("blockquote_setext_dash", "> R-2\n> -\n"),
        ("para_ordered_2_no_list", "Intro\n2. ~~~md\n   ## R-2\n"),
        ("indented_code_html_comment", "    <!--\n\n## R-2\n"),
        ("cross_container_link_ref", "> [x\n## R-2\ny]: foo\n"),
        ("same_container_heading_in_link_ref", "[x\n## R-2\ny]: foo\n"),
    ):
        proj = tmp_path / f"m38_{label}"
        proj.mkdir(parents=True)
        doc = proj / "x.md"
        doc.write_text(content, encoding="utf-8")
        rb, rcb = ti.run_trace_build(proj, strict=True)
        assert rcb == 0 and rb["counts"]["definitions"] == 1 and rb["counts"]["references"] == 0, (label, rb)
        unlinked_ids = [d["id"] for d in rb["diagnostics"] if d["code"] == "unlinked_definition"]
        assert unlinked_ids == ["R-2"], (label, unlinked_ids)

        doc.write_text(content.replace("R-2", "R-3"), encoding="utf-8")
        rd, rcd = ti.run_trace_diff(proj, strict=True)
        assert rcd == 1 and rd["status"] == "impacted" and rd["impacted_ids"] == ["R-2", "R-3"], (label, rd)


        ctypes = {(c["change_type"], tuple(c["ids"])) for c in rd["changes"]}
        assert ("deleted", ("R-2",)) in ctypes and ("added", ("R-3",)) in ctypes, (label, ctypes)

    # MAJOR-38-04: トレーサビリティ表ヘッダ内のIDも参照として抽出し strict で未宣言参照を検知する
    p_hdr = tmp_path / "m38_table_hdr"
    p_hdr.mkdir(parents=True)
    (p_hdr / "x.md").write_text("## トレーサビリティ\n\n| 要素 | R-2 |\n|---|---|\n| A | B |\n", encoding="utf-8")
    rb_h, rcb_h = ti.run_trace_build(p_hdr, strict=True)
    assert rcb_h == 1 and rb_h["counts"]["definitions"] == 0 and rb_h["counts"]["references"] == 1
    assert any(d["code"] == "undeclared_reference" and d["id"] == "R-2" for d in rb_h["diagnostics"])


def test_audit_pass39_regressions_link_title_html_block_quote_comment_and_heading_punct(tmp_path):
    """MAJOR-39-01〜03（リンクタイトル内`<!--`・HTMLブロック内フェンス・引用内`<!--`脱出・見出し句読点/括弧境界）を検証する。"""
    cases = [
        ("link_title_html_comment", '[x](url "<!--")\n\n## R-2\n'),
        ("unclosed_inline_comment", "Intro <!-- unclosed\n\n## R-2\n"),
        ("pre_html_block_fence", "<pre>\n~~~\n</pre>\n\n## R-2\n"),
        ("div_html_block_fence", "<div>\n~~~md\n</div>\n\n## R-2\n"),
        ("blockquote_comment_exit", "> <!--\n\n## R-2\n"),
        ("heading_dot_delim", "## R-2. Login\n"),
        ("heading_jp_bracket_delim", "## R-2【認証】\n"),
    ]
    for label, content in cases:
        proj = tmp_path / f"m39_{label}"
        proj.mkdir(parents=True)
        doc = proj / "x.md"
        doc.write_text(content, encoding="utf-8")
        rb, rcb = ti.run_trace_build(proj, strict=True)
        assert rcb == 0 and rb["counts"]["definitions"] == 1 and rb["counts"]["references"] == 0, (label, rb)
        unlinked_ids = [d["id"] for d in rb["diagnostics"] if d["code"] == "unlinked_definition"]
        assert unlinked_ids == ["R-2"], (label, unlinked_ids)

        doc.write_text(content.replace("R-2", "R-3"), encoding="utf-8")
        rd, rcd = ti.run_trace_diff(proj, strict=True)
        assert rcd == 1 and rd["status"] == "impacted" and rd["impacted_ids"] == ["R-2", "R-3"], (label, rd)


        ctypes = {(c["change_type"], tuple(c["ids"])) for c in rd["changes"]}
        assert ("deleted", ("R-2",)) in ctypes and ("added", ("R-3",)) in ctypes, (label, ctypes)

    # 対照: REQ-01-lower のような非ID連結語は引き続き見出し宣言から除外する
    decls_low, _ = ti.extract_doc_ids("## REQ-01-lower タイトル\n", "low.md")
    assert decls_low == []


def test_audit_pass40_regressions_html_type7_and_multiline_inline_comment_tail(tmp_path):
    """MAJOR-40-01（HTMLブロックType 7内フェンス）とMAJOR-40-02（複数行インラインコメント終了後残余）を検証する。"""
    for label, content in (
        ("html_type7_span", "<span>\n~~~\n</span>\n\n## R-2\n"),
        ("html_type7_img", '<img src="logo.png">\n~~~\n\n## R-2\n'),
        ("inline_comment_tail_tilde", "Intro <!-- comment\n--> ~~~\n\n## R-2\n"),
    ):
        proj = tmp_path / f"m40_{label}"
        proj.mkdir(parents=True)
        doc = proj / "a.md"
        doc.write_text(content, encoding="utf-8")
        rb, rcb = ti.run_trace_build(proj, strict=True)
        assert rcb == 0 and rb["counts"]["definitions"] == 1 and rb["counts"]["references"] == 0, (label, rb)
        doc.write_text(content.replace("R-2", "R-3"), encoding="utf-8")
        rd, rcd = ti.run_trace_diff(proj, strict=True)
        assert rcd == 1 and rd["status"] == "impacted" and rd["impacted_ids"] == ["R-2", "R-3"], (label, rd)



    # MAJOR-40-02 逆方向: インラインコメント終了直後の `## R-2` は見出し宣言にせず地の文参照として扱う
    p_rev = tmp_path / "m40_inline_tail_heading"
    p_rev.mkdir(parents=True)
    (p_rev / "a.md").write_text("Intro <!-- comment\n--> ## R-2\n", encoding="utf-8")
    rb_rev, rcb_rev = ti.run_trace_build(p_rev)
    assert rcb_rev == 0 and rb_rev["counts"]["definitions"] == 0 and rb_rev["counts"]["references"] == 1


def test_audit_pass41_regressions_inline_comment_setext_and_link_ref_before_html_type7(tmp_path):
    """MAJOR-41-01（複数行インラインコメント付きSetext H2）とMAJOR-41-02（リンク参照定義直後のHTML Type 7）を検証する。"""
    cases = [
        ("setext_inline_comment_bare_close", "R-2 <!-- comment\n-->\n---\n"),
        ("setext_inline_comment_multiline", "R-2 <!-- comment\nmore\n--> title\n---\n"),
        ("link_ref_before_html_type7", "[foo]: /url\n<span>\n~~~\n\n## R-2\n"),
    ]
    for label, content in cases:
        proj = tmp_path / f"m41_{label}"
        proj.mkdir(parents=True)
        doc = proj / "a.md"
        doc.write_text(content, encoding="utf-8")
        rb, rcb = ti.run_trace_build(proj, strict=True)
        assert rcb == 0 and rb["counts"]["definitions"] == 1 and rb["counts"]["references"] == 0, (label, rb)
        doc.write_text(content.replace("R-2", "R-3"), encoding="utf-8")
        rd, rcd = ti.run_trace_diff(proj, strict=True)
        assert rcd == 1 and rd["status"] == "impacted" and rd["impacted_ids"] == ["R-2", "R-3"], (label, rd)


def test_audit_pass42_regressions_quote_comment_lazy_trace_scope_and_atx_single_line(tmp_path):
    """MAJOR-42-01（引用内複数行コメントの遅延継続Setext）・MAJOR-42-02（トレーサビリティ節内引用見出し）・MAJOR-42-03（単一行ATX見出しの未閉記号非跨ぎ）を検証する。"""
    # MAJOR-42-01 & MAJOR-42-03: 定義ID1件・参照0件、改名でimpacted検知
    def_cases = [
        ("quote_comment_lazy_setext", "> R-2 <!-- note\nmore\n> --> title\n> ---\n"),
        ("atx_unclosed_comment_then_setext", "## Example <!--\nR-2 -->\n---\n"),
        ("atx_unclosed_backtick_then_setext", "## Example `\nR-2 `\n---\n"),
    ]
    for label, content in def_cases:
        proj = tmp_path / f"m42_{label}"
        proj.mkdir(parents=True)
        doc = proj / "a.md"
        doc.write_text(content, encoding="utf-8")
        rb, rcb = ti.run_trace_build(proj, strict=True)
        assert rcb == 0 and rb["counts"]["definitions"] == 1 and rb["counts"]["references"] == 0, (label, rb)
        doc.write_text(content.replace("R-2", "R-3"), encoding="utf-8")
        rd, rcd = ti.run_trace_diff(proj, strict=True)
        assert rcd == 1 and rd["status"] == "impacted" and rd["impacted_ids"] == ["R-2", "R-3"], (label, rd)

    # MAJOR-42-02: トレーサビリティ節内の引用見出し `> ## 例` で節が閉じず、後続表が参照扱いになる
    proj_tr = tmp_path / "m42_trace_quote_heading"
    proj_tr.mkdir(parents=True)
    doc_tr = proj_tr / "a.md"
    doc_tr.write_text(
        "## R-2\n\n## トレーサビリティ\n\n> ## 例\n\n| ID | 内容 |\n|---|---|\n| R-2 | foo |\n",
        encoding="utf-8",
    )
    rb_tr, rcb_tr = ti.run_trace_build(proj_tr, strict=True)
    assert rcb_tr == 0 and rb_tr["counts"]["definitions"] == 1 and rb_tr["counts"]["references"] == 1, rb_tr
    assert not [d for d in rb_tr["diagnostics"] if d["code"] == "duplicate_definition"], rb_tr


def test_audit_pass43_regressions_gfm_table_cell_isolated_comments_and_ticks(tmp_path):
    """MAJOR-43-01（定義表セル間のHTMLコメント・バッククォート非越境と段落中断）を検証する。"""
    cases = [
        (
            "cross_row_comment",
            "| ID | 内容 |\n|---|---|\n| R-1 | <!-- |\n| R-2 | --> |\n",
            2,
            0,
        ),
        (
            "cross_row_comment_no_outer_pipe",
            "ID | 内容\n---|---\nR-1 | <!--\nR-2 | -->\n",
            2,
            0,
        ),
        (
            "cross_row_backtick",
            "| ID | 内容 |\n|---|---|\n| R-1 | ` |\n| R-2 | ` |\n",
            2,
            0,
        ),
        (
            "header_unclosed_comment",
            "| ID <!-- | 内容 |\n|---|---|\n| R-1 | ok |\n| R-2 | --> |\n",
            2,
            0,
        ),
        (
            "para_comment_interrupted_by_table",
            "Intro <!--\n| ID | 内容 |\n|---|---|\n| R-1 | ok |\n| R-2 | --> |\n",
            2,
            0,
        ),
        (
            "blockquote_table_cross_row_comment",
            "> | ID | 内容 |\n> |---|---|\n> | R-1 | <!-- |\n> | R-2 | --> |\n",
            2,
            0,
        ),
        (
            "same_cell_comment_still_masked",
            "| ID | 内容 |\n|---|---|\n| <!-- R-9 --> R-1 | ok |\n| R-2 | <!-- R-8 --> |\n",
            2,
            0,
        ),
    ]
    for label, content, exp_defs, exp_refs in cases:
        proj = tmp_path / f"m43_{label}"
        proj.mkdir(parents=True)
        doc = proj / "d.md"
        doc.write_text(content, encoding="utf-8")
        rb, rcb = ti.run_trace_build(proj, strict=True)
        assert rcb == 0 and rb["counts"]["definitions"] == exp_defs and rb["counts"]["references"] == exp_refs, (label, rb)

        doc.write_text(content.replace("R-2", "R-3"), encoding="utf-8")
        rd, rcd = ti.run_trace_diff(proj, strict=True)
        assert rcd == 1 and rd["status"] == "impacted" and rd["impacted_ids"] == ["R-2", "R-3"], (label, rd)
        ctypes = {(c["change_type"], tuple(c["ids"])) for c in rd["changes"]}
        assert ("deleted", ("R-2",)) in ctypes and ("added", ("R-3",)) in ctypes, (label, ctypes)

    # 同一行の別セルを跨ぐコメント記号でも後続セルの参照IDが消えないこと
    proj_cell = tmp_path / "m43_cross_cell_comment"
    proj_cell.mkdir(parents=True)
    (proj_cell / "d.md").write_text("| ID | 備考 | 追記 |\n|---|---|---|\n| R-1 | <!-- | R-2 --> |\n", encoding="utf-8")
    rb_c, rcb_c = ti.run_trace_build(proj_cell)
    assert rcb_c == 0 and rb_c["counts"]["definitions"] == 1 and rb_c["counts"]["references"] == 1, rb_c

    # 引用内ヘッダに対する引用記号無しの遅延継続区切り行はGFM表として誤認しないこと
    proj_lazy = tmp_path / "m43_lazy_not_table"
    proj_lazy.mkdir(parents=True)
    (proj_lazy / "d.md").write_text("> | ID | 内容 |\n|---|---|\n> | R-1 | ok |\n", encoding="utf-8")
    rb_l, rcb_l = ti.run_trace_build(proj_lazy)
    assert rcb_l == 0 and rb_l["counts"]["definitions"] == 0 and rb_l["counts"]["references"] == 1, rb_l


def test_audit_pass44_regressions_table_comment_only_edge_cells_preserve_columns(tmp_path):
    """MAJOR-44-01（外枠パイプ無しのコメントのみ端セルで列数縮退・列ずれしないこととstrict基準保護）を検証する。"""
    # 末尾見出しがHTMLコメントのみ（外枠パイプなし・あり双方）で第2列の未宣言参照をstrict検知し基準更新を拒否する
    for label, header in (
        ("no_outer_pipe", "ID | <!-- memo -->"),
        ("with_outer_pipe", "| ID | <!-- memo --> |"),
    ):
        proj = tmp_path / f"m44_tail_{label}"
        proj.mkdir(parents=True)
        doc = proj / "d.md"
        doc.write_text(f"{header}\n---|---\nR-1 | R-2\n", encoding="utf-8")
        rb, rcb = ti.run_trace_build(proj, strict=True)
        assert rcb == 1 and rb["baseline_updated"] is False, (label, rb)
        assert rb["counts"]["definitions"] == 1 and rb["counts"]["references"] == 1, (label, rb)
        assert any(d["code"] == "undeclared_reference" and d["severity"] == "error" and d["id"] == "R-2" for d in rb["diagnostics"]), (label, rb)

        # 正常な基準作成後に未宣言参照を追加しても --strict --update-baseline で基準更新されない
        doc.write_text(f"{header}\n---|---\nR-1 | \n", encoding="utf-8")
        rb_ok, rcb_ok = ti.run_trace_build(proj, strict=True)
        assert rcb_ok == 0 and rb_ok["baseline_updated"] is True, (label, rb_ok)
        doc.write_text(f"{header}\n---|---\nR-1 | R-2\n", encoding="utf-8")
        rd, rcd = ti.run_trace_diff(proj, strict=True, update_baseline=True)
        assert rcd == 1 and rd["baseline_updated"] is False and rd["status"] == "error", (label, rd)
        assert any(d["code"] == "undeclared_reference" and d["severity"] == "error" and d["id"] == "R-2" for d in rd["diagnostics"]), (label, rd)

    # 対称ケース: 先頭セルがHTMLコメントのみの表本体行でも第2列のR-2が第1列へ左ずれして誤宣言されないこと
    proj_left = tmp_path / "m44_leading_comment_cell"
    proj_left.mkdir(parents=True)
    (proj_left / "d.md").write_text("ID | 内容\n---|---\n| <!-- memo --> | R-2\n", encoding="utf-8")
    rb_left, rcb_left = ti.run_trace_build(proj_left, strict=True)
    assert rcb_left == 1 and rb_left["counts"]["definitions"] == 0 and rb_left["counts"]["references"] == 1, rb_left
    assert any(d["code"] == "undeclared_reference" and d["id"] == "R-2" for d in rb_left["diagnostics"]), rb_left

    # 対称ケース: 先頭見出しがHTMLコメントのみの表と、CommonMark §6.6 の `--` 含む不正インラインコメント非跨ぎ
    proj_head = tmp_path / "m44_leading_comment_header"
    proj_head.mkdir(parents=True)
    (proj_head / "d.md").write_text("<!-- memo --> | ID\n---|---\nR-1 | R-2\n", encoding="utf-8")
    rb_h, rcb_h = ti.run_trace_build(proj_head)
    assert rcb_h == 0 and rb_h["counts"]["definitions"] == 0 and rb_h["counts"]["references"] == 2, rb_h

    decls_cm, refs_cm = ti.extract_doc_ids("R-5 | <!--\nR-4 | <!-- c -->\n", "cm.md")
    assert decls_cm == [] and sorted(r["id"] for r in refs_cm) == ["R-4", "R-5"]


def test_audit_pass45_regressions_css_hex_escape_terminator_vs_descendant_combinator(tmp_path):
    """MAJOR-45-01（CSS16進エスケープ終端空白と子孫結合子の分離）を検証する。"""
    targets = [
        (
            "standalone_css",
            "x.css",
            "/* @seihon-file: R-1 */\n.\\61 .b { color: red; }\n",
            "/* @seihon-file: R-1 */\n.\\61  .b { color: red; }\n",
            "/* @seihon-file: R-1 */\n.\\61   .b { color: red; }\n",
        ),
        (
            "css_newline_terminator",
            "nl.css",
            "/* @seihon-file: R-1 */\n.\\61\n.b { color: red; }\n",
            "/* @seihon-file: R-1 */\n.\\61\n .b { color: red; }\n",
            "/* @seihon-file: R-1 */\n.\\61\n  .b { color: red; }\n",
        ),
        (
            "css_escaped_space",
            "sp.css",
            "/* @seihon-file: R-1 */\n.\\ .b { color: red; }\n",
            "/* @seihon-file: R-1 */\n.\\  .b { color: red; }\n",
            "/* @seihon-file: R-1 */\n.\\   .b { color: red; }\n",
        ),
    ]
    for label, fname, v1, v2, v3 in targets:
        proj = tmp_path / f"m45_{label}"
        proj.mkdir(parents=True)
        (proj / "d.md").write_text("## R-1\n", encoding="utf-8")
        f = proj / fname
        f.write_text(v1, encoding="utf-8")
        rb, rcb = ti.run_trace_build(proj, strict=True)
        assert rcb == 0 and rb["baseline_updated"] is True, (label, rb)

        # 意味変更（エスケープ終端のみ -> 終端＋子孫結合子）は impacted / content_changed / exit 1
        f.write_text(v2, encoding="utf-8")
        rd1, rc1 = ti.run_trace_diff(proj, strict=True, update_baseline=True)
        assert rc1 == 1 and rd1["status"] == "impacted" and rd1["impacted_ids"] == ["R-1"], (label, rd1)
        assert any(c["change_type"] == "content_changed" for c in rd1["changes"]), (label, rd1)

        # 等価な結合子空白の増減（2個 -> 3個）は cosmetic_only / unchanged / exit 0
        f.write_text(v3, encoding="utf-8")
        rd2, rc2 = ti.run_trace_diff(proj, strict=True)
        assert rc2 == 0 and rd2["status"] == "unchanged" and rd2["impacted_ids"] == [], (label, rd2)
        rd2_cos, rc2_cos = ti.run_trace_diff(proj, strict=True, include_cosmetic=True)
        assert rc2_cos == 0 and any(c["change_type"] == "cosmetic_only" for c in rd2_cos["changes"]), (label, rd2_cos)


def test_audit_pass46_regressions_css_comment_does_not_become_descendant_combinator(tmp_path):
    """MAJOR-46-01（CSSコメント除去時に空白補完せず子孫結合子追加を検知・単一行/複数行）を検証する。"""
    targets = [
        (
            "standalone_css_star_dot",
            "x.css",
            "/* @seihon-file: R-1 */\ndiv > */* note */.b { color: red; }\n",
            "/* @seihon-file: R-1 */\ndiv > */* note */ .b { color: red; }\n",
            "/* @seihon-file: R-1 */\ndiv > */* note */  .b { color: red; }\n",
        ),
        (
            "multiline_css_comment_star_dot",
            "ml.css",
            "/* @seihon-file: R-1 */\ndiv > */* line1\nline2 */.b { color: red; }\n",
            "/* @seihon-file: R-1 */\ndiv > */* line1\nline2 */ .b { color: red; }\n",
            "/* @seihon-file: R-1 */\ndiv > */* line1\nline2 */  .b { color: red; }\n",
        ),
        (
            "ident_comment_ident_vs_descendant",
            "id.css",
            "/* @seihon-file: R-1 */\ndiv/* note */span { color: red; }\n",
            "/* @seihon-file: R-1 */\ndiv/* note */ span { color: red; }\n",
            "/* @seihon-file: R-1 */\ndiv/* note */  span { color: red; }\n",
        ),
        (
            "hex_escape_before_vs_after_comment",
            "esc.css",
            "/* @seihon-file: R-1 */\n.\\61 /* note */.b { color: red; }\n",
            "/* @seihon-file: R-1 */\n.\\61/* note */ .b { color: red; }\n",
            "/* @seihon-file: R-1 */\n.\\61/* note */  .b { color: red; }\n",
        ),
    ]
    for label, fname, v1, v2, v3 in targets:
        proj = tmp_path / f"m46_{label}"
        proj.mkdir(parents=True)
        (proj / "d.md").write_text("## R-1\n", encoding="utf-8")
        f = proj / fname
        f.write_text(v1, encoding="utf-8")
        rb, rcb = ti.run_trace_build(proj, strict=True)
        assert rcb == 0 and rb["baseline_updated"] is True, (label, rb)

        # 子孫結合子追加（意味変更）は content_changed / impacted / exit 1
        f.write_text(v2, encoding="utf-8")
        rd1, rc1 = ti.run_trace_diff(proj, strict=True, update_baseline=True)
        assert rc1 == 1 and rd1["status"] == "impacted" and rd1["impacted_ids"] == ["R-1"], (label, rd1)
        assert any(c["change_type"] == "content_changed" for c in rd1["changes"]), (label, rd1)

        # 等価な結合子空白の増加は cosmetic_only / unchanged / exit 0
        f.write_text(v3, encoding="utf-8")
        rd2, rc2 = ti.run_trace_diff(proj, strict=True)
        assert rc2 == 0 and rd2["status"] == "unchanged" and rd2["impacted_ids"] == [], (label, rd2)

    # 対照: div > */* note */.b からコメント本体だけ変更・除去しても cosmetic_only のまま
    proj_c = tmp_path / "m46_comment_edit_cosmetic"
    proj_c.mkdir(parents=True)
    (proj_c / "d.md").write_text("## R-1\n", encoding="utf-8")
    fc = proj_c / "c.css"
    fc.write_text("/* @seihon-file: R-1 */\ndiv > */* note */.b { color: red; }\n", encoding="utf-8")
    assert ti.run_trace_build(proj_c, strict=True)[1] == 0
    fc.write_text("/* @seihon-file: R-1 */\ndiv > *.b { color: red; }\n", encoding="utf-8")
    rdc, rcc = ti.run_trace_diff(proj_c, strict=True)
    assert rcc == 0 and rdc["status"] == "unchanged"


def test_audit_pass47_regressions_markup_comment_no_injected_space(tmp_path):
    """MAJOR-47-01（XML/SVGのコメント除去で空白を補完せず、空白追加検知とコメント単独削除非影響を両立）を検証する。"""
    for ext, open_tag, close_tag in (
        (".xml", "<root>", "</root>"),
        (".svg", "<svg><text>", "</text></svg>"),
    ):
        for variant, comment_body in (("single", "<!-- note -->"), ("multi", "<!-- line1\nline2 -->")):
            proj = tmp_path / f"m47_{ext.lstrip('.')}_{variant}"
            proj.mkdir(parents=True)
            (proj / "r.md").write_text("## R-1\n", encoding="utf-8")
            f = proj / f"x{ext}"
            base = f"<!-- @seihon-file: R-1 -->\n{open_tag}foo{comment_body}bar{close_tag}\n"
            f.write_text(base, encoding="utf-8")
            rb, rcb = ti.run_trace_build(proj, strict=True)
            assert rcb == 0 and rb["baseline_updated"] is True, (ext, variant, rb)

            # 1) コメント直後に空白追加（foobar -> foo bar）は content_changed / impacted / exit 1
            f.write_text(f"<!-- @seihon-file: R-1 -->\n{open_tag}foo{comment_body} bar{close_tag}\n", encoding="utf-8")
            rd_sp, rc_sp = ti.run_trace_diff(proj, strict=True)
            assert rc_sp == 1 and rd_sp["status"] == "impacted" and rd_sp["impacted_ids"] == ["R-1"], (ext, variant, rd_sp)
            assert any(c["change_type"] == "content_changed" for c in rd_sp["changes"]), (ext, variant, rd_sp)

            # 2) コメントのみ削除（foobar -> foobar）は unchanged / cosmetic_only / exit 0
            f.write_text(f"<!-- @seihon-file: R-1 -->\n{open_tag}foobar{close_tag}\n", encoding="utf-8")
            rd_rm, rc_rm = ti.run_trace_diff(proj, strict=True)
            assert rc_rm == 0 and rd_rm["status"] == "unchanged" and rd_rm["impacted_ids"] == [], (ext, variant, rd_rm)
            rd_rm_c, rc_rm_c = ti.run_trace_diff(proj, strict=True, include_cosmetic=True)
            assert rc_rm_c == 0 and any(c["change_type"] == "cosmetic_only" for c in rd_rm_c["changes"]), (ext, variant, rd_rm_c)


def test_audit_pass48_regressions_html_script_abrupt_escape_and_html5_short_comments(tmp_path):
    """MAJOR-48-01（HTML <script> 内の `<!-->` / `<!--->` による通常状態復帰とHTML5短縮コメント）を検証する。"""
    for ext in (".html", ".htm"):
        for label, seq in (
            ("script_abrupt_gt", "<!--><script>"),
            ("script_abrupt_dash_gt", "<!---><script>"),
            ("script_double_open_gt", "<!--<!--><script>"),
        ):
            proj = tmp_path / f"m48_{ext.lstrip('.')}_{label}"
            proj.mkdir(parents=True)
            (proj / "r.md").write_text("## R-1\n", encoding="utf-8")
            f = proj / f"x{ext}"
            f.write_text(
                f'<script>const a = "{seq}";</script>\n<!-- @seihon-file: R-1 -->\n<script>const b = 1;</script>\n',
                encoding="utf-8",
            )
            rb, rcb = ti.run_trace_build(proj, strict=True)
            assert rcb == 0 and rb["counts"]["bindings"] == 1 and rb["baseline_updated"] is True, (ext, label, rb)

            f.write_text(
                f'<script>const a = "{seq}";</script>\n<!-- @seihon-file: R-1 -->\n<script>const b = 2;</script>\n',
                encoding="utf-8",
            )
            rd, rcd = ti.run_trace_diff(proj, strict=True)
            assert rcd == 1 and rd["status"] == "impacted" and rd["impacted_ids"] == ["R-1"], (ext, label, rd)
            assert any(c["change_type"] == "content_changed" for c in rd["changes"]), (ext, label, rd)


    # 対照1: 真の double-escaped（`<!-- <script> </script> -->`）は引き続き最初の </script> で閉じないこと
    proj_de = tmp_path / "m48_true_double_escaped"
    proj_de.mkdir(parents=True)
    (proj_de / "r.md").write_text("## R-1\n", encoding="utf-8")
    (proj_de / "x.html").write_text(
        '<script><!-- <script> </script> <!-- @seihon-file: R-1 --> --></script>\n',
        encoding="utf-8",
    )
    rb_de, rcb_de = ti.run_trace_build(proj_de, strict=True)
    assert rcb_de == 0 and rb_de["counts"]["bindings"] == 0, rb_de

    # 対照2: HTML5 本文の短縮コメント `<!-->` / `<!--->` / `--!>` が後続の正規アンカーを飲み込まないこと
    for label, short_c in (("short_gt", "<!-->"), ("short_dash_gt", "<!--->"), ("bang_close", "<!-- x --!>")):
        proj_hc = tmp_path / f"m48_html5_comment_{label}"
        proj_hc.mkdir(parents=True)
        (proj_hc / "r.md").write_text("## R-1\n", encoding="utf-8")
        fh = proj_hc / "x.html"
        fh.write_text(f"{short_c}\n<!-- @seihon-file: R-1 -->\n<p>v1</p>\n", encoding="utf-8")
        rb_h, rcb_h = ti.run_trace_build(proj_hc, strict=True)
        assert rcb_h == 0 and rb_h["counts"]["bindings"] == 1, (label, rb_h)
        fh.write_text(f"{short_c}\n<!-- @seihon-file: R-1 -->\n<p>v2</p>\n", encoding="utf-8")
        rd_h, rcd_h = ti.run_trace_diff(proj_hc, strict=True)
        assert rcd_h == 1 and rd_h["status"] == "impacted" and rd_h["impacted_ids"] == ["R-1"], (label, rd_h)


def test_audit_pass49_regressions_html_tag_name_full_delimiter_scan(tmp_path):
    """MAJOR-49-01（HTMLタグ名をWHATWG §13.2.5.8区切り文字まで読み取り、script.demo等を誤認しないこと）を検証する。"""
    for ext in (".html", ".htm"):
        for label, tag in (
            ("dot_widget", "script.demo-widget"),
            ("underscore_widget", "script_demo-widget"),
            ("hyphen_control", "script-demo-widget"),
            ("style_dot", "style.custom-box"),
        ):
            proj = tmp_path / f"m49_{ext.lstrip('.')}_{label}"
            proj.mkdir(parents=True)
            (proj / "spec.md").write_text("## R-1 demo\n", encoding="utf-8")
            f = proj / f"a{ext}"
            f.write_text(
                f"<{tag}></{tag}>\n<!-- @seihon-file: R-1 -->\n<script>const b = 1;</script>\n",
                encoding="utf-8",
            )
            rb, rcb = ti.run_trace_build(proj, strict=True)
            assert rcb == 0 and rb["counts"]["bindings"] == 1 and rb["baseline_updated"] is True, (ext, label, rb)

            f.write_text(
                f"<{tag}></{tag}>\n<!-- @seihon-file: R-1 -->\n<script>const b = 2;</script>\n",
                encoding="utf-8",
            )
            rd, rcd = ti.run_trace_diff(proj, strict=True)
            assert rcd == 1 and rd["status"] == "impacted" and rd["impacted_ids"] == ["R-1"], (ext, label, rd)
            assert any(c["change_type"] == "content_changed" for c in rd["changes"]), (ext, label, rd)


def test_audit_pass50_regressions_html_layer2b_migration(tmp_path):
    """MAJOR-50-01/02（HTMLのLayer 2B移管: SVG自己終了script・Unicode title・専用コメント行抽出・生テキスト検知）を検証する。"""
    for ext in (".html", ".htm"):
        # 1) MAJOR-50-01: SVG内自己終了script直後の正規アンカー保持と変更検知
        p1 = tmp_path / f"m50_svg_{ext.lstrip('.')}"
        p1.mkdir(parents=True)
        (p1 / "spec.md").write_text("## R-1 demo\n", encoding="utf-8")
        f1 = p1 / f"a{ext}"
        f1.write_text(
            '<svg><script href="x.js"/></svg>\n<!-- @seihon-file: R-1 -->\n<script>const b = 1;</script>\n',
            encoding="utf-8",
        )
        rb1, rcb1 = ti.run_trace_build(p1, strict=True)
        assert rcb1 == 0 and rb1["counts"]["bindings"] == 1 and rb1["baseline_updated"] is True, (ext, rb1)
        f1.write_text(
            '<svg><script href="x.js"/></svg>\n<!-- @seihon-file: R-1 -->\n<script>const b = 2;</script>\n',
            encoding="utf-8",
        )
        rd1, rcd1 = ti.run_trace_diff(p1, strict=True)
        assert rcd1 == 1 and rd1["status"] == "impacted" and rd1["impacted_ids"] == ["R-1"], (ext, rd1)
        assert any(c["change_type"] == "content_changed" for c in rd1["changes"]), (ext, rd1)

        # 2) MAJOR-50-02: Unicode dotless i を含む偽終了タグ後の本文変更検知
        p2 = tmp_path / f"m50_title_{ext.lstrip('.')}"
        p2.mkdir(parents=True)
        (p2 / "spec.md").write_text("## R-1 demo\n", encoding="utf-8")
        f2 = p2 / f"a{ext}"
        f2.write_text(
            "<!-- @seihon-file: R-1 -->\n<title>example </t\u0131tle> <!-- b = 1 --></title>\n",
            encoding="utf-8",
        )
        rb2, rcb2 = ti.run_trace_build(p2, strict=True)
        assert rcb2 == 0 and rb2["counts"]["bindings"] == 1, (ext, rb2)
        f2.write_text(
            "<!-- @seihon-file: R-1 -->\n<title>example </t\u0131tle> <!-- b = 2 --></title>\n",
            encoding="utf-8",
        )
        rd2, rcd2 = ti.run_trace_diff(p2, strict=True)
        assert rcd2 == 1 and rd2["status"] == "impacted" and rd2["impacted_ids"] == ["R-1"], (ext, rd2)
        assert any(c["change_type"] == "content_changed" for c in rd2["changes"]), (ext, rd2)

        # 3) Layer 2B契約: parse_mode=range_raw・非専用行や不正コメント終端の除外
        b_ok, d_ok, u_ok = ti.analyze_generic_file(
            '<!-- @seihon-start: R-1 -->\n<div>v1</div>\n<!-- @seihon-end: R-1 -->\n'
            '<div><!-- @seihon-file: FAKE-1 --></div>\n'
            '<!-- @seihon-file: FAKE-2 --!>\n'
            '<!-- @seihon-file: FAKE-3\u2028 -->\n',
            b"",
            f"c{ext}",
            ext,
        )
        assert not u_ok and d_ok == [] and len(b_ok) == 1 and b_ok[0]["ids"] == ["R-1"]
        assert b_ok[0]["parse_mode"] == "range_raw"


def test_audit_pass51_regressions_xml_processing_instruction_and_html_bang_close_line(tmp_path):
    """MAJOR-51-01（XML/SVG処理命令内の変更検知と偽アンカー除外）とMAJOR-51-02（HTML `--!>` / `<!-->` 混在行の拒否）を検証する。"""
    # 1) MAJOR-51-01: XML / SVG の処理命令 `<?...?>` 内の `>` および `<!-- ... -->` 変更検知・偽アンカー除外
    for ext in (".xml", ".svg"):
        p_pi = tmp_path / f"m51_pi_{ext.lstrip('.')}"
        p_pi.mkdir(parents=True)
        (p_pi / "spec.md").write_text("## R-1\n", encoding="utf-8")
        f_pi = p_pi / f"x{ext}"
        f_pi.write_text("<!-- @seihon-file: R-1 -->\n<svg><?app x > <!-- b = 1 --> ?></svg>\n", encoding="utf-8")
        rb, rcb = ti.run_trace_build(p_pi, strict=True)
        assert rcb == 0 and rb["counts"]["bindings"] == 1 and rb["baseline_updated"] is True, (ext, rb)
        f_pi.write_text("<!-- @seihon-file: R-1 -->\n<svg><?app x > <!-- b = 2 --> ?></svg>\n", encoding="utf-8")
        rd, rcd = ti.run_trace_diff(p_pi, strict=True)
        assert rcd == 1 and rd["status"] == "impacted" and rd["impacted_ids"] == ["R-1"], (ext, rd)
        assert any(c["change_type"] == "content_changed" for c in rd["changes"]), (ext, rd)

        # 処理命令内の偽アンカーは抽出されないこと
        b_fk, d_fk, u_fk = ti.analyze_generic_file(
            "<svg><?app x > <!-- @seihon-file: FAKE-1 --> ?></svg>\n", b"", f"fk{ext}", ext
        )
        assert not u_fk and d_fk == [] and b_fk == [], ext

    # 2) MAJOR-51-02: HTML の `--!>` / `<!-->` / `<!--->` を挟む非専用行はマーカーとして受理しない
    for ext in (".html", ".htm"):
        for label, bad_end_line in (
            ("bang_close_mixed", "<!-- x --!><p>B</p><!-- @seihon-end: R-1 -->"),
            ("abrupt_gt_mixed", "<!--><p>B</p><!-- @seihon-end: R-1 -->"),
            ("abrupt_dash_gt_mixed", "<!---><p>B</p><!-- @seihon-end: R-1 -->"),
        ):
            p_h = tmp_path / f"m51_html_{ext.lstrip('.')}_{label}"
            p_h.mkdir(parents=True)
            (p_h / "spec.md").write_text("## R-1\n", encoding="utf-8")
            (p_h / f"x{ext}").write_text(
                f"<!-- @seihon-start: R-1 -->\n<p>A</p>\n{bad_end_line}\n<p>b = 1</p>\n",
                encoding="utf-8",
            )
            rb_h, rcb_h = ti.run_trace_build(p_h, strict=True)
            assert rcb_h == 1 and rb_h["baseline_updated"] is False, (ext, label, rb_h)
            assert any(d["code"] == "unclosed_range_marker" and d["severity"] == "error" for d in rb_h["diagnostics"]), (ext, label, rb_h)

        # 同様にファイルアンカー混在行も受理されないこと
        b_fm, d_fm, u_fm = ti.analyze_generic_file(
            "<!-- x --!><p>b = 1</p><!-- @seihon-file: R-1 -->\n", b"", f"m{ext}", ext
        )
        assert not u_fm and d_fm == [] and b_fm == [], ext


def test_audit_pass52_regressions_xml_dtd_subset_pi_and_unicode_name_start_char(tmp_path):
    """MAJOR-52-01（XML/SVG DTD内部サブセット内処理命令）とMAJOR-52-02（XML 1.0 NameStartChar U+3007属性保護）を検証する。"""
    for ext in (".xml", ".svg"):
        # 1) MAJOR-52-01: DTD内部サブセット内の処理命令変更検知と偽アンカー除外
        p_dtd = tmp_path / f"m52_dtd_{ext.lstrip('.')}"
        p_dtd.mkdir(parents=True)
        (p_dtd / "spec.md").write_text("## R-1\n", encoding="utf-8")
        f_dtd = p_dtd / f"x{ext}"
        f_dtd.write_text(
            "<!-- @seihon-file: R-1 -->\n<!DOCTYPE svg [<?app x > <!-- b = 1 --> ?>]>\n<svg/>\n",
            encoding="utf-8",
        )
        rb, rcb = ti.run_trace_build(p_dtd, strict=True)
        assert rcb == 0 and rb["counts"]["bindings"] == 1 and rb["baseline_updated"] is True, (ext, rb)
        f_dtd.write_text(
            "<!-- @seihon-file: R-1 -->\n<!DOCTYPE svg [<?app x > <!-- b = 2 --> ?>]>\n<svg/>\n",
            encoding="utf-8",
        )
        rd, rcd = ti.run_trace_diff(p_dtd, strict=True)
        assert rcd == 1 and rd["status"] == "impacted" and rd["impacted_ids"] == ["R-1"], (ext, rd)
        assert any(c["change_type"] == "content_changed" for c in rd["changes"]), (ext, rd)

        # DTD内部サブセット処理命令内の偽アンカーが抽出されないこと
        b_fk, d_fk, u_fk = ti.analyze_generic_file(
            "<!-- @seihon-file: R-1 -->\n<!DOCTYPE svg [<?app x > <!-- @seihon-file: X-2 --> ?>]>\n<svg/>\n",
            b"",
            f"fk{ext}",
            ext,
        )
        assert not u_fk and d_fk == [] and len(b_fk) == 1 and b_fk[0]["ids"] == ["R-1"], ext

        # 2) MAJOR-52-02: XML 1.0 NameStartChar（U+3007 `〇`）要素の属性値内空白変更を検知する
        p_uni = tmp_path / f"m52_uni_{ext.lstrip('.')}"
        p_uni.mkdir(parents=True)
        (p_uni / "spec.md").write_text("## R-1\n", encoding="utf-8")
        f_uni = p_uni / f"u{ext}"
        f_uni.write_text('<!-- @seihon-file: R-1 -->\n<\u3007 label="a b"/>\n', encoding="utf-8")
        rb_u, rcb_u = ti.run_trace_build(p_uni, strict=True)
        assert rcb_u == 0 and rb_u["counts"]["bindings"] == 1, (ext, rb_u)
        f_uni.write_text('<!-- @seihon-file: R-1 -->\n<\u3007 label="a  b"/>\n', encoding="utf-8")
        rd_u, rcd_u = ti.run_trace_diff(p_uni, strict=True)
        assert rcd_u == 1 and rd_u["status"] == "impacted" and rd_u["impacted_ids"] == ["R-1"], (ext, rd_u)
        assert any(c["change_type"] == "content_changed" for c in rd_u["changes"]), (ext, rd_u)


def test_audit_pass53_regressions_python_debug_fstring_and_java_text_block_ff(tmp_path):
    """MAJOR-53-01（Python 3.12+ デバッグ用 f-string の出力空白変更）と MINOR-53-02（Java テキストブロック開始区切りの FF）を検証する。"""
    # 1) MAJOR-53-01: Python 明示範囲内のデバッグ用 f-string で出力に現れる空白変更を検知する
    impacting_pairs = [
        ("eq_before", 'print(f"{x =}")', 'print(f"{x  =}")'),
        ("eq_after", 'print(f"{x= }")', 'print(f"{x=  }")'),
        ("eq_conv", 'print(f"{x = !r}")', 'print(f"{x =  !r}")'),
        ("eq_spec", 'print(f"{x = :>10}")', 'print(f"{x =  :>10}")'),
        ("eq_nested", 'print(f"{f\'{x =}\' =}")', 'print(f"{f\'{x  =}\' =}")'),
        ("eq_lambda", 'print(f"{(lambda a = 1: a)() =}")', 'print(f"{(lambda a  =  1: a)() =}")'),
        ("eq_multiline_pre_comment", 'print(f"""{\n    x # note\n    =}""")', 'print(f"""{\n    x  # note\n    =}""")'),
    ]
    for label, before_expr, after_expr in impacting_pairs:
        p = tmp_path / f"m53_py_{label}"
        p.mkdir(parents=True)
        (p / "spec.md").write_text("## R-1\n", encoding="utf-8")
        py_f = p / "a.py"
        py_f.write_text(f"# @seihon-start: R-1\nx = 3\n{before_expr}\n# @seihon-end: R-1\n", encoding="utf-8")
        rb, rcb = ti.run_trace_build(p, strict=True)
        assert rcb == 0 and rb["counts"]["bindings"] == 1 and rb["counts"]["unparseable_files"] == 0, (label, rb)
        py_f.write_text(f"# @seihon-start: R-1\nx = 3\n{after_expr}\n# @seihon-end: R-1\n", encoding="utf-8")
        rd, rcd = ti.run_trace_diff(p, strict=True)
        assert rcd == 1 and rd["status"] == "impacted" and rd["impacted_ids"] == ["R-1"], (label, rd)
        assert any(c["change_type"] == "content_changed" for c in rd["changes"]), (label, rd)



    # 非デバッグ f-string の式内空白・コメント本文のみ変更・暗黙連結の隙間は影響なしを維持する
    cosmetic_pairs = [
        ("non_debug_expr", 'print(f"{x + 1}")', 'print(f"{x  +  1}")'),
        ("non_debug_lambda", 'print(f"{(lambda a = 1: a)()}")', 'print(f"{(lambda a  =  1: a)()}")'),
        ("debug_comment_only", 'print(f"""{\n    x # note\n    =}""")', 'print(f"""{\n    x # changed\n    =}""")'),
        ("implicit_concat_gap", 'print("abc" f"{x =}")', 'print("abc"  f"{x =}")'),
    ]
    for label, before_expr, after_expr in cosmetic_pairs:
        p = tmp_path / f"m53_py_cos_{label}"
        p.mkdir(parents=True)
        (p / "spec.md").write_text("## R-1\n", encoding="utf-8")
        py_f = p / "a.py"
        py_f.write_text(f"# @seihon-start: R-1\nx = 3\n{before_expr}\n# @seihon-end: R-1\n", encoding="utf-8")
        rb, rcb = ti.run_trace_build(p, strict=True)
        assert rcb == 0 and rb["counts"]["bindings"] == 1, (label, rb)
        py_f.write_text(f"# @seihon-start: R-1\nx = 3\n{after_expr}\n# @seihon-end: R-1\n", encoding="utf-8")
        rd, rcd = ti.run_trace_diff(p, strict=True)
        assert rcd == 0 and rd["status"] == "unchanged", (label, rd)

    # 2) MINOR-53-02: Java テキストブロックの開始区切りでフォームフィード（実文字 \f および \u000c）を許容する
    for label, ff_token in [("raw_ff", "\x0c"), ("esc_ff", "\\u000c")]:
        p_j = tmp_path / f"m53_java_{label}"
        p_j.mkdir(parents=True)
        (p_j / "spec.md").write_text("## R-1\n", encoding="utf-8")
        jf = p_j / "T.java"
        jf.write_text(f'// @seihon-file: R-1\nclass T {{String s = """{ff_token}\na b\n""";}}\n', encoding="utf-8")
        rb_j, rcb_j = ti.run_trace_build(p_j, strict=True)
        assert rcb_j == 0 and rb_j["counts"]["bindings"] == 1 and rb_j["counts"]["unparseable_files"] == 0, (label, rb_j)
        jf.write_text(f'// @seihon-file: R-1\nclass T {{String s = """{ff_token}\na  b\n""";}}\n', encoding="utf-8")
        rd_j, rcd_j = ti.run_trace_diff(p_j, strict=True)
        assert rcd_j == 1 and rd_j["status"] == "impacted" and rd_j["impacted_ids"] == ["R-1"], (label, rd_j)
        assert any(c["change_type"] == "content_changed" for c in rd_j["changes"]), (label, rd_j)


def test_audit_pass54_regressions_python_tab_and_formfeed_indent(tmp_path):
    """MAJOR-54-01（Python 明示範囲のタブ幅8展開およびフォームフィード桁リセットによる制御構造変更）を検証する。"""
    # 1) タブ幅8（a=12桁, b=16桁）とタブ幅4（どちらも8桁）で不一致になる制御構造変更を検知する
    a = "\t    "
    b = "   \t   \t"
    p_tab = tmp_path / "m54_py_tab8"
    p_tab.mkdir(parents=True)
    (p_tab / "spec.md").write_text("## R-1\n", encoding="utf-8")
    py_tab = p_tab / "a.py"
    py_tab.write_text(
        "# @seihon-start: R-1\n"
        "if True:\n"
        f"{a}if False:\n"
        f"{b}pass\n"
        f"{a}print(1)\n"
        "# @seihon-end: R-1\n",
        encoding="utf-8",
    )
    rb, rcb = ti.run_trace_build(p_tab, strict=True)
    assert rcb == 0 and rb["counts"]["bindings"] == 1 and rb["counts"]["unparseable_files"] == 0, rb
    py_tab.write_text(
        "# @seihon-start: R-1\n"
        "if True:\n"
        f"{a}if False:\n"
        f"{b}pass\n"
        f"{b}print(1)\n"
        "# @seihon-end: R-1\n",
        encoding="utf-8",
    )
    rd, rcd = ti.run_trace_diff(p_tab, strict=True)
    assert rcd == 1 and rd["status"] == "impacted" and rd["impacted_ids"] == ["R-1"], rd
    assert any(c["change_type"] == "content_changed" for c in rd["changes"]), rd

    # 2) フォームフィード（\f）直後のインデント桁リセットによる制御構造変更も検知する
    p_ff = tmp_path / "m54_py_ff"
    p_ff.mkdir(parents=True)
    (p_ff / "spec.md").write_text("## R-1\n", encoding="utf-8")
    py_ff = p_ff / "b.py"
    py_ff.write_text(
        "# @seihon-start: R-1\n"
        "if True:\n"
        "    if False:\n"
        "        pass\n"
        "    \x0c    print(1)\n"
        "# @seihon-end: R-1\n",
        encoding="utf-8",
    )
    rb_f, rcb_f = ti.run_trace_build(p_ff, strict=True)
    assert rcb_f == 0 and rb_f["counts"]["bindings"] == 1 and rb_f["counts"]["unparseable_files"] == 0, rb_f
    py_ff.write_text(
        "# @seihon-start: R-1\n"
        "if True:\n"
        "    if False:\n"
        "        pass\n"
        "    \x0c        print(1)\n"
        "# @seihon-end: R-1\n",
        encoding="utf-8",
    )
    rd_f, rcd_f = ti.run_trace_diff(p_ff, strict=True)
    assert rcd_f == 1 and rd_f["status"] == "impacted" and rd_f["impacted_ids"] == ["R-1"], rd_f
    assert any(c["change_type"] == "content_changed" for c in rd_f["changes"]), rd_f


def test_audit_pass55_regressions_python_line_continuation_and_logical_line_boundary(tmp_path):
    """MAJOR-55-01（Python 明示範囲で行継続直後の空行・コメント挿入による論理行分割）を検証する。"""
    before = (
        "# @seihon-start: R-1\n"
        "x = 1 \\\n"
        "+ 2\n"
        "print(x)\n"
        "# @seihon-end: R-1\n"
    )
    impacting = [
        (
            "blank_line",
            "# @seihon-start: R-1\n"
            "x = 1 \\\n"
            "\n"
            "+ 2\n"
            "print(x)\n"
            "# @seihon-end: R-1\n",
        ),
        (
            "comment_line",
            "# @seihon-start: R-1\n"
            "x = 1 \\\n"
            "# comment\n"
            "+ 2\n"
            "print(x)\n"
            "# @seihon-end: R-1\n",
        ),
    ]
    for label, after in impacting:
        p = tmp_path / f"m55_{label}"
        p.mkdir(parents=True)
        (p / "spec.md").write_text("## R-1\n", encoding="utf-8")
        py_f = p / "a.py"
        py_f.write_text(before, encoding="utf-8")
        rb, rcb = ti.run_trace_build(p, strict=True)
        assert rcb == 0 and rb["counts"]["bindings"] == 1 and rb["counts"]["unparseable_files"] == 0, (label, rb)
        py_f.write_text(after, encoding="utf-8")
        rd, rcd = ti.run_trace_diff(p, strict=True)
        assert rcd == 1 and rd["status"] == "impacted" and rd["impacted_ids"] == ["R-1"], (label, rd)
        assert any(c["change_type"] == "content_changed" for c in rd["changes"]), (label, rd)



    # 通常の文間の空行・コメント挿入（論理行境界を変えない化粧編集）は影響なしを維持する
    p_cos = tmp_path / "m55_cosmetic"
    p_cos.mkdir(parents=True)
    (p_cos / "spec.md").write_text("## R-1\n", encoding="utf-8")
    py_c = p_cos / "c.py"
    py_c.write_text("# @seihon-start: R-1\nx = 1 + 2\nprint(x)\n# @seihon-end: R-1\n", encoding="utf-8")
    assert ti.run_trace_build(p_cos, strict=True)[1] == 0
    py_c.write_text("# @seihon-start: R-1\nx = 1 + 2\n\n# note\nprint(x)\n# @seihon-end: R-1\n", encoding="utf-8")
    rd_c, rcd_c = ti.run_trace_diff(p_cos, strict=True)
    assert rcd_c == 0 and rd_c["status"] == "unchanged", rd_c


def test_audit_pass56_regressions_java_unicode_escape_comment_line_mapping(tmp_path):
    """MAJOR-56-01（Java の \\u000a を含むコメント内マーカーの物理行逆変換）を検証する。"""
    # 1) \\u000a が2個あっても開始マーカーは物理2行目のままで、3行目 int x = 1 の変更を検知する
    p2 = tmp_path / "m56_java_2esc"
    p2.mkdir(parents=True)
    (p2 / "spec.md").write_text("## R-1\n", encoding="utf-8")
    jf2 = p2 / "A.java"
    jf2.write_text(
        "class A {\n"
        "/*\\u000a\\u000a @seihon-start: R-1 */\n"
        "int x = 1;\n"
        "\n"
        "int y = 2;\n"
        "// @seihon-end: R-1\n"
        "}\n",
        encoding="utf-8",
    )
    rb2, rcb2 = ti.run_trace_build(p2, strict=True)
    assert rcb2 == 0 and rb2["counts"]["bindings"] == 1 and rb2["counts"]["unparseable_files"] == 0, rb2
    jf2.write_text(
        "class A {\n"
        "/*\\u000a\\u000a @seihon-start: R-1 */\n"
        "int x = 9;\n"
        "\n"
        "int y = 2;\n"
        "// @seihon-end: R-1\n"
        "}\n",
        encoding="utf-8",
    )
    rd2, rcd2 = ti.run_trace_diff(p2, strict=True)
    assert rcd2 == 1 and rd2["status"] == "impacted" and rd2["impacted_ids"] == ["R-1"], rd2
    assert any(c["change_type"] == "content_changed" for c in rd2["changes"]), rd2

    # 2) \\u000a が1個の場合に次行のコードと誤衝突して inline_range_marker 誤拒否にならないこと
    p1 = tmp_path / "m56_java_1esc"
    p1.mkdir(parents=True)
    (p1 / "spec.md").write_text("## R-1\n", encoding="utf-8")
    jf1 = p1 / "B.java"
    jf1.write_text(
        "class B {\n"
        "/*\\u000a @seihon-start: R-1 */\n"
        "int x = 1;\n"
        "// @seihon-end: R-1\n"
        "}\n",
        encoding="utf-8",
    )
    rb1, rcb1 = ti.run_trace_build(p1, strict=True)
    assert rcb1 == 0 and rb1["counts"]["bindings"] == 1 and rb1["counts"]["errors"] == 0, rb1
    jf1.write_text(
        "class B {\n"
        "/*\\u000a @seihon-start: R-1 */\n"
        "int x = 9;\n"
        "// @seihon-end: R-1\n"
        "}\n",
        encoding="utf-8",
    )
    rd1, rcd1 = ti.run_trace_diff(p1, strict=True)
    assert rcd1 == 1 and rd1["status"] == "impacted" and rd1["impacted_ids"] == ["R-1"], rd1

    # 3) \\u000a 後の裸 @seihon-end 内包行も物理行で Fail-Closed 検知されること
    p_bare = tmp_path / "m56_java_bare"
    p_bare.mkdir(parents=True)
    (p_bare / "spec.md").write_text("## R-1\n", encoding="utf-8")
    (p_bare / "C.java").write_text(
        "class C {\n"
        "// @seihon-start: R-1\n"
        "int x = 1;\n"
        "/*\\u000a * @seihon-end */\n"
        "}\n",
        encoding="utf-8",
    )
    rb_b, rcb_b = ti.run_trace_build(p_bare, strict=True)
    assert rcb_b == 1 and any(d["code"] == "unmatched_end_marker" and d["line"] == 4 for d in rb_b["diagnostics"]), rb_b


def test_audit_pass57_regressions_python_pep263_bigint_and_rust_byte_char(tmp_path):
    """MAJOR-57-01（PEP 263 文字コード宣言）・MAJOR-57-02（巨大16進整数）・Rust未閉バイト文字リテラルを検証する。"""
    # 1) MAJOR-57-01: # coding: utf-8 -> latin-1 で文字列定数変化を検知（@seihon: および明示範囲）
    for mode, body in [
        ("symbol", '# @seihon: R-1\ndef f(): return "é"\n'),
        ("range", '# @seihon-start: R-1\ndef f(): return "é"\n# @seihon-end: R-1\n'),
    ]:
        p_enc = tmp_path / f"m57_enc_{mode}"
        p_enc.mkdir(parents=True)
        (p_enc / "spec.md").write_text("## R-1 Test\n", encoding="utf-8")
        pf = p_enc / "a.py"
        pf.write_bytes(("# coding: utf-8\n" + body).encode("utf-8"))
        rb, rcb = ti.run_trace_build(p_enc, strict=True)
        assert rcb == 0 and rb["counts"]["bindings"] == 1 and rb["counts"]["unparseable_files"] == 0, (mode, rb)

        # latin-1 へ変更すると CPython は "Ã©" として解釈するため content_changed になる
        pf.write_bytes(("# coding: latin-1\n" + body).encode("utf-8"))
        rd_lat, rcd_lat = ti.run_trace_diff(p_enc, strict=True)
        assert rcd_lat == 1 and rd_lat["status"] == "impacted" and rd_lat["impacted_ids"] == ["R-1"], (mode, rd_lat)
        assert any(c["change_type"] == "content_changed" for c in rd_lat["changes"]), (mode, rd_lat)

        # ascii へ変更すると CPython は SyntaxError となるため unparseable 扱い・基準更新禁止になる
        pf.write_bytes(("# coding: ascii\n" + body).encode("utf-8"))
        rd_asc, rcd_asc = ti.run_trace_diff(p_enc, strict=True, update_baseline=True)
        assert rcd_asc == 1 and rd_asc["baseline_updated"] is False and rd_asc["impacted_ids"] == ["R-1"], (mode, rd_asc)
        assert any(c["change_type"] == "unparseable" for c in rd_asc["changes"]), (mode, rd_asc)

    # 2) MAJOR-57-02: 4300桁超の巨大16進整数リテラルでも異常終了せず正常解析・変更検知できる
    p_big = tmp_path / "m57_bigint"
    p_big.mkdir(parents=True)
    (p_big / "spec.md").write_text("## R-1 Test\n", encoding="utf-8")
    bf = p_big / "big.py"
    bf.write_text("# @seihon: R-1\ndef f(): return 1\n", encoding="utf-8")
    assert ti.run_trace_build(p_big, strict=True)[1] == 0
    bf.write_text("# @seihon: R-1\ndef f(): return 0x" + ("f" * 3600) + "\n", encoding="utf-8")
    rd_big, rcd_big = ti.run_trace_diff(p_big, strict=True)
    assert rcd_big == 1 and rd_big["status"] == "impacted" and rd_big["impacted_ids"] == ["R-1"], rd_big
    assert any(c["change_type"] == "content_changed" for c in rd_big["changes"]), rd_big
    rb_big, rcb_big = ti.run_trace_build(p_big, strict=True)
    assert rcb_big == 0 and rb_big["counts"]["bindings"] == 1 and rb_big["counts"]["unparseable_files"] == 0, rb_big

    # 3) Rust（Layer 2B）: バイト文字リテラル変更を生テキストハッシュで確実に content_changed 検知する
    p_rs = tmp_path / "m57_rust_bchar"
    p_rs.mkdir(parents=True)
    (p_rs / "spec.md").write_text("## R-1 Test\n", encoding="utf-8")
    rf = p_rs / "lib.rs"
    rf.write_text("// @seihon-file: R-1\nfn f() -> (u8, u8, u8) { (b'a', b'\\'', b'\\x41') }\n", encoding="utf-8")
    rb_rs, rcb_rs = ti.run_trace_build(p_rs, strict=True)
    assert rcb_rs == 0 and rb_rs["counts"]["bindings"] == 1 and rb_rs["counts"]["unparseable_files"] == 0, rb_rs
    rf.write_text("// @seihon-file: R-1\nfn f() -> u8 { b'a }\n", encoding="utf-8")
    rd_rs, rcd_rs = ti.run_trace_diff(p_rs, strict=True)
    assert rcd_rs == 1 and rd_rs["impacted_ids"] == ["R-1"], rd_rs
    assert any(c["change_type"] == "content_changed" for c in rd_rs["changes"]), rd_rs


def test_audit_pass58_regressions_python_cr_coding_and_unicode_error(tmp_path):
    """MAJOR-58-01（CR単独改行・第2行文字コード宣言）と MAJOR-58-02（punycode等のUnicodeError捕捉）を検証する。"""
    # 1) MAJOR-58-01: CR単独改行＋先頭空行＋第2行 coding 宣言の変更を明示範囲でも検知する
    p_cr = tmp_path / "m58_cr_coding"
    p_cr.mkdir(parents=True)
    (p_cr / "spec.md").write_text("## R-1 Test\n", encoding="utf-8")
    pf_cr = p_cr / "a.py"
    pf_cr.write_bytes(
        ('\r# coding: utf-8\r# @seihon-start: R-1\rdef f(): return "é"\r# @seihon-end: R-1\r').encode("utf-8")
    )
    rb, rcb = ti.run_trace_build(p_cr, strict=True)
    assert rcb == 0 and rb["counts"]["bindings"] == 1 and rb["counts"]["unparseable_files"] == 0, rb
    pf_cr.write_bytes(
        ('\r# coding: latin-1\r# @seihon-start: R-1\rdef f(): return "é"\r# @seihon-end: R-1\r').encode("utf-8")
    )
    rd, rcd = ti.run_trace_diff(p_cr, strict=True)
    assert rcd == 1 and rd["status"] == "impacted" and rd["impacted_ids"] == ["R-1"], rd
    assert any(c["change_type"] == "content_changed" for c in rd["changes"]), rd

    # 2) MAJOR-58-02: punycode 等の復号 UnicodeError / 非テキストコーデック LookupError は終了2ではなく unparseable（終了1）へフォールバックする
    for codec_name in ("punycode", "base64", "rot-13"):
        p_uc = tmp_path / f"m58_codec_{codec_name.replace('-', '_')}"
        p_uc.mkdir(parents=True)
        (p_uc / "spec.md").write_text("## R-1 Test\n", encoding="utf-8")
        pf_uc = p_uc / "a.py"
        pf_uc.write_text("# @seihon: R-1\ndef f(): return 1\n", encoding="utf-8")
        assert ti.run_trace_build(p_uc, strict=True)[1] == 0
        pf_uc.write_text(f"# coding: {codec_name}\n# @seihon: R-1\ndef f(): return 1\n", encoding="utf-8")
        rd_u, rcd_u = ti.run_trace_diff(p_uc, strict=True, update_baseline=True)
        assert rcd_u == 1 and rd_u["baseline_updated"] is False and rd_u["impacted_ids"] == ["R-1"], (codec_name, rd_u)
        assert any(c["change_type"] == "unparseable" for c in rd_u["changes"]), (codec_name, rd_u)
        rb_u, rcb_u = ti.run_trace_build(p_uc, strict=True)
        assert rcb_u == 1 and rb_u["counts"]["unparseable_files"] == 1 and rb_u["baseline_updated"] is False, (
            codec_name,
            rb_u,
        )


def test_audit_pass59_regressions_python_decoded_surrogate_fallback(tmp_path):
    """MAJOR-59-01（unicode_escape / raw_unicode_escape / utf-7 復号後の孤立サロゲートで終了2にせず unparseable へフォールバック）を検証する。"""
    cases = [
        ("unicode_escape", "# coding: unicode_escape\n", "# \\ud800\n"),
        ("raw_unicode_escape", "# coding: raw_unicode_escape\n", "# \\ud800\n"),
        ("utf_7", "# coding: utf-7\n", "# +2AA-\n"),
    ]
    for label, header, comment_line in cases:
        # 1) 変更後 diff: 終了1・unparseable・impacted_ids=["R-1"]・baseline_updated=False
        p_diff = tmp_path / f"m59_diff_{label}"
        p_diff.mkdir(parents=True)
        (p_diff / "d.md").write_text("## R-1\n", encoding="utf-8")
        pf = p_diff / "x.py"
        pf.write_text("# @seihon: R-1\ndef f(): return 1\n" + comment_line, encoding="utf-8")
        rb0, rcb0 = ti.run_trace_build(p_diff, strict=True)
        assert rcb0 == 0 and rb0["counts"]["bindings"] == 1 and rb0["baseline_updated"] is True, (label, rb0)
        pf.write_text(header + "# @seihon: R-1\ndef f(): return 1\n" + comment_line, encoding="utf-8")
        rd, rcd = ti.run_trace_diff(p_diff, strict=True, update_baseline=True)
        assert rcd == 1 and rd["baseline_updated"] is False and rd["impacted_ids"] == ["R-1"], (label, rd)
        assert any(c["change_type"] == "unparseable" for c in rd["changes"]), (label, rd)

        # 2) 初回 build: 終了1・unparseable_files=1・baseline_updated=False
        p_bld = tmp_path / f"m59_build_{label}"
        p_bld.mkdir(parents=True)
        (p_bld / "d.md").write_text("## R-1\n", encoding="utf-8")
        (p_bld / "x.py").write_text(header + "# @seihon: R-1\ndef f(): return 1\n" + comment_line, encoding="utf-8")
        rb1, rcb1 = ti.run_trace_build(p_bld, strict=True)
        assert rcb1 == 1 and rb1["counts"]["unparseable_files"] == 1 and rb1["baseline_updated"] is False, (label, rb1)


def test_audit_pass60_regressions_rust_unterminated_char_and_lifetimes(tmp_path):
    """Rust（Layer 2B 移管後）のライフタイム・文字リテラル変更検知と専用行アンカー拒否を検証する。"""
    p_d = tmp_path / "m60_rs_diff"
    p_d.mkdir(parents=True)
    (p_d / "spec.md").write_text("## R-1\n", encoding="utf-8")
    rf = p_d / "a.rs"
    rf.write_text("// @seihon-file: R-1\nconst C: char = '\\n';\n", encoding="utf-8")
    assert ti.run_trace_build(p_d, strict=True)[1] == 0
    rf.write_text("// @seihon-file: R-1\nconst C: char = 'ab';\n", encoding="utf-8")
    rd, rcd = ti.run_trace_diff(p_d, strict=True)
    assert rcd == 1 and rd["impacted_ids"] == ["R-1"], rd
    assert any(c["change_type"] == "content_changed" for c in rd["changes"]), rd

    # 正当なライフタイム・ラベル・複数行文字列・マクロトークン木を含む Rust ファイルが診断0件で通過する
    p_ok = tmp_path / "m60_rs_lifetimes_ok"
    p_ok.mkdir(parents=True)
    (p_ok / "spec.md").write_text("## R-1\n", encoding="utf-8")
    (p_ok / "ok.rs").write_text(
        "// @seihon-file: R-1\n"
        "fn f<'a, 'r#type>(x: &'a str, _y: &'static str, _z: &'_ str) -> char {\n"
        "    let _s = \"' // @seihon: R-1\n\";\n"
        "    'outer: loop { break 'outer '\\n'; }\n"
        "}\n",
        encoding="utf-8",
    )
    rb_ok, rcb_ok = ti.run_trace_build(p_ok, strict=True)
    assert rcb_ok == 0 and rb_ok["counts"]["bindings"] == 1 and rb_ok["counts"]["unparseable_files"] == 0, rb_ok


def test_audit_pass61_regressions_rust_comment_token_boundary(tmp_path):
    """MAJOR-61-01（Rust のコメント除去で 1/**/.0 が 1.0 へ癒合して変更を見逃す問題）をファイル全体・明示範囲で検証する。"""
    macro_def = (
        "macro_rules! value {\n"
        "    ($x:literal) => { 1 };\n"
        "    ($x:literal . $y:literal) => { 2 };\n"
        "}\n"
    )
    modes = [
        (
            "file",
            "// @seihon-file: R-1\n" + macro_def + 'fn main() { println!("{}", value!(1/**/.0)); }\n',
            "// @seihon-file: R-1\n" + macro_def + 'fn main() { println!("{}", value!(1.0)); }\n',
        ),
        (
            "range",
            macro_def
            + "// @seihon-start: R-1\n"
            + 'fn main() { println!("{}", value!(1/**/.0)); }\n'
            + "// @seihon-end: R-1\n",
            macro_def
            + "// @seihon-start: R-1\n"
            + 'fn main() { println!("{}", value!(1.0)); }\n'
            + "// @seihon-end: R-1\n",
        ),
    ]
    for mode, before, after in modes:
        p = tmp_path / f"m61_rs_{mode}"
        p.mkdir(parents=True)
        (p / "spec.md").write_text("## R-1\n", encoding="utf-8")
        rf = p / "a.rs"
        rf.write_text(before, encoding="utf-8")
        rb, rcb = ti.run_trace_build(p, strict=True)
        assert rcb == 0 and rb["counts"]["bindings"] == 1 and rb["counts"]["unparseable_files"] == 0, (mode, rb)
        rf.write_text(after, encoding="utf-8")
        rd, rcd = ti.run_trace_diff(p, strict=True)
        assert rcd == 1 and rd["status"] == "impacted" and rd["impacted_ids"] == ["R-1"], (mode, rd)
        assert any(c["change_type"] == "content_changed" for c in rd["changes"]), (mode, rd)


def test_audit_pass62_regressions_rust_literal_suffix_and_underscore_float(tmp_path):
    """MAJOR-62-01（Rust 文字列接尾辞融合）と MAJOR-62-02（数値末尾 _ と小数点融合）をファイル全体・明示範囲で検証する。"""
    macro_def = (
        "macro_rules! value {\n"
        "    ($x:literal) => { 1 };\n"
        "    ($x:literal . $y:literal) => { 2 };\n"
        "    ($x:literal $y:ident) => { 3 };\n"
        "}\n"
    )
    expr_pairs = [
        ("str_suffix", 'value!("a"/**/foo)', 'value!("a"foo)'),
        ("raw_str_suffix", 'value!(r#"a"#/**/foo)', 'value!(r#"a"#foo)'),
        ("underscore_dot", "value!(1_/**/.0)", "value!(1_.0)"),
    ]
    for label, before_expr, after_expr in expr_pairs:
        variants = [
            (
                "file",
                "// @seihon-file: R-1\n" + macro_def + f'fn main() {{ println!("{{}}", {before_expr}); }}\n',
                "// @seihon-file: R-1\n" + macro_def + f'fn main() {{ println!("{{}}", {after_expr}); }}\n',
            ),
            (
                "range",
                macro_def
                + "// @seihon-start: R-1\n"
                + f'fn main() {{ println!("{{}}", {before_expr}); }}\n'
                + "// @seihon-end: R-1\n",
                macro_def
                + "// @seihon-start: R-1\n"
                + f'fn main() {{ println!("{{}}", {after_expr}); }}\n'
                + "// @seihon-end: R-1\n",
            ),
        ]
        for mode, before, after in variants:
            p = tmp_path / f"m62_{label}_{mode}"
            p.mkdir(parents=True)
            (p / "spec.md").write_text("## R-1\n", encoding="utf-8")
            rf = p / "a.rs"
            rf.write_text(before, encoding="utf-8")
            rb, rcb = ti.run_trace_build(p, strict=True)
            assert rcb == 0 and rb["counts"]["bindings"] == 1 and rb["counts"]["unparseable_files"] == 0, (label, mode, rb)
            rf.write_text(after, encoding="utf-8")
            rd, rcd = ti.run_trace_diff(p, strict=True)
            assert rcd == 1 and rd["status"] == "impacted" and rd["impacted_ids"] == ["R-1"], (label, mode, rd)
            assert any(c["change_type"] == "content_changed" for c in rd["changes"]), (label, mode, rd)


def test_audit_pass63_regressions_css_exponent_comment_boundary(tmp_path):
    """MAJOR-63-01（CSS 指数表記 1e/**/+2px vs 1e+2px のコメント境界消失）を file・range 両スコープと e/E で検証する。"""
    for exp_ch in ("e", "E"):
        for mode, before, after in [
            (
                "file",
                f"/* @seihon-file: R-1 */\na {{ width: 10px; width: 1{exp_ch}/**/+2px; }}\n",
                f"/* @seihon-file: R-1 */\na {{ width: 10px; width: 1{exp_ch}+2px; }}\n",
            ),
            (
                "range",
                f"/* @seihon-start: R-1 */\na {{ width: 10px; width: 1{exp_ch}/**/+2px; }}\n/* @seihon-end: R-1 */\n",
                f"/* @seihon-start: R-1 */\na {{ width: 10px; width: 1{exp_ch}+2px; }}\n/* @seihon-end: R-1 */\n",
            ),
        ]:
            p = tmp_path / f"m63_css_{exp_ch}_{mode}"
            p.mkdir(parents=True)
            (p / "spec.md").write_text("## R-1\n", encoding="utf-8")
            cf = p / "a.css"
            cf.write_text(before, encoding="utf-8")
            rb, rcb = ti.run_trace_build(p, strict=True)
            assert rcb == 0 and rb["counts"]["bindings"] == 1 and rb["counts"]["unparseable_files"] == 0, (exp_ch, mode, rb)
            cf.write_text(after, encoding="utf-8")
            rd, rcd = ti.run_trace_diff(p, strict=True)
            assert rcd == 1 and rd["status"] == "impacted" and rd["impacted_ids"] == ["R-1"], (exp_ch, mode, rd)
            assert any(c["change_type"] == "content_changed" for c in rd["changes"]), (exp_ch, mode, rd)


def test_audit_pass64_regressions_css_unicode_range_and_non_url_tokens(tmp_path):
    """MAJOR-64-01（CSS unicode-range U+/**/ABCD）と MAJOR-64-02（1url/#url/@url の url() 誤認）を検証する。"""
    # 1) MAJOR-64-01: unicode-range の U+/**/ABCD -> U+ABCD を file・range 両スコープで検知する
    for mode, before, after in [
        (
            "file",
            "/* @seihon-file: R-1 */\n@font-face{font-family:x;src:url(x);unicode-range:U+/**/ABCD}\n",
            "/* @seihon-file: R-1 */\n@font-face{font-family:x;src:url(x);unicode-range:U+ABCD}\n",
        ),
        (
            "range",
            "/* @seihon-start: R-1 */\n@font-face{font-family:x;src:url(x);unicode-range:U+/**/ABCD}\n/* @seihon-end: R-1 */\n",
            "/* @seihon-start: R-1 */\n@font-face{font-family:x;src:url(x);unicode-range:U+ABCD}\n/* @seihon-end: R-1 */\n",
        ),
    ]:
        p = tmp_path / f"m64_ur_{mode}"
        p.mkdir(parents=True)
        (p / "spec.md").write_text("## R-1 Test\n", encoding="utf-8")
        cf = p / "test.css"
        cf.write_text(before, encoding="utf-8")
        rb, rcb = ti.run_trace_build(p, strict=True)
        assert rcb == 0 and rb["counts"]["bindings"] == 1 and rb["counts"]["unparseable_files"] == 0, (mode, rb)
        cf.write_text(after, encoding="utf-8")
        rd, rcd = ti.run_trace_diff(p, strict=True)
        assert rcd == 1 and rd["status"] == "impacted" and rd["impacted_ids"] == ["R-1"], (mode, rd)
        assert any(c["change_type"] == "content_changed" for c in rd["changes"]), (mode, rd)

    # 2) MAJOR-64-02: dimension（1url/1URL/1.5url）・hash（#url/#1url）・at-keyword（@url）の括弧内実アンカーを抽出する
    for label, before_css, after_css in [
        ("dim_lower", "a{--src:1url(/*@seihon-file:R-1*/)}\n", "a{--src:2url(/*@seihon-file:R-1*/)}\n"),
        ("dim_upper", "a{--src:1URL(/*@seihon-file:R-1*/)}\n", "a{--src:2URL(/*@seihon-file:R-1*/)}\n"),
        ("dim_float", "a{--src:1.5url(/*@seihon-file:R-1*/)}\n", "a{--src:2.5url(/*@seihon-file:R-1*/)}\n"),
        ("hash_url", "a{--src:#url(/*@seihon-file:R-1*/)}\n", "a{--src:#url(/*@seihon-file:R-1*/)}b{}\n"),
        ("at_url", "a{--src:@url(/*@seihon-file:R-1*/)}\n", "a{--src:@url(/*@seihon-file:R-1*/)}b{}\n"),
    ]:
        p = tmp_path / f"m64_tok_{label}"
        p.mkdir(parents=True)
        (p / "spec.md").write_text("## R-1 Test\n", encoding="utf-8")
        cf = p / "test.css"
        cf.write_text(before_css, encoding="utf-8")
        rb, rcb = ti.run_trace_build(p, strict=True)
        assert rcb == 0 and rb["counts"]["bindings"] == 1 and rb["counts"]["unparseable_files"] == 0, (label, rb)
        cf.write_text(after_css, encoding="utf-8")
        rd, rcd = ti.run_trace_diff(p, strict=True)
        assert rcd == 1 and rd["status"] == "impacted" and rd["impacted_ids"] == ["R-1"], (label, rd)
        assert any(c["change_type"] == "content_changed" for c in rd["changes"]), (label, rd)


def test_audit_pass65_regressions_css_non_ascii_ws_and_cdo_url(tmp_path):
    """MAJOR-65-01（CSS 非ASCII識別子 U+1680 のコメント境界）と MAJOR-65-02（CDO/CDC 直後の url() 保護）を検証する。"""
    # 1) MAJOR-65-01: U+1680 は CSS 空白ではなく非ASCII識別子のため 1/**/\u1680px -> 1\u1680px を検知する
    for mode, before, after in [
        ("file", "/* @seihon-file: R-1 */\na{--x:1/**/\u1680px}\n", "/* @seihon-file: R-1 */\na{--x:1\u1680px}\n"),
        (
            "range",
            "/* @seihon-start: R-1 */\na{--x:1/**/\u1680px}\n/* @seihon-end: R-1 */\n",
            "/* @seihon-start: R-1 */\na{--x:1\u1680px}\n/* @seihon-end: R-1 */\n",
        ),
    ]:
        p = tmp_path / f"m65_u1680_{mode}"
        p.mkdir(parents=True)
        (p / "spec.md").write_text("## R-1 Title\n", encoding="utf-8")
        cf = p / "a.css"
        cf.write_text(before, encoding="utf-8")
        rb, rcb = ti.run_trace_build(p, strict=True)
        assert rcb == 0 and rb["counts"]["bindings"] == 1 and rb["counts"]["unparseable_files"] == 0, (mode, rb)
        cf.write_text(after, encoding="utf-8")
        rd, rcd = ti.run_trace_diff(p, strict=True)
        assert rcd == 1 and rd["status"] == "impacted" and rd["impacted_ids"] == ["R-1"], (mode, rd)
        assert any(c["change_type"] == "content_changed" for c in rd["changes"]), (mode, rd)

    # 2) MAJOR-65-02: CDO（<!--）および CDC（-->）直後の url(...) を独立保護し変更検知・偽アンカー除外する
    for tok_name, prefix in [("cdo", "<!--"), ("cdc", "-->")]:
        for mode, before, after in [
            (
                "file",
                f"/* @seihon-file: R-1 */\na{{--x:{prefix}url(/*red*/)}}\n",
                f"/* @seihon-file: R-1 */\na{{--x:{prefix}url(/*blue*/)}}\n",
            ),
            (
                "range",
                f"/* @seihon-start: R-1 */\na{{--x:{prefix}url(/*red*/)}}\n/* @seihon-end: R-1 */\n",
                f"/* @seihon-start: R-1 */\na{{--x:{prefix}url(/*blue*/)}}\n/* @seihon-end: R-1 */\n",
            ),
        ]:
            p = tmp_path / f"m65_{tok_name}_{mode}"
            p.mkdir(parents=True)
            (p / "spec.md").write_text("## R-1 Title\n", encoding="utf-8")
            cf = p / "a.css"
            cf.write_text(before, encoding="utf-8")
            rb, rcb = ti.run_trace_build(p, strict=True)
            assert rcb == 0 and rb["counts"]["bindings"] == 1 and rb["counts"]["unparseable_files"] == 0, (tok_name, mode, rb)
            cf.write_text(after, encoding="utf-8")
            rd, rcd = ti.run_trace_diff(p, strict=True)
            assert rcd == 1 and rd["status"] == "impacted" and rd["impacted_ids"] == ["R-1"], (tok_name, mode, rd)
            assert any(c["change_type"] == "content_changed" for c in rd["changes"]), (tok_name, mode, rd)

        # 偽アンカーが登録されないこと
        p_fk = tmp_path / f"m65_{tok_name}_fake"
        p_fk.mkdir(parents=True)
        (p_fk / "spec.md").write_text("## R-1 Title\n", encoding="utf-8")
        (p_fk / "a.css").write_text(f"a{{--x:{prefix}url(/*@seihon-file:R-1*/)}}\n", encoding="utf-8")
        rb_fk, rcb_fk = ti.run_trace_build(p_fk, strict=True)
        assert rcb_fk == 0 and rb_fk["counts"]["bindings"] == 0 and rb_fk["counts"]["errors"] == 0, (tok_name, rb_fk)


def test_audit_pass66_regressions_css_nul_preprocessing_and_structured_boundary(tmp_path):
    """MAJOR-66-01（CSS U+0000 入力前処理）と MAJOR-66-02（内部境界と実入力 \\x1f/\\x1e の非衝突）を検証する。"""
    # 1) MAJOR-66-01: W3C CSS Syntax §3.3 に従い U+0000 を U+FFFD（非ASCII識別子）として扱う
    nul_cases = [
        ("num_nul_ident", "a{--x:1/**/\x00px}\n", "a{--x:1\x00px}\n"),
        ("nul_ident_merge", "a{--x:\x00/**/px}\n", "a{--x:\x00px}\n"),
        ("hash_nul", "a{--x:#/**/\x00}\n", "a{--x:#\x00}\n"),
        ("at_nul", "@/**/\x00{}\n", "@\x00{}\n"),
        ("nul_fn", "a{--x:\x00/**/()}\n", "a{--x:\x00()}\n"),
    ]
    for label, b_body, a_body in nul_cases:
        for mode, before, after in [
            ("file", f"/* @seihon-file: R-1 */\n{b_body}", f"/* @seihon-file: R-1 */\n{a_body}"),
            (
                "range",
                f"/* @seihon-start: R-1 */\n{b_body}/* @seihon-end: R-1 */\n",
                f"/* @seihon-start: R-1 */\n{a_body}/* @seihon-end: R-1 */\n",
            ),
        ]:
            p = tmp_path / f"m66_nul_{label}_{mode}"
            p.mkdir(parents=True)
            (p / "spec.md").write_text("## R-1 Title\n", encoding="utf-8")
            cf = p / "a.css"
            cf.write_text(before, encoding="utf-8")
            rb, rcb = ti.run_trace_build(p, strict=True)
            assert rcb == 0 and rb["counts"]["bindings"] == 1 and rb["counts"]["unparseable_files"] == 0, (label, mode, rb)
            cf.write_text(after, encoding="utf-8")
            rd, rcd = ti.run_trace_diff(p, strict=True)
            assert rcd == 1 and rd["status"] == "impacted" and rd["impacted_ids"] == ["R-1"], (label, mode, rd)
            assert any(c["change_type"] == "content_changed" for c in rd["changes"]), (label, mode, rd)

    # U+0000 接頭辞識別子（-\x00url / #\x00url / 1\x00url）直後のコメントは url() ではなく実コメントとして扱う
    for label, before_css, after_css in [
        ("neg_nul_url", "a{--x:-\x00url(/*@seihon-file:R-1*/)}\n", "a{--x:-\x00url(/*@seihon-file:R-1*/)}b{}\n"),
        ("dim_nul_url", "a{--x:1\x00url(/*@seihon-file:R-1*/)}\n", "a{--x:1\x00url(/*@seihon-file:R-1*/)}b{}\n"),
    ]:
        p = tmp_path / f"m66_nul_tok_{label}"
        p.mkdir(parents=True)
        (p / "spec.md").write_text("## R-1 Title\n", encoding="utf-8")
        cf = p / "a.css"
        cf.write_text(before_css, encoding="utf-8")
        rb, rcb = ti.run_trace_build(p, strict=True)
        assert rcb == 0 and rb["counts"]["bindings"] == 1 and rb["counts"]["unparseable_files"] == 0, (label, rb)
        cf.write_text(after_css, encoding="utf-8")
        rd, rcd = ti.run_trace_diff(p, strict=True)
        assert rcd == 1 and rd["status"] == "impacted" and rd["impacted_ids"] == ["R-1"], (label, rd)
        assert any(c["change_type"] == "content_changed" for c in rd["changes"]), (label, rd)

    # 2) MAJOR-66-02: 構造化シリアライズにより内部境界と実入力の \x1f・\x1e が衝突しないこと
    sentinel_cases = [
        ("x1f_collision", "a{--x:1/**/px}\n", "a{--x:1\x1fpx}\n"),
        ("x1e_escape_collision", ".\\61 /*note*/.b{}\n", ".\\61 \x1e.b{}\n"),
        ("x1e_wrap_collision", ".\\61 .b{}\n", ".\x1e\\61 \x1e.b{}\n"),
    ]
    for label, b_body, a_body in sentinel_cases:
        for mode, before, after in [
            ("file", f"/* @seihon-file: R-1 */\n{b_body}", f"/* @seihon-file: R-1 */\n{a_body}"),
            (
                "range",
                f"/* @seihon-start: R-1 */\n{b_body}/* @seihon-end: R-1 */\n",
                f"/* @seihon-start: R-1 */\n{a_body}/* @seihon-end: R-1 */\n",
            ),
        ]:
            p = tmp_path / f"m66_sent_{label}_{mode}"
            p.mkdir(parents=True)
            (p / "spec.md").write_text("## R-1 Title\n", encoding="utf-8")
            cf = p / "a.css"
            cf.write_text(before, encoding="utf-8")
            rb, rcb = ti.run_trace_build(p, strict=True)
            assert rcb == 0 and rb["counts"]["bindings"] == 1 and rb["counts"]["unparseable_files"] == 0, (label, mode, rb)
            cf.write_text(after, encoding="utf-8")
            rd, rcd = ti.run_trace_diff(p, strict=True)
            assert rcd == 1 and rd["status"] == "impacted" and rd["impacted_ids"] == ["R-1"], (label, mode, rd)
            assert any(c["change_type"] == "content_changed" for c in rd["changes"]), (label, mode, rd)

    # 連続 CSS コメントの増減（1/**/px -> 1/**//**/px）は cosmetic_only のまま
    p_cos = tmp_path / "m66_consecutive_css_comment_cosmetic"
    p_cos.mkdir(parents=True)
    (p_cos / "spec.md").write_text("## R-1 Title\n", encoding="utf-8")
    cf_cos = p_cos / "a.css"
    cf_cos.write_text("/* @seihon-file: R-1 */\na{--x:1/**/px}\n", encoding="utf-8")
    assert ti.run_trace_build(p_cos, strict=True)[1] == 0
    cf_cos.write_text("/* @seihon-file: R-1 */\na{--x:1/**//**/px}\n", encoding="utf-8")
    rd_cos, rcd_cos = ti.run_trace_diff(p_cos, strict=True)
    assert rcd_cos == 0 and rd_cos["status"] == "unchanged" and rd_cos["impacted_ids"] == []


def test_audit_pass67_regressions_css_escape_terminator_comment_boundary(tmp_path):
    """MAJOR-67-01（CSS エスケープ終端空白直後のコメント境界消失による関数化・識別子癒合の見逃し）を検証する。"""
    cases = [
        ("url_func", 'a{background:ur\\6c /**/("x")}\n', 'a{background:ur\\6c ("x")}\n'),
        ("url_func_nl", 'a{background:ur\\6c\n/**/("x")}\n', 'a{background:ur\\6c\n("x")}\n'),
        ("ident_call", "a{--x:\\61 /**/()}\n", "a{--x:\\61 ()}\n"),
        ("rgba_call", "a{color:rgb\\61 /**/(0,0,0,1)}\n", "a{color:rgb\\61 (0,0,0,1)}\n"),
        ("ident_merge", "a{--x:\\61 /**/b}\n", "a{--x:\\61 b}\n"),
        ("hash_merge", "a{--x:#\\61 /**/b}\n", "a{--x:#\\61 b}\n"),
    ]
    for label, b_body, a_body in cases:
        for mode, before, after in [
            ("file", f"/* @seihon-file: R-1 */\n{b_body}", f"/* @seihon-file: R-1 */\n{a_body}"),
            (
                "range",
                f"/* @seihon-start: R-1 */\n{b_body}/* @seihon-end: R-1 */\n",
                f"/* @seihon-start: R-1 */\n{a_body}/* @seihon-end: R-1 */\n",
            ),
        ]:
            p = tmp_path / f"m67_{label}_{mode}"
            p.mkdir(parents=True)
            (p / "spec.md").write_text("## R-1 Title\n", encoding="utf-8")
            cf = p / "a.css"
            cf.write_text(before, encoding="utf-8")
            rb, rcb = ti.run_trace_build(p, strict=True)
            assert rcb == 0 and rb["counts"]["bindings"] == 1 and rb["counts"]["unparseable_files"] == 0, (label, mode, rb)
            cf.write_text(after, encoding="utf-8")
            rd, rcd = ti.run_trace_diff(p, strict=True)
            assert rcd == 1 and rd["status"] == "impacted" and rd["impacted_ids"] == ["R-1"], (label, mode, rd)
            assert rd["baseline_updated"] is False
            assert any(c["change_type"] == "content_changed" for c in rd["changes"]), (label, mode, rd)





def test_audit_pass68_regressions_java_unicode_escape_and_currency_comment_boundary(tmp_path):
    """MAJOR-68-01（Java Unicode エスケープ・通貨記号・識別子無視文字の直前後コメント境界消失）を検証する。"""
    cases = [
        (
            "unicode_escape_ident",
            "class T { int intx; void f(){int/**/\\u0078=1;} }\n",
            "class T { int intx; void f(){int\\u0078=1;} }\n",
        ),
        (
            "currency_ident",
            "class T { int int€x; void f(){int/**/€x=1;} }\n",
            "class T { int int€x; void f(){int€x=1;} }\n",
        ),
        (
            "ignorable_cf_ident",
            "class T { void f(){int/**/\u200bx=1;} }\n",
            "class T { void f(){int\u200bx=1;} }\n",
        ),
        (
            "unicode_escape_exponent",
            "class T { double d = 1\\u0065/**/+2; }\n",
            "class T { double d = 1\\u0065+2; }\n",
        ),
        (
            "unicode_escape_operator",
            "class T { int f(int a, int b){ return a+/**/\\u002bb; } }\n",
            "class T { int f(int a, int b){ return a+\\u002bb; } }\n",
        ),
    ]
    for label, b_body, a_body in cases:
        for mode, before, after in [
            ("file", f"/* @seihon-file: R-1 */\n{b_body}", f"/* @seihon-file: R-1 */\n{a_body}"),
            (
                "range",
                f"/* @seihon-start: R-1 */\n{b_body}/* @seihon-end: R-1 */\n",
                f"/* @seihon-start: R-1 */\n{a_body}/* @seihon-end: R-1 */\n",
            ),
        ]:
            p = tmp_path / f"m68_{label}_{mode}"
            p.mkdir(parents=True)
            (p / "spec.md").write_text("## R-1 Title\n", encoding="utf-8")
            jf = p / "T.java"
            jf.write_text(before, encoding="utf-8")
            rb, rcb = ti.run_trace_build(p, strict=True)
            assert rcb == 0 and rb["counts"]["bindings"] == 1 and rb["counts"]["unparseable_files"] == 0, (label, mode, rb)
            jf.write_text(after, encoding="utf-8")
            rd, rcd = ti.run_trace_diff(p, strict=True)
            assert rcd == 1 and rd["status"] == "impacted" and rd["impacted_ids"] == ["R-1"], (label, mode, rd)
            assert rd["baseline_updated"] is False
            assert any(c["change_type"] == "content_changed" for c in rd["changes"]), (label, mode, rd)




def test_audit_pass69_regressions_c_angle_header_name_and_java_out_of_range_escape(tmp_path):
    """MAJOR-69-01（C/C++ 山括弧ヘッダー名保護）と MINOR-69-01（Java 範囲外 Unicode エスケープ編集の無影響維持）を検証する。"""
    # 1) MAJOR-69-01: C/C++ 山括弧ヘッダー名内の空白・`//`・`/*` 変更を file・range 両スコープで検知する
    c_cases = [
        ("spaces", ".c", "#include <a  b.h>\n", "#include <a b.h>\n"),
        ("double_slash", ".c", "#include <a//b.h>\n", "#include <a//c.h>\n"),
        ("block_comment_like", ".c", "#include <a/*x*/.h>\n", "#include <a/*y*/.h>\n"),
        ("comment_before_header", ".c", "#include /* c */ <a  b.h>\n", "#include /* c */ <a b.h>\n"),
        ("digraph_include", ".c", "%:include <a  b.h>\n", "%:include <a b.h>\n"),
        ("has_include", ".c", "#if __has_include(<a  b.h>)\nint x = 1;\n#endif\n", "#if __has_include(<a b.h>)\nint x = 1;\n#endif\n"),
        ("cpp_header_unit", ".cpp", "import <a  b.h>;\n", "import <a b.h>;\n"),
    ]
    for label, ext, b_body, a_body in c_cases:
        for mode, before, after in [
            ("file", f"/* @seihon-file: R-1 */\n{b_body}", f"/* @seihon-file: R-1 */\n{a_body}"),
            (
                "range",
                f"/* @seihon-start: R-1 */\n{b_body}/* @seihon-end: R-1 */\n",
                f"/* @seihon-start: R-1 */\n{a_body}/* @seihon-end: R-1 */\n",
            ),
        ]:
            p = tmp_path / f"m69_c_{label}_{mode}"
            p.mkdir(parents=True)
            (p / "spec.md").write_text("## R-1 Title\n", encoding="utf-8")
            cf = p / f"a{ext}"
            cf.write_text(before, encoding="utf-8")
            rb, rcb = ti.run_trace_build(p, strict=True)
            assert rcb == 0 and rb["counts"]["bindings"] == 1 and rb["counts"]["unparseable_files"] == 0, (label, mode, rb)
            cf.write_text(after, encoding="utf-8")
            rd, rcd = ti.run_trace_diff(p, strict=True)
            assert rcd == 1 and rd["status"] == "impacted" and rd["impacted_ids"] == ["R-1"], (label, mode, rd)
            assert rd["baseline_updated"] is False
            assert any(c["change_type"] == "content_changed" for c in rd["changes"]), (label, mode, rd)



    # 偽アンカー除外（行中埋め込み）と Layer 2B 生範囲ハッシュ確認
    p_fk = tmp_path / "m69_c_fake"
    p_fk.mkdir(parents=True)
    (p_fk / "spec.md").write_text("## R-1 Title\n", encoding="utf-8")
    (p_fk / "a.c").write_text("#include <a/* @seihon-file: R-1 */.h>\n", encoding="utf-8")
    rb_fk, rcb_fk = ti.run_trace_build(p_fk, strict=True)
    assert rcb_fk == 0 and rb_fk["counts"]["bindings"] == 0 and rb_fk["counts"]["unparseable_files"] == 0

    b_raw, d_raw, is_unp = ti.analyze_generic_file("/* @seihon-file: R-1 */\n#include <unclosed.h\n", b"", "bad.c", ".c")
    assert is_unp is False and d_raw == [] and len(b_raw) == 1 and b_raw[0]["parse_mode"] == "generic_raw_range"

    # 2) MINOR-69-01: Java で範囲外コメントを `// A` -> `// \u0041` へ変更しても無変更範囲と file スコープが unchanged を維持する
    for mode, before_java, after_java in [
        (
            "range",
            "// A\n/* @seihon-start: R-1 */\nclass T { int x=/**/1; }\n/* @seihon-end: R-1 */\n",
            "// \\u0041\n/* @seihon-start: R-1 */\nclass T { int x=/**/1; }\n/* @seihon-end: R-1 */\n",
        ),
        (
            "file",
            "// A\n/* @seihon-file: R-1 */\nclass T { int x=/**/1; }\n",
            "// \\u0041\n/* @seihon-file: R-1 */\nclass T { int x=/**/1; }\n",
        ),
    ]:
        p_j = tmp_path / f"m69_java_{mode}"
        p_j.mkdir(parents=True)
        (p_j / "spec.md").write_text("## R-1 Title\n", encoding="utf-8")
        jf = p_j / "T.java"
        jf.write_text(before_java, encoding="utf-8")
        rb_j, rcb_j = ti.run_trace_build(p_j, strict=True)
        assert rcb_j == 0 and rb_j["counts"]["bindings"] == 1
        jf.write_text(after_java, encoding="utf-8")
        rd_j, rcd_j = ti.run_trace_diff(p_j, strict=True)
        assert rcd_j == 0 and rd_j["status"] == "unchanged" and rd_j["impacted_ids"] == [], (mode, rd_j)


def test_audit_pass70_regressions_cpp20_header_unit_comment_export_and_attr(tmp_path):
    """MAJOR-70-01（C++20 ヘッダーユニットの `export import`・`;` 前コメント・属性付き構文）を検証する。"""
    cases = [
        ("comment_before_semi", ".cpp", "import <a  b.h> /*c*/;\n", "import <a b.h> /*c*/;\n"),
        ("multiline_comment_before_semi", ".cpp", "import <a  b.h> /*\n*/;\n", "import <a b.h> /*\n*/;\n"),
        ("export_import", ".cpp", "export module M;\nexport import <a  b.h>;\n", "export module M;\nexport import <a b.h>;\n"),
        (
            "export_comment_attr",
            ".cpp",
            "export module M;\nexport /*c*/ import /*c*/ <a  b.h> [[maybe_unused]] /*c*/;\n",
            "export module M;\nexport /*c*/ import /*c*/ <a b.h> [[maybe_unused]] /*c*/;\n",
        ),
        ("export_import_slash", ".cpp", "export module M;\nexport import <a//b.h> /*c*/;\n", "export module M;\nexport import <a//c.h> /*c*/;\n"),
        ("header_ext_export_import", ".hpp", "export import <a  b.h> /*c*/;\n", "export import <a b.h> /*c*/;\n"),
    ]
    for label, ext, b_body, a_body in cases:
        for mode, before, after in [
            ("file", f"/* @seihon-file: R-1 */\n{b_body}", f"/* @seihon-file: R-1 */\n{a_body}"),
            (
                "range",
                f"/* @seihon-start: R-1 */\n{b_body}/* @seihon-end: R-1 */\n",
                f"/* @seihon-start: R-1 */\n{a_body}/* @seihon-end: R-1 */\n",
            ),
        ]:
            p = tmp_path / f"m70_{label}_{mode}"
            p.mkdir(parents=True)
            (p / "spec.md").write_text("## R-1 Test\n", encoding="utf-8")
            cf = p / f"m{ext}"
            cf.write_text(before, encoding="utf-8")
            rb, rcb = ti.run_trace_build(p, strict=True)
            assert rcb == 0 and rb["counts"]["bindings"] == 1 and rb["counts"]["unparseable_files"] == 0, (label, mode, rb)
            cf.write_text(after, encoding="utf-8")
            rd, rcd = ti.run_trace_diff(p, strict=True)
            assert rcd == 1 and rd["status"] == "impacted" and rd["impacted_ids"] == ["R-1"], (label, mode, rd)
            assert rd["baseline_updated"] is False
            assert any(c["change_type"] == "content_changed" for c in rd["changes"]), (label, mode, rd)



    # 対照: 通常の比較演算子 `import < x;` を未閉ヘッダー名と誤認しない
    p_cmp = tmp_path / "m70_normal_compare"
    p_cmp.mkdir(parents=True)
    (p_cmp / "spec.md").write_text("## R-1 Test\n", encoding="utf-8")
    (p_cmp / "m.cpp").write_text("/* @seihon-file: R-1 */\nbool f(int import, int x) { return import < x; }\n", encoding="utf-8")
    rb_cmp, rcb_cmp = ti.run_trace_build(p_cmp, strict=True)
    assert rcb_cmp == 0 and rb_cmp["counts"]["bindings"] == 1 and rb_cmp["counts"]["unparseable_files"] == 0


def test_audit_pass71_regressions_cpp20_header_unit_spaced_attr_comment_and_macro(tmp_path):
    """MAJOR-71-01（C++20 ヘッダーユニット直後の空白入り属性・属性内コメント・空マクロ）を検証する。"""
    cases = [
        ("spaced_brackets", "import <a  b.h> [ [ ] ];\n", "import <a b.h> [ [ ] ];\n"),
        ("attr_comment_close", "import <a  b.h> [[ /* ]] */ ]];\n", "import <a b.h> [[ /* ]] */ ]];\n"),
        ("attr_comment_quote", 'import <a  b.h> [[ /* " */ ]];\n', 'import <a b.h> [[ /* " */ ]];\n'),
        ("trailing_macro", "#define ATTR\nimport <a  b.h> ATTR;\n", "#define ATTR\nimport <a b.h> ATTR;\n"),
    ]
    for label, b_body, a_body in cases:
        for mode, before, after in [
            ("file", f"// @seihon-file: R-1\n{b_body}", f"// @seihon-file: R-1\n{a_body}"),
            (
                "range",
                f"// @seihon-start: R-1\n{b_body}// @seihon-end: R-1\n",
                f"// @seihon-start: R-1\n{a_body}// @seihon-end: R-1\n",
            ),
        ]:
            p = tmp_path / f"m71_{label}_{mode}"
            p.mkdir(parents=True)
            (p / "spec.md").write_text("## R-1 Test\n", encoding="utf-8")
            cf = p / "m.cpp"
            cf.write_text(before, encoding="utf-8")
            rb, rcb = ti.run_trace_build(p, strict=True)
            assert rcb == 0 and rb["counts"]["bindings"] == 1 and rb["counts"]["unparseable_files"] == 0, (label, mode, rb)
            cf.write_text(after, encoding="utf-8")
            rd, rcd = ti.run_trace_diff(p, strict=True)
            assert rcd == 1 and rd["status"] == "impacted" and rd["impacted_ids"] == ["R-1"], (label, mode, rd)
            assert rd["baseline_updated"] is False
            assert any(c["change_type"] == "content_changed" for c in rd["changes"]), (label, mode, rd)


def test_audit_pass73_c_cpp_layer2b_migration_preprocessor_and_header_units(tmp_path):
    """C/C++7拡張子のLayer 2B移管（プリプロセッサ・C++20ヘッダーユニット・範囲外行移動・無印アンカー拒否）を検証する。"""
    # 1) #if 0 内非対称波括弧・代替トークン `%>`・`.h` 初期化式・未閉コメント混入のすべてで変更を確実検知する
    cases = [
        ("c_if0_brace_header", ".cpp", "#if 0\n{\n#endif\nimport <a//b.h>;\n", "#if 0\n{\n#endif\nimport <a//c.h>;\n"),
        ("cpp_digraph_close", ".cpp", "void f() { %>\nimport <a//b.h>;\n", "void f() { %>\nimport <a//c.h>;\n"),
        ("h_init_expr", ".h", "enum { import=1,x=2 };\nint y =\nimport < x && x > 0;\n", "enum { import=1,x=2 };\nint y =\nimport < x && x > 1;\n"),
        ("c_unclosed_change", ".c", "int f(int import,int x){return\nimport < x;\n}\n", "int f(int import,int x){return\nimport < x; /* >\n}\n"),
        ("cpp_macro_brace", ".hpp", "#define BEGIN {\nimport <a  b.h>;\n", "#define BEGIN {\nimport <a b.h>;\n"),
    ]
    for label, ext, b_body, a_body in cases:
        for mode, before, after in [
            ("file", f"// @seihon-file: R-1\n{b_body}", f"// @seihon-file: R-1\n{a_body}"),
            (
                "range",
                f"// @seihon-start: R-1\n{b_body}// @seihon-end: R-1\n",
                f"// @seihon-start: R-1\n{a_body}// @seihon-end: R-1\n",
            ),
        ]:
            p = tmp_path / f"m73_{label}_{mode}"
            p.mkdir(parents=True)
            (p / "spec.md").write_text("## R-1 Test\n", encoding="utf-8")
            cf = p / f"m{ext}"
            cf.write_text(before, encoding="utf-8")
            rb, rcb = ti.run_trace_build(p, strict=True)
            assert rcb == 0 and rb["counts"]["bindings"] == 1 and rb["counts"]["unparseable_files"] == 0, (label, mode, rb)
            cf.write_text(after, encoding="utf-8")
            rd, rcd = ti.run_trace_diff(p, strict=True)
            assert rcd == 1 and rd["status"] == "impacted" and rd["impacted_ids"] == ["R-1"], (label, mode, rd)
            assert rd["baseline_updated"] is False
            assert any(c["change_type"] == "content_changed" for c in rd["changes"]), (label, mode, rd)

    # 2) 専用コメント行の無印 `@seihon: R-1` は全7拡張子で unsupported_anchor_scope (error)
    for ext in (".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp"):
        p_u = tmp_path / f"m73_unsup_{ext[1:]}"
        p_u.mkdir(parents=True)
        (p_u / "spec.md").write_text("## R-1 Test\n", encoding="utf-8")
        (p_u / f"m{ext}").write_text("// @seihon: R-1\nint x = 1;\n", encoding="utf-8")
        rb_u, rcb_u = ti.run_trace_build(p_u, strict=True)
        assert rcb_u == 1 and any(d["code"] == "unsupported_anchor_scope" for d in rb_u["diagnostics"]), (ext, rb_u)

    # 3) 範囲外行追加のみは moved (exit 0) を維持する
    p_mv = tmp_path / "m73_c_moved"
    p_mv.mkdir(parents=True)
    (p_mv / "spec.md").write_text("## R-1 Test\n", encoding="utf-8")
    cf_mv = p_mv / "m.c"
    cf_mv.write_text("// @seihon-start: R-1\nint x = 1;\n// @seihon-end: R-1\n", encoding="utf-8")
    assert ti.run_trace_build(p_mv, strict=True)[1] == 0
    cf_mv.write_text("// header\n\n// @seihon-start: R-1\nint x = 1;\n// @seihon-end: R-1\n", encoding="utf-8")
    rd_mv, rcd_mv = ti.run_trace_diff(p_mv, strict=True)
    assert rcd_mv == 0 and rd_mv["status"] == "unchanged" and rd_mv["impacted_ids"] == []


def test_audit_pass74_regressions_c_ff_vt_marker_and_css_unterminated_string_newline(tmp_path):
    """MAJOR-74-01（C/C++ 専用コメント行の FF/VT 空白）と MAJOR-74-02（CSS 生改行未閉文字列の拒否）を検証する。"""
    # 1) MAJOR-74-01: C/C++ 全7拡張子で FF(\f)・VT(\v) 付き専用コメント行の file・range・無印アンカーを認識する
    for ext in (".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp"):
        for ws_name, ws in (("ff", "\f"), ("vt", "\v")):
            p = tmp_path / f"m74_c_{ext[1:]}_{ws_name}"
            p.mkdir(parents=True)
            (p / "spec.md").write_text("## R-1\n", encoding="utf-8")
            cf = p / f"x{ext}"
            cf.write_text(f"{ws}// @seihon-file: R-1\nint x=1;\n", encoding="utf-8")
            rb, rcb = ti.run_trace_build(p, strict=True)
            assert rcb == 0 and rb["counts"]["bindings"] == 1, (ext, ws_name, rb)
            cf.write_text(f"{ws}// @seihon-file: R-1\nint x=2;\n", encoding="utf-8")
            rd, rcd = ti.run_trace_diff(p, strict=True)
            assert rcd == 1 and rd["status"] == "impacted" and rd["impacted_ids"] == ["R-1"], (ext, ws_name, rd)

            p_r = tmp_path / f"m74_cr_{ext[1:]}_{ws_name}"
            p_r.mkdir(parents=True)
            (p_r / "spec.md").write_text("## R-1\n", encoding="utf-8")
            cfr = p_r / f"x{ext}"
            cfr.write_text(f"{ws}/* @seihon-start: R-1 */{ws}\nint x=1;\n{ws}// @seihon-end: R-1{ws}\n", encoding="utf-8")
            rbr, rcbr = ti.run_trace_build(p_r, strict=True)
            assert rcbr == 0 and rbr["counts"]["bindings"] == 1, (ext, ws_name, rbr)
            cfr.write_text(f"{ws}/* @seihon-start: R-1 */{ws}\nint x=2;\n{ws}// @seihon-end: R-1{ws}\n", encoding="utf-8")
            rdr, rcdr = ti.run_trace_diff(p_r, strict=True)
            assert rcdr == 1 and rdr["status"] == "impacted" and rdr["impacted_ids"] == ["R-1"], (ext, ws_name, rdr)

        # 無印アンカーは FF/VT 付きでも unsupported_anchor_scope で拒否する
        p_u = tmp_path / f"m74_cu_{ext[1:]}"
        p_u.mkdir(parents=True)
        (p_u / "spec.md").write_text("## R-1\n", encoding="utf-8")
        (p_u / f"x{ext}").write_text("\v// @seihon: R-1\nint x=1;\n", encoding="utf-8")
        rbu, rcbu = ti.run_trace_build(p_u, strict=True)
        assert rcbu == 1 and any(d["code"] == "unsupported_anchor_scope" for d in rbu["diagnostics"]), (ext, rbu)

    # 2) MAJOR-74-02: CSS のエスケープ無し改行・FF を含む未閉文字列（"・'・url("...")）を unparseable 扱いとし基準更新を拒否する
    css_bad_cases = [
        ("dq_nl", 'a{content:"a"}\nb{content:"b"}\n', 'a{content:"a\n}\nb{content:"b\n}\n'),
        ("sq_nl", "a{content:'a'}\nb{content:'b'}\n", "a{content:'a\n}\nb{content:'b\n}\n"),
        ("dq_ff", 'a{content:"a"}\nb{content:"b"}\n', 'a{content:"a\f}\nb{content:"b\f}\n'),
        ("url_dq_nl", 'a{background:url("a.png")}\nb{background:url("b.png")}\n', 'a{background:url("a.png\n)}\nb{background:url("b.png\n)}\n'),
    ]
    for label, good_body, bad_body in css_bad_cases:
        p_c = tmp_path / f"m74_css_{label}"
        p_c.mkdir(parents=True)
        (p_c / "spec.md").write_text("## R-1\n", encoding="utf-8")
        cf_c = p_c / "x.css"
        cf_c.write_text(f"/* @seihon-file: R-1 */\n{good_body}", encoding="utf-8")
        rb_c, rcb_c = ti.run_trace_build(p_c, strict=True)
        assert rcb_c == 0 and rb_c["counts"]["bindings"] == 1 and rb_c["counts"]["unparseable_files"] == 0, (label, rb_c)
        base_bytes = (p_c / ".seihon" / "trace-index.json").read_bytes()

        cf_c.write_text(f"/* @seihon-file: R-1 */\n{bad_body}", encoding="utf-8")
        rd_c, rcd_c = ti.run_trace_diff(p_c, strict=True, update_baseline=True)
        assert rcd_c == 1 and rd_c["baseline_updated"] is False, (label, rd_c)
        assert any(c["change_type"] == "unparseable" for c in rd_c["changes"]), (label, rd_c)
        assert (p_c / ".seihon" / "trace-index.json").read_bytes() == base_bytes, label

        rb_bad, rcb_bad = ti.run_trace_build(p_c, strict=True)
        assert rcb_bad == 1 and rb_bad["counts"]["unparseable_files"] == 1 and rb_bad["baseline_updated"] is False, (label, rb_bad)

    # 正当なバックスラッシュ行継続（\n・\r\n・\f）は CSS 文字列および url("...") で正常通過し変更検知する
    p_ok = tmp_path / "m74_css_escaped_nl_ok"
    p_ok.mkdir(parents=True)
    (p_ok / "spec.md").write_text("## R-1\n", encoding="utf-8")
    cf_ok = p_ok / "ok.css"
    cf_ok.write_text('/* @seihon-file: R-1 */\na{content:"hi\\\nworld";background:url("x\\\r\ny.png");--z:\'a\\\fb\'}\n', encoding="utf-8")
    rb_ok, rcb_ok = ti.run_trace_build(p_ok, strict=True)
    assert rcb_ok == 0 and rb_ok["counts"]["bindings"] == 1 and rb_ok["counts"]["unparseable_files"] == 0
    cf_ok.write_text('/* @seihon-file: R-1 */\na{content:"hi\\\nWORLD";background:url("x\\\r\ny.png");--z:\'a\\\fb\'}\n', encoding="utf-8")
    rd_ok, rcd_ok = ti.run_trace_diff(p_ok, strict=True)
    assert rcd_ok == 1 and rd_ok["impacted_ids"] == ["R-1"]
    assert any(c["change_type"] == "content_changed" for c in rd_ok["changes"])


def test_audit_pass75_regressions_css_hex_esc_nl_java_go_backslash_nl_and_html_ff(tmp_path):
    """MAJOR-75-01（CSS 16進エスケープ終端改行）・MAJOR-75-02（Java/Go バックスラッシュ直後改行拒否）・MAJOR-75-03（HTML FF空白）を検証する。"""
    # 1) MAJOR-75-01: CSS 通常文字列および引用符付き url(...) の 16 進エスケープ終端改行（LF/CR/CRLF/FF）を正常受理する
    for nl_name, nl in (("lf", "\n"), ("cr", "\r"), ("crlf", "\r\n"), ("ff", "\f")):
        for q_name, q in (("dq", '"'), ("sq", "'")):
            for kind, before_css, after_css in [
                ("str", f"/* @seihon-file: R-1 */\na{{content:{q}a\\41{nl}b{q}}}\n", f"/* @seihon-file: R-1 */\na{{content:{q}a\\41{nl}c{q}}}\n"),
                ("url", f"/* @seihon-file: R-1 */\na{{background:url({q}a\\41{nl}b.png{q})}}\n", f"/* @seihon-file: R-1 */\na{{background:url({q}a\\41{nl}c.png{q})}}\n"),
            ]:
                p = tmp_path / f"m75_css_{kind}_{q_name}_{nl_name}"
                p.mkdir(parents=True)
                (p / "spec.md").write_text("## R-1\n", encoding="utf-8")
                cf = p / "a.css"
                cf.write_text(before_css, encoding="utf-8")
                rb, rcb = ti.run_trace_build(p, strict=True)
                assert rcb == 0 and rb["counts"]["bindings"] == 1 and rb["counts"]["unparseable_files"] == 0, (kind, q_name, nl_name, rb)
                cf.write_text(after_css, encoding="utf-8")
                rd, rcd = ti.run_trace_diff(p, strict=True)
                assert rcd == 1 and rd["impacted_ids"] == ["R-1"], (kind, q_name, nl_name, rd)
                assert any(c["change_type"] == "content_changed" for c in rd["changes"]), (kind, q_name, nl_name, rd)

    # 2) MAJOR-75-02: Java・Go の通常文字列におけるバックスラッシュ直後の生改行（LF/CRLF）を未閉文字列として拒否し基準更新を禁止する
    for lang, fname, good_src, bad_lf, bad_crlf in [
        (
            "java",
            "X.java",
            '// @seihon-file: R-1\nclass X {String x="ab";}\n',
            '// @seihon-file: R-1\nclass X {String x="a\\\nb";}\n',
            '// @seihon-file: R-1\nclass X {String x="a\\\r\nb";}\n',
        ),
        (
            "go",
            "x.go",
            '// @seihon-file: R-1\npackage x\nvar x="ab"\n',
            '// @seihon-file: R-1\npackage x\nvar x="a\\\nb"\n',
            '// @seihon-file: R-1\npackage x\nvar x="a\\\r\nb"\n',
        ),
    ]:
        for nl_label, bad_src in (("lf", bad_lf), ("crlf", bad_crlf)):
            p = tmp_path / f"m75_{lang}_{nl_label}"
            p.mkdir(parents=True)
            (p / "spec.md").write_text("## R-1\n", encoding="utf-8")
            cf = p / fname
            cf.write_text(good_src, encoding="utf-8")
            assert ti.run_trace_build(p, strict=True)[1] == 0
            base_bytes = (p / ".seihon" / "trace-index.json").read_bytes()

            cf.write_text(bad_src, encoding="utf-8")
            rd, rcd = ti.run_trace_diff(p, strict=True, update_baseline=True)
            assert rcd == 1 and rd["baseline_updated"] is False, (lang, nl_label, rd)
            assert any(c["change_type"] == "unparseable" for c in rd["changes"]), (lang, nl_label, rd)
            assert (p / ".seihon" / "trace-index.json").read_bytes() == base_bytes, (lang, nl_label)

            rb_bad, rcb_bad = ti.run_trace_build(p, strict=True)
            assert rcb_bad == 1 and rb_bad["counts"]["unparseable_files"] == 1 and rb_bad["baseline_updated"] is False, (lang, nl_label, rb_bad)

    # 3) MAJOR-75-03: HTML / HTM の FF（\f）付き専用コメント行（file・range・無印アンカー）を認識する
    for ext in (".html", ".htm"):
        p_hf = tmp_path / f"m75_html_file_{ext[1:]}"
        p_hf.mkdir(parents=True)
        (p_hf / "spec.md").write_text("## R-1\n", encoding="utf-8")
        hf = p_hf / f"p{ext}"
        hf.write_text("\f<!-- @seihon-file: R-1 -->\f\n<p></p>\n", encoding="utf-8")
        rb_h, rcb_h = ti.run_trace_build(p_hf, strict=True)
        assert rcb_h == 0 and rb_h["counts"]["bindings"] == 1, (ext, rb_h)
        hf.write_text("\f<!-- @seihon-file: R-1 -->\f\n<p>a</p>\n", encoding="utf-8")
        rd_h, rcd_h = ti.run_trace_diff(p_hf, strict=True)
        assert rcd_h == 1 and rd_h["impacted_ids"] == ["R-1"], (ext, rd_h)
        assert any(c["change_type"] == "content_changed" for c in rd_h["changes"]), (ext, rd_h)

        p_hr = tmp_path / f"m75_html_range_{ext[1:]}"
        p_hr.mkdir(parents=True)
        (p_hr / "spec.md").write_text("## R-1\n", encoding="utf-8")
        hfr = p_hr / f"p{ext}"
        hfr.write_text("\f<!-- @seihon-start: R-1 -->\f\n<p></p>\n\f<!-- @seihon-end: R-1 -->\f\n", encoding="utf-8")
        rb_hr, rcb_hr = ti.run_trace_build(p_hr, strict=True)
        assert rcb_hr == 0 and rb_hr["counts"]["bindings"] == 1, (ext, rb_hr)
        hfr.write_text("\f<!-- @seihon-start: R-1 -->\f\n<p>a</p>\n\f<!-- @seihon-end: R-1 -->\f\n", encoding="utf-8")
        rd_hr, rcd_hr = ti.run_trace_diff(p_hr, strict=True)
        assert rcd_hr == 1 and rd_hr["impacted_ids"] == ["R-1"], (ext, rd_hr)

        p_hu = tmp_path / f"m75_html_unsup_{ext[1:]}"
        p_hu.mkdir(parents=True)
        (p_hu / "spec.md").write_text("## R-1\n", encoding="utf-8")
        (p_hu / f"p{ext}").write_text("\f<!-- @seihon: R-1 -->\f\n<p></p>\n", encoding="utf-8")
        rb_hu, rcb_hu = ti.run_trace_build(p_hu, strict=True)
        assert rcb_hu == 1 and any(d["code"] == "unsupported_anchor_scope" for d in rb_hu["diagnostics"]), (ext, rb_hu)


def test_audit_pass76_regressions_ecmascript_and_csharp_unicode_ws_markers(tmp_path):
    """MAJOR-76-01（JS/TS/JSX/TSX および C# 専用コメント行の Unicode 空白 U+3000・U+00A0・U+FEFF）を検証する。"""
    # 1) JS/TS/JSX/TSX 全6拡張子 × U+3000 / U+00A0 / U+FEFF で file・range・無印・未閉開始を正確に認識する
    for ext in (".js", ".mjs", ".cjs", ".ts", ".jsx", ".tsx"):
        for ws_name, ws in (("ideographic", "\u3000"), ("nbsp", "\u00a0"), ("bom", "\ufeff")):
            p = tmp_path / f"m76_{ext[1:]}_{ws_name}_f"
            p.mkdir(parents=True)
            (p / "spec.md").write_text("## R-1\n", encoding="utf-8")
            cf = p / f"a{ext}"
            cf.write_text(f"const init = 0;\n{ws}// @seihon-file: R-1{ws}\nconst y=1;\n", encoding="utf-8")
            rb, rcb = ti.run_trace_build(p, strict=True)
            assert rcb == 0 and rb["counts"]["bindings"] == 1, (ext, ws_name, rb)
            cf.write_text(f"const init = 0;\n{ws}// @seihon-file: R-1{ws}\nconst y=2;\n", encoding="utf-8")
            rd, rcd = ti.run_trace_diff(p, strict=True)
            assert rcd == 1 and rd["status"] == "impacted" and rd["impacted_ids"] == ["R-1"], (ext, ws_name, rd)

            p_r = tmp_path / f"m76_{ext[1:]}_{ws_name}_r"
            p_r.mkdir(parents=True)
            (p_r / "spec.md").write_text("## R-1\n", encoding="utf-8")
            cfr = p_r / f"a{ext}"
            cfr.write_text(f"const init = 0;\n{ws}/* @seihon-start: R-1 */{ws}\nconst y=1;\n{ws}// @seihon-end: R-1{ws}\n", encoding="utf-8")
            rbr, rcbr = ti.run_trace_build(p_r, strict=True)
            assert rcbr == 0 and rbr["counts"]["bindings"] == 1, (ext, ws_name, rbr)
            cfr.write_text(f"const init = 0;\n{ws}/* @seihon-start: R-1 */{ws}\nconst y=2;\n{ws}// @seihon-end: R-1{ws}\n", encoding="utf-8")
            rdr, rcdr = ti.run_trace_diff(p_r, strict=True)
            assert rcdr == 1 and rdr["status"] == "impacted" and rdr["impacted_ids"] == ["R-1"], (ext, ws_name, rdr)

        # JSX/TSX の波括弧コメントにも Unicode 空白を許容する
        if ext in (".jsx", ".tsx"):
            p_j = tmp_path / f"m76_{ext[1:]}_jsx"
            p_j.mkdir(parents=True)
            (p_j / "spec.md").write_text("## R-1\n", encoding="utf-8")
            cfj = p_j / f"a{ext}"
            cfj.write_text(
                "\u3000{\ufeff/* @seihon-start: R-1 */\u00a0}\u3000\nconst y=1;\n\ufeff{\u3000/* @seihon-end: R-1 */\ufeff}\u00a0\n",
                encoding="utf-8",
            )
            assert ti.run_trace_build(p_j, strict=True)[1] == 0
            cfj.write_text(
                "\u3000{\ufeff/* @seihon-start: R-1 */\u00a0}\u3000\nconst y=2;\n\ufeff{\u3000/* @seihon-end: R-1 */\ufeff}\u00a0\n",
                encoding="utf-8",
            )
            rdj, rcdj = ti.run_trace_diff(p_j, strict=True)
            assert rcdj == 1 and rdj["impacted_ids"] == ["R-1"], (ext, rdj)

        # 無印アンカー・未閉開始・無印終了が Unicode 空白付きでもエラー拒否されること
        p_u = tmp_path / f"m76_{ext[1:]}_unsup"
        p_u.mkdir(parents=True)
        (p_u / "spec.md").write_text("## R-1\n", encoding="utf-8")
        (p_u / f"a{ext}").write_text("\u3000// @seihon: R-1\nconst y=1;\n", encoding="utf-8")
        rbu, rcbu = ti.run_trace_build(p_u, strict=True)
        assert rcbu == 1 and any(d["code"] == "unsupported_anchor_scope" for d in rbu["diagnostics"]), (ext, rbu)

        p_un = tmp_path / f"m76_{ext[1:]}_unclosed"
        p_un.mkdir(parents=True)
        (p_un / "spec.md").write_text("## R-1\n", encoding="utf-8")
        (p_un / f"a{ext}").write_text("\u3000// @seihon-start: R-1\nconst y=1;\n", encoding="utf-8")
        rbun, rcbun = ti.run_trace_build(p_un, strict=True)
        assert rcbun == 1 and any(d["code"] == "unclosed_range_marker" for d in rbun["diagnostics"]), (ext, rbun)

        p_be = tmp_path / f"m76_{ext[1:]}_bare_end"
        p_be.mkdir(parents=True)
        (p_be / "spec.md").write_text("## R-1\n", encoding="utf-8")
        (p_be / f"a{ext}").write_text("const a=0;\n\ufeff// @seihon-end: \ufeff\n", encoding="utf-8")
        rbbe, rcbbe = ti.run_trace_build(p_be, strict=True)
        assert rcbbe == 1 and any(d["code"] == "unmatched_end_marker" for d in rbbe["diagnostics"]), (ext, rbbe)

    # 2) C# でも Unicode Zs（U+3000 / U+00A0）付き専用コメント行を認識しつつ U+0085 混在行は除外を維持する
    p_cs = tmp_path / "m76_cs_ws"
    p_cs.mkdir(parents=True)
    (p_cs / "spec.md").write_text("## R-1\n", encoding="utf-8")
    csf = p_cs / "A.cs"
    csf.write_text("\u3000// @seihon-file: R-1\nclass A { int x = 1; }\n", encoding="utf-8")
    assert ti.run_trace_build(p_cs, strict=True)[1] == 0
    csf.write_text("\u3000// @seihon-file: R-1\nclass A { int x = 2; }\n", encoding="utf-8")
    rd_cs, rcd_cs = ti.run_trace_diff(p_cs, strict=True)
    assert rcd_cs == 1 and rd_cs["impacted_ids"] == ["R-1"]

    p_cs_nel = tmp_path / "m76_cs_nel"
    p_cs_nel.mkdir(parents=True)
    (p_cs_nel / "spec.md").write_text("## R-1\n", encoding="utf-8")
    (p_cs_nel / "A.cs").write_text("// @seihon-file: R-1\u0085int x = 1;\n", encoding="utf-8")
    rb_nel, _ = ti.run_trace_build(p_cs_nel, strict=True)
    assert rb_nel["counts"]["bindings"] == 0


def test_audit_pass77_regressions_ecmascript_feff_empty_range(tmp_path):
    """MAJOR-77-01（JS/TS/JSX/TSX の U+FEFF のみ範囲を empty_range_marker として拒否し基準更新しない）を検証する。"""
    for ext in (".js", ".mjs", ".cjs", ".ts", ".jsx", ".tsx"):
        # 1) 初回 trace build で U+FEFF のみ・U+FEFF＋空白のみの範囲を error 拒否し基準を作成しない
        for label, body in (("feff_only", "\ufeff"), ("feff_ws_mix", "\ufeff \u3000\n\t\ufeff")):
            p = tmp_path / f"m77_{ext[1:]}_{label}"
            p.mkdir(parents=True)
            (p / "spec.md").write_text("## R-1\n", encoding="utf-8")
            (p / f"a{ext}").write_text(f"// @seihon-start: R-1\n{body}\n// @seihon-end: R-1\n", encoding="utf-8")
            rb, rcb = ti.run_trace_build(p, strict=True)
            assert rcb == 1 and rb["counts"]["bindings"] == 0 and rb["baseline_updated"] is False, (ext, label, rb)
            assert any(d["code"] == "empty_range_marker" and d["severity"] == "error" for d in rb["diagnostics"]), (ext, label, rb)
            assert not (p / ".seihon" / "trace-index.json").exists(), (ext, label)

        # 2) 正常構築後に本文を U+FEFF のみへ置換しても --update-baseline で基準を更新しない
        p_upd = tmp_path / f"m77_{ext[1:]}_upd"
        p_upd.mkdir(parents=True)
        (p_upd / "spec.md").write_text("## R-1\n", encoding="utf-8")
        cf = p_upd / f"a{ext}"
        cf.write_text("// @seihon-start: R-1\nx();\n// @seihon-end: R-1\n", encoding="utf-8")
        rb0, rcb0 = ti.run_trace_build(p_upd, strict=True)
        assert rcb0 == 0 and rb0["baseline_updated"] is True
        idx_path = p_upd / ".seihon" / "trace-index.json"
        before_bytes = idx_path.read_bytes()

        cf.write_text("// @seihon-start: R-1\n\ufeff\n// @seihon-end: R-1\n", encoding="utf-8")
        rd1, rcd1 = ti.run_trace_diff(p_upd, update_baseline=True, strict=True)
        assert rcd1 == 1 and rd1["baseline_updated"] is False, (ext, rd1)
        assert any(d["code"] == "empty_range_marker" and d["severity"] == "error" for d in rd1["diagnostics"]), (ext, rd1)
        assert idx_path.read_bytes() == before_bytes, (ext, "baseline must not change on empty_range_marker")

        # 3) 非空本文に U+FEFF が混在する場合は受理し、LF正規化生テキストの差分を正確に検知する
        p_non = tmp_path / f"m77_{ext[1:]}_nonempty"
        p_non.mkdir(parents=True)
        (p_non / "spec.md").write_text("## R-1\n", encoding="utf-8")
        cfn = p_non / f"a{ext}"
        cfn.write_text("// @seihon-start: R-1\n\ufeffconst x = 1;\n// @seihon-end: R-1\n", encoding="utf-8")
        rbn, rcbn = ti.run_trace_build(p_non, strict=True)
        assert rcbn == 0 and rbn["counts"]["bindings"] == 1
        cfn.write_text("// @seihon-start: R-1\n\ufeffconst x = 2;\n// @seihon-end: R-1\n", encoding="utf-8")
        rdn, rcdn = ti.run_trace_diff(p_non, strict=True)
        assert rcdn == 1 and rdn["impacted_ids"] == ["R-1"]


def test_audit_pass78_regressions_layer2a_language_whitespace_empty_ranges(tmp_path):
    """MAJOR-78-01（Layer 2A 各言語の仕様上空白のみの範囲を empty_range_marker として拒否し基準更新しない）を検証する。"""
    cases = [
        ("java_ff", "A.java", "// @seihon-start: R-1\n", "// @seihon-end: R-1\n", "\f", "int x = 1;"),
        ("java_u0020", "A.java", "// @seihon-start: R-1\n", "// @seihon-end: R-1\n", "\\u0020", "int x = 1;"),
        ("java_u000c_mix", "A.java", "// @seihon-start: R-1\n", "// @seihon-end: R-1\n", "/* c */ \\uuuu000c\\u0009 ", "int x = 1;"),
        ("css_ff", "a.css", "/* @seihon-start: R-1 */\n", "/* @seihon-end: R-1 */\n", "\f", ".a { color: red; }"),
        ("rs_ff", "a.rs", "// @seihon-start: R-1\n", "// @seihon-end: R-1\n", "\f", "const X: i32 = 1;"),
        ("rs_vt", "a.rs", "// @seihon-start: R-1\n", "// @seihon-end: R-1\n", "\v", "const X: i32 = 1;"),
        ("rs_nel", "a.rs", "// @seihon-start: R-1\n", "// @seihon-end: R-1\n", "\u0085", "const X: i32 = 1;"),
        ("rs_lrm", "a.rs", "// @seihon-start: R-1\n", "// @seihon-end: R-1\n", "\u200e", "const X: i32 = 1;"),
        ("rs_rlm", "a.rs", "// @seihon-start: R-1\n", "// @seihon-end: R-1\n", "\u200f", "const X: i32 = 1;"),
        ("rs_ls", "a.rs", "// @seihon-start: R-1\n", "// @seihon-end: R-1\n", "\u2028", "const X: i32 = 1;"),
        ("rs_ps", "a.rs", "// @seihon-start: R-1\n", "// @seihon-end: R-1\n", "\u2029", "const X: i32 = 1;"),
        ("go_ws", "a.go", "// @seihon-start: R-1\n", "// @seihon-end: R-1\n", " \t /* c */ ", "const x = 1"),
        ("xml_ws", "a.xml", "<!-- @seihon-start: R-1 -->\n", "<!-- @seihon-end: R-1 -->\n", " \t <!-- c --> ", "<a/>"),
    ]
    for label, fname, start_m, end_m, empty_body, valid_body in cases:
        # 1) 初回構築で empty_range_marker (error)・終了コード1・基準未作成
        p = tmp_path / f"m78_{label}_init"
        p.mkdir(parents=True)
        (p / "spec.md").write_text("## R-1\n", encoding="utf-8")
        (p / fname).write_text(f"{start_m}{empty_body}\n{end_m}", encoding="utf-8")
        rb, rcb = ti.run_trace_build(p, strict=True)
        assert rcb == 1 and rb["counts"]["bindings"] == 0 and rb["baseline_updated"] is False, (label, rb)
        assert any(d["code"] == "empty_range_marker" and d["severity"] == "error" for d in rb["diagnostics"]), (label, rb)
        assert not (p / ".seihon" / "trace-index.json").exists(), label

        # 2) 正常構築後に空白本文へ置換しても --update-baseline で既存基準を保持
        p_u = tmp_path / f"m78_{label}_upd"
        p_u.mkdir(parents=True)
        (p_u / "spec.md").write_text("## R-1\n", encoding="utf-8")
        cf = p_u / fname
        cf.write_text(f"{start_m}{valid_body}\n{end_m}", encoding="utf-8")
        rb0, rcb0 = ti.run_trace_build(p_u, strict=True)
        assert rcb0 == 0 and rb0["baseline_updated"] is True, (label, rb0)
        idx_path = p_u / ".seihon" / "trace-index.json"
        before_bytes = idx_path.read_bytes()

        cf.write_text(f"{start_m}{empty_body}\n{end_m}", encoding="utf-8")
        rd1, rcd1 = ti.run_trace_diff(p_u, update_baseline=True, strict=True)
        assert rcd1 == 1 and rd1["baseline_updated"] is False, (label, rd1)
        assert any(d["code"] == "empty_range_marker" and d["severity"] == "error" for d in rd1["diagnostics"]), (label, rd1)
        assert idx_path.read_bytes() == before_bytes, label

    # 3) 保護対象（Java 文字列リテラル・XML 空白 CDATA）は非空実体として受理を維持する
    p_java_str = tmp_path / "m78_java_str"
    p_java_str.mkdir(parents=True)
    (p_java_str / "spec.md").write_text("## R-1\n", encoding="utf-8")
    (p_java_str / "A.java").write_text('// @seihon-start: R-1\n"\\u0020"\n// @seihon-end: R-1\n', encoding="utf-8")
    rb_js, rcb_js = ti.run_trace_build(p_java_str, strict=True)
    assert rcb_js == 0 and rb_js["counts"]["bindings"] == 1

    p_xml_cd = tmp_path / "m78_xml_cdata"
    p_xml_cd.mkdir(parents=True)
    (p_xml_cd / "spec.md").write_text("## R-1\n", encoding="utf-8")
    (p_xml_cd / "a.xml").write_text("<r>\n<!-- @seihon-start: R-1 -->\n<![CDATA[   ]]>\n<!-- @seihon-end: R-1 -->\n</r>\n", encoding="utf-8")
    rb_xc, rcb_xc = ti.run_trace_build(p_xml_cd, strict=True)
    assert rcb_xc == 0 and rb_xc["counts"]["bindings"] == 1


def test_audit_pass79_regressions_java_recovery_empty_range_and_layer2a_trailing_ws(tmp_path):
    """MAJOR-78-01残存（Java解析不能回復経路での空範囲拒否）およびMAJOR-79-01（Layer 2A言語別行末空白正規化）を検証する。"""
    # 1) Java 解析不能ファイル内の確定済み範囲が \u0020 のみの場合、--allow-unparseable でも empty_range_marker (error) かつ基準更新不可
    p_rec = tmp_path / "m79_java_rec"
    p_rec.mkdir(parents=True)
    (p_rec / "spec.md").write_text("## R-1\n", encoding="utf-8")
    jf = p_rec / "A.java"
    jf.write_text("// @seihon-start: R-1\nclass A {}\n// @seihon-end: R-1\n", encoding="utf-8")
    rb0, rcb0 = ti.run_trace_build(p_rec, strict=True)
    assert rcb0 == 0 and rb0["baseline_updated"] is True
    idx_path = p_rec / ".seihon" / "trace-index.json"
    before_bytes = idx_path.read_bytes()

    jf.write_text("// @seihon-start: R-1\n\\u0020\n// @seihon-end: R-1\n/*\n", encoding="utf-8")
    for allow_unp in (False, True):
        rb_fail, rcb_fail = ti.run_trace_build(p_rec, strict=True, allow_unparseable=allow_unp)
        assert rcb_fail == 1 and rb_fail["baseline_updated"] is False, (allow_unp, rb_fail)
        assert any(d["code"] == "empty_range_marker" and d["severity"] == "error" for d in rb_fail["diagnostics"]), (allow_unp, rb_fail)
        assert idx_path.read_bytes() == before_bytes, allow_unp
    rd_fail, rcd_fail = ti.run_trace_diff(p_rec, update_baseline=True, strict=True)
    assert rcd_fail == 1 and rd_fail["baseline_updated"] is False
    assert any(d["code"] == "empty_range_marker" and d["severity"] == "error" for d in rd_fail["diagnostics"])
    assert idx_path.read_bytes() == before_bytes

    # 2) Layer 2A 各言語の仕様上空白の行末追加・水平空白変化で content_changed 誤検知を起こさない
    trailing_cases = [
        ("java_ff", "A.java", "// @seihon-start: R-1\n", "// @seihon-end: R-1\n", "class A {}", "class A {}\f"),
        ("java_u0020", "A.java", "// @seihon-start: R-1\n", "// @seihon-end: R-1\n", "class A {}", "class A {}\\u0020"),
        ("java_inner_ff", "A.java", "// @seihon-start: R-1\n", "// @seihon-end: R-1\n", "class A {}", "class\fA {}"),
        ("css_ff", "a.css", "/* @seihon-start: R-1 */\n", "/* @seihon-end: R-1 */\n", ".a { color: red; }", ".a { color: red; }\f"),
        ("css_inner_ff", "a.css", "/* @seihon-start: R-1 */\n", "/* @seihon-end: R-1 */\n", ".a .b { color: red; }", ".a\f.b { color: red; }"),
    ]
    for label, fname, sm, em, base_body, ws_body in trailing_cases:
        p = tmp_path / f"m79_ws_{label}"
        p.mkdir(parents=True)
        (p / "spec.md").write_text("## R-1\n", encoding="utf-8")
        cf = p / fname
        cf.write_text(f"{sm}{base_body}\n{em}", encoding="utf-8")
        assert ti.run_trace_build(p, strict=True)[1] == 0, label
        cf.write_text(f"{sm}{ws_body}\n{em}", encoding="utf-8")
        rd, rcd = ti.run_trace_diff(p, strict=True)
        assert rcd == 0 and rd["status"] == "unchanged" and rd["impacted_ids"] == [], (label, rd)


def test_audit_pass80_regressions_java_invalid_escape_recovery_and_surrogate_pairs(tmp_path):
    """MAJOR-78-01残存（不正エスケープ前後の空範囲・無印アンカー拒否）およびMAJOR-80-01（Javaサロゲートペア・孤立サロゲート）を検証する。"""
    # 1) 不正 Unicode エスケープ（\uZZZZ）の前後にある空範囲・無印アンカーを --allow-unparseable でも拒否し基準更新しない
    bad_cases = [
        ("empty_before_bad", "// @seihon-start: R-1\n\\u0020\n// @seihon-end: R-1\n\\uZZZZ\n", "empty_range_marker"),
        ("unsup_before_bad", "// @seihon: R-1\nclass A {}\n\\uZZZZ\n", "unsupported_anchor_scope"),
        ("empty_after_bad", "\\uZZZZ\n// @seihon-start: R-1\n\\u0020\n// @seihon-end: R-1\n", "empty_range_marker"),
        ("multi_bad_then_empty", "\\uZZZZ\nclass X {}\n\\uYYYY\n// @seihon-start: R-1\n\\u0020\n// @seihon-end: R-1\n", "empty_range_marker"),
    ]
    for label, bad_src, expected_code in bad_cases:
        p = tmp_path / f"m80_{label}"
        p.mkdir(parents=True)
        (p / "spec.md").write_text("## R-1\n", encoding="utf-8")
        jf = p / "A.java"
        jf.write_text("// @seihon-start: R-1\nclass A {}\n// @seihon-end: R-1\n", encoding="utf-8")
        assert ti.run_trace_build(p, strict=True)[1] == 0, label
        idx_path = p / ".seihon" / "trace-index.json"
        before_bytes = idx_path.read_bytes()

        jf.write_text(bad_src, encoding="utf-8")
        for allow_unp in (False, True):
            rb, rcb = ti.run_trace_build(p, strict=True, allow_unparseable=allow_unp)
            assert rcb == 1 and rb["baseline_updated"] is False, (label, allow_unp, rb)
            assert any(d["code"] == expected_code and d["severity"] == "error" for d in rb["diagnostics"]), (label, allow_unp, rb)
            assert idx_path.read_bytes() == before_bytes, (label, allow_unp)
        rd, rcd = ti.run_trace_diff(p, update_baseline=True, strict=True)
        assert rcd == 1 and rd["baseline_updated"] is False, (label, rd)
        assert any(d["code"] == expected_code and d["severity"] == "error" for d in rd["diagnostics"]), (label, rd)
        assert idx_path.read_bytes() == before_bytes, label


    # 2) Java 有効サロゲートペア（\ud801\udc00 == U+10400）が例外なくハッシュ化され、生文字と一致・変更検知できること
    p_sp = tmp_path / "m80_surrogate_pair"
    p_sp.mkdir(parents=True)
    (p_sp / "spec.md").write_text("## R-1\n", encoding="utf-8")
    sf = p_sp / "A.java"
    sf.write_text("// @seihon-start: R-1\nclass A { int \\ud801\\udc00; }\n// @seihon-end: R-1\n", encoding="utf-8")
    rb_sp, rcb_sp = ti.run_trace_build(p_sp, strict=True)
    assert rcb_sp == 0 and rb_sp["counts"]["bindings"] == 1, rb_sp

    # 生の補助平面文字 U+10400 とは JLS §3.3 上同一
    sf.write_text("// @seihon-start: R-1\nclass A { int \U00010400; }\n// @seihon-end: R-1\n", encoding="utf-8")
    rd_eq, rcd_eq = ti.run_trace_diff(p_sp, strict=True)
    assert rcd_eq == 0 and rd_eq["status"] == "unchanged", rd_eq

    # 別の補助平面文字 U+10401 への変更を content_changed として検知
    sf.write_text("// @seihon-start: R-1\nclass A { int \\ud801\\udc01; }\n// @seihon-end: R-1\n", encoding="utf-8")
    rd_chg, rcd_chg = ti.run_trace_diff(p_sp, strict=True)
    assert rcd_chg == 1 and rd_chg["impacted_ids"] == ["R-1"], rd_chg

    # 3) 孤立サロゲート（\ud800）でも UnicodeEncodeError で異常終了せずハッシュ化と変更検知を完了する
    p_lone = tmp_path / "m80_lone_surrogate"
    p_lone.mkdir(parents=True)
    (p_lone / "spec.md").write_text("## R-1\n", encoding="utf-8")
    lf = p_lone / "A.java"
    lf.write_text("// @seihon-start: R-1\nclass A { int x = \\ud800; }\n// @seihon-end: R-1\n", encoding="utf-8")
    rb_l, rcb_l = ti.run_trace_build(p_lone, strict=True)
    assert rcb_l == 0 and rb_l["counts"]["bindings"] == 1, rb_l
    lf.write_text("// @seihon-start: R-1\nclass A { int x = \\ud801; }\n// @seihon-end: R-1\n", encoding="utf-8")
    rd_l, rcd_l = ti.run_trace_diff(p_lone, strict=True)
    assert rcd_l == 1 and rd_l["impacted_ids"] == ["R-1"], rd_l


def test_audit_pass81_regressions_java_full_scan_on_invalid_escape(tmp_path):
    """MAJOR-78-01残存・MAJOR-81-01・MAJOR-81-02（Java不正エスケープ時のブロック内/同行無印アンカー拒否と後続正常範囲の誤空判定解消）を検証する。"""
    # 1) ブロックコメント内・同行後半の無印アンカーが \uZZZZ と混在しても error 拒否され基準更新を許さない
    reject_cases = [
        ("block_comment_before_bad", "/*\n * @seihon: R-1\n\\uZZZZ\n */\n", "unsupported_anchor_scope"),
        ("same_line_line_comment", "\\uZZZZ // @seihon: R-1\n", "unsupported_anchor_scope"),
        ("same_line_block_comment", "\\uZZZZ /* @seihon: R-1 */\n", "unsupported_anchor_scope"),
        ("bad_and_unclosed_then_empty", "\\uZZZZ\n/*\n// @seihon-start: R-1\n\\u0020\n// @seihon-end: R-1\n", "empty_range_marker"),
    ]
    for label, bad_src, expected_code in reject_cases:
        p = tmp_path / f"m81_{label}"
        p.mkdir(parents=True)
        (p / "spec.md").write_text("## R-1\n", encoding="utf-8")
        jf = p / "A.java"
        jf.write_text("// @seihon-start: R-1\nclass A {}\n// @seihon-end: R-1\n", encoding="utf-8")
        assert ti.run_trace_build(p, strict=True)[1] == 0, label
        idx_path = p / ".seihon" / "trace-index.json"
        before_bytes = idx_path.read_bytes()

        jf.write_text(bad_src, encoding="utf-8")
        for allow_unp in (False, True):
            rb, rcb = ti.run_trace_build(p, strict=True, allow_unparseable=allow_unp)
            assert rcb == 1 and rb["baseline_updated"] is False, (label, allow_unp, rb)
            assert any(d["code"] == expected_code and d["severity"] == "error" for d in rb["diagnostics"]), (label, allow_unp, rb)
            assert idx_path.read_bytes() == before_bytes, (label, allow_unp)
        rd, rcd = ti.run_trace_diff(p, update_baseline=True, strict=True)
        assert rcd == 1 and rd["baseline_updated"] is False, (label, rd)
        assert any(d["code"] == expected_code and d["severity"] == "error" for d in rd["diagnostics"]), (label, rd)
        assert idx_path.read_bytes() == before_bytes, label


    # 2) 先頭空行＋\uZZZZ の後ろにある正常な範囲を empty_range_marker と誤判定せず、通常は unparseable 拒否・許可付きbuildのみ成功
    for label, src_ok in [
        ("leading_blank", "\n\\uZZZZ\n// @seihon-start: R-1\nclass A {}\n// @seihon-end: R-1\n"),
        ("no_leading_blank", "\\uZZZZ\n// @seihon-start: R-1\nclass A {}\n// @seihon-end: R-1\n"),
        ("leading_blank_and_tail_escape", "\n\\uZZZZ\n// @seihon-start: R-1\nclass A {}\n// @seihon-end: R-1\n// \\u0020\n"),
    ]:
        p = tmp_path / f"m81_ok_{label}"
        p.mkdir(parents=True)
        (p / "spec.md").write_text("## R-1\n", encoding="utf-8")
        jf = p / "A.java"
        jf.write_text("// @seihon-start: R-1\nclass A {}\n// @seihon-end: R-1\n", encoding="utf-8")
        assert ti.run_trace_build(p, strict=True)[1] == 0, label
        idx_path = p / ".seihon" / "trace-index.json"
        before_bytes = idx_path.read_bytes()

        jf.write_text(src_ok, encoding="utf-8")
        rb_no, rcb_no = ti.run_trace_build(p, strict=True, allow_unparseable=False)
        assert rcb_no == 1 and rb_no["baseline_updated"] is False, (label, rb_no)
        assert not any(d["code"] == "empty_range_marker" for d in rb_no["diagnostics"]), (label, rb_no)
        assert idx_path.read_bytes() == before_bytes, label

        rd_no, rcd_no = ti.run_trace_diff(p, update_baseline=True, strict=True)
        assert rcd_no == 1 and rd_no["baseline_updated"] is False, (label, rd_no)
        assert not any(d["code"] == "empty_range_marker" for d in rd_no["diagnostics"]), (label, rd_no)
        assert idx_path.read_bytes() == before_bytes, label

        rb_ok, rcb_ok = ti.run_trace_build(p, strict=True, allow_unparseable=True)
        assert rcb_ok == 0 and rb_ok["baseline_updated"] is True, (label, rb_ok)
        assert not any(d["code"] == "empty_range_marker" for d in rb_ok["diagnostics"]), (label, rb_ok)


def test_audit_pass82_regressions_unterminated_comment_anchors_layer2a(tmp_path):
    """MAJOR-82-01（Layer 2A 全5拡張子の未閉ブロック／XMLコメント内の禁止アンカーを拒否し基準更新しない）を検証する。"""
    specs = [
        (".java", "A.java", "// @seihon-file: R-1\nclass A {}\n", "/* ", "/*\n * ", "/* normal comment\n"),
        (".go", "a.go", "// @seihon-file: R-1\npackage p\n", "/* ", "/*\n * ", "/* normal comment\n"),
        (".css", "a.css", "/* @seihon-file: R-1 */\n.a { color: red; }\n", "/* ", "/*\n * ", "/* normal comment\n"),
        (".xml", "a.xml", "<!-- @seihon-file: R-1 -->\n<a/>\n", "<!-- ", "<!--\n ", "<!-- normal comment\n"),
        (".svg", "a.svg", "<!-- @seihon-file: R-1 -->\n<svg/>\n", "<!-- ", "<!--\n ", "<!-- normal comment\n"),
    ]
    for ext, fname, valid_src, open_single, open_multi, control_src in specs:
        reject_variants = [
            ("single_unsup", f"{open_single}@seihon: R-1\n", "unsupported_anchor_scope"),
            ("multi_unsup", f"{open_multi}@seihon: R-1\n", "unsupported_anchor_scope"),
            ("single_start", f"{open_single}@seihon-start: R-1\n", "unclosed_range_marker"),
            ("multi_start", f"{open_multi}@seihon-start: R-1\n", "unclosed_range_marker"),
        ]
        if ext == ".java":
            reject_variants.append(("multi_unsup_bad_escape", "/*\n * @seihon: R-1\n\\uZZZZ\n", "unsupported_anchor_scope"))
            reject_variants.append(("after_unclosed_str", 'String s = "broken\n/* @seihon: R-1\n', "unsupported_anchor_scope"))

        for label, bad_src, expected_code in reject_variants:
            p = tmp_path / f"m82_{ext[1:]}_{label}"
            p.mkdir(parents=True)
            (p / "spec.md").write_text("## R-1\n", encoding="utf-8")
            cf = p / fname
            cf.write_text(valid_src, encoding="utf-8")
            assert ti.run_trace_build(p, strict=True)[1] == 0, (ext, label)
            idx_path = p / ".seihon" / "trace-index.json"
            before_bytes = idx_path.read_bytes()

            cf.write_text(bad_src, encoding="utf-8")
            for allow_unp in (False, True):
                rb, rcb = ti.run_trace_build(p, strict=True, allow_unparseable=allow_unp)
                assert rcb == 1 and rb["baseline_updated"] is False, (ext, label, allow_unp, rb)
                assert any(d["code"] == expected_code and d["severity"] == "error" for d in rb["diagnostics"]), (ext, label, allow_unp, rb)
                assert idx_path.read_bytes() == before_bytes, (ext, label, allow_unp)
            rd, rcd = ti.run_trace_diff(p, update_baseline=True, strict=True)
            assert rcd == 1 and rd["baseline_updated"] is False, (ext, label, rd)
            assert any(d["code"] == expected_code and d["severity"] == "error" for d in rd["diagnostics"]), (ext, label, rd)
            assert idx_path.read_bytes() == before_bytes, (ext, label)

        # 対照入力: アンカーなしの未閉コメントは通常 build/diff 拒否、--allow-unparseable のみ更新可
        p_ctl = tmp_path / f"m82_{ext[1:]}_control"
        p_ctl.mkdir(parents=True)
        (p_ctl / "spec.md").write_text("## R-1\n", encoding="utf-8")
        cfc = p_ctl / fname
        cfc.write_text(valid_src, encoding="utf-8")
        assert ti.run_trace_build(p_ctl, strict=True)[1] == 0, ext
        cfc.write_text(control_src, encoding="utf-8")
        rb_no, rcb_no = ti.run_trace_build(p_ctl, strict=True, allow_unparseable=False)
        assert rcb_no == 1 and rb_no["baseline_updated"] is False, (ext, rb_no)
        rb_ok, rcb_ok = ti.run_trace_build(p_ctl, strict=True, allow_unparseable=True)
        assert rcb_ok == 0 and rb_ok["baseline_updated"] is True, (ext, rb_ok)


def test_audit_pass83_regressions_same_line_unterminated_and_comment_only_range(tmp_path):
    """MAJOR-82-01残存（先行コメント同行の未閉コメント）およびMAJOR-83-01（未閉コメント内のコメント本文のみ範囲を空範囲拒否）を検証する。"""
    specs = [
        (
            ".java",
            "A.java",
            "// @seihon-file: R-1\nclass A {}\n",
            "/* ok */ /* @seihon: R-1\n",
            "/* @seihon-start: R-1\n * hello\n * @seihon-end: R-1\n",
        ),
        (
            ".go",
            "a.go",
            "// @seihon-file: R-1\npackage p\n",
            "/* ok */ /* @seihon: R-1\n",
            "/* @seihon-start: R-1\n * hello\n * @seihon-end: R-1\n",
        ),
        (
            ".css",
            "a.css",
            "/* @seihon-file: R-1 */\n.a { color: red; }\n",
            "/* ok */ /* @seihon: R-1\n",
            "/* @seihon-start: R-1\n * hello\n * @seihon-end: R-1\n",
        ),
        (
            ".xml",
            "a.xml",
            "<!-- @seihon-file: R-1 -->\n<a/>\n",
            "<!-- ok --> <!-- @seihon: R-1\n",
            "<!-- @seihon-start: R-1\n hello\n @seihon-end: R-1\n",
        ),
        (
            ".svg",
            "a.svg",
            "<!-- @seihon-file: R-1 -->\n<svg/>\n",
            "<!-- ok --> <!-- @seihon: R-1\n",
            "<!-- @seihon-start: R-1\n hello\n @seihon-end: R-1\n",
        ),
    ]
    for ext, fname, valid_src, same_line_src, comment_body_range_src in specs:
        for label, bad_src, expected_code in (
            ("same_line_unterm", same_line_src, "unsupported_anchor_scope"),
            ("unterm_comment_body_range", comment_body_range_src, "empty_range_marker"),
        ):
            p = tmp_path / f"m83_{ext[1:]}_{label}"
            p.mkdir(parents=True)
            (p / "spec.md").write_text("## R-1\n", encoding="utf-8")
            cf = p / fname
            cf.write_text(valid_src, encoding="utf-8")
            assert ti.run_trace_build(p, strict=True)[1] == 0, (ext, label)
            idx_path = p / ".seihon" / "trace-index.json"
            before_bytes = idx_path.read_bytes()

            cf.write_text(bad_src, encoding="utf-8")
            for allow_unp in (False, True):
                rb, rcb = ti.run_trace_build(p, strict=True, allow_unparseable=allow_unp)
                assert rcb == 1 and rb["baseline_updated"] is False, (ext, label, allow_unp, rb)
                assert any(d["code"] == expected_code and d["severity"] == "error" for d in rb["diagnostics"]), (ext, label, allow_unp, rb)
                assert idx_path.read_bytes() == before_bytes, (ext, label, allow_unp)
            rd, rcd = ti.run_trace_diff(p, update_baseline=True, strict=True)
            assert rcd == 1 and rd["baseline_updated"] is False, (ext, label, rd)
            assert any(d["code"] == expected_code and d["severity"] == "error" for d in rd["diagnostics"]), (ext, label, rd)
            assert idx_path.read_bytes() == before_bytes, (ext, label)


def test_audit_pass84_regressions_unterminated_comment_stops_code_rescan(tmp_path):
    """MAJOR-83-01残存（未閉コメント内の//マーカー範囲を空範囲拒否）およびMAJOR-84-01（Java未閉コメント内\\u000a論理行の無印アンカー）を検証する。"""
    # 1) 未閉ブロックコメント内の // @seihon-start 〜 // @seihon-end はコメント本文のみのため empty_range_marker (error)
    for ext, fname, valid_src in (
        (".java", "A.java", "// @seihon-file: R-1\nclass A {}\n"),
        (".go", "a.go", "// @seihon-file: R-1\npackage p\n"),
    ):
        p = tmp_path / f"m84_slash_{ext[1:]}"
        p.mkdir(parents=True)
        (p / "spec.md").write_text("## R-1\n", encoding="utf-8")
        cf = p / fname
        cf.write_text(valid_src, encoding="utf-8")
        assert ti.run_trace_build(p, strict=True)[1] == 0, ext
        idx_path = p / ".seihon" / "trace-index.json"
        before_bytes = idx_path.read_bytes()

        cf.write_text("/*\n// @seihon-start: R-1\nhello\n// @seihon-end: R-1\n", encoding="utf-8")
        for allow_unp in (False, True):
            rb, rcb = ti.run_trace_build(p, strict=True, allow_unparseable=allow_unp)
            assert rcb == 1 and rb["baseline_updated"] is False, (ext, allow_unp, rb)
            assert any(d["code"] == "empty_range_marker" and d["severity"] == "error" for d in rb["diagnostics"]), (ext, allow_unp, rb)
            assert idx_path.read_bytes() == before_bytes, (ext, allow_unp)
        rd, rcd = ti.run_trace_diff(p, update_baseline=True, strict=True)
        assert rcd == 1 and rd["baseline_updated"] is False, (ext, rd)
        assert any(d["code"] == "empty_range_marker" and d["severity"] == "error" for d in rd["diagnostics"]), (ext, rd)
        assert idx_path.read_bytes() == before_bytes, ext

    # 2) Java 未閉コメント内で同一物理行に \u000a を挟んで後方に // ok があっても先行論理行の無印アンカーを確実に検出する
    p_j = tmp_path / "m84_java_u000a"
    p_j.mkdir(parents=True)
    (p_j / "spec.md").write_text("## R-1\n", encoding="utf-8")
    jf = p_j / "X.java"
    jf.write_text("// @seihon-file: R-1\nclass X {}\n", encoding="utf-8")
    assert ti.run_trace_build(p_j, strict=True)[1] == 0
    idx_j = p_j / ".seihon" / "trace-index.json"
    before_j = idx_j.read_bytes()

    jf.write_text("/*\n * @seihon: R-1\\u000a // ok\n", encoding="utf-8")
    for allow_unp in (False, True):
        rb, rcb = ti.run_trace_build(p_j, strict=True, allow_unparseable=allow_unp)
        assert rcb == 1 and rb["baseline_updated"] is False, (allow_unp, rb)
        assert any(d["code"] == "unsupported_anchor_scope" and d["severity"] == "error" for d in rb["diagnostics"]), (allow_unp, rb)
        assert idx_j.read_bytes() == before_j, allow_unp
    rd, rcd = ti.run_trace_diff(p_j, update_baseline=True, strict=True)
    assert rcd == 1 and rd["baseline_updated"] is False
    assert any(d["code"] == "unsupported_anchor_scope" and d["severity"] == "error" for d in rd["diagnostics"])
    assert idx_j.read_bytes() == before_j


def test_audit_pass85_regressions_java_unterminated_string_unicode_newline_recovery(tmp_path):
    """MAJOR-85-01（Java未閉文字列・文字リテラル後のUnicodeエスケープ改行でアンカーを見逃さず基準更新しない）を検証する。"""
    cases = [
        ("dq_lf_unsup", '"x\\u000a// @seihon: R-1', "unsupported_anchor_scope"),
        ("dq_cr_unsup", '"x\\u000d// @seihon: R-1', "unsupported_anchor_scope"),
        ("dq_crlf_unsup", '"x\\u000d\\u000a// @seihon: R-1', "unsupported_anchor_scope"),
        ("dq_lf_start", '"x\\u000a// @seihon-start: R-1', "unclosed_range_marker"),
        ("sq_lf_unsup", "'x\\u000a// @seihon: R-1", "unsupported_anchor_scope"),
        ("chained_dq_lf", '"a\\u000a"b\\u000a// @seihon: R-1', "unsupported_anchor_scope"),
        ("dq_lf_unterm_block", '"x\\u000a/* @seihon: R-1', "unsupported_anchor_scope"),
    ]
    for label, bad_src, expected_code in cases:
        p = tmp_path / f"m85_{label}"
        p.mkdir(parents=True)
        (p / "spec.md").write_text("## R-1\n", encoding="utf-8")
        jf = p / "A.java"
        jf.write_text("// @seihon-file: R-1\nclass A {}\n", encoding="utf-8")
        assert ti.run_trace_build(p, strict=True)[1] == 0, label
        idx_path = p / ".seihon" / "trace-index.json"
        before_bytes = idx_path.read_bytes()

        jf.write_text(bad_src, encoding="utf-8")
        for allow_unp in (False, True):
            rb, rcb = ti.run_trace_build(p, strict=True, allow_unparseable=allow_unp)
            assert rcb == 1 and rb["baseline_updated"] is False, (label, allow_unp, rb)
            assert any(d["code"] == expected_code and d["severity"] == "error" for d in rb["diagnostics"]), (label, allow_unp, rb)
            assert idx_path.read_bytes() == before_bytes, (label, allow_unp)
        rd, rcd = ti.run_trace_diff(p, update_baseline=True, strict=True)
        assert rcd == 1 and rd["baseline_updated"] is False, (label, rd)
        assert any(d["code"] == expected_code and d["severity"] == "error" for d in rd["diagnostics"]), (label, rd)
        assert idx_path.read_bytes() == before_bytes, label


def test_audit_pass86_regressions_css_unterminated_string_ff_recovery(tmp_path):
    """MAJOR-86-01（CSS 未閉文字列後の生 FF からの回復走査とエスケープ FF の誤回復防止）を検証する。"""
    # 1) 二重・単一引用符・url("...")・連続回復・16進エスケープ後生FFで違反アンカーを検出し基準更新しない
    cases = [
        ("dq_ff_unsup", '"x\f/* @seihon: R-1 */', "unsupported_anchor_scope"),
        ("dq_ff_start", '"x\f/* @seihon-start: R-1 */', "unclosed_range_marker"),
        ("dq_ff_end", '"x\f/* @seihon-end: R-1 */', "unmatched_end_marker"),
        ("sq_ff_unsup", "'x\f/* @seihon: R-1 */", "unsupported_anchor_scope"),
        ("sq_ff_start", "'x\f/* @seihon-start: R-1 */", "unclosed_range_marker"),
        ("sq_ff_end", "'x\f/* @seihon-end: R-1 */", "unmatched_end_marker"),
        ("url_dq_ff_unsup", 'url("x\f/* @seihon: R-1 */)', "unsupported_anchor_scope"),
        ("url_unterm_comment", 'url("x" /* @seihon: R-1', "unsupported_anchor_scope"),
        ("chained_ff", '"x\f"y\f/* @seihon: R-1 */', "unsupported_anchor_scope"),
        ("hex_esc_then_raw_ff", '"a\\41\fx\f/* @seihon: R-1 */', "unsupported_anchor_scope"),
    ]
    for label, bad_src, expected_code in cases:
        p = tmp_path / f"m86_{label}"
        p.mkdir(parents=True)
        (p / "spec.md").write_text("## R-1\n", encoding="utf-8")
        cf = p / "a.css"
        cf.write_text("/* @seihon-file: R-1 */\n.a { color: red; }\n", encoding="utf-8")
        assert ti.run_trace_build(p, strict=True)[1] == 0, label
        idx_path = p / ".seihon" / "trace-index.json"
        before_bytes = idx_path.read_bytes()

        cf.write_text(bad_src, encoding="utf-8")
        for allow_unp in (False, True):
            rb, rcb = ti.run_trace_build(p, strict=True, allow_unparseable=allow_unp)
            assert rcb == 1 and rb["baseline_updated"] is False, (label, allow_unp, rb)
            assert any(d["code"] == expected_code and d["severity"] == "error" for d in rb["diagnostics"]), (label, allow_unp, rb)
            assert idx_path.read_bytes() == before_bytes, (label, allow_unp)
        rd, rcd = ti.run_trace_diff(p, update_baseline=True, strict=True)
        assert rcd == 1 and rd["baseline_updated"] is False, (label, rd)
        assert any(d["code"] == expected_code and d["severity"] == "error" for d in rd["diagnostics"]), (label, rd)
        assert idx_path.read_bytes() == before_bytes, label

    # 2) エスケープ済み FF・16進エスケープ終端 FF の後ろの文字列内偽アンカーは誤回復しない
    for label, str_inner_src in (
        ("escaped_ff_inside_str", '"x\\\f/* @seihon: R-1 */'),
        ("hex_esc_ff_inside_str", '"x\\41\f/* @seihon: R-1 */'),
    ):
        p_in = tmp_path / f"m86_in_{label}"
        p_in.mkdir(parents=True)
        (p_in / "spec.md").write_text("## R-1\n", encoding="utf-8")
        (p_in / "a.css").write_text(str_inner_src, encoding="utf-8")
        rb_in, rcb_in = ti.run_trace_build(p_in, strict=True, allow_unparseable=True)
        assert rcb_in == 0 and not any(d["code"] == "unsupported_anchor_scope" for d in rb_in["diagnostics"]), (label, rb_in)


def test_audit_pass87_regressions_css_url_and_multiline_literal_recovery_boundaries(tmp_path):
    """MAJOR-87-01（CSS url() 文字列終端後の失敗回復と確定済み文字列への再侵入防止・複数行リテラル境界）を検証する。"""
    # 1) 引用符付き・引用符なし CSS url() 失敗の同行後続違反アンカーを検出し基準更新しない
    reject_cases = [
        ("quoted_url_unsup", "a.css", 'url(""x)/* @seihon: R-1 */', "unsupported_anchor_scope"),
        ("quoted_url_start_mixed", "a.css", 'url(""x)/* @seihon-start: R-1 */', "unsupported_anchor_scope"),
        ("quoted_url_end_mixed", "a.css", 'url(""x)/* @seihon-end: R-1 */', "unsupported_anchor_scope"),
        ("quoted_url_start_nl", "a.css", 'url(""x)\n/* @seihon-start: R-1 */', "unclosed_range_marker"),
        ("quoted_url_end_nl", "a.css", 'url(""x)\n/* @seihon-end: R-1 */', "unmatched_end_marker"),
        ("unquoted_bad_url_space", "a.css", "url(a b)/* @seihon: R-1 */", "unsupported_anchor_scope"),
        ("unquoted_bad_url_quote", "a.css", 'url(a"b)/* @seihon: R-1 */', "unsupported_anchor_scope"),
    ]
    for label, fname, bad_src, expected_code in reject_cases:
        p = tmp_path / f"m87_{label}"
        p.mkdir(parents=True)
        (p / "spec.md").write_text("## R-1\n", encoding="utf-8")
        cf = p / fname
        valid_src = "/* @seihon-file: R-1 */\n.a { color: red; }\n"
        cf.write_text(valid_src, encoding="utf-8")
        assert ti.run_trace_build(p, strict=True)[1] == 0, label
        idx_path = p / ".seihon" / "trace-index.json"
        before_bytes = idx_path.read_bytes()

        cf.write_text(bad_src, encoding="utf-8")
        for allow_unp in (False, True):
            rb, rcb = ti.run_trace_build(p, strict=True, allow_unparseable=allow_unp)
            assert rcb == 1 and rb["baseline_updated"] is False, (label, allow_unp, rb)
            assert any(d["code"] == expected_code and d["severity"] == "error" for d in rb["diagnostics"]), (label, allow_unp, rb)
            assert idx_path.read_bytes() == before_bytes, (label, allow_unp)
        rd, rcd = ti.run_trace_diff(p, update_baseline=True, strict=True)
        assert rcd == 1 and rd["baseline_updated"] is False, (label, rd)
        assert any(d["code"] == expected_code and d["severity"] == "error" for d in rd["diagnostics"]), (label, rd)
        assert idx_path.read_bytes() == before_bytes, label

    # 2) 確定済み複数行文字列・未閉複数行リテラル・CDATA 内の偽アンカーへ再侵入して誤検出しない
    no_false_positive_cases = [
        ("css_url_escaped_nl_str", "a.css", 'url("\\\n/* @seihon: R-1 */"'),
        ("css_url_hex_nl_str", "a.css", 'url("\\41\n/* @seihon: R-1 */"'),
        ("css_unquoted_bad_url_inner", "a.css", "url(a\n/* @seihon: R-1 */)"),
        ("go_unterm_raw_str", "a.go", "var s = `\n// @seihon: R-1\n"),
        ("java_unterm_text_block", "A.java", 'class A { String s = """\n// @seihon: R-1\n'),
        ("xml_unterm_cdata", "a.xml", "<r><![CDATA[\n<!-- @seihon: R-1 -->\n"),
    ]
    for label, fname, src_text in no_false_positive_cases:
        p_ok = tmp_path / f"m87_nfp_{label}"
        p_ok.mkdir(parents=True)
        (p_ok / "spec.md").write_text("## R-1\n", encoding="utf-8")
        (p_ok / fname).write_text(src_text, encoding="utf-8")
        rb_ok, rcb_ok = ti.run_trace_build(p_ok, strict=True, allow_unparseable=True)
        assert rcb_ok == 0 and rb_ok["baseline_updated"] is True, (label, rb_ok)
        assert not any(d["code"] == "unsupported_anchor_scope" for d in rb_ok["diagnostics"]), (label, rb_ok)


def test_audit_pass88_regressions_css_url_bad_escape_and_rust_layer2b(tmp_path):
    """MAJOR-88-01（CSS 引用符なし url() の不正エスケープ後回復）および Rust Layer 2B の非退行を検証する。"""
    cases = [
        ("css_url_bs_nl_unsup", "a.css", "url(a\\\n)/* @seihon: R-1 */", "unsupported_anchor_scope"),
        ("css_url_sp_bs_nl_unsup", "a.css", "url(a b\\\n)/* @seihon: R-1 */", "unsupported_anchor_scope"),
        ("css_url_bs_ff_start", "a.css", "url(a\\\f)\n/* @seihon-start: R-1 */", "unclosed_range_marker"),
        ("css_url_bs_nl_empty", "a.css", "url(a\\\n)\n/* @seihon-start: R-1 */\n/* @seihon-end: R-1 */", "empty_range_marker"),
    ]
    for label, fname, bad_src, expected_code in cases:
        p = tmp_path / f"m88_{label}"
        p.mkdir(parents=True)
        (p / "spec.md").write_text("## R-1\n", encoding="utf-8")
        cf = p / fname
        cf.write_text("/* @seihon-file: R-1 */\n.a { color: red; }\n", encoding="utf-8")
        assert ti.run_trace_build(p, strict=True)[1] == 0, label
        idx_path = p / ".seihon" / "trace-index.json"
        before_bytes = idx_path.read_bytes()

        cf.write_text(bad_src, encoding="utf-8")
        for allow_unp in (False, True):
            rb, rcb = ti.run_trace_build(p, strict=True, allow_unparseable=allow_unp)
            assert rcb == 1 and rb["baseline_updated"] is False, (label, allow_unp, rb)
            assert any(d["code"] == expected_code and d["severity"] == "error" for d in rb["diagnostics"]), (label, allow_unp, rb)
            assert idx_path.read_bytes() == before_bytes, (label, allow_unp)
        rd, rcd = ti.run_trace_diff(p, update_baseline=True, strict=True)
        assert rcd == 1 and rd["baseline_updated"] is False, (label, rd)
        assert any(d["code"] == expected_code and d["severity"] == "error" for d in rd["diagnostics"]), (label, rd)
        assert idx_path.read_bytes() == before_bytes, label

    p_css_in = tmp_path / "m88_css_bad_url_inner"
    p_css_in.mkdir(parents=True)
    (p_css_in / "spec.md").write_text("## R-1\n", encoding="utf-8")
    (p_css_in / "a.css").write_text("url(a\\\n/* @seihon: R-1 */)", encoding="utf-8")
    rb_ci, rcb_ci = ti.run_trace_build(p_css_in, strict=True, allow_unparseable=True)
    assert rcb_ci == 0 and not any(d["code"] == "unsupported_anchor_scope" for d in rb_ci["diagnostics"])


def test_audit_pass92_regressions_rust_layer2b_and_go_java_single_char_recovery(tmp_path):
    """第92巡（Rust Layer 2B 移管の契約整合・M92-01 解消、および Go/Java の単一引用符回復）を検証する。"""
    # 1) Rust（Layer 2B）: M92-01（複数行文字列内擬似アンカー）とマクロトークン木が診断0件で通過する
    p_rs_ok = tmp_path / "m92_rust_layer2b_valid"
    p_rs_ok.mkdir(parents=True)
    (p_rs_ok / "spec.md").write_text("## R-1\n", encoding="utf-8")
    (p_rs_ok / "lib.rs").write_text(
        "// @seihon-file: R-1\n"
        "macro_rules! m { ($l:lifetime $s:literal) => {}; }\n"
        "m!('a\"' /* @seihon: R-1 */ \"//\"\n);\n"
        "fn f<'a>() { let _s = \"' // @seihon: R-1\n\"; }\n",
        encoding="utf-8",
    )
    rb_rs, rcb_rs = ti.run_trace_build(p_rs_ok, strict=True)
    assert rcb_rs == 0 and rb_rs["diagnostics"] == [], rb_rs

    # 2) Rust（Layer 2B）: 単独コメント行の無印アンカー・Pattern_White_Space 空範囲・変更検知
    for label, bad_src, expected_code in (
        ("rs_bare_line", "// @seihon: R-1\nfn f() {}\n", "unsupported_anchor_scope"),
        ("rs_bare_block", "/* @seihon: R-1 */\nfn f() {}\n", "unsupported_anchor_scope"),
        ("rs_bare_lrm", "\u200e// @seihon: R-1\u200f\nfn f() {}\n", "unsupported_anchor_scope"),
        ("rs_empty_lrm", "// @seihon-start: R-1\n\u200e\u200f\n// @seihon-end: R-1\n", "empty_range_marker"),
        ("rs_unclosed_start", "// @seihon-start: R-1\nfn f() {}\n", "unclosed_range_marker"),
    ):
        p_r = tmp_path / f"m92_{label}"
        p_r.mkdir(parents=True)
        (p_r / "spec.md").write_text("## R-1\n", encoding="utf-8")
        (p_r / "a.rs").write_text(bad_src, encoding="utf-8")
        rb_r, rcb_r = ti.run_trace_build(p_r, strict=True)
        assert rcb_r == 1 and rb_r["baseline_updated"] is False, (label, rb_r)
        assert any(d["code"] == expected_code and d["severity"] == "error" for d in rb_r["diagnostics"]), (label, rb_r)

    # 3) Go・Java（Layer 2A）: 不正単一引用符の回復（閉じた後続文字列の手前停止と、閉じ `'` 後の残行整合優先）
    go_java_cases = [
        ("go_sq_backtick_nl", "a.go", "' `x'y`\n// @seihon: R-1\n", "unsupported_anchor_scope"),
        ("go_sq_dquote_same", "a.go", "' \"x'y\" // @seihon: R-1\n", "unsupported_anchor_scope"),
        ("go_rune_dquote_same_line_str", "a.go", "'a\"' \"ok\" // @seihon: R-1\n", "unsupported_anchor_scope"),
        ("go_rune_dquote_blk_slash", "a.go", "'a\"' /* @seihon: R-1 */ \"//\"\n", "unsupported_anchor_scope"),
        ("go_rune_backtick_next_bt", "a.go", "'a`' // @seihon: R-1\n``\n", "unsupported_anchor_scope"),
        ("go_rune_backtick_blk_slash", "a.go", "'a`' /* @seihon: R-1 */ `//`\n", "unsupported_anchor_scope"),
        ("java_sq_dquote_same", "A.java", "' \"x'y\" // @seihon: R-1\n", "unsupported_anchor_scope"),
        ("java_sq_textblock_nl", "A.java", "' \"\"\"\nx'y\"\"\"\n// @seihon: R-1\n", "unsupported_anchor_scope"),
        ("java_char_dquote_same_line_str", "A.java", "'a\"' \"ok\" // @seihon: R-1\n", "unsupported_anchor_scope"),
        ("java_char_dquote_blk_slash", "A.java", "'a\"' /* @seihon: R-1 */ \"//\"\n", "unsupported_anchor_scope"),
    ]
    for label, fname, bad_src, expected_code in go_java_cases:
        p = tmp_path / f"m92_{label}"
        p.mkdir(parents=True)
        (p / "spec.md").write_text("## R-1\n", encoding="utf-8")
        cf = p / fname
        valid_src = (
            "// @seihon-file: R-1\npackage p\nfunc f() { _ = '\\u3042' }\n"
            if fname.endswith(".go")
            else "// @seihon-file: R-1\nclass A { char c = '\\377'; }\n"
        )
        cf.write_text(valid_src, encoding="utf-8")
        assert ti.run_trace_build(p, strict=True)[1] == 0, label
        idx_path = p / ".seihon" / "trace-index.json"
        before_bytes = idx_path.read_bytes()

        cf.write_text(bad_src, encoding="utf-8")
        for allow_unp in (False, True):
            rb, rcb = ti.run_trace_build(p, strict=True, allow_unparseable=allow_unp)
            assert rcb == 1 and rb["baseline_updated"] is False, (label, allow_unp, rb)
            assert any(d["code"] == expected_code and d["severity"] == "error" for d in rb["diagnostics"]), (label, allow_unp, rb)
            assert idx_path.read_bytes() == before_bytes, (label, allow_unp)
        rd, rcd = ti.run_trace_diff(p, update_baseline=True, strict=True)
        assert rcd == 1 and rd["baseline_updated"] is False, (label, rd)
        assert any(d["code"] == expected_code and d["severity"] == "error" for d in rd["diagnostics"]), (label, rd)
        assert idx_path.read_bytes() == before_bytes, label

    # 非退行: Go・Java の文字列内擬似アンカー非誤検知と正当エスケープ
    for label, fname, src_text in (
        ("go_sq_backtick_pseudo", "a.go", "' `foo // @seihon: R-1`\n"),
        ("go_rune_dq_pseudo", "a.go", "'a\"' \"foo // @seihon: R-1\"\n"),
        ("java_sq_str_pseudo", "A.java", "' \"foo // @seihon: R-1\"\n"),
        ("java_char_dq_pseudo", "A.java", "'a\"' \"foo // @seihon: R-1\"\n"),
    ):
        p_n = tmp_path / f"m92_nfp_{label}"
        p_n.mkdir(parents=True)
        (p_n / "spec.md").write_text("## R-1\n", encoding="utf-8")
        (p_n / fname).write_text(src_text, encoding="utf-8")
        rb_n, rcb_n = ti.run_trace_build(p_n, strict=True, allow_unparseable=True)
        assert rcb_n == 0 and rb_n["baseline_updated"] is True, (label, rb_n)
        assert not any(d["code"] == "unsupported_anchor_scope" for d in rb_n["diagnostics"]), (label, rb_n)

    p_valid = tmp_path / "m92_valid_go_java_chars"
    p_valid.mkdir(parents=True)
    (p_valid / "spec.md").write_text("## R-1\n", encoding="utf-8")
    (p_valid / "a.go").write_text(
        "// @seihon-file: R-1\npackage p\nvar r = []rune{'a', '\\'', '\\n', '\\007', '\\x7f', '\\u3042', '\\U0001F600'}\n",
        encoding="utf-8",
    )
    (p_valid / "A.java").write_text(
        "// @seihon-file: R-1\nclass A { char[] cs = {'a', '\\'', '\\s', '\\0', '\\77', '\\377', '\\u0041'}; }\n",
        encoding="utf-8",
    )
    rb_v, rcb_v = ti.run_trace_build(p_valid, strict=True)
    assert rcb_v == 0 and rb_v["diagnostics"] == [], rb_v


def test_audit_pass93_regressions_trailing_quote_and_rust_unicode_line_terminators(tmp_path):
    """MAJOR-93-01（Go・Java 末尾不正引用符付き回復）およびMAJOR-93-02（Rust の U+0085/U+2028/U+2029 混在行除外）を検証する。"""
    # 1) MAJOR-93-01: 後続の独立した不正引用符や未閉文字列があっても手前のブロックコメントを保持する
    m93_01_cases = [
        ("go_trailing_sq", "a.go", "'a\"' /* @seihon: R-1 */ \"//\" '\n"),
        ("java_trailing_sq", "A.java", "'a\"' /* @seihon: R-1 */ \"//\" '\n"),
        ("go_trailing_unclosed_dq", "a.go", "'a\"' /* @seihon: R-1 */ \"//\" \"unclosed\n"),
        ("java_trailing_unclosed_dq", "A.java", "'a\"' /* @seihon: R-1 */ \"//\" \"unclosed\n"),
        ("go_backtick_trailing_sq", "a.go", "'a`' /* @seihon: R-1 */ `//` '\n"),
    ]
    for label, fname, bad_src in m93_01_cases:
        p = tmp_path / f"m93_01_{label}"
        p.mkdir(parents=True)
        (p / "spec.md").write_text("## R-1\n", encoding="utf-8")
        cf = p / fname
        cf.write_text("// @seihon-file: R-1\npackage p\n" if fname.endswith(".go") else "// @seihon-file: R-1\nclass A {}\n", encoding="utf-8")
        assert ti.run_trace_build(p, strict=True)[1] == 0, label
        idx_path = p / ".seihon" / "trace-index.json"
        before_bytes = idx_path.read_bytes()

        cf.write_text(bad_src, encoding="utf-8")
        for allow_unp in (False, True):
            rb, rcb = ti.run_trace_build(p, strict=True, allow_unparseable=allow_unp)
            assert rcb == 1 and rb["baseline_updated"] is False, (label, allow_unp, rb)
            assert any(d["code"] == "unsupported_anchor_scope" and d["severity"] == "error" for d in rb["diagnostics"]), (label, allow_unp, rb)
            assert idx_path.read_bytes() == before_bytes, (label, allow_unp)
        rd, rcd = ti.run_trace_diff(p, update_baseline=True, strict=True)
        assert rcd == 1 and rd["baseline_updated"] is False, (label, rd)
        assert any(d["code"] == "unsupported_anchor_scope" and d["severity"] == "error" for d in rd["diagnostics"]), (label, rd)
        assert idx_path.read_bytes() == before_bytes, label

    # 対照: 文字列内擬似アンカー＋末尾不正引用符でも誤検知しない
    for label, fname, src_text in (
        ("go_nfp_trailing_sq", "a.go", "'a\"' \"foo // @seihon: R-1\" '\n"),
        ("java_nfp_trailing_sq", "A.java", "'a\"' \"foo // @seihon: R-1\" '\n"),
    ):
        p_n = tmp_path / f"m93_01_{label}"
        p_n.mkdir(parents=True)
        (p_n / "spec.md").write_text("## R-1\n", encoding="utf-8")
        (p_n / fname).write_text(src_text, encoding="utf-8")
        rb_n, rcb_n = ti.run_trace_build(p_n, strict=True, allow_unparseable=True)
        assert rcb_n == 0 and not any(d["code"] == "unsupported_anchor_scope" for d in rb_n["diagnostics"]), (label, rb_n)

    # 2) MAJOR-93-02: Rust（Layer 2B）でも U+0085 / U+2028 / U+2029 混在行を専用コメント行から除外する
    for tag, ch in (("nel", "\u0085"), ("ls", "\u2028"), ("ps", "\u2029")):
        # 開始行混在 -> 開始行は除外され、終了行が unmatched_end_marker (error)
        p_s = tmp_path / f"m93_02_start_{tag}"
        p_s.mkdir(parents=True)
        (p_s / "spec.md").write_text("## R-1\n", encoding="utf-8")
        (p_s / "a.rs").write_text(f"// note{ch}// @seihon-start: R-1\nfn f() {{}}\n// @seihon-end: R-1\n", encoding="utf-8")
        rb_s, rcb_s = ti.run_trace_build(p_s, strict=True)
        assert rcb_s == 1 and rb_s["baseline_updated"] is False, (tag, rb_s)
        assert any(d["code"] == "unmatched_end_marker" and d["severity"] == "error" for d in rb_s["diagnostics"]), (tag, rb_s)

        # 終了行混在 -> 終了行は除外され、開始行が unclosed_range_marker (error)
        p_e = tmp_path / f"m93_02_end_{tag}"
        p_e.mkdir(parents=True)
        (p_e / "spec.md").write_text("## R-1\n", encoding="utf-8")
        (p_e / "a.rs").write_text(f"// @seihon-start: R-1\nfn f() {{}}\n// note{ch}// @seihon-end: R-1\n", encoding="utf-8")
        rb_e, rcb_e = ti.run_trace_build(p_e, strict=True)
        assert rcb_e == 1 and rb_e["baseline_updated"] is False, (tag, rb_e)
        assert any(d["code"] == "unclosed_range_marker" and d["severity"] == "error" for d in rb_e["diagnostics"]), (tag, rb_e)

        # ファイルアンカー混在 -> 除外されバインディング0件
        p_f = tmp_path / f"m93_02_file_{tag}"
        p_f.mkdir(parents=True)
        (p_f / "spec.md").write_text("## R-1\n", encoding="utf-8")
        (p_f / "a.rs").write_text(f"// note{ch}// @seihon-file: R-1\nfn f() {{}}\n", encoding="utf-8")
        rb_f, rcb_f = ti.run_trace_build(p_f, strict=True)
        assert rcb_f == 0 and rb_f["counts"]["bindings"] == 0, (tag, rb_f)

        # 空範囲判定での Rust Pattern_White_Space（U+0085/U+2028/U+2029 のみ）は引き続き empty_range_marker (error)
        p_emp = tmp_path / f"m93_02_empty_{tag}"
        p_emp.mkdir(parents=True)
        (p_emp / "spec.md").write_text("## R-1\n", encoding="utf-8")
        (p_emp / "a.rs").write_text(f"// @seihon-start: R-1\n{ch}\n// @seihon-end: R-1\n", encoding="utf-8")
        rb_emp, rcb_emp = ti.run_trace_build(p_emp, strict=True)
        assert rcb_emp == 1 and any(d["code"] == "empty_range_marker" and d["severity"] == "error" for d in rb_emp["diagnostics"]), (tag, rb_emp)


def test_audit_pass94_regressions_local_string_vs_trailing_unclosed_string(tmp_path):
    """MAJOR-94-01（Go・Java の局所閉文字列＋後続ブロックコメント＋末尾未閉文字列の分離）を検証する。"""
    cases = [
        ("go_dq_blk_unclosed", "a.go", "' \"x'y\" /* @seihon: R-1 */ \"unclosed\n"),
        ("java_dq_blk_unclosed", "A.java", "' \"x'y\" /* @seihon: R-1 */ \"unclosed\n"),
        ("go_bt_blk_unclosed", "a.go", "' `x'y` /* @seihon: R-1 */ `unclosed\n"),
        ("go_dq_bang_blk_unclosed", "a.go", "' \"x'!\" /* @seihon: R-1 */ \"unclosed\n"),
        ("java_dq_bang_blk_bare_dq", "A.java", "' \"x'!\" /* @seihon: R-1 */ \"\n"),
        ("go_dq_inner_comment_unclosed", "a.go", "' \"x'/**/\" /* @seihon: R-1 */ \"unclosed\n"),
        ("java_dq_inner_comment_unclosed", "A.java", "' \"x'/**/\" /* @seihon: R-1 */ \"unclosed\n"),
        ("go_bt_inner_comment_unclosed", "a.go", "' `x'/**/` /* @seihon: R-1 */ `unclosed\n"),
        ("go_multiline_bt_firstline_sq", "a.go", "' `x'\ny` /* @seihon: R-1 */ `unclosed\n"),
        ("go_kw_adjacent_dq", "a.go", "' return\"x'y\" /* @seihon: R-1 */\n"),
        ("java_kw_adjacent_dq", "A.java", "' return\"x'y\" /* @seihon: R-1 */\n"),
        ("go_kw_adjacent_dq_spaced", "a.go", "' return \"x'y\" /* @seihon: R-1 */\n"),
        ("java_kw_adjacent_dq_spaced", "A.java", "' return \"x'y\" /* @seihon: R-1 */\n"),
        ("go_kw_adjacent_bt", "a.go", "' return`x'y` /* @seihon: R-1 */\n"),
        ("go_kw_adjacent_dq_then_str", "a.go", "' return\"x'y\" \"ok\" /* @seihon: R-1 */\n"),
        ("go_kw_adjacent_dq_unclosed", "a.go", "' return\"x'y\" /* @seihon: R-1 */ \"unclosed\n"),
        ("go_kw_lead_sq_empty_dq", "a.go", "' return\"'\" /* @seihon: R-1 */ \"\"\n"),
        ("java_kw_lead_sq_empty_dq", "A.java", "' return\"'\" /* @seihon: R-1 */ \"\"\n"),
        ("go_kw_lead_sq_unclosed_dq", "a.go", "' return\"'\" /* @seihon: R-1 */ \"unclosed\n"),
        ("java_kw_lead_sq_unclosed_dq", "A.java", "' return\"'\" /* @seihon: R-1 */ \"unclosed\n"),
        ("go_kw_lead_sq_y_ok", "a.go", "' return\"'y\" \"ok\" /* @seihon: R-1 */\n"),
        ("java_kw_lead_sq_y_ok", "A.java", "' return\"'y\" \"ok\" /* @seihon: R-1 */\n"),
        ("go_kw_lead_sq_ok", "a.go", "' return\"'\" /* @seihon: R-1 */ \"ok\"\n"),
        ("java_kw_lead_sq_ok", "A.java", "' return\"'\" /* @seihon: R-1 */ \"ok\"\n"),
        ("go_kw_lead_sq_inner_blk", "a.go", "' return\"'/**/\" /* @seihon: R-1 */ \"\"\n"),
        ("java_kw_lead_sq_inner_blk", "A.java", "' return\"'/**/\" /* @seihon: R-1 */ \"\"\n"),
        ("go_kw_lead_sq_bt_empty", "a.go", "' return`'` /* @seihon: R-1 */ ``\n"),
    ]
    for label, fname, bad_src in cases:
        p = tmp_path / f"m94_{label}"
        p.mkdir(parents=True)
        (p / "spec.md").write_text("## R-1\n", encoding="utf-8")
        cf = p / fname
        cf.write_text("// @seihon-file: R-1\npackage p\n" if fname.endswith(".go") else "// @seihon-file: R-1\nclass A {}\n", encoding="utf-8")
        assert ti.run_trace_build(p, strict=True)[1] == 0, label
        idx_path = p / ".seihon" / "trace-index.json"
        before_bytes = idx_path.read_bytes()

        cf.write_text(bad_src, encoding="utf-8")
        for allow_unp in (False, True):
            rb, rcb = ti.run_trace_build(p, strict=True, allow_unparseable=allow_unp)
            assert rcb == 1 and rb["baseline_updated"] is False, (label, allow_unp, rb)
            assert any(d["code"] == "unsupported_anchor_scope" and d["severity"] == "error" for d in rb["diagnostics"]), (label, allow_unp, rb)
            assert idx_path.read_bytes() == before_bytes, (label, allow_unp)
        rd, rcd = ti.run_trace_diff(p, update_baseline=True, strict=True)
        assert rcd == 1 and rd["baseline_updated"] is False, (label, rd)
        assert any(d["code"] == "unsupported_anchor_scope" and d["severity"] == "error" for d in rd["diagnostics"]), (label, rd)
        assert idx_path.read_bytes() == before_bytes, label

    # 非退行: 不正文字リテラル直後の文字列内擬似アンカーを誤検知しない
    for label, fname, src_text in (
        ("go_punct_char_then_str", "a.go", "'!\"' \"foo // @seihon: R-1\"\n"),
        ("java_punct_char_then_sp_str", "A.java", "'!\"' \" // @seihon: R-1\"\n"),
    ):
        p_n = tmp_path / f"m94_nfp_{label}"
        p_n.mkdir(parents=True)
        (p_n / "spec.md").write_text("## R-1\n", encoding="utf-8")
        (p_n / fname).write_text(src_text, encoding="utf-8")
        rb_n, rcb_n = ti.run_trace_build(p_n, strict=True, allow_unparseable=True)
        assert rcb_n == 0 and not any(d["code"] == "unsupported_anchor_scope" for d in rb_n["diagnostics"]), (label, rb_n)


def test_audit_pass98_regressions_dual_branch_fail_closed_single_quote_recovery(tmp_path):
    """MAJOR-98-01（Go・Java の曖昧な破損単一引用符行に対する複線 Fail-Closed 回復）を検証する。"""
    violation_cases = [
        ("go_space_gap_blk_in_tail_dq", "a.go", "' return\"' \" /* @seihon: R-1 */ \"\n"),
        ("java_space_gap_blk_in_tail_dq", "A.java", "' return\"' \" /* @seihon: R-1 */ \"\n"),
        ("go_inner_blk_plus_str_then_blk", "a.go", "' return\"'/**/\" + \"ok\"; /* @seihon: R-1 */\n"),
        ("java_inner_blk_plus_str_then_blk", "A.java", "' return\"'/**/\" + \"ok\"; /* @seihon: R-1 */\n"),
        ("go_triple_sq_char_then_blk", "a.go", "'''\"' /* @seihon: R-1 */ \"\n"),
        ("java_triple_sq_char_then_blk", "A.java", "'''\"' /* @seihon: R-1 */ \"\n"),
        ("go_two_strs_with_sq_then_blk", "a.go", "' \"a\" \"b'c\" \"ok\" /* @seihon: R-1 */\n"),
        ("java_two_strs_with_sq_then_blk", "A.java", "' \"a\" \"b'c\" \"ok\" /* @seihon: R-1 */\n"),
        ("go_sq_comment_token_then_str_blk", "a.go", "'/*' + \"*/\" /* @seihon: R-1 */\n"),
        ("java_sq_comment_token_then_str_blk", "A.java", "'/*' + \"*/\" /* @seihon: R-1 */\n"),
        ("go_raw_backslash_quote_before_blk", "a.go", "' `a\\'` /* @seihon: R-1 */ `unclosed\n"),
        ("java_triple_dq_sq_before_blk", "A.java", "' \"\"\"' /* @seihon: R-1 */ \"\n"),
    ]
    for label, fname, bad_src in violation_cases:
        p = tmp_path / f"m98_{label}"
        p.mkdir(parents=True)
        (p / "spec.md").write_text("## R-1\n", encoding="utf-8")
        cf = p / fname
        cf.write_text(
            "// @seihon-file: R-1\npackage p\n" if fname.endswith(".go") else "// @seihon-file: R-1\nclass A {}\n",
            encoding="utf-8",
        )
        assert ti.run_trace_build(p, strict=True)[1] == 0, label
        idx_path = p / ".seihon" / "trace-index.json"
        before_bytes = idx_path.read_bytes()

        cf.write_text(bad_src, encoding="utf-8")
        for allow_unp in (False, True):
            rb, rcb = ti.run_trace_build(p, strict=True, allow_unparseable=allow_unp)
            assert rcb == 1 and rb["baseline_updated"] is False, (label, allow_unp, rb)
            assert any(
                d["code"] == "unsupported_anchor_scope" and d["severity"] == "error" for d in rb["diagnostics"]
            ), (label, allow_unp, rb)
            assert idx_path.read_bytes() == before_bytes, (label, allow_unp)
        rd, rcd = ti.run_trace_diff(p, update_baseline=True, strict=True)
        assert rcd == 1 and rd["baseline_updated"] is False, (label, rd)
        assert any(
            d["code"] == "unsupported_anchor_scope" and d["severity"] == "error" for d in rd["diagnostics"]
        ), (label, rd)
        assert idx_path.read_bytes() == before_bytes, label

    # 非退行: 正常な Go/Java リテラルと一意な破損単一引用符行の文字列内擬似アンカーを誤検知しない
    nfp_cases = [
        ("go_valid_char_and_str", "a.go", "package p\nvar c = '\"'\nvar s = \" /* @seihon: R-1 */ \"\n", False),
        ("java_valid_char_and_str", "A.java", "class A { char c = '\"'; String s = \" /* @seihon: R-1 */ \"; }\n", False),
        ("go_unambig_broken_sq_str", "a.go", "' \" /* @seihon: R-1 */ \"\n", True),
        ("java_unambig_broken_sq_str", "A.java", "' \" /* @seihon: R-1 */ \"\n", True),
        ("go_unambig_broken_sq_raw", "a.go", "' ` /* @seihon: R-1 */ `\n", True),
        ("java_unambig_broken_sq_tb", "A.java", "' \"\"\"\n/* @seihon: R-1 */\n\"\"\"\n", True),
        ("go_two_clean_strs_after_sq", "a.go", "' \"a\" \" /* @seihon: R-1 */ \"\n", True),
        ("java_two_clean_strs_after_sq", "A.java", "' \"a\" \" /* @seihon: R-1 */ \"\n", True),
        ("go_empty_str_then_str_after_sq", "a.go", "' \"\" \" /* @seihon: R-1 */ \"\n", True),
        ("java_empty_str_then_str_after_sq", "A.java", "' \"\" \" /* @seihon: R-1 */ \"\n", True),
    ]
    for label, fname, src_text, allow_unp in nfp_cases:
        p_n = tmp_path / f"m98_nfp_{label}"
        p_n.mkdir(parents=True)
        (p_n / "spec.md").write_text("## R-1\n", encoding="utf-8")
        (p_n / fname).write_text(src_text, encoding="utf-8")
        rb_n, rcb_n = ti.run_trace_build(p_n, strict=True, allow_unparseable=allow_unp)
        assert rcb_n == 0 and rb_n["baseline_updated"] is True, (label, rb_n)
        assert not any(d["code"] == "unsupported_anchor_scope" for d in rb_n["diagnostics"]), (label, rb_n)


def test_audit_pass99_regressions_recovery_cap_fail_closed_and_invalid_escape_comments(tmp_path):
    """MAJOR-99-01（回復ステップ上限到達時の Fail-Closed 拒否）と MAJOR-99-02（不正エスケープ直後コメント）を検証する。"""
    # 1) MAJOR-99-01: 256組は通常検出、257組（上限到達）は unparseable_file (error) で4経路すべて基準更新を拒否する
    for fname, valid_src in (
        ("a.go", "// @seihon-file: R-1\npackage p\n"),
        ("A.java", "// @seihon-file: R-1\nclass A {}\n"),
    ):
        for pair_count, expected_code in (
            (256, "unsupported_anchor_scope"),
            (257, "unparseable_file"),
        ):
            label = f"{fname}_{pair_count}"
            p = tmp_path / f"m99_cap_{label}"
            p.mkdir(parents=True)
            (p / "spec.md").write_text("## R-1\n", encoding="utf-8")
            cf = p / fname
            cf.write_text(valid_src, encoding="utf-8")
            assert ti.run_trace_build(p, strict=True)[1] == 0, label
            idx_path = p / ".seihon" / "trace-index.json"
            before_bytes = idx_path.read_bytes()

            cf.write_text("''" * pair_count + " // @seihon: R-1\n", encoding="utf-8")
            for allow_unp in (False, True):
                rb, rcb = ti.run_trace_build(p, strict=True, allow_unparseable=allow_unp)
                assert rcb == 1 and rb["baseline_updated"] is False, (label, allow_unp, rb)
                assert any(
                    d["code"] == expected_code and d["severity"] == "error" for d in rb["diagnostics"]
                ), (label, allow_unp, rb)
                assert idx_path.read_bytes() == before_bytes, (label, allow_unp)
            rd, rcd = ti.run_trace_diff(p, update_baseline=True, strict=True)
            assert rcd == 1 and rd["baseline_updated"] is False, (label, rd)
            assert any(
                d["code"] == expected_code and d["severity"] == "error" for d in rd["diagnostics"]
            ), (label, rd)
            assert idx_path.read_bytes() == before_bytes, label

    # 2) MAJOR-99-02: 破損単一引用符直後の不正エスケープ＋コメント・文字列開始を飛ばさずに検出する
    esc_cases = [
        ("go_bs_line_comment", "a.go", "'\\// @seihon: R-1\n"),
        ("java_bs_line_comment", "A.java", "'\\// @seihon: R-1\n"),
        ("go_bs_block_comment", "a.go", "'\\/* @seihon: R-1 */\n"),
        ("java_bs_block_comment", "A.java", "'\\/* @seihon: R-1 */\n"),
        ("go_bs_dq_with_sq_then_blk", "a.go", "'\\\"x'y\" /* @seihon: R-1 */\n"),
        ("java_bs_dq_with_sq_then_blk", "A.java", "'\\\"x'y\" /* @seihon: R-1 */\n"),
        ("go_bs_bt_with_sq_then_blk", "a.go", "'\\`x'y` /* @seihon: R-1 */\n"),
        ("go_escaped_sq_then_dq_blk", "a.go", "'a\\'\"' /* @seihon: R-1 */ \"\n"),
        ("java_escaped_sq_then_dq_blk", "A.java", "'a\\'\"' /* @seihon: R-1 */ \"\n"),
        ("go_double_bs_then_line", "a.go", "'\\\\// @seihon: R-1\n"),
        ("java_triple_bs_then_line", "A.java", "'\\\\\\// @seihon: R-1\n"),
    ]
    for label, fname, bad_src in esc_cases:
        p = tmp_path / f"m99_esc_{label}"
        p.mkdir(parents=True)
        (p / "spec.md").write_text("## R-1\n", encoding="utf-8")
        cf = p / fname
        cf.write_text(
            "// @seihon-file: R-1\npackage p\n" if fname.endswith(".go") else "// @seihon-file: R-1\nclass A {}\n",
            encoding="utf-8",
        )
        assert ti.run_trace_build(p, strict=True)[1] == 0, label
        idx_path = p / ".seihon" / "trace-index.json"
        before_bytes = idx_path.read_bytes()

        cf.write_text(bad_src, encoding="utf-8")
        for allow_unp in (False, True):
            rb, rcb = ti.run_trace_build(p, strict=True, allow_unparseable=allow_unp)
            assert rcb == 1 and rb["baseline_updated"] is False, (label, allow_unp, rb)
            assert any(
                d["code"] == "unsupported_anchor_scope" and d["severity"] == "error" for d in rb["diagnostics"]
            ), (label, allow_unp, rb)
            assert idx_path.read_bytes() == before_bytes, (label, allow_unp)
        rd, rcd = ti.run_trace_diff(p, update_baseline=True, strict=True)
        assert rcd == 1 and rd["baseline_updated"] is False, (label, rd)
        assert any(
            d["code"] == "unsupported_anchor_scope" and d["severity"] == "error" for d in rd["diagnostics"]
        ), (label, rd)
        assert idx_path.read_bytes() == before_bytes, label

    # 対照: 正常なエスケープ済み文字リテラルと文字列内擬似アンカーで誤検知しない
    for label, fname, ok_src in (
        ("go_valid_escapes", "a.go", "// @seihon-file: R-1\npackage p\nvar a = '\\\\'\nvar b = '\\''\nvar s = \"// @seihon: R-1\"\n"),
        ("java_valid_escapes", "A.java", "// @seihon-file: R-1\nclass A { char a = '\\\\'; char b = '\\''; String s = \"/* @seihon: R-1 */\"; }\n"),
    ):
        p_ok = tmp_path / f"m99_ok_{label}"
        p_ok.mkdir(parents=True)
        (p_ok / "spec.md").write_text("## R-1\n", encoding="utf-8")
        (p_ok / fname).write_text(ok_src, encoding="utf-8")
        rb_ok, rcb_ok = ti.run_trace_build(p_ok, strict=True)
        assert rcb_ok == 0 and rb_ok["diagnostics"] == [], (label, rb_ok)









































