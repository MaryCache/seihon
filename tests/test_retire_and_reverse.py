#!/usr/bin/env python3
"""seihon v2 Phase 2（retire_doc.py / extract_skeleton.py / seihon_cli retire・reverse）契約・受入テスト。

v2-contracts.md §3（受入テスト必須項目①〜⑧）・§4・§5（全21種3層区分）・§6・§7、ADR-0002 を自動検証する。
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "skills" / "seihon" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import extract_skeleton as es
import retire_doc as rd
import seihon_cli
import trace_index as ti
from seihon_fs import SeihonJsonError, SeihonPathError


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run_cli(args: list[str], *, cwd: Path | None = None) -> tuple[int, str, str]:
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "seihon_cli.py"), *args],
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    return proc.returncode, proc.stdout, proc.stderr


def _init_proj(root: Path) -> Path:
    (root / ".seihon").mkdir(parents=True, exist_ok=True)
    return root


# ---------------------------------------------------------------------------
# 受入テスト①: 全対象構文の相対リンク再解決100%＋保護構文無改変＋既存リンク切れ記録
# ---------------------------------------------------------------------------


def test_acceptance_01_re_relativize_all_syntaxes_protect_non_targets_and_batch_targets(tmp_path):
    root = _init_proj(tmp_path / "acc01")
    (root / "docs" / "img").mkdir(parents=True)
    (root / "docs" / "img" / "arch.png").write_bytes(b"\x89PNG\r\n")
    (root / "docs" / "keep.md").write_text("# Keep\n", encoding="utf-8")
    (root / "README.md").write_text("# Root Readme\n", encoding="utf-8")

    doc_a = root / "docs" / "a.md"
    doc_b = root / "docs" / "b.md"
    doc_b.write_text("# B\n\n## Sec\n本文。\n", encoding="utf-8")
    doc_a.write_text(
        "# A 仕様書\n\n"
        "- 現行リンク: [Keep](keep.md#top)\n"
        "- クエリ付き: [Readme](../README.md?v=1#intro)\n"
        "- 同一バッチ退避先: [B](b.md#sec)\n"
        "- 画像: ![構成図](img/arch.png)\n"
        "- 参照定義利用: [RefDoc][r1]\n"
        "- 既存リンク切れ: [Missing](missing.md)\n"
        "- 保護対象URL: [Web](https://example.com/a) / [Mail](mailto:a@example.com)\n"
        "- 保護対象ルート相対: [Abs](/abs/path.md)\n"
        "- 保護対象ページ内: [Local](#a-仕様書)\n"
        "- 保護対象インラインコード: `[Inline](keep.md)`\n"
        "\n"
        "```markdown\n"
        "[FenceLink](keep.md)\n"
        "![FenceImg](img/arch.png)\n"
        "[rf]: keep.md\n"
        "```\n\n"
        "[r1]: keep.md#ref\n",
        encoding="utf-8",
    )

    res, rc = rd.run_retire(
        root,
        [doc_a, doc_b],
        reasons=["仕様刷新のため退避"],
        date_str="2026-12-28",
    )
    assert rc == 0, res
    assert res["status"] == "committed"
    assert not doc_a.exists() and not doc_b.exists()

    ret_a = root / "docs" / "old" / "2026-12-28-a.md"
    ret_b = root / "docs" / "old" / "2026-12-28-b.md"
    assert ret_a.exists() and ret_b.exists()

    text_a = ret_a.read_text(encoding="utf-8")
    # H1直下への退避ヘッダ挿入
    assert text_a.startswith("# A 仕様書\n\n<!-- seihon:retired:start -->")
    assert "<!-- seihon:retired:end -->" in text_a
    assert "仕様刷新のため退避" in text_a
    assert "元からリンク切れ" in text_a and "`missing.md`" in text_a

    # 再相対化（100%）
    assert "[Keep](../keep.md#top)" in text_a
    assert "[Readme](../../README.md?v=1#intro)" in text_a
    assert "[B](2026-12-28-b.md#sec)" in text_a
    assert "![構成図](../img/arch.png)" in text_a
    assert "[r1]: ../keep.md#ref" in text_a
    assert "[Missing](../missing.md)" in text_a

    # 保護構文は無改変
    assert "[Web](https://example.com/a)" in text_a
    assert "[Mail](mailto:a@example.com)" in text_a
    assert "[Abs](/abs/path.md)" in text_a
    assert "[Local](#a-仕様書)" in text_a
    assert "`[Inline](keep.md)`" in text_a
    assert "[FenceLink](keep.md)" in text_a
    assert "![FenceImg](img/arch.png)" in text_a
    assert "[rf]: keep.md" in text_a

    assert len(res["preexisting_broken_links"]) == 1
    assert res["preexisting_broken_links"][0]["before"] == "missing.md"


    # 入れ子画像付きリンク・2行参照リンク定義・インデント済みコードフェンスも検証する
    doc_nested = root / "docs" / "nested.md"
    doc_nested.write_text(
        "# Nested\n\n"
        "- [![図](img/arch.png)](keep.md)\n"
        "- 2行参照: [Ref2][r2]\n"
        "- リスト内フェンス:\n"
        "    ```md\n"
        "    [ListFence](keep.md)\n"
        "    ```\n\n"
        "[r2]:\n"
        "  keep.md#two-line\n",
        encoding="utf-8",
    )
    rn, rcn = rd.run_retire(root, [doc_nested], reasons=["入れ子検証"], date_str="2026-12-28")
    assert rcn == 0, rn
    nt = (root / "docs" / "old" / "2026-12-28-nested.md").read_text(encoding="utf-8")
    assert "[![図](../img/arch.png)](../keep.md)" in nt
    assert "[r2]:\n  ../keep.md#two-line" in nt
    assert "[ListFence](keep.md)" in nt


# ---------------------------------------------------------------------------
# 受入テスト②: 検証失敗時の原本完全残存
# ---------------------------------------------------------------------------


def test_acceptance_02_verification_failure_preserves_original(tmp_path):
    root = _init_proj(tmp_path / "acc02")
    (root / "docs").mkdir()
    doc = root / "docs" / "spec.md"
    orig_bytes = b"# Spec\n\n## REQ-01\ncontent\n"
    doc.write_bytes(orig_bytes)

    # 置換候補が非UTF-8（不正バイト列）なら実行エラー（終了コード2）かつ原本完全無傷
    staging_dir = root / ".seihon" / "staging" / "tx-bad"
    staging_dir.mkdir(parents=True)
    bad_cand = staging_dir / "spec.md"
    bad_cand.write_bytes(b"\xff\xfe\x00\x01")

    rc, out, _ = _run_cli(
        [
            "retire",
            str(doc),
            "--reason",
            "刷新",
            "--replace-with",
            str(bad_cand),
            "--root",
            str(root),
            "--json",
        ]
    )
    assert rc == 2, out
    assert doc.read_bytes() == orig_bytes
    assert not (root / "docs" / "old").exists()


# ---------------------------------------------------------------------------
# 受入テスト③: 既存 old/ 非上書き連番化（-02, -03）
# ---------------------------------------------------------------------------


def test_acceptance_03_sequential_non_overwriting_old_names(tmp_path):
    root = _init_proj(tmp_path / "acc03")
    (root / "docs").mkdir()
    doc = root / "docs" / "design.md"
    doc.write_text("# Design v1\n", encoding="utf-8")

    # 1回目: --replace-with で v1 -> v2
    st1 = root / ".seihon" / "staging" / "st-01"
    st1.mkdir(parents=True)
    c1 = st1 / "design.md"
    c1.write_text("# Design v2\n", encoding="utf-8")
    r1, rc1 = rd.run_retire(root, [doc], reasons=["v2へ刷新"], replace_with=[c1], date_str="2026-12-28")
    assert rc1 == 0 and r1["retired_paths"] == ["docs/old/2026-12-28-design.md"]
    assert not st1.exists()

    # 2回目: 同日 v2 -> v3 は -02.md へ連番化（1回目を上書きしない）
    st2 = root / ".seihon" / "staging" / "st-02"
    st2.mkdir(parents=True)
    c2 = st2 / "design.md"
    c2.write_text("# Design v3\n", encoding="utf-8")
    r2, rc2 = rd.run_retire(root, [doc], reasons=["v3へ刷新"], replace_with=[c2], date_str="2026-12-28")
    assert rc2 == 0 and r2["retired_paths"] == ["docs/old/2026-12-28-design-02.md"]

    # 3回目: --force 単独退避は -03.md へ
    r3, rc3 = rd.run_retire(root, [doc], reasons=["廃止"], force=True, date_str="2026-12-28")
    assert rc3 == 0 and r3["retired_paths"] == ["docs/old/2026-12-28-design-03.md"]

    assert "# Design v1" in (root / "docs" / "old" / "2026-12-28-design.md").read_text(encoding="utf-8")
    assert "# Design v2" in (root / "docs" / "old" / "2026-12-28-design-02.md").read_text(encoding="utf-8")
    assert "# Design v3" in (root / "docs" / "old" / "2026-12-28-design-03.md").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 受入テスト④: UTF-8 BOM と CRLF の保持
# ---------------------------------------------------------------------------


def test_acceptance_04_preserves_utf8_bom_and_crlf(tmp_path):
    root = _init_proj(tmp_path / "acc04")
    (root / "docs").mkdir()
    (root / "docs" / "ref.md").write_text("# Ref\n", encoding="utf-8")
    doc = root / "docs" / "win.md"
    orig_raw = b"\xef\xbb\xbf# Win Spec\r\n\r\n[Ref](ref.md)\r\n"
    doc.write_bytes(orig_raw)

    res, rc = rd.run_retire(root, [doc], reasons=["Windows文書退避"], date_str="2026-12-28")
    assert rc == 0, res
    retired = root / "docs" / "old" / "2026-12-28-win.md"
    out_bytes = retired.read_bytes()
    assert out_bytes.startswith(b"\xef\xbb\xbf")
    assert b"\r\n" in out_bytes
    assert b"\n" not in out_bytes.replace(b"\r\n", b"")
    assert b"[Ref](../ref.md)\r\n" in out_bytes


# ---------------------------------------------------------------------------
# 受入テスト⑤: 単独退避の同一状態抑止と例外（--force / コード変更 / 置換モード）
# ---------------------------------------------------------------------------


def test_acceptance_05_same_state_suppression_and_overrides(tmp_path):
    root = _init_proj(tmp_path / "acc05")
    (root / "docs").mkdir()
    (root / "src").mkdir()
    code_f = root / "src" / "app.py"
    code_f.write_text("# @seihon: REQ-01\ndef f() -> int:\n    return 1\n", encoding="utf-8")
    doc = root / "docs" / "spec.md"
    orig_text = "# Spec\n\n## REQ-01\n仕様本文。\n"
    doc.write_text(orig_text, encoding="utf-8")

    # 1回目退避
    r1, rc1 = rd.run_retire(root, [doc], reasons=["初回退避"], date_str="2026-12-28")
    assert rc1 == 0 and r1["status"] == "committed"

    # 同一内容の文書を戻して再度単独退避 -> 抑止（already_retired_same_state, exit 0）
    doc.write_text(orig_text, encoding="utf-8")
    r2, rc2 = rd.run_retire(root, [doc], reasons=["再退避"], date_str="2026-12-28")
    assert rc2 == 0 and r2["status"] == "already_retired_same_state"
    assert doc.exists()  # 抑止時は削除しない
    assert not (root / "docs" / "old" / "2026-12-28-spec-02.md").exists()

    # コード外形ハッシュが変われば同一状態ではないため連番退避が実行される
    code_f.write_text("# @seihon: REQ-01\ndef f() -> int:\n    return 2\n", encoding="utf-8")
    r3, rc3 = rd.run_retire(root, [doc], reasons=["コード変更後退避"], date_str="2026-12-28")
    assert rc3 == 0 and r3["status"] == "committed"
    assert (root / "docs" / "old" / "2026-12-28-spec-02.md").exists()

    # 置換モード（異なる新規候補）では同一原本でも抑止されない
    doc.write_text(orig_text, encoding="utf-8")
    st = root / ".seihon" / "staging" / "st-rep"
    st.mkdir(parents=True)
    cand = st / "spec.md"
    cand.write_text("# Spec v2\n\n## REQ-01\n改訂本文。\n", encoding="utf-8")
    r4, rc4 = rd.run_retire(root, [doc], reasons=["置換退避"], replace_with=[cand], date_str="2026-12-28")
    assert rc4 == 0 and r4["status"] == "committed"
    assert (root / "docs" / "old" / "2026-12-28-spec-03.md").exists()
    assert "改訂本文" in doc.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 受入テスト⑥: 着信リンクあり単独退避の既定拒否と --allow-dangling-incoming
# ---------------------------------------------------------------------------


def test_acceptance_06_incoming_links_reject_default_and_allow_flag(tmp_path):
    root = _init_proj(tmp_path / "acc06")
    (root / "docs").mkdir()
    target = root / "docs" / "target.md"
    caller = root / "docs" / "index.md"
    target.write_text("# Target\n\n## Section\nbody\n", encoding="utf-8")
    caller.write_text("# Index\n\n参照先: [Target](target.md#section)\n", encoding="utf-8")

    # 既定では着信リンクがあるため終了コード1で拒否・原本保持
    r_rej, rc_rej = rd.run_retire(root, [target], reasons=["廃止"], date_str="2026-12-28")
    assert rc_rej == 1 and r_rej["status"] == "rejected_dangling_incoming"
    assert len(r_rej["dangling_incoming_links"]) == 1
    assert r_rej["dangling_incoming_links"][0]["source"] == "docs/index.md"
    assert target.exists() and not (root / "docs" / "old").exists()

    # --allow-dangling-incoming 指定時は許可しヘッダとJSONへ記録
    r_ok, rc_ok = rd.run_retire(
        root,
        [target],
        reasons=["意図的廃止"],
        allow_dangling_incoming=True,
        date_str="2026-12-28",
    )
    assert rc_ok == 0 and r_ok["status"] == "committed"
    assert len(r_ok["dangling_incoming_links"]) == 1
    ret_text = (root / "docs" / "old" / "2026-12-28-target.md").read_text(encoding="utf-8")
    assert "着信リンク警告" in ret_text and "docs/index.md" in ret_text


# ---------------------------------------------------------------------------
# 受入テスト⑦: バッチ2件目失敗時の partial_failed・--resume 完遂・--abort 完全復元
# ---------------------------------------------------------------------------


def test_acceptance_07_batch_partial_failed_resume_and_abort_sha256_exact(tmp_path):
    # (A) 2件目の現行置換で失敗 -> partial_failed -> --resume で完遂
    root_a = _init_proj(tmp_path / "acc07_resume")
    (root_a / "docs").mkdir()
    a1, a2 = root_a / "docs" / "d1.md", root_a / "docs" / "d2.md"
    a1.write_text("# D1 old\n", encoding="utf-8")
    a2.write_text("# D2 old\n", encoding="utf-8")
    st_a = root_a / ".seihon" / "staging" / "st-a"
    st_a.mkdir(parents=True)
    c1, c2 = st_a / "d1.md", st_a / "d2.md"
    c1.write_text("# D1 new\n", encoding="utf-8")
    c2.write_text("# D2 new\n", encoding="utf-8")

    def _fail_second_active(stage: str, idx: int, _item: dict) -> None:
        if stage == "before_active_update" and idx == 1:
            raise OSError("simulated disk full on 2nd active replace")

    r_fail, rc_fail = rd.run_retire(
        root_a,
        [a1, a2],
        reasons=["バッチ置換"],
        replace_with=[c1, c2],
        date_str="2026-12-28",
        fail_hook=_fail_second_active,
    )
    assert rc_fail == 1 and r_fail["status"] == "partial_failed"
    tx_id = r_fail["tx_id"]
    # partial_failed 状態ではバックアップと staging が残存する
    assert (root_a / ".seihon" / "tx" / tx_id / "backups").is_dir()
    assert st_a.is_dir()
    # 未完了txがある間は新規retireを拒否（終了コード2）
    rc_blk, _, _ = _run_cli(["retire", str(a1), "--reason", "重複", "--root", str(root_a), "--json"])
    assert rc_blk == 2

    # --resume で残置換を完遂し、バックアップと staging が削除される
    rc_res, out_res, _ = _run_cli(["retire", "--resume", tx_id, "--root", str(root_a), "--json"])
    assert rc_res == 0, out_res
    res_data = json.loads(out_res)
    assert res_data["status"] == "committed"
    assert a1.read_text(encoding="utf-8") == "# D1 new\n"
    assert a2.read_text(encoding="utf-8") == "# D2 new\n"
    assert not (root_a / ".seihon" / "tx" / tx_id / "backups").exists()
    assert not st_a.exists()

    # (B) 2件目失敗 -> --abort で全対象原本を未加工バイト列から SHA-256 完全一致で復元（BOM/CRLF含む）
    root_b = _init_proj(tmp_path / "acc07_abort")
    (root_b / "docs").mkdir()
    b1, b2 = root_b / "docs" / "b1.md", root_b / "docs" / "b2.md"
    b1.write_bytes(b"\xef\xbb\xbf# B1 original\r\nline2\r\n")
    b2.write_bytes(b"# B2 original\nline2\n")
    h1_before, h2_before = _sha256(b1), _sha256(b2)

    st_b = root_b / ".seihon" / "staging" / "st-b"
    st_b.mkdir(parents=True)
    cb1, cb2 = st_b / "b1.md", st_b / "b2.md"
    cb1.write_text("# B1 replaced\n", encoding="utf-8")
    cb2.write_text("# B2 replaced\n", encoding="utf-8")

    r_fail_b, rc_fail_b = rd.run_retire(
        root_b,
        [b1, b2],
        reasons=["バッチ中断試験"],
        replace_with=[cb1, cb2],
        date_str="2026-12-28",
        fail_hook=_fail_second_active,
    )
    assert rc_fail_b == 1 and r_fail_b["status"] == "partial_failed"
    tx_id_b = r_fail_b["tx_id"]
    # 1件目はすでに置換済みだが、--abort で両方とも元原本の SHA-256 と完全一致に復元される
    assert _sha256(b1) != h1_before

    rc_ab, out_ab, _ = _run_cli(["retire", "--abort", tx_id_b, "--root", str(root_b), "--json"])
    assert rc_ab == 0, out_ab
    ab_data = json.loads(out_ab)
    assert ab_data["status"] == "aborted"
    assert _sha256(b1) == h1_before
    assert _sha256(b2) == h2_before
    assert not (root_b / ".seihon" / "tx" / tx_id_b / "backups").exists()
    assert not st_b.exists()


# ---------------------------------------------------------------------------
# 受入テスト⑧: trace 索引への非混入（生成中・成功後・途中失敗後）＋非隔離・ルート外候補拒否
# ---------------------------------------------------------------------------


def test_acceptance_08_trace_isolation_and_staging_boundary_enforcement(tmp_path):
    root = _init_proj(tmp_path / "acc08")
    (root / "docs").mkdir()
    (root / "src").mkdir()
    doc = root / "docs" / "spec.md"
    doc.write_text("# Spec\n\n## REQ-01\n旧要件。\n", encoding="utf-8")
    (root / "src" / "a.py").write_text("# @seihon: REQ-01\ndef f():\n    return 1\n", encoding="utf-8")

    # 1) 候補生成中（.seihon/staging/<tx>/ に同一ID REQ-01 を持つ候補が存在）でも trace に混入・重複宣言しない
    st_dir = root / ".seihon" / "staging" / "st-iso"
    st_dir.mkdir(parents=True)
    cand = st_dir / "spec.md"
    cand.write_text("# Spec v2\n\n## REQ-01\n新要件。\n", encoding="utf-8")

    rb1, rc1 = ti.run_trace_build(root, strict=True)
    assert rc1 == 0 and rb1["counts"]["definitions"] == 1 and rb1["counts"]["errors"] == 0, rb1

    # 2) 現行ツリー内に置かれた候補は拒否（終了コード2）
    in_tree_cand = root / "docs" / "cand_in_tree.md"
    in_tree_cand.write_text("# Bad\n", encoding="utf-8")
    rc_it, _, _ = _run_cli(
        ["retire", str(doc), "--reason", "test", "--replace-with", str(in_tree_cand), "--root", str(root), "--json"]
    )
    assert rc_it == 2
    in_tree_cand.unlink()

    # 3) プロジェクトルート外の候補は拒否（終了コード2）
    outside_cand = tmp_path / "outside.md"
    outside_cand.write_text("# Outside\n", encoding="utf-8")
    rc_out, _, _ = _run_cli(
        ["retire", str(doc), "--reason", "test", "--replace-with", str(outside_cand), "--root", str(root), "--json"]
    )
    assert rc_out == 2

    # 4) 途中失敗後（old/ と .seihon/tx/ バックアップが存在）でも trace 索引へ混入・重複宣言しない
    def _fail_active(stage: str, idx: int, _item: dict) -> None:
        if stage == "before_active_update" and idx == 0:
            raise OSError("fail before replace")

    rf, rcf = rd.run_retire(root, [doc], reasons=["途中失敗"], replace_with=[cand], date_str="2026-12-28", fail_hook=_fail_active)
    assert rcf == 1 and rf["status"] == "partial_failed"
    rb2, rc2 = ti.run_trace_build(root, strict=True)
    assert rc2 == 0 and rb2["counts"]["definitions"] == 1 and rb2["counts"]["errors"] == 0, rb2

    # 5) --resume 成功後も old/ 退避物は trace 索引へ混入しない
    rr, rcr = rd.run_retire_resume(root, rf["tx_id"])
    assert rcr == 0 and rr["status"] == "committed"
    rb3, rc3 = ti.run_trace_build(root, strict=True)
    assert rc3 == 0 and rb3["counts"]["definitions"] == 1 and rb3["counts"]["errors"] == 0, rb3

    # 6) 既に old/ 配下にあるファイルの入れ子退避は拒否（終了コード2）
    retired_file = root / rr["retired_paths"][0]
    rc_nest, _, _ = _run_cli(["retire", str(retired_file), "--reason", "nest", "--root", str(root), "--json"])
    assert rc_nest == 2


# ---------------------------------------------------------------------------
# extract_skeleton.py: 全21種3層完全対応表・純粋意図層拒否・出典分離・読取専用
# ---------------------------------------------------------------------------


def test_reverse_all_21_doc_types_tier_table_completeness():
    # v2-contracts.md §5: 純粋意図層6 + ハイブリッド契約層9 + 構造投影層6 = 全21種
    assert len(es.DOC_TYPE_TIERS) == 21
    pure = {k for k, v in es.DOC_TYPE_TIERS.items() if v["tier"] == "pure_intent"}
    hybrid = {k for k, v in es.DOC_TYPE_TIERS.items() if v["tier"] == "hybrid_contract"}
    proj = {k for k, v in es.DOC_TYPE_TIERS.items() if v["tier"] == "structural_projection"}
    assert pure == {"pr-faq", "rfc", "adr", "user-story", "test-strategy", "implementation-plan"}
    assert hybrid == {
        "srs",
        "design-doc",
        "glossary",
        "architecture-design",
        "nonfunctional-design",
        "operations-design",
        "test-plan",
        "test-design-spec",
        "acceptance-criteria",
    }
    assert proj == {
        "external-design",
        "data-design",
        "detailed-design-data",
        "detailed-design-process",
        "test-case-spec",
        "test-procedure-spec",
    }
    assert len(pure) == 6 and len(hybrid) == 9 and len(proj) == 6


def test_reverse_rejects_all_6_pure_intent_types_with_exit_2(tmp_path):
    root = _init_proj(tmp_path / "rev_pure")
    (root / "docs").mkdir()
    doc = root / "docs" / "item.md"
    orig_bytes = b"# Pure Intent\n\n## Context\nReason.\n"
    doc.write_bytes(orig_bytes)

    for dt in ("pr-faq", "rfc", "adr", "user-story", "test-strategy", "implementation-plan"):
        rc, out, _ = _run_cli(["reverse", str(doc), dt, "--root", str(root), "--json"])
        assert rc == 2, (dt, out)
        data = json.loads(out)
        assert data["status"] == "rejected_pure_intent" and data["tier"] == "pure_intent"
        assert doc.read_bytes() == orig_bytes


def test_reverse_provenance_separation_tbd_and_readonly_active_spec(tmp_path):
    root = _init_proj(tmp_path / "rev_proj")
    (root / "docs").mkdir()
    (root / "src").mkdir()
    (root / "db").mkdir()

    # 上位要求文書なしケース: normative_from_req は TBD（上位要求未確認）になる
    spec = root / "docs" / "detail.md"
    spec_bytes = b"# Detail\n\n## DD-01\nprocess\n\n## DD-02\ndata\n"
    spec.write_bytes(spec_bytes)

    (root / "src" / "service.py").write_text(
        "# @seihon: DD-01\n"
        "@app.post('/orders')\n"
        "def create_order(user_id: int, amount: int) -> dict:\n"
        "    if amount <= 0:\n"
        "        raise ValueError('bad')\n"
        "    return {'ok': True}\n",
        encoding="utf-8",
    )
    (root / "db" / "schema.sql").write_text(
        "-- @seihon-file: DD-02\n"
        "CREATE TABLE orders (\n"
        "  id INTEGER PRIMARY KEY,\n"
        "  amount INTEGER NOT NULL\n"
        ");\n"
        "CREATE INDEX idx_orders_amount ON orders (amount);\n",
        encoding="utf-8",
    )

    out_json = root / ".seihon" / "staging" / "st-rev" / "skeleton.json"
    rc, out, _ = _run_cli(
        [
            "reverse",
            str(spec),
            "detailed-design-process",
            "--root",
            str(root),
            "--out",
            str(out_json),
            "--json",
        ]
    )
    assert rc == 0, out
    data = json.loads(out)
    assert data["status"] == "ok"
    assert data["tier"] == "structural_projection"
    assert out_json.exists()
    # 現行仕様書は完全に読取専用（バイト一致）
    assert spec.read_bytes() == spec_bytes

    facts = data["facts"]
    assert len(facts) >= 4
    # 全項目に provenance 必須
    assert all(f.get("provenance") in ("observed_from_code", "normative_from_req") for f in facts)
    observed = [f for f in facts if f["provenance"] == "observed_from_code"]
    normative = [f for f in facts if f["provenance"] == "normative_from_req"]
    assert any(f["source"]["symbol"] == "create_order" and f["details"]["raises"] == ["ValueError"] for f in observed)
    assert any(
        f["category"] == "code_excerpt"
        and f["details"]["language"] == "sql"
        and "CREATE TABLE orders" in f["details"]["excerpt"]
        for f in observed
    )
    assert normative and all(f["details"]["value"] == "TBD（上位要求未確認）" for f in normative)

    # 現行仕様書を --out で上書きしようとする試みは終了コード2で拒否
    rc_ow, _, _ = _run_cli(
        ["reverse", str(spec), "detailed-design-process", "--root", str(root), "--out", str(spec), "--json"]
    )
    assert rc_ow == 2
    assert spec.read_bytes() == spec_bytes

    # 上位要求文書から参照があれば req_evidence が紐づく
    (root / "docs" / "srs.md").write_text("# SRS\n\n## REQ-99\n注文は正数のみ。\n", encoding="utf-8")
    spec.write_text("# Detail\n\n## DD-01\n上位: REQ-99\n", encoding="utf-8")
    res_up, rc_up = es.run_reverse(root, spec, "detailed-design-process")
    assert rc_up == 0
    norm_up = [f for f in res_up["facts"] if f["provenance"] == "normative_from_req"]
    assert norm_up and all(f["details"]["req_evidence"] and f["details"]["req_evidence"][0]["id"] == "REQ-99" for f in norm_up)


def test_retire_and_reverse_require_resolvable_root(tmp_path):
    # .seihon/ も .git もない独立ディレクトリでは --root 未指定時に終了コード2
    bare = tmp_path / "bare_dir"
    bare.mkdir()
    doc = bare / "a.md"
    doc.write_text("# A\n", encoding="utf-8")
    env_override = {"GIT_CEILING_DIRECTORIES": str(tmp_path)}

    for argv in (
        ["retire", str(doc), "--reason", "r", "--json"],
        ["retire", "--resume", "tx-missing", "--json"],
        ["retire", "--abort", "tx-missing", "--json"],
        ["reverse", str(doc), "external-design", "--json"],
    ):
        env = os.environ.copy()
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env.update(env_override)
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "seihon_cli.py"), *argv],
            cwd=str(bare),
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert proc.returncode == 2, (argv, proc.stdout, proc.stderr)


def test_reverse_all_15_allowed_types_unknown_type_and_inconsistent_code(tmp_path):
    root = _init_proj(tmp_path / "rev_15")
    (root / "docs").mkdir()
    (root / "src").mkdir()
    doc = root / "docs" / "spec.md"
    doc.write_text("# Spec\n\n## SP-01\n本文。\n", encoding="utf-8")
    (root / "src" / "mod.go").write_text(
        "// @seihon-start: SP-01\npackage p\nfunc Calc(x int) int { return x }\n// @seihon-end: SP-01\n",
        encoding="utf-8",
    )

    allowed_15 = [k for k, v in es.DOC_TYPE_TIERS.items() if v["reverse_allowed"]]
    assert len(allowed_15) == 15
    for dt in allowed_15:
        res, rc = es.run_reverse(root, doc, dt)
        assert rc == 0 and res["status"] == "ok", (dt, res)
        assert res["tier"] in ("hybrid_contract", "structural_projection")
        assert all(f["provenance"] in ("observed_from_code", "normative_from_req") for f in res["facts"])
        assert any(
            f["provenance"] == "observed_from_code"
            and f["category"] == "code_excerpt"
            and f["details"]["language"] == "go"
            and "func Calc" in f["details"]["excerpt"]
            for f in res["facts"]
        )

    # 未定義 doc_type は終了コード2
    rc_unk, _, _ = _run_cli(["reverse", str(doc), "nonexistent-type", "--root", str(root), "--json"])
    assert rc_unk == 2

    # 紐づくコードが解析不能な場合は status="inconsistent" かつ終了コード1
    (root / "src" / "mod.go").write_text("// @seihon-file: SP-01\nvar s = \"unclosed\n", encoding="utf-8")
    res_inc, rc_inc = es.run_reverse(root, doc, "detailed-design-process")
    assert rc_inc == 1 and res_inc["status"] == "inconsistent"
    assert any(d["code"] == "unparseable_linked_code" for d in res_inc["diagnostics"])


def test_retire_replace_incoming_anchor_warning_and_symlink_rejection(tmp_path):
    root = _init_proj(tmp_path / "ret_edge")
    (root / "docs").mkdir()
    target = root / "docs" / "api.md"
    caller = root / "docs" / "overview.md"
    target.write_text("# API\n\n## Old Heading\nbody\n", encoding="utf-8")
    caller.write_text("# Overview\n\n[API](api.md#old-heading)\n", encoding="utf-8")

    st = root / ".seihon" / "staging" / "st-anchor"
    st.mkdir(parents=True)
    cand = st / "api.md"
    cand.write_text("# API v2\n\n## New Heading\nbody\n", encoding="utf-8")

    res, rc = rd.run_retire(root, [target], reasons=["見出し改訂"], replace_with=[cand], date_str="2026-12-28")
    assert rc == 0 and res["status"] == "committed"
    assert len(res.get("incoming_anchor_warnings", [])) == 1
    assert res["incoming_anchor_warnings"][0]["fragment"] == "old-heading"

    # symlink 自身の退避や外向き symlink は終了コード2で拒否
    outside = tmp_path / "secret.md"
    outside.write_text("# Secret\n", encoding="utf-8")
    sym = root / "docs" / "link.md"
    sym.symlink_to(outside)
    rc_sym, _, _ = _run_cli(["retire", str(sym), "--reason", "bad", "--root", str(root), "--json"])
    assert rc_sym == 2


# ---------------------------------------------------------------------------
# Phase 2 独立監査 第1巡指摘（B-01〜B-05 / M-01〜M-08 / N-01）回帰テスト
# ---------------------------------------------------------------------------


def test_audit_p2_b01_b02_m02_tampered_tx_missing_history_corrupt_candidate_and_mid_edit(tmp_path):
    # B-01: tx.json の source_rel を無関係文書へ改ざん -> --resume / --abort とも exit 2 で無関係文書を無傷保護
    for mode_name in ("retire", "replace"):
        root = _init_proj(tmp_path / f"b01_{mode_name}")
        (root / "docs").mkdir()
        d1, d2 = root / "docs" / "d1.md", root / "docs" / "d2.md"
        unrel = root / "docs" / "unrelated.md"
        d1.write_text("# D1\n", encoding="utf-8")
        d2.write_text("# D2\n", encoding="utf-8")
        unrel_bytes = b"# UNRELATED DO NOT TOUCH\n"
        unrel.write_bytes(unrel_bytes)
        replace_args = None
        if mode_name == "replace":
            st = root / ".seihon" / "staging" / "st-b01"
            st.mkdir(parents=True)
            c1, c2 = st / "d1.md", st / "d2.md"
            c1.write_text("# D1 new\n", encoding="utf-8")
            c2.write_text("# D2 new\n", encoding="utf-8")
            replace_args = [c1, c2]

        def _fail_2nd(stage: str, idx: int, _item: dict) -> None:
            if stage == "before_active_update" and idx == 1:
                raise OSError("fail 2nd")

        rf, rcf = rd.run_retire(root, [d1, d2], reasons=["r"], replace_with=replace_args, date_str="2026-12-28", fail_hook=_fail_2nd)
        assert rcf == 1 and rf["status"] == "partial_failed"
        tx_id = rf["tx_id"]
        tx_file = root / ".seihon" / "tx" / tx_id / "tx.json"
        tx_obj = json.loads(tx_file.read_text(encoding="utf-8"))
        tx_obj["items"][1]["source_rel"] = "docs/unrelated.md"
        tx_file.write_text(json.dumps(tx_obj), encoding="utf-8")

        for sub_flag in ("--resume", "--abort"):
            rc_t, _, _ = _run_cli(["retire", sub_flag, tx_id, "--root", str(root), "--json"])
            assert rc_t == 2, (mode_name, sub_flag)
            assert unrel.read_bytes() == unrel_bytes

        # M-02: tx.json の復旧先をルート外 ../outside.md に改ざんしても exit 2
        tx_obj["items"][1]["source_rel"] = "../outside.md"
        tx_file.write_text(json.dumps(tx_obj), encoding="utf-8")
        rc_esc, _, _ = _run_cli(["retire", "--resume", tx_id, "--root", str(root), "--json"])
        assert rc_esc == 2

    # B-02: 確定履歴欠損・ステージ候補破損（非UTF-8）・中断中現行追記はいずれも --resume exit 2 かつバックアップ保持
    for scenario in ("missing_history", "corrupt_candidate", "mid_edit"):
        root = _init_proj(tmp_path / f"b02_{scenario}")
        (root / "docs").mkdir()
        d1, d2 = root / "docs" / "d1.md", root / "docs" / "d2.md"
        d1.write_text("# D1\n", encoding="utf-8")
        d2.write_text("# D2\n", encoding="utf-8")
        st = root / ".seihon" / "staging" / "st-b02"
        st.mkdir(parents=True)
        c1, c2 = st / "d1.md", st / "d2.md"
        c1.write_text("# D1 new\n", encoding="utf-8")
        c2.write_text("# D2 new\n", encoding="utf-8")

        def _fail_2nd(stage: str, idx: int, _item: dict) -> None:
            if stage == "before_active_update" and idx == 1:
                raise OSError("fail 2nd")

        rf, rcf = rd.run_retire(root, [d1, d2], reasons=["r"], replace_with=[c1, c2], date_str="2026-12-28", fail_hook=_fail_2nd)
        assert rcf == 1
        tx_id = rf["tx_id"]
        if scenario == "missing_history":
            (root / "docs" / "old" / "2026-12-28-d1.md").unlink()
        elif scenario == "corrupt_candidate":
            (root / ".seihon" / "tx" / tx_id / "staged_replace" / "001-d2.md").write_bytes(b"\xff")
        elif scenario == "mid_edit":
            d2.write_text("# D2 manually edited during outage\n", encoding="utf-8")

        rc_r, _, _ = _run_cli(["retire", "--resume", tx_id, "--root", str(root), "--json"])
        assert rc_r == 2, scenario
        assert (root / ".seihon" / "tx" / tx_id / "backups").is_dir(), scenario
        if scenario == "mid_edit":
            assert "manually edited" in d2.read_text(encoding="utf-8")

    # M-02: tx.json が外部JSONへのsymlinkでも内容を読まず exit 2
    root_m2 = _init_proj(tmp_path / "m02_sym")
    (root_m2 / "docs").mkdir()
    (root_m2 / "docs" / "a.md").write_text("# A\n", encoding="utf-8")
    outside_json = tmp_path / "outside_secret.json"
    outside_json.write_text('{"OUTSIDE_MARKER": 1, bad', encoding="utf-8")
    tx_sub = root_m2 / ".seihon" / "tx" / "tx-sym"
    tx_sub.mkdir(parents=True)
    (tx_sub / "tx.json").symlink_to(outside_json)
    rc_m2, out_m2, err_m2 = _run_cli(["retire", str(root_m2 / "docs" / "a.md"), "--reason", "r", "--root", str(root_m2), "--json"])
    assert rc_m2 == 2
    assert "OUTSIDE_MARKER" not in out_m2 and "OUTSIDE_MARKER" not in err_m2


def test_audit_p2_b03_b04_b05_m01_seihon_symlink_out_protect_fenced_header_and_prepare_fail(tmp_path):
    # B-03: .seihon 自身がプロジェクト内別ディレクトリへのsymlinkなら隔離突破・削除を許さず exit 2
    root_b3 = tmp_path / "b03"
    root_b3.mkdir()
    (root_b3 / "docs").mkdir()
    doc = root_b3 / "docs" / "a.md"
    doc.write_text("# A\n", encoding="utf-8")
    live = root_b3 / "live"
    (live / "staging" / "t").mkdir(parents=True)
    cand = live / "staging" / "t" / "a.md"
    other = live / "staging" / "t" / "other.md"
    cand.write_text("# A new\n", encoding="utf-8")
    other.write_text("# Keep other\n", encoding="utf-8")
    (root_b3 / ".seihon").symlink_to(live)

    rc_b3, _, _ = _run_cli(
        ["retire", str(doc), "--reason", "r", "--replace-with", str(root_b3 / ".seihon" / "staging" / "t" / "a.md"), "--root", str(root_b3), "--json"]
    )
    assert rc_b3 == 2
    assert other.exists()

    # B-04: reverse --out で別の現行仕様書や既存JSONへの上書きを拒否（exit 2・内容無傷）
    root_b4 = _init_proj(tmp_path / "b04")
    (root_b4 / "docs").mkdir()
    a_doc = root_b4 / "docs" / "a.md"
    srs_doc = root_b4 / "docs" / "srs.md"
    a_doc.write_text("# A\n", encoding="utf-8")
    srs_bytes = b"# SRS MUST NOT BE OVERWRITTEN\n"
    srs_doc.write_bytes(srs_bytes)

    rc_ow_other, _, _ = _run_cli(["reverse", str(a_doc), "test-case-spec", "--out", str(srs_doc), "--root", str(root_b4), "--json"])
    assert rc_ow_other == 2
    assert srs_doc.read_bytes() == srs_bytes

    new_out = root_b4 / ".seihon" / "staging" / "st1" / "skel.json"
    rc_first, _, _ = _run_cli(["reverse", str(a_doc), "test-case-spec", "--out", str(new_out), "--root", str(root_b4), "--json"])
    assert rc_first == 0 and new_out.exists()
    rc_second, _, _ = _run_cli(["reverse", str(a_doc), "test-case-spec", "--out", str(new_out), "--root", str(root_b4), "--json"])
    assert rc_second == 2

    # B-05: コードフェンス内の退避ヘッダ例を破壊せず、所定位置へ正規退避ヘッダを挿入する
    root_b5 = _init_proj(tmp_path / "b05")
    (root_b5 / "docs").mkdir()
    fenced_doc = root_b5 / "docs" / "guide.md"
    fenced_doc.write_text(
        "# Guide\n\n"
        "```markdown\n"
        "<!-- seihon:retired:start -->\n"
        "UNIQUE EXAMPLE\n"
        "<!-- seihon:retired:end -->\n"
        "```\n",
        encoding="utf-8",
    )
    r_b5, rc_b5 = rd.run_retire(root_b5, [fenced_doc], reasons=["例示保護確認"], date_str="2026-12-28")
    assert rc_b5 == 0
    ret_b5_text = (root_b5 / r_b5["retired_paths"][0]).read_text(encoding="utf-8")
    assert ret_b5_text.startswith("# Guide\n\n<!-- seihon:retired:start -->")
    assert "UNIQUE EXAMPLE" in ret_b5_text

    # M-01: 準備段階（staged_retired 書込）および初回 old/ 確定前の失敗では残骸を残さず後続退避が成功する
    root_m1 = _init_proj(tmp_path / "m01")
    (root_m1 / "docs").mkdir()
    doc_m1 = root_m1 / "docs" / "m.md"
    doc_m1.write_text("# M\n", encoding="utf-8")

    def _fail_prepare(stage: str, idx: int, _d: dict) -> None:
        if stage == "before_staged_retired_write":
            raise OSError("prepare failure")

    with pytest.raises(OSError):
        rd.run_retire(root_m1, [doc_m1], reasons=["prep"], fail_hook=_fail_prepare)
    assert not any((root_m1 / ".seihon" / "tx").iterdir())

    def _fail_first_retire(stage: str, idx: int, _item: dict) -> None:
        if stage == "before_retire_write" and idx == 0:
            raise OSError("first retire failure")

    r_pre, rc_pre = rd.run_retire(root_m1, [doc_m1], reasons=["pre"], fail_hook=_fail_first_retire)
    assert rc_pre == 1 and r_pre["status"] == "aborted_before_commit"
    assert not any((root_m1 / ".seihon" / "tx").iterdir())
    # 残骸がないため直後の通常退避がブロックされず成功する
    r_ok, rc_ok = rd.run_retire(root_m1, [doc_m1], reasons=["ok"], date_str="2026-12-28")
    assert rc_ok == 0 and r_ok["status"] == "committed"


def test_audit_p2_m03_m04_m05_m06_m07_m08_n01_edge_cases(tmp_path):
    root = _init_proj(tmp_path / "m_edges")
    (root / "docs").mkdir()

    # M-03: `[id]:` の直後が空行でも無限ループせず有限時間で完了する
    d_m3 = root / "docs" / "blank_ref.md"
    d_m3.write_text("# Ref\n\n[id]:\n\n本文。\n", encoding="utf-8")
    links = rd.extract_markdown_links(d_m3.read_text(encoding="utf-8"))
    assert links == []

    # M-04: パス中の URL 予約文字（a#b.md の %23）を再符号化しフラグメント化けさせない
    (root / "docs" / "a#b.md").write_text("# HashFile\n", encoding="utf-8")
    d_m4 = root / "docs" / "has_hash_link.md"
    d_m4.write_text("# HashLink\n\n[frag](a%23b.md)\n", encoding="utf-8")
    r_m4, rc_m4 = rd.run_retire(root, [d_m4], reasons=["予約文字確認"], date_str="2026-12-28")
    assert rc_m4 == 0
    assert "[frag](../a%23b.md)" in (root / r_m4["retired_paths"][0]).read_text(encoding="utf-8")

    # M-05: 引用内参照リンク定義 `> [r]: target.md` も着信リンクとして検出する
    d_t = root / "docs" / "quoted_target.md"
    d_q = root / "docs" / "quoted_caller.md"
    d_t.write_text("# T\n", encoding="utf-8")
    d_q.write_text("# Q\n\n> [target][r]\n>\n> [r]: quoted_target.md\n", encoding="utf-8")
    r_m5, rc_m5 = rd.run_retire(root, [d_t], reasons=["着信引用確認"], date_str="2026-12-28")
    assert rc_m5 == 1 and r_m5["status"] == "rejected_dangling_incoming"
    assert any(inc["source"] == "docs/quoted_caller.md" for inc in r_m5["dangling_incoming_links"])

    # M-08: 置換候補自体にリンク切れがある場合は exit 1・原本無傷
    (root / "docs" / "keep.md").write_text("# Keep\n", encoding="utf-8")
    d_m8 = root / "docs" / "cand_check.md"
    orig_m8 = b"# Orig\n\n[x](keep.md)\n"
    d_m8.write_bytes(orig_m8)
    st_m8 = root / ".seihon" / "staging" / "st-m8"
    st_m8.mkdir(parents=True)
    bad_c = st_m8 / "cand_check.md"
    bad_c.write_text("# New\n\n[x](missing.md)\n", encoding="utf-8")
    r_m8, rc_m8 = rd.run_retire(root, [d_m8], reasons=["候補検証"], replace_with=[bad_c], date_str="2026-12-28")
    assert rc_m8 == 1 and r_m8["status"] == "verification_failed"
    assert d_m8.read_bytes() == orig_m8

    # M-06 + M-07: 非要求文書 log.md の LOG-2 は上位要求根拠にしない / SQL 複合型・コメント・範囲外分離
    root_rev = _init_proj(tmp_path / "m67")
    (root_rev / "docs").mkdir()
    (root_rev / "db").mkdir()
    (root_rev / "docs" / "log.md").write_text("# Log\n\n## LOG-2\n作業ログ。\n", encoding="utf-8")
    tc_doc = root_rev / "docs" / "tc.md"
    tc_doc.write_text("# TC\n\n## DB-01\n参照: LOG-2\n", encoding="utf-8")
    (root_rev / "db" / "schema.sql").write_text(
        "-- CREATE TABLE ghost (id INT);\n"
        "/* CREATE TABLE ghost2 (id INT); */\n"
        "-- @seihon-start: DB-01\n"
        "CREATE TABLE payments (\n"
        "  id INTEGER PRIMARY KEY,\n"
        "  amt DECIMAL(10,2) NOT NULL\n"
        ");\n"
        "-- @seihon-end: DB-01\n"
        "CREATE TABLE outside_tbl (\n"
        "  k TEXT\n"
        ");\n",
        encoding="utf-8",
    )
    res_67, rc_67 = es.run_reverse(root_rev, tc_doc, "test-case-spec")
    assert rc_67 == 0, res_67
    norm_67 = [f for f in res_67["facts"] if f["provenance"] == "normative_from_req"]
    assert norm_67 and all(f["details"]["value"] == "TBD（上位要求未確認）" for f in norm_67)

    sql_excerpts = [f for f in res_67["facts"] if f["category"] == "code_excerpt" and f["details"]["language"] == "sql"]
    assert len(sql_excerpts) == 1
    assert "CREATE TABLE payments" in sql_excerpts[0]["details"]["excerpt"]
    assert "outside_tbl" not in sql_excerpts[0]["details"]["excerpt"]
    assert sql_excerpts[0]["linked_ids"] == ["DB-01"]

    # N-01: reverse / retire のエラーJSONに trace 専用キー baseline_updated が混入しない
    bare = tmp_path / "n01_bare"
    bare.mkdir()
    (bare / "a.md").write_text("# A\n", encoding="utf-8")
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["GIT_CEILING_DIRECTORIES"] = str(tmp_path)
    for argv in (["reverse", "a.md", "srs", "--json"], ["retire", "a.md", "--reason", "r", "--json"]):
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "seihon_cli.py"), *argv],
            cwd=str(bare),
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert proc.returncode == 2
        err_obj = json.loads(proc.stdout)
        assert set(err_obj.keys()) == {"status", "error"}


def test_audit_pass2_regressions(tmp_path: Path) -> None:
    """監査第2巡（B-01/B-02/B-03/B-05/M-01/M-04〜M-08/B2-01/B2-02/M2-01/M2-02）の全回帰を検証する。"""
    # B-01(items省略・mode反転) + B-02(generation_id空/欠落) + B2-01(staging_dirs改ざん)
    root = _init_proj(tmp_path / "p2_tx")
    (root / "docs").mkdir()
    a_doc = root / "docs" / "a.md"
    b_doc = root / "docs" / "b.md"
    a_orig = b"# A\n\nbody a\n"
    b_orig = b"# B\n\nbody b\n"
    a_doc.write_bytes(a_orig)
    b_doc.write_bytes(b_orig)

    st_dir = root / ".seihon" / "staging" / "st-p2"
    st_dir.mkdir(parents=True)
    cand_a = st_dir / "a.md"
    cand_b = st_dir / "b.md"
    cand_a.write_text("# A v2\n", encoding="utf-8")
    cand_b.write_text("# B v2\n", encoding="utf-8")

    other_st = root / ".seihon" / "staging" / "other"
    other_st.mkdir(parents=True)
    other_keep = other_st / "keep.txt"
    other_keep.write_text("KEEP", encoding="utf-8")

    def fail_mid(stage: str, idx: int, _item: dict[str, object]) -> None:
        if stage == "before_active_update" and idx == 1:
            raise RuntimeError("injected mid fail")

    res_mid, rc_mid = rd.run_retire(
        root,
        [a_doc, b_doc],
        reasons=["監査第2巡テスト"],
        replace_with=[cand_a, cand_b],
        date_str="2026-12-28",
        fail_hook=fail_mid,
    )
    assert rc_mid == 1 and res_mid["status"] == "partial_failed"
    tx_id = res_mid["tx_id"]
    tx_file = root / ".seihon" / "tx" / tx_id / "tx.json"
    orig_tx_raw = tx_file.read_text(encoding="utf-8")

    # B-01a: items[0] を省略して --abort しても拒否される
    tampered = json.loads(orig_tx_raw)
    tampered["items"] = tampered["items"][1:]
    tx_file.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(SeihonJsonError):
        rd.run_retire_abort(root, tx_id)

    # B-01b: mode を replace -> retire へ反転して --resume しても拒否される
    tampered = json.loads(orig_tx_raw)
    tampered["mode"] = "retire"
    tx_file.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(SeihonJsonError):
        rd.run_retire_resume(root, tx_id)

    # B-02: generation_id が空文字またはキー欠落なら拒否される
    for bad_gen in ("", None):
        tampered = json.loads(orig_tx_raw)
        if bad_gen is None:
            tampered.pop("generation_id", None)
        else:
            tampered["generation_id"] = bad_gen
        tx_file.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
        with pytest.raises(SeihonJsonError):
            rd.run_retire_resume(root, tx_id)

    # B2-01: staging_dirs に無関係な .seihon/staging/other を混入させても拒否され other/keep.txt は無傷
    tampered = json.loads(orig_tx_raw)
    tampered["staging_dirs"] = sorted(set(tampered["staging_dirs"]) | {".seihon/staging/other"})
    tx_file.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(SeihonJsonError):
        rd.run_retire_resume(root, tx_id)
    assert other_keep.exists() and other_keep.read_text(encoding="utf-8") == "KEEP"

    # 元の tx.json に戻して正常 abort で原本復元を確認
    tx_file.write_text(orig_tx_raw, encoding="utf-8")
    res_ab, rc_ab = rd.run_retire_abort(root, tx_id)
    assert rc_ab == 0 and res_ab["status"] == "aborted"
    assert a_doc.read_bytes() == a_orig and b_doc.read_bytes() == b_orig
    assert other_keep.exists()

    # B-03: 単独退避でも .seihon/staging が symlink なら確定前に拒否し原本無傷
    root_b3 = _init_proj(tmp_path / "p2_b3")
    (root_b3 / "docs").mkdir()
    b3_doc = root_b3 / "docs" / "only.md"
    b3_orig = b"# Only\n"
    b3_doc.write_bytes(b3_orig)
    ext_dir = tmp_path / "p2_b3_ext"
    ext_dir.mkdir()
    (ext_dir / "stay.txt").write_text("STAY", encoding="utf-8")
    (root_b3 / ".seihon").mkdir(exist_ok=True)
    (root_b3 / ".seihon" / "staging").symlink_to(ext_dir)
    with pytest.raises(SeihonPathError):
        rd.run_retire(root_b3, [b3_doc], reasons=["staging symlink 検証"], date_str="2026-12-28")
    assert b3_doc.exists() and b3_doc.read_bytes() == b3_orig
    assert (ext_dir / "stay.txt").exists()
    assert not (root_b3 / "docs" / "old").exists()

    # B2-02: コミット直前（before_active_update）の並行編集 LATEST を上書きせず保全する
    root_b22 = _init_proj(tmp_path / "p2_b22")
    (root_b22 / "docs").mkdir()
    c_doc = root_b22 / "docs" / "conc.md"
    c_doc.write_text("# Old\n", encoding="utf-8")

    def edit_concurrently(stage: str, _idx: int, _item: dict[str, object]) -> None:
        if stage == "before_active_update":
            c_doc.write_text("# LATEST USER EDIT\n", encoding="utf-8")

    res_b22, rc_b22 = rd.run_retire(
        root_b22,
        [c_doc],
        reasons=["並行編集保護"],
        date_str="2026-12-28",
        fail_hook=edit_concurrently,
    )
    assert rc_b22 == 1 and res_b22["status"] == "partial_failed"
    assert c_doc.read_text(encoding="utf-8") == "# LATEST USER EDIT\n"
    # 後続の --resume / --abort も利用者の並行編集を上書きしない
    with pytest.raises(SeihonPathError):
        rd.run_retire_resume(root_b22, res_b22["tx_id"])
    with pytest.raises(SeihonPathError):
        rd.run_retire_abort(root_b22, res_b22["tx_id"])
    assert c_doc.read_text(encoding="utf-8") == "# LATEST USER EDIT\n"

    # M-01: tx.json 書出直後の整合検証が失敗しても tx_dir が残留しない
    root_m1 = _init_proj(tmp_path / "p2_m1")
    (root_m1 / "docs").mkdir()
    m1_doc = root_m1 / "docs" / "m1.md"
    m1_doc.write_text("# M1\n", encoding="utf-8")

    def tamper_during_prepare(stage: str, _idx: int, _item: dict[str, object]) -> None:
        if stage == "before_staged_retired_write":
            m1_doc.write_text("# Changed During Prepare\n", encoding="utf-8")

    with pytest.raises(SeihonPathError):
        rd.run_retire(
            root_m1,
            [m1_doc],
            reasons=["準備段階整合失敗清掃"],
            date_str="2026-12-28",
            fail_hook=tamper_during_prepare,
        )
    assert list((root_m1 / ".seihon" / "tx").iterdir()) == []

    # B-05(リスト内フェンス) + M-04(x%29y.md) + M-05(4空白リスト継続refdef) + M-08(staging内参照) + M2-01(YAMLフロントマター)
    root_md = _init_proj(tmp_path / "p2_md")
    (root_md / "docs").mkdir()
    (root_md / "docs" / "x)y.md").write_text("# Paren\n", encoding="utf-8")
    (root_md / "docs" / "b.md").write_text("# B\n", encoding="utf-8")
    fenced_doc = root_md / "docs" / "list_fence.md"
    fenced_doc.write_text(
        "- ~~~md\n"
        "  # Fake H1\n"
        "  <!-- seihon:retired:start -->\n"
        "  [eg](b.md)\n"
        "  <!-- seihon:retired:end -->\n"
        "  ~~~\n\n"
        "[real](b.md)\n"
        "[paren](x%29y.md)\n",
        encoding="utf-8",
    )
    r_f, rc_f = rd.run_retire(root_md, [fenced_doc], reasons=["フェンスと括弧URL"], date_str="2026-12-28")
    assert rc_f == 0, r_f
    ret_txt = (root_md / r_f["retired_paths"][0]).read_text(encoding="utf-8")
    assert "  [eg](b.md)\n" in ret_txt
    assert "[real](../b.md)" in ret_txt
    assert "[paren](../x%29y.md)" in ret_txt
    assert rd._parse_retire_header_metadata(ret_txt) is not None

    # M-05: 4空白リスト継続の参照リンク定義も着信リンクとして検出する
    inc_t = root_md / "docs" / "list_inc_target.md"
    inc_c = root_md / "docs" / "list_inc_caller.md"
    inc_t.write_text("# Target\n", encoding="utf-8")
    inc_c.write_text("# Caller\n\n1.  [link][r]\n\n    [r]: list_inc_target.md\n", encoding="utf-8")
    r_inc, rc_inc = rd.run_retire(root_md, [inc_t], reasons=["リスト継続着信"], date_str="2026-12-28")
    assert rc_inc == 1 and r_inc["status"] == "rejected_dangling_incoming"
    assert any(x["source"] == "docs/list_inc_caller.md" for x in r_inc["dangling_incoming_links"])

    # M-08: 置換候補が .seihon/staging 配下資産を指す場合は exit 1 で拒否する
    st_m8 = root_md / ".seihon" / "staging" / "s8"
    st_m8.mkdir(parents=True)
    (st_m8 / "asset.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    cand_m8 = st_m8 / "b.md"
    cand_m8.write_text("# B2\n\n![img](../.seihon/staging/s8/asset.png)\n", encoding="utf-8")
    b_before = (root_md / "docs" / "b.md").read_bytes()
    r_m8, rc_m8 = rd.run_retire(
        root_md,
        [root_md / "docs" / "b.md"],
        reasons=["staging資産リンク拒否"],
        replace_with=[cand_m8],
        date_str="2026-12-28",
    )
    assert rc_m8 == 1 and r_m8["status"] == "verification_failed"
    assert (root_md / "docs" / "b.md").read_bytes() == b_before

    # M2-01: YAMLフロントマター付き文書の退避ヘッダ挿入と同一状態再読取の一致
    fm_doc = root_md / "docs" / "frontmatter.md"
    fm_body = "---\ntitle: A\n---\n# A\n\nbody\n"
    fm_doc.write_text(fm_body, encoding="utf-8")
    r_fm1, rc_fm1 = rd.run_retire(root_md, [fm_doc], reasons=["フロントマター検証"], date_str="2026-12-28")
    assert rc_fm1 == 0, r_fm1
    fm_ret_text = (root_md / r_fm1["retired_paths"][0]).read_text(encoding="utf-8")
    assert fm_ret_text.startswith("---\ntitle: A\n---\n# A\n\n<!-- seihon:retired:start -->")
    assert rd._parse_retire_header_metadata(fm_ret_text) is not None
    # 同内容を再配置して2回目退避すると同一状態抑止が機能する
    fm_doc.write_text(fm_body, encoding="utf-8")
    r_fm2, rc_fm2 = rd.run_retire(root_md, [fm_doc], reasons=["再退避抑止"], date_str="2026-12-28")
    assert rc_fm2 == 0 and r_fm2["status"] == "already_retired_same_state"

    # M-06(frequency-log.md & フェンス内見出し) + M-07(SQL文字列内DDL/DEFAULT/関数式INDEX) + M2-02(JS範囲外)
    root_rev = _init_proj(tmp_path / "p2_rev")
    (root_rev / "docs").mkdir()
    (root_rev / "db").mkdir()
    (root_rev / "src").mkdir()
    (root_rev / "docs" / "frequency-log.md").write_text(
        "# Frequency Log\n\n"
        "```md\n# 機能要件一覧\n```\n\n"
        "## REQ-12\n計測ログ。\n",
        encoding="utf-8",
    )
    target_doc = root_rev / "docs" / "design.md"
    target_doc.write_text("# Design\n\n## DB-01\n参照: REQ-12\n", encoding="utf-8")
    (root_rev / "db" / "schema.sql").write_text(
        "SELECT 'CREATE TABLE fake(x int)';\n"
        "-- @seihon-start: DB-01\n"
        "CREATE TABLE items (\n"
        "  id INTEGER PRIMARY KEY,\n"
        "  label TEXT DEFAULT 'PRIMARY KEY' NOT NULL\n"
        ");\n"
        "CREATE INDEX ix_items ON items(lower(label), id);\n"
        "-- @seihon-end: DB-01\n",
        encoding="utf-8",
    )
    (root_rev / "src" / "app.js").write_text(
        "// @seihon-start: DB-01\n"
        "function yes(x) { return x; }\n"
        "// @seihon-end: DB-01\n"
        "function no(y) { return y; }\n",
        encoding="utf-8",
    )
    res_rev, rc_rev = es.run_reverse(root_rev, target_doc, "detailed-design-process")
    assert rc_rev == 0, res_rev

    # M-06: frequency-log.md の REQ-12 は上位要求根拠にならない
    norm_facts = [f for f in res_rev["facts"] if f["provenance"] == "normative_from_req"]
    assert norm_facts and all(f["details"]["value"] == "TBD（上位要求未確認）" for f in norm_facts)

    # code_excerpt: バインディング範囲のみ抜粋し範囲外（fake / function no）を混入させない
    sql_ex = [f for f in res_rev["facts"] if f["source"]["path"] == "db/schema.sql" and f["category"] == "code_excerpt"]
    assert len(sql_ex) == 1 and "CREATE TABLE items" in sql_ex[0]["details"]["excerpt"]
    assert "CREATE TABLE fake" not in sql_ex[0]["details"]["excerpt"]
    js_ex = [f for f in res_rev["facts"] if f["source"]["path"] == "src/app.js" and f["category"] == "code_excerpt"]
    assert len(js_ex) == 1 and "function yes" in js_ex[0]["details"]["excerpt"]
    assert "function no" not in js_ex[0]["details"]["excerpt"]
    assert js_ex[0]["linked_ids"] == ["DB-01"]


def test_audit_pass3_regressions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """監査第3巡の全12件（B-01/B2-01/B3-01/B-05/M-01/M-05/M-06/M-07/M2-01/M3-01/M3-02/M3-03）を検証する。"""
    # 1. B-01(候補対応入替) + B2-01(staging_dirs+replace_source_rel同時改ざん) + B3-01(abort中並行編集保護)
    root = _init_proj(tmp_path / "p3_tx")
    (root / "docs").mkdir()
    a_doc = root / "docs" / "a.md"
    b_doc = root / "docs" / "b.md"
    a_orig = b"# old1\n"
    b_orig = b"# old2\n"
    a_doc.write_bytes(a_orig)
    b_doc.write_bytes(b_orig)

    st_dir = root / ".seihon" / "staging" / "st-p3"
    st_dir.mkdir(parents=True)
    cand_a = st_dir / "a.md"
    cand_b = st_dir / "b.md"
    cand_a.write_text("# new1\n", encoding="utf-8")
    cand_b.write_text("# new2\n", encoding="utf-8")

    other_st = root / ".seihon" / "staging" / "other"
    other_st.mkdir(parents=True)
    other_keep = other_st / "keep"
    other_keep.write_text("KEEP", encoding="utf-8")

    def fail_at_b(stage: str, idx: int, _item: dict[str, object]) -> None:
        if stage == "before_active_update" and idx == 0:
            raise RuntimeError("stop before active")

    res_mid, rc_mid = rd.run_retire(
        root,
        [a_doc, b_doc],
        reasons=["第3巡トランザクション検証"],
        replace_with=[cand_a, cand_b],
        date_str="2026-12-28",
        fail_hook=fail_at_b,
    )
    assert rc_mid == 1 and res_mid["status"] == "partial_failed"
    tx_id = res_mid["tx_id"]
    tx_dir = root / ".seihon" / "tx" / tx_id
    tx_file = tx_dir / "tx.json"
    manifest_file = tx_dir / "manifest.json"
    orig_tx = tx_file.read_text(encoding="utf-8")
    orig_manifest = manifest_file.read_text(encoding="utf-8")

    # B-01: items[0] と items[1] の staged_replace_rel / replace_sha256 を対で交換しても拒否される
    tampered = json.loads(orig_tx)
    i0, i1 = tampered["items"][0], tampered["items"][1]
    i0["staged_replace_rel"], i1["staged_replace_rel"] = i1["staged_replace_rel"], i0["staged_replace_rel"]
    i0["replace_sha256"], i1["replace_sha256"] = i1["replace_sha256"], i0["replace_sha256"]
    tx_file.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
    with pytest.raises((SeihonJsonError, SeihonPathError)):
        rd.run_retire_resume(root, tx_id)

    # manifest.json 側も同時に交換されても expected_safe_base 照合で拒否される
    manifest_file.write_text(json.dumps(rd._build_tx_manifest(tampered), ensure_ascii=False), encoding="utf-8")
    with pytest.raises((SeihonJsonError, SeihonPathError)):
        rd.run_retire_resume(root, tx_id)
    manifest_file.write_text(orig_manifest, encoding="utf-8")

    # B2-01: staging_dirs + replace_source_rel を同時改ざんしても拒否され other/keep は無傷
    tampered = json.loads(orig_tx)
    tampered["staging_dirs"] = sorted(set(tampered["staging_dirs"]) | {".seihon/staging/other"})
    tampered["items"][1]["replace_source_rel"] = ".seihon/staging/other/fake.md"
    tx_file.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(SeihonJsonError):
        rd.run_retire_resume(root, tx_id)
    with pytest.raises(SeihonJsonError):
        rd.run_retire_abort(root, tx_id)
    assert other_keep.exists() and other_keep.read_text(encoding="utf-8") == "KEEP"
    tx_file.write_text(orig_tx, encoding="utf-8")

    # B3-01: abort の1件目復元後に2件目が並行編集 LATEST へ変わったら上書きせず中止・バックアップ保持
    def concurrent_edit_during_abort(stage: str, idx: int, _item: dict[str, object]) -> None:
        if stage == "before_abort_restore" and idx == 1:
            b_doc.write_text("# LATEST ABORT EDIT\n", encoding="utf-8")

    with pytest.raises(SeihonPathError):
        rd.run_retire_abort(root, tx_id, fail_hook=concurrent_edit_during_abort)
    assert b_doc.read_text(encoding="utf-8") == "# LATEST ABORT EDIT\n"
    assert (tx_dir / "backups").is_dir()

    # 2件目を元に戻せば再度 abort が冪等に完遂し、無関係な other/keep は残存する
    b_doc.write_bytes(b_orig)
    res_ab, rc_ab = rd.run_retire_abort(root, tx_id)
    assert rc_ab == 0 and res_ab["status"] == "aborted"
    assert a_doc.read_bytes() == a_orig and b_doc.read_bytes() == b_orig
    assert other_keep.exists() and other_keep.read_text(encoding="utf-8") == "KEEP"

    # 2. M-01: 初回 in_progress 記録失敗で prepared tx が残留せず次回退避が成功する
    root_m1 = _init_proj(tmp_path / "p3_m1")
    (root_m1 / "docs").mkdir()
    m1_doc = root_m1 / "docs" / "m1.md"
    m1_doc.write_text("# M1\n", encoding="utf-8")
    real_write_json = rd.atomic_write_json

    def fail_first_in_progress(path: Path, data: Any, r: Path) -> None:
        if path.name == "tx.json" and isinstance(data, dict) and data.get("status") == "in_progress":
            raise OSError("disk full on in_progress")
        real_write_json(path, data, r)

    monkeypatch.setattr(rd, "atomic_write_json", fail_first_in_progress)
    res_fail, rc_fail = rd.run_retire(root_m1, [m1_doc], reasons=["in_progress失敗清掃"], date_str="2026-12-28")
    assert rc_fail == 1 and res_fail["status"] == "aborted_before_commit"
    assert list((root_m1 / ".seihon" / "tx").iterdir()) == []
    assert m1_doc.exists()
    monkeypatch.setattr(rd, "atomic_write_json", real_write_json)
    res_ok, rc_ok = rd.run_retire(root_m1, [m1_doc], reasons=["再実行成功確認"], date_str="2026-12-28")
    assert rc_ok == 0 and res_ok["status"] == "committed"

    # 3. B-05(引用コンテナ終了) + M-05(リスト継続4/5/7/8空白) + M2-01(YAMLブロックスカラー内---)
    root_md = _init_proj(tmp_path / "p3_md")
    (root_md / "docs").mkdir()
    (root_md / "docs" / "b.md").write_text("# B\n", encoding="utf-8")
    bq_doc = root_md / "docs" / "bq_fence.md"
    bq_doc.write_text("> ~~~md\n> # fake\n\n# True\n\n[real](b.md)\n", encoding="utf-8")
    r_bq, rc_bq = rd.run_retire(root_md, [bq_doc], reasons=["引用終了後フェンス解除"], date_str="2026-12-28")
    assert rc_bq == 0, r_bq
    bq_ret = (root_md / r_bq["retired_paths"][0]).read_text(encoding="utf-8")
    assert "# True\n\n<!-- seihon:retired:start -->" in bq_ret
    assert "[real](../b.md)" in bq_ret

    # M-05: 4・5・7 空白は着信リンクとして拒否、8 空白はコードブロックとして無視
    for spaces, expect_rc in ((4, 1), (5, 1), (7, 1), (8, 0)):
        sub = _init_proj(tmp_path / f"p3_m5_{spaces}")
        (sub / "docs").mkdir()
        t_doc = sub / "docs" / "a.md"
        c_doc = sub / "docs" / "c.md"
        t_doc.write_text("# A\n", encoding="utf-8")
        c_doc.write_text(f"# C\n\n1.  [x][r]\n\n{' ' * spaces}[r]: a.md\n", encoding="utf-8")
        r_m5, rc_m5 = rd.run_retire(sub, [t_doc], reasons=["リスト継続空白確認"], date_str="2026-12-28")
        assert rc_m5 == expect_rc, f"spaces={spaces}: {r_m5}"

    # M2-01: YAML ブロックスカラー内の `  ---` で誤終了せず `# True` 直下へ挿入される
    yaml_doc = root_md / "docs" / "yaml_block.md"
    yaml_doc.write_text("---\ntitle: |\n  ---\n  # Fake\n---\n# True\n\nbody\n", encoding="utf-8")
    r_ym, rc_ym = rd.run_retire(root_md, [yaml_doc], reasons=["YAMLブロックスカラー"], date_str="2026-12-28")
    assert rc_ym == 0, r_ym
    ym_ret = (root_md / r_ym["retired_paths"][0]).read_text(encoding="utf-8")
    assert ym_ret.startswith("---\ntitle: |\n  ---\n  # Fake\n---\n# True\n\n<!-- seihon:retired:start -->")
    assert rd._parse_retire_header_metadata(ym_ret) is not None

    # 4. M3-01(退避履歴の staging 参照: 別ファイル残存 / 候補自身は事前拒否) + M3-02(resume時リンク先消失再検証)
    root_m3 = _init_proj(tmp_path / "p3_m3")
    st_m3 = root_m3 / ".seihon" / "staging" / "s-m31"
    st_m3.mkdir(parents=True)
    other_asset = st_m3 / "other.md"
    other_asset.write_text("# Other\n", encoding="utf-8")
    cand_m3 = st_m3 / "a.md"
    cand_m3.write_text("# New A\n", encoding="utf-8")
    doc_m3 = root_m3 / "a.md"
    doc_m3.write_text("# Old A\n\n[other](.seihon/staging/s-m31/other.md)\n", encoding="utf-8")
    r_m3a, rc_m3a = rd.run_retire(
        root_m3, [doc_m3], reasons=["別staging資産残存"], replace_with=[cand_m3], date_str="2026-12-28"
    )
    assert rc_m3a == 0, r_m3a
    assert other_asset.exists()
    assert "[other](../.seihon/staging/s-m31/other.md)" in (root_m3 / r_m3a["retired_paths"][0]).read_text(encoding="utf-8")

    # 候補自身（清掃で消えるファイル）を原本が参照している場合は事前拒否（exit 1）
    st_m3b = root_m3 / ".seihon" / "staging" / "s-m31b"
    st_m3b.mkdir(parents=True)
    cand_self = st_m3b / "self.md"
    cand_self.write_text("# Self New\n", encoding="utf-8")
    doc_self = root_m3 / "self.md"
    doc_self.write_text("# Self Old\n\n[self](.seihon/staging/s-m31b/self.md)\n", encoding="utf-8")
    r_m3b, rc_m3b = rd.run_retire(
        root_m3, [doc_self], reasons=["清掃対象リンク拒否"], replace_with=[cand_self], date_str="2026-12-28"
    )
    assert rc_m3b == 1 and r_m3b["status"] == "verification_failed"

    # M3-02: 中断中に候補リンク先 dep.png が削除されたら --resume は verification_failed (exit 1) で原本保持
    root_m32 = _init_proj(tmp_path / "p3_m32")
    dep_png = root_m32 / "dep.png"
    dep_png.write_bytes(b"\x89PNG\r\n\x1a\n")
    doc_m32 = root_m32 / "spec.md"
    doc_m32.write_text("# Old Spec\n", encoding="utf-8")
    st_m32 = root_m32 / ".seihon" / "staging" / "s-m32"
    st_m32.mkdir(parents=True)
    cand_m32 = st_m32 / "spec.md"
    cand_m32.write_text("# New Spec\n\n[ref](dep.png)\n", encoding="utf-8")
    r_stop, rc_stop = rd.run_retire(
        root_m32,
        [doc_m32],
        reasons=["resumeリンク再検証"],
        replace_with=[cand_m32],
        date_str="2026-12-28",
        fail_hook=fail_at_b,
    )
    assert rc_stop == 1 and r_stop["status"] == "partial_failed"
    dep_png.unlink()
    r_res, rc_res = rd.run_retire_resume(root_m32, r_stop["tx_id"])
    assert rc_res == 1 and r_res["status"] == "verification_failed"
    assert doc_m32.read_text(encoding="utf-8") == "# Old Spec\n"
    assert (root_m32 / ".seihon" / "tx" / r_stop["tx_id"] / "backups").is_dir()

    # 5. M-06(HTMLコメント見出し・Contextual部分一致) + M-07(SQL列名誤認・引用識別子DDL) + M3-03(Python明示範囲)
    root_rev = _init_proj(tmp_path / "p3_rev")
    (root_rev / "docs").mkdir()
    (root_rev / "db").mkdir()
    (root_rev / "src").mkdir()
    (root_rev / "docs" / "other.md").write_text(
        "<!--\n# 機能要件\n-->\n\n# Contextual logging\n\n## REQ-12\nlog\n",
        encoding="utf-8",
    )
    t_spec = root_rev / "docs" / "spec.md"
    t_spec.write_text("# Spec\n\n## DB-01\n参照: REQ-12\n", encoding="utf-8")
    (root_rev / "db" / "schema.sql").write_text(
        '-- @seihon-file: DB-01\n'
        'CREATE TABLE t (\n'
        '  a INT,\n'
        '  checksum INT,\n'
        '  unique_id INT\n'
        ');\n'
        'SELECT 1 AS "CREATE TABLE phantom(x int)";\n'
        'CREATE TABLE "real_tbl" ("id" INT PRIMARY KEY);\n',
        encoding="utf-8",
    )
    (root_rev / "src" / "mod.py").write_text(
        "# @seihon-start: DB-01\n"
        "def f():\n"
        "    return 1\n"
        "# @seihon-end: DB-01\n",
        encoding="utf-8",
    )
    res_rev, rc_rev = es.run_reverse(root_rev, t_spec, "detailed-design-process")
    assert rc_rev == 0, res_rev

    # M-06: HTMLコメント内見出しと Contextual logging は上位要求根拠にならない
    norm_facts = [f for f in res_rev["facts"] if f["provenance"] == "normative_from_req"]
    assert norm_facts and all(f["details"]["value"] == "TBD（上位要求未確認）" for f in norm_facts)

    sql_ex3 = [f for f in res_rev["facts"] if f["category"] == "code_excerpt" and f["details"]["language"] == "sql"]
    assert len(sql_ex3) == 1 and "checksum" in sql_ex3[0]["details"]["excerpt"]

    # M3-03: Python 明示範囲内の関数 f に DB-01 が付与される
    py_fns = {f["source"]["symbol"]: f for f in res_rev["facts"] if f["category"] == "python_function"}
    assert "f" in py_fns and py_fns["f"]["linked_ids"] == ["DB-01"]


def test_audit_pass4_regressions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """監査第4巡の全12件（B4-01/B3-01/M4-01〜M4-03/B-05/M-05/M-06/M-07/M3-01/M3-02/M3-03）を検証する。"""
    # 1. B4-01: 履歴確定後・現行削除直前に履歴ファイルが消失した場合、現行を削除せず partial_failed でバックアップ保持
    root_b4 = _init_proj(tmp_path / "p4_b4")
    doc_b4 = root_b4 / "doc.md"
    doc_b4_orig = b"# Original Doc\n"
    doc_b4.write_bytes(doc_b4_orig)

    def prune_retired(stage: str, _idx: int, item: dict[str, Any]) -> None:
        if stage == "before_active_update":
            (root_b4 / item["retired_rel"]).unlink()

    res_b4, rc_b4 = rd.run_retire(root_b4, [doc_b4], reasons=["履歴消失保護"], date_str="2026-12-28", fail_hook=prune_retired)
    assert rc_b4 == 1 and res_b4["status"] == "partial_failed"
    assert doc_b4.exists() and doc_b4.read_bytes() == doc_b4_orig
    assert (root_b4 / ".seihon" / "tx" / res_b4["tx_id"] / "backups").is_dir()

    # 2. B3-01: os.replace 呼出直前の並行編集 LATEST を replace / abort の両経路で原子的回収し元パスへ保持する
    root_cas = _init_proj(tmp_path / "p4_cas")
    cas_doc = root_cas / "a.md"
    cas_orig = b"# A\n"
    cas_doc.write_bytes(cas_orig)
    st_cas = root_cas / ".seihon" / "staging" / "st-cas"
    st_cas.mkdir(parents=True)
    cand_cas = st_cas / "a.md"
    cand_cas.write_text("# X\n", encoding="utf-8")

    real_write_meta = rd._write_captured_meta
    injected = {"done": False}

    def meta_with_race(*args: Any, **kwargs: Any) -> Path:
        res_m = real_write_meta(*args, **kwargs)
        if not injected["done"] and kwargs.get("source_rel") == "a.md":
            injected["done"] = True
            cas_doc.write_text("LATEST\n", encoding="utf-8")
        return res_m

    monkeypatch.setattr(rd, "_write_captured_meta", meta_with_race)
    res_cas, rc_cas = rd.run_retire(
        root_cas, [cas_doc], reasons=["replace直前競合"], replace_with=[cand_cas], date_str="2026-12-28"
    )
    monkeypatch.setattr(rd, "_write_captured_meta", real_write_meta)
    assert rc_cas == 1 and res_cas["status"] == "partial_failed"
    assert cas_doc.read_text(encoding="utf-8") == "LATEST\n"
    assert (root_cas / ".seihon" / "tx" / res_cas["tx_id"] / "backups").is_dir()

    # abort 経路での交換直前の並行編集も同様に保護される（置換済み候補状態から原本へ戻す交換直前の競合）
    cas_doc.write_bytes(b"# X\n")
    injected_ab = {"done": False}

    def abort_meta_with_race(*args: Any, **kwargs: Any) -> Path:
        res_m = real_write_meta(*args, **kwargs)
        if not injected_ab["done"] and kwargs.get("source_rel") == "a.md":
            injected_ab["done"] = True
            cas_doc.write_text("LATEST_ABORT\n", encoding="utf-8")
        return res_m

    monkeypatch.setattr(rd, "_write_captured_meta", abort_meta_with_race)
    with pytest.raises(SeihonPathError):
        rd.run_retire_abort(root_cas, res_cas["tx_id"])
    monkeypatch.setattr(rd, "_write_captured_meta", real_write_meta)
    assert cas_doc.read_text(encoding="utf-8") == "LATEST_ABORT\n"
    assert (root_cas / ".seihon" / "tx" / res_cas["tx_id"] / "backups").is_dir()

    # 3. M4-01(単独退避 resume 時の新規着信リンク再検査) + M4-02(status=committed 単独改ざん拒否)
    root_m41 = _init_proj(tmp_path / "p4_m41")
    a41 = root_m41 / "a.md"
    b41 = root_m41 / "b.md"
    a41.write_text("# A\n", encoding="utf-8")
    b41.write_text("# B\n", encoding="utf-8")

    def stop_first_active(stage: str, idx: int, _item: dict[str, Any]) -> None:
        if stage == "before_active_update" and idx == 0:
            raise RuntimeError("stop before active delete")

    r_s41, rc_s41 = rd.run_retire(
        root_m41, [a41, b41], reasons=["resume着信検査"], date_str="2026-12-28", fail_hook=stop_first_active
    )
    assert rc_s41 == 1 and r_s41["status"] == "partial_failed"
    tx41 = r_s41["tx_id"]
    tx41_file = root_m41 / ".seihon" / "tx" / tx41 / "tx.json"
    orig_tx41 = tx41_file.read_text(encoding="utf-8")

    # M4-02: status だけ committed へ改ざんしても resume・新規 retire の双方が exit 2 で拒否する
    fake_done = json.loads(orig_tx41)
    fake_done["status"] = "committed"
    tx41_file.write_text(json.dumps(fake_done, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(SeihonJsonError):
        rd.run_retire_resume(root_m41, tx41)
    other41 = root_m41 / "other.md"
    other41.write_text("# Other\n", encoding="utf-8")
    with pytest.raises(SeihonPathError):
        rd.run_retire(root_m41, [other41], reasons=["改ざんtxすり抜け防止"], date_str="2026-12-28")
    tx41_file.write_text(orig_tx41, encoding="utf-8")

    # M4-01: 中断中に new.md から a.md への新規着信リンクが追加されたら resume は拒否（exit 1）する
    (root_m41 / "new.md").write_text("# New\n\n[a](a.md)\n", encoding="utf-8")
    r_res41, rc_res41 = rd.run_retire_resume(root_m41, tx41)
    assert rc_res41 == 1 and r_res41["status"] == "rejected_dangling_incoming"
    assert a41.exists()

    # 4. M4-03: status=committed 最終記録失敗時も例外クラッシュせず cleaning_committed (exit 1) となり --resume で完遂できる
    root_m43 = _init_proj(tmp_path / "p4_m43")
    d43 = root_m43 / "d43.md"
    d43.write_text("# D43\n", encoding="utf-8")
    real_write_json = rd.atomic_write_json

    def fail_committed_write(path: Path, data: Any, r: Path) -> None:
        if path.name == "tx.json" and isinstance(data, dict) and data.get("status") == "committed":
            raise OSError("disk error on committed")
        real_write_json(path, data, r)

    monkeypatch.setattr(rd, "atomic_write_json", fail_committed_write)
    r_m43, rc_m43 = rd.run_retire(root_m43, [d43], reasons=["committed記録失敗"], date_str="2026-12-28")
    monkeypatch.setattr(rd, "atomic_write_json", real_write_json)
    assert rc_m43 == 1 and r_m43["status"] == "cleaning_committed"
    tx43_dir = root_m43 / ".seihon" / "tx" / r_m43["tx_id"]
    assert json.loads((tx43_dir / "tx.json").read_text(encoding="utf-8"))["status"] == "cleaning_committed"
    r_m43_res, rc_m43_res = rd.run_retire_resume(root_m43, r_m43["tx_id"])
    assert rc_m43_res == 0 and r_m43_res["status"] == "committed"

    # 5. M3-02: 適用済み候補（1件目）のリンク先が中断中に消えた場合も resume を拒否（exit 1）する
    root_m32 = _init_proj(tmp_path / "p4_m32")
    dep = root_m32 / "dep.md"
    dep.write_text("# Dep\n", encoding="utf-8")
    d1 = root_m32 / "d1.md"
    d2 = root_m32 / "d2.md"
    d1.write_text("# D1 old\n", encoding="utf-8")
    d2.write_text("# D2 old\n", encoding="utf-8")
    st32 = root_m32 / ".seihon" / "staging" / "st32"
    st32.mkdir(parents=True)
    c1 = st32 / "d1.md"
    c2 = st32 / "d2.md"
    c1.write_text("# D1 new\n\n[dep](dep.md)\n", encoding="utf-8")
    c2.write_text("# D2 new\n", encoding="utf-8")

    def stop_second_active(stage: str, idx: int, _item: dict[str, Any]) -> None:
        if stage == "before_active_update" and idx == 1:
            raise RuntimeError("stop before second active")

    r_s32, rc_s32 = rd.run_retire(
        root_m32, [d1, d2], reasons=["適用済候補リンク再検証"], replace_with=[c1, c2], date_str="2026-12-28", fail_hook=stop_second_active
    )
    assert rc_s32 == 1 and r_s32["status"] == "partial_failed"
    dep.unlink()
    r_res32, rc_res32 = rd.run_retire_resume(root_m32, r_s32["tx_id"])
    assert rc_res32 == 1 and r_res32["status"] == "verification_failed"
    assert (root_m32 / ".seihon" / "tx" / r_s32["tx_id"] / "backups").is_dir()

    # 6. M3-01: 清掃後に空になって rmdir される staging ディレクトリ参照 [s](.seihon/staging/s/) を事前拒否
    root_m31 = _init_proj(tmp_path / "p4_m31")
    st31 = root_m31 / ".seihon" / "staging" / "s"
    st31.mkdir(parents=True)
    c31 = st31 / "a.md"
    c31.write_text("# New A\n", encoding="utf-8")
    d31 = root_m31 / "a.md"
    d31.write_text("# Old A\n\n[s](.seihon/staging/s/)\n", encoding="utf-8")
    r_m31, rc_m31 = rd.run_retire(root_m31, [d31], reasons=["stagingディレクトリ消失拒否"], replace_with=[c31], date_str="2026-12-28")
    assert rc_m31 == 1 and r_m31["status"] == "verification_failed"

    # 7. B-05(フェンス内部の `> ~~~`・リスト内引用フェンス `- > ~~~`) + M-05(引用内リストの4/5/7/8空白)
    root_md = _init_proj(tmp_path / "p4_md")
    (root_md / "b.md").write_text("# B\n", encoding="utf-8")
    f_doc = root_md / "fence_nested.md"
    f_doc.write_text(
        "~~~\n"
        "> ~~~\n"
        "[example](b.md)\n"
        "~~~\n"
        "# True\n"
        "[real](b.md)\n",
        encoding="utf-8",
    )
    r_f, rc_f = rd.run_retire(root_md, [f_doc], reasons=["フェンス内部引用保護"], date_str="2026-12-28")
    assert rc_f == 0, r_f
    f_ret = (root_md / r_f["retired_paths"][0]).read_text(encoding="utf-8")
    assert "[example](b.md)" in f_ret
    assert "# True\n\n<!-- seihon:retired:start -->" in f_ret
    assert "[real](../b.md)" in f_ret

    f_doc2 = root_md / "list_bq_fence.md"
    f_doc2.write_text(
        "- > ~~~md\n"
        "  > [eg](b.md)\n"
        "  > ~~~\n\n"
        "[real](b.md)\n",
        encoding="utf-8",
    )
    r_f2, rc_f2 = rd.run_retire(root_md, [f_doc2], reasons=["リスト内引用フェンス"], date_str="2026-12-28")
    assert rc_f2 == 0, r_f2
    f_ret2 = (root_md / r_f2["retired_paths"][0]).read_text(encoding="utf-8")
    assert "[eg](b.md)" in f_ret2
    assert "[real](../b.md)" in f_ret2

    # M-05: 引用内リストの継続参照定義 4/5/7 空白は拒否(1)、8 空白は無視(0)
    for spaces, expect_rc in ((4, 1), (5, 1), (7, 1), (8, 0)):
        sub = _init_proj(tmp_path / f"p4_m5_bq_{spaces}")
        t_doc = sub / "a.md"
        c_doc = sub / "c.md"
        t_doc.write_text("# A\n", encoding="utf-8")
        c_doc.write_text(f"# C\n\n> 1.  [x][r]\n>\n> {' ' * spaces}[r]: a.md\n", encoding="utf-8")
        r_q, rc_q = rd.run_retire(sub, [t_doc], reasons=["引用内リスト空白"], date_str="2026-12-28")
        assert rc_q == expect_rc, f"quoted spaces={spaces}: {r_q}"

    # 8. M-06(YAMLスカラー内・タブ先頭見出し) + M-07(PRIMARY KEY(id)空白なし) + M3-03(Python親子シンボル独立帰属)
    root_rev = _init_proj(tmp_path / "p4_rev")
    (root_rev / "docs").mkdir()
    (root_rev / "db").mkdir()
    (root_rev / "src").mkdir()
    (root_rev / "docs" / "b.md").write_text(
        "---\ntitle: |\n  # 機能要件\n---\n\n\t# 機能要件\n\n## REQ-12\nlog\n",
        encoding="utf-8",
    )
    t_spec = root_rev / "docs" / "spec.md"
    t_spec.write_text("# Spec\n\n## DB-01\n参照: REQ-12\n\n## DB-02\n", encoding="utf-8")
    (root_rev / "db" / "schema.sql").write_text(
        "-- @seihon-file: DB-01\n"
        "CREATE TABLE t(id INT, PRIMARY KEY(id), FOREIGN KEY(id) REFERENCES other(id));\n",
        encoding="utf-8",
    )
    (root_rev / "src" / "cls.py").write_text(
        "# @seihon: DB-01\n"
        "class C:\n"
        "    # @seihon: DB-02\n"
        "    def g(self):\n"
        "        pass\n"
        "    def h(self):\n"
        "        pass\n",
        encoding="utf-8",
    )
    res_rev, rc_rev = es.run_reverse(root_rev, t_spec, "detailed-design-process")
    assert rc_rev == 0, res_rev

    # M-06: YAML ブロックスカラーとタブ字下げコードの見出しは根拠にならない
    norm_facts = [f for f in res_rev["facts"] if f["provenance"] == "normative_from_req"]
    assert norm_facts and all(f["details"]["value"] == "TBD（上位要求未確認）" for f in norm_facts)

    assert any(f["category"] == "code_excerpt" and f["details"]["language"] == "sql" for f in res_rev["facts"])

    # M3-03: 親子シンボル間で ID が相互混入しない
    by_sym = {f["source"]["symbol"]: f["linked_ids"] for f in res_rev["facts"] if f["source"]["path"] == "src/cls.py"}
    assert by_sym["C"] == ["DB-01"]
    assert by_sym["C.g"] == ["DB-02"]
    assert by_sym["C.h"] == []


def test_audit_pass5_regressions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """監査第5巡の全11件（B3-01/B5-01/B5-02/M4-01/M5-01/B-05/M-05/M-06/M3-01/M5-02/M5-03）を検証する。"""
    # 1. B3-01: 回収済み inode に対して既存 fd から os.link 直前に追記された LATEST を検知して元パスへ保持する
    root_fd = _init_proj(tmp_path / "p5_fd")
    a_fd = root_fd / "a.md"
    a_fd.write_text("# Old\n", encoding="utf-8")
    st_fd = root_fd / ".seihon" / "staging" / "st-fd"
    st_fd.mkdir(parents=True)
    cand_fd = st_fd / "a.md"
    cand_fd.write_text("# New\n", encoding="utf-8")

    real_exchange = rd._atomic_exchange_files
    real_link = os.link
    with open(a_fd, "r+b") as open_fh:
        fd_injected = {"done": False}

        def exchange_with_fd_write(path_a: Path, path_b: Path) -> bool:
            if not fd_injected["done"] and path_b == a_fd:
                fd_injected["done"] = True
                open_fh.seek(0)
                open_fh.truncate()
                open_fh.write(b"LATEST_FD\n")
                open_fh.flush()
                os.fsync(open_fh.fileno())
            return real_exchange(path_a, path_b)

        monkeypatch.setattr(rd, "_atomic_exchange_files", exchange_with_fd_write)
        res_fd, rc_fd = rd.run_retire(
            root_fd, [a_fd], reasons=["既存fd並行追記保護"], replace_with=[cand_fd], date_str="2026-12-28"
        )
        monkeypatch.setattr(rd, "_atomic_exchange_files", real_exchange)

    assert rc_fd == 1 and res_fd["status"] == "partial_failed"
    cdir_fd = root_fd / ".seihon" / "conflicts" / res_fd["tx_id"]
    cfiles_fd = list(cdir_fd.iterdir())
    assert len(cfiles_fd) == 1 and cfiles_fd[0].read_bytes() == b"LATEST_FD\n"
    assert (root_fd / ".seihon" / "tx" / res_fd["tx_id"] / "backups").is_dir()

    # 2. B5-01: 履歴確定直前に並行作成された既存履歴 OTHER を排他配置で上書きせず保護する
    root_b51 = _init_proj(tmp_path / "p5_b51")
    a_b51 = root_b51 / "a.md"
    a_b51.write_text("# A\n", encoding="utf-8")
    expected_hist = root_b51 / "old" / "2026-12-28-a.md"
    hist_injected = {"done": False}

    def link_with_hist_race(src: Any, dst: Any) -> None:
        if not hist_injected["done"] and Path(dst) == expected_hist:
            hist_injected["done"] = True
            expected_hist.parent.mkdir(parents=True, exist_ok=True)
            expected_hist.write_text("OTHER\n", encoding="utf-8")
        real_link(src, dst)

    monkeypatch.setattr(os, "link", link_with_hist_race)
    res_b51, rc_b51 = rd.run_retire(root_b51, [a_b51], reasons=["履歴排他保護"], date_str="2026-12-28")
    monkeypatch.setattr(os, "link", real_link)
    assert rc_b51 == 1 and res_b51["status"] == "aborted_before_commit"
    assert expected_hist.read_text(encoding="utf-8") == "OTHER\n"
    assert a_b51.read_text(encoding="utf-8") == "# A\n"

    # 3. B5-02: os.write が 1 バイトずつ返す部分出力でも全バイト正しく出力され破損しない
    root_b52 = _init_proj(tmp_path / "p5_b52")
    a_b52 = root_b52 / "a.md"
    a_b52.write_text("# Old52\n", encoding="utf-8")
    st_b52 = root_b52 / ".seihon" / "staging" / "st-52"
    st_b52.mkdir(parents=True)
    cand_b52 = st_b52 / "a.md"
    cand_b52.write_text("# New52 Complete\n", encoding="utf-8")
    real_os_write = os.write

    def short_os_write(fd: int, data: Any) -> int:
        mv = memoryview(data)
        return real_os_write(fd, mv[:1])

    monkeypatch.setattr(os, "write", short_os_write)
    res_b52, rc_b52 = rd.run_retire(
        root_b52, [a_b52], reasons=["部分出力耐性"], replace_with=[cand_b52], date_str="2026-12-28"
    )
    monkeypatch.setattr(os, "write", real_os_write)
    assert rc_b52 == 0 and res_b52["status"] == "committed"
    assert a_b52.read_text(encoding="utf-8") == "# New52 Complete\n"

    # 4. M5-01: 終端清掃が失敗しても cleaning_committed となり --resume で清掃完遂し後続退避が閉塞しない
    root_m51 = _init_proj(tmp_path / "p5_m51")
    a_m51 = root_m51 / "a.md"
    b_m51 = root_m51 / "b.md"
    a_m51.write_text("# A51\n", encoding="utf-8")
    b_m51.write_text("# B51\n", encoding="utf-8")
    real_rmtree = rd.shutil.rmtree
    rm_failed = {"done": False}

    def fail_once_rmtree(path: Any, *args: Any, **kwargs: Any) -> None:
        if not rm_failed["done"]:
            rm_failed["done"] = True
            raise OSError("transient cleanup error")
        real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(rd.shutil, "rmtree", fail_once_rmtree)
    r_m51, rc_m51 = rd.run_retire(root_m51, [a_m51], reasons=["清掃失敗復旧"], date_str="2026-12-28")
    monkeypatch.setattr(rd.shutil, "rmtree", real_rmtree)
    assert rc_m51 == 1 and r_m51["status"] == "cleaning_committed"
    r_m51_res, rc_m51_res = rd.run_retire_resume(root_m51, r_m51["tx_id"])
    assert rc_m51_res == 0 and r_m51_res["status"] == "committed"
    # 後続の別文書退避も正常に受理される
    r_m51_next, rc_m51_next = rd.run_retire(root_m51, [b_m51], reasons=["後続退避確認"], date_str="2026-12-28")
    assert rc_m51_next == 0 and r_m51_next["status"] == "committed"

    # 5. M4-01: allow_dangling_incoming=True の中断中に新規着信が増えたら記録漏れ防止で resume を拒否（exit 1）
    root_m41 = _init_proj(tmp_path / "p5_m41")
    a_m41 = root_m41 / "a.md"
    a_m41.write_text("# A41\n", encoding="utf-8")

    def stop_active(stage: str, idx: int, _item: dict[str, Any]) -> None:
        if stage == "before_active_update" and idx == 0:
            raise RuntimeError("stop")

    r_s41, rc_s41 = rd.run_retire(
        root_m41, [a_m41], reasons=["許可後新規着信"], allow_dangling_incoming=True, date_str="2026-12-28", fail_hook=stop_active
    )
    assert rc_s41 == 1 and r_s41["status"] == "partial_failed"
    (root_m41 / "in.md").write_text("# In\n\n[a](a.md)\n", encoding="utf-8")
    r_res41, rc_res41 = rd.run_retire_resume(root_m41, r_s41["tx_id"])
    assert rc_res41 == 1 and r_res41["status"] == "rejected_dangling_incoming"
    assert any(x["source"] == "in.md" for x in r_res41["dangling_incoming_links"])

    # 6. M3-01: 中断中に staging 兄弟ファイルが消えて祖先ディレクトリが清掃対象へ変わったら resume を拒否（exit 1）
    root_m31 = _init_proj(tmp_path / "p5_m31")
    st31 = root_m31 / ".seihon" / "staging" / "s"
    (st31 / "sub").mkdir(parents=True)
    cand_k = st31 / "sub" / "k.md"
    cand_k.write_text("# K new\n", encoding="utf-8")
    sibling_l = st31 / "l.md"
    sibling_l.write_text("# Sibling\n", encoding="utf-8")
    doc_m31 = root_m31 / "a.md"
    doc_m31.write_text("# A old\n\n[s](.seihon/staging/s/)\n", encoding="utf-8")
    r_s31, rc_s31 = rd.run_retire(
        root_m31, [doc_m31], reasons=["resume時staging再計算"], replace_with=[cand_k], date_str="2026-12-28", fail_hook=stop_active
    )
    assert rc_s31 == 1 and r_s31["status"] == "partial_failed"
    sibling_l.unlink()
    r_res31, rc_res31 = rd.run_retire_resume(root_m31, r_s31["tx_id"])
    assert rc_res31 == 1 and r_res31["status"] == "verification_failed"

    # 7. B-05(タブ付きリスト内フェンス) + M-05(引用内タブ混在リスト継続参照定義)
    root_tab = _init_proj(tmp_path / "p5_tab")
    (root_tab / "b.md").write_text("# B\n", encoding="utf-8")
    t_fence = root_tab / "tab_fence.md"
    t_fence.write_text("-\t~~~\n    [eg](b.md)\n    ~~~\n\n[real](b.md)\n", encoding="utf-8")
    r_tf, rc_tf = rd.run_retire(root_tab, [t_fence], reasons=["タブ付きリストフェンス"], date_str="2026-12-28")
    assert rc_tf == 0, r_tf
    tf_ret = (root_tab / r_tf["retired_paths"][0]).read_text(encoding="utf-8")
    assert "    [eg](b.md)\n" in tf_ret
    assert "[real](../b.md)" in tf_ret

    # M-05: `> \t    [r]: a.md` (幅6<=7) と `> \t     [r]: a.md` (幅7<=7) は着信拒否(1)、幅8はコードブロック無視(0)
    for sp_cnt, expect_rc in ((4, 1), (5, 1), (6, 0)):
        sub = _init_proj(tmp_path / f"p5_m5_tab_{sp_cnt}")
        a_t = sub / "a.md"
        c_t = sub / "c.md"
        a_t.write_text("# A\n", encoding="utf-8")
        c_t.write_text(f"# C\n\n> 1.  [x][r]\n>\n> \t{' ' * sp_cnt}[r]: a.md\n", encoding="utf-8")
        r_tm, rc_tm = rd.run_retire(sub, [a_t], reasons=["タブ混在着信"], date_str="2026-12-28")
        assert rc_tm == expect_rc, f"tab+spaces={sp_cnt}: {r_tm}"

    # 8. M-06(srs.mdのYAML内IDは根拠にしない) + M5-02(SQLテーブルPK制約→列属性反映) + M5-03(ネスト関数例外の非混入)
    root_rev = _init_proj(tmp_path / "p5_rev")
    (root_rev / "docs").mkdir()
    (root_rev / "db").mkdir()
    (root_rev / "src").mkdir()
    (root_rev / "docs" / "srs.md").write_text("---\ntitle: |\n  ## REQ-22\n---\n\n# Other\n", encoding="utf-8")
    spec5 = root_rev / "docs" / "spec.md"
    spec5.write_text("# Spec\n\n## DB-11\n参照: REQ-22\n\n## DB-12\n", encoding="utf-8")
    (root_rev / "db" / "schema.sql").write_text(
        "-- @seihon-file: DB-11\n"
        "CREATE TABLE z(\n"
        "  i INT,\n"
        "  PRIMARY KEY(i),\n"
        "  FOREIGN KEY(i) REFERENCES t(i)\n"
        ");\n"
        "CREATE TABLE comp(\n"
        "  a INT,\n"
        "  b INT,\n"
        "  CONSTRAINT pk_comp PRIMARY KEY (a, b)\n"
        ");\n",
        encoding="utf-8",
    )
    (root_rev / "src" / "nest.py").write_text(
        "# @seihon: DB-11\n"
        "def f():\n"
        "    # @seihon: DB-12\n"
        "    def g():\n"
        "        raise ValueError()\n"
        "    return 1\n",
        encoding="utf-8",
    )
    res_rev5, rc_rev5 = es.run_reverse(root_rev, spec5, "detailed-design-process")
    assert rc_rev5 == 0, res_rev5

    # M-06: srs.md の YAML 内 ## REQ-22 は上位要求根拠にならない
    norm5 = [f for f in res_rev5["facts"] if f["provenance"] == "normative_from_req"]
    assert norm5 and all(f["details"]["value"] == "TBD（上位要求未確認）" for f in norm5)

    assert any(f["category"] == "code_excerpt" and f["details"]["language"] == "sql" for f in res_rev5["facts"])

    # M5-03: ネスト関数 g の ValueError が外側関数 f へ混入しない
    py_map5 = {f["source"]["symbol"]: f for f in res_rev5["facts"] if f["source"]["path"] == "src/nest.py"}
    assert py_map5["f"]["details"]["raises"] == []
    assert py_map5["f.g"]["details"]["raises"] == ["ValueError"]


def test_audit_pass6_regressions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """監査第6巡の全12件（B3-01/B6-01/M5-01/M3-01/M3-02/M4-03/M6-01/M6-02/M6-03/B-05/M-05/M5-02）を検証する。"""
    # 1. B6-01: 既存fd追記と別編集者のSECOND保存が二重競合しても SECOND も FD も双方保全される
    root_b6 = _init_proj(tmp_path / "p6_b61")
    a6 = root_b6 / "a.md"
    a6.write_text("# Old\n", encoding="utf-8")
    st6 = root_b6 / ".seihon" / "staging" / "st6"
    st6.mkdir(parents=True)
    c6 = st6 / "a.md"
    c6.write_text("# New\n", encoding="utf-8")

    real_exchange = rd._atomic_exchange_files
    real_link = os.link
    with open(a6, "r+b") as fh:
        done_race = {"v": False}

        def exchange_double_race(path_a: Path, path_b: Path) -> bool:
            ok = real_exchange(path_a, path_b)
            if not done_race["v"] and path_b == a6:
                done_race["v"] = True
                # 既存fdへFD追記 + 別編集者が別inodeでSECONDを原子保存
                fh.seek(0, os.SEEK_END)
                fh.write(b"FD")
                fh.flush()
                os.fsync(fh.fileno())
                tmp_sec = root_b6 / ".second.tmp"
                tmp_sec.write_text("SECOND\n", encoding="utf-8")
                os.replace(tmp_sec, a6)
            return ok

        monkeypatch.setattr(rd, "_atomic_exchange_files", exchange_double_race)
        res_b6, rc_b6 = rd.run_retire(
            root_b6, [a6], reasons=["二重競合双方保全"], replace_with=[c6], date_str="2026-12-28"
        )
        monkeypatch.setattr(rd, "_atomic_exchange_files", real_exchange)

    assert rc_b6 == 1 and res_b6["status"] == "partial_failed"
    assert a6.read_text(encoding="utf-8") == "SECOND\n"
    conflicts_dir = root_b6 / ".seihon" / "conflicts" / res_b6["tx_id"]
    conflict_files = list(conflicts_dir.iterdir())
    assert len(conflict_files) == 1 and conflict_files[0].read_bytes() == b"# Old\nFD"

    # 2. B3-01: 置換完了後・最終清掃前に既存fdから追記された場合、回収inodeを削除せず conflicts/ へ保全して清掃を止める
    root_fd2 = _init_proj(tmp_path / "p6_fd2")
    a_fd2 = root_fd2 / "a.md"
    a_fd2.write_text("# Old\n", encoding="utf-8")
    st_fd2 = root_fd2 / ".seihon" / "staging" / "stfd2"
    st_fd2.mkdir(parents=True)
    c_fd2 = st_fd2 / "a.md"
    c_fd2.write_text("# Updated\n", encoding="utf-8")
    real_cleanup = rd._cleanup_tx_artifacts
    with open(a_fd2, "r+b") as fh2:
        fd2_done = {"v": False}

        def cleanup_with_late_fd_write(r: Path, td: Path, tdata: dict[str, Any]) -> None:
            if not fd2_done["v"]:
                fd2_done["v"] = True
                fh2.seek(0, os.SEEK_END)
                fh2.write(b"LATE_FD")
                fh2.flush()
                os.fsync(fh2.fileno())
            real_cleanup(r, td, tdata)

        monkeypatch.setattr(rd, "_cleanup_tx_artifacts", cleanup_with_late_fd_write)
        res_fd2, rc_fd2 = rd.run_retire(
            root_fd2, [a_fd2], reasons=["清掃直前fd追記保全"], replace_with=[c_fd2], date_str="2026-12-28"
        )
        monkeypatch.setattr(rd, "_cleanup_tx_artifacts", real_cleanup)

    assert rc_fd2 == 1 and res_fd2["status"] == "cleaning_committed"
    cdir2 = root_fd2 / ".seihon" / "conflicts" / res_fd2["tx_id"]
    cfiles2 = list(cdir2.iterdir())
    assert len(cfiles2) == 1 and cfiles2[0].read_bytes() == b"# Old\nLATE_FD"

    # 3. M5-01: staging 候補ファイルの回収（replace）失敗を黙殺せず cleaning_committed で停止し、再resumeで完了する
    root_ul = _init_proj(tmp_path / "p6_m51")
    a_ul = root_ul / "a.md"
    a_ul.write_text("# OldUL\n", encoding="utf-8")
    st_ul = root_ul / ".seihon" / "staging" / "stul"
    st_ul.mkdir(parents=True)
    c_ul = st_ul / "a.md"
    c_ul.write_text("# NewUL\n", encoding="utf-8")
    real_replace_ul = os.replace
    ul_fail = {"done": False}

    def fail_cand_replace(src: Any, dst: Any, *args: Any, **kwargs: Any) -> None:
        if not ul_fail["done"] and Path(src).resolve() == c_ul.resolve():
            ul_fail["done"] = True
            raise OSError("EACCES on candidate replace")
        real_replace_ul(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "replace", fail_cand_replace)
    r_ul, rc_ul = rd.run_retire(
        root_ul, [a_ul], reasons=["候補replace失敗検知"], replace_with=[c_ul], date_str="2026-12-28"
    )
    monkeypatch.setattr(os, "replace", real_replace_ul)
    assert rc_ul == 1 and r_ul["status"] == "cleaning_committed"
    assert c_ul.exists()
    r_ul2, rc_ul2 = rd.run_retire_resume(root_ul, r_ul["tx_id"])
    assert rc_ul2 == 0 and r_ul2["status"] == "committed"
    assert not c_ul.exists()

    # 4. M3-01 + M3-02 + M4-03 (cleaning_committed 再開経路)
    root_cc = _init_proj(tmp_path / "p6_cc")
    (root_cc / "b.md").write_text("# B\n", encoding="utf-8")
    st_cc = root_cc / ".seihon" / "staging" / "alpha"
    st_cc.mkdir(parents=True)
    keep_cc = st_cc / "keep"
    keep_cc.write_text("KEEP", encoding="utf-8")
    c_cc = st_cc / "a.md"
    c_cc.write_text("# NewA\n\n[b](b.md)\n", encoding="utf-8")
    a_cc = root_cc / "a.md"
    a_cc.write_text("# OldA\n\n[S](.seihon/staging/alpha/)\n", encoding="utf-8")
    real_rmtree = rd.shutil.rmtree
    rm_cc = {"done": False}

    def fail_cc_rmtree(path: Any, *args: Any, **kwargs: Any) -> None:
        if not rm_cc["done"]:
            rm_cc["done"] = True
            raise OSError("cleanup stop")
        real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(rd.shutil, "rmtree", fail_cc_rmtree)
    r_cc, rc_cc = rd.run_retire(
        root_cc, [a_cc], reasons=["cleaning再開検証"], replace_with=[c_cc], date_str="2026-12-28"
    )
    monkeypatch.setattr(rd.shutil, "rmtree", real_rmtree)
    assert rc_cc == 1 and r_cc["status"] == "cleaning_committed"
    # M3-01: keep を消すと alpha/ が清掃削除対象へ変わるため cleaning_committed からの resume も拒否する
    keep_cc.unlink()
    r_cc_m31, rc_cc_m31 = rd.run_retire_resume(root_cc, r_cc["tx_id"])
    assert rc_cc_m31 == 1 and r_cc_m31["status"] == "verification_failed"
    assert st_cc.is_dir()
    keep_cc.write_text("KEEP", encoding="utf-8")
    # M3-02: 置換済み候補の参照先 b.md を消すと cleaning_committed からの resume も拒否する
    (root_cc / "b.md").unlink()
    r_cc_m32, rc_cc_m32 = rd.run_retire_resume(root_cc, r_cc["tx_id"])
    assert rc_cc_m32 == 1 and r_cc_m32["status"] == "verification_failed"
    (root_cc / "b.md").write_text("# B\n", encoding="utf-8")
    # M4-03: cleaning_committed からの最終 committed 記録失敗時は応答も cleaning_committed でディスクと一致する
    real_write_json = rd.atomic_write_json

    def fail_final_commit(path: Path, data: Any, r: Path) -> None:
        if path.name == "tx.json" and isinstance(data, dict) and data.get("status") == "committed":
            raise OSError("final commit write failed")
        real_write_json(path, data, r)

    monkeypatch.setattr(rd, "atomic_write_json", fail_final_commit)
    r_cc_m43, rc_cc_m43 = rd.run_retire_resume(root_cc, r_cc["tx_id"])
    monkeypatch.setattr(rd, "atomic_write_json", real_write_json)
    assert rc_cc_m43 == 1 and r_cc_m43["status"] == "cleaning_committed"
    assert json.loads((root_cc / ".seihon" / "tx" / r_cc["tx_id"] / "tx.json").read_text(encoding="utf-8"))["status"] == "cleaning_committed"
    r_cc_ok, rc_cc_ok = rd.run_retire_resume(root_cc, r_cc["tx_id"])
    assert rc_cc_ok == 0 and r_cc_ok["status"] == "committed"

    # 5. M6-01: 履歴 os.link 成功直後の一時ファイル unlink 失敗でも partial_failed となり tx 記録を消さない
    root_m61 = _init_proj(tmp_path / "p6_m61")
    a61 = root_m61 / "a.md"
    a61.write_text("# A61\n", encoding="utf-8")
    real_unlink = os.unlink
    ul61 = {"done": False}

    def fail_tmp_hist_unlink(path: Any, *args: Any, **kwargs: Any) -> None:
        p = Path(path)
        if not ul61["done"] and p.parent.name == "old" and p.name.startswith(".2026-12-28-a.md."):
            ul61["done"] = True
            raise OSError("tmp unlink failed after link")
        real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", fail_tmp_hist_unlink)
    r_m61, rc_m61 = rd.run_retire(root_m61, [a61], reasons=["履歴一時削除失敗"], date_str="2026-12-28")
    monkeypatch.setattr(os, "unlink", real_unlink)
    assert rc_m61 == 1 and r_m61["status"] == "partial_failed" and r_m61["tx_id"] is not None
    assert (root_m61 / ".seihon" / "tx" / r_m61["tx_id"] / "tx.json").exists()

    # 6. M6-02: 現行候補配置の os.link が OSError で失敗しても元現行パスを復元し親に .cascap を残さない
    root_m62 = _init_proj(tmp_path / "p6_m62")
    a62 = root_m62 / "a.md"
    a62.write_text("# A62 Old\n", encoding="utf-8")
    st62 = root_m62 / ".seihon" / "staging" / "st62"
    st62.mkdir(parents=True)
    c62 = st62 / "a.md"
    c62.write_text("# A62 New\n", encoding="utf-8")
    ex62 = {"done": False}

    def fail_active_exchange(path_a: Path, path_b: Path) -> bool:
        if not ex62["done"] and path_b == a62 and str(path_a).endswith(".casnew"):
            ex62["done"] = True
            raise OSError("EIO on active exchange")
        return real_exchange(path_a, path_b)

    monkeypatch.setattr(rd, "_atomic_exchange_files", fail_active_exchange)
    r_m62, rc_m62 = rd.run_retire(
        root_m62, [a62], reasons=["配置IO失敗復元"], replace_with=[c62], date_str="2026-12-28"
    )
    monkeypatch.setattr(rd, "_atomic_exchange_files", real_exchange)
    assert rc_m62 == 1 and r_m62["status"] == "partial_failed"
    assert a62.exists() and a62.read_text(encoding="utf-8") == "# A62 Old\n"
    assert not any(p.name.endswith(".cascap") for p in root_m62.iterdir())
    # resume も abort も正常に完遂できる
    r_m62_ab, rc_m62_ab = rd.run_retire_abort(root_m62, r_m62["tx_id"])
    assert rc_m62_ab == 0 and r_m62_ab["status"] == "aborted"

    # 7. M6-03: バッチ abort で先行復元済み原本が再編集されたら一括照合で停止しバックアップ保持
    root_m63 = _init_proj(tmp_path / "p6_m63")
    a63 = root_m63 / "a.md"
    b63 = root_m63 / "b.md"
    a63.write_text("# A63\n", encoding="utf-8")
    b63.write_text("# B63\n", encoding="utf-8")
    st63 = root_m63 / ".seihon" / "staging" / "st63"
    st63.mkdir(parents=True)
    c63a = st63 / "a.md"
    c63b = st63 / "b.md"
    c63a.write_text("# A63 new\n", encoding="utf-8")
    c63b.write_text("# B63 new\n", encoding="utf-8")

    def stop_second(stage: str, idx: int, _item: dict[str, Any]) -> None:
        if stage == "before_active_update" and idx == 1:
            raise RuntimeError("stop")

    r_s63, rc_s63 = rd.run_retire(
        root_m63, [a63, b63], reasons=["abort最終照合"], replace_with=[c63a, c63b], date_str="2026-12-28", fail_hook=stop_second
    )
    assert rc_s63 == 1 and r_s63["status"] == "partial_failed"

    def edit_first_during_second_abort(stage: str, idx: int, _item: dict[str, Any]) -> None:
        if stage == "before_abort_restore" and idx == 1:
            a63.write_text("EDIT\n", encoding="utf-8")

    with pytest.raises(SeihonPathError):
        rd.run_retire_abort(root_m63, r_s63["tx_id"], fail_hook=edit_first_during_second_abort)
    assert a63.read_text(encoding="utf-8") == "EDIT\n"
    assert (root_m63 / ".seihon" / "tx" / r_s63["tx_id"] / "backups").is_dir()

    # 8. B-05(段落継続中の 2.\t~~~) + M-05(二重リスト・リスト内引用の参照定義)
    for label, content in (
        ("para_num2", "text\n2.\t~~~\n\t[x](a.md)\n\t~~~\n"),
        ("nested_list", "-\t- [x][r]\n\n\t\t[r]: a.md\n"),
        ("list_bq", "-\t> [x][r]\n\t>\n\t> [r]: a.md\n"),
    ):
        sub = _init_proj(tmp_path / f"p6_md_{label}")
        t_a = sub / "a.md"
        t_c = sub / "c.md"
        t_a.write_text("# A\n", encoding="utf-8")
        t_c.write_text(content, encoding="utf-8")
        r_md, rc_md = rd.run_retire(sub, [t_a], reasons=[label], date_str="2026-12-28")
        assert rc_md == 1 and r_md["status"] == "rejected_dangling_incoming", f"{label}: {r_md}"

def test_audit_pass7_regressions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """監査第7巡の全12件（B3-01/B6-01/B2-01再退行/B7-01/M5-01/M3-01/M6-02/M7-01/N7-01/B-05/M-05/M5-02）を検証する。"""
    # 1. B3-01: 1件目の回収inodeへの追記が別項目原本のSHAと一致しても項目別照合で検知・保全する
    root_b3 = _init_proj(tmp_path / "p7_b31")
    x_doc = root_b3 / "x.md"
    y_doc = root_b3 / "y.md"
    x_doc.write_bytes(b"OLD")
    y_doc.write_bytes(b"OLD2")
    st_b3 = root_b3 / ".seihon" / "staging" / "stb3"
    st_b3.mkdir(parents=True)
    cx = st_b3 / "x.md"
    cy = st_b3 / "y.md"
    cx.write_text("# NX\n", encoding="utf-8")
    cy.write_text("# NY\n", encoding="utf-8")

    with open(x_doc, "r+b") as xfh:
        def append_2_on_second(stage: str, idx: int, _item: dict[str, Any]) -> None:
            if stage == "before_active_update" and idx == 1:
                xfh.seek(0, os.SEEK_END)
                xfh.write(b"2")
                xfh.flush()
                os.fsync(xfh.fileno())

        r_b3, rc_b3 = rd.run_retire(
            root_b3, [x_doc, y_doc], reasons=["項目別SHA照合"], replace_with=[cx, cy], date_str="2026-12-28", fail_hook=append_2_on_second
        )
    assert rc_b3 == 1 and r_b3["status"] == "cleaning_committed"
    cfiles_b3 = list((root_b3 / ".seihon" / "conflicts" / r_b3["tx_id"]).iterdir())
    assert len(cfiles_b3) == 1 and cfiles_b3[0].read_bytes() == b"OLD2"

    # 2. B6-01: 候補公開後に同一inodeへSECOND追記＋既存fdへFD追記しても現行SECONDも回収FDも双方消失しない
    root_b6 = _init_proj(tmp_path / "p7_b61")
    a6 = root_b6 / "a.md"
    a6.write_bytes(b"OLD")
    st6 = root_b6 / ".seihon" / "staging" / "stb6"
    st6.mkdir(parents=True)
    c6 = st6 / "a.md"
    c6.write_text("# NEW\n", encoding="utf-8")
    real_exchange = rd._atomic_exchange_files
    real_link = os.link
    with open(a6, "r+b") as fh6:
        done6 = {"v": False}

        def exchange_same_inode_second(path_a: Path, path_b: Path) -> bool:
            ok = real_exchange(path_a, path_b)
            if not done6["v"] and path_b == a6:
                done6["v"] = True
                fh6.seek(0, os.SEEK_END)
                fh6.write(b"FD")
                fh6.flush()
                os.fsync(fh6.fileno())
                # 公開済み同一inodeへ直接 SECOND を出力する
                with open(a6, "r+b") as wfh:
                    wfh.seek(0)
                    wfh.truncate()
                    wfh.write(b"SECOND")
                    wfh.flush()
            return ok

        monkeypatch.setattr(rd, "_atomic_exchange_files", exchange_same_inode_second)
        r_b6, rc_b6 = rd.run_retire(root_b6, [a6], reasons=["同一inode競合保全"], replace_with=[c6], date_str="2026-12-28")
        monkeypatch.setattr(rd, "_atomic_exchange_files", real_exchange)
    assert rc_b6 == 1 and r_b6["status"] == "partial_failed"
    assert a6.read_bytes() == b"SECOND"
    cfiles6 = list((root_b6 / ".seihon" / "conflicts" / r_b6["tx_id"]).iterdir())
    assert len(cfiles6) == 1 and cfiles6[0].read_bytes() == b"OLDFD"

    # 3. B2-01再退行(外部清掃完了までmanifest.json保持) + B7-01(候補清掃直前のNEW EDIT保護) + M5-01(rmdir失敗後の空ディレクトリ再試行)
    root_cl = _init_proj(tmp_path / "p7_clean")
    a_cl = root_cl / "a.md"
    a_cl.write_text("# A\n", encoding="utf-8")
    st_cl = root_cl / ".seihon" / "staging" / "stcl"
    st_cl.mkdir(parents=True)
    c_cl = st_cl / "a.md"
    c_cl.write_text("# SameNew\n", encoding="utf-8")
    other_cl_dir = root_cl / ".seihon" / "staging" / "otherjob"
    other_cl_dir.mkdir(parents=True)
    other_cl_cand = other_cl_dir / "a.md"
    other_cl_cand.write_text("# SameNew\n", encoding="utf-8")

    # M5-01 + B2-01: rmdir 失敗時に manifest.json が残存し、改ざんすれば exit 2、正常再試行で空 staging が完全に消える
    real_rmdir = os.rmdir
    rmdir_fail = {"v": False}

    def fail_once_rmdir(p: Any) -> None:
        if not rmdir_fail["v"] and Path(p).resolve() == st_cl.resolve():
            rmdir_fail["v"] = True
            raise OSError("transient rmdir error")
        real_rmdir(p)

    monkeypatch.setattr(os, "rmdir", fail_once_rmdir)
    r_cl, rc_cl = rd.run_retire(root_cl, [a_cl], reasons=["rmdir再試行"], replace_with=[c_cl], date_str="2026-12-28")
    monkeypatch.setattr(os, "rmdir", real_rmdir)
    assert rc_cl == 1 and r_cl["status"] == "cleaning_committed"
    tx_cl_dir = root_cl / ".seihon" / "tx" / r_cl["tx_id"]
    assert (tx_cl_dir / "manifest.json").exists()
    assert st_cl.exists()
    # tx.json の候補先を別案件へ改ざんしても manifest.json 照合で exit 2 拒否し別案件候補は無傷
    tx_cl_file = tx_cl_dir / "tx.json"
    orig_cl_tx = tx_cl_file.read_text(encoding="utf-8")
    tamp_cl = json.loads(orig_cl_tx)
    tamp_cl["items"][0]["replace_source_rel"] = ".seihon/staging/otherjob/a.md"
    tx_cl_file.write_text(json.dumps(tamp_cl, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(SeihonJsonError):
        rd.run_retire_resume(root_cl, r_cl["tx_id"])
    assert other_cl_cand.exists()
    # 戻して正常再試行すると空ディレクトリ st_cl が確実に削除され committed になる
    tx_cl_file.write_text(orig_cl_tx, encoding="utf-8")
    r_cl2, rc_cl2 = rd.run_retire_resume(root_cl, r_cl["tx_id"])
    assert rc_cl2 == 0 and r_cl2["status"] == "committed"
    assert not st_cl.exists()

    # B7-01: 候補清掃の os.replace 直前に別編集者が NEW EDIT を保存したら削除せず保持する
    root_b7 = _init_proj(tmp_path / "p7_b71")
    a7 = root_b7 / "a.md"
    a7.write_text("# Old7\n", encoding="utf-8")
    st7 = root_b7 / ".seihon" / "staging" / "st7"
    st7.mkdir(parents=True)
    c7 = st7 / "a.md"
    c7.write_text("# New7\n", encoding="utf-8")
    real_replace = os.replace
    b7_done = {"v": False}

    def replace_cand_with_new_edit(src: Any, dst: Any) -> None:
        if not b7_done["v"] and Path(src).resolve() == c7.resolve():
            b7_done["v"] = True
            tmp_e = st7 / ".edit.tmp"
            tmp_e.write_text("NEW EDIT\n", encoding="utf-8")
            real_replace(tmp_e, c7)
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", replace_cand_with_new_edit)
    r_b7, rc_b7 = rd.run_retire(root_b7, [a7], reasons=["候補清掃競合保護"], replace_with=[c7], date_str="2026-12-28")
    monkeypatch.setattr(os, "replace", real_replace)
    assert rc_b7 == 0 and r_b7["status"] == "committed"
    assert c7.exists() and c7.read_text(encoding="utf-8") == "NEW EDIT\n"

    # 4. M3-01(abort時の復元原本参照先staging保護) + M6-02(連続os.link失敗の正確報告＆resume復旧) + N7-01(残存一時履歴の清掃)
    root_ab = _init_proj(tmp_path / "p7_m31_abort")
    st_ab = root_ab / ".seihon" / "staging" / "run"
    st_ab.mkdir(parents=True)
    keep_ab = st_ab / "keep"
    keep_ab.write_text("K", encoding="utf-8")
    c_ab = st_ab / "a.md"
    c_ab.write_text("# NewAB\n", encoding="utf-8")
    a_ab = root_ab / "a.md"
    a_ab.write_text("# OldAB\n\n[s](.seihon/staging/run/)\n", encoding="utf-8")

    def stop_active(stage: str, idx: int, _item: dict[str, Any]) -> None:
        if stage == "before_active_update" and idx == 0:
            raise RuntimeError("stop")

    r_ab1, rc_ab1 = rd.run_retire(
        root_ab, [a_ab], reasons=["abort参照先保護"], replace_with=[c_ab], date_str="2026-12-28", fail_hook=stop_active
    )
    assert rc_ab1 == 1
    keep_ab.unlink()
    r_ab2, rc_ab2 = rd.run_retire_abort(root_ab, r_ab1["tx_id"])
    assert rc_ab2 == 0 and r_ab2["status"] == "aborted"
    assert st_ab.is_dir()

    # M6-02 / B-01: 現行交換の I/O 失敗でも現行パスは消失せず原本が保持され、後続 resume で完遂できる
    root_m62 = _init_proj(tmp_path / "p7_m62")
    a62 = root_m62 / "a.md"
    a62.write_text("# Old62\n", encoding="utf-8")
    st62 = root_m62 / ".seihon" / "staging" / "st62"
    st62.mkdir(parents=True)
    c62 = st62 / "a.md"
    c62.write_text("# New62\n", encoding="utf-8")

    def fail_a62_exchange(path_a: Path, path_b: Path) -> bool:
        if path_b == a62:
            raise OSError("EIO exchange failure")
        return real_exchange(path_a, path_b)

    monkeypatch.setattr(rd, "_atomic_exchange_files", fail_a62_exchange)
    r_62, rc_62 = rd.run_retire(root_m62, [a62], reasons=["交換IO失敗"], replace_with=[c62], date_str="2026-12-28")
    monkeypatch.setattr(rd, "_atomic_exchange_files", real_exchange)
    assert rc_62 == 1 and r_62["status"] == "partial_failed"
    assert a62.exists() and a62.read_text(encoding="utf-8") == "# Old62\n"
    # resume で完遂できる
    r_62_res, rc_62_res = rd.run_retire_resume(root_m62, r_62["tx_id"])
    assert rc_62_res == 0 and r_62_res["status"] == "committed"
    assert a62.read_text(encoding="utf-8") == "# New62\n"

    # N7-01: 履歴公開直後の一時ファイル unlink 失敗で残った隠し一時履歴が resume 完了時に清掃される
    root_n7 = _init_proj(tmp_path / "p7_n71")
    x7 = root_n7 / "x.md"
    x7.write_text("# X7\n", encoding="utf-8")
    real_unlink = os.unlink
    n7_fail = {"v": False}

    def fail_tmp_unlink_once(p: Any) -> None:
        pp = Path(p)
        if not n7_fail["v"] and pp.parent.name == "old" and pp.name.startswith(".2026-12-28-x.md."):
            n7_fail["v"] = True
            raise OSError("tmp unlink fail")
        real_unlink(p)

    monkeypatch.setattr(os, "unlink", fail_tmp_unlink_once)
    r_n7, rc_n7 = rd.run_retire(root_n7, [x7], reasons=["一時履歴清掃"], date_str="2026-12-28")
    monkeypatch.setattr(os, "unlink", real_unlink)
    assert rc_n7 == 1 and r_n7["status"] == "partial_failed"
    r_n7_2, rc_n7_2 = rd.run_retire_resume(root_n7, r_n7["tx_id"])
    assert rc_n7_2 == 0 and r_n7_2["status"] == "committed"
    assert sorted(p.name for p in (root_n7 / "old").iterdir()) == ["2026-12-28-x.md"]

    # 5. M7-01: 中断中に通常の履歴リンク先 y.md が削除されたら単独退避の resume でも verification_failed (exit 1)
    root_m7 = _init_proj(tmp_path / "p7_m71")
    y7 = root_m7 / "y.md"
    y7.write_text("# Y\n", encoding="utf-8")
    doc7 = root_m7 / "doc.md"
    doc7.write_text("# Doc\n\n[Y](y.md)\n", encoding="utf-8")
    r_m7_1, rc_m7_1 = rd.run_retire(root_m7, [doc7], reasons=["履歴リンク再検証"], date_str="2026-12-28", fail_hook=stop_active)
    assert rc_m7_1 == 1 and r_m7_1["status"] == "partial_failed"
    y7.unlink()
    r_m7_2, rc_m7_2 = rd.run_retire_resume(root_m7, r_m7_1["tx_id"])
    assert rc_m7_2 == 1 and r_m7_2["status"] == "verification_failed"
    assert doc7.exists()

    # 6. B-05(Setext見出し直後フェンス・複数行インラインコード) + M-05(エスケープ/複数行参照ラベル・段落途中非参照定義)
    root_md = _init_proj(tmp_path / "p7_md")
    (root_md / "y.md").write_text("# Y\n", encoding="utf-8")
    s_doc = root_md / "setext.md"
    s_doc.write_text(
        "Title\n===\n2. ~~~\n   [y](y.md)\n   ~~~\n\n"
        "Here `code\n[r]: y.md\nend`\n\n"
        "Paragraph line\n[notref]: y.md\n\n"
        "[real](y.md)\n",
        encoding="utf-8",
    )
    r_s, rc_s = rd.run_retire(root_md, [s_doc], reasons=["Setextと複数行コード"], date_str="2026-12-28")
    assert rc_s == 0, r_s
    s_ret = (root_md / r_s["retired_paths"][0]).read_text(encoding="utf-8")
    assert "   [y](y.md)\n" in s_ret
    assert "Here `code\n[r]: y.md\nend`" in s_ret
    assert "Paragraph line\n[notref]: y.md\n" in s_ret
    assert "[real](../y.md)" in s_ret

    # M-05: エスケープ付き `[a\]b]: x.md` と複数行 `[one\ntwo]: x.md` を着信リンクとして検出する
    for name, txt in (
        ("esc_label", "[x][a\\]b]\n\n[a\\]b]: x.md\n"),
        ("ml_label", "[x][one two]\n\n[one\ntwo]: x.md\n"),
    ):
        sub = _init_proj(tmp_path / f"p7_m5_{name}")
        tx = sub / "x.md"
        tc = sub / "c.md"
        tx.write_text("# X\n", encoding="utf-8")
        tc.write_text(txt, encoding="utf-8")
        r_m, rc_m = rd.run_retire(sub, [tx], reasons=[name], date_str="2026-12-28")
        assert rc_m == 1 and r_m["status"] == "rejected_dangling_incoming", f"{name}: {r_m}"

    # 8. B7-01 追補: staging CAS 回収後の cand-*.cap unlink 失敗時に偽競合せず resume で完走する
    root_cap_ul = _init_proj(tmp_path / "p7_cap_ul")
    a_cu = root_cap_ul / "a.md"
    a_cu.write_text("# OldCU\n", encoding="utf-8")
    st_cu = root_cap_ul / ".seihon" / "staging" / "stcu"
    st_cu.mkdir(parents=True)
    c_cu = st_cu / "a.md"
    c_cu.write_text("# NewCU\n", encoding="utf-8")
    real_ul_cu = os.unlink
    cu_flag = {"done": False}

    def fail_cand_cap_unlink(path: Any, *args: Any, **kwargs: Any) -> None:
        p_obj = Path(path)
        if not cu_flag["done"] and p_obj.name.startswith("cand-") and p_obj.name.endswith(".cap"):
            cu_flag["done"] = True
            raise OSError("EACCES on cand cap unlink")
        real_ul_cu(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", fail_cand_cap_unlink)
    r_cu, rc_cu = rd.run_retire(root_cap_ul, [a_cu], reasons=["cand cap unlink失敗"], replace_with=[c_cu], date_str="2026-12-28")
    monkeypatch.setattr(os, "unlink", real_ul_cu)
    assert rc_cu == 1 and r_cu["status"] == "cleaning_committed"
    r_cu2, rc_cu2 = rd.run_retire_resume(root_cap_ul, r_cu["tx_id"])
    assert rc_cu2 == 0 and r_cu2["status"] == "committed"
    assert not st_cu.exists()
    assert not (root_cap_ul / ".seihon" / "conflicts").exists()


def test_audit_pass8_regressions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """監査第8巡の全8件（B8-01/M8-01/B3-01/B7-01/M7-01/N7-01/M-05/M5-02）を検証する。"""
    # 1. B8-01 (BLOCKER): tx.json への pending_hist_tmp / hist_tmp_rel 改ざんを exit 2 で拒否し正式履歴・原本・バックアップを保持
    root_b8 = _init_proj(tmp_path / "p8_b801")
    p8 = root_b8 / "p.md"
    p8.write_text("# P8\n", encoding="utf-8")

    def fail_b8(stage: str, idx: int, item: dict[str, Any]) -> None:
        if stage == "before_active_update":
            raise RuntimeError("stop after history commit")

    r_b8, rc_b8 = rd.run_retire(root_b8, [p8], reasons=["B8検証"], date_str="2026-12-28", fail_hook=fail_b8)
    assert rc_b8 == 1 and r_b8["status"] == "partial_failed"
    tx_id_b8 = r_b8["tx_id"]
    tx_file_b8 = root_b8 / ".seihon" / "tx" / tx_id_b8 / "tx.json"
    orig_tx_b8 = tx_file_b8.read_text(encoding="utf-8")

    # 1a: pending_hist_tmp = retired_rel を注入しても CLI exit 2 で拒否され正式履歴は無傷
    tampered1 = json.loads(orig_tx_b8)
    tampered1["items"][0]["pending_hist_tmp"] = tampered1["items"][0]["retired_rel"]
    tx_file_b8.write_text(json.dumps(tampered1, ensure_ascii=False, indent=2), encoding="utf-8")
    rc_b8a, _, err_b8a = _run_cli(["retire", "--resume", tx_id_b8, "--root", str(root_b8), "--json"])
    assert rc_b8a == 2, err_b8a
    retired_b8 = root_b8 / tampered1["items"][0]["retired_rel"]
    assert retired_b8.is_file() and p8.is_file() and (root_b8 / ".seihon" / "tx" / tx_id_b8 / "backups").is_dir()

    # 1b: hist_tmp_rel を retired_rel へ改ざんしても CLI exit 2 で拒否
    tampered2 = json.loads(orig_tx_b8)
    tampered2["items"][0]["hist_tmp_rel"] = tampered2["items"][0]["retired_rel"]
    tx_file_b8.write_text(json.dumps(tampered2, ensure_ascii=False, indent=2), encoding="utf-8")
    rc_b8b, _, err_b8b = _run_cli(["retire", "--resume", tx_id_b8, "--root", str(root_b8), "--json"])
    assert rc_b8b == 2, err_b8b
    assert retired_b8.is_file() and p8.is_file()

    # 元 tx.json に戻せば正常再開で完走し正式履歴が残る
    tx_file_b8.write_text(orig_tx_b8, encoding="utf-8")
    r_b8_ok, rc_b8_ok = rd.run_retire_resume(root_b8, tx_id_b8)
    assert rc_b8_ok == 0 and r_b8_ok["status"] == "committed" and retired_b8.is_file()

    # 2. N7-01: 履歴公開直後・一時履歴unlink前の子プロセス強制終了 (os._exit) から初回 resume で隠し履歴ゼロで完走
    root_n7 = _init_proj(tmp_path / "p8_n701")
    a_n7 = root_n7 / "a.md"
    a_n7.write_text("# N7\n", encoding="utf-8")
    crash_script = (
        "import os, sys\n"
        "from pathlib import Path\n"
        f"sys.path.insert(0, {str(Path(rd.__file__).resolve().parent)!r})\n"
        "import retire_doc as rd\n"
        "real_link = os.link\n"
        "def crash_after_hist_link(src, dst):\n"
        "    real_link(src, dst)\n"
        "    if Path(dst).parent.name == 'old' and Path(dst).name == '2026-12-28-a.md':\n"
        "        os._exit(77)\n"
        "os.link = crash_after_hist_link\n"
        f"rd.run_retire(Path({str(root_n7)!r}), [Path({str(a_n7)!r})], reasons=['crash'], date_str='2026-12-28')\n"
    )
    cp = subprocess.run([sys.executable, "-c", crash_script], check=False)
    assert cp.returncode == 77
    tx_dirs_n7 = list((root_n7 / ".seihon" / "tx").iterdir())
    assert len(tx_dirs_n7) == 1
    tx_id_n7 = tx_dirs_n7[0].name
    old_before_n7 = sorted(p.name for p in (root_n7 / "old").iterdir())
    assert len(old_before_n7) == 2
    r_n7, rc_n7 = rd.run_retire_resume(root_n7, tx_id_n7)
    assert rc_n7 == 0 and r_n7["status"] == "committed"
    old_after_n7 = sorted(p.name for p in (root_n7 / "old").iterdir())
    assert old_after_n7 == ["2026-12-28-a.md"]

    # 3. M7-01: preexisting_broken_links の改ざんは manifest.json 照合で exit 2 拒否
    root_m7 = _init_proj(tmp_path / "p8_m701")
    q7 = root_m7 / "q.md"
    q7.write_text("# Q\n", encoding="utf-8")
    p7 = root_m7 / "p.md"
    p7.write_text("# P\n\n[q](q.md)\n", encoding="utf-8")
    r_m7, rc_m7 = rd.run_retire(root_m7, [p7], reasons=["M7検証"], date_str="2026-12-28", fail_hook=fail_b8)
    assert rc_m7 == 1 and r_m7["status"] == "partial_failed"
    tx_id_m7 = r_m7["tx_id"]
    q7.unlink()
    tx_file_m7 = root_m7 / ".seihon" / "tx" / tx_id_m7 / "tx.json"
    m7_obj = json.loads(tx_file_m7.read_text(encoding="utf-8"))
    m7_obj["items"][0]["preexisting_broken_links"] = [{"after": "../q.md"}]
    tx_file_m7.write_text(json.dumps(m7_obj, ensure_ascii=False, indent=2), encoding="utf-8")
    rc_m7_cli, _, err_m7_cli = _run_cli(["retire", "--resume", tx_id_m7, "--root", str(root_m7), "--json"])
    assert rc_m7_cli == 2, err_m7_cli
    assert p7.is_file()

    # 4. B3-01: 既存開fdが清掃途中に SAVED を追記しても F_SETLEASE(F_RDLCK) で書込可能fdを検知し conflicts/ へ保全する
    root_b3 = _init_proj(tmp_path / "p8_b301")
    a3 = root_b3 / "a.md"
    a3.write_text("AAA", encoding="utf-8")
    st3 = root_b3 / ".seihon" / "staging" / "st3"
    st3.mkdir(parents=True)
    c3 = st3 / "a.md"
    c3.write_text("NEW", encoding="utf-8")
    with open(a3, "r+b") as fh3:
        r_b3, rc_b3 = rd.run_retire(root_b3, [a3], reasons=["B3開fd保全"], replace_with=[c3], date_str="2026-12-28")
        fh3.seek(0, os.SEEK_END)
        fh3.write(b"SAVED")
        fh3.flush()
        os.fsync(fh3.fileno())
        nlink_b3 = os.fstat(fh3.fileno()).st_nlink
    assert rc_b3 == 1 and r_b3["status"] == "cleaning_committed"
    assert nlink_b3 == 1
    cfiles3 = list((root_b3 / ".seihon" / "conflicts" / r_b3["tx_id"]).iterdir())
    assert len(cfiles3) == 1 and cfiles3[0].read_bytes() == b"AAASAVED"

    # 5. B7-01: staging 候補に既存開fdが残存している場合、F_SETLEASE(F_RDLCK) により削除せず元候補パスへ戻し SAVED を保全する
    root_b7 = _init_proj(tmp_path / "p8_b701")
    a7 = root_b7 / "a.md"
    a7.write_text("AAA", encoding="utf-8")
    st7 = root_b7 / ".seihon" / "staging" / "st7"
    st7.mkdir(parents=True)
    c7 = st7 / "a.md"
    c7.write_text("NEW", encoding="utf-8")
    with open(c7, "r+b") as fh7:
        r_b7, rc_b7 = rd.run_retire(root_b7, [a7], reasons=["B7開fd保全"], replace_with=[c7], date_str="2026-12-28")
        fh7.seek(0, os.SEEK_END)
        fh7.write(b"SAVED")
        fh7.flush()
        os.fsync(fh7.fileno())
        nlink_b7 = os.fstat(fh7.fileno()).st_nlink
    assert rc_b7 == 0 and r_b7["status"] == "committed"
    assert nlink_b7 == 1 and c7.is_file() and c7.read_bytes() == b"NEWSAVED"
    assert a7.read_bytes() == b"NEW"

    # 6. M-05: 複数行タイトル直後の参照定義をすべて抽出する
    for idx_case, (cname, body) in enumerate(
        [
            ("next_line_title", '[use][b]\n\n[a]: other.md\n  "title"\n[b]: p.md\n'),
            ("multiline_title", '[use][b]\n\n[a]: other.md\n  "line1\n  line2"\n[b]: p.md\n'),
            ("indented_title", '[use][b]\n\n[a]: other.md\n    "title"\n[b]: p.md\n'),
            ("sameline_multiline_title", '[use][b]\n\n[a]: other.md "line1\n  line2"\n[b]: p.md\n'),
        ]
    ):
        sub_m5 = _init_proj(tmp_path / f"p8_m5_{idx_case}")
        (sub_m5 / "other.md").write_text("# Other\n", encoding="utf-8")
        tp = sub_m5 / "p.md"
        tp.write_text("# P\n", encoding="utf-8")
        (sub_m5 / "c.md").write_text(body, encoding="utf-8")
        r_m5, rc_m5 = rd.run_retire(sub_m5, [tp], reasons=[cname], date_str="2026-12-28")
        assert rc_m5 == 1 and r_m5["status"] == "rejected_dangling_incoming", f"{cname}: {r_m5}"

    # 7. M8-01 (MAJOR): 空行・見出し・リスト・引用境界を跨ぐ未閉バッククォートは着信リンクを隠さない（同段落内のみ保護）
    for idx_m8, (m8_name, m8_text, expect_rc) in enumerate(
        [
            ("blank_line_split", "one `\n\n[link](p.md)\n\n` end\n", 1),
            ("atx_heading_split", "# Title `\n[link](p.md)\n` end\n", 1),
            ("list_item_split", "- item `\n- [link](p.md)\n- ` end\n", 1),
            ("blockquote_blank_split", "> quote `\n>\n[link](p.md)\n` end\n", 1),
            ("same_para_code_protected", "one `\n[link](p.md)\n` end\n", 0),
        ]
    ):
        sub_m8 = _init_proj(tmp_path / f"p8_m8_{idx_m8}")
        tp8 = sub_m8 / "p.md"
        tp8.write_text("# P\n", encoding="utf-8")
        (sub_m8 / "q.md").write_text(m8_text, encoding="utf-8")
        r_m8, rc_m8 = rd.run_retire(sub_m8, [tp8], reasons=[m8_name], date_str="2026-12-28")
        assert rc_m8 == expect_rc, f"{m8_name}: rc={rc_m8}, res={r_m8}"

def test_audit_pass9_regressions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """監査第9巡の全7件（B9-01/M9-01/B3-01・B7-01 lease非対応/M8-01 HTMLコメント/M-05/M5-02/N9-01）を検証する。"""
    import errno as _errno

    # 1a. B9-01: 回収 .cap の unlink 境界で正式履歴が外部削除されても backups/ と staged_retired/ を無傷で停止する
    root_b9a = _init_proj(tmp_path / "p9_b9a")
    a9a = root_b9a / "a.md"
    a9a.write_text("OLD_A", encoding="utf-8")
    hist9a = root_b9a / "old" / "2026-12-28-a.md"
    real_ul9 = os.unlink
    trig9a = {"done": False}

    def del_hist_on_cap_unlink(path: Any, *args: Any, **kwargs: Any) -> None:
        p = Path(path)
        real_ul9(path, *args, **kwargs)
        if not trig9a["done"] and p.name.endswith(".cap") and hist9a.exists():
            trig9a["done"] = True
            real_ul9(hist9a)

    monkeypatch.setattr(os, "unlink", del_hist_on_cap_unlink)
    r9a, rc9a = rd.run_retire(root_b9a, [a9a], reasons=["B9a"], date_str="2026-12-28")
    monkeypatch.setattr(os, "unlink", real_ul9)
    assert rc9a == 1 and r9a["status"] == "cleaning_committed"
    tx_dir_9a = root_b9a / ".seihon" / "tx" / r9a["tx_id"]
    assert (tx_dir_9a / "backups" / "000-a.md").read_bytes() == b"OLD_A"
    assert (tx_dir_9a / "staged_retired" / "000-a.md").is_file()

    # 1b. B9-01: backups/ の rmtree 境界で正式履歴が外部削除されても staged_retired/ と conflicts/ に全量保全し committed にしない
    root_b9b = _init_proj(tmp_path / "p9_b9b")
    a9b = root_b9b / "a.md"
    a9b.write_text("OLD_B", encoding="utf-8")
    hist9b = root_b9b / "old" / "2026-12-28-a.md"
    real_rmtree9 = rd.shutil.rmtree
    trig9b = {"done": False}

    def del_hist_on_backups_rmtree(path: Any, *args: Any, **kwargs: Any) -> None:
        if not trig9b["done"] and Path(path).name == "backups" and hist9b.exists():
            trig9b["done"] = True
            hist9b.unlink()
        real_rmtree9(path, *args, **kwargs)

    monkeypatch.setattr(rd.shutil, "rmtree", del_hist_on_backups_rmtree)
    r9b, rc9b = rd.run_retire(root_b9b, [a9b], reasons=["B9b"], date_str="2026-12-28")
    monkeypatch.setattr(rd.shutil, "rmtree", real_rmtree9)
    assert rc9b == 1 and r9b["status"] == "cleaning_committed"
    tx_dir_9b = root_b9b / ".seihon" / "tx" / r9b["tx_id"]
    assert (tx_dir_9b / "staged_retired" / "000-a.md").is_file()
    cfiles_9b = list((root_b9b / ".seihon" / "conflicts" / r9b["tx_id"]).iterdir())
    assert any(f.read_bytes() == b"OLD_B" for f in cfiles_9b)

    # 1c. B9-01: committed 確定後に正式履歴が欠損した場合、--resume は exit 0 ではなく exit 2 で矛盾を検知する
    root_b9c = _init_proj(tmp_path / "p9_b9c")
    a9c = root_b9c / "a.md"
    a9c.write_text("OLD_C", encoding="utf-8")
    r9c, rc9c = rd.run_retire(root_b9c, [a9c], reasons=["B9c"], date_str="2026-12-28")
    assert rc9c == 0 and r9c["status"] == "committed"
    (root_b9c / "old" / "2026-12-28-a.md").unlink()
    rc_9c_res, _, err_9c_res = _run_cli(["retire", "--resume", r9c["tx_id"], "--root", str(root_b9c), "--json"])
    assert rc_9c_res == 2, err_9c_res

    # 2. B3-01 & B7-01: F_SETLEASE が EOPNOTSUPP / EPERM で取得不能でも Fail-Closed で回収実体・staging候補を保全する
    real_fcntl = rd.fcntl.fcntl
    for err_no, tag in ((_errno.EOPNOTSUPP, "eopnotsupp"), (_errno.EPERM, "eperm")):
        def fail_lease(fd: int, cmd: int, *args: Any, _eno: int = err_no) -> Any:
            if cmd == rd.fcntl.F_SETLEASE:
                raise OSError(_eno, "lease unavailable")
            return real_fcntl(fd, cmd, *args)

        # active doc
        root_la = _init_proj(tmp_path / f"p9_la_{tag}")
        aa = root_la / "a.md"
        aa.write_text("OLD", encoding="utf-8")
        sta = root_la / ".seihon" / "staging" / f"la{tag}"
        sta.mkdir(parents=True)
        ca = sta / "a.md"
        ca.write_text("NEW", encoding="utf-8")
        monkeypatch.setattr(rd.fcntl, "fcntl", fail_lease)
        with open(aa, "r+b") as fha:
            r_la, rc_la = rd.run_retire(root_la, [aa], reasons=[tag], replace_with=[ca], date_str="2026-12-28")
            fha.seek(0, os.SEEK_END)
            fha.write(b"+EDIT")
            fha.flush()
            os.fsync(fha.fileno())
            nlink_la = os.fstat(fha.fileno()).st_nlink
        monkeypatch.setattr(rd.fcntl, "fcntl", real_fcntl)
        assert rc_la == 1 and r_la["status"] == "cleaning_committed" and nlink_la == 1
        cfiles_la = list((root_la / ".seihon" / "conflicts" / r_la["tx_id"]).iterdir())
        assert any(f.read_bytes() == b"OLD+EDIT" for f in cfiles_la)

        # staging candidate
        root_ls = _init_proj(tmp_path / f"p9_ls_{tag}")
        as_doc = root_ls / "a.md"
        as_doc.write_text("OLD", encoding="utf-8")
        sts = root_ls / ".seihon" / "staging" / f"ls{tag}"
        sts.mkdir(parents=True)
        cs = sts / "a.md"
        cs.write_text("NEW", encoding="utf-8")
        # active の lease は通常成功させ、staging 候補の lease だけ失敗させるため、staging 候補 fd を保持して全 lease 失敗を検証
        monkeypatch.setattr(rd.fcntl, "fcntl", fail_lease)
        with open(cs, "r+b") as fhs:
            r_ls, rc_ls = rd.run_retire(root_ls, [as_doc], reasons=[tag], replace_with=[cs], date_str="2026-12-28")
            fhs.seek(0, os.SEEK_END)
            fhs.write(b"+EDIT")
            fhs.flush()
            os.fsync(fhs.fileno())
            nlink_ls = os.fstat(fhs.fileno()).st_nlink
        monkeypatch.setattr(rd.fcntl, "fcntl", real_fcntl)
        assert nlink_ls == 1 and cs.is_file() and cs.read_bytes() == b"NEW+EDIT"

    # 3. M8-01: HTMLコメント境界で段落が分断され、直後の着信リンクを見逃さず再相対化も行う
    root_hc = _init_proj(tmp_path / "p9_html_comment")
    hc_a = root_hc / "a.md"
    hc_a.write_text("# A\n", encoding="utf-8")
    hc_in = root_hc / "in.md"
    hc_in.write_text("`open\n<!-- comment -->\n[x](a.md) `\n", encoding="utf-8")
    r_hc1, rc_hc1 = rd.run_retire(root_hc, [hc_a], reasons=["HTMLコメント境界"], date_str="2026-12-28")
    assert rc_hc1 == 1 and r_hc1["status"] == "rejected_dangling_incoming"
    r_hc2, rc_hc2 = rd.run_retire(root_hc, [hc_in], reasons=["HTMLコメント再相対化"], date_str="2026-12-28")
    assert rc_hc2 == 0 and "[x](../a.md)" in (root_hc / "old" / "2026-12-28-in.md").read_text(encoding="utf-8")

    # 4. M-05: 複数行タイトルが見出し境界を跨ぐ場合はタイトル不成立とし後続の参照定義 `[y]: a.md` を抽出する
    root_t9 = _init_proj(tmp_path / "p9_m05_title_heading")
    (root_t9 / "b.md").write_text("# B\n", encoding="utf-8")
    t9_a = root_t9 / "a.md"
    t9_a.write_text("# A\n", encoding="utf-8")
    (root_t9 / "doc.md").write_text('[x]: b.md\n"one\n# h\n[y]: a.md\nend"\n\n[y]\n', encoding="utf-8")
    r_t9, rc_t9 = rd.run_retire(root_t9, [t9_a], reasons=["タイトル見出し分断"], date_str="2026-12-28")
    assert rc_t9 == 1 and r_t9["status"] == "rejected_dangling_incoming"

    # 5. M9-01 (MAJOR): 引用・リストの遅延継続行（lazy continuation）のインラインコードを保護する
    for lname, ltext in (
        ("bq_lazy", "> `code\n[x](target.md) end`\n"),
        ("list_lazy", "- `code\n[x](target.md) end`\n"),
    ):
        sub_lz = _init_proj(tmp_path / f"p9_{lname}")
        tgt = sub_lz / "target.md"
        tgt.write_text("# T\n", encoding="utf-8")
        src = sub_lz / "src.md"
        src.write_text(ltext, encoding="utf-8")
        # target.md の単独退避が着信リンク誤認されないこと
        r_lz1, rc_lz1 = rd.run_retire(sub_lz, [tgt], reasons=[lname], date_str="2026-12-28")
        assert rc_lz1 == 0 and r_lz1["status"] == "committed", f"{lname}: {r_lz1}"
        # src.md の退避でインラインコード内 `[x](target.md)` が改変されないこと
        tgt.write_text("# T\n", encoding="utf-8")
        r_lz2, rc_lz2 = rd.run_retire(sub_lz, [src], reasons=[lname], date_str="2026-12-28")
        assert rc_lz2 == 0
        ret_lz = (sub_lz / "old" / "2026-12-28-src.md").read_text(encoding="utf-8")
        assert "[x](target.md)" in ret_lz and "[x](../target.md)" not in ret_lz

    # 7. N9-01: 一時履歴 unlink 直後の強制終了（os._exit(78)）から初回 --resume で exit 0 完走する
    root_n9 = _init_proj(tmp_path / "p9_n901")
    a_n9 = root_n9 / "a.md"
    a_n9.write_text("# N9\n", encoding="utf-8")
    crash_after_unlink = (
        "import os, sys\n"
        "from pathlib import Path\n"
        f"sys.path.insert(0, {str(Path(rd.__file__).resolve().parent)!r})\n"
        "import retire_doc as rd\n"
        "real_ul = os.unlink\n"
        "def crash_after_tmp_ul(p, *a, **kw):\n"
        "    real_ul(p, *a, **kw)\n"
        "    if Path(p).name.endswith('.seihon-tmp'):\n"
        "        os._exit(78)\n"
        "os.unlink = crash_after_tmp_ul\n"
        f"rd.run_retire(Path({str(root_n9)!r}), [Path({str(a_n9)!r})], reasons=['n9'], date_str='2026-12-28')\n"
    )
    cp9 = subprocess.run([sys.executable, "-c", crash_after_unlink], check=False)
    assert cp9.returncode == 78
    tx_id_n9 = list((root_n9 / ".seihon" / "tx").iterdir())[0].name
    r_n9, rc_n9 = rd.run_retire_resume(root_n9, tx_id_n9)
    assert rc_n9 == 0 and r_n9["status"] == "committed"
    assert sorted(p.name for p in (root_n9 / "old").iterdir()) == ["2026-12-28-a.md"]


def test_audit_pass10_regressions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """監査第10巡の全5件（B9-01 manifest境界/M9-01 Type6 <div/foo>/M10-01 Type7 HTML/N10-01 HTMLコメント内疑似リンク/M5-02 角括弧引用識別子）を検証する。"""
    # 1. B9-01: manifest.json 削除直後・最終 tx.json 確定直後の外部履歴削除競合でも全コピー消失を防ぎ cleaning_committed(exit 1) で停止する
    root_m10 = _init_proj(tmp_path / "p10_b9_manifest")
    a10 = root_m10 / "a.md"
    a10.write_text("original", encoding="utf-8")
    real_ul10 = os.unlink
    trig10 = {"done": False}

    def del_hist_after_manifest(path: Any, *args: Any, **kwargs: Any) -> None:
        real_ul10(path, *args, **kwargs)
        if not trig10["done"] and Path(path).name == "manifest.json":
            trig10["done"] = True
            hist = next((root_m10 / "old").glob("*.md"))
            real_ul10(hist)

    monkeypatch.setattr(os, "unlink", del_hist_after_manifest)
    r10, rc10 = rd.run_retire(root_m10, [a10], reasons=["manifest境界競合"], date_str="2026-12-28")
    monkeypatch.setattr(os, "unlink", real_ul10)
    assert rc10 == 1 and r10["status"] == "cleaning_committed"
    cfiles10 = list((root_m10 / ".seihon" / "conflicts" / r10["tx_id"]).iterdir())
    assert any(f.read_bytes() == b"original" for f in cfiles10)
    assert any(b"<!-- seihon:retired:start -->" in f.read_bytes() for f in cfiles10)

    # 2. M9-01: `<div/foo>` を Type 6 HTML ブロックと誤認せず引用遅延継続・通常段落のインラインコードを保護する
    for cname, text in (
        ("bq_div_slash", "> `abc\n<div/foo>\n[x](a.md) end`\n"),
        ("para_div_slash", "`abc\n<div/foo>\n[x](a.md) end`\n"),
    ):
        sub_d = _init_proj(tmp_path / f"p10_{cname}")
        da = sub_d / "a.md"
        da.write_text("# A\n", encoding="utf-8")
        dsrc = sub_d / "src.md"
        dsrc.write_text(text, encoding="utf-8")
        r_d1, rc_d1 = rd.run_retire(sub_d, [da], reasons=[cname], date_str="2026-12-28")
        assert rc_d1 == 0 and r_d1["status"] == "committed", f"{cname}: {r_d1}"
        da.write_text("# A\n", encoding="utf-8")
        r_d2, rc_d2 = rd.run_retire(sub_d, [dsrc], reasons=[cname], date_str="2026-12-28")
        assert rc_d2 == 0
        ret_d = (sub_d / "old" / "2026-12-28-src.md").read_text(encoding="utf-8")
        assert "[x](a.md)" in ret_d and "[x](../a.md)" not in ret_d

    # 3. M10-01 (MAJOR): Type 7 HTML ブロック（`<span>\n```\n\n[x](a.md)`）内のバッククォートをフェンス誤認せず空行後の実リンクを検出・再相対化する
    root_t7 = _init_proj(tmp_path / "p10_type7")
    t7_a = root_t7 / "a.md"
    t7_a.write_text("# A\n", encoding="utf-8")
    t7_in = root_t7 / "in.md"
    t7_in.write_text("<span>\n```\n\n[x](a.md)\n", encoding="utf-8")
    r_t7a, rc_t7a = rd.run_retire(root_t7, [t7_a], reasons=["Type7"], date_str="2026-12-28")
    assert rc_t7a == 1 and r_t7a["status"] == "rejected_dangling_incoming"
    r_t7b, rc_t7b = rd.run_retire(root_t7, [t7_in], reasons=["Type7再相対化"], date_str="2026-12-28")
    assert rc_t7b == 0
    assert "[x](../a.md)" in (root_t7 / "old" / "2026-12-28-in.md").read_text(encoding="utf-8")

    # 4. N10-01 (MINOR): HTML コメント内部の疑似リンク `<!-- [x](a.md) -->` は着信リンク扱い・改変せず、直後の実リンクは検出する
    root_c10 = _init_proj(tmp_path / "p10_html_comment_link")
    c10_a = root_c10 / "a.md"
    c10_a.write_text("# A\n", encoding="utf-8")
    c10_b = root_c10 / "b.md"
    c10_b.write_text("# B\n", encoding="utf-8")
    c10_doc = root_c10 / "doc.md"
    c10_doc.write_text("<!-- [x](a.md) -->\n[y](b.md)\n", encoding="utf-8")
    r_c10a, rc_c10a = rd.run_retire(root_c10, [c10_a], reasons=["コメント内除外"], date_str="2026-12-28")
    assert rc_c10a == 0 and r_c10a["status"] == "committed"
    r_c10b, rc_c10b = rd.run_retire(root_c10, [c10_b], reasons=["直後実リンク検出"], date_str="2026-12-28")
    assert rc_c10b == 1 and r_c10b["status"] == "rejected_dangling_incoming"
    r_c10d, rc_c10d = rd.run_retire(root_c10, [c10_doc], reasons=["コメント無改変"], date_str="2026-12-28")
    assert rc_c10d == 0
    ret_c10 = (root_c10 / "old" / "2026-12-28-doc.md").read_text(encoding="utf-8")
    assert "<!-- [x](a.md) -->" in ret_c10 and "[y](../b.md)" in ret_c10

def test_audit_pass11_regressions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """監査第11巡の全5件（B9-01 symlink差替え3経路/M10-01 複数行参照定義直後Type7/N10-01 ラベル内HTMLコメント/M5-02 角括弧エスケープ制約名/M11-01 異長バッククォート列）を検証する。"""
    bom_crlf_orig = b"\xef\xbb\xbf# Orig\r\nbody\r\n"

    # 1a. B9-01: manifest削除直後の symlink 差替えでも原本・履歴スナップショットを conflicts/ へ保全する
    root_s1 = _init_proj(tmp_path / "p11_b9_manifest_sym")
    a_s1 = root_s1 / "a.md"
    a_s1.write_bytes(bom_crlf_orig)
    real_ul = os.unlink
    done1 = {"v": False}

    def sym_after_manifest(path: Any, *args: Any, **kwargs: Any) -> None:
        real_ul(path, *args, **kwargs)
        if not done1["v"] and Path(path).name == "manifest.json":
            done1["v"] = True
            h = next((root_s1 / "old").glob("*.md"))
            real_ul(h)
            h.symlink_to(root_s1 / "missing")

    monkeypatch.setattr(os, "unlink", sym_after_manifest)
    r_s1, rc_s1 = rd.run_retire(root_s1, [a_s1], reasons=["sym1"], date_str="2026-12-28")
    monkeypatch.setattr(os, "unlink", real_ul)
    assert rc_s1 == 1 and r_s1["status"] == "cleaning_committed"
    c1 = list((root_s1 / ".seihon" / "conflicts" / r_s1["tx_id"]).iterdir())
    assert any(f.read_bytes() == bom_crlf_orig for f in c1)
    assert any(b"<!-- seihon:retired:start -->" in f.read_bytes() for f in c1)

    # 1b. B9-01: 最終 committed 書込直後の symlink 差替えでも原本・履歴スナップショットを保全する
    root_s2 = _init_proj(tmp_path / "p11_b9_commit_sym")
    a_s2 = root_s2 / "a.md"
    a_s2.write_bytes(bom_crlf_orig)
    real_wjson = rd.atomic_write_json
    done2 = {"v": False}

    def sym_after_committed_json(path: Path, data: Any, r: Path) -> None:
        real_wjson(path, data, r)
        if not done2["v"] and path.name == "tx.json" and isinstance(data, dict) and data.get("status") == "committed":
            done2["v"] = True
            h = next((root_s2 / "old").glob("*.md"))
            h.unlink()
            h.symlink_to(root_s2 / "missing")

    monkeypatch.setattr(rd, "atomic_write_json", sym_after_committed_json)
    r_s2, rc_s2 = rd.run_retire(root_s2, [a_s2], reasons=["sym2"], date_str="2026-12-28")
    monkeypatch.setattr(rd, "atomic_write_json", real_wjson)
    assert rc_s2 == 1 and r_s2["status"] == "cleaning_committed"
    c2 = list((root_s2 / ".seihon" / "conflicts" / r_s2["tx_id"]).iterdir())
    assert any(f.read_bytes() == bom_crlf_orig for f in c2)
    assert any(b"<!-- seihon:retired:start -->" in f.read_bytes() for f in c2)

    # 1c. B9-01: resume 最終確定直後の symlink 差替えでも原本・履歴スナップショットを保全する
    root_s3 = _init_proj(tmp_path / "p11_b9_resume_sym")
    a_s3 = root_s3 / "a.md"
    a_s3.write_bytes(bom_crlf_orig)

    def stop_before_active(stage: str, idx: int, item: dict[str, Any]) -> None:
        if stage == "before_active_update":
            raise RuntimeError("pause")

    r_s3_init, rc_s3_init = rd.run_retire(root_s3, [a_s3], reasons=["sym3"], date_str="2026-12-28", fail_hook=stop_before_active)
    assert rc_s3_init == 1 and r_s3_init["status"] == "partial_failed"
    done3 = {"v": False}

    def sym_after_resume_committed(path: Path, data: Any, r: Path) -> None:
        real_wjson(path, data, r)
        if not done3["v"] and path.name == "tx.json" and isinstance(data, dict) and data.get("status") == "committed":
            done3["v"] = True
            h = next((root_s3 / "old").glob("*.md"))
            h.unlink()
            h.symlink_to(root_s3 / "missing")

    monkeypatch.setattr(rd, "atomic_write_json", sym_after_resume_committed)
    r_s3, rc_s3 = rd.run_retire_resume(root_s3, r_s3_init["tx_id"])
    monkeypatch.setattr(rd, "atomic_write_json", real_wjson)
    assert rc_s3 == 1 and r_s3["status"] == "cleaning_committed"
    c3 = list((root_s3 / ".seihon" / "conflicts" / r_s3["tx_id"]).iterdir())
    assert any(f.read_bytes() == bom_crlf_orig for f in c3)
    assert any(b"<!-- seihon:retired:start -->" in f.read_bytes() for f in c3)

    # 2. M10-01: 複数行参照定義（次行URL・次行タイトル）の直後に Type 7 HTML ブロックが来ても空行後の実リンクを検出・再相対化する
    for m_tag, m_body in (
        ("next_line_dest", "[id]:\nb.md\n<span>\n```\n\n[x](a.md)\n"),
        ("next_line_title", '[id]: b.md\n"title"\n<span>\n```\n\n[x](a.md)\n'),
    ):
        sub_m10 = _init_proj(tmp_path / f"p11_m10_{m_tag}")
        (sub_m10 / "b.md").write_text("# B\n", encoding="utf-8")
        ma = sub_m10 / "a.md"
        ma.write_text("# A\n", encoding="utf-8")
        mdoc = sub_m10 / "doc.md"
        mdoc.write_text(m_body, encoding="utf-8")
        r_m10a, rc_m10a = rd.run_retire(sub_m10, [ma], reasons=[m_tag], date_str="2026-12-28")
        assert rc_m10a == 1 and r_m10a["status"] == "rejected_dangling_incoming", f"{m_tag}: {r_m10a}"
        r_m10d, rc_m10d = rd.run_retire(sub_m10, [mdoc], reasons=[m_tag], date_str="2026-12-28")
        assert rc_m10d == 0
        ret_m10 = (sub_m10 / "old" / "2026-12-28-doc.md").read_text(encoding="utf-8")
        assert "../b.md" in ret_m10 and "[x](../a.md)" in ret_m10

    # 3. N10-01: リンクラベル内の HTML コメント `[foo <!-- ](a.md) --> bar](b.md)` で b.md のみ抽出し a.md は改変しない
    root_n10 = _init_proj(tmp_path / "p11_n10_label_comment")
    n10_a = root_n10 / "a.md"
    n10_a.write_text("# A\n", encoding="utf-8")
    n10_b = root_n10 / "b.md"
    n10_b.write_text("# B\n", encoding="utf-8")
    n10_doc = root_n10 / "doc.md"
    n10_doc.write_text("[foo <!-- ](a.md) --> bar](b.md)\n", encoding="utf-8")
    r_n10a, rc_n10a = rd.run_retire(root_n10, [n10_a], reasons=["n10a"], date_str="2026-12-28")
    assert rc_n10a == 0 and r_n10a["status"] == "committed"
    r_n10b, rc_n10b = rd.run_retire(root_n10, [n10_b], reasons=["n10b"], date_str="2026-12-28")
    assert rc_n10b == 1 and r_n10b["status"] == "rejected_dangling_incoming"
    r_n10d, rc_n10d = rd.run_retire(root_n10, [n10_doc], reasons=["n10d"], date_str="2026-12-28")
    assert rc_n10d == 0
    ret_n10 = (root_n10 / "old" / "2026-12-28-doc.md").read_text(encoding="utf-8")
    assert "[foo <!-- ](a.md) --> bar](../b.md)" in ret_n10

    # 4. M11-01: 長さの異なるバッククォート列 ``[x](a.md)` で実リンクを検出・再相対化し、ラベル内でも列全体を消費する
    root_m11 = _init_proj(tmp_path / "p11_m11_ticks")
    m11_a = root_m11 / "a.md"
    m11_a.write_text("# A\n", encoding="utf-8")
    m11_b = root_m11 / "b.md"
    m11_b.write_text("# B\n", encoding="utf-8")
    m11_doc = root_m11 / "doc.md"
    m11_doc.write_text("``[x](a.md)`\n\n[``label`](b.md)\n", encoding="utf-8")
    r_m11a, rc_m11a = rd.run_retire(root_m11, [m11_a], reasons=["m11a"], date_str="2026-12-28")
    assert rc_m11a == 1 and r_m11a["status"] == "rejected_dangling_incoming"
    r_m11b, rc_m11b = rd.run_retire(root_m11, [m11_b], reasons=["m11b"], date_str="2026-12-28")
    assert rc_m11b == 1 and r_m11b["status"] == "rejected_dangling_incoming"
    r_m11d, rc_m11d = rd.run_retire(root_m11, [m11_doc], reasons=["m11d"], date_str="2026-12-28")
    assert rc_m11d == 0
    ret_m11 = (root_m11 / "old" / "2026-12-28-doc.md").read_text(encoding="utf-8")
    assert "``[x](../a.md)`" in ret_m11 and "[``label`](../b.md)" in ret_m11

def test_audit_pass12_regressions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """監査第12巡の全4件（B9-01 複合障害保全/N10-01 短いコメント<!-->/M12-01 インラインHTML属性値/M12-02 SQL CLUSTERED・NONCLUSTERED PK）を検証する。"""
    # 1a. B9-01 複合障害: manifest.json 削除時の PermissionError と正式履歴同時削除が重なっても原本・履歴を conflicts/ へ保全する
    root_c1 = _init_proj(tmp_path / "p12_b9_manifest_perm")
    a_c1 = root_c1 / "a.md"
    a_c1.write_text("orig_c1", encoding="utf-8")
    real_ul12 = os.unlink
    trig_c1 = {"v": False}

    def bad_manifest_unlink(path: Any, *args: Any, **kwargs: Any) -> None:
        if not trig_c1["v"] and Path(path).name == "manifest.json":
            trig_c1["v"] = True
            real_ul12(next((root_c1 / "old").glob("*.md")))
            raise PermissionError("manifest unlink denied")
        return real_ul12(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", bad_manifest_unlink)
    r_c1, rc_c1 = rd.run_retire(root_c1, [a_c1], reasons=["c1"], date_str="2026-12-28")
    monkeypatch.setattr(os, "unlink", real_ul12)
    assert rc_c1 == 1 and r_c1["status"] == "cleaning_committed"
    cf1 = list((root_c1 / ".seihon" / "conflicts" / r_c1["tx_id"]).iterdir())
    assert any(f.read_bytes() == b"orig_c1" for f in cf1)
    assert any(b"<!-- seihon:retired:start -->" in f.read_bytes() for f in cf1)

    # 1b. B9-01 複合障害: 最終 committed 書込時の I/O 例外と正式履歴削除が重なっても原本・履歴を conflicts/ へ保全する
    root_c2 = _init_proj(tmp_path / "p12_b9_commit_io")
    a_c2 = root_c2 / "a.md"
    a_c2.write_text("orig_c2", encoding="utf-8")
    real_w12 = rd.atomic_write_json
    trig_c2 = {"v": False}

    def bad_commit_write(path: Path, data: Any, r: Path) -> None:
        if not trig_c2["v"] and path.name == "tx.json" and isinstance(data, dict) and data.get("status") == "committed":
            trig_c2["v"] = True
            next((root_c2 / "old").glob("*.md")).unlink()
            raise OSError("commit write io error")
        return real_w12(path, data, r)

    monkeypatch.setattr(rd, "atomic_write_json", bad_commit_write)
    r_c2, rc_c2 = rd.run_retire(root_c2, [a_c2], reasons=["c2"], date_str="2026-12-28")
    monkeypatch.setattr(rd, "atomic_write_json", real_w12)
    assert rc_c2 == 1 and r_c2["status"] == "cleaning_committed"
    cf2 = list((root_c2 / ".seihon" / "conflicts" / r_c2["tx_id"]).iterdir())
    assert any(f.read_bytes() == b"orig_c2" for f in cf2)
    assert any(b"<!-- seihon:retired:start -->" in f.read_bytes() for f in cf2)

    # 2. N10-01: 短いHTMLコメント `<!-->` / `<!--->` が後続コメントまで過剰消費せず実リンクを検出する
    for tag_c, body_c, target_name in (
        ("short_in_label", "[x <!--> y](b.md) <!-- ok -->\n", "b.md"),
        ("short_inline", "text <!--> [x](a.md) <!-- ok -->\n", "a.md"),
        ("short_3dash", "text <!---> [x](a.md) <!-- ok -->\n", "a.md"),
    ):
        sub_sc = _init_proj(tmp_path / f"p12_{tag_c}")
        tgt = sub_sc / target_name
        tgt.write_text("# T\n", encoding="utf-8")
        (sub_sc / "doc.md").write_text(body_c, encoding="utf-8")
        r_sc, rc_sc = rd.run_retire(sub_sc, [tgt], reasons=[tag_c], date_str="2026-12-28")
        assert rc_sc == 1 and r_sc["status"] == "rejected_dangling_incoming", f"{tag_c}: {r_sc}"

    # 3. M12-01: インラインHTMLタグの属性値内 `](a.md)` やバッククォートで実リンクを見失わず属性値も改変しない
    root_h1 = _init_proj(tmp_path / "p12_html_attr_link")
    ha1 = root_h1 / "a.md"
    ha1.write_text("# A\n", encoding="utf-8")
    hb1 = root_h1 / "b.md"
    hb1.write_text("# B\n", encoding="utf-8")
    hd1 = root_h1 / "doc.md"
    hd1.write_text('[x <span title="](a.md)">y</span>](b.md)\n', encoding="utf-8")
    r_ha1, rc_ha1 = rd.run_retire(root_h1, [ha1], reasons=["attr_a"], date_str="2026-12-28")
    assert rc_ha1 == 0 and r_ha1["status"] == "committed"
    r_hb1, rc_hb1 = rd.run_retire(root_h1, [hb1], reasons=["attr_b"], date_str="2026-12-28")
    assert rc_hb1 == 1 and r_hb1["status"] == "rejected_dangling_incoming"
    r_hd1, rc_hd1 = rd.run_retire(root_h1, [hd1], reasons=["attr_d"], date_str="2026-12-28")
    assert rc_hd1 == 0
    ret_hd1 = (root_h1 / "old" / "2026-12-28-doc.md").read_text(encoding="utf-8")
    assert '[x <span title="](a.md)">y</span>](../b.md)' in ret_hd1

    root_h2 = _init_proj(tmp_path / "p12_html_attr_tick")
    ha2 = root_h2 / "a.md"
    ha2.write_text("# A\n", encoding="utf-8")
    hd2 = root_h2 / "doc.md"
    hd2.write_text('foo <span title="`">[x](a.md)</span> `\n', encoding="utf-8")
    r_ha2, rc_ha2 = rd.run_retire(root_h2, [ha2], reasons=["attr_tick"], date_str="2026-12-28")
    assert rc_ha2 == 1 and r_ha2["status"] == "rejected_dangling_incoming"
    r_hd2, rc_hd2 = rd.run_retire(root_h2, [hd2], reasons=["attr_tick_ret"], date_str="2026-12-28")
    assert rc_hd2 == 0
    assert '<span title="`">[x](../a.md)</span> `' in (root_h2 / "old" / "2026-12-28-doc.md").read_text(encoding="utf-8")

def test_audit_pass13_regressions(tmp_path: Path) -> None:
    """監査第13巡の全3件（M12-02 主キー追加括弧・未対応列診断/M13-01 メール自動リンク/M13-02 文字参照リンク先）を検証する。"""
    # 2. M13-01: メール自動リンク `<a`b@example.com>` 内のバッククォートで実リンクを見失わず単独・バッチ双方で正しく処理する
    for tag_e, body_e in (
        ("body_email", "foo <a`b@example.com> [x](b.md) `\n"),
        ("label_email", "[lbl <a`b@example.com>](b.md) `\n"),
    ):
        sub_e = _init_proj(tmp_path / f"p13_{tag_e}")
        eb = sub_e / "b.md"
        eb.write_text("# B\n", encoding="utf-8")
        edoc = sub_e / "doc.md"
        edoc.write_text(body_e, encoding="utf-8")
        # 単独退避拒否
        r_e1, rc_e1 = rd.run_retire(sub_e, [eb], reasons=[tag_e], date_str="2026-12-28")
        assert rc_e1 == 1 and r_e1["status"] == "rejected_dangling_incoming", f"{tag_e}: {r_e1}"
        # 単独再相対化
        r_e2, rc_e2 = rd.run_retire(sub_e, [edoc], reasons=[tag_e], date_str="2026-12-28")
        assert rc_e2 == 0
        assert "(../b.md)" in (sub_e / "old" / "2026-12-28-doc.md").read_text(encoding="utf-8")

    # バッチ同時退避でもメール自動リンク後の実リンクが同一バッチ退避先へ再相対化される
    sub_eb = _init_proj(tmp_path / "p13_email_batch")
    ebb = sub_eb / "b.md"
    ebb.write_text("# B\n", encoding="utf-8")
    ebdoc = sub_eb / "doc.md"
    ebdoc.write_text("foo <a`b@example.com> [x](b.md) `\n", encoding="utf-8")
    r_eb, rc_eb = rd.run_retire(sub_eb, [ebdoc, ebb], reasons=["batch_email"], date_str="2026-12-28")
    assert rc_eb == 0 and r_eb["status"] == "committed"
    assert "[x](2026-12-28-b.md)" in (sub_eb / "old" / "2026-12-28-doc.md").read_text(encoding="utf-8")

    # 3. M13-02: 文字参照付きリンク先 `[x](&#98;.md)` で着信拒否・単独再相対化・バッチ再相対化が整合し外部URL文字参照は原文保持
    root_ent = _init_proj(tmp_path / "p13_entity_single")
    ent_b = root_ent / "b.md"
    ent_b.write_text("# B\n", encoding="utf-8")
    ent_doc = root_ent / "doc.md"
    ent_doc.write_text("[x](&#98;.md)\n[ext](https&#58;//example.com)\n", encoding="utf-8")
    r_ent1, rc_ent1 = rd.run_retire(root_ent, [ent_b], reasons=["ent_inc"], date_str="2026-12-28")
    assert rc_ent1 == 1 and r_ent1["status"] == "rejected_dangling_incoming"
    r_ent2, rc_ent2 = rd.run_retire(root_ent, [ent_doc], reasons=["ent_rel"], date_str="2026-12-28")
    assert rc_ent2 == 0 and r_ent2["preexisting_broken_links"] == []
    ret_ent = (root_ent / "old" / "2026-12-28-doc.md").read_text(encoding="utf-8")
    assert "[x](../b.md)" in ret_ent and "[ext](https&#58;//example.com)" in ret_ent

    # バッチ同時退避で `[x](&#98;.md)` が `2026-12-28-b.md` へ再相対化されリンク先実在検証も通過
    root_entb = _init_proj(tmp_path / "p13_entity_batch")
    entb_b = root_entb / "b.md"
    entb_b.write_text("# B\n", encoding="utf-8")
    entb_doc = root_entb / "doc.md"
    entb_doc.write_text("[x](&#98;.md)\n", encoding="utf-8")
    r_entb, rc_entb = rd.run_retire(root_entb, [entb_doc, entb_b], reasons=["ent_batch"], date_str="2026-12-28")
    assert rc_entb == 0 and r_entb["status"] == "committed"
    assert "[x](2026-12-28-b.md)" in (root_entb / "old" / "2026-12-28-doc.md").read_text(encoding="utf-8")
    assert (root_entb / "old" / "2026-12-28-b.md").is_file()


def test_audit_pass14_regressions(tmp_path: Path) -> None:
    """監査第14巡の全3件（M12-02 式PK `i + j`/M13-02 未知名前付き文字参照 `&copycat;`/M14-01 クエリ・フラグメント文字参照保持＆refdef再解析）を検証する。"""
    # 2. M13-02: 未知の名前付き文字参照 `a&copycat;.md` / `a&notit;.md` を先頭一致誤復号せず着信リンク拒否する
    for fname in ("a&copycat;.md", "a&notit;.md"):
        sub_unk = _init_proj(tmp_path / f"p14_unk_{fname.replace('&', '_').replace(';', '_')}")
        tgt_u = sub_unk / fname
        tgt_u.write_text("# Target\n", encoding="utf-8")
        (sub_unk / "a.md").write_text(f"[x]({fname})\n", encoding="utf-8")
        r_u, rc_u = rd.run_retire(sub_unk, [tgt_u], reasons=["unknown_entity"], date_str="2026-12-28")
        assert rc_u == 1 and r_u["status"] == "rejected_dangling_incoming", f"{fname}: {r_u}"

    # 3. M14-01: クエリ・フラグメントの文字参照を保持して参照定義・インラインリンクの構文を破壊せず単独・バッチ双方で成功する
    for tag_q, doc_body, expect_single, expect_batch in (
        ("refdef_space", "[x][r]\n\n[r]: b.md?q=a&#32;b\n", "[r]: ../b.md?q=a&#32;b", "[r]: 2026-12-28-b.md?q=a&#32;b"),
        ("inline_space", "[x](b.md?q=a&#32;b)\n", "[x](../b.md?q=a&#32;b)", "[x](2026-12-28-b.md?q=a&#32;b)"),
        ("inline_rparen", "[x](b.md#abc&#41;)\n", "[x](../b.md#abc&#41;)", "[x](2026-12-28-b.md#abc&#41;)"),
    ):
        # 単独退避
        sub_s = _init_proj(tmp_path / f"p14_single_{tag_q}")
        (sub_s / "b.md").write_text("# B\n", encoding="utf-8")
        sa = sub_s / "a.md"
        sa.write_text(doc_body, encoding="utf-8")
        r_s, rc_s = rd.run_retire(sub_s, [sa], reasons=[tag_q], date_str="2026-12-28")
        assert rc_s == 0 and r_s["status"] == "committed" and r_s["preexisting_broken_links"] == [], f"single {tag_q}: {r_s}"
        assert expect_single in (sub_s / "old" / "2026-12-28-a.md").read_text(encoding="utf-8")

        # 同一バッチ退避
        sub_b = _init_proj(tmp_path / f"p14_batch_{tag_q}")
        bb = sub_b / "b.md"
        bb.write_text("# B\n", encoding="utf-8")
        ba = sub_b / "a.md"
        ba.write_text(doc_body, encoding="utf-8")
        r_b, rc_b = rd.run_retire(sub_b, [ba, bb], reasons=[tag_q], date_str="2026-12-28")
        assert rc_b == 0 and r_b["status"] == "committed" and r_b["preexisting_broken_links"] == [], f"batch {tag_q}: {r_b}"
        assert expect_batch in (sub_b / "old" / "2026-12-28-a.md").read_text(encoding="utf-8")


def test_audit_pass15_regressions(tmp_path: Path) -> None:
    """監査第15巡の全4件（M15-01 symlink別名着信＆同一バッチ再相対化/M15-02 `&`・`\\`含む実体ファイル名再符号化/M14-01 山括弧エスケープ保持/M12-02 COLLATE式・密着プレフィックス長）を検証する。"""
    # 1. M15-01: プロジェクト内ディレクトリsymlink別名（alias -> docs）経由の着信リンク拒否＆同一バッチ再相対化
    root_sym_in = _init_proj(tmp_path / "p15_sym_incoming")
    (root_sym_in / "docs").mkdir()
    b_in = root_sym_in / "docs" / "b.md"
    b_in.write_text("# B\n", encoding="utf-8")
    (root_sym_in / "alias").symlink_to("docs")
    (root_sym_in / "a.md").write_text("[x](alias/b.md)\n", encoding="utf-8")
    r_in, rc_in = rd.run_retire(root_sym_in, [b_in], reasons=["sym_incoming"], date_str="2026-12-28")
    assert rc_in == 1 and r_in["status"] == "rejected_dangling_incoming", r_in
    assert any(
        inc["source"] == "a.md" and inc["target"] == "docs/b.md" and inc["raw_link"] == "alias/b.md"
        for inc in r_in["dangling_incoming_links"]
    ), r_in

    root_sym_batch = _init_proj(tmp_path / "p15_sym_batch")
    (root_sym_batch / "docs").mkdir()
    b_bt = root_sym_batch / "docs" / "b.md"
    b_bt.write_text("# B\n", encoding="utf-8")
    (root_sym_batch / "alias").symlink_to("docs")
    a_bt = root_sym_batch / "a.md"
    a_bt.write_text("[x](alias/b.md)\n", encoding="utf-8")
    r_bt, rc_bt = rd.run_retire(root_sym_batch, [a_bt, b_bt], reasons=["sym_batch"], date_str="2026-12-28")
    assert rc_bt == 0 and r_bt["status"] == "committed" and r_bt["preexisting_broken_links"] == [], r_bt
    assert "[x](../docs/old/2026-12-28-b.md)" in (root_sym_batch / "old" / "2026-12-28-a.md").read_text(encoding="utf-8")
    assert any(
        rw["before"] == "alias/b.md" and rw["after"] == "../docs/old/2026-12-28-b.md" and rw["same_batch"] is True
        for rw in r_bt["rewritten_links"]
    ), r_bt

    # 2. M15-02: `&copy;` 等の文字参照形を含む実在ファイル名が再符号化で変質せず単独・バッチ双方で成功する
    for tag_e, raw_link in (
        ("pct_amp", "[x](a%26copy;.md)\n"),
        ("esc_amp", r"[x](a\&copy;.md)" + "\n"),
        ("refdef_pct_amp", "[x][r]\n\n[r]: a%26copy;.md\n"),
    ):
        sub_es = _init_proj(tmp_path / f"p15_amp_single_{tag_e}")
        (sub_es / "a&copy;.md").write_text("# EntityFile\n", encoding="utf-8")
        sa_e = sub_es / "a.md"
        sa_e.write_text(raw_link, encoding="utf-8")
        r_es, rc_es = rd.run_retire(sub_es, [sa_e], reasons=[tag_e], date_str="2026-12-28")
        assert rc_es == 0 and r_es["status"] == "committed" and r_es["preexisting_broken_links"] == [], f"single {tag_e}: {r_es}"
        assert "../a%26copy;.md" in (sub_es / "old" / "2026-12-28-a.md").read_text(encoding="utf-8")

        sub_eb = _init_proj(tmp_path / f"p15_amp_batch_{tag_e}")
        tb_e = sub_eb / "a&copy;.md"
        tb_e.write_text("# EntityFile\n", encoding="utf-8")
        ba_e = sub_eb / "a.md"
        ba_e.write_text(raw_link, encoding="utf-8")
        r_eb, rc_eb = rd.run_retire(sub_eb, [ba_e, tb_e], reasons=[tag_e], date_str="2026-12-28")
        assert rc_eb == 0 and r_eb["status"] == "committed" and r_eb["preexisting_broken_links"] == [], f"batch {tag_e}: {r_eb}"
        assert "2026-12-28-a%26copy;.md" in (sub_eb / "old" / "2026-12-28-a.md").read_text(encoding="utf-8")

    # 3. M14-01: 山括弧宛先内のエスケープ（`\>`・`\<`）がインライン・参照定義ともに単独・バッチ双方で保持され成功する
    for tag_a, body_a, expect_s, expect_b in (
        ("inline_gt", r"[x](<b.md?q=a\>b>)" + "\n", r"[x](<../b.md?q=a\>b>)", r"[x](<2026-12-28-b.md?q=a\>b>)"),
        ("refdef_lt", "[x][r]\n\n" + r"[r]: <b.md#abc\<>" + "\n", r"[r]: <../b.md#abc\<>", r"[r]: <2026-12-28-b.md#abc\<>"),
        ("refdef_gt", "[x][r]\n\n" + r"[r]: <b.md?q=a\>b>" + "\n", r"[r]: <../b.md?q=a\>b>", r"[r]: <2026-12-28-b.md?q=a\>b>"),
    ):
        sub_as = _init_proj(tmp_path / f"p15_angle_single_{tag_a}")
        (sub_as / "b.md").write_text("# B\n", encoding="utf-8")
        aa_s = sub_as / "a.md"
        aa_s.write_text(body_a, encoding="utf-8")
        r_as, rc_as = rd.run_retire(sub_as, [aa_s], reasons=[tag_a], date_str="2026-12-28")
        assert rc_as == 0 and r_as["status"] == "committed" and r_as["preexisting_broken_links"] == [], f"single {tag_a}: {r_as}"
        assert expect_s in (sub_as / "old" / "2026-12-28-a.md").read_text(encoding="utf-8")

        sub_ab = _init_proj(tmp_path / f"p15_angle_batch_{tag_a}")
        bb_a = sub_ab / "b.md"
        bb_a.write_text("# B\n", encoding="utf-8")
        aa_b = sub_ab / "a.md"
        aa_b.write_text(body_a, encoding="utf-8")
        r_ab, rc_ab = rd.run_retire(sub_ab, [aa_b, bb_a], reasons=[tag_a], date_str="2026-12-28")
        assert rc_ab == 0 and r_ab["status"] == "committed" and r_ab["preexisting_broken_links"] == [], f"batch {tag_a}: {r_ab}"
        assert expect_b in (sub_ab / "old" / "2026-12-28-a.md").read_text(encoding="utf-8")

def test_audit_pass16_regressions(tmp_path: Path) -> None:
    """監査第16巡の全4件（M15-01 `alias/../b.md` 論理正規化優先/M16-01 引用・リスト内複数行インラインリンク/M16-02 先頭セグメントコロン `./` 付与/N16-01 `%00` NUL バイト既存リンク切れ処理）を検証する。"""
    # 1. M15-01残存: `alias -> docs/sub` と `b.md`・`docs/b.md` 共存時に `[x](alias/../b.md)` は論理正規化先 `b.md` を参照する
    def _mk_sym_dotdot(name: str) -> tuple[Path, Path, Path, Path]:
        root = _init_proj(tmp_path / name)
        (root / "docs" / "sub").mkdir(parents=True)
        (root / "alias").symlink_to("docs/sub")
        root_b = root / "b.md"
        root_b.write_text("# Root B\n", encoding="utf-8")
        docs_b = root / "docs" / "b.md"
        docs_b.write_text("# Docs B\n", encoding="utf-8")
        doc_a = root / "a.md"
        doc_a.write_text("[x](alias/../b.md)\n", encoding="utf-8")
        return root, doc_a, root_b, docs_b

    r1, _, rb1, _ = _mk_sym_dotdot("p16_sym_dd_in")
    res_in, rc_in = rd.run_retire(r1, [rb1], reasons=["sym_dd_in"], date_str="2026-12-28")
    assert rc_in == 1 and res_in["status"] == "rejected_dangling_incoming" and rb1.exists(), res_in

    r2, a2, rb2, _ = _mk_sym_dotdot("p16_sym_dd_batch")
    res_bt, rc_bt = rd.run_retire(r2, [a2, rb2], reasons=["sym_dd_batch"], date_str="2026-12-28")
    assert rc_bt == 0 and res_bt["status"] == "committed" and res_bt["preexisting_broken_links"] == [], res_bt
    assert "[x](2026-12-28-b.md)" in (r2 / "old" / "2026-12-28-a.md").read_text(encoding="utf-8")
    assert any(rw["same_batch"] is True and rw["after"] == "2026-12-28-b.md" for rw in res_bt["rewritten_links"]), res_bt

    r3, a3, _, _ = _mk_sym_dotdot("p16_sym_dd_single")
    res_sg, rc_sg = rd.run_retire(r3, [a3], reasons=["sym_dd_single"], date_str="2026-12-28")
    assert rc_sg == 0 and res_sg["status"] == "committed" and res_sg["preexisting_broken_links"] == [], res_sg
    assert "[x](../b.md)" in (r3 / "old" / "2026-12-28-a.md").read_text(encoding="utf-8")

    # 2. M16-01: 引用ブロック・多重引用・リスト内の複数行インラインリンク（宛先改行・タイトル改行・画像・入れ子画像）を着信検出＆再相対化する
    for tag_bq, body_bq, expected_after in (
        ("bq_dest_nl", "> [x](\n> b.md)\n", "> [x](\n> ../b.md)"),
        ("bq_title_nl", '> [x](b.md\n> "title")\n', '> [x](../b.md\n> "title")'),
        ("bq_nested_dest_nl", "> > [x](\n> > b.md)\n", "> > [x](\n> > ../b.md)"),
        ("bq_img_nl", "> ![img](\n> b.md)\n", "> ![img](\n> ../b.md)"),
        ("bq_nested_img_link", "> [![img](\n> img.png)](\n> b.md)\n", "> [![img](\n> ../img.png)](\n> ../b.md)"),
        ("list_bq_nl", "- > [x](\n  > b.md)\n", "- > [x](\n  > ../b.md)"),
    ):
        sub_bq_in = _init_proj(tmp_path / f"p16_bq_in_{tag_bq}")
        tb_bq = sub_bq_in / "b.md"
        tb_bq.write_text("# B\n", encoding="utf-8")
        (sub_bq_in / "img.png").write_bytes(b"PNG")
        (sub_bq_in / "a.md").write_text(body_bq, encoding="utf-8")
        r_bqi, rc_bqi = rd.run_retire(sub_bq_in, [tb_bq], reasons=[tag_bq], date_str="2026-12-28")
        assert rc_bqi == 1 and r_bqi["status"] == "rejected_dangling_incoming" and tb_bq.exists(), f"{tag_bq}: {r_bqi}"

        sub_bq_sg = _init_proj(tmp_path / f"p16_bq_sg_{tag_bq}")
        (sub_bq_sg / "b.md").write_text("# B\n", encoding="utf-8")
        (sub_bq_sg / "img.png").write_bytes(b"PNG")
        ta_bq = sub_bq_sg / "a.md"
        ta_bq.write_text(body_bq, encoding="utf-8")
        r_bqs, rc_bqs = rd.run_retire(sub_bq_sg, [ta_bq], reasons=[tag_bq], date_str="2026-12-28")
        assert rc_bqs == 0 and r_bqs["status"] == "committed" and r_bqs["preexisting_broken_links"] == [], f"{tag_bq}: {r_bqs}"
        assert expected_after in (sub_bq_sg / "old" / "2026-12-28-a.md").read_text(encoding="utf-8")

    # 3. M16-02: 再相対化後の先頭セグメントにコロンを含む場合 `./` を付与してURLスキーム化を防ぐ
    root_col = _init_proj(tmp_path / "p16_colon_scheme")
    (root_col / "old").mkdir()
    (root_col / "old" / "foo:bar.md").write_text("# Colon\n", encoding="utf-8")
    a_col = root_col / "a.md"
    a_col.write_text("[x](old/foo:bar.md)\n\n[y][r]\n\n[r]: old/foo:bar.md\n", encoding="utf-8")
    r_col, rc_col = rd.run_retire(root_col, [a_col], reasons=["colon_scheme"], date_str="2026-12-28")
    assert rc_col == 0 and r_col["status"] == "committed" and r_col["preexisting_broken_links"] == [], r_col
    col_out = (root_col / "old" / "2026-12-28-a.md").read_text(encoding="utf-8")
    assert "[x](./foo:bar.md)" in col_out and "[r]: ./foo:bar.md" in col_out, col_out

    # 4. N16-01: `%00` を含む既存リンク切れが例外終了2にならず、退避ヘッダへ記録され他文書の退避も阻害しない
    root_nul = _init_proj(tmp_path / "p16_nul_link")
    a_nul = root_nul / "a.md"
    a_nul.write_text("# A\n\n[x](bad%00.md)\n", encoding="utf-8")
    b_nul = root_nul / "b.md"
    b_nul.write_text("# B\n", encoding="utf-8")
    r_nb, rc_nb = rd.run_retire(root_nul, [b_nul], reasons=["unrelated_with_nul"], date_str="2026-12-28")
    assert rc_nb == 0 and r_nb["status"] == "committed", r_nb
    r_na, rc_na = rd.run_retire(root_nul, [a_nul], reasons=["doc_with_nul"], date_str="2026-12-28")
    assert rc_na == 0 and r_na["status"] == "committed", r_na
    assert any(x["before"] == "bad%00.md" for x in r_na["preexisting_broken_links"]), r_na


def test_audit_pass17_regressions(tmp_path: Path) -> None:
    """監査第17巡の全4件（M17-01 入れ子画像タイトル内 `]`/M17-02 10MiB超現行文書Fail-Closed/N17-01 インデントコードブロック除外/N17-02 Setext H1直下ヘッダ）を検証する。"""
    # 1. M17-01: 入れ子画像のタイトル内 `]` / `[` を含む外側リンクを着信検査・再相対化・置換候補検証の全3経路で捕捉する
    for tag_n, body_n in (
        ("single_line", '[![i](i.png "a]")](b.md)\n'),
        ("title_open_bracket", '[![i](i.png "a[b]")](b.md)\n'),
        ("double_nested", '[![![k](k.png "x]")](i.png "a]")](b.md)\n'),
        ("bq_multiline", '> [![i](i.png\n> "a]")](\n> b.md)\n'),
    ):
        root_ni = _init_proj(tmp_path / f"p17_nest_in_{tag_n}")
        (root_ni / "i.png").write_bytes(b"PNG")
        (root_ni / "k.png").write_bytes(b"PNG")
        tb_n = root_ni / "b.md"
        tb_n.write_text("# B\n", encoding="utf-8")
        (root_ni / "a.md").write_text(body_n, encoding="utf-8")
        r_ni, rc_ni = rd.run_retire(root_ni, [tb_n], reasons=[tag_n], date_str="2026-12-28")
        assert rc_ni == 1 and r_ni["status"] == "rejected_dangling_incoming" and tb_n.exists(), f"in {tag_n}: {r_ni}"

        root_ns = _init_proj(tmp_path / f"p17_nest_sg_{tag_n}")
        (root_ns / "i.png").write_bytes(b"PNG")
        (root_ns / "k.png").write_bytes(b"PNG")
        (root_ns / "b.md").write_text("# B\n", encoding="utf-8")
        ta_n = root_ns / "a.md"
        ta_n.write_text(body_n, encoding="utf-8")
        r_ns, rc_ns = rd.run_retire(root_ns, [ta_n], reasons=[tag_n], date_str="2026-12-28")
        assert rc_ns == 0 and r_ns["status"] == "committed" and r_ns["preexisting_broken_links"] == [], f"sg {tag_n}: {r_ns}"
        out_n = (root_ns / "old" / "2026-12-28-a.md").read_text(encoding="utf-8")
        assert "../i.png" in out_n and "../b.md" in out_n, f"sg {tag_n}: {out_n}"

    # 置換候補検証経路でも存在しない外側リンク `missing.md` を拒否する
    root_nr = _init_proj(tmp_path / "p17_nest_replace_broken")
    (root_nr / "i.png").write_bytes(b"PNG")
    ta_nr = root_nr / "a.md"
    ta_nr.write_text("# A\n", encoding="utf-8")
    cand_dir = root_nr / ".seihon" / "staging" / "tx-20261228T000000Z-aaaa1111"
    cand_dir.mkdir(parents=True)
    cand_nr = cand_dir / "a.md"
    cand_nr.write_text('# A v2\n\n[![i](i.png "a]")](missing.md)\n', encoding="utf-8")
    r_nr, rc_nr = rd.run_retire(
        root_nr, [ta_nr], reasons=["replace_nest"], replace_with=[cand_nr], date_str="2026-12-28"
    )
    assert rc_nr == 1 and r_nr["status"] == "verification_failed" and r_nr["candidate_broken_links"], r_nr

    # 2. M17-02: 10 MiB ちょうどは正常走査し、10 MiB + 1 バイト超過の現行Markdown文書は Fail-Closed で原本を保持する
    limit_bytes = 10 * 1024 * 1024
    root_lim_ok = _init_proj(tmp_path / "p17_limit_exact")
    (root_lim_ok / "a.md").write_text(("# Exact\n\n[x](b.md)\n").ljust(limit_bytes, " "), encoding="utf-8")
    tb_exact = root_lim_ok / "b.md"
    tb_exact.write_text("# B\n", encoding="utf-8")
    r_ex, rc_ex = rd.run_retire(root_lim_ok, [tb_exact], reasons=["exact_limit"], date_str="2026-12-28")
    assert rc_ex == 1 and r_ex["status"] == "rejected_dangling_incoming" and tb_exact.exists(), r_ex

    root_lim_over = _init_proj(tmp_path / "p17_limit_over")
    (root_lim_over / "a.md").write_text(("# Over\n\n[x](b.md)\n").ljust(limit_bytes + 1, " "), encoding="utf-8")
    tb_over = root_lim_over / "b.md"
    tb_over.write_text("# B\n", encoding="utf-8")
    r_ov, rc_ov = rd.run_retire(root_lim_over, [tb_over], reasons=["over_limit"], date_str="2026-12-28")
    assert rc_ov == 1 and r_ov["status"] == "verification_failed" and tb_over.exists(), r_ov
    assert any(
        u["path"] == "a.md" and "file_too_large" in u["reason"] for u in r_ov.get("unreadable_incoming_docs", [])
    ), r_ov

    # 3. N17-01: 段落外の4空白インデントコードブロック内疑似リンクを無視し、段落継続の4空白インデントは正規リンクとして維持する
    root_ic = _init_proj(tmp_path / "p17_indented_code")
    tb_ic = root_ic / "b.md"
    tb_ic.write_text("# B\n", encoding="utf-8")
    ta_ic = root_ic / "a.md"
    ta_ic.write_text("# A\n\n    [x](b.md)\n", encoding="utf-8")
    r_ic_b, rc_ic_b = rd.run_retire(root_ic, [tb_ic], reasons=["indented_code"], date_str="2026-12-28")
    assert rc_ic_b == 0 and r_ic_b["status"] == "committed", r_ic_b

    root_ic2 = _init_proj(tmp_path / "p17_indented_code_preserve")
    (root_ic2 / "b.md").write_text("# B\n", encoding="utf-8")
    ta_ic2 = root_ic2 / "a.md"
    ta_ic2.write_text("# A\n\n    [code](b.md)\n\npara line\n    [real](b.md)\n", encoding="utf-8")
    r_ic2, rc_ic2 = rd.run_retire(root_ic2, [ta_ic2], reasons=["indented_code_keep"], date_str="2026-12-28")
    assert rc_ic2 == 0 and r_ic2["status"] == "committed", r_ic2
    out_ic2 = (root_ic2 / "old" / "2026-12-28-a.md").read_text(encoding="utf-8")
    assert "    [code](b.md)" in out_ic2 and "    [real](../b.md)" in out_ic2, out_ic2

    # 4. N17-02: Setext H1（`Title\n=====`）の直下に退避ヘッダを挿入し、再読取・冪等置換も同一位置で一致する
    root_stx = _init_proj(tmp_path / "p17_setext_h1")
    ta_stx = root_stx / "a.md"
    ta_stx.write_text("Title\n=====\n\nBody\n", encoding="utf-8")
    r_stx, rc_stx = rd.run_retire(root_stx, [ta_stx], reasons=["setext_h1"], date_str="2026-12-28")
    assert rc_stx == 0 and r_stx["status"] == "committed", r_stx
    stx_out = (root_stx / "old" / "2026-12-28-a.md").read_text(encoding="utf-8")
    assert stx_out.startswith("Title\n=====\n\n<!-- seihon:retired:start -->"), stx_out
    meta_stx = rd._parse_retire_header_metadata(stx_out)
    assert meta_stx is not None and meta_stx.get("generation_id") == r_stx["generation_id"], meta_stx
    # 冪等再挿入でも二重ヘッダにならない
    re_inserted = rd._insert_retire_header_idempotent(stx_out, "<!-- seihon:retired:start -->\n> updated\n<!-- seihon:retired:end -->")
    assert re_inserted.count("<!-- seihon:retired:start -->") == 1 and re_inserted.startswith("Title\n=====\n\n<!-- seihon:retired:start -->"), re_inserted


def test_audit_pass18_regressions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """監査第18巡の全8件（M17-01残存 画像alt内リンク/M17-02残存 resolve_error伝播/N17-01残存 全角空白行/N17-02残存 インラインコード内コメント/M18-01 `\\ `非エスケープ/M18-02 `.md->.txt`ファイルsymlink/N18-01 深い`![`非再帰/N18-02 Setext見出しアンカー）を検証する。"""
    # 1. M17-01残存: 画像代替テキスト内リンクタイトル `[![[x](u "a]")](i.png)](b.md)` を3経路すべてで捕捉する
    body_alt = '[![[x](u "a]")](i.png)](b.md)\n'
    root_alt_in = _init_proj(tmp_path / "p18_alt_in")
    (root_alt_in / "u").write_text("u\n", encoding="utf-8")
    (root_alt_in / "i.png").write_bytes(b"PNG")
    tb_alt = root_alt_in / "b.md"
    tb_alt.write_text("# B\n", encoding="utf-8")
    (root_alt_in / "a.md").write_text(body_alt, encoding="utf-8")
    r_ai, rc_ai = rd.run_retire(root_alt_in, [tb_alt], reasons=["alt_link_in"], date_str="2026-12-28")
    assert rc_ai == 1 and r_ai["status"] == "rejected_dangling_incoming" and tb_alt.exists(), r_ai

    root_alt_sg = _init_proj(tmp_path / "p18_alt_sg")
    (root_alt_sg / "u").write_text("u\n", encoding="utf-8")
    (root_alt_sg / "i.png").write_bytes(b"PNG")
    (root_alt_sg / "b.md").write_text("# B\n", encoding="utf-8")
    ta_alt = root_alt_sg / "a.md"
    ta_alt.write_text(body_alt, encoding="utf-8")
    r_as, rc_as = rd.run_retire(root_alt_sg, [ta_alt], reasons=["alt_link_sg"], date_str="2026-12-28")
    assert rc_as == 0 and r_as["status"] == "committed" and r_as["preexisting_broken_links"] == [], r_as
    out_alt = (root_alt_sg / "old" / "2026-12-28-a.md").read_text(encoding="utf-8")
    assert '[![[x](../u "a]")](../i.png)](../b.md)' in out_alt, out_alt

    root_alt_rp = _init_proj(tmp_path / "p18_alt_rp")
    (root_alt_rp / "u").write_text("u\n", encoding="utf-8")
    (root_alt_rp / "i.png").write_bytes(b"PNG")
    ta_rp = root_alt_rp / "a.md"
    ta_rp.write_text("# A\n", encoding="utf-8")
    cand_dir = root_alt_rp / ".seihon" / "staging" / "tx-20261228T000000Z-bbbb2222"
    cand_dir.mkdir(parents=True)
    cand_rp = cand_dir / "a.md"
    cand_rp.write_text('# A v2\n\n[![[x](u "a]")](i.png)](gone.md)\n', encoding="utf-8")
    r_arp, rc_arp = rd.run_retire(
        root_alt_rp, [ta_rp], reasons=["alt_link_rp"], replace_with=[cand_rp], date_str="2026-12-28"
    )
    assert rc_arp == 1 and r_arp["status"] == "verification_failed" and r_arp["candidate_broken_links"], r_arp

    # 2. M17-02残存: 現行Markdownの `Path.resolve()` で `OSError` が起きた場合に Fail-Closed で原本保持する
    root_res = _init_proj(tmp_path / "p18_resolve_err")
    a_res = root_res / "a.md"
    a_res.write_text("[x](b.md)\n", encoding="utf-8")
    b_res = root_res / "b.md"
    b_res.write_text("# B\n", encoding="utf-8")
    orig_resolve = Path.resolve

    def _boom_on_a(self: Path, strict: bool = False) -> Path:
        if self == a_res:
            raise OSError("injected resolve failure")
        return orig_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", _boom_on_a)
    try:
        r_res, rc_res = rd.run_retire(root_res, [b_res], reasons=["resolve_err"], date_str="2026-12-28")
    finally:
        monkeypatch.setattr(Path, "resolve", orig_resolve)
    assert rc_res == 1 and r_res["status"] == "verification_failed" and b_res.exists(), r_res
    assert any(
        u["path"] == "a.md" and "resolve_error" in u["reason"] for u in r_res.get("unreadable_incoming_docs", [])
    ), r_res

    # 3. N17-01残存（退行）: 全角空白（U+3000）のみの行はCommonMark空行でないため直後の4空白行も正規リンクとして扱う
    body_fw = "本文\n\u3000\n    [x](b.md)\n"
    root_fw_in = _init_proj(tmp_path / "p18_fullwidth_in")
    tb_fw = root_fw_in / "b.md"
    tb_fw.write_text("# B\n", encoding="utf-8")
    (root_fw_in / "a.md").write_text(body_fw, encoding="utf-8")
    r_fwi, rc_fwi = rd.run_retire(root_fw_in, [tb_fw], reasons=["fw_in"], date_str="2026-12-28")
    assert rc_fwi == 1 and r_fwi["status"] == "rejected_dangling_incoming" and tb_fw.exists(), r_fwi

    root_fw_sg = _init_proj(tmp_path / "p18_fullwidth_sg")
    (root_fw_sg / "b.md").write_text("# B\n", encoding="utf-8")
    ta_fw = root_fw_sg / "a.md"
    ta_fw.write_text(body_fw, encoding="utf-8")
    r_fws, rc_fws = rd.run_retire(root_fw_sg, [ta_fw], reasons=["fw_sg"], date_str="2026-12-28")
    assert rc_fws == 0 and r_fws["status"] == "committed", r_fws
    assert "    [x](../b.md)" in (root_fw_sg / "old" / "2026-12-28-a.md").read_text(encoding="utf-8")

    # 4. N17-02残存: インラインコード内に `<!--` を含む Setext H1 でも下線直下へ退避ヘッダを配置する
    root_ic_h1 = _init_proj(tmp_path / "p18_setext_inline_comment")
    ta_ich = root_ic_h1 / "a.md"
    ta_ich.write_text("Title `<!--`\n===\n\nBody\n", encoding="utf-8")
    r_ich, rc_ich = rd.run_retire(root_ic_h1, [ta_ich], reasons=["setext_code_comment"], date_str="2026-12-28")
    assert rc_ich == 0 and r_ich["status"] == "committed", r_ich
    out_ich = (root_ic_h1 / "old" / "2026-12-28-a.md").read_text(encoding="utf-8")
    assert out_ich.startswith("Title `<!--`\n===\n\n<!-- seihon:retired:start -->"), out_ich

    # 5. M18-01: `[x](a\ [x](b.md))` の `\ ` はエスケープ不可のため内側 `[x](b.md)` を正規リンクとして捕捉する
    body_bs = "[x](a\\ [x](b.md))\n"
    root_bs_in = _init_proj(tmp_path / "p18_bs_space_in")
    tb_bs = root_bs_in / "b.md"
    tb_bs.write_text("# B\n", encoding="utf-8")
    (root_bs_in / "a.md").write_text(body_bs, encoding="utf-8")
    r_bsi, rc_bsi = rd.run_retire(root_bs_in, [tb_bs], reasons=["bs_space_in"], date_str="2026-12-28")
    assert rc_bsi == 1 and r_bsi["status"] == "rejected_dangling_incoming" and tb_bs.exists(), r_bsi

    root_bs_sg = _init_proj(tmp_path / "p18_bs_space_sg")
    (root_bs_sg / "b.md").write_text("# B\n", encoding="utf-8")
    ta_bs = root_bs_sg / "a.md"
    ta_bs.write_text(body_bs, encoding="utf-8")
    r_bss, rc_bss = rd.run_retire(root_bs_sg, [ta_bs], reasons=["bs_space_sg"], date_str="2026-12-28")
    assert rc_bss == 0 and r_bss["status"] == "committed" and r_bss["preexisting_broken_links"] == [], r_bss
    assert "[x](a\\ [x](../b.md))" in (root_bs_sg / "old" / "2026-12-28-a.md").read_text(encoding="utf-8")

    # 6. M18-02: `a.md -> notes.txt` のファイルsymlink別名を着信検査対象に含め、非UTF-8でもFail-Closedにする
    root_sm = _init_proj(tmp_path / "p18_md_file_symlink")
    (root_sm / "notes.txt").write_text("[ref](b.md)\n", encoding="utf-8")
    (root_sm / "a.md").symlink_to("notes.txt")
    tb_sm = root_sm / "b.md"
    tb_sm.write_text("# B\n", encoding="utf-8")
    r_smi, rc_smi = rd.run_retire(root_sm, [tb_sm], reasons=["md_symlink"], date_str="2026-12-28")
    assert rc_smi == 1 and r_smi["status"] == "rejected_dangling_incoming" and tb_sm.exists(), r_smi
    assert any(inc["source"] == "a.md" and inc["target"] == "b.md" for inc in r_smi["dangling_incoming_links"]), r_smi

    (root_sm / "notes.txt").write_bytes(b"\xff\xfe\x00\x01")
    r_smb, rc_smb = rd.run_retire(root_sm, [tb_sm], reasons=["md_symlink_bad_utf8"], date_str="2026-12-28")
    assert rc_smb == 1 and r_smb["status"] == "verification_failed" and tb_sm.exists(), r_smb
    assert any(
        u["path"] == "a.md" and u["reason"] == "encoding_error" for u in r_smb.get("unreadable_incoming_docs", [])
    ), r_smb

    # 7. N18-01: 深い `"![" * 1500 + "text"` でも RecursionError を起こさず正常終了する
    root_deep = _init_proj(tmp_path / "p18_deep_img_openers")
    (root_deep / "a.md").write_text("![" * 1500 + "text\n", encoding="utf-8")
    tb_deep = root_deep / "b.md"
    tb_deep.write_text("# B\n", encoding="utf-8")
    r_dp, rc_dp = rd.run_retire(root_deep, [tb_deep], reasons=["deep_openers"], date_str="2026-12-28")
    assert rc_dp == 0 and r_dp["status"] == "committed", r_dp

    # 8. N18-02: Setext 見出し（`Hello\n=====`）へのアンカー参照で置換時に誤警告を出さない
    root_sa = _init_proj(tmp_path / "p18_setext_anchor")
    (root_sa / "a.md").write_text("[ref](b.md#hello)\n", encoding="utf-8")
    tb_sa = root_sa / "b.md"
    tb_sa.write_text("# Hello\n", encoding="utf-8")
    cand_sa_dir = root_sa / ".seihon" / "staging" / "tx-20261228T000000Z-cccc3333"
    cand_sa_dir.mkdir(parents=True)
    cand_sa = cand_sa_dir / "b.md"
    cand_sa.write_text("Hello\n=====\n\nUpdated.\n", encoding="utf-8")
    r_sa, rc_sa = rd.run_retire(
        root_sa, [tb_sa], reasons=["setext_anchor"], replace_with=[cand_sa], date_str="2026-12-28"
    )
    assert rc_sa == 0 and r_sa["status"] == "committed", r_sa
    assert r_sa.get("incoming_anchor_warnings", []) == [], r_sa


def _measure_cpu_median(fn, repeats: int = 3):
    """Python timeit と同じく直前テスト由来の世代2 GC 混入を排除し、CPU 時間（process_time）の下限実測値と最終結果を返す。"""
    import gc
    import time

    gc.collect()
    gc_was_enabled = gc.isenabled()
    gc.disable()
    samples: list[float] = []
    last_res = None
    try:
        for _ in range(repeats):
            t0 = time.process_time()
            last_res = fn()
            samples.append(max(time.process_time() - t0, 1e-6))
    finally:
        if gc_was_enabled:
            gc.enable()
    return min(samples), last_res


def _measure_cpu_ratio(fn_small, fn_large, rounds: int = 5):
    """小・大入力を交互計測して同一負荷窓の最小比率と最小大入力時間を返す（WSL2 の一時的クロック変動による偽失敗を排除しつつ O(N^2) 退行は確実に検知）。"""
    import gc
    import time

    gc.collect()
    gc_was_enabled = gc.isenabled()
    gc.disable()
    ratios: list[float] = []
    large_times: list[float] = []
    res_s = None
    res_l = None
    try:
        for _ in range(rounds):
            t0 = time.process_time()
            res_s = fn_small()
            dt_s = max(time.process_time() - t0, 1e-6)
            t1 = time.process_time()
            res_l = fn_large()
            dt_l = max(time.process_time() - t1, 1e-6)
            large_times.append(dt_l)
            ratios.append(dt_l / dt_s)
    finally:
        if gc_was_enabled:
            gc.enable()
    return min(large_times), min(ratios), res_s, res_l


def test_audit_pass19_regressions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """監査第19巡の全4件（M17-02残存 is_file OSError集約/N18-01残存 償却O(N)線形時間/M19-01 未閉括弧宛先拒否/M19-02 空宛先・参照リンクによる外側無効化）を検証する。"""
    import time

    # 1. M17-02残存: `resolved_f.is_file()` が `OSError` を送出した場合に終了コード1・unreadable_incoming_docs集約・原本保持とする
    root_isf = _init_proj(tmp_path / "p19_isfile_err")
    a_isf = root_isf / "a.md"
    a_isf.write_text("[x](b.md)\n", encoding="utf-8")
    b_isf = root_isf / "b.md"
    b_isf.write_text("# B\n", encoding="utf-8")
    orig_is_file = Path.is_file
    a_isf_real = a_isf.resolve()

    def _boom_is_file(self: Path) -> bool:
        if self == a_isf_real:
            raise OSError("injected is_file failure")
        return orig_is_file(self)

    monkeypatch.setattr(Path, "is_file", _boom_is_file)
    try:
        r_isf, rc_isf = rd.run_retire(root_isf, [b_isf], reasons=["isfile_err"], date_str="2026-12-28")
    finally:
        monkeypatch.setattr(Path, "is_file", orig_is_file)
    assert rc_isf == 1 and r_isf["status"] == "verification_failed" and b_isf.exists(), r_isf
    assert any(
        u["path"] == "a.md" and "stat_error" in u["reason"] for u in r_isf.get("unreadable_incoming_docs", [])
    ), r_isf

    # 2. N18-01残存: `"[" * n + "[x](u)" * n` が n=8000 でも線形時間（O(N)）で完了する
    s_1k = "[" * 1000 + "[x](u)" * 1000
    s_8k = "[" * 8000 + "[x](u)" * 8000
    dt_1k, res_1k = _measure_cpu_median(lambda: rd.extract_markdown_links(s_1k))
    dt_8k, res_8k = _measure_cpu_median(lambda: rd.extract_markdown_links(s_8k))
    assert len(res_1k) == 1000 and len(res_8k) == 8000
    assert dt_8k < 0.50 and (dt_8k / dt_1k) < 20.0, f"quadratic? dt_1k={dt_1k:.4f}s, dt_8k={dt_8k:.4f}s"

    # 3. M19-01: `[x](a( "[x](b.md)")` の未閉括弧宛先を不成立とし、内側 `[x](b.md)` を3経路すべてで捕捉する
    body_unbal = '[x](a( "[x](b.md)")\n'
    root_ub_in = _init_proj(tmp_path / "p19_unbal_in")
    (root_ub_in / "a(").write_text("dummy\n", encoding="utf-8")
    tb_ub = root_ub_in / "b.md"
    tb_ub.write_text("# B\n", encoding="utf-8")
    (root_ub_in / "a.md").write_text(body_unbal, encoding="utf-8")
    r_ubi, rc_ubi = rd.run_retire(root_ub_in, [tb_ub], reasons=["unbal_in"], date_str="2026-12-28")
    assert rc_ubi == 1 and r_ubi["status"] == "rejected_dangling_incoming" and tb_ub.exists(), r_ubi

    root_ub_sg = _init_proj(tmp_path / "p19_unbal_sg")
    (root_ub_sg / "a(").write_text("dummy\n", encoding="utf-8")
    (root_ub_sg / "b.md").write_text("# B\n", encoding="utf-8")
    ta_ub = root_ub_sg / "a.md"
    ta_ub.write_text(body_unbal, encoding="utf-8")
    r_ubs, rc_ubs = rd.run_retire(root_ub_sg, [ta_ub], reasons=["unbal_sg"], date_str="2026-12-28")
    assert rc_ubs == 0 and r_ubs["status"] == "committed" and r_ubs["preexisting_broken_links"] == [], r_ubs
    assert '[x](a( "[x](../b.md)")' in (root_ub_sg / "old" / "2026-12-28-a.md").read_text(encoding="utf-8")

    root_ub_rp = _init_proj(tmp_path / "p19_unbal_rp")
    (root_ub_rp / "a(").write_text("dummy\n", encoding="utf-8")
    ta_ubr = root_ub_rp / "a.md"
    ta_ubr.write_text("# A\n", encoding="utf-8")
    cand_ub_dir = root_ub_rp / ".seihon" / "staging" / "tx-20261228T000000Z-dddd4444"
    cand_ub_dir.mkdir(parents=True)
    cand_ub = cand_ub_dir / "a.md"
    cand_ub.write_text('# A v2\n\n[x](a( "[x](missing.md)")\n', encoding="utf-8")
    r_ubr, rc_ubr = rd.run_retire(
        root_ub_rp, [ta_ubr], reasons=["unbal_rp"], replace_with=[cand_ub], date_str="2026-12-28"
    )
    assert rc_ubr == 1 and r_ubr["status"] == "verification_failed" and r_ubr["candidate_broken_links"], r_ubr

    # 4. M19-02: 空宛先 `[[x]()](u "[x](b.md)")` および参照リンク（full/collapsed/shortcut）が外側リンク開始子を無効化し後続 `[x](b.md)` を3経路で捕捉する
    for tag_m, body_m in (
        ("empty_dest", '[[x]()](u "[x](b.md)")\n'),
        ("full_ref", '[[x][r]](u "[x](b.md)")\n\n[r]: u\n'),
        ("collapsed_ref", '[[r][]](u "[x](b.md)")\n\n[r]: u\n'),
        ("shortcut_ref", '[[r]](u "[x](b.md)")\n\n[r]: u\n'),
    ):
        root_mi = _init_proj(tmp_path / f"p19_m2_in_{tag_m}")
        (root_mi / "u").write_text("u\n", encoding="utf-8")
        tb_m = root_mi / "b.md"
        tb_m.write_text("# B\n", encoding="utf-8")
        (root_mi / "a.md").write_text(body_m, encoding="utf-8")
        r_mi, rc_mi = rd.run_retire(root_mi, [tb_m], reasons=[tag_m], date_str="2026-12-28")
        assert rc_mi == 1 and r_mi["status"] == "rejected_dangling_incoming" and tb_m.exists(), f"in {tag_m}: {r_mi}"

        root_ms = _init_proj(tmp_path / f"p19_m2_sg_{tag_m}")
        (root_ms / "u").write_text("u\n", encoding="utf-8")
        (root_ms / "b.md").write_text("# B\n", encoding="utf-8")
        ta_m = root_ms / "a.md"
        ta_m.write_text(body_m, encoding="utf-8")
        r_ms, rc_ms = rd.run_retire(root_ms, [ta_m], reasons=[tag_m], date_str="2026-12-28")
        assert rc_ms == 0 and r_ms["status"] == "committed" and r_ms["preexisting_broken_links"] == [], f"sg {tag_m}: {r_ms}"
        out_m = (root_ms / "old" / "2026-12-28-a.md").read_text(encoding="utf-8")
        assert "[x](../b.md)" in out_m, f"sg {tag_m}: {out_m}"

        root_mr = _init_proj(tmp_path / f"p19_m2_rp_{tag_m}")
        (root_mr / "u").write_text("u\n", encoding="utf-8")
        ta_mr = root_mr / "a.md"
        ta_mr.write_text("# A\n", encoding="utf-8")
        cand_m_dir = root_mr / ".seihon" / "staging" / "tx-20261228T000000Z-eeee5555"
        cand_m_dir.mkdir(parents=True)
        cand_m = cand_m_dir / "a.md"
        cand_m.write_text(body_m.replace("b.md", "missing.md"), encoding="utf-8")
        r_mr, rc_mr = rd.run_retire(
            root_mr, [ta_mr], reasons=[tag_m], replace_with=[cand_m], date_str="2026-12-28"
        )
        assert rc_mr == 1 and r_mr["status"] == "verification_failed" and r_mr["candidate_broken_links"], f"rp {tag_m}: {r_mr}"


def test_audit_pass20_regressions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """監査第20巡の全3件（N18-01残存 参照ラベル事前長検査O(N)/M20-01 参照定義の括弧均衡・エスケープ/M20-02 参照定義の非ASCII空白許容・ASCII制御文字拒否）を検証する。"""
    # 1. N18-01残存: `"[" * n + "]" * n + "\n\n[r]: u"` で999文字超のスライスを一切生成せず線形量に収める
    total_chars_checked = 0
    orig_is_valid = rd._is_valid_ref_label_body

    def _counting_valid(body: str) -> bool:
        nonlocal total_chars_checked
        total_chars_checked += len(body)
        return orig_is_valid(body)

    monkeypatch.setattr(rd, "_is_valid_ref_label_body", _counting_valid)
    try:
        n_brk = 4000
        rd.extract_markdown_links("[" * n_brk + "]" * n_brk + "\n\n[r]: u")
    finally:
        monkeypatch.setattr(rd, "_is_valid_ref_label_body", orig_is_valid)
    # 999文字超のペアはスライス前に棄却されるため、総検査文字数は最大 500 * 999 = 499,500 以下に収まる（旧: 15,996,000）
    assert total_chars_checked <= 500_000, f"quadratic slice leak: {total_chars_checked}"

    # 2. M20-01: 参照定義の未均衡括弧（未閉・余分な閉括弧）を無効化し、均衡括弧・エスケープ括弧は正当受理する
    for tag_r, body_r in (
        ("unclosed_inline_in_title", '[r]: a( "[x](b.md)"\n'),
        ("unclosed_prevents_ref_disable", "[[r]](b.md)\n\n[r]: a(\n"),
        ("extra_rparen_prevents_ref_disable", "[[r]](b.md)\n\n[r]: a)\n"),
    ):
        root_ri = _init_proj(tmp_path / f"p20_m1_in_{tag_r}")
        (root_ri / "a(").write_text("dummy\n", encoding="utf-8")
        (root_ri / "a)").write_text("dummy\n", encoding="utf-8")
        tb_r = root_ri / "b.md"
        tb_r.write_text("# B\n", encoding="utf-8")
        (root_ri / "a.md").write_text(body_r, encoding="utf-8")
        r_ri, rc_ri = rd.run_retire(root_ri, [tb_r], reasons=[tag_r], date_str="2026-12-28")
        assert rc_ri == 1 and r_ri["status"] == "rejected_dangling_incoming" and tb_r.exists(), f"in {tag_r}: {r_ri}"

        root_rs = _init_proj(tmp_path / f"p20_m1_sg_{tag_r}")
        (root_rs / "a(").write_text("dummy\n", encoding="utf-8")
        (root_rs / "a)").write_text("dummy\n", encoding="utf-8")
        (root_rs / "b.md").write_text("# B\n", encoding="utf-8")
        ta_r = root_rs / "a.md"
        ta_r.write_text(body_r, encoding="utf-8")
        r_rs, rc_rs = rd.run_retire(root_rs, [ta_r], reasons=[tag_r], date_str="2026-12-28")
        assert rc_rs == 0 and r_rs["status"] == "committed" and r_rs["preexisting_broken_links"] == [], f"sg {tag_r}: {r_rs}"
        assert "../b.md" in (root_rs / "old" / "2026-12-28-a.md").read_text(encoding="utf-8")

        root_rr = _init_proj(tmp_path / f"p20_m1_rp_{tag_r}")
        (root_rr / "a(").write_text("dummy\n", encoding="utf-8")
        (root_rr / "a)").write_text("dummy\n", encoding="utf-8")
        ta_rr = root_rr / "a.md"
        ta_rr.write_text("# A\n", encoding="utf-8")
        cand_r_dir = root_rr / ".seihon" / "staging" / "tx-20261228T000000Z-ffff6666"
        cand_r_dir.mkdir(parents=True)
        cand_r = cand_r_dir / "a.md"
        cand_r.write_text(body_r.replace("b.md", "missing.md"), encoding="utf-8")
        r_rr, rc_rr = rd.run_retire(
            root_rr, [ta_rr], reasons=[tag_r], replace_with=[cand_r], date_str="2026-12-28"
        )
        assert rc_rr == 1 and r_rr["status"] == "verification_failed" and r_rr["candidate_broken_links"], f"rp {tag_r}: {r_rr}"

    # 正常な均衡括弧・エスケープ括弧は参照定義として受理される
    assert [lk.raw_dest for lk in rd.extract_markdown_links("[r]: a(b).md\n")] == ["a(b).md"]
    assert [lk.raw_dest for lk in rd.extract_markdown_links(r"[r]: a\(b.md" + "\n")] == [r"a\(b.md"]

    # 3. M20-02: 参照定義で U+00A0（NBSP）・U+3000（全角空白）を許容し、ASCII 空白・タブ・制御文字で区切る
    for tag_ws, fname_ws in (("nbsp", "a\u00a0b.md"), ("fullwidth", "a\u3000b.md")):
        root_wi = _init_proj(tmp_path / f"p20_m2_in_{tag_ws}")
        tb_w = root_wi / fname_ws
        tb_w.write_text("# WS\n", encoding="utf-8")
        (root_wi / "a.md").write_text(f"[r]\n\n[r]: {fname_ws}\n", encoding="utf-8")
        r_wi, rc_wi = rd.run_retire(root_wi, [tb_w], reasons=[tag_ws], date_str="2026-12-28")
        assert rc_wi == 1 and r_wi["status"] == "rejected_dangling_incoming" and tb_w.exists(), f"in {tag_ws}: {r_wi}"

        root_ws = _init_proj(tmp_path / f"p20_m2_sg_{tag_ws}")
        (root_ws / fname_ws).write_text("# WS\n", encoding="utf-8")
        ta_w = root_ws / "a.md"
        ta_w.write_text(f"[r]\n\n[r]: {fname_ws}\n", encoding="utf-8")
        r_ws, rc_ws = rd.run_retire(root_ws, [ta_w], reasons=[tag_ws], date_str="2026-12-28")
        assert rc_ws == 0 and r_ws["status"] == "committed" and r_ws["preexisting_broken_links"] == [], f"sg {tag_ws}: {r_ws}"

    # NBSP 参照定義が外側リンク無効化にも反映されること、および ASCII 制御文字を含む参照定義が拒否されること
    links_nbsp_nested = rd.extract_markdown_links('[[r]](u "[x](b.md)")\n\n[r]: a\u00a0b\n')
    assert [lk.raw_dest for lk in links_nbsp_nested] == ["b.md", "a\u00a0b"], links_nbsp_nested
    assert rd.extract_markdown_links("[r]: a\x01b.md\n") == []
    assert rd.extract_markdown_links("[r]: a b.md\n") == []
    assert rd.extract_markdown_links("[r]: a\tb.md\n") == []


def test_audit_pass21_regressions(tmp_path: Path) -> None:
    """監査第21巡の全3件（M21-01 非ASCII空白含む絶対URL保護/M21-02 ASCII制御文字含む不成立自動リンク内部の正規リンク捕捉/N21-01 未閉処理命令等の線形時間走査）を検証する。"""
    import time

    # 1. M21-01: U+3000・U+00A0 を含む URI 自動リンク全体を絶対URLとして保護し、内部の `[x](b.md)` を改変・着信誤認しない
    for tag_u, sp_ch in (("fullwidth", "\u3000"), ("nbsp", "\u00a0")):
        url_body = f"<https://example.com/{sp_ch}[x](b.md)>\n"
        root_ui = _init_proj(tmp_path / f"p21_m1_in_{tag_u}")
        tb_u = root_ui / "b.md"
        tb_u.write_text("# B\n", encoding="utf-8")
        (root_ui / "a.md").write_text(url_body, encoding="utf-8")
        r_ui, rc_ui = rd.run_retire(root_ui, [tb_u], reasons=[tag_u], date_str="2026-12-28")
        assert rc_ui == 0 and r_ui["status"] == "committed", f"in {tag_u}: {r_ui}"

        root_us = _init_proj(tmp_path / f"p21_m1_sg_{tag_u}")
        (root_us / "b.md").write_text("# B\n", encoding="utf-8")
        ta_u = root_us / "a.md"
        ta_u.write_text(url_body, encoding="utf-8")
        r_us, rc_us = rd.run_retire(root_us, [ta_u], reasons=[tag_u], date_str="2026-12-28")
        assert rc_us == 0 and r_us["status"] == "committed" and r_us["rewritten_links"] == [], f"sg {tag_u}: {r_us}"
        assert url_body.strip() in (root_us / "old" / "2026-12-28-a.md").read_text(encoding="utf-8")

        root_ur = _init_proj(tmp_path / f"p21_m1_rp_{tag_u}")
        ta_ur = root_ur / "a.md"
        ta_ur.write_text("# A\n", encoding="utf-8")
        cand_u_dir = root_ur / ".seihon" / "staging" / "tx-20261228T000000Z-1111aaaa"
        cand_u_dir.mkdir(parents=True)
        cand_u = cand_u_dir / "a.md"
        cand_u.write_text(f"# A v2\n\n{url_body}", encoding="utf-8")
        r_ur, rc_ur = rd.run_retire(
            root_ur, [ta_ur], reasons=[tag_u], replace_with=[cand_u], date_str="2026-12-28"
        )
        assert rc_ur == 0 and r_ur["status"] == "committed", f"rp {tag_u}: {r_ur}"

    # 2. M21-02: ASCII制御文字（U+0001・U+001B）を含む不成立自動リンク内部の `[x](b.md)` を3経路すべてで捕捉する
    for tag_c, ctrl_ch in (("soh", "\x01"), ("esc", "\x1b")):
        ctrl_body = f"<https://example.com/{ctrl_ch}[x](b.md)>\n"
        root_ci = _init_proj(tmp_path / f"p21_m2_in_{tag_c}")
        tb_c = root_ci / "b.md"
        tb_c.write_text("# B\n", encoding="utf-8")
        (root_ci / "a.md").write_text(ctrl_body, encoding="utf-8")
        r_ci, rc_ci = rd.run_retire(root_ci, [tb_c], reasons=[tag_c], date_str="2026-12-28")
        assert rc_ci == 1 and r_ci["status"] == "rejected_dangling_incoming" and tb_c.exists(), f"in {tag_c}: {r_ci}"

        root_cs = _init_proj(tmp_path / f"p21_m2_sg_{tag_c}")
        (root_cs / "b.md").write_text("# B\n", encoding="utf-8")
        ta_c = root_cs / "a.md"
        ta_c.write_text(ctrl_body, encoding="utf-8")
        r_cs, rc_cs = rd.run_retire(root_cs, [ta_c], reasons=[tag_c], date_str="2026-12-28")
        assert rc_cs == 0 and r_cs["status"] == "committed" and r_cs["preexisting_broken_links"] == [], f"sg {tag_c}: {r_cs}"
        assert "[x](../b.md)" in (root_cs / "old" / "2026-12-28-a.md").read_text(encoding="utf-8")

        root_cr = _init_proj(tmp_path / f"p21_m2_rp_{tag_c}")
        ta_cr = root_cr / "a.md"
        ta_cr.write_text("# A\n", encoding="utf-8")
        cand_c_dir = root_cr / ".seihon" / "staging" / "tx-20261228T000000Z-2222bbbb"
        cand_c_dir.mkdir(parents=True)
        cand_c = cand_c_dir / "a.md"
        cand_c.write_text(ctrl_body.replace("b.md", "missing.md"), encoding="utf-8")
        r_cr, rc_cr = rd.run_retire(
            root_cr, [ta_cr], reasons=[tag_c], replace_with=[cand_c], date_str="2026-12-28"
        )
        assert rc_cr == 1 and r_cr["status"] == "verification_failed" and r_cr["candidate_broken_links"], f"rp {tag_c}: {r_cr}"

    # 3. N21-01 / N24-01: 未閉じ処理命令・コメント・CDATA・バッククォートの大量反復でも線形時間（O(N)）で完了する（CPU時間中央値で環境揺らぎ耐性を確保）
    for token in ("<?", "<!--", "<![CDATA[", "` "):
        s_4k = "x " + token * 4000 + " [x](b.md)"
        s_32k = "x " + token * 32000 + " [x](b.md)"
        dt_4k, res_4k = _measure_cpu_median(lambda s=s_4k: rd.extract_markdown_links(s))
        dt_32k, res_32k = _measure_cpu_median(lambda s=s_32k: rd.extract_markdown_links(s))
        assert [lk.raw_dest for lk in res_4k] == ["b.md"], token
        assert [lk.raw_dest for lk in res_32k] == ["b.md"], token
        assert dt_32k < 0.50 and (dt_32k / dt_4k) < 20.0, (
            f"quadratic {token!r}: dt_4k={dt_4k:.4f}s, dt_32k={dt_32k:.4f}s"
        )


def test_audit_pass22_regressions(tmp_path: Path) -> None:
    """監査第22巡の全2件（M22-01 HTML宣言内 `<` の正負3経路/N21-01残存 異長バッククォート列＆末尾 `>` 反復の線形時間化）を検証する。"""
    import time

    # 1. M22-01（見落とし側）: `p <!D < `> [x](b.md) `` で宣言が完結し、後続の正規リンク `[x](b.md)` を3経路すべてで捕捉する
    body_decl_after = "p <!D < `> [x](b.md) `\n"
    root_di = _init_proj(tmp_path / "p22_decl_after_in")
    tb_d = root_di / "b.md"
    tb_d.write_text("# B\n", encoding="utf-8")
    (root_di / "a.md").write_text(body_decl_after, encoding="utf-8")
    r_di, rc_di = rd.run_retire(root_di, [tb_d], reasons=["decl_after_in"], date_str="2026-12-28")
    assert rc_di == 1 and r_di["status"] == "rejected_dangling_incoming" and tb_d.exists(), r_di

    root_ds = _init_proj(tmp_path / "p22_decl_after_sg")
    (root_ds / "b.md").write_text("# B\n", encoding="utf-8")
    ta_d = root_ds / "a.md"
    ta_d.write_text(body_decl_after, encoding="utf-8")
    r_ds, rc_ds = rd.run_retire(root_ds, [ta_d], reasons=["decl_after_sg"], date_str="2026-12-28")
    assert rc_ds == 0 and r_ds["status"] == "committed" and r_ds["preexisting_broken_links"] == [], r_ds
    assert "p <!D < `> [x](../b.md) `" in (root_ds / "old" / "2026-12-28-a.md").read_text(encoding="utf-8")

    root_dr = _init_proj(tmp_path / "p22_decl_after_rp")
    ta_dr = root_dr / "a.md"
    ta_dr.write_text("# A\n", encoding="utf-8")
    cand_d_dir = root_dr / ".seihon" / "staging" / "tx-20261228T000000Z-3333cccc"
    cand_d_dir.mkdir(parents=True)
    cand_d = cand_d_dir / "a.md"
    cand_d.write_text("p <!D < `> [x](missing.md) `\n", encoding="utf-8")
    r_dr, rc_dr = rd.run_retire(
        root_dr, [ta_dr], reasons=["decl_after_rp"], replace_with=[cand_d], date_str="2026-12-28"
    )
    assert rc_dr == 1 and r_dr["status"] == "verification_failed" and r_dr["candidate_broken_links"], r_dr

    # 2. M22-01（誤検出側）: `p <!D < [x](b.md)>` の宣言内部はリンクとみなさず3経路すべてで保護する
    body_decl_inside = "p <!D < [x](b.md)>\n"
    root_ii = _init_proj(tmp_path / "p22_decl_in_in")
    tb_i = root_ii / "b.md"
    tb_i.write_text("# B\n", encoding="utf-8")
    (root_ii / "a.md").write_text(body_decl_inside, encoding="utf-8")
    r_ii, rc_ii = rd.run_retire(root_ii, [tb_i], reasons=["decl_inside_in"], date_str="2026-12-28")
    assert rc_ii == 0 and r_ii["status"] == "committed", r_ii

    root_is = _init_proj(tmp_path / "p22_decl_in_sg")
    (root_is / "b.md").write_text("# B\n", encoding="utf-8")
    ta_i = root_is / "a.md"
    ta_i.write_text(body_decl_inside, encoding="utf-8")
    r_is, rc_is = rd.run_retire(root_is, [ta_i], reasons=["decl_inside_sg"], date_str="2026-12-28")
    assert rc_is == 0 and r_is["status"] == "committed" and r_is["rewritten_links"] == [], r_is
    assert body_decl_inside.strip() in (root_is / "old" / "2026-12-28-a.md").read_text(encoding="utf-8")

    root_ir = _init_proj(tmp_path / "p22_decl_in_rp")
    ta_ir = root_ir / "a.md"
    ta_ir.write_text("# A\n", encoding="utf-8")
    cand_i_dir = root_ir / ".seihon" / "staging" / "tx-20261228T000000Z-4444dddd"
    cand_i_dir.mkdir(parents=True)
    cand_i = cand_i_dir / "a.md"
    cand_i.write_text("p <!D < [x](missing.md)>\n", encoding="utf-8")
    r_ir, rc_ir = rd.run_retire(
        root_ir, [ta_ir], reasons=["decl_inside_rp"], replace_with=[cand_i], date_str="2026-12-28"
    )
    assert rc_ir == 0 and r_ir["status"] == "committed", r_ir

    # 3. N21-01残存: 異なる長さの未閉バッククォート列・末尾 `>` 付き `<` 反復の両方で線形時間 O(N) を満たす
    s_t1 = "p " + " ".join("`" * i for i in range(1, 101)) + " [x](b.md)"
    s_t2 = "p " + " ".join("`" * i for i in range(1, 401)) + " [x](b.md)"
    dt_t1, rt1 = _measure_cpu_median(lambda: rd.extract_markdown_links(s_t1))
    dt_t2, rt2 = _measure_cpu_median(lambda: rd.extract_markdown_links(s_t2))
    assert [lk.raw_dest for lk in rt1] == ["b.md"] and [lk.raw_dest for lk in rt2] == ["b.md"]
    assert dt_t2 < 0.50, f"non-linear backticks: dt_t1={dt_t1:.4f}s, dt_t2={dt_t2:.4f}s"

    s_lt1 = "p " + "<" * 40000 + "> [x](b.md)"
    s_lt2 = "p " + "<" * 160000 + "> [x](b.md)"
    dt_lt2, ratio_lt, rl1, rl2 = _measure_cpu_ratio(
        lambda: rd.extract_markdown_links(s_lt1),
        lambda: rd.extract_markdown_links(s_lt2),
    )
    assert [lk.raw_dest for lk in rl1] == ["b.md"] and [lk.raw_dest for lk in rl2] == ["b.md"]
    assert dt_lt2 < 1.00 and ratio_lt < 8.0, f"non-linear lt_gt: dt2={dt_lt2:.4f}s, ratio={ratio_lt:.2f}"


def test_audit_pass23_regressions(tmp_path: Path) -> None:
    """監査第23巡の M23-01（不成立画像開始子の内側リンク無効化を外側へ伝播し、成立画像では遮断維持・償却O(N)維持）を3経路すべてで検証する。"""
    import time

    # 1. 見落とし側: `[![[x]()]](z "[y](b.md)")` で不成立画像が外側 `[` を無効化し `[y](b.md)` を3経路すべてで捕捉する
    body_fail_img = '[![[x]()]](z "[y](b.md)")\n'
    root_fi = _init_proj(tmp_path / "p23_fail_img_in")
    (root_fi / "z").write_text("z\n", encoding="utf-8")
    tb_f = root_fi / "b.md"
    tb_f.write_text("# B\n", encoding="utf-8")
    (root_fi / "a.md").write_text(body_fail_img, encoding="utf-8")
    r_fi, rc_fi = rd.run_retire(root_fi, [tb_f], reasons=["fail_img_in"], date_str="2026-12-28")
    assert rc_fi == 1 and r_fi["status"] == "rejected_dangling_incoming" and tb_f.exists(), r_fi

    root_fs = _init_proj(tmp_path / "p23_fail_img_sg")
    (root_fs / "z").write_text("z\n", encoding="utf-8")
    (root_fs / "b.md").write_text("# B\n", encoding="utf-8")
    ta_f = root_fs / "a.md"
    ta_f.write_text(body_fail_img, encoding="utf-8")
    r_fs, rc_fs = rd.run_retire(root_fs, [ta_f], reasons=["fail_img_sg"], date_str="2026-12-28")
    assert rc_fs == 0 and r_fs["status"] == "committed" and r_fs["preexisting_broken_links"] == [], r_fs
    out_fs = (root_fs / "old" / "2026-12-28-a.md").read_text(encoding="utf-8")
    assert '[![[x]()]](z "[y](../b.md)")' in out_fs, out_fs

    root_fr = _init_proj(tmp_path / "p23_fail_img_rp")
    (root_fr / "z").write_text("z\n", encoding="utf-8")
    ta_fr = root_fr / "a.md"
    ta_fr.write_text("# A\n", encoding="utf-8")
    cand_f_dir = root_fr / ".seihon" / "staging" / "tx-20261228T000000Z-5555eeee"
    cand_f_dir.mkdir(parents=True)
    cand_f = cand_f_dir / "a.md"
    cand_f.write_text('[![[x]()]](z "[y](missing.md)")\n', encoding="utf-8")
    r_fr, rc_fr = rd.run_retire(
        root_fr, [ta_fr], reasons=["fail_img_rp"], replace_with=[cand_f], date_str="2026-12-28"
    )
    assert rc_fr == 1 and r_fr["status"] == "verification_failed" and r_fr["candidate_broken_links"], r_fr

    # 2. 誤検出側: `[![[x]()]](b.md)` および二重不成立画像 `[![![[x]()]]](b.md)` では `b.md` をリンク扱いしない（3経路）
    for tag_rev, body_rev in (("single_fail_img", "[![[x]()]](b.md)\n"), ("double_fail_img", "[![![[x]()]]](b.md)\n")):
        root_ri = _init_proj(tmp_path / f"p23_rev_in_{tag_rev}")
        tb_r = root_ri / "b.md"
        tb_r.write_text("# B\n", encoding="utf-8")
        (root_ri / "a.md").write_text(body_rev, encoding="utf-8")
        r_ri, rc_ri = rd.run_retire(root_ri, [tb_r], reasons=[tag_rev], date_str="2026-12-28")
        assert rc_ri == 0 and r_ri["status"] == "committed", f"in {tag_rev}: {r_ri}"

        root_rs = _init_proj(tmp_path / f"p23_rev_sg_{tag_rev}")
        (root_rs / "b.md").write_text("# B\n", encoding="utf-8")
        ta_r = root_rs / "a.md"
        ta_r.write_text(body_rev, encoding="utf-8")
        r_rs, rc_rs = rd.run_retire(root_rs, [ta_r], reasons=[tag_rev], date_str="2026-12-28")
        assert rc_rs == 0 and r_rs["status"] == "committed" and r_rs["rewritten_links"] == [], f"sg {tag_rev}: {r_rs}"
        assert body_rev.strip() in (root_rs / "old" / "2026-12-28-a.md").read_text(encoding="utf-8")

        root_rr = _init_proj(tmp_path / f"p23_rev_rp_{tag_rev}")
        ta_rr = root_rr / "a.md"
        ta_rr.write_text("# A\n", encoding="utf-8")
        cand_r_dir = root_rr / ".seihon" / "staging" / "tx-20261228T000000Z-6666ffff"
        cand_r_dir.mkdir(parents=True)
        cand_r = cand_r_dir / "a.md"
        cand_r.write_text(body_rev.replace("b.md", "missing.md"), encoding="utf-8")
        r_rr, rc_rr = rd.run_retire(
            root_rr, [ta_rr], reasons=[tag_rev], replace_with=[cand_r], date_str="2026-12-28"
        )
        assert rc_rr == 0 and r_rr["status"] == "committed", f"rp {tag_rev}: {r_rr}"

    # 3. 対照（正常成立画像）: `[![[x]()](z)](b.md)` では画像成立により外側 `b.md` を3経路すべてで捕捉する
    body_ok_img = "[![[x]()](z)](b.md)\n"
    root_oi = _init_proj(tmp_path / "p23_ok_img_in")
    (root_oi / "z").write_text("z\n", encoding="utf-8")
    tb_o = root_oi / "b.md"
    tb_o.write_text("# B\n", encoding="utf-8")
    (root_oi / "a.md").write_text(body_ok_img, encoding="utf-8")
    r_oi, rc_oi = rd.run_retire(root_oi, [tb_o], reasons=["ok_img_in"], date_str="2026-12-28")
    assert rc_oi == 1 and r_oi["status"] == "rejected_dangling_incoming" and tb_o.exists(), r_oi

    root_os = _init_proj(tmp_path / "p23_ok_img_sg")
    (root_os / "z").write_text("z\n", encoding="utf-8")
    (root_os / "b.md").write_text("# B\n", encoding="utf-8")
    ta_o = root_os / "a.md"
    ta_o.write_text(body_ok_img, encoding="utf-8")
    r_os, rc_os = rd.run_retire(root_os, [ta_o], reasons=["ok_img_sg"], date_str="2026-12-28")
    assert rc_os == 0 and r_os["status"] == "committed" and r_os["preexisting_broken_links"] == [], r_os
    assert "[![[x]()](../z)](../b.md)" in (root_os / "old" / "2026-12-28-a.md").read_text(encoding="utf-8")

    # 4. 深い入れ子不成立画像列でも非再帰・償却 O(N) で完了する
    s_deep = "[" * 4000 + "![" * 4000 + "[x]()" + "]" * 8000 + "(b.md)"
    dt_deep, deep_links = _measure_cpu_median(lambda: rd.extract_markdown_links(s_deep))
    assert deep_links == [] and dt_deep < 0.50, f"links={deep_links}, dt={dt_deep:.4f}s"


def test_audit_pass24_regressions(tmp_path: Path) -> None:
    """監査第24巡の M24-01（水平線とリスト開始子の判定順序優先・引用/リスト内含む）および空リスト最大1空行終了を3経路すべてで検証する。"""
    # 1. 見落とし側（水平線優先により後続4空白フェンスがインデントコードとなり、次行の正規リンク `[x](b.md)` を3経路すべてで捕捉する）
    positive_cases = (
        ("top_dash_hr", "- --\n    ~~~\n  [x](b.md)\n"),
        ("top_star_hr", "* **\n    ~~~\n  [x](b.md)\n"),
        ("bq_dash_hr", "> - --\n>     ~~~\n>   [x](b.md)\n"),
        ("list_dash_hr", "- a\n  - --\n      ~~~\n    [x](b.md)\n"),
        ("list_item_star_hr", "- * * *\n      ~~~\n    [x](b.md)\n"),
        ("list_bq_hr", "- > a\n  > - --\n  >     ~~~\n  >   [x](b.md)\n"),
    )
    for tag, body in positive_cases:
        root_in = _init_proj(tmp_path / f"p24_pos_in_{tag}")
        tb = root_in / "b.md"
        tb.write_text("# B\n", encoding="utf-8")
        (root_in / "a.md").write_text(body, encoding="utf-8")
        r_in, rc_in = rd.run_retire(root_in, [tb], reasons=[tag], date_str="2026-12-28")
        assert rc_in == 1 and r_in["status"] == "rejected_dangling_incoming" and tb.exists(), f"in {tag}: {r_in}"

        root_sg = _init_proj(tmp_path / f"p24_pos_sg_{tag}")
        (root_sg / "b.md").write_text("# B\n", encoding="utf-8")
        ta = root_sg / "a.md"
        ta.write_text(body, encoding="utf-8")
        r_sg, rc_sg = rd.run_retire(root_sg, [ta], reasons=[tag], date_str="2026-12-28")
        assert rc_sg == 0 and r_sg["status"] == "committed" and r_sg["preexisting_broken_links"] == [], f"sg {tag}: {r_sg}"
        assert "[x](../b.md)" in (root_sg / "old" / "2026-12-28-a.md").read_text(encoding="utf-8"), tag

        root_rp = _init_proj(tmp_path / f"p24_pos_rp_{tag}")
        ta_r = root_rp / "a.md"
        ta_r.write_text("# A\n", encoding="utf-8")
        cand_dir = root_rp / ".seihon" / "staging" / f"tx-20261228T000000Z-p24p{tag[:4]}"
        cand_dir.mkdir(parents=True)
        cand = cand_dir / "a.md"
        cand.write_text(body.replace("b.md", "missing.md"), encoding="utf-8")
        r_rp, rc_rp = rd.run_retire(
            root_rp, [ta_r], reasons=[tag], replace_with=[cand], date_str="2026-12-28"
        )
        assert rc_rp == 1 and r_rp["status"] == "verification_failed" and r_rp["candidate_broken_links"], f"rp {tag}: {r_rp}"

    # 2. 誤検出側（水平線後の4空白インデントコードおよび空リスト2空行後のフェンス内 `[x](b.md)` を3経路すべてでリンク扱いしない）
    negative_cases = (
        ("top_dash_hr_code", "- - -\n    [x](b.md)\n"),
        ("top_star_hr_code", "* * *\n    [x](b.md)\n"),
        ("tab_dash_hr_code", "-\t-\t-\n    [x](b.md)\n"),
        ("bq_hr_code", "> - - -\n>     [x](b.md)\n"),
        ("list_hr_code", "- a\n  - - -\n      [x](b.md)\n"),
        ("para_hr_code", "foo\n- - -\n    [x](b.md)\n"),
        ("empty_list_blank_fence", "-\n\n  ~~~\n[x](b.md)\n"),
        ("empty_list_blank_code", "-\n\n    [x](b.md)\n"),
    )
    for tag, body in negative_cases:
        root_in = _init_proj(tmp_path / f"p24_neg_in_{tag}")
        tb = root_in / "b.md"
        tb.write_text("# B\n", encoding="utf-8")
        (root_in / "a.md").write_text(body, encoding="utf-8")
        r_in, rc_in = rd.run_retire(root_in, [tb], reasons=[tag], date_str="2026-12-28")
        assert rc_in == 0 and r_in["status"] == "committed", f"in {tag}: {r_in}"

        root_sg = _init_proj(tmp_path / f"p24_neg_sg_{tag}")
        (root_sg / "b.md").write_text("# B\n", encoding="utf-8")
        ta = root_sg / "a.md"
        ta.write_text(body, encoding="utf-8")
        r_sg, rc_sg = rd.run_retire(root_sg, [ta], reasons=[tag], date_str="2026-12-28")
        assert rc_sg == 0 and r_sg["status"] == "committed" and r_sg["rewritten_links"] == [], f"sg {tag}: {r_sg}"
        assert "[x](b.md)" in (root_sg / "old" / "2026-12-28-a.md").read_text(encoding="utf-8"), tag

        root_rp = _init_proj(tmp_path / f"p24_neg_rp_{tag}")
        ta_r = root_rp / "a.md"
        ta_r.write_text("# A\n", encoding="utf-8")
        cand_dir = root_rp / ".seihon" / "staging" / f"tx-20261228T000000Z-p24n{tag[:4]}"
        cand_dir.mkdir(parents=True)
        cand = cand_dir / "a.md"
        cand.write_text(body.replace("b.md", "missing.md"), encoding="utf-8")
        r_rp, rc_rp = rd.run_retire(
            root_rp, [ta_r], reasons=[tag], replace_with=[cand], date_str="2026-12-28"
        )
        assert rc_rp == 0 and r_rp["status"] == "committed", f"rp {tag}: {r_rp}"



def test_audit_pass25_regressions(tmp_path: Path) -> None:
    """監査第25巡の全2件（M25-01 非ASCII数字の順序付きリスト誤認解消・HTML Type7属性値、N25-01 `- ` / `* ` 反復の線形時間化）を検証する。"""
    import statistics
    import time

    # 1. M25-01 見落とし側: 全角数字・アラビアインド数字の行は順序付きリストではないため、後続 `[x](b.md)` を3経路すべてで捕捉する
    pos_cases = (
        ("fullwidth_fence_not_list", "１. ~~~\n   [x](b.md)\n"),
        ("arabic_indic_fence_not_list", "١. ~~~\n   [x](b.md)\n"),
        ("ascii_list_para_cont_ctrl", "1. a\n\n    [x](b.md)\n"),
    )
    for tag, body in pos_cases:
        root_in = _init_proj(tmp_path / f"p25_pos_in_{tag}")
        tb = root_in / "b.md"
        tb.write_text("# B\n", encoding="utf-8")
        (root_in / "a.md").write_text(body, encoding="utf-8")
        r_in, rc_in = rd.run_retire(root_in, [tb], reasons=[tag], date_str="2026-12-28")
        assert rc_in == 1 and r_in["status"] == "rejected_dangling_incoming" and tb.exists(), f"in {tag}: {r_in}"

        root_sg = _init_proj(tmp_path / f"p25_pos_sg_{tag}")
        (root_sg / "b.md").write_text("# B\n", encoding="utf-8")
        ta = root_sg / "a.md"
        ta.write_text(body, encoding="utf-8")
        r_sg, rc_sg = rd.run_retire(root_sg, [ta], reasons=[tag], date_str="2026-12-28")
        assert rc_sg == 0 and r_sg["status"] == "committed" and r_sg["preexisting_broken_links"] == [], f"sg {tag}: {r_sg}"
        assert "[x](../b.md)" in (root_sg / "old" / "2026-12-28-a.md").read_text(encoding="utf-8"), tag

        root_rp = _init_proj(tmp_path / f"p25_pos_rp_{tag}")
        ta_r = root_rp / "a.md"
        ta_r.write_text("# A\n", encoding="utf-8")
        cand_dir = root_rp / ".seihon" / "staging" / f"tx-20261228T000000Z-p25p{tag[:4]}"
        cand_dir.mkdir(parents=True)
        cand = cand_dir / "a.md"
        cand.write_text(body.replace("b.md", "missing.md"), encoding="utf-8")
        r_rp, rc_rp = rd.run_retire(
            root_rp, [ta_r], reasons=[tag], replace_with=[cand], date_str="2026-12-28"
        )
        assert rc_rp == 1 and r_rp["status"] == "verification_failed" and r_rp["candidate_broken_links"], f"rp {tag}: {r_rp}"

    # 2. M25-01 誤検出側＆対照: 全角/アラビアインド数字の空行後4空白コード・ASCII順序付きリスト内フェンス・Type7全角空白属性値をリンク扱いしない（3経路）
    neg_cases = (
        ("fullwidth_code_block", "１. a\n\n    [x](b.md)\n"),
        ("arabic_indic_code_block", "١. a\n\n    [x](b.md)\n"),
        ("ascii_list_fence_ctrl", "1. ~~~\n   [x](b.md)\n"),
        ("html_t7_fullwidth_attr", "<span data=a\u3000b>\n[x](b.md)\n"),
    )
    for tag, body in neg_cases:
        root_in = _init_proj(tmp_path / f"p25_neg_in_{tag}")
        tb = root_in / "b.md"
        tb.write_text("# B\n", encoding="utf-8")
        (root_in / "a.md").write_text(body, encoding="utf-8")
        r_in, rc_in = rd.run_retire(root_in, [tb], reasons=[tag], date_str="2026-12-28")
        assert rc_in == 0 and r_in["status"] == "committed", f"in {tag}: {r_in}"

        root_sg = _init_proj(tmp_path / f"p25_neg_sg_{tag}")
        (root_sg / "b.md").write_text("# B\n", encoding="utf-8")
        ta = root_sg / "a.md"
        ta.write_text(body, encoding="utf-8")
        r_sg, rc_sg = rd.run_retire(root_sg, [ta], reasons=[tag], date_str="2026-12-28")
        assert rc_sg == 0 and r_sg["status"] == "committed" and r_sg["rewritten_links"] == [], f"sg {tag}: {r_sg}"
        assert "[x](b.md)" in (root_sg / "old" / "2026-12-28-a.md").read_text(encoding="utf-8"), tag

        root_rp = _init_proj(tmp_path / f"p25_neg_rp_{tag}")
        ta_r = root_rp / "a.md"
        ta_r.write_text("# A\n", encoding="utf-8")
        cand_dir = root_rp / ".seihon" / "staging" / f"tx-20261228T000000Z-p25n{tag[:4]}"
        cand_dir.mkdir(parents=True)
        cand = cand_dir / "a.md"
        cand.write_text(body.replace("b.md", "missing.md"), encoding="utf-8")
        r_rp, rc_rp = rd.run_retire(
            root_rp, [ta_r], reasons=[tag], replace_with=[cand], date_str="2026-12-28"
        )
        assert rc_rp == 0 and r_rp["status"] == "committed", f"rp {tag}: {r_rp}"


    # 3. N25-01: `- `・`* `・`> ` の長い反復で O(N) 線形時間を維持する（交互5回計測の最小比率で検証）
    for marker in ("- ", "* ", "> "):
        s_1k = marker * 1000 + "[x](b.md)"
        s_8k = marker * 8000 + "[x](b.md)"
        dt_8k, ratio_m, r1k, r8k = _measure_cpu_ratio(
            lambda s=s_1k: rd.extract_markdown_links(s),
            lambda s=s_8k: rd.extract_markdown_links(s),
        )
        assert [lk.raw_dest for lk in r1k] == ["b.md"], marker
        assert [lk.raw_dest for lk in r8k] == ["b.md"], marker
        assert dt_8k < 0.35 and ratio_m < 16.0, (
            f"non-linear {marker!r}: dt_8k={dt_8k:.4f}s, ratio={ratio_m:.2f}"
        )


def test_audit_pass26_regressions(tmp_path: Path) -> None:
    """監査第26巡の全2件（M26-01 HTMLブロック判定への re.ASCII 付与、M26-02 ゼロ埋め開始番号1の段落中断数値比較）を全3経路で検証する。"""
    # 1. リンク捕捉側（M26-01: 非ASCII大文字小文字折り畳み文字を含む偽HTMLタグ行の後続リンク、M26-02: 02./0./10桁0000000001. は段落を中断しないため後続リンク成立）
    pos_cases = (
        ("kelvin_tag", "<\u212a>\n[x](b.md)\n"),
        ("long_s_attr", "<span \u017f=x>\n[x](b.md)\n"),
        ("turkish_dotted_i_tag", "<\u0130>\n[x](b.md)\n"),
        ("dotless_i_attr", "<span \u0131=x>\n[x](b.md)\n"),
        ("long_s_type6_section", "<\u017fection>\n[x](b.md)\n"),
        ("long_s_type1_script", "<\u017fcript>\n[x](b.md)\n</script>\n"),
        ("ord_02_no_interrupt", "p\n02. ~~~\n    [x](b.md)\n"),
        ("ord_0_no_interrupt", "p\n0. ~~~\n    [x](b.md)\n"),
        ("ord_10digits_no_interrupt", "p\n0000000001. ~~~\n    [x](b.md)\n"),
    )
    for tag, body in pos_cases:
        root_in = _init_proj(tmp_path / f"p26_pos_in_{tag}")
        tb = root_in / "b.md"
        tb.write_text("# B\n", encoding="utf-8")
        (root_in / "a.md").write_text(body, encoding="utf-8")
        r_in, rc_in = rd.run_retire(root_in, [tb], reasons=[tag], date_str="2026-12-28")
        assert rc_in == 1 and r_in["status"] == "rejected_dangling_incoming" and tb.exists(), f"in {tag}: {r_in}"

        root_sg = _init_proj(tmp_path / f"p26_pos_sg_{tag}")
        (root_sg / "b.md").write_text("# B\n", encoding="utf-8")
        ta = root_sg / "a.md"
        ta.write_text(body, encoding="utf-8")
        r_sg, rc_sg = rd.run_retire(root_sg, [ta], reasons=[tag], date_str="2026-12-28")
        assert rc_sg == 0 and r_sg["status"] == "committed" and r_sg["preexisting_broken_links"] == [], f"sg {tag}: {r_sg}"
        assert "[x](../b.md)" in (root_sg / "old" / "2026-12-28-a.md").read_text(encoding="utf-8"), tag

        root_rp = _init_proj(tmp_path / f"p26_pos_rp_{tag}")
        ta_r = root_rp / "a.md"
        ta_r.write_text("# A\n", encoding="utf-8")
        cand_dir = root_rp / ".seihon" / "staging" / f"tx-20261228T000000Z-p26p{tag[:4]}"
        cand_dir.mkdir(parents=True)
        cand = cand_dir / "a.md"
        cand.write_text(body.replace("b.md", "missing.md"), encoding="utf-8")
        r_rp, rc_rp = rd.run_retire(
            root_rp, [ta_r], reasons=[tag], replace_with=[cand], date_str="2026-12-28"
        )
        assert rc_rp == 1 and r_rp["status"] == "verification_failed" and r_rp["candidate_broken_links"], f"rp {tag}: {r_rp}"

    # 2. 非リンク保護側（M26-01: 正規ASCII HTMLブロック・偽Type1終了タグはブロックを閉じない、M26-02: 01.・000000001)・1. は段落を中断しリスト内フェンスを保護する）
    neg_cases = (
        ("ascii_type7_ctrl", "<span data=x>\n[x](b.md)\n"),
        ("ascii_type6_ctrl", "<section>\n[x](b.md)\n"),
        ("type1_fake_close_long_s", "<script>\n</\u017fcript>\n[x](b.md)\n</script>\n"),
        ("ord_01_interrupt_fence", "p\n01. ~~~\n    [x](b.md)\n"),
        ("ord_9digits_000000001_fence", "p\n000000001) ~~~\n           [x](b.md)\n"),
        ("ord_1_interrupt_fence_ctrl", "p\n1. ~~~\n   [x](b.md)\n"),
    )
    for tag, body in neg_cases:
        root_in = _init_proj(tmp_path / f"p26_neg_in_{tag}")
        tb = root_in / "b.md"
        tb.write_text("# B\n", encoding="utf-8")
        (root_in / "a.md").write_text(body, encoding="utf-8")
        r_in, rc_in = rd.run_retire(root_in, [tb], reasons=[tag], date_str="2026-12-28")
        assert rc_in == 0 and r_in["status"] == "committed", f"in {tag}: {r_in}"

        root_sg = _init_proj(tmp_path / f"p26_neg_sg_{tag}")
        (root_sg / "b.md").write_text("# B\n", encoding="utf-8")
        ta = root_sg / "a.md"
        ta.write_text(body, encoding="utf-8")
        r_sg, rc_sg = rd.run_retire(root_sg, [ta], reasons=[tag], date_str="2026-12-28")
        assert rc_sg == 0 and r_sg["status"] == "committed" and r_sg["rewritten_links"] == [], f"sg {tag}: {r_sg}"
        assert "[x](b.md)" in (root_sg / "old" / "2026-12-28-a.md").read_text(encoding="utf-8"), tag

        root_rp = _init_proj(tmp_path / f"p26_neg_rp_{tag}")
        ta_r = root_rp / "a.md"
        ta_r.write_text("# A\n", encoding="utf-8")
        cand_dir = root_rp / ".seihon" / "staging" / f"tx-20261228T000000Z-p26n{tag[:4]}"
        cand_dir.mkdir(parents=True)
        cand = cand_dir / "a.md"
        cand.write_text(body.replace("b.md", "missing.md"), encoding="utf-8")
        r_rp, rc_rp = rd.run_retire(
            root_rp, [ta_r], reasons=[tag], replace_with=[cand], date_str="2026-12-28"
        )
        assert rc_rp == 0 and r_rp["status"] == "committed", f"rp {tag}: {r_rp}"


def test_audit_pass27_regressions(tmp_path: Path) -> None:
    """監査第27巡の全4件（M27-01 リスト内引用の空行境界、M27-02 SQLドル引用・E'...'文字列、N27-01 Python引数順序/種別、N27-02 制御構文配下Python定義）を検証する。"""
    # 1. M27-01 見落とし側: リスト内引用のフェンス・HTMLブロックが空行で終了し、次の引用内リンク `[x](b.md)` を3経路すべてで捕捉する
    for tag, body in (
        ("list_bq_fence_break", "- > ~~~\n\n  > [x](b.md)\n"),
        ("list_bq_script_break", "- > <script>\n\n  > [x](b.md)\n"),
    ):
        root_in = _init_proj(tmp_path / f"p27_m1_pos_in_{tag}")
        tb = root_in / "b.md"
        tb.write_text("# B\n", encoding="utf-8")
        (root_in / "a.md").write_text(body, encoding="utf-8")
        r_in, rc_in = rd.run_retire(root_in, [tb], reasons=[tag], date_str="2026-12-28")
        assert rc_in == 1 and r_in["status"] == "rejected_dangling_incoming" and tb.exists(), f"in {tag}: {r_in}"

        root_sg = _init_proj(tmp_path / f"p27_m1_pos_sg_{tag}")
        (root_sg / "b.md").write_text("# B\n", encoding="utf-8")
        ta = root_sg / "a.md"
        ta.write_text(body, encoding="utf-8")
        r_sg, rc_sg = rd.run_retire(root_sg, [ta], reasons=[tag], date_str="2026-12-28")
        assert rc_sg == 0 and r_sg["status"] == "committed" and r_sg["preexisting_broken_links"] == [], f"sg {tag}: {r_sg}"
        assert "[x](../b.md)" in (root_sg / "old" / "2026-12-28-a.md").read_text(encoding="utf-8"), tag

        root_rp = _init_proj(tmp_path / f"p27_m1_pos_rp_{tag}")
        ta_r = root_rp / "a.md"
        ta_r.write_text("# A\n", encoding="utf-8")
        cand_dir = root_rp / ".seihon" / "staging" / f"tx-20261228T000000Z-p27p{tag[:4]}"
        cand_dir.mkdir(parents=True)
        cand = cand_dir / "a.md"
        cand.write_text(body.replace("b.md", "missing.md"), encoding="utf-8")
        r_rp, rc_rp = rd.run_retire(
            root_rp, [ta_r], reasons=[tag], replace_with=[cand], date_str="2026-12-28"
        )
        assert rc_rp == 1 and r_rp["status"] == "verification_failed" and r_rp["candidate_broken_links"], f"rp {tag}: {r_rp}"

    # 2. M27-01 逆方向（誤検出防止）: 空行後の新引用内フェンスは保護し、3経路すべてでリンク扱いしない
    body_new_fence = "- > ~~~\n\n  > ~~~\n  > [x](b.md)\n"
    root_ni = _init_proj(tmp_path / "p27_m1_neg_in")
    tb_n = root_ni / "b.md"
    tb_n.write_text("# B\n", encoding="utf-8")
    (root_ni / "a.md").write_text(body_new_fence, encoding="utf-8")
    r_ni, rc_ni = rd.run_retire(root_ni, [tb_n], reasons=["new_fence"], date_str="2026-12-28")
    assert rc_ni == 0 and r_ni["status"] == "committed", r_ni

    root_ns = _init_proj(tmp_path / "p27_m1_neg_sg")
    (root_ns / "b.md").write_text("# B\n", encoding="utf-8")
    ta_n = root_ns / "a.md"
    ta_n.write_text(body_new_fence, encoding="utf-8")
    r_ns, rc_ns = rd.run_retire(root_ns, [ta_n], reasons=["new_fence"], date_str="2026-12-28")
    assert rc_ns == 0 and r_ns["status"] == "committed" and r_ns["rewritten_links"] == [], r_ns
    assert "[x](b.md)" in (root_ns / "old" / "2026-12-28-a.md").read_text(encoding="utf-8")

    root_nr = _init_proj(tmp_path / "p27_m1_neg_rp")
    ta_nr = root_nr / "a.md"
    ta_nr.write_text("# A\n", encoding="utf-8")
    cand_n_dir = root_nr / ".seihon" / "staging" / "tx-20261228T000000Z-p27n0001"
    cand_n_dir.mkdir(parents=True)
    cand_n = cand_n_dir / "a.md"
    cand_n.write_text(body_new_fence.replace("b.md", "missing.md"), encoding="utf-8")
    r_nr, rc_nr = rd.run_retire(
        root_nr, [ta_nr], reasons=["new_fence"], replace_with=[cand_n], date_str="2026-12-28"
    )
    assert rc_nr == 0 and r_nr["status"] == "committed", r_nr

    # 4. N27-01 / N27-02: Python 引数の正式順序・種別保持と、制御構文配下の条件付き関数・クラス定義の抽出
    root_py = _init_proj(tmp_path / "p27_n1_n2_py")
    (root_py / "src").mkdir()
    (root_py / "src" / "mod.py").write_text(
        "def f(a: int, /, b: str, *args: float, flag: bool, **kw: object) -> None:\n"
        "    pass\n\n"
        "if True:\n"
        "    def g(*args, flag):\n"
        "        pass\n"
        "    class CondCls:\n"
        "        x: int\n"
        "        def m(self) -> int:\n"
        "            return 1\n",
        encoding="utf-8",
    )
    (root_py / "detail.md").write_text("# Detail\n", encoding="utf-8")
    res_py, rc_py = es.run_reverse(root_py, root_py / "detail.md", "detailed-design-process")
    assert rc_py == 0 and res_py["status"] == "ok", res_py
    py_fns = {f["source"]["symbol"]: f for f in res_py["facts"] if f["category"] == "python_function"}
    py_cls = {f["source"]["symbol"]: f for f in res_py["facts"] if f["category"] == "python_class"}
    assert "f" in py_fns and py_fns["f"]["details"]["conditional"] is False
    assert [(p["name"], p["kind"]) for p in py_fns["f"]["details"]["parameters"]] == [
        ("a", "positional_only"),
        ("b", "positional_or_keyword"),
        ("*args", "var_positional"),
        ("flag", "keyword_only"),
        ("**kw", "var_keyword"),
    ]
    assert "g" in py_fns and py_fns["g"]["details"]["conditional"] is True
    assert [(p["name"], p["kind"]) for p in py_fns["g"]["details"]["parameters"]] == [
        ("*args", "var_positional"),
        ("flag", "keyword_only"),
    ]
    assert "CondCls" in py_cls and py_cls["CondCls"]["details"]["conditional"] is True
    assert "CondCls.m" in py_fns and py_fns["CondCls.m"]["details"]["conditional"] is True


def test_audit_pass40_regressions(tmp_path: Path) -> None:
    """監査第40巡の4件（M37-01/M38-01 setattr別名・**展開辞書更新、M39-01修飾空白・SQLite大小PK、M40-01削除直前着信再検査）を検証する。"""
    import sqlite3

    # 4. M40-01: 事前着信検査後・現行削除直前（before_active_update）に別文書へ着信リンクが追加されたら削除を拒否し原本を保持する
    root_r = _init_proj(tmp_path / "p40_m40_late_incoming")
    a_doc = root_r / "a.md"
    b_doc = root_r / "b.md"
    a_doc.write_text("# A\n", encoding="utf-8")
    b_doc.write_text("# B\n", encoding="utf-8")

    def add_late_link(stage: str, idx: int, _item: dict[str, Any]) -> None:
        if stage == "before_active_update" and idx == 0:
            b_doc.write_text("# B\n\n[x](a.md)\n", encoding="utf-8")

    res_r, rc_r = rd.run_retire(root_r, [a_doc], reasons=["late incoming"], date_str="2026-12-29", fail_hook=add_late_link)
    assert rc_r == 1 and res_r["status"] == "rejected_dangling_incoming", res_r
    assert a_doc.exists(), "a.md must remain intact when late incoming link is detected"
    assert any(x["source"] == "b.md" and x["target"] == "a.md" for x in res_r["dangling_incoming_links"]), res_r
    assert res_r["tx_id"], res_r
    # リンクを解消してから --resume すれば完走できる
    b_doc.write_text("# B\n", encoding="utf-8")
    res_res, rc_res = rd.run_retire_resume(root_r, str(res_r["tx_id"]))
    assert rc_res == 0 and res_res["status"] == "committed" and not a_doc.exists(), res_res

    # --allow-dangling-incoming でも履歴確定後に未記録の新規着信リンクが増えた場合は拒否し原本を保持する
    root_ra = _init_proj(tmp_path / "p40_m40_late_incoming_allowed")
    a_a = root_ra / "a.md"
    b_a = root_ra / "b.md"
    c_a = root_ra / "c.md"
    a_a.write_text("# A\n", encoding="utf-8")
    b_a.write_text("# B\n\n[x](a.md)\n", encoding="utf-8")
    c_a.write_text("# C\n", encoding="utf-8")

    def add_unrecorded_link(stage: str, idx: int, _item: dict[str, Any]) -> None:
        if stage == "before_active_update" and idx == 0:
            c_a.write_text("# C\n\n[y](a.md)\n", encoding="utf-8")

    res_ra, rc_ra = rd.run_retire(
        root_ra,
        [a_a],
        reasons=["allow late"],
        date_str="2026-12-29",
        allow_dangling_incoming=True,
        fail_hook=add_unrecorded_link,
    )
    assert rc_ra == 1 and res_ra["status"] == "rejected_dangling_incoming" and a_a.exists(), res_ra
    res_ab, rc_ab = rd.run_retire_abort(root_ra, str(res_ra["tx_id"]))
    assert rc_ab == 0 and res_ab["status"] == "aborted" and a_a.exists(), res_ab

    # バッチ単独退避で同バッチ内の別文書が対象へリンクしている場合は誤拒否せず完走する
    root_rb = _init_proj(tmp_path / "p40_m40_batch_internal_link")
    ba = root_rb / "a.md"
    bb = root_rb / "b.md"
    ba.write_text("# A\n", encoding="utf-8")
    bb.write_text("# B\n\n[a](a.md)\n", encoding="utf-8")
    res_rb, rc_rb = rd.run_retire(root_rb, [ba, bb], reasons=["b1", "b2"], date_str="2026-12-29")
    assert rc_rb == 0 and res_rb["status"] == "committed" and not ba.exists() and not bb.exists(), res_rb


def test_audit_pass41_regressions(tmp_path: Path) -> None:
    """監査第41巡の4件（M37-01 `__dict__`全体置換、M38-01 `__new__`変更、M40-01 同一行リンク増加、M41-01 変更済ルート関数再import）を検証する。"""
    # 3. M40-01残存: `--allow-dangling-incoming` で同一行の同一リンク先が増えた場合、初回コミット・`--resume` 双方で拒否し原本を保持する
    # 3a: 初回コミット経路
    root_dup1 = _init_proj(tmp_path / "p41_m40_same_line_dup_commit")
    a1 = root_dup1 / "a.md"
    b1 = root_dup1 / "b.md"
    a1.write_text("# A\n", encoding="utf-8")
    b1.write_text("[x](a.md)\n", encoding="utf-8")

    def dup_same_line_commit(stage: str, idx: int, _item: dict[str, Any]) -> None:
        if stage == "before_active_update" and idx == 0:
            b1.write_text("[x](a.md) [y](a.md)\n", encoding="utf-8")

    r_d1, rc_d1 = rd.run_retire(
        root_dup1,
        [a1],
        reasons=["dup"],
        date_str="2026-12-29",
        allow_dangling_incoming=True,
        fail_hook=dup_same_line_commit,
    )
    assert rc_d1 == 1 and r_d1["status"] == "rejected_dangling_incoming" and a1.exists(), r_d1
    assert len(r_d1["dangling_incoming_links"]) == 2, r_d1

    # 3b: `--resume` 経路
    root_dup2 = _init_proj(tmp_path / "p41_m40_same_line_dup_resume")
    a2 = root_dup2 / "a.md"
    b2 = root_dup2 / "b.md"
    a2.write_text("# A\n", encoding="utf-8")
    b2.write_text("[x](a.md)\n", encoding="utf-8")

    def fail_before_unlink(stage: str, idx: int, _item: dict[str, Any]) -> None:
        if stage == "before_active_update" and idx == 0:
            raise OSError("injected failure before unlink")

    r_p, rc_p = rd.run_retire(
        root_dup2,
        [a2],
        reasons=["dup-resume"],
        date_str="2026-12-29",
        allow_dangling_incoming=True,
        fail_hook=fail_before_unlink,
    )
    assert rc_p == 1 and r_p["status"] == "partial_failed" and a2.exists(), r_p
    b2.write_text("[x](a.md) [y](a.md)\n", encoding="utf-8")
    r_d2, rc_d2 = rd.run_retire_resume(root_dup2, str(r_p["tx_id"]))
    assert rc_d2 == 1 and r_d2["status"] == "rejected_dangling_incoming" and a2.exists(), r_d2
    assert len(r_d2["dangling_incoming_links"]) == 2, r_d2


def test_audit_pass43_regressions(tmp_path: Path) -> None:
    """監査第43巡の4件（M38-01 getattr modules、M41-01 getattr patch、M42-01 GENERATED BY/ALWAYS foo、M43-01 引用内参照定義直後の遅延継続着信）を検証する。"""
    import sqlite3

    # 3. M43-01: 引用内の参照定義直後に4空白＋引用記号で続く着信リンクを検出し、空行を挟んだインデントコードは除外する
    for tag, body, expect_reject in (
        ("bq_refdef_indented_bq", "> [id]: b.md\n    > [x](a.md)\n", True),
        ("bq_refdef_title_indented_bq", '> [id]: b.md\n> "title"\n    > [x](a.md)\n', True),
        ("bq_refdef_two_indented_bq", "> [id]: b.md\n    > foo\n    > [x](a.md)\n", True),
        ("bq_refdef_blank_indented_code", "> [id]: b.md\n\n    > [x](a.md)\n", False),
    ):
        root_m = _init_proj(tmp_path / f"p43_m43_{tag}")
        a_doc = root_m / "a.md"
        b_doc = root_m / "b.md"
        a_doc.write_text("# A\n", encoding="utf-8")
        b_doc.write_text(body, encoding="utf-8")
        res_m, rc_m = rd.run_retire(root_m, [a_doc], reasons=[tag], date_str="2026-12-29")
        if expect_reject:
            assert rc_m == 1 and res_m["status"] == "rejected_dangling_incoming" and a_doc.exists(), (tag, res_m)
        else:
            assert rc_m == 0 and res_m["status"] == "committed" and not a_doc.exists(), (tag, res_m)


def test_audit_pass44_regressions(tmp_path: Path) -> None:
    """監査第44巡の4件（M38-01/M41-01 getattr(operator,'attrgetter')、M42-01 GENERATED ALWAYS PRIMARY KEY、M43-01 引用内 ---/- 後の4空白引用継続）を検証する。"""
    import sqlite3

    # 3. M43-01残存: 引用内の `---` や `-` を挟んだ後の4空白＋引用継続行を着信検出・退避先再相対化の双方で捕捉する
    for tag, body in (
        ("bq_ref_hr_4sp_bq", "> [id]: b.md\n> ---\n    > [x](a.md)\n"),
        ("bq_ref_list_4sp_bq", "> [id]: b.md\n> -\n    > [x](a.md)\n"),
        ("bq_hr_4sp_bq", "> ---\n    > [x](a.md)\n"),
    ):
        root_in = _init_proj(tmp_path / f"p44_m43_in_{tag}")
        a_in = root_in / "a.md"
        b_in = root_in / "b.md"
        a_in.write_text("# A\n", encoding="utf-8")
        b_in.write_text(body, encoding="utf-8")
        r_in, rc_in = rd.run_retire(root_in, [a_in], reasons=[tag], date_str="2026-12-29")
        assert rc_in == 1 and r_in["status"] == "rejected_dangling_incoming" and a_in.exists(), (tag, r_in)

        root_rw = _init_proj(tmp_path / f"p44_m43_rw_{tag}")
        (root_rw / "a.md").write_text("# A\n", encoding="utf-8")
        b_rw = root_rw / "b.md"
        b_rw.write_text(body, encoding="utf-8")
        r_rw, rc_rw = rd.run_retire(root_rw, [b_rw], reasons=[tag], date_str="2026-12-29")
        assert rc_rw == 0 and r_rw["status"] == "committed", (tag, r_rw)
        ret_text = (root_rw / "old" / "2026-12-29-b.md").read_text(encoding="utf-8")
        assert "    > [x](../a.md)" in ret_text, (tag, ret_text)


def test_audit_pass45_regressions(tmp_path: Path) -> None:
    """監査第45巡の4件（M45-01/M45-02 __getattribute__経由改変、M45-03 GENERATED ALWAYS反復・コメント介在、M45-04 引用内フェンス4空白継続保護）を検証する。"""
    import sqlite3

    # 3. M45-04: 引用内コードフェンス・HTML ブロック内の4空白＋引用継続行をリンク扱いせず保護する
    for tag, body in (
        ("bq_fence_4sp", "> ~~~\n    > [x](a.md)\n> ~~~\n"),
        ("bq_ref_fence_4sp", "> [id]: b.md\n> ~~~\n    > [x](a.md)\n> ~~~\n"),
        ("bq_html_4sp", "> <script>\n    > [x](a.md)\n> </script>\n"),
    ):
        root_f1 = _init_proj(tmp_path / f"p45_m45_in_{tag}")
        a_f1 = root_f1 / "a.md"
        a_f1.write_text("# A\n", encoding="utf-8")
        (root_f1 / "b.md").write_text(body, encoding="utf-8")
        r_f1, rc_f1 = rd.run_retire(root_f1, [a_f1], reasons=[tag], date_str="2026-12-29")
        assert rc_f1 == 0 and r_f1["status"] == "committed" and not a_f1.exists(), (tag, r_f1)

        root_f2 = _init_proj(tmp_path / f"p45_m45_rw_{tag}")
        (root_f2 / "a.md").write_text("# A\n", encoding="utf-8")
        b_f2 = root_f2 / "b.md"
        b_f2.write_text(body, encoding="utf-8")
        r_f2, rc_f2 = rd.run_retire(root_f2, [b_f2], reasons=[tag], date_str="2026-12-29")
        assert rc_f2 == 0 and r_f2["status"] == "committed", (tag, r_f2)
        ret_f2 = (root_f2 / "old" / "2026-12-29-b.md").read_text(encoding="utf-8")
        assert "    > [x](a.md)" in ret_f2, (tag, ret_f2)


def test_audit_pass48_regressions(tmp_path: Path) -> None:
    """監査第48巡の3件（M47-01 動的属性名 `getattr(os, k).modules`、M48-01 リスト境界越え参照定義誤認、M48-02 2語型名コメント `INTEGER /*c*/ ALWAYS`）を検証する。"""
    import sqlite3

    # 2. M48-01: リスト項目境界を越えて次項目を参照定義の宛先へ取り込まない（着信拒否と再相対化の双方を保護）
    for tag, body, expect_rewritten in (
        ("list_next_item", "- [ref]:\n- [read](a.md)\n", "- [read](../a.md)"),
        ("top_ref_then_list", "[ref]:\n- [read](a.md)\n", "- [read](../a.md)"),
        ("bq_ref_then_list", "> [ref]:\n> - [read](a.md)\n", "> - [read](../a.md)"),
    ):
        root_l1 = _init_proj(tmp_path / f"p48_m48_in_{tag}")
        la = root_l1 / "a.md"
        la.write_text("# A\n", encoding="utf-8")
        (root_l1 / "b.md").write_text(body, encoding="utf-8")
        r_l1, rc_l1 = rd.run_retire(root_l1, [la], reasons=[tag], date_str="2026-12-29")
        assert rc_l1 == 1 and r_l1["status"] == "rejected_dangling_incoming" and la.exists(), (tag, r_l1)

        root_l2 = _init_proj(tmp_path / f"p48_m48_rw_{tag}")
        (root_l2 / "a.md").write_text("# A\n", encoding="utf-8")
        lb = root_l2 / "b.md"
        lb.write_text(body, encoding="utf-8")
        r_l2, rc_l2 = rd.run_retire(root_l2, [lb], reasons=[tag], date_str="2026-12-29")
        assert rc_l2 == 0 and r_l2["status"] == "committed", (tag, r_l2)
        ret_l2 = (root_l2 / "old" / "2026-12-29-b.md").read_text(encoding="utf-8")
        assert expect_rewritten in ret_l2 and "[read]%28" not in ret_l2, (tag, ret_l2)

def test_audit_pass49_regressions(tmp_path: Path) -> None:
    """監査第49巡の3件（M48-01 非1開始順序付きマーカーの参照定義誤吸収、M48-02 SQLite `sqlite3AddColumnType`/`sqlite3Dequote` 完全一致、M49-01 ローカル同名モジュールによる遮蔽）を検証する。"""
    import sqlite3

    # 1. M48-01残存: 非1開始の順序付きマーカー（`2.`/`0.`/`2)`・引用内・リスト内・インデント付き）で着信リンク検出と自動再相対化が崩れないこと
    for tag, body, expect_rewritten in (
        ("top_2dot", "[ref]:\n2. [read](a.md)\n", "2. [read](../a.md)"),
        ("top_indented_2dot", "[ref]:\n   2. [read](a.md)\n", "   2. [read](../a.md)"),
        ("top_2rparen", "[ref]:\n2) [read](a.md)\n", "2) [read](../a.md)"),
        ("top_0dot", "[ref]:\n0. [read](a.md)\n", "0. [read](../a.md)"),
        ("bq_2dot", "> [ref]:\n> 2. [read](a.md)\n", "> 2. [read](../a.md)"),
        ("bq_indented_2dot", "> [ref]:\n>   2. [read](a.md)\n", ">   2. [read](../a.md)"),
        ("list_indented_2dot", "- [ref]:\n  2. [read](a.md)\n", "  2. [read](../a.md)"),
    ):
        root_in = _init_proj(tmp_path / f"p49_m48_01_in_{tag}")
        a_doc = root_in / "a.md"
        a_doc.write_text("# A\n", encoding="utf-8")
        (root_in / "b.md").write_text(body, encoding="utf-8")
        r_in, rc_in = rd.run_retire(root_in, [a_doc], reasons=[tag], date_str="2026-12-29")
        assert rc_in == 1 and r_in["status"] == "rejected_dangling_incoming" and a_doc.exists(), (tag, r_in)

        root_rw = _init_proj(tmp_path / f"p49_m48_01_rw_{tag}")
        (root_rw / "a.md").write_text("# A\n", encoding="utf-8")
        b_doc = root_rw / "b.md"
        b_doc.write_text(body, encoding="utf-8")
        r_rw, rc_rw = rd.run_retire(root_rw, [b_doc], reasons=[tag], date_str="2026-12-29")
        assert rc_rw == 0 and r_rw["status"] == "committed", (tag, r_rw)
        ret_text = (root_rw / "old" / "2026-12-29-b.md").read_text(encoding="utf-8")
        assert expect_rewritten in ret_text and "[read]%28" not in ret_text, (tag, ret_text)

def test_audit_pass52_regressions(tmp_path: Path) -> None:
    """監査第52巡の2件（M52-01 依存モジュールのファイル配置による偽ルート確定、M52-02 Python PEP 263 文字コード宣言の反映）を検証する。"""
    # 2. M52-02: PEP 263 文字コード宣言を CPython `compile` と一致させる（latin-1 宣言下の UTF-8 バイト列は `/cafÃ©`、BOM衝突・未知宣言は error）
    raw_latin1_utf8 = (
        "# coding: latin-1\n"
        "from flask import Flask\n"
        "app = Flask(__name__)\n"
        '@app.get("/café")\n'
        "def x(): pass\n"
    ).encode("utf-8")
    # CPython 実機 `compile` で真値を取得して照合する
    co = compile(raw_latin1_utf8, "app.py", "exec")
    compiled_route = next(c for c in co.co_consts if isinstance(c, str) and c.startswith("/caf"))
    assert compiled_route == "/cafÃ©"

    root_enc = _init_proj(tmp_path / "p52_m52_02_latin1")
    (root_enc / "src").mkdir()
    (root_enc / "src" / "app.py").write_bytes(raw_latin1_utf8)
    (root_enc / "a.md").write_text("# A\n", encoding="utf-8")
    res_enc, rc_enc = es.run_reverse(root_enc, root_enc / "a.md", "detailed-design-process")
    assert rc_enc == 0 and res_enc["status"] == "ok" and res_enc["diagnostics"] == [], res_enc
    syms_enc = {f["source"]["symbol"]: f for f in res_enc["facts"] if f["provenance"] == "observed_from_code"}
    assert syms_enc["x"]["details"]["routes"] == [{"method": "GET", "path": compiled_route}]

    # BOM + latin-1 衝突および未知エンコーディング宣言は python_parse_error（exit 1 / inconsistent）で確定を抑止する
    for tag, bad_bytes in (
        ("bom_latin1_conflict", "\ufeff# coding: latin-1\nfrom flask import Flask\napp = Flask(__name__)\n@app.get('/x')\ndef x(): pass\n".encode("utf-8")),
        ("unknown_coding", "# coding: nonexistent-enc-xyz\nfrom flask import Flask\napp = Flask(__name__)\n@app.get('/x')\ndef x(): pass\n".encode("utf-8")),
    ):
        root_bad = _init_proj(tmp_path / f"p52_m52_02_{tag}")
        (root_bad / "src").mkdir()
        (root_bad / "src" / "app.py").write_bytes(bad_bytes)
        (root_bad / "a.md").write_text("# A\n", encoding="utf-8")
        res_bad, rc_bad = es.run_reverse(root_bad, root_bad / "a.md", "detailed-design-process")
        assert rc_bad == 1 and res_bad["status"] == "inconsistent", (tag, rc_bad, res_bad)
        assert any(d["code"] in ("python_parse_error", "unparseable_linked_code") for d in res_bad["diagnostics"]), (tag, res_bad)

    # 正常な UTF-8（`# coding: utf-8` および BOM 付き）は `/café` を維持する
    root_utf8 = _init_proj(tmp_path / "p52_m52_02_utf8_ok")
    (root_utf8 / "src").mkdir()
    (root_utf8 / "src" / "app.py").write_bytes(
        "\ufeff# coding: utf-8\nfrom flask import Flask\napp = Flask(__name__)\n@app.get('/café')\ndef x(): pass\n".encode("utf-8")
    )
    (root_utf8 / "a.md").write_text("# A\n", encoding="utf-8")
    res_u8, rc_u8 = es.run_reverse(root_utf8, root_utf8 / "a.md", "detailed-design-process")
    assert rc_u8 == 0 and res_u8["status"] == "ok", res_u8
    syms_u8 = {f["source"]["symbol"]: f for f in res_u8["facts"] if f["provenance"] == "observed_from_code"}
    assert syms_u8["x"]["details"]["routes"] == [{"method": "GET", "path": "/café"}]


def test_audit_pass53_regressions(tmp_path: Path) -> None:
    """監査第53巡の3件（M52-01残存 Path.open/別名/lambda/デコレータ経由コピー、M53-01 コンパイル不能Python、m53-01 data-design節一覧）を検証する。"""
    # 2. M53-01: コンパイル不能な Python（トップレベル return / break / 重複引数 / 無効 nonlocal）からルートを確定せず inconsistent を返す
    for tag, bad_code in (
        ("top_return", "from flask import Flask\napp = Flask(__name__)\n@app.get('/x')\ndef x(): pass\nreturn 1\n"),
        ("top_break", "from flask import Flask\napp = Flask(__name__)\n@app.get('/x')\ndef x(): pass\nbreak\n"),
        ("dup_arg", "from flask import Flask\napp = Flask(__name__)\n@app.get('/x')\ndef x(a, a): pass\n"),
        ("bad_nonlocal", "from flask import Flask\napp = Flask(__name__)\n@app.get('/x')\ndef x():\n    nonlocal missing\n    missing = 1\n"),
    ):
        root_c = _init_proj(tmp_path / f"p53_m53_{tag}")
        (root_c / "src").mkdir()
        (root_c / "src" / "app.py").write_text(bad_code, encoding="utf-8")
        (root_c / "a.md").write_text("# A\n", encoding="utf-8")
        res_c, rc_c = es.run_reverse(root_c, root_c / "a.md", "detailed-design-process")
        assert rc_c == 1 and res_c["status"] == "inconsistent", (tag, rc_c, res_c)
        assert not any(f["category"] == "python_route" for f in res_c["facts"]), (tag, res_c)
        assert any(d["code"] in ("python_parse_error", "unparseable_linked_code") for d in res_c["diagnostics"]), (tag, res_c)

    # 3. m53-01: `data-design` の `target_sections` が共通仕様§5と一致すること
    root_dd = _init_proj(tmp_path / "p53_data_design_sections")
    (root_dd / "a.md").write_text("# データ設計\n", encoding="utf-8")
    res_dd, rc_dd = es.run_reverse(root_dd, root_dd / "a.md", "data-design")
    assert rc_dd == 0 and res_dd["status"] == "ok", res_dd
    assert res_dd["target_sections"] == ["論理ER", "エンティティ構成", "トレーサビリティ"]
# ---------------------------------------------------------------------------
# ADR-0005: 3層境界・4種一次データ証拠束（code_excerpt / git_history / --context-log / llm_handoff）
# ---------------------------------------------------------------------------


def test_adr0005_code_excerpt_sql_and_multilang_bounded(tmp_path: Path) -> None:
    """SQL含む全非Pythonコードが検証済み上限付き生抜粋（code_excerpt）で出力されることを検証する。"""
    import hashlib

    root = _init_proj(tmp_path / "adr5_excerpt")
    (root / "docs").mkdir()
    (root / "db").mkdir()
    (root / "src").mkdir()
    spec = root / "docs" / "detail.md"
    spec.write_text("# Detail\n\n## DD-01\n\n## DD-02\n", encoding="utf-8")

    sql_body = (
        "-- @seihon-file: DD-01\n"
        "CREATE TABLE users (id BIGINT PRIMARY KEY, email TEXT UNIQUE NOT NULL);\n"
        "CREATE INDEX idx_users_lower_email ON users (lower(email));\n"
    )
    sql_path = root / "db" / "001_users.sql"
    sql_path.write_text(sql_body, encoding="utf-8")

    ts_body = (
        "// @seihon-start: DD-02\n"
        "export interface Order { id: string; total: number; }\n"
        "export async function submitOrder(o: Order): Promise<void> {}\n"
        "// @seihon-end: DD-02\n"
        "export function helperOutside(): number { return 42; }\n"
    )
    ts_path = root / "src" / "order.ts"
    ts_path.write_text(ts_body, encoding="utf-8")

    # 250行超・日本語含む大きい Rust ファイルの切り詰め境界検証
    big_lines = ["// @seihon-file: DD-02"] + [f"pub fn f_{i}() -> &'static str {{ \"項目{i}\" }}" for i in range(250)]
    rs_path = root / "src" / "big.rs"
    rs_path.write_text("\n".join(big_lines) + "\n", encoding="utf-8")

    res, rc = es.run_reverse(root, spec, "detailed-design-data")
    assert rc == 0 and res["status"] == "ok", res
    assert res["mode"] == "code_and_req"

    excerpts = {f["source"]["path"]: f for f in res["facts"] if f["category"] == "code_excerpt"}
    assert set(excerpts.keys()) == {"db/001_users.sql", "src/order.ts", "src/big.rs"}

    sql_f = excerpts["db/001_users.sql"]
    assert sql_f["provenance"] == "observed_from_code"
    assert sql_f["details"]["language"] == "sql"
    assert sql_f["details"]["parse_mode"] == "verified_raw_excerpt"
    assert sql_f["details"]["sha256"] == hashlib.sha256(sql_path.read_bytes()).hexdigest()
    assert sql_f["details"]["truncated"] is False
    assert "CREATE INDEX idx_users_lower_email" in sql_f["details"]["excerpt"]
    assert sql_f["linked_ids"] == ["DD-01"]

    ts_f = excerpts["src/order.ts"]
    assert ts_f["details"]["language"] == "typescript"
    assert ts_f["details"]["scope"] == "range"
    assert "submitOrder" in ts_f["details"]["excerpt"]
    assert "helperOutside" not in ts_f["details"]["excerpt"]
    assert ts_f["linked_ids"] == ["DD-02"]

    rs_f = excerpts["src/big.rs"]
    assert rs_f["details"]["language"] == "rust"
    assert rs_f["details"]["truncated"] is True
    assert len(rs_f["details"]["excerpt"].splitlines()) <= es.MAX_EXCERPT_LINES
    assert len(rs_f["details"]["excerpt"].encode("utf-8")) <= es.MAX_EXCERPT_BYTES


def test_adr0005_python_static_ast_no_dynamic_suppression(tmp_path: Path) -> None:
    """setattr・importlib・pkgutil を使う通常の FastAPI アプリでルート抽出が抑止されないことを検証する。"""
    root = _init_proj(tmp_path / "adr5_py")
    (root / "docs").mkdir()
    (root / "src").mkdir()
    spec = root / "docs" / "api.md"
    spec.write_text("# API\n\n## API-01\n", encoding="utf-8")

    (root / "src" / "app.py").write_text(
        "# @seihon-file: API-01\n"
        "import importlib\n"
        "import pkgutil\n"
        "from fastapi import FastAPI\n"
        "\n"
        "app = FastAPI()\n"
        "cache = {}\n"
        "\n"
        "def load_plugin(name: str):\n"
        "    mod = importlib.import_module(name)\n"
        "    setattr(mod, 'loaded', True)\n"
        "    return list(pkgutil.iter_modules())\n"
        "\n"
        "@app.get('/health')\n"
        "async def health() -> dict[str, str]:\n"
        "    return {'status': 'ok'}\n"
        "\n"
        "@app.api_route('/items')\n"
        "def items_endpoint():\n"
        "    return []\n",
        encoding="utf-8",
    )
    (root / "src" / "not_router.py").write_text(
        "# @seihon-file: API-01\n"
        "app = {}\n"
        "@app.get('/fake')\n"
        "def not_a_route():\n"
        "    return None\n",
        encoding="utf-8",
    )

    res, rc = es.run_reverse(root, spec, "external-design")
    assert rc == 0 and res["status"] == "ok", res
    by_sym = {f["source"]["symbol"]: f for f in res["facts"] if f["provenance"] == "observed_from_code"}
    assert by_sym["health"]["category"] == "python_route"
    assert by_sym["health"]["details"]["routes"] == [{"method": "GET", "path": "/health"}]
    assert by_sym["health"]["details"]["async"] is True
    assert by_sym["items_endpoint"]["category"] == "python_route"
    assert by_sym["items_endpoint"]["details"]["routes"] == [{"method": None, "path": "/items"}]
    assert by_sym["not_a_route"]["category"] == "python_function"
    assert by_sym["not_a_route"]["details"]["routes"] == []


def test_adr0005_context_log_unlocks_pure_intent_and_security_boundaries(tmp_path: Path) -> None:
    """純粋意図層6種の --context-log 許可・プロジェクト外読取専用・symlink/異常ファイル拒否を検証する。"""
    root = _init_proj(tmp_path / "adr5_ctx")
    (root / "docs").mkdir()
    (root / "notes").mkdir()
    doc = root / "docs" / "decision.md"
    orig_bytes = b"# ADR\n\n## ADR-01\n\n## Context\nInitial.\n"
    doc.write_bytes(orig_bytes)

    inside_log = root / "notes" / "pr-12.md"
    inside_log.write_text("PR #12: タイムアウトを30秒へ短縮する合意。\n", encoding="utf-8")

    outside_dir = tmp_path / "external_logs"
    outside_dir.mkdir()
    outside_log = outside_dir / "session.md"
    outside_log.write_text("設計議論: 同期実行から非同期キューへ移行することを決定。\n", encoding="utf-8")

    # 1. pure_intent 6種は --context-log 明示時のみ mode="context_guided" で成功する
    for dt in ("pr-faq", "rfc", "adr", "user-story", "test-strategy", "implementation-plan"):
        rc, out, _ = _run_cli(
            [
                "reverse",
                str(doc),
                dt,
                "--root",
                str(root),
                "--context-log",
                str(inside_log),
                "--context-log",
                str(outside_log),
                "--context-log",
                str(inside_log),  # 重複は1件へ統合
                "--json",
            ]
        )
        assert rc == 0, (dt, out)
        data = json.loads(out)
        assert data["status"] == "ok" and data["tier"] == "pure_intent" and data["mode"] == "context_guided"
        assert len(data["context_logs"]) == 2
        assert data["context_logs"][0]["path"] == "notes/pr-12.md" and data["context_logs"][0]["within_root"] is True
        assert data["context_logs"][1]["within_root"] is False
        ctx_facts = [f for f in data["facts"] if f["provenance"] == "from_context_log"]
        assert len(ctx_facts) == 2
        ctx_by_path = {f["source"]["path"]: f for f in ctx_facts}
        assert "タイムアウトを30秒" in ctx_by_path["notes/pr-12.md"]["details"]["excerpt"]
        assert "非同期キューへ移行" in ctx_by_path[outside_log.resolve().as_posix()]["details"]["excerpt"]
        assert doc.read_bytes() == orig_bytes

    # 2. symlink / ディレクトリ / 未存在 / 非UTF-8 / 制御文字は終了コード2で拒否
    sym_log = outside_dir / "link.md"
    sym_log.symlink_to(outside_log)
    bad_bin = outside_dir / "bin.dat"
    bad_bin.write_bytes(b"\xff\xfe\x00\x80")

    for bad_arg in (str(sym_log), str(outside_dir), str(outside_dir / "missing.md"), str(bad_bin), "bad\x07log.md"):
        rc_b, _, _ = _run_cli(["reverse", str(doc), "adr", "--root", str(root), "--context-log", bad_arg, "--json"])
        assert rc_b == 2, f"expected exit 2 for {bad_arg!r}, got {rc_b}"


def test_adr0005_git_history_auto_collection_and_nongit_fallback(tmp_path: Path) -> None:
    """実 git リポジトリでの仕様書更新以降の自動 git log/diff 収集と非 git 環境の安全な縮退を検証する。"""
    # 1. 非 git 環境: クラッシュせず available=False
    non_git = _init_proj(tmp_path / "adr5_nongit")
    (non_git / "docs").mkdir()
    doc_ng = non_git / "docs" / "spec.md"
    doc_ng.write_text("# Spec\n", encoding="utf-8")
    res_ng, rc_ng = es.run_reverse(non_git, doc_ng, "external-design")
    assert rc_ng == 0
    assert res_ng["git_history"]["available"] is False
    assert res_ng["git_history"]["reason"] == "not_a_git_repository"

    # 2. 実 git 環境: 仕様書コミット後のコード更新とハイフン始まりパスを安全に収集
    git_root = tmp_path / "adr5_git"
    git_root.mkdir()
    (git_root / ".seihon").mkdir()
    (git_root / "docs").mkdir()
    (git_root / "src").mkdir()

    def _git(*args: str) -> str:
        proc = subprocess.run(
            ["git", "-C", str(git_root), *args],
            capture_output=True,
            text=True,
            check=True,
        )
        return proc.stdout.strip()

    _git("init")
    _git("config", "user.email", "test@example.com")
    _git("config", "user.name", "Test User")

    spec_g = git_root / "docs" / "api.md"
    spec_g.write_text("# API\n\n## API-01\n", encoding="utf-8")
    code_g = git_root / "src" / "-handler.py"
    code_g.write_text("# @seihon-file: API-01\ndef ping() -> str:\n    return 'v1'\n", encoding="utf-8")
    _git("add", ".")
    _git("commit", "-m", "initial spec and handler")
    spec_commit = _git("rev-parse", "HEAD")

    # 仕様書は更新せずコードだけコミットし、さらに未コミット編集も残す
    code_g.write_text("# @seihon-file: API-01\ndef ping() -> str:\n    return 'v2'\n", encoding="utf-8")
    _git("add", "src/-handler.py")
    _git("commit", "-m", "feat: return v2 from ping")
    code_g.write_text("# @seihon-file: API-01\ndef ping() -> str:\n    return 'v3_dirty'\n", encoding="utf-8")

    res_g, rc_g = es.run_reverse(git_root, spec_g, "external-design")
    assert rc_g == 0 and res_g["status"] == "ok", res_g
    gh = res_g["git_history"]
    assert gh["available"] is True
    assert gh["since_commit"] == spec_commit
    assert len(gh["commits"]) == 1
    assert gh["commits"][0]["subject"] == "feat: return v2 from ping"
    assert "return 'v3_dirty'" in gh["diff_excerpt"]


def test_adr0005_three_provenances_normative_matrix_and_llm_handoff(tmp_path: Path) -> None:
    """3系統 provenance・normative 状態4パターン・llm_handoff 契約・テキスト出力を検証する。"""
    root = _init_proj(tmp_path / "adr5_prov")
    (root / "docs").mkdir()
    (root / "src").mkdir()

    spec = root / "docs" / "detail.md"
    spec.write_text("# Detail\n\n## DD-01\n上位: REQ-10\n", encoding="utf-8")
    (root / "src" / "svc.py").write_text("# @seihon-file: DD-01\ndef run() -> int:\n    return 1\n", encoding="utf-8")
    ctx_log = root / "notes.md"
    ctx_log.write_text("合意事項: 再試行は最大3回とする。\n", encoding="utf-8")

    # 1. 上位要求なし・ログなし -> TBD
    r1, rc1 = es.run_reverse(root, spec, "detailed-design-process")
    assert rc1 == 0
    assert all(f["details"]["value"] == "TBD（上位要求未確認）" for f in r1["facts"] if f["provenance"] == "normative_from_req")

    # 2. 上位要求なし・ログあり -> 文脈ログ参照あり（要照合）
    r2, rc2 = es.run_reverse(root, spec, "detailed-design-process", context_logs=[ctx_log])
    assert rc2 == 0 and r2["mode"] == "context_guided"
    assert all(f["details"]["value"] == "文脈ログ参照あり（要照合）" for f in r2["facts"] if f["provenance"] == "normative_from_req")

    # 3. 上位要求あり・ログなし -> 上位要求参照あり（要照合）
    (root / "docs" / "srs.md").write_text("# SRS\n\n## REQ-10\n冪等であること。\n", encoding="utf-8")
    r3, rc3 = es.run_reverse(root, spec, "detailed-design-process")
    assert rc3 == 0
    assert all(f["details"]["value"] == "上位要求参照あり（要照合）" for f in r3["facts"] if f["provenance"] == "normative_from_req")

    # 4. 上位要求あり・ログあり -> 3系統 provenance 全て揃い、上位要求・文脈ログ参照あり（要照合）
    r4, rc4 = es.run_reverse(root, spec, "detailed-design-process", context_logs=[ctx_log])
    assert rc4 == 0
    provs = {f["provenance"] for f in r4["facts"]}
    assert provs == {"observed_from_code", "from_context_log", "normative_from_req"}
    assert all(f["details"]["value"] == "上位要求・文脈ログ参照あり（要照合）" for f in r4["facts"] if f["provenance"] == "normative_from_req")
    assert [f["fact_id"] for f in r4["facts"]] == [f"FACT-{i:04d}" for i in range(1, len(r4["facts"]) + 1)]

    handoff = r4["llm_handoff"]
    assert handoff["staging_hint"] == ".seihon/staging/<tx_id>/"
    assert set(handoff["provenance_rules"].keys()) == {"observed_from_code", "from_context_log", "normative_from_req"}
    assert len(handoff["workflow"]) >= 4 and handoff["live_session_context_hint"]

    # テキスト出力モード確認
    rc_txt, out_txt, _ = _run_cli(
        ["reverse", str(spec), "detailed-design-process", "--root", str(root), "--context-log", str(ctx_log)]
    )
    assert rc_txt == 0
    assert "mode=context_guided" in out_txt and "context_logs: 1" in out_txt


def test_audit_pass67_regressions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """監査第67巡の全指摘（B-01 原子的交換・M-01 親symlink拒否・M-02 Gitリテラルpathspec・M-03 フォームフィード物理行・M-04 空ログ拒否・M-05 静的非ルータ判定）を検証する。"""
    import threading

    # 1. B-01a: 並行読取スレッド下での原子的置換で FileNotFoundError が0回であること
    root_b01 = _init_proj(tmp_path / "p67_b01_atomic")
    doc_b01 = root_b01 / "x.md"
    doc_b01.write_text("# Old\n", encoding="utf-8")
    st_b01 = root_b01 / ".seihon" / "staging" / "one"
    st_b01.mkdir(parents=True)
    cand_b01 = st_b01 / "x.md"
    cand_b01.write_text("# New\n", encoding="utf-8")

    stop_ev = threading.Event()
    fnf_count = {"n": 0}
    reads = {"n": 0}

    def reader() -> None:
        while not stop_ev.is_set():
            try:
                _ = doc_b01.read_bytes()
                reads["n"] += 1
            except FileNotFoundError:
                fnf_count["n"] += 1

    th = threading.Thread(target=reader)
    th.start()
    try:
        res_b01, rc_b01 = rd.run_retire(
            root_b01, [doc_b01], reasons=["原子的交換検証"], replace_with=[cand_b01], date_str="2026-12-29"
        )
    finally:
        stop_ev.set()
        th.join()
    assert rc_b01 == 0 and res_b01["status"] == "committed"
    assert fnf_count["n"] == 0, f"FileNotFoundError occurred {fnf_count['n']} times"
    assert doc_b01.read_text(encoding="utf-8") == "# New\n"

    # 2. B-01b: _write_captured_meta 失敗時も現行パスが消失せず、--resume / --abort の双方が初回で成功する
    for recovery_mode in ("resume", "abort"):
        r_meta = _init_proj(tmp_path / f"p67_b01_meta_{recovery_mode}")
        d_meta = r_meta / "x.md"
        d_meta.write_text("# Old\n", encoding="utf-8")
        st_m = r_meta / ".seihon" / "staging" / "st1"
        st_m.mkdir(parents=True)
        c_m = st_m / "x.md"
        c_m.write_text("# New\n", encoding="utf-8")

        real_wm = rd._write_captured_meta
        fail_once = {"v": False}

        def fail_meta(*args: Any, **kwargs: Any) -> Path:
            if not fail_once["v"]:
                fail_once["v"] = True
                raise OSError("disk full on meta")
            return real_wm(*args, **kwargs)

        monkeypatch.setattr(rd, "_write_captured_meta", fail_meta)
        res_fail, rc_fail = rd.run_retire(
            r_meta, [d_meta], reasons=["メタ失敗復旧"], replace_with=[c_m], date_str="2026-12-29"
        )
        monkeypatch.setattr(rd, "_write_captured_meta", real_wm)
        assert rc_fail == 1 and res_fail["status"] == "partial_failed"
        assert d_meta.exists() and d_meta.read_text(encoding="utf-8") == "# Old\n"

        if recovery_mode == "resume":
            res_rec, rc_rec = rd.run_retire_resume(r_meta, res_fail["tx_id"])
            assert rc_rec == 0 and res_rec["status"] == "committed"
            assert d_meta.read_text(encoding="utf-8") == "# New\n"
        else:
            res_rec, rc_rec = rd.run_retire_abort(r_meta, res_fail["tx_id"])
            assert rc_rec == 0 and res_rec["status"] == "aborted"
            assert d_meta.read_text(encoding="utf-8") == "# Old\n"

    # 3. M-01: 親ディレクトリが symlink の --context-log を終了コード2で拒否する
    root_m01 = _init_proj(tmp_path / "p67_m01")
    (root_m01 / "docs").mkdir()
    d_m01 = root_m01 / "docs" / "adr.md"
    d_m01.write_text("# ADR\n", encoding="utf-8")
    ext_logs = tmp_path / "p67_real_logs"
    ext_logs.mkdir()
    (ext_logs / "ok.md").write_text("合意: 採用する。\n", encoding="utf-8")
    alias_dir = tmp_path / "p67_alias_logs"
    alias_dir.symlink_to(ext_logs)
    rc_m01, _, _ = _run_cli(
        ["reverse", str(d_m01), "adr", "--root", str(root_m01), "--context-log", str(alias_dir / "ok.md"), "--json"]
    )
    assert rc_m01 == 2

    # 4. M-02: Git pathspec が `[id].md` / `[id].ts` を glob 解釈せずリテラル一致する
    git_m02 = tmp_path / "p67_m02_git"
    git_m02.mkdir()
    (git_m02 / ".seihon").mkdir()

    def _git_m02(*args: str) -> str:
        proc = subprocess.run(["git", "-C", str(git_m02), *args], capture_output=True, text=True, check=True)
        return proc.stdout.strip()

    _git_m02("init")
    _git_m02("config", "user.email", "test@example.com")
    _git_m02("config", "user.name", "Test User")
    bracket_doc = git_m02 / "[id].md"
    bracket_doc.write_text("# Spec\n\n## SP-01\n", encoding="utf-8")
    other_doc = git_m02 / "i.md"
    other_doc.write_text("# Other\n", encoding="utf-8")
    bracket_ts = git_m02 / "[id].ts"
    bracket_ts.write_text("// @seihon-file: SP-01\nexport const x = 1;\n", encoding="utf-8")
    other_ts = git_m02 / "i.ts"
    other_ts.write_text("export const y = 1;\n", encoding="utf-8")
    _git_m02("add", ".")
    _git_m02("commit", "-m", "init")
    c_init = _git_m02("rev-parse", "HEAD")

    bracket_ts.write_text("// @seihon-file: SP-01\nexport const x = 2;\n", encoding="utf-8")
    _git_m02("add", "--", "[id].ts")
    _git_m02("commit", "-m", "update bracket ts")

    other_doc.write_text("# Other v2\n", encoding="utf-8")
    other_ts.write_text("export const y = 2;\n", encoding="utf-8")
    _git_m02("add", "i.md", "i.ts")
    _git_m02("commit", "-m", "unrelated i files")

    res_m02, rc_m02 = es.run_reverse(git_m02, bracket_doc, "external-design")
    assert rc_m02 == 0
    gh2 = res_m02["git_history"]
    assert gh2["available"] is True
    assert gh2["since_commit"] == c_init
    assert [c["subject"] for c in gh2["commits"]] == ["update bracket ts"]
    assert "export const x = 2" in gh2["diff_excerpt"]
    assert "export const y = 2" not in gh2["diff_excerpt"]

    # 5. M-03: フォームフィード `\f` を含むファイルでも trace_index と同一の物理行範囲を抜粋する
    root_m03 = _init_proj(tmp_path / "p67_m03_ff")
    (root_m03 / "docs").mkdir()
    (root_m03 / "src").mkdir()
    d_m03 = root_m03 / "docs" / "spec.md"
    d_m03.write_text("# Spec\n\n## DD-01\n", encoding="utf-8")
    (root_m03 / "src" / "ff.ts").write_text(
        "// a\fb\fc\fd\n// @seihon-start: DD-01\nIN\n// @seihon-end: DD-01\nOUT\n",
        encoding="utf-8",
    )
    res_m03, rc_m03 = es.run_reverse(root_m03, d_m03, "detailed-design-process")
    assert rc_m03 == 0
    ex_m03 = [f for f in res_m03["facts"] if f["category"] == "code_excerpt"]
    assert len(ex_m03) == 1
    assert ex_m03[0]["details"]["excerpt"].strip() == "IN"

    # 6. M-04: 空または空白のみの --context-log は終了コード2で拒否し、純粋意図層解除や TBD 回避を許さない
    empty_log = tmp_path / "p67_empty.md"
    empty_log.write_bytes(b"")
    ws_log = tmp_path / "p67_ws.md"
    ws_log.write_text("   \n\t\r\n  ", encoding="utf-8")
    for bad_empty in (empty_log, ws_log):
        rc_e, _, _ = _run_cli(
            ["reverse", str(d_m01), "adr", "--root", str(root_m01), "--context-log", str(bad_empty), "--json"]
        )
        assert rc_e == 2

    # 7. M-05: AST上で明白な非ルータ（collections.defaultdict / 関数内 app={} / 再代入 app=FastAPI(); app={} / 条件内 app={}）を誤確定しない
    root_m05 = _init_proj(tmp_path / "p67_m05_py")
    (root_m05 / "docs").mkdir()
    (root_m05 / "src").mkdir()
    d_m05 = root_m05 / "docs" / "api.md"
    d_m05.write_text("# API\n\n## API-01\n", encoding="utf-8")
    cases_m05 = {
        "defaultdict_mod.py": (
            "# @seihon-file: API-01\n"
            "import collections\n"
            "app = collections.defaultdict(str)\n"
            "@app.get('/fake')\n"
            "def f():\n"
            "    pass\n"
        ),
        "local_dict.py": (
            "# @seihon-file: API-01\n"
            "def outer():\n"
            "    app = {}\n"
            "    @app.get('/fake')\n"
            "    def f():\n"
            "        pass\n"
        ),
        "reassigned_dict.py": (
            "# @seihon-file: API-01\n"
            "from fastapi import FastAPI\n"
            "app = FastAPI()\n"
            "app = {}\n"
            "@app.get('/fake')\n"
            "def f():\n"
            "    pass\n"
        ),
        "cond_dict.py": (
            "# @seihon-file: API-01\n"
            "if True:\n"
            "    app = {}\n"
            "@app.get('/fake')\n"
            "def f():\n"
            "    pass\n"
        ),
    }
    for fname, body in cases_m05.items():
        (root_m05 / "src" / fname).write_text(body, encoding="utf-8")

    res_m05, rc_m05 = es.run_reverse(root_m05, d_m05, "external-design")
    assert rc_m05 == 0
    route_facts = [f for f in res_m05["facts"] if f["category"] == "python_route"]
    assert route_facts == [], f"Unexpected false routes: {route_facts}"


def test_audit_pass68_regressions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """監査第68巡の全4件（B68-01 非対応FS安全停止・B68-02 二重障害時の回収実体無削除保全・M68-01 BOMのみログ拒否・M68-02 内包表記非ルータ判定）を検証する。"""
    # 1. B68-01 / M69-01: RENAME_EXCHANGE 非対応環境を維持したままでも安全停止し、そのまま --abort が完遂できること
    r_fb = _init_proj(tmp_path / "p68_b01_noswap")
    d_fb = r_fb / "x.md"
    d_fb.write_text("# Old\n", encoding="utf-8")
    st_fb = r_fb / ".seihon" / "staging" / "s1"
    st_fb.mkdir(parents=True)
    c_fb = st_fb / "x.md"
    c_fb.write_text("# New\n", encoding="utf-8")

    monkeypatch.setattr(rd, "_atomic_exchange_files", lambda _a, _b: False)
    res_fb, rc_fb = rd.run_retire(r_fb, [d_fb], reasons=["非対応FS安全停止"], replace_with=[c_fb], date_str="2026-12-29")
    assert rc_fb == 1 and res_fb["status"] == "partial_failed"
    assert d_fb.read_text(encoding="utf-8") == "# Old\n"
    # 非対応状態を維持したまま abort が exit 0 で完遂すること
    res_fb_ab, rc_fb_ab = rd.run_retire_abort(r_fb, res_fb["tx_id"])
    monkeypatch.undo()
    assert rc_fb_ab == 0 and res_fb_ab["status"] == "aborted"
    assert d_fb.read_text(encoding="utf-8") == "# Old\n"

    # 2. B68-02: Linux 交換成立後の captured/ 移動失敗＋巻き戻し失敗の二重障害でも回収済み最新編集（tmp_path）を削除せず保全する
    r_dbl = _init_proj(tmp_path / "p68_b02_double")
    d_dbl = r_dbl / "x.md"
    d_dbl.write_text("# Old\n", encoding="utf-8")
    st_dbl = r_dbl / ".seihon" / "staging" / "s2"
    st_dbl.mkdir(parents=True)
    c_dbl = st_dbl / "x.md"
    c_dbl.write_text("# New\n", encoding="utf-8")

    real_ex = rd._atomic_exchange_files
    real_rep = os.replace
    ex_calls = {"n": 0}

    def exchange_race_then_fail_rollback(path_a: Path, path_b: Path) -> bool:
        ex_calls["n"] += 1
        if ex_calls["n"] == 1:
            # 交換の直前に別プロセスが並行編集を別inodeで原子置換
            t = r_dbl / ".concurrent.tmp"
            t.write_text("# CONCURRENT_LATEST\n", encoding="utf-8")
            real_rep(t, d_dbl)
            return real_ex(path_a, path_b)
        raise OSError("rollback exchange failed")

    def fail_cap_move(src: Any, dst: Any) -> None:
        if str(dst).endswith(".cap"):
            raise OSError("captured move failed")
        real_rep(src, dst)

    monkeypatch.setattr(rd, "_atomic_exchange_files", exchange_race_then_fail_rollback)
    monkeypatch.setattr(os, "replace", fail_cap_move)
    res_dbl, rc_dbl = rd.run_retire(r_dbl, [d_dbl], reasons=["二重障害保全"], replace_with=[c_dbl], date_str="2026-12-29")
    monkeypatch.undo()
    assert rc_dbl == 1 and res_dbl["status"] == "partial_failed"
    # 交換後に回収した並行編集実体がプロジェクト配下に無削除で残存していること
    preserved_hits = [
        p for p in r_dbl.rglob("*") if p.is_file() and p.read_bytes() == b"# CONCURRENT_LATEST\n"
    ]
    assert len(preserved_hits) >= 1, "CONCURRENT_LATEST was lost on double failure!"

    # 3. M68-01: UTF-8 BOM のみ・BOM+空白のみの --context-log は終了コード2で拒否する
    r_bom = _init_proj(tmp_path / "p68_m01_bom")
    (r_bom / "docs").mkdir()
    d_bom = r_bom / "docs" / "adr.md"
    d_bom.write_text("# ADR\n", encoding="utf-8")
    bom_only = tmp_path / "bom_only.md"
    bom_only.write_bytes(b"\xef\xbb\xbf")
    bom_ws = tmp_path / "bom_ws.md"
    bom_ws.write_bytes(b"\xef\xbb\xbf  \r\n\t ")
    for bfile in (bom_only, bom_ws):
        for dt in ("adr", "detailed-design-process"):
            rc_b, _, _ = _run_cli(
                ["reverse", str(d_bom), dt, "--root", str(r_bom), "--context-log", str(bfile), "--json"]
            )
            assert rc_b == 2, (dt, bfile)

    # 4. M68-02: 辞書内包表記・リスト内包表記・集合内包表記・ラムダ等を Python ルートへ誤確定しない
    r_comp = _init_proj(tmp_path / "p68_m02_comp")
    (r_comp / "docs").mkdir()
    (r_comp / "src").mkdir()
    d_comp = r_comp / "docs" / "api.md"
    d_comp.write_text("# API\n\n## API-01\n", encoding="utf-8")
    (r_comp / "src" / "comp.py").write_text(
        "# @seihon-file: API-01\n"
        "app = {k: (lambda f: f) for k in ['/x']}\n"
        "@app.get('/x')\n"
        "def f1():\n"
        "    pass\n"
        "router = [x for x in range(3)]\n"
        "@router.post('/y')\n"
        "def f2():\n"
        "    pass\n",
        encoding="utf-8",
    )
    res_comp, rc_comp = es.run_reverse(r_comp, d_comp, "external-design")
    assert rc_comp == 0
    assert [f for f in res_comp["facts"] if f["category"] == "python_route"] == []


def test_audit_pass69_regressions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """監査第69巡の全4件（B69-01 交換後移動失敗時の並行編集保全・M69-01 非対応環境abort・M69-02 BOM空白混在拒否・M69-03 NamedExpr/IfExp非ルータ判定）を検証する。"""
    # 1. B69-01: 交換成功後に別プロセスが現行へ # Latest を保存し .cap 移動が失敗しても、# Latest も回収実体も双方消失しない
    r_b69 = _init_proj(tmp_path / "p69_b01")
    d_b69 = r_b69 / "x.md"
    d_b69.write_text("# Old\n", encoding="utf-8")
    st_b69 = r_b69 / ".seihon" / "staging" / "s69"
    st_b69.mkdir(parents=True)
    c_b69 = st_b69 / "x.md"
    c_b69.write_text("# New\n", encoding="utf-8")

    real_rep = os.replace

    def race_latest_and_fail_cap(src: Any, dst: Any) -> None:
        if str(dst).endswith(".cap"):
            t = r_b69 / ".latest.tmp"
            t.write_text("# Latest\n", encoding="utf-8")
            real_rep(t, d_b69)
            raise OSError("cap move failed")
        real_rep(src, dst)

    monkeypatch.setattr(os, "replace", race_latest_and_fail_cap)
    res_b69, rc_b69 = rd.run_retire(r_b69, [d_b69], reasons=["B69-01検証"], replace_with=[c_b69], date_str="2026-12-29")
    monkeypatch.undo()
    assert rc_b69 == 1 and res_b69["status"] == "partial_failed"
    assert d_b69.read_text(encoding="utf-8") == "# Latest\n"
    old_hits = [p for p in r_b69.rglob("*") if p.is_file() and p.read_bytes() == b"# Old\n"]
    assert len(old_hits) >= 1

    # 2. M69-02: BOM・空白・ゼロ幅空白の任意順序の混在を拒否する
    r_bom2 = _init_proj(tmp_path / "p69_m02")
    (r_bom2 / "docs").mkdir()
    d_bom2 = r_bom2 / "docs" / "adr.md"
    d_bom2.write_text("# ADR\n", encoding="utf-8")
    for idx, raw_b in enumerate((b"\xef\xbb\xbf \xef\xbb\xbf", "\ufeff\u200b\u3000\t\n".encode("utf-8"))):
        f_bad = tmp_path / f"p69_empty_{idx}.md"
        f_bad.write_bytes(raw_b)
        rc_b, _, _ = _run_cli(["reverse", str(d_bom2), "adr", "--root", str(r_bom2), "--context-log", str(f_bad), "--json"])
        assert rc_b == 2, idx

    # 3. M69-03: NamedExpr / IfExp / 変数別名経由の明白な非ルータを python_route へ誤確定しない
    r_m69 = _init_proj(tmp_path / "p69_m03")
    (r_m69 / "docs").mkdir()
    (r_m69 / "src").mkdir()
    d_m69 = r_m69 / "docs" / "api.md"
    d_m69.write_text("# API\n\n## API-01\n", encoding="utf-8")
    (r_m69 / "src" / "exprs.py").write_text(
        "# @seihon-file: API-01\n"
        "app = (m := {'/x': lambda f: f})\n"
        "@app.get('/x')\n"
        "def h1():\n"
        "    pass\n"
        "router = {'/y': lambda f: f} if True else {}\n"
        "@router.get('/y')\n"
        "def h2():\n"
        "    pass\n"
        "d = {}\n"
        "api = d\n"
        "@api.post('/z')\n"
        "def h3():\n"
        "    pass\n",
        encoding="utf-8",
    )
    res_m69, rc_m69 = es.run_reverse(r_m69, d_m69, "external-design")
    assert rc_m69 == 0
    assert [f for f in res_m69["facts"] if f["category"] == "python_route"] == []


def test_audit_pass70_regressions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """監査第70巡の全3件（M70-01 abort最終記録失敗時のcleaning_aborted再試行・M70-02 不可視結合文字のみログ拒否・M70-03 単独NamedExpr/If.test/アンパック非ルータ判定）を検証する。"""
    # 1. M70-01: abort 最終記録（aborted）失敗時は cleaning_aborted（exit 1）となり、原本保持のまま再 abort で完了できる
    r_m70 = _init_proj(tmp_path / "p70_m01")
    d_m70 = r_m70 / "x.md"
    d_m70.write_text("# Old\n", encoding="utf-8")
    st_m70 = r_m70 / ".seihon" / "staging" / "s70"
    st_m70.mkdir(parents=True)
    c_m70 = st_m70 / "x.md"
    c_m70.write_text("# New\n", encoding="utf-8")

    monkeypatch.setattr(rd, "_atomic_exchange_files", lambda _a, _b: False)
    res_p, rc_p = rd.run_retire(r_m70, [d_m70], reasons=["M70-01"], replace_with=[c_m70], date_str="2026-12-29")
    assert rc_p == 1 and res_p["status"] == "partial_failed"

    real_awj = rd.atomic_write_json
    fail_aborted = {"once": True}

    def fail_once_on_aborted(path: Path, data: Any, root_real: Path) -> None:
        if fail_aborted["once"] and isinstance(data, dict) and data.get("status") == "aborted":
            fail_aborted["once"] = False
            raise OSError("disk error on final aborted write")
        real_awj(path, data, root_real)

    monkeypatch.setattr(rd, "atomic_write_json", fail_once_on_aborted)
    res_ab1, rc_ab1 = rd.run_retire_abort(r_m70, res_p["tx_id"])
    monkeypatch.setattr(rd, "atomic_write_json", real_awj)
    assert rc_ab1 == 1 and res_ab1["status"] == "cleaning_aborted"
    assert d_m70.read_text(encoding="utf-8") == "# Old\n"
    # 再実行で aborted（exit 0）まで完遂する
    res_ab2, rc_ab2 = rd.run_retire_abort(r_m70, res_p["tx_id"])
    monkeypatch.undo()
    assert rc_ab2 == 0 and res_ab2["status"] == "aborted"
    assert d_m70.read_text(encoding="utf-8") == "# Old\n"

    # 2. M70-02: 異体字セレクタ（U+FE0F）・結合書記素接合子（U+034F）・不可視フィラー（U+3164）のみのログを拒否する
    r_inv = _init_proj(tmp_path / "p70_m02")
    (r_inv / "docs").mkdir()
    d_inv = r_inv / "docs" / "adr.md"
    d_inv.write_text("# ADR\n", encoding="utf-8")
    for idx, content in enumerate(("\ufe0f", "\u034f", "\ufeff\u200b\ufe0f\u3000", "\u3164\u0301")):
        f_inv = tmp_path / f"p70_inv_{idx}.md"
        f_inv.write_text(content, encoding="utf-8")
        rc_i, _, _ = _run_cli(["reverse", str(d_inv), "adr", "--root", str(r_inv), "--context-log", str(f_inv), "--json"])
        assert rc_i == 2, (idx, repr(content))

    # 3. M70-03: 単独 NamedExpr・If.test 内 NamedExpr・アンパック束縛の辞書を python_route へ誤確定しない
    r_ast = _init_proj(tmp_path / "p70_m03")
    (r_ast / "docs").mkdir()
    (r_ast / "src").mkdir()
    d_ast = r_ast / "docs" / "api.md"
    d_ast.write_text("# API\n\n## API-01\n", encoding="utf-8")
    (r_ast / "src" / "walrus_expr.py").write_text(
        "# @seihon-file: API-01\n"
        "(app := {'/x': lambda f: f})\n"
        "@app.get('/x')\n"
        "def h1():\n"
        "    pass\n",
        encoding="utf-8",
    )
    (r_ast / "src" / "walrus_if.py").write_text(
        "# @seihon-file: API-01\n"
        "if (app := {'/x': lambda f: f}):\n"
        "    pass\n"
        "@app.get('/x')\n"
        "def h2():\n"
        "    pass\n",
        encoding="utf-8",
    )
    (r_ast / "src" / "unpack.py").write_text(
        "# @seihon-file: API-01\n"
        "d = {'/x': lambda f: f}\n"
        "app, = (d,)\n"
        "@app.get('/x')\n"
        "def h3():\n"
        "    pass\n",
        encoding="utf-8",
    )
    res_ast, rc_ast = es.run_reverse(r_ast, d_ast, "external-design")
    assert rc_ast == 0
    assert [f for f in res_ast["facts"] if f["category"] == "python_route"] == []


def test_audit_pass71_regressions(tmp_path: Path) -> None:
    """監査第71巡（M71-01 入れ子NamedExpr・内包表記内NamedExpr・関数/クラス/LambdaヘッダNamedExpr・非Web束縛）と正常FastAPI維持を検証する。"""
    r_71 = _init_proj(tmp_path / "p71_m01")
    (r_71 / "docs").mkdir()
    (r_71 / "src").mkdir()
    d_71 = r_71 / "docs" / "api.md"
    d_71.write_text("# API\n\n## API-01\n", encoding="utf-8")

    false_cases = {
        "nested_walrus.py": (
            "# @seihon-file: API-01\n"
            "(holder := [(app := {'/x': lambda f: f})])\n"
            "@app.get('/x')\n"
            "def h_nested(): pass\n"
        ),
        "comp_walrus.py": (
            "# @seihon-file: API-01\n"
            "[(app := {'/x': lambda f: f}) for _ in (1,)]\n"
            "@app.get('/x')\n"
            "def h_comp(): pass\n"
        ),
        "default_walrus.py": (
            "# @seihon-file: API-01\n"
            "def setup(x=(app := {'/x': lambda f: f})): pass\n"
            "@app.get('/x')\n"
            "def h_default(): pass\n"
        ),
        "lambda_default_walrus.py": (
            "# @seihon-file: API-01\n"
            "fn = lambda x=(app := {'/x': lambda f: f}): x\n"
            "@app.get('/x')\n"
            "def h_lambda(): pass\n"
        ),
        "class_header_walrus.py": (
            "# @seihon-file: API-01\n"
            "class C(object, x=(app := {'/x': lambda f: f})): pass\n"
            "@app.get('/x')\n"
            "def h_cls(): pass\n"
        ),
    }
    for fname, body in false_cases.items():
        (r_71 / "src" / fname).write_text(body, encoding="utf-8")

    # 正常な create_app() ファクトリ利用 FastAPI アプリは引き続きルート抽出されること
    (r_71 / "src" / "real_factory.py").write_text(
        "# @seihon-file: API-01\n"
        "from mypkg import create_app\n"
        "app = create_app()\n"
        "@app.get('/real')\n"
        "def h_real(): pass\n",
        encoding="utf-8",
    )

    res_71, rc_71 = es.run_reverse(r_71, d_71, "external-design")
    assert rc_71 == 0
    route_syms = [f["source"]["symbol"] for f in res_71["facts"] if f["category"] == "python_route"]
    assert route_syms == ["h_real"], f"Unexpected routes: {route_syms}"


def test_audit_pass72_regressions(tmp_path: Path) -> None:
    """監査第72巡（M72-01 代入先・matchガードNamedExpr / M72-02 デコレータvsデフォルト引数順序 / m72-01 compile dont_inherit=True）を検証する。"""
    r_72 = _init_proj(tmp_path / "p72_m01")
    (r_72 / "docs").mkdir()
    (r_72 / "src").mkdir()
    d_72 = r_72 / "docs" / "api.md"
    d_72.write_text("# API\n\n## API-01\n", encoding="utf-8")

    cases = {
        "target_sub.py": (
            "# @seihon-file: API-01\n"
            "box = {}\n"
            "box[len(app := {'/x': lambda f: f})] = 0\n"
            "@app.get('/x')\n"
            "def h_target(): pass\n"
        ),
        "match_guard.py": (
            "# @seihon-file: API-01\n"
            "match 1:\n"
            "    case _ if (app := {'/x': lambda f: f}): pass\n"
            "@app.get('/x')\n"
            "def h_guard(): pass\n"
        ),
        "order_default.py": (
            "# @seihon-file: API-01\n"
            "def create_app(): return object()\n"
            "app = {'/x': lambda f: f}\n"
            "@app.get('/x')\n"
            "def h_order(x=(app := create_app())): pass\n"
        ),
        "ann_walrus.py": (
            "# @seihon-file: API-01\n"
            "flag: (app := {'/x': lambda f: f}) = 0\n"
            "@app.get('/x')\n"
            "def h_annotation(): pass\n"
        ),
    }
    for fname, body in cases.items():
        (r_72 / "src" / fname).write_text(body, encoding="utf-8")

    res_72, rc_72 = es.run_reverse(r_72, d_72, "external-design")
    assert rc_72 == 0, res_72
    assert [f for f in res_72["facts"] if f["category"] == "python_route"] == []


def test_audit_pass73_regressions(tmp_path: Path) -> None:
    """監査第73巡（M73-01 ImportFrom再束縛・非慣用別名import・star import抑止 / m73-01 独立関数仮引数での正常ルート維持）を検証する。"""
    r_73 = _init_proj(tmp_path / "p73")
    (r_73 / "docs").mkdir()
    (r_73 / "src").mkdir()
    d_73 = r_73 / "docs" / "api.md"
    d_73.write_text("# API\n\n## API-01\n", encoding="utf-8")

    # 1. M73-01: ImportFrom による上書き・非慣用名別名・star import は非ルート
    (r_73 / "src" / "rebind_import.py").write_text(
        "# @seihon-file: API-01\n"
        "def create_app(): return object()\n"
        "app = create_app()\n"
        "from settings import mapping as app\n"
        "@app.get('/x')\n"
        "def h_rebind(): pass\n",
        encoding="utf-8",
    )
    (r_73 / "src" / "alias_nonconv.py").write_text(
        "# @seihon-file: API-01\n"
        "from settings import mapping as app\n"
        "@app.get('/x')\n"
        "def h_alias(): pass\n",
        encoding="utf-8",
    )
    (r_73 / "src" / "star_imp.py").write_text(
        "# @seihon-file: API-01\n"
        "from settings import *\n"
        "@app.get('/x')\n"
        "def h_star(): pass\n",
        encoding="utf-8",
    )

    # 2. m73-01 + 正常系: 独立関数の仮引数 `def setup(app): pass` があっても FastAPI ルートを維持し、正当な `from .server import app` も維持する
    (r_73 / "src" / "normal_arg.py").write_text(
        "# @seihon-file: API-01\n"
        "from fastapi import FastAPI\n"
        "app = FastAPI()\n"
        "def setup(app): pass\n"
        "@app.get('/ok')\n"
        "def h_ok(): pass\n",
        encoding="utf-8",
    )
    (r_73 / "src" / "normal_import.py").write_text(
        "# @seihon-file: API-01\n"
        "from .server import app\n"
        "@app.post('/rel')\n"
        "def h_rel(): pass\n",
        encoding="utf-8",
    )

    res_73, rc_73 = es.run_reverse(r_73, d_73, "external-design")
    assert rc_73 == 0, res_73
    route_syms = sorted(f["source"]["symbol"] for f in res_73["facts"] if f["category"] == "python_route")
    assert route_syms == ["h_ok", "h_rel"], f"Unexpected routes: {route_syms}"


def test_audit_pass74_regressions(tmp_path: Path) -> None:
    """Pass 74: M74-01（確定済みルータ・直接importへのstar import抑止）・M74-02（多段ネストglobal伝播）・m74-01（内包表記の反復変数とNamedExprの分離）。"""
    proj = tmp_path / "p74"
    (proj / "docs").mkdir(parents=True)
    (proj / "src").mkdir(parents=True)
    doc = proj / "docs" / "api.md"
    doc.write_text("# API\n\n## API-01\n", encoding="utf-8")

    # M74-01: 確定済みルータおよび直接importデコレータが star import と同居する場合は全抑止
    (proj / "src" / "m74_star_proven.py").write_text(
        "# @seihon-file: API-01\n"
        "from fastapi import FastAPI\n"
        "app = FastAPI()\n"
        "from settings import *\n\n"
        '@app.get("/fake")\n'
        "def h_star_proven(): pass\n",
        encoding="utf-8",
    )
    (proj / "src" / "m74_star_direct.py").write_text(
        "# @seihon-file: API-01\n"
        "from bottle import get\n"
        "from settings import *\n\n"
        '@get("/fake")\n'
        "def h_star_direct(): pass\n",
        encoding="utf-8",
    )
    # M74-02: 二重ネスト以上のクラス・関数内 global 再束縛がモジュールへ伝播すること
    (proj / "src" / "m74_deep_class_global.py").write_text(
        "# @seihon-file: API-01\n"
        "class A:\n"
        "    class B:\n"
        "        global app\n"
        '        app = {"/fake": lambda f: f}\n\n'
        '@app.get("/fake")\n'
        "def h_deep_cls(): pass\n",
        encoding="utf-8",
    )
    (proj / "src" / "m74_deep_def_in_class_global.py").write_text(
        "# @seihon-file: API-01\n"
        "from fastapi import FastAPI\n"
        "app = FastAPI()\n"
        "class A:\n"
        "    def f():\n"
        "        global app\n"
        '        app = {"/fake": lambda f: f}\n\n'
        '@app.get("/fake")\n'
        "def h_deep_def(): pass\n",
        encoding="utf-8",
    )
    (proj / "src" / "m74_ctor_rebind.py").write_text(
        "# @seihon-file: API-01\n"
        "from fastapi import FastAPI\n"
        "def f():\n"
        "    global FastAPI\n"
        '    FastAPI = lambda: {"/fake": lambda fn: fn}\n'
        "app = FastAPI()\n\n"
        '@app.get("/fake")\n'
        "def h_ctor_rebind(): pass\n",
        encoding="utf-8",
    )
    # m74-01: 内包表記の反復変数は外側ルータを再束縛せず、NamedExprは再束縛として検出すること
    (proj / "src" / "m74_comp_iter_ok.py").write_text(
        "# @seihon-file: API-01\n"
        "from fastapi import FastAPI\n"
        "app = FastAPI()\n"
        "xs = [app for app in ()]\n"
        "ys = {app: app for app in ()}\n"
        "zs = (app for app in ())\n\n"
        '@app.get("/ok")\n'
        "def h_comp_ok(): pass\n",
        encoding="utf-8",
    )
    (proj / "src" / "m74_comp_namedexpr_rebind.py").write_text(
        "# @seihon-file: API-01\n"
        "from fastapi import FastAPI\n"
        "app = FastAPI()\n"
        'xs = [[(app := {"/fake": lambda f: f}) for _ in [1]] for _ in [1]]\n\n'
        '@app.get("/fake")\n'
        "def h_comp_named(): pass\n",
        encoding="utf-8",
    )
    (proj / "src" / "m74_comp_lambda_body_ok.py").write_text(
        "# @seihon-file: API-01\n"
        "from fastapi import FastAPI\n"
        "app = FastAPI()\n"
        'xs = [(lambda: (app := {})) for _ in [1]]\n\n'
        '@app.get("/ok")\n'
        "def h_comp_lam_ok(): pass\n",
        encoding="utf-8",
    )

    res_74, rc_74 = es.run_reverse(proj, doc, "external-design")
    assert rc_74 == 0, res_74
    route_syms = sorted(f["source"]["symbol"] for f in res_74["facts"] if f["category"] == "python_route")
    assert route_syms == ["h_comp_lam_ok", "h_comp_ok"], f"Unexpected routes: {route_syms}"








