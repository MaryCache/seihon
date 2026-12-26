import json
import subprocess
import sys
from pathlib import Path

import conftest  # noqa: F401
import check_doc as cd
import check_headings as ch
import check_traceability as ct


def test_srs_natural_japanese_heading_passes_while_missing_fr_fails(tmp_path):
    good_natural = tmp_path / "srs-natural.md"
    good_natural.write_text(
        "# 要件定義書\n\n"
        "## 機能要件\n内容\n\n"
        "## 非機能要件\n内容\n\n"
        "## トレーサビリティ\n内容\n",
        encoding="utf-8",
    )
    res_good = ch.check(str(good_natural), "srs")
    assert res_good["status"] == "pass"

    missing_fr = tmp_path / "srs-no-fr.md"
    missing_fr.write_text(
        "# 要件定義書\n\n"
        "## 非機能要件\n内容\n\n"
        "## トレーサビリティ\n内容\n",
        encoding="utf-8",
    )
    res_bad = ch.check(str(missing_fr), "srs")
    assert res_bad["status"] == "deviation"
    assert res_bad["missing"] == ["機能要件一覧"]


def test_adr_japanese_headings_pass(tmp_path):
    adr_ja = tmp_path / "ADR-001.md"
    adr_ja.write_text(
        "# ADR-001: SQLite の採用\n\n"
        "## コンテキスト\n背景\n\n"
        "## ステータス\n承認済み\n\n"
        "## 決定\nSQLite を採用する\n\n"
        "## 採用しないもの\nPostgreSQL\n\n"
        "## 結果\n単一ファイルで運用できる\n",
        encoding="utf-8",
    )
    result = ch.check(str(adr_ja), "adr")
    assert result["status"] == "pass"
    assert result["missing"] == []


def test_h1_title_does_not_satisfy_required_section_heading(tmp_path):
    doc = tmp_path / "adr-h1-decoy.md"
    doc.write_text(
        "# Architecture Decision Record\n\n"
        "## Context\n背景\n\n"
        "## Status\nAccepted\n\n"
        "## 却下案\n案B\n\n"
        "## Consequences\n影響\n",
        encoding="utf-8",
    )
    result = ch.check(str(doc), "adr")
    assert result["status"] == "deviation"
    assert result["missing"] == ["Decision"]


def test_traceability_supports_english_heading_and_column(tmp_path):
    doc = tmp_path / "design-en.md"
    doc.write_text(
        "# Design Doc\n\n"
        "## Traceability\n\n"
        "| Component | Requirement ID | Notes |\n"
        "|---|---|---|\n"
        "| Auth | REQ-01 | ok |\n"
        "| OrphanComp | - | missing |\n",
        encoding="utf-8",
    )
    result = ct.check(str(doc), "design-doc")
    assert result["status"] == "deviation"
    assert len(result["orphans"]) == 1
    assert result["orphans"][0]["element"] == "OrphanComp"


