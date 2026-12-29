#!/usr/bin/env python3
"""seihon v2 統合CLI エントリポイント。

サブコマンド（Phase 1〜2 実装範囲）:
- check <path> <doc_type> [--root PATH] [--glossary PATH] [--tone] [--json]
- trace build <root> [--strict] [--allow-unparseable] [--json]
- trace diff <root> [--update-baseline] [--include-cosmetic] [--strict] [--json]
- retire <doc_path...> --reason TEXT... [--replace-with PATH...] [--root PATH] [--allow-dangling-incoming] [--force] [--json]
- retire --resume <tx_id> [--root PATH] [--json] / retire --abort <tx_id> [--root PATH] [--json]
- reverse <doc_path> <doc_type> [--root PATH] [--out PATH] [--json]

終了コード規約（v2-contracts.md §6）:
- 0: 正常終了（全pass/skipped・構築成功・影響なし・退避/復旧/骨格抽出成功）
- 1: 逸脱・影響あり・error級診断・未許可unparseable・着信リンク拒否・partial_failed・対象不整合
- 2: 引数不正・ルート未解決・越境拒否・純粋意図層拒否・未完tx・候補非隔離・実行エラー
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

# 同ディレクトリおよび親スキルディレクトリ（viewer/）を直接 import 可能にする
_SCRIPT_DIR = Path(__file__).resolve().parent
_SKILL_DIR = _SCRIPT_DIR.parent
for _p in (_SCRIPT_DIR, _SKILL_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import check_doc
import check_tone
import extract_skeleton
import retire_doc
from seihon_fs import (
    SeihonJsonError,
    SeihonPathError,
    ensure_regular_external_file,
    ensure_within_root,
    resolve_root,
)
import trace_index


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False))


def _format_trace_build_body_lines(result: dict[str, Any]) -> list[str]:
    c = result["counts"]
    lines = [
        f"  definitions={c['definitions']} references={c['references']} bindings={c['bindings']} "
        f"unparseable={c['unparseable_files']} errors={c['errors']} warnings={c['warnings']}",
    ]
    for d in result["diagnostics"]:
        if d.get("severity") in ("error", "warn"):
            loc = d.get("path", "")
            if d.get("line"):
                loc = f"{loc}:L{d['line']}"
            lines.append(f"  - [{d['severity']}] {d['code']} {loc}: {d.get('message', '')}")
    return lines


def _format_trace_build_text(result: dict[str, Any]) -> str:
    lines = [
        f"[TRACE BUILD: {result['status'].upper()}] index={result['index_path']} updated={result['baseline_updated']}",
        *_format_trace_build_body_lines(result),
    ]
    return "\n".join(lines)


def _format_trace_diff_body_lines(result: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    for ch in result["changes"]:
        loc = ch.get("path", "")
        if ch.get("symbol"):
            loc = f"{loc}::{ch['symbol']}"
        lines.append(
            f"  - {ch['change_type']} ({ch.get('target', 'item')}) {loc} ids={ch.get('ids', [])}"
        )
    for d in result["diagnostics"]:
        if d.get("severity") in ("error", "warn"):
            lines.append(f"  - [{d['severity']}] {d['code']}: {d.get('message', '')}")
    return lines


def _format_trace_diff_text(result: dict[str, Any]) -> str:
    lines = [
        f"[TRACE DIFF: {result['status'].upper()}] updated={result['baseline_updated']} "
        f"impacted_ids={result['impacted_ids']}",
        *_format_trace_diff_body_lines(result),
    ]
    return "\n".join(lines)


def _build_streaming_json_prefix(result: dict[str, Any]) -> str:
    """単一JSONオブジェクトの前半（`baseline_updated` と `status` 以外の全キー＋末尾カンマ改行）を生成する。"""
    head_obj = {
        k: v
        for k, v in result.items()
        if k not in ("baseline_updated", "status", "error")
    }
    head_json = json.dumps(head_obj, ensure_ascii=False, indent=2, allow_nan=False)
    return head_json[:-2] + ",\n"


def _build_streaming_json_suffix(
    *,
    baseline_updated: bool,
    status: str,
    error: str | None = None,
    ensure_ascii: bool = False,
) -> str:
    """単一JSONオブジェクトの後半（`baseline_updated`・`status`・任意の `error`＋閉じ波括弧）を生成する。"""
    tail_obj: dict[str, Any] = {
        "baseline_updated": baseline_updated,
        "status": status,
    }
    if error is not None:
        tail_obj["error"] = error
    tail_json = json.dumps(tail_obj, ensure_ascii=ensure_ascii, indent=2, allow_nan=False)
    return tail_json[2:] + "\n"


def _cmd_check(args: argparse.Namespace) -> int:
    root_real = resolve_root(
        args.root,
        args.path,
        allow_parent_fallback=True,
        require_explicit=False,
    )
    resolved_doc = ensure_within_root(args.path, root_real, base_dir=Path.cwd().resolve())
    if not resolved_doc.is_file():
        raise SeihonPathError(f"検査対象が通常ファイルではない: {args.path}")

    glossary_resolved: str | None = None
    if args.glossary:
        glossary_resolved = str(ensure_regular_external_file(args.glossary))

    result = check_doc.run_all(
        str(resolved_doc),
        args.doc_type,
        glossary_resolved,
        context=args.context,
    )

    if args.tone:
        vocab_hits = result["checks"].get("vocabulary", {}).get("hits", [])
        tone_res = check_tone.check(
            str(resolved_doc),
            args.doc_type,
            vocab_hits=vocab_hits,
            suppress_vocab_overlaps=True,
        )
        result["checks"]["tone"] = tone_res
        if tone_res.get("status") == "deviation":
            result["status"] = "deviation"
        elif result["status"] == "skipped" and tone_res.get("status") == "pass":
            result["status"] = "pass"

    if args.as_json:
        _print_json(result)
    else:
        text_out = check_doc._format_text(result)
        if args.tone and "tone" in result["checks"]:
            tone_info = result["checks"]["tone"]
            hits = tone_info.get("hits", [])
            if hits:
                items = [f"{h['category']}:{h['match']}(L{h['line']})" for h in hits]
                text_out = text_out.replace(
                    f"  - tone: {tone_info.get('status', 'unknown')}",
                    f"  - tone: {tone_info.get('status', 'unknown')} hits={items}",
                    1,
                )
        print(text_out)
    return 1 if result["status"] == "deviation" else 0


def _silence_broken_stdout() -> None:
    """閉鎖パイプによる終了時再フラッシュ（exit 120）を防ぐため stdout fd を /dev/null へ切り替える。"""
    try:
        devnull = os.open(os.devnull, os.O_WRONLY)
        try:
            os.dup2(devnull, sys.stdout.fileno())
        finally:
            os.close(devnull)
    except OSError:
        pass


def _write_and_flush_stdout(chunk: str) -> None:
    sys.stdout.write(chunk)
    sys.stdout.flush()


def _emit_ascii_error_json(message: str) -> None:
    """ASCII環境でも単一JSON契約を保つため ensure_ascii=True でエラーJSONを書き出す。"""
    payload = (
        json.dumps(
            {"status": "error", "baseline_updated": False, "error": message},
            ensure_ascii=True,
            indent=2,
            allow_nan=False,
        )
        + "\n"
    )
    try:
        _write_and_flush_stdout(payload)
    except BrokenPipeError:
        _silence_broken_stdout()
    except OSError:
        pass


def _emit_with_optional_baseline_commit(
    *,
    root_real: Path,
    result: dict[str, Any],
    exit_code: int,
    pending_candidate: dict[str, Any] | None,
    as_json: bool,
    full_text: str,
    stream_text_prefix: str,
    stream_text_ok_suffix: str,
) -> int:
    """基準更新を伴う CLI 出力を 2相ストリーミングで実行し、出力失敗時の基準破損を防ぐ。"""
    out_encoding = getattr(sys.stdout, "encoding", None) or "utf-8"

    if pending_candidate is None:
        try:
            rendered = (
                json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
                if as_json
                else full_text + "\n"
            )
            rendered.encode(out_encoding)
        except UnicodeEncodeError as enc_err:
            err_msg = f"stdout encoding failed ({out_encoding}): {enc_err}"
            if as_json:
                _emit_ascii_error_json(err_msg)
            print(f"error: {err_msg}", file=sys.stderr)
            return 2

        try:
            _write_and_flush_stdout(rendered)
        except (OSError, UnicodeEncodeError) as out_err:
            if isinstance(out_err, BrokenPipeError):
                _silence_broken_stdout()
            print(f"error: output failed: {out_err}", file=sys.stderr)
            return 2
        return exit_code

    # ストリーミング単一JSON出力:
    # ①一時ファイル書込+fsync → ②前半（比較・構築本体）を flush → ③os.replace 確定 → ④後半（実際の成否）を flush。
    # 出力不可・パイプ切断時は os.replace 前に abort し、os.replace 失敗時は後半で baseline_updated=false を返す。
    if as_json:
        prefix = _build_streaming_json_prefix(result)
        ok_suffix = _build_streaming_json_suffix(
            baseline_updated=True,
            status=result["status"],
        )
    else:
        prefix = stream_text_prefix
        ok_suffix = stream_text_ok_suffix

    try:
        prefix.encode(out_encoding)
        ok_suffix.encode(out_encoding)
    except UnicodeEncodeError as enc_err:
        err_msg = f"stdout encoding failed ({out_encoding}): {enc_err}"
        if as_json:
            _emit_ascii_error_json(err_msg)
        print(f"error: {err_msg}", file=sys.stderr)
        return 2

    # 失敗時は main() の例外ハンドラが単一エラーJSON（baseline_updated=false, status=error, exit 2）を返す
    staged = trace_index.stage_baseline_index(root_real, pending_candidate)

    try:
        _write_and_flush_stdout(prefix)
    except (OSError, UnicodeEncodeError) as out_err:
        staged.abort()
        if isinstance(out_err, BrokenPipeError):
            _silence_broken_stdout()
        print(f"error: output failed: {out_err} (baseline preserved)", file=sys.stderr)
        return 2

    commit_error_msg: str | None = None
    try:
        staged.commit()
    except Exception as commit_err:
        staged.abort()
        err_detail = str(commit_err) if isinstance(commit_err, OSError) else f"{type(commit_err).__name__}: {commit_err}"
        commit_error_msg = f"baseline commit failed: {err_detail}"
        print(f"error: {commit_error_msg}", file=sys.stderr)

    if commit_error_msg is None:
        final_suffix = ok_suffix
        final_rc = exit_code
    else:
        if as_json:
            final_suffix = _build_streaming_json_suffix(
                baseline_updated=False,
                status="error",
                error=commit_error_msg,
            )
            try:
                final_suffix.encode(out_encoding)
            except UnicodeEncodeError:
                final_suffix = _build_streaming_json_suffix(
                    baseline_updated=False,
                    status="error",
                    error=commit_error_msg,
                    ensure_ascii=True,
                )
        else:
            final_suffix = "  status=ERROR updated=False\n"
        final_rc = 2

    try:
        _write_and_flush_stdout(final_suffix)
    except (OSError, UnicodeEncodeError) as post_err:
        if isinstance(post_err, BrokenPipeError):
            _silence_broken_stdout()
        print(f"error: output failed after commit: {post_err}", file=sys.stderr)
        return 2

    return final_rc


def _cmd_trace_build(args: argparse.Namespace) -> int:
    root_real = resolve_root(
        args.root,
        None,
        allow_parent_fallback=False,
        require_explicit=True,
        missing_hint="<root>",
    )
    result, exit_code, pending_candidate = trace_index.compute_trace_build(
        root_real,
        strict=args.strict,
        allow_unparseable=args.allow_unparseable,
    )
    body_lines = _format_trace_build_body_lines(result)
    return _emit_with_optional_baseline_commit(
        root_real=root_real,
        result=result,
        exit_code=exit_code,
        pending_candidate=pending_candidate,
        as_json=args.as_json,
        full_text=_format_trace_build_text(result),
        stream_text_prefix=(
            f"[TRACE BUILD] index={result['index_path']}\n"
            + ("\n".join(body_lines) + "\n" if body_lines else "")
        ),
        stream_text_ok_suffix=f"  status={result['status'].upper()} updated=True\n",
    )


def _cmd_trace_diff(args: argparse.Namespace) -> int:
    root_real = resolve_root(
        args.root,
        None,
        allow_parent_fallback=False,
        require_explicit=True,
        missing_hint="<root>",
    )
    result, exit_code, pending_candidate = trace_index.compute_trace_diff(
        root_real,
        update_baseline=args.update_baseline,
        include_cosmetic=args.include_cosmetic,
        strict=args.strict,
    )
    body_lines = _format_trace_diff_body_lines(result)
    return _emit_with_optional_baseline_commit(
        root_real=root_real,
        result=result,
        exit_code=exit_code,
        pending_candidate=pending_candidate,
        as_json=args.as_json,
        full_text=_format_trace_diff_text(result),
        stream_text_prefix=(
            f"[TRACE DIFF] impacted_ids={result['impacted_ids']}\n"
            + ("\n".join(body_lines) + "\n" if body_lines else "")
        ),
        stream_text_ok_suffix=f"  status={result['status'].upper()} updated=True\n",
    )


def _format_retire_text(result: dict[str, Any]) -> str:
    lines = [
        f"[RETIRE: {str(result.get('status', '')).upper()}] tx_id={result.get('tx_id')} "
        f"generation_id={result.get('generation_id')}",
    ]
    for rp in result.get("retired_paths", []):
        lines.append(f"  - retired: {rp}")
    for rep in result.get("replaced_paths", []):
        lines.append(f"  - replaced: {rep}")
    for inc in result.get("dangling_incoming_links", []):
        lines.append(f"  - incoming: {inc['source']}:L{inc['line']} -> {inc['raw_link']}")
    if result.get("error"):
        lines.append(f"  - error: {result['error']}")
    return "\n".join(lines)


def _format_reverse_text(result: dict[str, Any]) -> str:
    lines = [
        f"[REVERSE: {str(result.get('status', '')).upper()}] doc_type={result.get('doc_type')} "
        f"tier={result.get('tier')} mode={result.get('mode', 'code_and_req')} facts={len(result.get('facts', []))}",
    ]
    if result.get("out_path"):
        lines.append(f"  - out: {result['out_path']}")
    git_hist = result.get("git_history")
    if isinstance(git_hist, dict) and git_hist.get("available"):
        lines.append(
            f"  - git: since={git_hist.get('since_commit') or 'HEAD'} commits={len(git_hist.get('commits', []))}"
        )
    ctx_logs = result.get("context_logs")
    if isinstance(ctx_logs, list) and ctx_logs:
        lines.append(f"  - context_logs: {len(ctx_logs)}")
    for d in result.get("diagnostics", []):
        lines.append(f"  - [{d.get('severity', 'info')}] {d.get('code', '')}: {d.get('message', '')}")
    if result.get("error"):
        lines.append(f"  - error: {result['error']}")
    return "\n".join(lines)


def _cmd_retire(args: argparse.Namespace) -> int:
    if args.resume and args.abort:
        raise SeihonPathError("--resume と --abort は同時に指定できない")
    if args.resume or args.abort:
        if (
            args.doc_paths
            or args.reason
            or args.replace_with
            or args.allow_dangling_incoming
            or args.force
        ):
            raise SeihonPathError("--resume / --abort 指定時は文書パスや退避オプションを併用できない")
        root_real = resolve_root(
            args.root,
            None,
            allow_parent_fallback=False,
            require_explicit=False,
            missing_hint="--root",
        )
        if args.resume:
            result, rc = retire_doc.run_retire_resume(root_real, args.resume)
        else:
            result, rc = retire_doc.run_retire_abort(root_real, args.abort)
    else:
        if not args.doc_paths:
            raise SeihonPathError("退避対象ドキュメントを1件以上指定すること")
        root_real = resolve_root(
            args.root,
            args.doc_paths[0],
            allow_parent_fallback=False,
            require_explicit=False,
            missing_hint="--root",
        )
        result, rc = retire_doc.run_retire(
            root_real,
            args.doc_paths,
            reasons=args.reason,
            replace_with=args.replace_with or None,
            allow_dangling_incoming=args.allow_dangling_incoming,
            force=args.force,
            base_dir=Path.cwd().resolve(),
        )

    if args.as_json:
        _print_json(result)
    else:
        print(_format_retire_text(result))
    return rc


def _cmd_reverse(args: argparse.Namespace) -> int:
    root_real = resolve_root(
        args.root,
        args.doc_path,
        allow_parent_fallback=False,
        require_explicit=False,
        missing_hint="--root",
    )
    result, rc = extract_skeleton.run_reverse(
        root_real,
        args.doc_path,
        args.doc_type,
        out_path=args.out,
        context_logs=args.context_log,
        base_dir=Path.cwd().resolve(),
    )
    if args.as_json:
        _print_json(result)
    else:
        print(_format_reverse_text(result))
    return rc


def _cmd_serve(args: argparse.Namespace) -> int:
    import importlib

    viewer_server = importlib.import_module("viewer.server")
    return viewer_server.serve_viewer(
        project_root=args.project_root,
        registry_path=args.registry,
        port=args.port,
        cwd=Path.cwd().resolve(),
    )


def build_parser() -> argparse.ArgumentParser:
    """全パーサーに allow_abbrev=False を設定した引数パーサーを構築する（SEC-10-A3）。"""
    parser = argparse.ArgumentParser(
        prog="seihon_cli.py",
        description="seihon v2 統合CLI",
        allow_abbrev=False,
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    p_check = subparsers.add_parser(
        "check",
        help="単一ドキュメントの機械判定を実行する",
        allow_abbrev=False,
    )
    p_check.add_argument("path", help="検査対象 Markdown ファイルパス")
    p_check.add_argument("doc_type", help="文書種別（例: srs, design-doc, adr）")
    p_check.add_argument("--root", default=None, help="プロジェクトルート明示指定")
    p_check.add_argument("--glossary", default=None, help="用語集 Markdown パス（プロジェクト外可）")
    p_check.add_argument("--context", default=None, help="用語集照合時の対象コンテキスト名")
    p_check.add_argument("--tone", action="store_true", help="対外文体検疫を追加実行する")
    p_check.add_argument("--json", action="store_true", dest="as_json", help="JSON形式で出力する")
    p_check.set_defaults(handler=_cmd_check)

    p_trace = subparsers.add_parser(
        "trace",
        help="定義IDとコードの追跡索引を構築・比較する",
        allow_abbrev=False,
    )
    trace_sub = p_trace.add_subparsers(dest="trace_command", required=True)

    p_tb = trace_sub.add_parser(
        "build",
        help="基準索引（.seihon/trace-index.json）を構築・再構築する",
        allow_abbrev=False,
    )
    p_tb.add_argument("root", help="プロジェクトルートディレクトリ")
    p_tb.add_argument("--strict", action="store_true", help="未宣言参照を error 扱いとする")
    p_tb.add_argument(
        "--allow-unparseable",
        action="store_true",
        help="解析不能ファイルがあっても基準索引を書き込む",
    )
    p_tb.add_argument("--json", action="store_true", dest="as_json", help="JSON形式で出力する")
    p_tb.set_defaults(handler=_cmd_trace_build)

    p_td = trace_sub.add_parser(
        "diff",
        help="基準索引と現行走査を比較し影響定義を抽出する",
        allow_abbrev=False,
    )
    p_td.add_argument("root", help="プロジェクトルートディレクトリ")
    p_td.add_argument(
        "--update-baseline",
        action="store_true",
        help="基準有効かつ error/unparseable 0件のとき比較後に基準索引を更新する",
    )
    p_td.add_argument(
        "--include-cosmetic",
        action="store_true",
        help="moved / cosmetic_only の変更も出力に含める",
    )
    p_td.add_argument("--strict", action="store_true", help="未宣言参照を error 扱いとする")
    p_td.add_argument("--json", action="store_true", dest="as_json", help="JSON形式で出力する")
    p_td.set_defaults(handler=_cmd_trace_diff)

    p_retire = subparsers.add_parser(
        "retire",
        help="現行文書を同階層 old/ へ非破壊退避（または検証済み候補と置換・復旧）する",
        allow_abbrev=False,
    )
    p_retire.add_argument("doc_paths", nargs="*", help="退避対象ドキュメントパス（--resume/--abort時は省略）")
    p_retire.add_argument(
        "--reason",
        nargs="+",
        action="extend",
        default=[],
        help="陳腐化理由（複数指定可）",
    )
    p_retire.add_argument(
        "--replace-with",
        nargs="+",
        action="extend",
        default=[],
        help="置換候補ファイルパス（.seihon/staging/<tx_id>/ 配下限定）",
    )
    p_retire.add_argument("--resume", default=None, help="未完了トランザクションの残置換を完遂する tx_id")
    p_retire.add_argument("--abort", default=None, help="未完了トランザクションを中止し原本を完全復元する tx_id")
    p_retire.add_argument("--root", default=None, help="プロジェクトルート明示指定")
    p_retire.add_argument(
        "--allow-dangling-incoming",
        action="store_true",
        help="現行他文書からの着信リンクがあっても警告記録付きで単独退避を許可する",
    )
    p_retire.add_argument(
        "--force",
        action="store_true",
        help="同一状態抑止を無視して連番で新規履歴を作成する",
    )
    p_retire.add_argument("--json", action="store_true", dest="as_json", help="JSON形式で出力する")
    p_retire.set_defaults(handler=_cmd_retire)

    p_reverse = subparsers.add_parser(
        "reverse",
        help="全21種3層判定と4種一次データ証拠束JSONを抽出する（現行仕様書は読取専用）",
        allow_abbrev=False,
    )
    p_reverse.add_argument("doc_path", help="対象ドキュメントパス")
    p_reverse.add_argument("doc_type", help="文書種別（正式21種ID）")
    p_reverse.add_argument("--root", default=None, help="プロジェクトルート明示指定")
    p_reverse.add_argument("--out", default=None, help="事実骨格JSONの出力先パス（対象文書の上書き禁止）")
    p_reverse.add_argument(
        "--context-log",
        action="append",
        default=None,
        help="会話・PR・判断記録の読取専用ログファイルパス（複数指定可・プロジェクト外可）",
    )
    p_reverse.add_argument("--json", action="store_true", dest="as_json", help="JSON形式で出力する")
    p_reverse.set_defaults(handler=_cmd_reverse)

    p_serve = subparsers.add_parser(
        "serve",
        help="専用ローカル閲覧アプリ（127.0.0.1・読取専用）を起動する",
        allow_abbrev=False,
    )
    p_serve.add_argument(
        "project_root",
        nargs="?",
        default=None,
        help="プロジェクトルートディレクトリ（省略時は .seihon/ または .git を親探索）",
    )
    p_serve.add_argument(
        "--port",
        type=int,
        default=8780,
        help="待受ポート番号（既定: 8780、0 で自動割当）",
    )
    p_serve.add_argument(
        "--registry",
        nargs="?",
        const=str(Path.home() / ".config" / "seihon" / "projects.json"),
        default=None,
        help="複数プロジェクト登録 JSON パス（値省略時は ~/.config/seihon/projects.json）",
    )
    p_serve.set_defaults(handler=_cmd_serve)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:
        return 2 if e.code != 0 else 0

    try:
        return args.handler(args)
    except Exception as e:
        as_json = getattr(args, "as_json", False)
        err_msg = str(e) if isinstance(e, (SeihonPathError, SeihonJsonError, OSError)) else f"{type(e).__name__}: {e}"
        try:
            if as_json:
                cmd = getattr(args, "command", None)
                payload: dict[str, Any] = {"status": "error", "error": err_msg}
                if cmd == "trace":
                    payload["baseline_updated"] = False
                try:
                    _print_json(payload)
                    sys.stdout.flush()
                except UnicodeEncodeError:
                    if cmd == "trace":
                        _emit_ascii_error_json(err_msg)
                    else:
                        _write_and_flush_stdout(
                            json.dumps(payload, ensure_ascii=True, indent=2, allow_nan=False) + "\n"
                        )
            else:
                print(f"error: {err_msg}", file=sys.stderr)
        except BrokenPipeError:
            _silence_broken_stdout()
        except (OSError, UnicodeEncodeError):
            pass
        return 2


if __name__ == "__main__":
    sys.exit(main())