def test_check_doc_cli_exit_codes_and_json_output(tmp_path):
    glossary = tmp_path / "glossary.md"
    glossary.write_text(
        "# 用語集\n\n"
        "## 用語定義\n\n"
        "| 正名 | 非推奨の同義語 |\n"
        "|---|---|\n"
        "| 会員 | ユーザー |\n\n"
        "## コンテキスト境界\n単一コンテキスト。\n",
        encoding="utf-8",
    )
    clean_srs = tmp_path / "srs-clean.md"
    clean_srs.write_text(
        "# 要件定義書\n\n"
        "## 機能要件\n会員がログインできる。\n\n"
        "## 非機能要件\n応答時間は約1秒とする。\n\n"
        "## トレーサビリティ\n\n"
        "| 要件 ID | 上位要求 ID |\n"
        "|---|---|\n"
        "| FR-01 | BIZ-01 |\n",
        encoding="utf-8",
    )
    script = Path(cd.__file__).resolve()

    proc_ok = subprocess.run(
        [sys.executable, str(script), str(clean_srs), "srs", "--glossary", str(glossary), "--json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc_ok.returncode == 0
    payload = json.loads(proc_ok.stdout)
    assert payload["status"] == "pass"
    assert payload["checks"]["glossary"]["status"] == "pass"

    bad_srs = tmp_path / "srs-bad.md"
    bad_srs.write_text(
        "# 要件定義書\n\n"
        "## 機能要件\nユーザーがログインできる。\n\n"
        "## 非機能要件\n応答時間は約1秒とする。\n\n"
        "## トレーサビリティ\n\n"
        "| 要件 ID | 上位要求 ID |\n"
        "|---|---|\n"
        "| FR-01 | BIZ-01 |\n",
        encoding="utf-8",
    )
    proc_dev = subprocess.run(
        [sys.executable, str(script), str(bad_srs), "srs", "--glossary", str(glossary), "--json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc_dev.returncode == 1
    payload_dev = json.loads(proc_dev.stdout)
    assert payload_dev["status"] == "deviation"
    assert payload_dev["checks"]["glossary"]["status"] == "deviation"

    proc_err = subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc_err.returncode == 2


def test_audit_regressions_headings_traceability_and_invalid_utf8(tmp_path):
    # P1: 空見出し直後の本文やコードフェンス内見出しで偽 pass しない
    empty_heading_doc = tmp_path / "empty-heading.md"
    empty_heading_doc.write_text(
        "# SRS\n\n"
        "##\n機能要件\n\n"
        "```markdown\n"
        "## 非機能要件\n"
        "```\n\n"
        "## 追跡性\n",
        encoding="utf-8",
    )
    res_h = ch.check(str(empty_heading_doc), "srs")
    assert res_h["status"] == "deviation"
    assert "機能要件一覧" in res_h["missing"]
    assert "非機能要件" in res_h["missing"]
    assert "トレーサビリティ" not in res_h["missing"]

    # P1: 一般業務見出し「配送追跡」でトレーサビリティ節が乗っ取られない
    hijack_doc = tmp_path / "hijack.md"
    hijack_doc.write_text(
        "# 外部設計書\n\n"
        "## 配送追跡の仕様\n本文\n\n"
        "## トレーサビリティ\n\n"
        "画面名 | 対応要件 ID\n"
        "---|---\n"
        "注文一覧 | REQ-01\n"
        "孤立画面A | なし\n"
        "孤立画面B | \n",
        encoding="utf-8",
    )
    res_hijack = ct.check(str(hijack_doc), "external-design")
    assert res_hijack["status"] == "deviation"
    assert [o["element"] for o in res_hijack["orphans"]] == ["孤立画面A", "孤立画面B"]

    # P2: Nonfunctional / Non Functional が機能要件に誤一致しない
    nfr_only = tmp_path / "nfr-only.md"
    nfr_only.write_text(
        "# SRS\n\n## Nonfunctional Requirements\n内容\n\n## Traceability\n",
        encoding="utf-8",
    )
    res_nfr = ch.check(str(nfr_only), "srs")
    assert res_nfr["status"] == "deviation"
    assert res_nfr["missing"] == ["機能要件一覧"]

    # P1: 追跡性見出し・説明列とID列の区別・コードフェンス後の行番号保持・複数「対応」列の許容
    trace_doc = tmp_path / "trace.md"
    trace_doc.write_text(
        "# Design\n\n"
        "```text\n"
        "line4\n"
        "line5\n"
        "```\n\n"
        "## 追跡性\n\n"
        "| Component | Requirement description | Requirement ID |\n"
        "|---|---|---|\n"
        "| Auth | login\\|oauth | REQ-01 |\n"
        "| Billing | invoice | - |\n",
        encoding="utf-8",
    )
    res_t = ct.check(str(trace_doc), "design-doc")
    assert res_t["status"] == "deviation"
    assert res_t["orphans"] == [{"element": "Billing", "line": 13}]

    multi_col_doc = tmp_path / "multi-col.md"
    multi_col_doc.write_text(
        "# テストケース\n\n"
        "## トレーサビリティ\n\n"
        "| ケース ID | 対応要件 ID | 対応テスト条件 |\n"
        "|---|---|---|\n"
        "| TC-01 | None | COND-01 |\n",
        encoding="utf-8",
    )
    res_mc = ct.check(str(multi_col_doc), "test-case-spec")
    assert res_mc["status"] == "deviation"
    assert res_mc["orphans"] == [{"element": "TC-01", "line": 7}]

    # P1: 非UTF-8入力でクラッシュせず skipped になる
    bad_utf8 = tmp_path / "bad.md"
    bad_utf8.write_bytes(b"\xff\xfe\x00\x80")
    res_all = cd.run_all(str(bad_utf8), "srs")
    assert res_all["status"] == "skipped"
    assert all(c["status"] == "skipped" for c in res_all["checks"].values())

