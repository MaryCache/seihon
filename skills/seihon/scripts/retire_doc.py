#!/usr/bin/env python3
"""seihon v2 非破壊文書退避・リンク再相対化・トランザクション復旧エンジン。

仕様契約: skills/seihon/references/v2-contracts.md §3・§6・§7、ADR-0002
責務:
- 現行Markdown文書の同階層 `old/` への非上書き連番退避（`YYYY-MM-DD-<name>` / `-02` 以降）
- コードフェンス・インラインコード・絶対URL・ルート相対・ページ内アンカーを保護した相対リンク自動再相対化
  （同一バッチ同時退避先は退避先へ、それ以外は現行側参照先へ再相対化）
- H1直下への冪等退避ヘッダ挿入（`<!-- seihon:retired:start -->` 〜 `<!-- seihon:retired:end -->`）
  および元ファイルのUTF-8 BOM・改行コード（LF/CRLF）保持
- 単独退避での現行他文書からの着信相対リンク事前検査（既定拒否・`--allow-dangling-incoming` で警告記録付き許可）
- 置換モード（`--replace-with`）の新規候補の `.seihon/staging/<tx_id>/` 隔離強制
- 原本未加工バイト列バックアップ（`.seihon/tx/<tx_id>/backups/`）＋`tx.json` による `partial_failed` 保護と
  `--resume` 完遂／`--abort` 原本完全復元
"""
from __future__ import annotations

import contextlib
import errno
import ctypes
import errno
import hashlib
import html.entities
import json
import os
import posixpath
import re
import shutil
import stat
import sys
import urllib.parse
import uuid
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows 環境フォールバック
    fcntl = None  # type: ignore[assignment]

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from seihon_fs import (
    SeihonJsonError,
    SeihonPathError,
    _fsync_dir,
    atomic_write_bytes,
    atomic_write_json,
    ensure_within_root,
    is_excluded_dir_name,
    iter_active_files,
    load_json_strict,
    read_utf8_bounded,
    to_posix_relpath,
    validate_path_chars,
)
import trace_index

_RETIRE_START = "<!-- seihon:retired:start -->"
_RETIRE_END = "<!-- seihon:retired:end -->"
_TX_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_GEN_ID_RE = re.compile(r"^gen-[0-9]{8}-[0-9a-f]{8}$")
_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_FENCE_OPEN_RE = re.compile(
    r"^[ \t]*(?:(?:>[ \t]*|(?:[-+*]|\d+[.)])[ \t]+)*)(`{3,}|~{3,})(.*)$"
)
_LIST_ITEM_RE = re.compile(r"^([ \t]*(?:>[ \t]*)*(?:[-+*]|\d+[.)])[ \t]+)")
_H1_RE = re.compile(r"^ {0,3}#[ \t]+\S")
_HEADING_RE = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$")
_REF_DEF_BODY_RE = re.compile(r"^(\[[^\]\r\n]+\]:[ \t]*)(<[^>\r\n]+>|[^\s\r\n]+)(.*)$")
_REF_LABEL_BODY_RE = re.compile(r"^\[[^\]\r\n]+\]:[ \t]*$")
_REF_NEXT_DEST_RE = re.compile(
    r"^((?:[ \t]{0,3}>[ \t]*)*[ \t]*)(<[^>\r\n]+>|[^\s\r\n]+)(.*)$"
)
_MD_EXTS = frozenset({".md", ".markdown"})


@dataclass
class _MarkdownLink:
    """Markdown内の1つのリンク・画像・参照定義の出現位置とリンク先。"""

    kind: str  # "inline" | "image" | "refdef"
    line: int
    dest_start: int  # テキスト全体の文字オフセット（`<` を除いたパス本体開始）
    dest_end: int  # テキスト全体の文字オフセット（`>` を除いたパス本体終端）
    raw_dest: str
    wrapped_angles: bool


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _utc_date_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _detect_eol(text: str) -> str:
    """元文書の改行規約（CRLF または LF）を判定する。"""
    crlf_count = text.count("\r\n")
    lf_only_count = text.count("\n") - crlf_count
    return "\r\n" if crlf_count > 0 and crlf_count >= lf_only_count else "\n"


def _normalize_to_lf(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _encode_preserving_bom_and_eol(text_lf: str, *, has_bom: bool, eol: str) -> bytes:
    body = text_lf.replace("\n", eol)
    raw = body.encode("utf-8")
    return (b"\xef\xbb\xbf" + raw) if has_bom else raw


_COMMONMARK_ASCII_PUNCT = frozenset("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~")


def _is_md_blank_line(text: str) -> bool:
    """CommonMark §2.2 に従い、空行を ASCII 空白（U+0020）とタブ（U+0009）のみで構成される行に限定して判定する（N17-01対策）。"""
    return text.strip(" \t") == ""


_MD_DEST_UNESCAPE_RE = re.compile(
    r"\\([!\"#$%&'()*+,\-./:;<=>?@\[\\\]^_`{|}~])"
    r"|&(?:#[0-9]{1,7}|#[xX][0-9a-fA-F]{1,6}|[A-Za-z][A-Za-z0-9]{1,31});"
)


def _unescape_markdown_dest(raw_dest: str) -> str:
    """CommonMark §2.4/§2.5 に従いMarkdownリンク先のバックスラッシュエスケープと厳密HTML5文字参照を復号する（M13-02対策）。"""

    def _repl(m: re.Match[str]) -> str:
        if m.group(1) is not None:
            return m.group(1)
        ent = m.group(0)
        if ent.startswith("&#"):
            num_str = ent[2:-1]
            try:
                cp = int(num_str[1:], 16) if num_str[0] in ("x", "X") else int(num_str, 10)
            except ValueError:
                return ent
            if cp == 0 or cp > 0x10FFFF or 0xD800 <= cp <= 0xDFFF:
                return "\ufffd"
            return chr(cp)
        # CommonMark §2.5: 名前付き文字参照はセミコロン込みの完全一致が HTML5 辞書にある場合のみ復号（未知 `&copycat;` 等は原文保持）
        exact = html.entities.html5.get(ent[1:])
        return exact if exact is not None else ent

    return _MD_DEST_UNESCAPE_RE.sub(_repl, raw_dest)


def _split_raw_dest_suffix_for_output(raw_dest: str, *, wrapped_angles: bool) -> str:
    """元のクエリ・フラグメントの文字参照/エスケープ表現を保持しつつMarkdown構文破壊を防ぐ出力用サフィックスを返す（M14-01対策）。"""
    # トークン単位（エスケープ/文字参照/通常1文字）で走査し、最初に復号結果が `?` または `#` となる位置で分離する
    pos = 0
    n = len(raw_dest)
    suffix_raw = ""
    while pos < n:
        m = _MD_DEST_UNESCAPE_RE.match(raw_dest, pos)
        if m is not None:
            tok_raw = m.group(0)
            tok_dec = _unescape_markdown_dest(tok_raw)
            tok_end = m.end()
        else:
            tok_raw = raw_dest[pos]
            tok_dec = tok_raw
            tok_end = pos + 1
        if tok_dec in ("?", "#"):
            sep = tok_dec
            suffix_raw = sep + raw_dest[tok_end:]
            break
        pos = tok_end
    if not suffix_raw:
        return ""
    if wrapped_angles:
        out_chars: list[str] = []
        i = 0
        slen = len(suffix_raw)
        while i < slen:
            if suffix_raw[i] == "\\" and i + 1 < slen and suffix_raw[i + 1] in _COMMONMARK_ASCII_PUNCT:
                # CommonMark §6.3 の山括弧内 ASCII 記号バックスラッシュエスケープ（`\<`・`\>`・`\\` 等）を破壊せず保持する
                out_chars.append(suffix_raw[i : i + 2])
                i += 2
                continue
            ch = suffix_raw[i]
            if ch in ("\r", "\n", "<", ">"):
                out_chars.append(f"%{ord(ch):02X}")
            else:
                out_chars.append(ch)
            i += 1
        return "".join(out_chars)
    # 非山括弧形式では未エスケープ空白・制御文字をパーセント符号化し、括弧不均衡があれば未エスケープ括弧のみ安全符号化する
    out_chars = []
    for ch in suffix_raw:
        if ch in (" ", "\t", "\r", "\n") or ord(ch) < 0x20:
            out_chars.append(f"%{ord(ch):02X}")
        else:
            out_chars.append(ch)
    cand = "".join(out_chars)
    depth = 0
    balanced = True
    i = 0
    clen = len(cand)
    while i < clen:
        if cand[i] == "\\" and i + 1 < clen and cand[i + 1] in _COMMONMARK_ASCII_PUNCT:
            i += 2
            continue
        if cand[i] == "(":
            depth += 1
        elif cand[i] == ")":
            depth -= 1
            if depth < 0:
                balanced = False
                break
        i += 1
    if not balanced or depth != 0:
        escaped_out: list[str] = []
        i = 0
        while i < clen:
            if cand[i] == "\\" and i + 1 < clen and cand[i + 1] in _COMMONMARK_ASCII_PUNCT:
                escaped_out.append(cand[i : i + 2])
                i += 2
                continue
            if cand[i] == "(":
                escaped_out.append("%28")
            elif cand[i] == ")":
                escaped_out.append("%29")
            else:
                escaped_out.append(cand[i])
            i += 1
        cand = "".join(escaped_out)
    return cand


def _is_relative_file_link(dest: str) -> bool:
    """再相対化の対象となる相対ファイルリンクかを判定する（URL・ルート相対・ページ内アンカーを除外）。"""
    trimmed = _unescape_markdown_dest(dest).strip()
    if not trimmed:
        return False
    if trimmed.startswith("#") or trimmed.startswith("?") or trimmed.startswith("/"):
        return False
    if trimmed.startswith("//"):
        return False
    if _SCHEME_RE.match(trimmed):
        return False
    return True


def _split_dest_suffix(dest: str) -> tuple[str, str, str]:
    """リンク先をCommonMark復号後に `(path_part, query_part, fragment_part)` へ分解する（M13-02対策）。"""
    unescaped = _unescape_markdown_dest(dest)
    if "#" in unescaped:
        before_hash, frag = unescaped.split("#", 1)
        frag_part = "#" + frag
    else:
        before_hash, frag_part = unescaped, ""
    if "?" in before_hash:
        path_part, query = before_hash.split("?", 1)
        query_part = "?" + query
    else:
        path_part, query_part = before_hash, ""
    return path_part, query_part, frag_part


def _line_offsets(text: str) -> list[int]:
    starts = [0]
    for idx, ch in enumerate(text):
        if ch == "\n":
            starts.append(idx + 1)
    return starts


def _offset_to_line(line_starts: list[int], offset: int) -> int:
    lo, hi = 0, len(line_starts) - 1
    while lo <= hi:
        mid = (lo + hi) // 2
        if line_starts[mid] <= offset:
            lo = mid + 1
        else:
            hi = mid - 1
    return max(0, hi) + 1


def _consume_ws_columns(
    line: str,
    pos: int,
    col: int,
    pending_sp: int,
    max_cols: int | None,
) -> tuple[int, int, int, int]:
    """CommonMark §2.2 の4列タブストップ規則で空白・タブを最大 `max_cols` 列（Noneは無制限）消費する。"""
    n = len(line)
    consumed = 0
    while max_cols is None or consumed < max_cols:
        if pending_sp > 0:
            take = pending_sp if max_cols is None else min(pending_sp, max_cols - consumed)
            pending_sp -= take
            col += take
            consumed += take
            continue
        if pos >= n:
            break
        ch = line[pos]
        if ch == " ":
            pos += 1
            col += 1
            consumed += 1
        elif ch == "\t":
            tab_w = 4 - (col % 4)
            pos += 1
            if max_cols is not None and consumed + tab_w > max_cols:
                need = max_cols - consumed
                col += need
                consumed += need
                pending_sp = tab_w - need
            else:
                col += tab_w
                consumed += tab_w
        else:
            break
    return pos, col, pending_sp, consumed


def _peek_ws_columns(line: str, pos: int, col: int, pending_sp: int) -> tuple[int, int, int, int]:
    """現在位置から続く全空白・タブの展開列幅と終端カーソル `(end_pos, end_col, 0, total_cols)` を返す。"""
    return _consume_ws_columns(line, pos, col, pending_sp, None)


def _strip_single_bq_cur(
    line: str,
    pos: int,
    col: int,
    pending_sp: int,
    *,
    allow_indented: bool = False,
) -> tuple[int, int, int] | None:
    """CommonMark 規則で最大3列空白（開いている引用継続時は4列以上も許容）＋`>`＋任意1列空白（タブの部分消費含む）を1段だけ剥がす（M43-01対策）。"""
    p2, c2, sp2, ws = _peek_ws_columns(line, pos, col, pending_sp)
    if (allow_indented or ws <= 3) and p2 < len(line) and line[p2] == ">":
        p2 += 1
        c2 += 1
        # `>` 直後の optional space は最大1列のみ消費（タブなら残り列を pending_sp に保持）
        p3, c3, sp3, _ = _consume_ws_columns(line, p2, c2, sp2, 1)
        return p3, c3, sp3
    return None


_LIST_MARKER_RE = re.compile(r"[-+*]|[0-9]{1,9}[.)]")


def _precompute_line_tail_info(line: str) -> tuple[int, int, int]:
    """1行の末尾非空白位置とテーマ区切り（水平線）成立可能範囲 `(last_non_ws, tb_earliest, tb_latest)` を O(N) で事前計算する（N25-01対策）。"""
    n = len(line)
    last_non_ws = n - 1
    while last_non_ws >= 0 and line[last_non_ws] in (" ", "\t"):
        last_non_ws -= 1
    if last_non_ws < 0:
        return -1, n + 1, -1
    ch_end = line[last_non_ws]
    if ch_end not in ("-", "*", "_"):
        return last_non_ws, n + 1, -1
    count = 0
    tb_earliest = n + 1
    tb_latest = -1
    i = last_non_ws
    while i >= 0:
        ch = line[i]
        if ch == ch_end:
            count += 1
            tb_earliest = i
            if count == 3:
                tb_latest = i
        elif ch not in (" ", "\t"):
            break
        i -= 1
    if count < 3:
        return last_non_ws, n + 1, -1
    return last_non_ws, tb_earliest, tb_latest


def _match_list_marker_cur(
    line: str,
    pos: int,
    col: int,
    pending_sp: int,
    *,
    in_paragraph: bool = False,
    last_non_ws: int | None = None,
) -> tuple[int, int, int, int] | None:
    """CommonMark 規則（ASCII数字限定・段落中断条件含む）でリストマーカーを検出し `(new_pos, new_col, new_pending, content_width)` を返す（M25-01・N25-01対策）。"""
    p2, c2, sp2, ws = _peek_ws_columns(line, pos, col, pending_sp)
    if ws > 3 or p2 >= len(line):
        return None
    m = _LIST_MARKER_RE.match(line, p2)
    if not m:
        return None
    marker_text = m.group(0)
    marker_len = len(marker_text)
    after_m_pos = p2 + marker_len
    after_m_col = c2 + marker_len
    if after_m_pos < len(line) and line[after_m_pos] not in (" ", "\t"):
        return None
    if last_non_ws is not None:
        is_empty_item = after_m_pos > last_non_ws
    else:
        ws_end_pos, ws_end_col, ws_end_sp, after_ws = _peek_ws_columns(line, after_m_pos, after_m_col, 0)
        is_empty_item = after_m_pos >= len(line) or ws_end_pos >= len(line)
    # CommonMark §5.2: 段落継続中は空リスト項目および数値1以外の順序付きリストは段落を中断しない（M26-02対策）
    if in_paragraph:
        if is_empty_item:
            return None
        if marker_text[0] in "0123456789" and int(marker_text[:-1]) != 1:
            return None
    if is_empty_item:
        content_width = ws + marker_len + 1
        return len(line), after_m_col, 0, content_width
    if last_non_ws is not None:
        ws_end_pos, ws_end_col, ws_end_sp, after_ws = _peek_ws_columns(line, after_m_pos, after_m_col, 0)
    if after_ws == 0:
        return None
    if after_ws <= 4:
        content_width = ws + marker_len + after_ws
        return ws_end_pos, ws_end_col, ws_end_sp, content_width
    p_one, c_one, sp_one, _ = _consume_ws_columns(line, after_m_pos, after_m_col, 0, 1)
    content_width = ws + marker_len + 1
    return p_one, c_one, sp_one, content_width


def _strip_blockquote_prefix(line: str) -> tuple[int, str]:
    """行頭の引用マーカー `>` の深さと残余文字列を CommonMark タブストップ規則で返す。"""
    depth = 0
    pos, col, pending_sp = 0, 0, 0
    while True:
        res = _strip_single_bq_cur(line, pos, col, pending_sp)
        if res is None:
            break
        depth += 1
        pos, col, pending_sp = res
    return depth, (" " * pending_sp) + line[pos:]


def _strip_exact_container_stack(
    line: str,
    stack: tuple[tuple[str, int], ...],
) -> tuple[bool, int, int, int]:
    """確定した親コンテナ列 `stack` のみを4列タブストップで順に剥がし `(継続可否, pos, col, pending_sp)` を返す。"""
    last_non_ws = len(line) - 1
    while last_non_ws >= 0 and line[last_non_ws] in (" ", "\t"):
        last_non_ws -= 1
    pos, col, pending_sp = 0, 0, 0
    for kind, val in stack:
        if kind == "bq":
            # 開いている引用ブロックの継続判定（フェンス・HTMLブロック内を含む）では4空白以上の `>` も統一して剥がす（M45-04対策）
            res = _strip_single_bq_cur(line, pos, col, pending_sp, allow_indented=True)
            if res is None:
                return False, pos, col, pending_sp
            pos, col, pending_sp = res
        else:
            if pos > last_non_ws:
                # 空行でリストは継続し得るが、内側に引用コンテナが残っていれば継続判定を続行する（M27-01対策）
                pos = len(line)
                pending_sp = 0
                continue
            p2, c2, sp2, consumed = _consume_ws_columns(line, pos, col, pending_sp, val)
            if consumed < val:
                return False, pos, col, pending_sp
            pos, col, pending_sp = p2, c2, sp2
    return True, pos, col, pending_sp


_THEMATIC_BREAK_RE = re.compile(r"^(?:(?:-[ \t]*){3,}|(?:\*[ \t]*){3,}|(?:_[ \t]*){3,})$")


def _parse_line_containers_with_empty(
    line: str,
    active_stack: list[tuple[str, int]],
    *,
    in_paragraph: bool,
    active_empty_list: list[bool] | None = None,
) -> tuple[list[tuple[str, int]], list[bool], int, int, int, bool]:
    """現在行のコンテナ列（引用・リストの任意ネスト・空リスト1空行終了・水平線優先）を行長 O(N) で解決する（M24-01・N25-01対策）。"""
    last_non_ws, tb_earliest, tb_latest = _precompute_line_tail_info(line)
    matched_stack: list[tuple[str, int]] = []
    matched_empty: list[bool] = []
    pos, col, pending_sp = 0, 0, 0
    for idx_s, (kind, val) in enumerate(active_stack):
        if kind == "bq":
            # 開いている引用ブロックの継続行では4空白以上の `>` も引用継続として剥がす（M43-01対策）
            res = _strip_single_bq_cur(line, pos, col, pending_sp, allow_indented=True)
            if res is None:
                break
            matched_stack.append(("bq", 1))
            matched_empty.append(False)
            pos, col, pending_sp = res
        else:
            was_empty = bool(active_empty_list and idx_s < len(active_empty_list) and active_empty_list[idx_s])
            if pos > last_non_ws:
                # CommonMark §5.2: 空行で始まったリスト項目は最大1空行までで、次の空行で終了する
                if was_empty:
                    break
                matched_stack.append(("list", val))
                matched_empty.append(False)
                pos = len(line)
                pending_sp = 0
                continue
            p2, c2, sp2, consumed = _consume_ws_columns(line, pos, col, pending_sp, val)
            if consumed < val:
                break
            matched_stack.append(("list", val))
            matched_empty.append(False)
            pos, col, pending_sp = p2, c2, sp2

    opened_new = False
    para_ctx = in_paragraph and (len(matched_stack) == len(active_stack))
    while True:
        res_bq = _strip_single_bq_cur(line, pos, col, pending_sp)
        if res_bq is not None:
            matched_stack.append(("bq", 1))
            matched_empty.append(False)
            pos, col, pending_sp = res_bq
            opened_new = True
            para_ctx = False
            continue
        # CommonMark §4.1 / §5.2: 水平線とリスト開始子の両方が成立し得る行では事前計算範囲を使い O(1) で水平線を優先する（M24-01・N25-01対策）
        if tb_latest >= 0:
            p_tb, _, _, ws_tb = _peek_ws_columns(line, pos, col, pending_sp)
            if ws_tb <= 3 and tb_earliest <= p_tb <= tb_latest:
                break
        res_list = _match_list_marker_cur(
            line, pos, col, pending_sp, in_paragraph=para_ctx, last_non_ws=last_non_ws
        )
        if res_list is not None:
            pos, col, pending_sp, width = res_list
            matched_stack.append(("list", width))
            matched_empty.append(pos > last_non_ws)
            opened_new = True
            para_ctx = False
            continue
        break
    return matched_stack, matched_empty, pos, col, pending_sp, opened_new


def _parse_line_containers_for_block(
    line: str,
    active_stack: list[tuple[str, int]],
    *,
    in_paragraph: bool,
) -> tuple[list[tuple[str, int]], int, int, int, bool]:
    """現在行のコンテナ列（引用・リストの任意ネスト＋段落中断規則）を解決する。"""
    matched_stack, _, pos, col, pending_sp, opened_new = _parse_line_containers_with_empty(
        line, active_stack, in_paragraph=in_paragraph
    )
    return matched_stack, pos, col, pending_sp, opened_new


_HTML_BLOCK_TYPE6_RE = re.compile(
    r"^</?(?:address|article|aside|base|basefont|blockquote|body|caption|center|col|colgroup|"
    r"dd|details|dialog|dir|div|dl|dt|fieldset|figcaption|figure|footer|form|frame|frameset|"
    r"h[1-6]|head|header|hr|html|iframe|legend|li|link|main|menu|menuitem|nav|noframes|ol|"
    r"optgroup|option|p|param|search|section|summary|table|tbody|td|tfoot|th|thead|title|tr|"
    r"track|ul)(?:[ \t]|/>|>|$)",
    re.IGNORECASE | re.ASCII,
)

_HTML_ATTR_PATTERN = (
    r"""(?:[ \t]+[A-Za-z_:][A-Za-z0-9_.:-]*(?:[ \t]*=[ \t]*(?:[^ \t\r\n\f"'=<>`]+|'[^']*'|"[^"]*"))?)"""
)
_HTML_BLOCK_TYPE7_OPEN_RE = re.compile(
    rf"^<(?!/?(?:pre|script|style|textarea)(?:[ \t]|/>|>|$))[A-Za-z][A-Za-z0-9-]*{_HTML_ATTR_PATTERN}*[ \t]*/?>[ \t]*$",
    re.IGNORECASE | re.ASCII,
)
_HTML_BLOCK_TYPE7_CLOSE_RE = re.compile(
    r"^</[A-Za-z][A-Za-z0-9-]*[ \t]*>[ \t]*$"
)


def _match_html_block_type7_start(rest: str) -> bool:
    """CommonMark §4.6 の Type 7 HTML ブロック（段落非中断・単独タグ行・空行終了）開始かを判定する（M10-01対策）。"""
    return bool(_HTML_BLOCK_TYPE7_OPEN_RE.match(rest) or _HTML_BLOCK_TYPE7_CLOSE_RE.match(rest))


def _match_html_block_start(rest: str) -> int | None:
    """CommonMark §4.6 の段落を中断できる HTML ブロック（Type 1〜6）の開始種別を返す（M8-01・M26-01対策）。"""
    if re.match(r"^<(?:pre|script|style|textarea)(?:[ \t>]|$)", rest, re.IGNORECASE | re.ASCII):
        return 1
    if rest.startswith("<!--"):
        return 2
    if rest.startswith("<?"):
        return 3
    if re.match(r"^<![A-Za-z]", rest):
        return 4
    if rest.startswith("<![CDATA["):
        return 5
    if _HTML_BLOCK_TYPE6_RE.match(rest):
        return 6
    return None


def _html_block_ends_on_line(html_type: int, rest: str) -> bool:
    """CommonMark §4.6 HTML ブロック（Type 1〜5）が当該行で終了するかを判定する（M26-01対策）。"""
    if html_type == 1:
        return bool(re.search(r"</(?:pre|script|style|textarea)>", rest, re.IGNORECASE | re.ASCII))
    if html_type == 2:
        return "-->" in rest
    if html_type == 3:
        return "?>" in rest
    if html_type == 4:
        return ">" in rest
    if html_type == 5:
        return "]]>" in rest
    return False


def _is_fence_open_rest(rest: str) -> bool:
    """`ws <= 3` 剥離済み文字列が CommonMark コードフェンス開始行かを判定する。"""
    m_open = re.match(r"^(`{3,}|~{3,})(.*)$", rest)
    if not m_open:
        return False
    marker = m_open.group(1)
    info = m_open.group(2)
    return not (marker[0] == "`" and "`" in info)


def _is_paragraph_interrupting_content(ws: int, rest: str) -> bool:
    """CommonMark の段落を中断するブロック開始（空行・フェンス・ATX見出し・テーマ区切り・HTMLブロック1〜6）かを判定する。"""
    if _is_md_blank_line(rest):
        return True
    if ws > 3:
        return False
    if _is_fence_open_rest(rest):
        return True
    if re.match(r"^#{1,6}(?:[ \t]+|$)", rest):
        return True
    if _THEMATIC_BREAK_RE.match(rest):
        return True
    if _match_html_block_start(rest) is not None:
        return True
    return False


def _is_refdef_continuation_blocked(
    line: str,
    base_stack: list[tuple[str, int]],
) -> bool:
    """CommonMark §4.7 の参照定義（複数行ラベル／タイトル）の継続行が段落中断ブロックで断絶されるかを判定する（M-05対策）。"""
    _, pos, col, pending_sp, opened_new = _parse_line_containers_for_block(
        line, base_stack, in_paragraph=True
    )
    if opened_new:
        return True
    p2, _, _, ws = _peek_ws_columns(line, pos, col, pending_sp)
    rest = line[p2:]
    if _is_paragraph_interrupting_content(ws, rest):
        return True
    if ws <= 3 and re.match(r"^(?:=+|-+)[ \t]*$", rest):
        return True
    return False


def _strip_refdef_cont_body(line: str, base_stack: list[tuple[str, int]]) -> str:
    """参照定義継続行からコンテナ接頭辞および任意の前置空白を剥がした本文を返す（段落中断規則と一致させるため `in_paragraph=True`・M48-01対策）。"""
    _, pos, col, pending_sp, _ = _parse_line_containers_for_block(line, base_stack, in_paragraph=True)
    p2, _, _, _ = _peek_ws_columns(line, pos, col, pending_sp)
    return line[p2:]


def _scan_md_link_dest_token(
    text: str,
    start: int,
    limit: int,
    *,
    stop_at_top_rparen: bool,
) -> tuple[int, int, bool, int] | None:
    """CommonMark §6.3 のリンク宛先トークン（山括弧／非山括弧）をインライン・参照定義共通で字句解析する（M18-01・M19-01・M20-01・M20-02対策）。

    戻り値: `(dest_start, dest_end, wrapped_angles, token_end)` または None。
    """
    if start >= limit:
        return None
    if text[start] == "<":
        dest_start = start + 1
        j = dest_start
        while j < limit and text[j] not in ("<", ">", "\r", "\n"):
            if text[j] == "\\" and j + 1 < limit and text[j + 1] in _COMMONMARK_ASCII_PUNCT:
                j += 2
                continue
            j += 1
        if j >= limit or text[j] != ">":
            return None
        return dest_start, j, True, j + 1

    dest_start = start
    j = start
    paren_depth = 0
    while j < limit:
        ch = text[j]
        # CommonMark §2.4: バックスラッシュエスケープは ASCII 記号32種のみ有効
        if ch == "\\" and j + 1 < limit and text[j + 1] in _COMMONMARK_ASCII_PUNCT:
            j += 2
            continue
        # CommonMark §6.3: 非山括弧宛先は ASCII 空白（0x20）と ASCII 制御文字（0x00〜0x1F・0x7F）のみを区切りとし、U+00A0/U+3000 等は許容する
        code = ord(ch)
        if code <= 0x20 or code == 0x7F:
            break
        if ch == "(":
            paren_depth += 1
            if paren_depth > 32:
                return None
        elif ch == ")":
            if paren_depth == 0:
                if stop_at_top_rparen:
                    break
                return None
            paren_depth -= 1
        j += 1
    if j == dest_start or paren_depth != 0:
        return None
    return dest_start, j, False, j


def _consume_refdef_lines_in_block(
    lines: list[str],
    start_idx: int,
    base_stack: list[tuple[str, int]],
    first_rest: str,
) -> int | None:
    """ブロック解析段階で CommonMark §4.7 参照リンク定義（複数行ラベル・次行URL・単行/複数行タイトル）の終端行を算出する（M10-01対策）。"""
    if not first_rest.startswith("["):
        return None
    n_lines = len(lines)
    cur_line = start_idx
    cur_body = first_rest
    pos = 1
    label_chars = 0
    has_non_ws = False
    colon_line: int | None = None
    after_colon_text = ""

    while cur_line < n_lines:
        blen = len(cur_body)
        while pos < blen:
            ch = cur_body[pos]
            if ch == "\\" and pos + 1 < blen and cur_body[pos + 1] in _COMMONMARK_ASCII_PUNCT:
                has_non_ws = True
                label_chars += 2
                pos += 2
                if label_chars > 999:
                    return None
                continue
            if ch == "[":
                return None
            if ch == "]":
                if not has_non_ws:
                    return None
                if pos + 1 < blen and cur_body[pos + 1] == ":":
                    colon_line = cur_line
                    after_colon_text = cur_body[pos + 2 :]
                    break
                return None
            if not ch.isspace():
                has_non_ws = True
            label_chars += 1
            if label_chars > 999:
                return None
            pos += 1
        if colon_line is not None:
            break
        cur_line += 1
        if cur_line >= n_lines or _is_refdef_continuation_blocked(lines[cur_line], base_stack):
            return None
        cur_body = _strip_refdef_cont_body(lines[cur_line], base_stack)
        if _is_md_blank_line(cur_body):
            return None
        label_chars += 1
        pos = 0

    if colon_line is None:
        return None

    rem = after_colon_text.lstrip(" \t")
    dest_line: int
    after_dest_tail: str
    if rem:
        dest_tok = _scan_md_link_dest_token(rem, 0, len(rem), stop_at_top_rparen=False)
        if dest_tok is None:
            return None
        dest_line = colon_line
        after_dest_tail = rem[dest_tok[3] :]
    else:
        dest_line = colon_line + 1
        if dest_line >= n_lines or _is_refdef_continuation_blocked(lines[dest_line], base_stack):
            return None
        next_body = _strip_refdef_cont_body(lines[dest_line], base_stack)
        if _is_md_blank_line(next_body):
            return None
        if next_body.startswith("[") and re.match(r"^\[(?:\\.|[^\[\]\\])+\]:", next_body):
            return None
        dest_tok = _scan_md_link_dest_token(next_body, 0, len(next_body), stop_at_top_rparen=False)
        if dest_tok is None:
            return None
        after_dest_tail = next_body[dest_tok[3] :]

    def _scan_title_lines(t_line: int, t_text: str) -> int | None:
        if not t_text or t_text[0] not in ('"', "'", "("):
            return None
        open_ch = t_text[0]
        close_ch = ")" if open_ch == "(" else open_ch
        cl = t_line
        ct = t_text
        p = 1
        while cl < n_lines:
            tl = len(ct)
            while p < tl:
                c = ct[p]
                if c == "\\" and p + 1 < tl and ct[p + 1] in _COMMONMARK_ASCII_PUNCT:
                    p += 2
                    continue
                if open_ch == "(" and c == "(":
                    return None
                if c == close_ch:
                    return cl if re.match(r"^[ \t]*$", ct[p + 1 :]) else None
                p += 1
            cl += 1
            if cl >= n_lines or _is_refdef_continuation_blocked(lines[cl], base_stack):
                return None
            ct = _strip_refdef_cont_body(lines[cl], base_stack)
            if _is_md_blank_line(ct):
                return None
            p = 0
        return None

    end_line = dest_line
    if not _is_md_blank_line(after_dest_tail):
        if after_dest_tail[0] not in (" ", "\t"):
            return None
        t_end = _scan_title_lines(dest_line, after_dest_tail.lstrip(" \t"))
        if t_end is None:
            return None
        end_line = t_end
    else:
        nt_line = dest_line + 1
        if nt_line < n_lines and not _is_refdef_continuation_blocked(lines[nt_line], base_stack):
            nt_body = _strip_refdef_cont_body(lines[nt_line], base_stack)
            if nt_body and nt_body[0] in ('"', "'", "("):
                t_end = _scan_title_lines(nt_line, nt_body)
                if t_end is not None:
                    end_line = t_end
    return end_line


def _analyze_markdown_lines(
    lines: list[str],
) -> tuple[
    list[bool],
    list[bool],
    list[list[tuple[str, int]]],
    list[bool],
    list[int],
    list[tuple[int, int]],
]:
    """単一のCommonMark状態機械で全行の `(フェンスマスク, HTMLブロックマスク, コンテナスタック列, 参照定義開始可能フラグ, ブロックID, 本文開始位置)` を算出する。"""
    masked = [False] * len(lines)
    html_masked = [False] * len(lines)
    line_stacks: list[list[tuple[str, int]]] = [[] for _ in lines]
    can_start_refdef = [False] * len(lines)
    block_ids = [0] * len(lines)
    line_content_starts: list[tuple[int, int]] = [(0, 0) for _ in lines]
    cur_block_id = 0
    in_fence = False
    fence_char = ""
    fence_len = 0
    fence_stack: tuple[tuple[str, int], ...] = ()
    html_block_type: int | None = None
    html_block_stack: tuple[tuple[str, int], ...] = ()
    refdef_until = -1
    active_stack: list[tuple[str, int]] = []
    active_empty_list: list[bool] = []
    in_paragraph = False
    after_refdef = False

    for idx, line in enumerate(lines):
        if idx <= refdef_until:
            new_stack_r, _, _, _, _ = _parse_line_containers_for_block(line, active_stack, in_paragraph=True)
            line_stacks[idx] = list(new_stack_r)
            block_ids[idx] = cur_block_id
            can_start_refdef[idx] = False
            in_paragraph = False
            if idx == refdef_until:
                cur_block_id += 1
                after_refdef = True
            continue

        if in_fence:
            ok, pos, col, pending_sp = _strip_exact_container_stack(line, fence_stack)
            if ok:
                masked[idx] = True
                line_stacks[idx] = list(fence_stack)
                block_ids[idx] = cur_block_id
                p2, _, _, ws = _peek_ws_columns(line, pos, col, pending_sp)
                if ws <= 3:
                    close_m = re.match(rf"^({re.escape(fence_char)}{{{fence_len},}})[ \t]*$", line[p2:])
                    if close_m:
                        in_fence = False
                        fence_char = ""
                        fence_len = 0
                        fence_stack = ()
                        cur_block_id += 1
                continue
            in_fence = False
            fence_char = ""
            fence_len = 0
            fence_stack = ()
            in_paragraph = False
            cur_block_id += 1

        if html_block_type is not None:
            ok_h, pos_h, col_h, pending_h = _strip_exact_container_stack(line, html_block_stack)
            if ok_h:
                rest_h = line[pos_h:]
                if html_block_type in (6, 7) and _is_md_blank_line(rest_h):
                    html_block_type = None
                    html_block_stack = ()
                    in_paragraph = False
                    cur_block_id += 1
                    block_ids[idx] = cur_block_id
                    line_stacks[idx] = list(active_stack)
                    cur_block_id += 1
                    continue
                html_masked[idx] = True
                line_stacks[idx] = list(html_block_stack)
                block_ids[idx] = cur_block_id
                can_start_refdef[idx] = False
                in_paragraph = False
                if _html_block_ends_on_line(html_block_type, rest_h):
                    html_block_type = None
                    html_block_stack = ()
                    cur_block_id += 1
                continue
            html_block_type = None
            html_block_stack = ()
            in_paragraph = False
            cur_block_id += 1

        prev_stack_len = len(active_stack)
        new_stack, new_empty_list, pos, col, pending_sp, opened_new = _parse_line_containers_with_empty(
            line, active_stack, in_paragraph=in_paragraph, active_empty_list=active_empty_list
        )
        line_content_starts[idx] = (pos, pending_sp)
        p2, _, _, ws = _peek_ws_columns(line, pos, col, pending_sp)
        rest = line[p2:]

        # CommonMark §5.1 / §5.2 / §4.7: 段落または参照定義直後の遅延継続行（`> [id]: b.md\n    > [x](a.md)` 等）をインデントコードへ誤分類せず維持する（M9-01・M43-01対策）
        is_lazy_cont = (
            (in_paragraph or after_refdef)
            and not opened_new
            and len(new_stack) < prev_stack_len
            and not _is_paragraph_interrupting_content(ws, rest)
        )
        if is_lazy_cont:
            line_stacks[idx] = list(new_stack)
            can_start_refdef[idx] = False
            block_ids[idx] = cur_block_id
            in_paragraph = True
            after_refdef = False
            continue

        # コンテナ構成が変わった場合（新規引用・リスト開始や終了）は直前の段落・ブロックを終了する
        if opened_new or len(new_stack) != prev_stack_len:
            in_paragraph = False
            after_refdef = False
            cur_block_id += 1
        line_stacks[idx] = list(new_stack)
        active_stack = new_stack
        active_empty_list = new_empty_list
        # CommonMark §4.7: 参照リンク定義は段落を中断できない（段落外かつ非フェンス行からのみ開始可能）
        can_start_refdef[idx] = not in_paragraph

        if _is_md_blank_line(rest):
            in_paragraph = False
            after_refdef = False
            cur_block_id += 1
            block_ids[idx] = cur_block_id
            cur_block_id += 1
            continue

        if ws <= 3:
            # Setext見出し下線（`===` / `---`）は直前の段落を見出しとして確定し段落・ブロックを終了する
            if in_paragraph and re.match(r"^(?:=+|-+)[ \t]*$", rest):
                block_ids[idx] = cur_block_id
                in_paragraph = False
                after_refdef = False
                cur_block_id += 1
                continue
            m_open = re.match(r"^(`{3,}|~{3,})(.*)$", rest)
            if m_open:
                marker = m_open.group(1)
                info = m_open.group(2)
                if not (marker[0] == "`" and "`" in info):
                    cur_block_id += 1
                    in_fence = True
                    fence_char = marker[0]
                    fence_len = len(marker)
                    fence_stack = tuple(new_stack)
                    masked[idx] = True
                    can_start_refdef[idx] = False
                    block_ids[idx] = cur_block_id
                    in_paragraph = False
                    after_refdef = False
                    continue
            # HTMLブロック（Type 1〜6・段落中断可、Type 7・段落外のみ）は生HTMLとしてマスクし独立ブロックとする（M8-01・M10-01・N10-01対策）
            htype = _match_html_block_start(rest)
            if htype is None and not in_paragraph and _match_html_block_type7_start(rest):
                htype = 7
            if htype is not None:
                cur_block_id += 1
                html_masked[idx] = True
                block_ids[idx] = cur_block_id
                can_start_refdef[idx] = False
                in_paragraph = False
                after_refdef = False
                if _html_block_ends_on_line(htype, rest):
                    cur_block_id += 1
                else:
                    html_block_type = htype
                    html_block_stack = tuple(new_stack)
                continue
            # ATX見出し・テーマ区切りは独立ブロックとし、段落を開始しない
            if re.match(r"^#{1,6}(?:[ \t]+|$)", rest) or _THEMATIC_BREAK_RE.match(rest):
                cur_block_id += 1
                block_ids[idx] = cur_block_id
                in_paragraph = False
                after_refdef = False
                cur_block_id += 1
                continue
            if not in_paragraph and rest.startswith("["):
                ref_end = _consume_refdef_lines_in_block(lines, idx, new_stack, rest)
                if ref_end is not None:
                    cur_block_id += 1
                    block_ids[idx] = cur_block_id
                    in_paragraph = False
                    if ref_end > idx:
                        refdef_until = ref_end
                        after_refdef = False
                    else:
                        cur_block_id += 1
                        after_refdef = True
                    continue
            if not in_paragraph:
                cur_block_id += 1
            block_ids[idx] = cur_block_id
            in_paragraph = True
            after_refdef = False
        else:
            if not in_paragraph and not after_refdef:
                # CommonMark §4.4: 段落外の4列以上インデント行はインデントコードブロックとしてリンク走査対象から除外する（N17-01対策）
                cur_block_id += 1
                masked[idx] = True
                can_start_refdef[idx] = False
                block_ids[idx] = cur_block_id
                continue
            if after_refdef:
                in_paragraph = True
                after_refdef = False
            block_ids[idx] = cur_block_id
    return masked, html_masked, line_stacks, can_start_refdef, block_ids, line_content_starts


def _find_fenced_line_mask(lines: list[str]) -> list[bool]:
    """CommonMark 規則に従いコードフェンス行マスクを返す。"""
    masked, _, _, _, _, _ = _analyze_markdown_lines(lines)
    return masked


def _build_backtick_run_index(
    text: str,
    start: int,
    limit: int,
) -> tuple[dict[int, list[int]], dict[int, int]]:
    """指定スパン内の全バッククォート列を1パス O(N) で長さ別開始位置索引へ集約する（N21-01対策）。"""
    runs_by_len: dict[int, list[int]] = {}
    i = start
    while i < limit:
        idx = text.find("`", i, limit)
        if idx == -1:
            break
        k = idx + 1
        while k < limit and text[k] == "`":
            k += 1
        run_len = k - idx
        runs_by_len.setdefault(run_len, []).append(idx)
        i = k
    cursors = {run_len: 0 for run_len in runs_by_len}
    return runs_by_len, cursors


def _scan_inline_code_end(
    text: str,
    pos: int,
    limit: int,
    *,
    tick_index: tuple[dict[int, list[int]], dict[int, int]] | None = None,
) -> int | None:
    """CommonMark のインラインコードスパン（同じ長さのバッククォート列）の終端直後を償却 O(1) で返す（N21-01対策）。"""
    tick_count = 0
    while pos + tick_count < limit and text[pos + tick_count] == "`":
        tick_count += 1
    if tick_count == 0:
        return None
    if tick_index is not None:
        runs_by_len, cursors = tick_index
        runs = runs_by_len.get(tick_count)
        if not runs:
            return None
        cur = cursors[tick_count]
        n_runs = len(runs)
        while cur < n_runs and runs[cur] <= pos:
            cur += 1
        cursors[tick_count] = cur
        return (runs[cur] + tick_count) if cur < n_runs else None
    j = pos + tick_count
    while j < limit:
        if text[j] == "`":
            k = j
            while k < limit and text[k] == "`":
                k += 1
            if k - j == tick_count:
                return k
            j = k
            continue
        j += 1
    return None


_INLINE_HTML_ATTR_RE = (
    r"""(?:[ \t\n]+[A-Za-z_:][A-Za-z0-9_.:-]*(?:[ \t\n]*=[ \t\n]*(?:'[^']*'|"[^"]*"|[^ \t\n\r\f"'=<>`]+))?)"""
)
_INLINE_HTML_OPEN_TAG_RE = re.compile(
    rf"<[A-Za-z][A-Za-z0-9-]*{_INLINE_HTML_ATTR_RE}*[ \t\n]*/?>"
)
_INLINE_HTML_CLOSE_TAG_RE = re.compile(r"</[A-Za-z][A-Za-z0-9-]*[ \t\n]*>")
# CommonMark 0.31.2 §6.6: HTML宣言は `<!` + ASCII英字の後ろから終端 `>` までの内部に `<` を許容する（M22-01対策）
_INLINE_HTML_DECL_RE = re.compile(r"<![A-Za-z][^>]*>")
# CommonMark §6.5: URI自動リンクは ASCII 空白・制御文字（U+0000〜U+0020）および `<` `>` のみを禁止し、非ASCII空白（U+00A0・U+3000等）を許容する（M21-01・M21-02対策）
_INLINE_AUTOLINK_RE = re.compile(r"<[A-Za-z][A-Za-z0-9+.-]{1,31}:[^\x00-\x20<>]*>")
_INLINE_EMAIL_AUTOLINK_RE = re.compile(
    r"<[a-zA-Z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?(?:\.[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)*>"
)
_EMAIL_LOCAL_START_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.!#$%&'*+/=?^_`{|}~-"
)


def _find_cached_marker(
    text: str,
    marker: str,
    search_from: int,
    limit: int,
    next_pos_cache: dict[str, int] | None,
) -> int:
    """同一スパン内で次に出現する終端マーカー位置を単調キャッシュし、反復時の二次時間走査を防ぐ（N21-01対策）。"""
    if next_pos_cache is None:
        return text.find(marker, search_from, limit)
    cached = next_pos_cache.get(marker)
    if cached is not None:
        if cached == -1 or cached >= search_from:
            return cached
    found = text.find(marker, search_from, limit)
    next_pos_cache[marker] = found
    return found


def _scan_inline_raw_html_or_autolink_end(
    text: str,
    pos: int,
    limit: int,
    *,
    next_pos_cache: dict[str, int] | None = None,
) -> int | None:
    """CommonMark §6.5/§6.6 のインラインHTMLコメント・タグ・宣言・PI・CDATA・URI/メール自動リンクの終端直後を返す（N10-01・M12-01・M13-01・M21-01・M21-02・N21-01・M22-01対策）。"""
    if pos + 1 >= limit or text[pos] != "<":
        return None
    c1 = text[pos + 1]
    if c1 == "!":
        if text.startswith("<!-->", pos) and pos + 5 <= limit:
            return pos + 5
        if text.startswith("<!--->", pos) and pos + 6 <= limit:
            return pos + 6
        if text.startswith("<!--", pos):
            end = _find_cached_marker(text, "-->", pos + 4, limit, next_pos_cache)
            return (end + 3) if end != -1 else None
        if text.startswith("<![CDATA[", pos):
            end = _find_cached_marker(text, "]]>", pos + 9, limit, next_pos_cache)
            return (end + 3) if end != -1 else None
        if pos + 2 < limit and text[pos + 2].isascii() and text[pos + 2].isalpha():
            end = _find_cached_marker(text, ">", pos + 3, limit, next_pos_cache)
            return (end + 1) if end != -1 else None
        # `<!` で始まるメールアドレス自動リンク（例 `<!a@example.com>`）のフォールバック
        if _find_cached_marker(text, ">", pos + 2, limit, next_pos_cache) == -1:
            return None
        m_em = _INLINE_EMAIL_AUTOLINK_RE.match(text, pos, limit)
        return m_em.end() if m_em is not None else None
    if c1 == "?":
        end = _find_cached_marker(text, "?>", pos + 2, limit, next_pos_cache)
        if end != -1:
            return end + 2
        if _find_cached_marker(text, ">", pos + 2, limit, next_pos_cache) == -1:
            return None
        m_em = _INLINE_EMAIL_AUTOLINK_RE.match(text, pos, limit)
        return m_em.end() if m_em is not None else None
    if c1 == "/":
        if _find_cached_marker(text, ">", pos + 2, limit, next_pos_cache) == -1:
            return None
        m_cl = _INLINE_HTML_CLOSE_TAG_RE.match(text, pos, limit)
        if m_cl is not None:
            return m_cl.end()
        m_em = _INLINE_EMAIL_AUTOLINK_RE.match(text, pos, limit)
        return m_em.end() if m_em is not None else None
    if c1.isascii() and c1.isalpha():
        if _find_cached_marker(text, ">", pos + 2, limit, next_pos_cache) == -1:
            return None
        for pat in (_INLINE_HTML_OPEN_TAG_RE, _INLINE_AUTOLINK_RE, _INLINE_EMAIL_AUTOLINK_RE):
            m = pat.match(text, pos, limit)
            if m is not None:
                return m.end()
        return None
    if c1 in _EMAIL_LOCAL_START_CHARS:
        if _find_cached_marker(text, ">", pos + 2, limit, next_pos_cache) == -1:
            return None
        m_em = _INLINE_EMAIL_AUTOLINK_RE.match(text, pos, limit)
        return m_em.end() if m_em is not None else None
    return None


def _normalize_ref_label(raw_label: str) -> str:
    """CommonMark §4.7 に従い参照リンクラベルを空白正規化・Unicode casefold する（M19-02対策）。"""
    return re.sub(r"[ \t\r\n]+", " ", raw_label.strip(" \t\r\n")).casefold()


def _is_valid_ref_label_body(body: str) -> bool:
    """文字列が CommonMark §4.7 の参照ラベル本文（999文字以下・非空白文字あり・未エスケープ角括弧なし）かを判定する。"""
    if not body or len(body) > 999 or not body.strip(" \t\r\n"):
        return False
    i = 0
    n = len(body)
    while i < n:
        ch = body[i]
        if ch == "\\" and i + 1 < n and body[i + 1] in _COMMONMARK_ASCII_PUNCT:
            i += 2
            continue
        if ch in ("[", "]"):
            return False
        i += 1
    return True


def _scan_ref_label_bracket(text: str, open_b: int, limit: int) -> tuple[str, int] | None:
    """`[` から始まる CommonMark 参照ラベル `[label]`（最大999文字）を O(1) 上限で走査し `(body, close_idx)` を返す。"""
    if open_b >= limit or text[open_b] != "[":
        return None
    max_end = min(limit, open_b + 1001)
    i = open_b + 1
    while i < max_end:
        ch = text[i]
        if ch == "\\" and i + 1 < max_end and text[i + 1] in _COMMONMARK_ASCII_PUNCT:
            i += 2
            continue
        if ch == "[":
            return None
        if ch == "]":
            body = text[open_b + 1 : i]
            if len(body) <= 999 and body.strip(" \t\r\n"):
                return body, i
            return None
        i += 1
    return None


def _match_defined_ref_slice(
    text: str,
    start: int,
    end: int,
    ref_labels: set[str],
) -> bool:
    """999文字上限をスライス前に検査して二次量の文字列複製を防ぎつつ定義済み参照ラベル一致を判定する（N18-01対策）。"""
    if end <= start or (end - start) > 999:
        return False
    inner_lbl = text[start:end]
    return _is_valid_ref_label_body(inner_lbl) and (_normalize_ref_label(inner_lbl) in ref_labels)


def _scan_inline_dest(text: str, paren_open: int, limit: int) -> tuple[int, int, bool, int] | None:
    """`(` から始まるインラインリンク先を解析し `(dest_start, dest_end, wrapped_angles, paren_close)` を返す。"""
    i = paren_open + 1
    while i < limit and text[i] in (" ", "\t", "\n"):
        i += 1
    if i >= limit:
        return None
    # CommonMark §6.3: 空宛先 `()` も有効なインラインリンク構文として成立させる（M19-02対策）
    if text[i] == ")":
        return i, i, False, i
    dest_tok = _scan_md_link_dest_token(text, i, limit, stop_at_top_rparen=True)
    if dest_tok is None:
        return None
    dest_start, dest_end, wrapped, k = dest_tok

    # 省略可能なタイトル部をスキップし閉じ `)` を確認する
    after_dest_k = k
    while k < limit and text[k] in (" ", "\t", "\n"):
        k += 1
    if k < limit and text[k] in ('"', "'", "("):
        # CommonMark §6.3: 宛先とタイトルの間には1文字以上の空白または改行が必要
        if k == after_dest_k:
            return None
        quote = ")" if text[k] == "(" else text[k]
        k += 1
        while k < limit and text[k] != quote:
            if text[k] == "\\" and k + 1 < limit and text[k + 1] in _COMMONMARK_ASCII_PUNCT:
                k += 2
                continue
            if quote == ")" and text[k] == "(":
                return None
            k += 1
        if k >= limit or text[k] != quote:
            return None
        k += 1
        while k < limit and text[k] in (" ", "\t", "\n"):
            k += 1
    if k >= limit or text[k] != ")":
        return None
    return dest_start, dest_end, wrapped, k


def _scan_inline_links_in_span(
    text_lf: str,
    start_off: int,
    end_off: int,
    line_starts: list[int],
    links: list[_MarkdownLink],
    *,
    offset_map: list[int] | None = None,
    defined_ref_labels: set[str] | None = None,
) -> None:
    """CommonMark §6.3/§6.5 の明示スタック走査でインラインリンク・画像（空宛先・参照リンクによる外側無効化を含む）を償却 O(N) 非再帰で抽出する（M17-01・M18-01・N18-01・M19-01・M19-02対策）。"""

    def _append_link(kind: str, link_pos: int, d_start: int, d_end: int, wrapped: bool) -> None:
        if d_end <= d_start:
            return
        raw_dest = text_lf[d_start:d_end]
        if offset_map is None:
            orig_pos = link_pos
            orig_start = d_start
            orig_end = d_end
        else:
            orig_pos = offset_map[link_pos] if 0 <= link_pos < len(offset_map) else -1
            orig_start = offset_map[d_start] if 0 <= d_start < len(offset_map) else -1
            orig_last = offset_map[d_end - 1] if 0 <= d_end - 1 < len(offset_map) else -1
            orig_end = orig_last + 1 if orig_last >= 0 else -1
            if orig_pos < 0 or orig_start < 0 or orig_end < orig_start or (orig_end - orig_start) != (d_end - d_start):
                return
        links.append(
            _MarkdownLink(
                kind=kind,
                line=_offset_to_line(line_starts, orig_pos),
                dest_start=orig_start,
                dest_end=orig_end,
                raw_dest=raw_dest,
                wrapped_angles=wrapped,
            )
        )

    def _deactivate_enclosing_links() -> None:
        # 画像開始子では内側リンク成立を保留（不成立時に外側へ伝播）し、既無効化済みリンク開始子で打ち切って償却 O(N) を保証する（N18-01・M23-01対策）
        for idx_op in range(len(op_kinds) - 1, -1, -1):
            if op_kinds[idx_op] == "image":
                op_inner_link[idx_op] = True
                break
            if not op_active[idx_op]:
                break
            op_active[idx_op] = False

    ref_labels = defined_ref_labels or set()
    # 単調位置キャッシュと遅延 O(N) バッククォート索引により、異なる長さの未閉バッククォートや末尾 `>` 付き反復でも線形時間を保証する（N21-01対策）
    next_pos_cache: dict[str, int] = {}
    tick_index: tuple[dict[int, list[int]], dict[int, int]] | None = None
    # プリミティブ4配列の並列スタック（大量 `[` / `![` 入力での小リスト大量生成による GC スパイクを防止）
    op_kinds: list[str] = []
    op_positions: list[int] = []
    op_active: list[bool] = []
    op_inner_link: list[bool] = []
    pos = start_off
    while pos < end_off:
        ch = text_lf[pos]
        if ch == "\\" and pos + 1 < end_off and text_lf[pos + 1] in _COMMONMARK_ASCII_PUNCT:
            pos += 2
            continue
        if ch == "`":
            if tick_index is None:
                tick_index = _build_backtick_run_index(text_lf, pos, end_off)
            code_end = _scan_inline_code_end(text_lf, pos, end_off, tick_index=tick_index)
            if code_end is not None:
                pos = code_end
                continue
            # M11-01: 対応終端の無いバッククォート列は列全体をリテラルとして消費する（CommonMark §6.1）
            while pos < end_off and text_lf[pos] == "`":
                pos += 1
            continue
        if ch == "<":
            html_end = _scan_inline_raw_html_or_autolink_end(
                text_lf, pos, end_off, next_pos_cache=next_pos_cache
            )
            if html_end is not None:
                pos = html_end
                continue
        if ch == "!" and pos + 1 < end_off and text_lf[pos + 1] == "[":
            op_kinds.append("image")
            op_positions.append(pos)
            op_active.append(True)
            op_inner_link.append(False)
            pos += 2
            continue
        if ch == "[":
            op_kinds.append("inline")
            op_positions.append(pos)
            op_active.append(True)
            op_inner_link.append(False)
            pos += 1
            continue
        if ch == "]" and op_kinds:
            opener_kind = op_kinds.pop()
            opener_pos = op_positions.pop()
            opener_active = op_active.pop()
            opener_has_inner_link = op_inner_link.pop()
            if opener_active:
                # 1. インラインリンク/画像 `[text](dest)`（空宛先 `()` を含む）
                if pos + 1 < end_off and text_lf[pos + 1] == "(":
                    dest_info = _scan_inline_dest(text_lf, pos + 1, end_off)
                    if dest_info is not None:
                        d_start, d_end, wrapped, p_close = dest_info
                        _append_link(opener_kind, opener_pos, d_start, d_end, wrapped)
                        if opener_kind == "inline":
                            _deactivate_enclosing_links()
                        pos = p_close + 1
                        continue
                # 2. 参照リンク/画像（full `[text][label]`・collapsed `[label][]`・shortcut `[label]`）（M19-02・N18-01対策）
                if ref_labels:
                    label_start = opener_pos + (2 if opener_kind == "image" else 1)
                    if pos + 1 < end_off and text_lf[pos + 1] == "[":
                        if pos + 2 < end_off and text_lf[pos + 2] == "]":
                            # collapsed reference `[label][]`
                            if _match_defined_ref_slice(text_lf, label_start, pos, ref_labels):
                                if opener_kind == "inline":
                                    _deactivate_enclosing_links()
                                pos = pos + 3
                                continue
                        else:
                            # full reference `[text][label]`
                            ref_scan = _scan_ref_label_bracket(text_lf, pos + 1, end_off)
                            if ref_scan is not None:
                                ref_body, ref_close = ref_scan
                                if _normalize_ref_label(ref_body) in ref_labels:
                                    if opener_kind == "inline":
                                        _deactivate_enclosing_links()
                                    pos = ref_close + 1
                                    continue
                                # 有効な後続 `[label]` が未定義なら shortcut へフォールバックしない（CommonMark §6.5）
                                if opener_kind == "image" and opener_has_inner_link:
                                    _deactivate_enclosing_links()
                                pos += 1
                                continue
                            # 後続 `[` が有効なラベルでない場合は shortcut reference として評価可能
                            if _match_defined_ref_slice(text_lf, label_start, pos, ref_labels):
                                if opener_kind == "inline":
                                    _deactivate_enclosing_links()
                                pos += 1
                                continue
                    else:
                        # shortcut reference `[label]`
                        if _match_defined_ref_slice(text_lf, label_start, pos, ref_labels):
                            if opener_kind == "inline":
                                _deactivate_enclosing_links()
                            pos += 1
                            continue
            # 画像開始子が画像として成立しなかった場合、内部で成立していたリンクの無効化を外側へ伝播させる（M23-01対策）
            if opener_kind == "image" and opener_has_inner_link:
                _deactivate_enclosing_links()
            pos += 1
            continue
        pos += 1


def _strip_container_prefix_for_ref(
    line: str,
    container_stack: list[tuple[str, int]],
    *,
    allow_indented_cont: bool = False,
) -> tuple[str, int] | None:
    """`_analyze_markdown_lines` と共有するコンテナスタックを用いて引用・複合リスト接頭辞を剥がした参照定義候補を返す。

    参照定義の先頭行（`allow_indented_cont=False`）は新規ブロック開始（`in_paragraph=False`）、
    継続行（`allow_indented_cont=True`）は段落継続規則（`in_paragraph=True`）を適用し、
    非1開始の順序付きマーカー（`2. ...` 等）が誤って剥がされて宛先へ取り込まれるのを防ぐ（M48-01対策）。
    """
    _, pos, col, pending_sp, _ = _parse_line_containers_for_block(
        line, container_stack, in_paragraph=allow_indented_cont
    )
    p2, _, _, ws = _peek_ws_columns(line, pos, col, pending_sp)
    if allow_indented_cont or ws <= 3:
        return line[p2:], p2
    return None


def _scan_refdef_title_end(
    lines: list[str],
    fenced: list[bool],
    line_stacks: list[list[tuple[str, int]]],
    start_line: int,
    start_text: str,
) -> int | None:
    """CommonMark §4.7 の参照定義タイトル（`\"...\"` / `'...'` / `(...)`・複数行可）の終端行インデックスを返す。"""
    if not start_text or start_text[0] not in ('"', "'", "("):
        return None
    open_ch = start_text[0]
    close_ch = ")" if open_ch == "(" else open_ch
    n_lines = len(lines)
    base_stack = line_stacks[start_line]
    cur_line = start_line
    cur_text = start_text
    pos = 1
    while cur_line < n_lines:
        tlen = len(cur_text)
        while pos < tlen:
            ch = cur_text[pos]
            if ch == "\\" and pos + 1 < tlen:
                pos += 2
                continue
            if open_ch == "(" and ch == "(":
                return None
            if ch == close_ch:
                # 閉じ引用符の後ろは行末まで空白・タブのみ許可（CommonMark §4.7）
                if re.match(r"^[ \t]*$", cur_text[pos + 1 :]):
                    return cur_line
                return None
            pos += 1
        cur_line += 1
        if cur_line >= n_lines or fenced[cur_line]:
            return None
        # 見出し・テーマ区切り・フェンス・HTMLブロック・新規コンテナ境界を跨ぐタイトルは不成立（M-05対策）
        if _is_refdef_continuation_blocked(lines[cur_line], base_stack):
            return None
        next_stripped = _strip_container_prefix_for_ref(
            lines[cur_line], base_stack, allow_indented_cont=True
        )
        if next_stripped is None:
            return None
        cur_text = next_stripped[0]
        if _is_md_blank_line(cur_text):
            # タイトル内に空行は置けない
            return None
        pos = 0
    return None


def _match_refdef_at(
    lines: list[str],
    fenced: list[bool],
    line_stacks: list[list[tuple[str, int]]],
    can_start_refdef: list[bool],
    line_starts: list[int],
    idx: int,
) -> tuple[int, int, int, int, str, bool, str] | None:
    """CommonMark §4.7 に従いエスケープ付き・複数行参照ラベルおよび単一行／複数行タイトルを含む参照リンク定義を解析する。

    戻り値: `(consumed_lines, dest_line_1based, dest_start_off, dest_end_off, raw_dest, wrapped_angles, norm_label)` または None。
    """
    n_lines = len(lines)
    if idx >= n_lines or fenced[idx] or not can_start_refdef[idx]:
        return None
    stripped = _strip_container_prefix_for_ref(lines[idx], line_stacks[idx])
    if stripped is None:
        return None
    body, body_col = stripped
    if not body.startswith("["):
        return None

    # `[` から対応する未エスケープ `]` + `:` までを空行・フェンスを跨がず最大999文字で走査する
    cur_line = idx
    cur_body = body
    cur_body_col = body_col
    pos = 1
    label_chars = 0
    has_non_ws = False
    label_parts: list[str] = []
    colon_line: int | None = None
    after_colon_col = 0
    after_colon_text = ""

    while cur_line < n_lines:
        blen = len(cur_body)
        seg_start = pos
        while pos < blen:
            ch = cur_body[pos]
            if ch == "\\" and pos + 1 < blen and cur_body[pos + 1] in _COMMONMARK_ASCII_PUNCT:
                has_non_ws = True
                label_chars += 2
                pos += 2
                if label_chars > 999:
                    return None
                continue
            if ch == "[":
                # 未エスケープの `[` は参照ラベル内に置けない
                return None
            if ch == "]":
                if not has_non_ws:
                    return None
                if pos + 1 < blen and cur_body[pos + 1] == ":":
                    label_parts.append(cur_body[seg_start:pos])
                    colon_line = cur_line
                    after_colon_col = cur_body_col + pos + 2
                    after_colon_text = cur_body[pos + 2 :]
                    break
                return None
            if not ch.isspace():
                has_non_ws = True
            label_chars += 1
            if label_chars > 999:
                return None
            pos += 1
        if colon_line is not None:
            break
        label_parts.append(cur_body[seg_start:])
        # 次行へ継続（空行・フェンス・見出し等の段落中断ブロックはラベル継続不可）
        cur_line += 1
        if cur_line >= n_lines or fenced[cur_line]:
            return None
        if _is_refdef_continuation_blocked(lines[cur_line], line_stacks[idx]):
            return None
        next_stripped = _strip_container_prefix_for_ref(
            lines[cur_line], line_stacks[idx], allow_indented_cont=True
        )
        if next_stripped is None:
            return None
        cur_body, cur_body_col = next_stripped
        if _is_md_blank_line(cur_body):
            return None
        label_chars += 1
        pos = 0

    if colon_line is None:
        return None

    # `:` 直後（同行または1改行挟んだ次行）からリンク先トークンと残余テキストを抽出する
    ws_m = re.match(r"^[ \t]*", after_colon_text)
    ws_len = len(ws_m.group(0)) if ws_m else 0
    rem = after_colon_text[ws_len:]
    dest_line: int
    dest_start: int
    raw_dest: str
    wrapped: bool
    after_dest_tail: str

    if rem:
        dest_tok = _scan_md_link_dest_token(rem, 0, len(rem), stop_at_top_rparen=False)
        if dest_tok is None:
            return None
        d_start_rel, d_end_rel, wrapped, tok_end = dest_tok
        token_col = after_colon_col + ws_len
        dest_col = token_col + d_start_rel
        raw_dest = rem[d_start_rel:d_end_rel]
        dest_line = colon_line
        dest_start = line_starts[dest_line] + dest_col
        after_dest_tail = rem[tok_end:]
    else:
        dest_line = colon_line + 1
        if dest_line >= n_lines or fenced[dest_line]:
            return None
        next_line = lines[dest_line]
        if _is_md_blank_line(next_line):
            return None
        # 次行が別リスト項目・引用・見出し等の段落中断ブロックなら参照定義宛先として取り込まない（M48-01対策）
        if _is_refdef_continuation_blocked(next_line, line_stacks[idx]):
            return None
        next_stripped = _strip_container_prefix_for_ref(
            next_line, line_stacks[idx], allow_indented_cont=True
        )
        if next_stripped is None:
            return None
        next_body, next_col = next_stripped
        if next_body.startswith("[") and re.match(r"^\[(?:\\.|[^\[\]\\])+\]:", next_body):
            return None
        dest_tok = _scan_md_link_dest_token(next_body, 0, len(next_body), stop_at_top_rparen=False)
        if dest_tok is None:
            return None
        d_start_rel, d_end_rel, wrapped, tok_end = dest_tok
        dest_col = next_col + d_start_rel
        raw_dest = next_body[d_start_rel:d_end_rel]
        dest_start = line_starts[dest_line] + dest_col
        after_dest_tail = next_body[tok_end:]

    # CommonMark §4.7: 省略可能なタイトル（同行または次行・複数行タイトル対応）の消費範囲を確定する
    end_line = dest_line
    if not _is_md_blank_line(after_dest_tail):
        # リンク先と同行タイトルの間には1文字以上の空白が必要
        if after_dest_tail[0] not in (" ", "\t"):
            return None
        title_start_text = after_dest_tail.lstrip(" \t")
        title_end = _scan_refdef_title_end(lines, fenced, line_stacks, dest_line, title_start_text)
        if title_end is None:
            return None
        end_line = title_end
    else:
        # 次行が有効な省略可能タイトルであれば併せて消費する（無効またはコンテナ境界なら次行は別ブロックとして残す・M48-01対策）
        next_title_line = dest_line + 1
        if (
            next_title_line < n_lines
            and not fenced[next_title_line]
            and not _is_refdef_continuation_blocked(lines[next_title_line], line_stacks[idx])
        ):
            nt_stripped = _strip_container_prefix_for_ref(
                lines[next_title_line], line_stacks[idx], allow_indented_cont=True
            )
            if nt_stripped is not None and nt_stripped[0] and nt_stripped[0][0] in ('"', "'", "("):
                title_end = _scan_refdef_title_end(lines, fenced, line_stacks, next_title_line, nt_stripped[0])
                if title_end is not None:
                    end_line = title_end

    norm_label = _normalize_ref_label(" ".join(label_parts))
    return (
        end_line - idx + 1,
        dest_line + 1,
        dest_start,
        dest_start + len(raw_dest),
        raw_dest,
        wrapped,
        norm_label,
    )


def extract_markdown_links(text_lf: str) -> list[_MarkdownLink]:
    """LF正規化済みMarkdownからフェンス・HTMLブロック・インラインコード外の全リンク・画像・参照定義を抽出する。"""
    lines = text_lf.split("\n")
    line_starts = _line_offsets(text_lf)
    fenced, html_masked, line_stacks, can_start_refdef, block_ids, line_content_starts = (
        _analyze_markdown_lines(lines)
    )
    non_md = [f or h for f, h in zip(fenced, html_masked)]
    links: list[_MarkdownLink] = []

    # 第1走査: 文書全体の参照リンク定義（ラベル正規化集合含む）とインラインチャンク区間を確定する（M19-02対策）
    defined_ref_labels: set[str] = set()
    inline_chunks: list[tuple[int, int]] = []
    n_lines = len(lines)
    idx = 0
    while idx < n_lines:
        if non_md[idx]:
            idx += 1
            continue
        ref = _match_refdef_at(lines, non_md, line_stacks, can_start_refdef, line_starts, idx)
        if ref is not None:
            consumed, dest_line_no, dest_start, dest_end, raw_dest, wrapped, norm_label = ref
            if norm_label:
                defined_ref_labels.add(norm_label)
            if raw_dest:
                links.append(
                    _MarkdownLink(
                        kind="refdef",
                        line=dest_line_no,
                        dest_start=dest_start,
                        dest_end=dest_end,
                        raw_dest=raw_dest,
                        wrapped_angles=wrapped,
                    )
                )
            idx += consumed
            # 複数行タイトルを含む参照定義の直後行は段落外となるため、次行からの連続参照定義も受理可能にする（M-05対策）
            if idx < n_lines and not non_md[idx]:
                can_start_refdef[idx] = True
            continue

        # 同一ブロック（空行・見出し・HTMLブロック・コンテナ境界を跨がない範囲）内のみでインラインコード・リンクを走査する（M8-01・N10-01・M16-01対策）
        chunk_start_line = idx
        chunk_block = block_ids[idx]
        while (
            idx < n_lines
            and not non_md[idx]
            and block_ids[idx] == chunk_block
            and _match_refdef_at(lines, non_md, line_stacks, can_start_refdef, line_starts, idx) is None
        ):
            idx += 1
        if idx == chunk_start_line:
            idx += 1
            continue
        inline_chunks.append((chunk_start_line, idx))

    # 第2走査: 確定済み参照ラベル集合を用いて各インラインチャンクを走査する
    for chunk_start_line, chunk_end_line in inline_chunks:
        has_container_prefix = any(
            line_content_starts[ln] != (0, 0) for ln in range(chunk_start_line, chunk_end_line)
        )
        if not has_container_prefix:
            chunk_start_off = line_starts[chunk_start_line]
            chunk_end_off = (line_starts[chunk_end_line] - 1) if chunk_end_line < n_lines else len(text_lf)
            _scan_inline_links_in_span(
                text_lf,
                chunk_start_off,
                chunk_end_off,
                line_starts,
                links,
                defined_ref_labels=defined_ref_labels,
            )
        else:
            # 引用・リスト等のコンテナ接頭辞を剥がした論理本文と原文オフセットの対応表を組み、複数行インラインリンクを正確に抽出する（M16-01対策）
            logical_chars: list[str] = []
            offset_map: list[int] = []
            for rel_i, ln in enumerate(range(chunk_start_line, chunk_end_line)):
                if rel_i > 0:
                    logical_chars.append("\n")
                    offset_map.append(line_starts[ln] - 1)
                c_pos, c_pending = line_content_starts[ln]
                if c_pending > 0:
                    logical_chars.append(" " * c_pending)
                    offset_map.extend([-1] * c_pending)
                line_s = lines[ln]
                base_off = line_starts[ln]
                if c_pos < len(line_s):
                    logical_chars.append(line_s[c_pos:])
                    offset_map.extend(range(base_off + c_pos, base_off + len(line_s)))
            logical_text = "".join(logical_chars)
            _scan_inline_links_in_span(
                logical_text,
                0,
                len(logical_text),
                line_starts,
                links,
                offset_map=offset_map,
                defined_ref_labels=defined_ref_labels,
            )

    links.sort(key=lambda item: (item.dest_start, item.dest_end))
    return links


def _slugify_heading(title: str) -> str:
    """GitHub 互換の見出しアンカースラグを生成する（日本語見出しもそのまま保持）。"""
    text = title.strip().lower()
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"[^\w\u3000-\u9fff\uff00-\uffef -]", "", text)
    text = re.sub(r"\s+", "-", text.strip())
    return text


_SETEXT_ANY_UNDERLINE_RE = re.compile(r"^ {0,3}(?:=+|-+)[ \t]*$")


def _extract_heading_slugs(text_lf: str) -> set[str]:
    """Markdown文書内のコードブロック・HTMLブロック外見出し（ATXおよびSetext H1/H2）から利用可能なフラグメントスラグ集合を抽出する（N18-02対策）。"""
    lines = text_lf.split("\n")
    body_start = _skip_yaml_frontmatter_end(lines)
    body_lines = lines[body_start:]
    b_fenced, b_html, _, _, b_blocks, b_content_starts = _analyze_markdown_lines(body_lines)
    counts: dict[str, int] = {}
    slugs: set[str] = set()

    def _add_slug(raw_title: str) -> None:
        base = _slugify_heading(raw_title)
        if not base:
            return
        n = counts.get(base, 0)
        counts[base] = n + 1
        slugs.add(base if n == 0 else f"{base}-{n}")

    for rel_idx, line in enumerate(body_lines):
        if b_fenced[rel_idx] or b_html[rel_idx]:
            continue
        inner = line[b_content_starts[rel_idx][0] :]
        m = _HEADING_RE.match(inner)
        if m:
            _add_slug(m.group(2))
            continue
        if (
            rel_idx > 0
            and _SETEXT_ANY_UNDERLINE_RE.match(inner)
            and not b_fenced[rel_idx - 1]
            and not b_html[rel_idx - 1]
            and b_blocks[rel_idx] == b_blocks[rel_idx - 1]
        ):
            # 同一ブロック直前の見出し本文行を連結してSetext見出しスラグを生成する
            start_k = rel_idx - 1
            while (
                start_k > 0
                and b_blocks[start_k - 1] == b_blocks[rel_idx]
                and not b_fenced[start_k - 1]
                and not b_html[start_k - 1]
            ):
                start_k -= 1
            title_parts = [
                body_lines[k][b_content_starts[k][0] :].strip()
                for k in range(start_k, rel_idx)
            ]
            title_joined = " ".join(p for p in title_parts if p)
            if title_joined:
                _add_slug(title_joined)
    return slugs


def _resolve_logical_link_target(
    root_real: Path,
    parent_rel: str,
    decoded_path: str,
) -> tuple[str, Path | None, bool]:
    """RFC 3986 / 共通仕様§3 に従い、先に論理正規化を行ってからプロジェクトルート内実体解決を適用する（M15-01・N16-01対策）。

    戻り値: `(logical_norm, resolved_real_or_None, exists_in_root)`。
    """
    joined_logical = (
        posixpath.join(parent_rel, decoded_path) if parent_rel else decoded_path
    )
    logical_norm = posixpath.normpath(joined_logical)
    if "\x00" in decoded_path or "\x00" in logical_norm:
        return logical_norm, None, False
    if logical_norm == ".." or logical_norm.startswith("../") or posixpath.isabs(logical_norm):
        return logical_norm, None, False
    try:
        resolved = (root_real / logical_norm).resolve()
        in_root = resolved.is_relative_to(root_real) and resolved.exists()
        return logical_norm, resolved, in_root
    except (OSError, RuntimeError, ValueError):
        return logical_norm, None, False


def _encode_md_rel_path(rel_path: str, *, wrapped_angles: bool) -> str:
    """相対パスのURL・Markdown予約文字（`%`・`#`・`?`・`&`・`\\`・制御文字・角括弧外の空白と丸括弧等）を再符号化し、先頭セグメントのコロンによるスキーム誤認を防ぐ（M15-02・M16-02対策）。"""
    # RFC 3986 §4.2: 相対参照の先頭セグメントに `:` があるとURLスキームへ誤認されるため `./` を付与する
    if rel_path and ":" in rel_path.split("/", 1)[0]:
        rel_path = f"./{rel_path}"
    out: list[str] = []
    for ch in rel_path:
        if ch == "%":
            out.append("%25")
        elif ch == "#":
            out.append("%23")
        elif ch == "?":
            out.append("%3F")
        elif ch == "&":
            # CommonMark の HTML 文字参照復号（`&copy;` 等）による実体パス変質を防ぐ（M15-02対策）
            out.append("%26")
        elif ch == "\\":
            # CommonMark のバックスラッシュエスケープ復号による実体パス変質を防ぐ（M15-02対策）
            out.append("%5C")
        elif ch == "<":
            out.append("%3C")
        elif ch == ">":
            out.append("%3E")
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            out.append(f"%{ord(ch):02X}")
        elif not wrapped_angles and ch.isspace():
            out.append("".join(f"%{b:02X}" for b in ch.encode("utf-8")))
        elif not wrapped_angles and ch == "(":
            out.append("%28")
        elif not wrapped_angles and ch == ")":
            out.append("%29")
        else:
            out.append(ch)
    return "".join(out)


def _re_relativize_links(
    text_lf: str,
    *,
    source_rel: str,
    retired_rel: str,
    root_real: Path,
    batch_map: dict[str, str],
    planned_deleted_reals: set[Path] | None = None,
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """退避先階層に合わせて全相対リンクを再相対化し、`(更新本文, rewritten, preexisting_broken, newly_broken)` を返す。"""
    links = extract_markdown_links(text_lf)
    old_parent_rel = posixpath.dirname(source_rel)
    retired_parent_rel = posixpath.dirname(retired_rel)
    deleted_after = planned_deleted_reals or set()
    tx_root_real = (root_real / ".seihon" / "tx").resolve()
    batch_real_to_retired: dict[Path, str] = {}
    for src_rel, ret_rel in batch_map.items():
        try:
            batch_real_to_retired[(root_real / src_rel).resolve()] = ret_rel
        except (OSError, RuntimeError):
            pass

    replacements: list[tuple[int, int, str]] = []
    rewritten: list[dict[str, Any]] = []
    preexisting_broken: list[dict[str, Any]] = []
    newly_broken: list[dict[str, Any]] = []

    for link in links:
        if not _is_relative_file_link(link.raw_dest):
            continue
        path_part, query_part, frag_part = _split_dest_suffix(link.raw_dest)
        if not path_part:
            continue
        trailing_slash = path_part.endswith("/")
        decoded_path = urllib.parse.unquote(path_part)

        # 先に論理正規化を確定してからプロジェクトルート内実体解決を適用し、`alias/../b.md` 誤解決と `%00` 例外を防ぐ（M15-01・N16-01対策）
        logical_norm, before_real, before_in_root = _resolve_logical_link_target(
            root_real, old_parent_rel, decoded_path
        )

        if logical_norm in batch_map:
            in_batch = True
            target_logical = batch_map[logical_norm]
            existed_before = True
        elif before_in_root and before_real is not None and before_real in batch_real_to_retired:
            in_batch = True
            target_logical = batch_real_to_retired[before_real]
            existed_before = True
        else:
            in_batch = False
            existed_before = before_in_root
            target_logical = logical_norm

        new_rel_path = posixpath.relpath(target_logical, retired_parent_rel)
        if trailing_slash and not new_rel_path.endswith("/"):
            new_rel_path += "/"
        encoded_new_path = _encode_md_rel_path(new_rel_path, wrapped_angles=link.wrapped_angles)
        raw_output_suffix = _split_raw_dest_suffix_for_output(link.raw_dest, wrapped_angles=link.wrapped_angles)
        new_dest = f"{encoded_new_path}{raw_output_suffix}"

        # 出力URLをMarkdown構文・相対リンク種別（スキーム誤認防止）・URL構文のすべてで再解析し整合を検証する（M14-01・M16-02対策）
        md_roundtrip_ok = _is_relative_file_link(new_dest)
        if md_roundtrip_ok and link.kind in ("inline", "image"):
            synth = f"(<{new_dest}>)" if link.wrapped_angles else f"({new_dest})"
            parsed = _scan_inline_dest(synth, 0, len(synth))
            md_roundtrip_ok = (
                parsed is not None
                and parsed[3] == len(synth) - 1
                and synth[parsed[0] : parsed[1]] == new_dest
            )
        elif md_roundtrip_ok and link.kind == "refdef":
            synth_ref = f"[r]: <{new_dest}>" if link.wrapped_angles else f"[r]: {new_dest}"
            ref_links = extract_markdown_links(synth_ref)
            md_roundtrip_ok = (
                len(ref_links) == 1
                and ref_links[0].kind == "refdef"
                and ref_links[0].raw_dest == new_dest
            )
        out_path_part, out_query, out_frag = _split_dest_suffix(new_dest)
        out_decoded = urllib.parse.unquote(out_path_part)
        roundtrip_ok = md_roundtrip_ok and (out_query == query_part) and (out_frag == frag_part)
        if not roundtrip_ok:
            resolves_after = False
        elif in_batch:
            resolved_after_norm = posixpath.normpath(
                posixpath.join(retired_parent_rel, out_decoded)
            )
            resolves_after = resolved_after_norm == target_logical
        elif existed_before and before_real is not None:
            _, after_real, after_in_root = _resolve_logical_link_target(
                root_real, retired_parent_rel, out_decoded
            )
            resolves_after = (
                after_in_root
                and after_real is not None
                and after_real == before_real
                and after_real not in deleted_after
                and not after_real.is_relative_to(tx_root_real)
            )
        else:
            resolves_after = False

        if not existed_before:
            preexisting_broken.append(
                {
                    "doc": source_rel,
                    "line": link.line,
                    "before": link.raw_dest,
                    "after": new_dest,
                }
            )
        elif not resolves_after:
            newly_broken.append(
                {
                    "doc": source_rel,
                    "line": link.line,
                    "before": link.raw_dest,
                    "after": new_dest,
                }
            )

        replacements.append((link.dest_start, link.dest_end, new_dest))
        rewritten.append(
            {
                "doc": source_rel,
                "line": link.line,
                "kind": link.kind,
                "before": link.raw_dest,
                "after": new_dest,
                "same_batch": in_batch,
            }
        )

    if not replacements:
        return text_lf, rewritten, preexisting_broken, newly_broken

    # 末尾オフセットから順に置換して位置ずれを防ぐ
    pieces = list(text_lf)
    out_parts: list[str] = []
    cursor = 0
    for start, end, new_val in replacements:
        out_parts.append(text_lf[cursor:start])
        out_parts.append(new_val)
        cursor = end
    out_parts.append(text_lf[cursor:])
    del pieces
    return "".join(out_parts), rewritten, preexisting_broken, newly_broken


def _iter_active_markdown_docs_for_incoming(
    root_real: Path,
) -> tuple[list[tuple[str, Path]], list[dict[str, str]]]:
    """現行ツリー配下のMarkdown文書を論理パス基準で列挙し（プロジェクト内 `.md` symlink別名を含む）、走査・解決エラーを網羅収集する（M17-02・M18-02対策）。"""
    docs: list[tuple[str, Path]] = []
    scan_errors: list[dict[str, str]] = []

    def _on_walk_error(err: OSError) -> None:
        scan_errors.append(
            {
                "path": str(getattr(err, "filename", "") or ""),
                "reason": f"walk_error: {err}",
            }
        )

    for dirpath, dirnames, filenames in os.walk(
        root_real, topdown=True, followlinks=False, onerror=_on_walk_error
    ):
        cur_dir = Path(dirpath)
        kept_dirs: list[str] = []
        for dname in sorted(dirnames):
            if is_excluded_dir_name(dname):
                continue
            validate_path_chars(dname)
            dpath = cur_dir / dname
            try:
                is_dir_sym = dpath.is_symlink()
            except OSError as e:
                scan_errors.append(
                    {
                        "path": dpath.relative_to(root_real).as_posix(),
                        "reason": f"stat_error: {e}",
                    }
                )
                continue
            if is_dir_sym:
                try:
                    resolved_d = dpath.resolve()
                except (OSError, RuntimeError) as e:
                    scan_errors.append(
                        {
                            "path": dpath.relative_to(root_real).as_posix(),
                            "reason": f"symlink_error: {e}",
                        }
                    )
                    continue
                if not resolved_d.is_relative_to(root_real):
                    raise SeihonPathError(
                        f"プロジェクトルート外を指すディレクトリsymlinkを検出した: {dpath.relative_to(root_real).as_posix()}"
                    )
                # 内向きディレクトリ symlink は循環防止のため os.walk で辿らない
                continue
            kept_dirs.append(dname)
        dirnames[:] = kept_dirs

        for fname in sorted(filenames):
            validate_path_chars(fname)
            fpath = cur_dir / fname
            logical_rel = fpath.relative_to(root_real).as_posix()
            try:
                resolved_f = fpath.resolve()
            except (OSError, RuntimeError) as e:
                scan_errors.append(
                    {
                        "path": logical_rel,
                        "reason": f"resolve_error: {e}",
                    }
                )
                continue
            if not resolved_f.is_relative_to(root_real):
                raise SeihonPathError(
                    f"プロジェクトルート外を指すファイルsymlinkを検出した: {logical_rel}"
                )
            try:
                is_reg_file = resolved_f.is_file()
            except OSError as e:
                # 通常ファイル判定時の stat 失敗も走査不能文書へ集約し検証失敗（終了コード1）へ統一する（M17-02対策）
                scan_errors.append(
                    {
                        "path": logical_rel,
                        "reason": f"stat_error: {e}",
                    }
                )
                continue
            if not is_reg_file:
                continue
            # 解決先が除外ディレクトリ（old/ や .seihon/ 等）配下なら内向きsymlink経由でも除外する
            rel_parts = resolved_f.relative_to(root_real).parts
            if any(is_excluded_dir_name(part) for part in rel_parts[:-1]):
                continue
            # 実体拡張子でなく論理パス拡張子で Markdown 判定し、`a.md -> notes.txt` 別名も見落とさない（M18-02対策）
            if fpath.suffix.lower() not in _MD_EXTS:
                continue
            docs.append((logical_rel, resolved_f))

    docs.sort(key=lambda item: item[0])
    scan_errors.sort(key=lambda item: (item["path"], item["reason"]))
    return docs, scan_errors


def _scan_incoming_links(
    root_real: Path,
    target_rels: set[str],
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """現行ツリー内の他Markdown文書から対象文書群への着信相対リンク（プロジェクト内symlink別名経由を含む）と走査不能文書を列挙する（M17-02・M18-02対策）。"""
    active_md_docs, scan_errors = _iter_active_markdown_docs_for_incoming(root_real)
    target_real_to_rel: dict[Path, str] = {}
    for rel in target_rels:
        try:
            target_real_to_rel[(root_real / rel).resolve()] = rel
        except (OSError, RuntimeError):
            pass

    incoming: list[dict[str, Any]] = []
    for rel_posix, resolved_path in active_md_docs:
        if rel_posix in target_rels:
            continue
        text, _, err = read_utf8_bounded(resolved_path)
        if text is None or err is not None:
            # 上限サイズ超過・エンコード不正・読取不可の現行Markdown文書を黙殺せず検証未完了として報告する（M17-02対策）
            scan_errors.append(
                {
                    "path": rel_posix,
                    "reason": err or "read_error",
                }
            )
            continue
        text_lf = _normalize_to_lf(text)
        parent_rel = posixpath.dirname(rel_posix)
        try:
            extracted_links = extract_markdown_links(text_lf)
        except Exception as e:
            scan_errors.append(
                {
                    "path": rel_posix,
                    "reason": f"parse_error: {type(e).__name__}: {e}",
                }
            )
            continue
        for link in extracted_links:
            if not _is_relative_file_link(link.raw_dest):
                continue
            path_part, _, frag_part = _split_dest_suffix(link.raw_dest)
            if not path_part:
                continue
            decoded_path = urllib.parse.unquote(path_part)
            # 先に論理正規化を確定してからプロジェクトルート内実体解決を適用する（M15-01・N16-01対策）
            target_norm, cand_real, cand_in_root = _resolve_logical_link_target(
                root_real, parent_rel, decoded_path
            )
            matched_target: str | None = None
            if target_norm in target_rels:
                matched_target = target_norm
            elif cand_in_root and cand_real is not None:
                matched_target = target_real_to_rel.get(cand_real)

            if matched_target is not None:
                incoming.append(
                    {
                        "source": rel_posix,
                        "line": link.line,
                        "target": matched_target,
                        "raw_link": link.raw_dest,
                        "fragment": frag_part[1:] if frag_part.startswith("#") else "",
                    }
                )
    incoming.sort(key=lambda item: (item["source"], item["line"], item["target"], item["raw_link"]))
    scan_errors.sort(key=lambda item: (item["path"], item["reason"]))
    return incoming, scan_errors


def _build_retire_header(
    *,
    generation_id: str,
    retired_at: str,
    source_rel: str,
    doc_sha256: str,
    code_hashes: dict[str, list[str]],
    reasons: list[str],
    preexisting_broken: list[dict[str, Any]],
    dangling_incoming: list[dict[str, Any]],
) -> str:
    """`<!-- seihon:retired:start -->` 〜 `<!-- seihon:retired:end -->` の退避ヘッダを生成する。"""
    code_hashes_json = json.dumps(code_hashes, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    lines = [
        _RETIRE_START,
        "> **退避済み（Archived）**",
        f"> - `generation_id`: `{generation_id}`",
        f"> - `retired_at`: `{retired_at}`",
        f"> - `source_path`: `{source_rel}`",
        f"> - `doc_sha256`: `{doc_sha256}`",
        f"> - `code_hashes`: `{code_hashes_json}`",
        "> - 陳腐化理由:",
    ]
    for reason in reasons:
        clean_reason = reason.replace("\r\n", " ").replace("\n", " ").replace("\r", " ").strip()
        lines.append(f">   - {clean_reason}")
    if preexisting_broken:
        lines.append("> - 元からリンク切れ:")
        for b in preexisting_broken:
            lines.append(f">   - `{b['before']}`（L{b['line']}）")
    if dangling_incoming:
        lines.append("> - 着信リンク警告（`--allow-dangling-incoming`）:")
        for inc in dangling_incoming:
            lines.append(f">   - `{inc['source']}`（L{inc['line']}: `{inc['raw_link']}`）")
    lines.append(_RETIRE_END)
    return "\n".join(lines)


def _skip_yaml_frontmatter_end(lines: list[str]) -> int:
    """先頭にYAMLフロントマター（行頭の `---` 〜 行頭の `---`/`...`）があればその直後行インデックスを返す。"""
    if not lines or not re.match(r"^---[ \t]*$", lines[0]):
        return 0
    for idx in range(1, len(lines)):
        # YAML 1.2 仕様に従いインデント0の文書境界のみ終了マーカーとして受理する（ブロックスカラー内誤認防止）
        if re.match(r"^(?:---|\.\.\.)[ \t]*$", lines[idx]):
            return idx + 1
    return 0


_SETEXT_H1_UNDERLINE_RE = re.compile(r"^ {0,3}=+[ \t]*$")


def _locate_retire_header_position(
    lines: list[str],
    fenced: list[bool],
) -> tuple[int, int | None, tuple[int, int] | None]:
    """挿入・読取で共通の退避ヘッダ位置を返す `(body_start_idx, h1_idx, existing_span)`。

    YAMLフロントマターをスキップし、コードブロック外の最初のH1（ATX `# ...` または
    Setext `===` 下線）直下（H1不在時は先頭）に存在する正規の
    `<!-- seihon:retired:start -->` 〜 `<!-- seihon:retired:end -->` のみを識別する（N17-02対策）。
    """
    n = len(lines)
    body_start = _skip_yaml_frontmatter_end(lines)
    body_lines = lines[body_start:]
    b_fenced, b_html, b_stacks, _, b_blocks, _ = _analyze_markdown_lines(body_lines)
    h1_idx: int | None = None

    for rel_idx, line in enumerate(body_lines):
        idx = body_start + rel_idx
        if fenced[idx] or b_fenced[rel_idx]:
            continue
        if line.strip() == _RETIRE_START:
            # H1より前に正規ヘッダがある場合は H1 不在時の先頭ヘッダとして扱う
            break
        # CommonMark §4.6 HTMLブロック判定（b_html）を用い、インラインコード内の `<!--` を誤認しない（N17-02対策）
        if b_html[rel_idx] or b_stacks[rel_idx]:
            continue
        if _H1_RE.match(line):
            h1_idx = idx
            break
        # CommonMark §4.3: 同一トップレベル段落に直続する `===` 下線行を Setext H1 として認識する
        if (
            rel_idx > 0
            and _SETEXT_H1_UNDERLINE_RE.match(line)
            and not b_fenced[rel_idx - 1]
            and not b_html[rel_idx - 1]
            and not b_stacks[rel_idx - 1]
            and b_blocks[rel_idx] == b_blocks[rel_idx - 1]
            and not _is_md_blank_line(body_lines[rel_idx - 1])
        ):
            h1_idx = idx
            break

    # 正規ヘッダの探索起点は H1 があるなら H1 直後、無ければフロントマター直後
    probe_start = (h1_idx + 1) if h1_idx is not None else body_start
    existing_span: tuple[int, int] | None = None
    for idx in range(probe_start, n):
        if fenced[idx]:
            break
        stripped = lines[idx].strip()
        if not stripped:
            continue
        if stripped == _RETIRE_START:
            for k in range(idx + 1, n):
                if fenced[k]:
                    break
                if lines[k].strip() == _RETIRE_END:
                    existing_span = (idx, k)
                    break
        break

    return body_start, h1_idx, existing_span


def _insert_retire_header_idempotent(text_lf: str, header_block: str) -> str:
    """H1直下（H1不在時はフロントマター直後／先頭）へ退避ヘッダを冪等に挿入・置換する（フェンス内無改変）。"""
    lines = text_lf.split("\n")
    fenced = _find_fenced_line_mask(lines)
    body_start, h1_idx, existing_span = _locate_retire_header_position(lines, fenced)
    if existing_span is not None:
        s_idx, e_idx = existing_span
        new_lines = lines[:s_idx] + header_block.split("\n") + lines[e_idx + 1 :]
        return "\n".join(new_lines)

    if h1_idx is None:
        if body_start > 0:
            fm = "\n".join(lines[:body_start])
            rest = "\n".join(lines[body_start:]).lstrip("\n")
            if rest:
                return f"{fm}\n\n{header_block}\n\n{rest}"
            return f"{fm}\n\n{header_block}\n"
        if not text_lf:
            return header_block + "\n"
        return header_block + "\n\n" + text_lf.lstrip("\n")

    before = "\n".join(lines[: h1_idx + 1])
    after = "\n".join(lines[h1_idx + 1 :]).lstrip("\n")
    if after:
        return f"{before}\n\n{header_block}\n\n{after}"
    return f"{before}\n\n{header_block}\n"


def _parse_retire_header_metadata(text_lf: str) -> dict[str, Any] | None:
    """コードフェンス外の所定位置にある退避ヘッダからメタデータ（doc_sha256・code_hashes 等）を抽出する。"""
    lines = text_lf.split("\n")
    fenced = _find_fenced_line_mask(lines)
    _, _, span = _locate_retire_header_position(lines, fenced)
    if span is None:
        return None
    block = "\n".join(lines[span[0] + 1 : span[1]])
    meta: dict[str, Any] = {}
    for key in ("generation_id", "retired_at", "source_path", "doc_sha256", "code_hashes"):
        km = re.search(rf"`{key}`:\s*`([^`]+)`", block)
        if km:
            val = km.group(1)
            if key == "code_hashes":
                try:
                    meta[key] = json.loads(val)
                except json.JSONDecodeError:
                    return None
            else:
                meta[key] = val
    return meta if "doc_sha256" in meta else None


def _find_latest_retired_meta(
    parent_dir: Path,
    source_name: str,
    source_rel: str,
    root_real: Path,
) -> tuple[str, dict[str, Any]] | None:
    """同階層 `old/` 内の直近退避ファイル（同一文書由来）の `(rel_posix, metadata)` を返す。"""
    old_dir = parent_dir / "old"
    if not old_dir.exists() or old_dir.is_symlink() or not old_dir.is_dir():
        return None
    old_dir_real = old_dir.resolve()
    if not old_dir_real.is_relative_to(root_real):
        return None
    stem = Path(source_name).stem
    suffix = Path(source_name).suffix
    pat = re.compile(
        rf"^(\d{{4}}-\d{{2}}-\d{{2}})-{re.escape(stem)}(?:-(\d{{2,}}))?{re.escape(suffix)}$"
    )
    candidates: list[tuple[str, int, str, Path]] = []
    for entry in old_dir_real.iterdir():
        if entry.is_symlink() or not entry.is_file():
            continue
        m = pat.match(entry.name)
        if not m:
            continue
        seq = int(m.group(2)) if m.group(2) else 1
        candidates.append((m.group(1), seq, entry.name, entry))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
    for _, _, _, path in candidates:
        text, _, err = read_utf8_bounded(path)
        if text is None or err is not None:
            continue
        meta = _parse_retire_header_metadata(_normalize_to_lf(text))
        if meta and meta.get("source_path") == source_rel:
            return to_posix_relpath(path, root_real), meta
    return None


def _allocate_retired_path(
    parent_dir: Path,
    source_name: str,
    date_str: str,
    reserved: set[Path],
) -> Path:
    """既存履歴を上書きしない同階層 `old/YYYY-MM-DD-<name>`（衝突時は `-02` 以降）を割り当てる。"""
    old_dir = parent_dir / "old"
    stem = Path(source_name).stem
    suffix = Path(source_name).suffix
    first = old_dir / f"{date_str}-{source_name}"
    if not first.exists() and first not in reserved:
        reserved.add(first)
        return first
    seq = 2
    while True:
        cand = old_dir / f"{date_str}-{stem}-{seq:02d}{suffix}"
        if not cand.exists() and cand not in reserved:
            reserved.add(cand)
            return cand
        seq += 1


def _collect_doc_code_hashes(
    root_real: Path,
    docs_info: list[tuple[str, str]],
) -> dict[str, dict[str, list[str]]]:
    """各対象文書が宣言する定義IDに紐づく現行コード外形ハッシュ集合を取得する。"""
    declared_by_doc: dict[str, list[str]] = {}
    any_declared = False
    for rel_posix, text_lf in docs_info:
        decls, _ = trace_index.extract_doc_ids(text_lf, rel_posix)
        ids = sorted({d["id"] for d in decls})
        declared_by_doc[rel_posix] = ids
        if ids:
            any_declared = True

    if not any_declared:
        return {rel: {} for rel, _ in docs_info}

    candidate, _ = trace_index.build_candidate_index(root_real, strict=False)
    hashes_by_id: dict[str, set[str]] = {}
    for bnd in candidate.get("bindings", []):
        shape_hash = bnd.get("shape_hash", "")
        if not shape_hash:
            continue
        for def_id in bnd.get("ids", []):
            hashes_by_id.setdefault(def_id, set()).add(shape_hash)

    result: dict[str, dict[str, list[str]]] = {}
    for rel_posix, _ in docs_info:
        doc_map: dict[str, list[str]] = {}
        for def_id in declared_by_doc[rel_posix]:
            doc_map[def_id] = sorted(hashes_by_id.get(def_id, set()))
        result[rel_posix] = doc_map
    return result


def _ensure_no_symlink_chain(target: Path, root_real: Path) -> Path:
    """`root_real` から `target` に至る各階層に symlink が一切介在しないことを検証し実体Pathを返す。"""
    # 先に字面上で root_real 配下かを確定するため、相対化できることを検証する
    try:
        rel_parts = target.relative_to(root_real).parts
    except ValueError:
        resolved_try = target.resolve()
        if not resolved_try.is_relative_to(root_real):
            raise SeihonPathError(f"プロジェクトルート外のパスは許可されない: {target}")
        rel_parts = resolved_try.relative_to(root_real).parts

    cur = root_real
    for part in rel_parts:
        cur = cur / part
        if cur.is_symlink():
            raise SeihonPathError(f"管理領域または対象経路に symlink が含まれているため拒否した: {cur}")
    resolved = cur.resolve()
    if not resolved.is_relative_to(root_real):
        raise SeihonPathError(f"プロジェクトルート外への解決を検出した: {target}")
    return resolved


def _ensure_seihon_admin_dir(root_real: Path, *subparts: str, must_exist: bool = False) -> Path:
    """`.seihon/` 配下の管理ディレクトリ経路で全階層 symlink を禁止し安全に解決する。"""
    cur = root_real / ".seihon"
    if cur.is_symlink():
        raise SeihonPathError(".seihon ディレクトリに symlink は使用できない")
    if cur.exists() and not cur.is_dir():
        raise SeihonPathError(".seihon が通常ディレクトリではない")
    for part in subparts:
        cur = cur / part
        if cur.is_symlink():
            raise SeihonPathError(f"管理ディレクトリ経路に symlink は使用できない: {cur}")
        if cur.exists() and not cur.is_dir():
            raise SeihonPathError(f"管理ディレクトリが通常ディレクトリではない: {cur}")
    if must_exist and not cur.exists():
        raise SeihonPathError(f"管理ディレクトリが存在しない: {cur}")
    return cur


def _verify_terminal_tx_consistency(
    tx_dir: Path,
    tx_data: dict[str, Any],
    *,
    root_real: Path | None = None,
    verify_retired_exists: bool = False,
) -> str | None:
    """終端状態（`committed` / `aborted`）を名乗る tx.json とディスク残存資材・正式履歴の整合を検査し、矛盾理由を返す。"""
    st = tx_data.get("status")
    if st not in ("committed", "aborted"):
        return f"終端状態ではない: {st!r}"
    completed_at = tx_data.get("completed_at")
    if not isinstance(completed_at, str) or not completed_at.strip():
        return f"終端状態 {st} に completed_at が欠落している"
    items = tx_data.get("items")
    if not isinstance(items, list) or not items:
        return f"終端状態 {st} の items が不正である"
    if st == "committed":
        for it in items:
            if not isinstance(it, dict) or it.get("retired_committed") is not True or it.get("active_updated") is not True:
                return "committed 状態だが未完了の項目フラグ（retired_committed / active_updated）が残存している"
            if verify_retired_exists and root_real is not None:
                ret_rel = str(it.get("retired_rel") or "")
                ret_sha = str(it.get("retired_sha256") or "")
                try:
                    ret_p = _ensure_no_symlink_chain(root_real / validate_path_chars(ret_rel), root_real)
                except (SeihonPathError, SeihonJsonError) as exc:
                    return f"committed 履歴パス検証失敗: {exc}"
                if not ret_p.exists() or ret_p.is_symlink() or not ret_p.is_file():
                    return f"committed 状態だが正式履歴ファイルが欠損している: {ret_rel}"
                if _sha256_bytes(ret_p.read_bytes()) != ret_sha:
                    return f"committed 状態だが正式履歴ファイルのSHA-256が一致しない: {ret_rel}"
    for leftover in ("backups", "staged_retired", "staged_replace", "captured", "manifest.json"):
        p = tx_dir / leftover
        if p.exists() or p.is_symlink():
            return f"終端状態 {st} にもかかわらず復旧資材 {leftover} が残存している（status 単独改ざん疑い）"
    return None


def _find_incomplete_transactions(root_real: Path) -> list[dict[str, Any]]:
    """`.seihon/tx/` 配下に未完了（committed/aborted 以外）または終端矛盾・破損した tx がないか検査する。"""
    seihon_dir = _ensure_seihon_admin_dir(root_real)
    if not seihon_dir.exists():
        return []
    tx_root = _ensure_seihon_admin_dir(root_real, "tx")
    if not tx_root.exists():
        return []
    incomplete: list[dict[str, Any]] = []
    for entry in sorted(tx_root.iterdir(), key=lambda p: p.name):
        if entry.is_symlink():
            raise SeihonPathError(f".seihon/tx 配下に symlink を検出した: {entry.name}")
        if not entry.is_dir():
            continue
        tx_file = entry / "tx.json"
        if tx_file.is_symlink():
            raise SeihonPathError(f"tx.json に symlink を検出した: {entry.name}/tx.json")
        if not tx_file.exists():
            incomplete.append({"tx_id": entry.name, "status": "corrupt_missing_tx_json"})
            continue
        _ensure_no_symlink_chain(tx_file, root_real)
        try:
            data = load_json_strict(tx_file)
        except SeihonJsonError as e:
            incomplete.append({"tx_id": entry.name, "status": f"corrupt_tx_json: {e}"})
            continue
        if not isinstance(data, dict):
            incomplete.append({"tx_id": entry.name, "status": "corrupt_non_object_tx_json"})
            continue
        st = data.get("status")
        if st not in ("committed", "aborted"):
            incomplete.append({"tx_id": str(data.get("tx_id") or entry.name), "status": str(st)})
            continue
        inconsistency = _verify_terminal_tx_consistency(entry, data)
        if inconsistency is not None:
            incomplete.append({"tx_id": str(data.get("tx_id") or entry.name), "status": f"inconsistent_{st}: {inconsistency}"})
    return incomplete


def _validate_not_direct_symlink(raw_path: str | os.PathLike[str], base_dir: Path, root_real: Path) -> Path:
    """対象ファイル自体が symlink でなく、root_real 内の通常ファイルであることを検証して実体Pathを返す。"""
    raw = validate_path_chars(raw_path)
    cand = Path(raw)
    if not cand.is_absolute():
        cand = base_dir / cand
    parent_real = ensure_within_root(cand.parent, root_real)
    direct = parent_real / cand.name
    if direct.is_symlink():
        raise SeihonPathError(f"シンボリックリンク自体は対象にできない: {raw}")
    resolved = ensure_within_root(direct, root_real)
    if not resolved.exists() or not resolved.is_file():
        raise SeihonPathError(f"対象ファイルが存在しないか通常ファイルではない: {raw}")
    st = resolved.stat()
    if not stat.S_ISREG(st.st_mode):
        raise SeihonPathError(f"対象が通常ファイルではない: {raw}")
    return resolved


def _validate_staging_candidate(
    raw_path: str | os.PathLike[str],
    base_dir: Path,
    root_real: Path,
) -> tuple[Path, str]:
    """`--replace-with` 候補が `.seihon/staging/<tx_id>/` 配下に symlink なしで隔離されていることを検証する。"""
    staging_root = _ensure_seihon_admin_dir(root_real, "staging", must_exist=True)
    resolved = _validate_not_direct_symlink(raw_path, base_dir, root_real)
    staging_real = staging_root.resolve()
    if not resolved.is_relative_to(staging_real):
        raise SeihonPathError(
            f"置換候補は .seihon/staging/<tx_id>/ 配下へ隔離する必要がある: {raw_path}"
        )
    # 入力経路自体にも .seihon 経由の symlink や別名参照がないことを全階層検査する
    raw = validate_path_chars(raw_path)
    cand = Path(raw)
    if not cand.is_absolute():
        cand = base_dir / cand
    _ensure_no_symlink_chain(cand, root_real)
    _ensure_no_symlink_chain(resolved, root_real)

    rel_in_staging = resolved.relative_to(staging_real)
    if len(rel_in_staging.parts) < 2:
        raise SeihonPathError(
            f"置換候補は .seihon/staging/<tx_id>/ 配下のサブディレクトリへ配置する必要がある: {raw_path}"
        )
    staging_tx_name = rel_in_staging.parts[0]
    if not _TX_ID_RE.match(staging_tx_name):
        raise SeihonPathError(f"staging 配下のトランザクション名が不正である: {staging_tx_name!r}")
    staging_subdir = _ensure_seihon_admin_dir(root_real, "staging", staging_tx_name, must_exist=True)
    return resolved, to_posix_relpath(staging_subdir, root_real)


@contextlib.contextmanager
def _tx_process_lock(root_real: Path) -> Iterator[None]:
    """複数プロセス間の同時退避・復旧による競合を防ぐため `.seihon/.tx.lock` で非ブロッキング排他ロックを取得する。"""
    seihon_dir = _ensure_seihon_admin_dir(root_real)
    seihon_dir.mkdir(parents=True, exist_ok=True)
    lock_path = seihon_dir / ".tx.lock"
    if lock_path.is_symlink():
        raise SeihonPathError(f"ロックファイルに symlink は使用できない: {lock_path}")
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(lock_path), flags, 0o600)
    except OSError as e:
        raise SeihonPathError(f"トランザクションロックを開けない: {lock_path}: {e}") from e
    try:
        if fcntl is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as e:
                raise SeihonPathError(
                    "別の退避・復旧プロセスが進行中のため同時実行を拒否した"
                ) from e
        yield
    finally:
        if fcntl is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        os.close(fd)


def _write_all_bytes(fd: int, data: bytes) -> None:
    """POSIX の部分出力（short write）に備えて全バイト出力完了までループする。"""
    view = memoryview(data)
    written = 0
    total = len(data)
    while written < total:
        n = os.write(fd, view[written:])
        if n <= 0:
            raise OSError(f"ファイルへの出力が0バイトで停止した（{written}/{total} バイト）")
        written += n


def _write_verified_temp_file(
    parent_real: Path,
    base_name: str,
    data: bytes,
    suffix: str,
) -> Path:
    """一時ファイルを排他作成・全量書込・fsync・サイズおよびSHA-256検証付きで生成する。"""
    tok = uuid.uuid4().hex[:10]
    tmp_path = parent_real / f".{base_name}.{tok}{suffix}"
    fd = os.open(str(tmp_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        _write_all_bytes(fd, data)
        os.fsync(fd)
    except BaseException:
        os.close(fd)
        if tmp_path.exists():
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise
    os.close(fd)

    expected_sha = _sha256_bytes(data)
    actual_bytes = tmp_path.read_bytes()
    if len(actual_bytes) != len(data) or _sha256_bytes(actual_bytes) != expected_sha:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise OSError(f"一時ファイルの内容検証に失敗した（サイズまたはSHA-256不一致）: {tmp_path}")
    return tmp_path


def _derive_expected_hist_tmp_rel(tx_id: str, idx: int, retired_rel: str) -> str:
    """項目固有・不変マニフェスト拘束の一時履歴相対パスを決定論的に導出する（B8-01・N7-01対策）。"""
    parent_rel = posixpath.dirname(retired_rel)
    base_name = posixpath.basename(retired_rel)
    tmp_name = f".{base_name}.{tx_id}.{idx:03d}.seihon-tmp"
    return f"{parent_rel}/{tmp_name}" if parent_rel else tmp_name


def _read_all_fd(fd: int) -> bytes:
    """オープン済みファイル記述子からEOFまで全バイトを読み切る。"""
    chunks: list[bytes] = []
    while True:
        chunk = os.read(fd, 65536)
        if not chunk:
            break
        chunks.append(chunk)
    return b"".join(chunks)


def _lease_verify_and_optionally_unlink(
    cap_path: Path,
    expected_shas: set[str],
    *,
    do_unlink: bool,
) -> str:
    """Linux `F_SETLEASE(F_RDLCK)` で書込可能fdの非存在を原子確認した上でSHA照合および任意でunlinkを行う（B3-01・B7-01対策）。

    lease 非対応・取得不能環境では安全側（Fail-Closed）として削除へ進まず `'lease_unsupported'` を返す。
    戻り値: `'ok'` / `'deleted'` / `'active_writer'` / `'lease_unsupported'` / `'sha_mismatch'`
    """
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(cap_path), flags)
    lease_held = False
    try:
        setlease = getattr(fcntl, "F_SETLEASE", None) if fcntl is not None else None
        rdlck = getattr(fcntl, "F_RDLCK", None) if fcntl is not None else None
        unlck = getattr(fcntl, "F_UNLCK", None) if fcntl is not None else None
        if setlease is None or rdlck is None or unlck is None:
            return "lease_unsupported"
        try:
            fcntl.fcntl(fd, setlease, rdlck)
            lease_held = True
        except BlockingIOError:
            return "active_writer"
        except OSError as exc:
            if exc.errno in (errno.EAGAIN, errno.EACCES):
                return "active_writer"
            if exc.errno in (errno.EINVAL, errno.ENOSYS, errno.EOPNOTSUPP, errno.EPERM):
                return "lease_unsupported"
            raise
        data = _read_all_fd(fd)
        if _sha256_bytes(data) not in expected_shas:
            return "sha_mismatch"
        if do_unlink:
            os.unlink(cap_path)
            return "deleted"
        return "ok"
    finally:
        if lease_held and fcntl is not None:
            try:
                fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_UNLCK)
            except OSError:
                pass
        os.close(fd)


def _atomic_create_exclusive_bytes(
    target_path: Path,
    data: bytes,
    root_real: Path,
    *,
    suffix: str = ".new",
    fixed_tmp_path: Path | None = None,
    on_linked: Callable[[], None] | None = None,
) -> None:
    """既存ファイルを絶対に上書きしない排他配置（検証済み一時ファイル→POSIX `os.link`→任意コールバック→一時削除）を行う。"""
    parent_real = ensure_within_root(target_path.parent, root_real)
    parent_real.mkdir(parents=True, exist_ok=True)
    expected_sha = _sha256_bytes(data)
    if fixed_tmp_path is not None:
        tmp_path = _ensure_no_symlink_chain(fixed_tmp_path, root_real)
        if tmp_path.parent.resolve() != parent_real.resolve() or tmp_path == target_path:
            raise SeihonPathError(f"一時履歴パスが配置先親または本体と不整合である: {tmp_path}")
        if tmp_path.exists() or tmp_path.is_symlink():
            if tmp_path.is_symlink() or not tmp_path.is_file():
                raise SeihonPathError(f"一時履歴パスが通常ファイルではない: {tmp_path}")
            if _sha256_bytes(tmp_path.read_bytes()) != expected_sha:
                os.unlink(tmp_path)
        if not tmp_path.exists():
            fd = os.open(str(tmp_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            try:
                _write_all_bytes(fd, data)
                os.fsync(fd)
            except BaseException:
                os.close(fd)
                if tmp_path.exists():
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass
                raise
            os.close(fd)
            actual_bytes = tmp_path.read_bytes()
            if len(actual_bytes) != len(data) or _sha256_bytes(actual_bytes) != expected_sha:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
                raise OSError(f"一時ファイルの内容検証に失敗した（サイズまたはSHA-256不一致）: {tmp_path}")
    else:
        tmp_path = _write_verified_temp_file(parent_real, target_path.name, data, suffix)

    try:
        os.link(tmp_path, target_path)
    except FileExistsError as e:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise OSError(f"配置先ファイルが直前に作成されたため上書きを中止した: {target_path}") from e
    except BaseException:
        if tmp_path.exists():
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise
    _fsync_dir(parent_real)
    # 公開直後・一時履歴削除前に committed 証跡を永続化することで unlink 後クラッシュでも初回 resume で完走する（N9-01対策）
    if on_linked is not None:
        on_linked()
    os.unlink(tmp_path)
    _fsync_dir(parent_real)


def _write_captured_meta(
    cap_path: Path,
    *,
    idx: int,
    source_rel: str,
    expected_shas: set[str],
    op: str,
    root_real: Path,
) -> Path:
    """回収済みinode個別の期待SHA・由来項目を `.meta.json` へ記録し、別項目SHAとの誤一致を防ぐ（B3-01対策）。"""
    meta_path = cap_path.with_suffix(".meta.json")
    atomic_write_json(
        meta_path,
        {
            "index": idx,
            "source_rel": source_rel,
            "expected_shas": sorted(expected_shas),
            "op": op,
        },
        root_real,
    )
    return meta_path


def _remove_captured_pair(cap_path: Path) -> None:
    """回収実体と付随メタデータを安全に削除する。"""
    meta_path = cap_path.with_suffix(".meta.json")
    if cap_path.exists() or cap_path.is_symlink():
        os.unlink(cap_path)
    if meta_path.exists() or meta_path.is_symlink():
        os.unlink(meta_path)


def _preserve_conflict_inode(
    root_real: Path,
    tx_id: str,
    cap_path: Path,
    safe_base: str,
) -> Path:
    """競合を検知した回収済み実体を `.seihon/conflicts/<tx_id>/` へ無削除で保全する。"""
    conflicts_dir = _ensure_seihon_admin_dir(root_real, "conflicts", tx_id)
    conflicts_dir.mkdir(parents=True, exist_ok=True)
    dst = conflicts_dir / f"{safe_base}.{uuid.uuid4().hex[:8]}"
    os.replace(cap_path, dst)
    meta_path = cap_path.with_suffix(".meta.json")
    if meta_path.exists() and not meta_path.is_symlink():
        try:
            os.unlink(meta_path)
        except OSError:
            pass
    _fsync_dir(conflicts_dir)
    return dst


_AT_FDCWD = -100
_RENAME_EXCHANGE = 2
_DARWIN_RENAME_SWAP = 0x2
_EXCHANGE_LIBC: Any | None = None
_EXCHANGE_LIBC_INITIALIZED = False


def _get_exchange_libc() -> Any | None:
    global _EXCHANGE_LIBC, _EXCHANGE_LIBC_INITIALIZED
    if _EXCHANGE_LIBC_INITIALIZED:
        return _EXCHANGE_LIBC
    _EXCHANGE_LIBC_INITIALIZED = True
    if sys.platform == "linux":
        libc = ctypes.CDLL(None, use_errno=True)
        if hasattr(libc, "renameat2"):
            libc.renameat2.argtypes = [
                ctypes.c_int,
                ctypes.c_char_p,
                ctypes.c_int,
                ctypes.c_char_p,
                ctypes.c_uint,
            ]
            libc.renameat2.restype = ctypes.c_int
            _EXCHANGE_LIBC = libc
    elif sys.platform == "darwin":
        libc = ctypes.CDLL(None, use_errno=True)
        if hasattr(libc, "renamex_np"):
            libc.renamex_np.argtypes = [
                ctypes.c_char_p,
                ctypes.c_char_p,
                ctypes.c_uint,
            ]
            libc.renamex_np.restype = ctypes.c_int
            _EXCHANGE_LIBC = libc
    return _EXCHANGE_LIBC


def _atomic_exchange_files(path_a: Path, path_b: Path) -> bool:
    """Linux `renameat2(RENAME_EXCHANGE)` / macOS `renamex_np(RENAME_SWAP)` で2ファイルを隙間ゼロで原子的に交換する。

    原子的交換プリミティブ非対応環境（非対応OS・非対応FS）のみ False を返し、実 I/O エラーは OSError を送出する。
    """
    libc = _get_exchange_libc()
    if libc is None:
        return False
    a_bytes = os.fsencode(path_a)
    b_bytes = os.fsencode(path_b)
    ctypes.set_errno(0)
    if sys.platform == "linux":
        rc = libc.renameat2(_AT_FDCWD, a_bytes, _AT_FDCWD, b_bytes, _RENAME_EXCHANGE)
    else:
        rc = libc.renamex_np(a_bytes, b_bytes, _DARWIN_RENAME_SWAP)
    if rc == 0:
        return True
    err = ctypes.get_errno()
    if err in (errno.ENOSYS, errno.EINVAL, errno.EOPNOTSUPP):
        return False
    raise OSError(err, os.strerror(err), str(path_a), None, str(path_b))


def _cas_replace_active_file(
    source_path: Path,
    new_bytes: bytes,
    *,
    expected_shas: set[str],
    root_real: Path,
    tx_dir: Path,
    tx_id: str,
    safe_base: str,
    item_idx: int,
    source_rel: str,
    op: str = "replace",
) -> Path | None:
    """現行パスを空けない原子的交換＋項目別メタデータ付き非即時破棄CAS交換（B-01・B68-01・B68-02対策）。

    1. 回収メタデータを交換前に書き出し、交換直前に `source_path` の期待SHAを検証する（失敗しても現行パスは無傷）。
    2. Linux `renameat2(RENAME_EXCHANGE)` / macOS `renamex_np(RENAME_SWAP)` により `tmp_path`（新版）と `source_path`（旧版）を
       単一システムコールで隙間ゼロ交換する。原子的交換非対応環境では並行編集消失を防ぐため現行を書き換えずに安全停止する。
    3. 交換成立後に回収移動と巻き戻しの双方が失敗した二重障害では、`tmp_path` に残る回収実体を絶対に削除せず保全する。
    4. 交換直後に回収した旧実体（`cap_path`）のSHAを再検証し、交換の瞬間の並行編集・既存fd追記を検知した場合は
       現行パスを上書きせず回収実体を `.seihon/conflicts/<tx_id>/` へ無損失保全して停止する。
    """
    parent_real = ensure_within_root(source_path.parent, root_real)
    parent_real.mkdir(parents=True, exist_ok=True)
    tmp_path = _write_verified_temp_file(parent_real, source_path.name, new_bytes, ".casnew")

    captured_dir = _ensure_no_symlink_chain(tx_dir, root_real) / "captured"
    captured_dir.mkdir(parents=True, exist_ok=True)
    cap_path = captured_dir / f"{safe_base}.{uuid.uuid4().hex[:8]}.cap"
    meta_path = cap_path.with_suffix(".meta.json")
    exchanged = False

    try:
        if source_path.exists() or source_path.is_symlink():
            if source_path.is_symlink() or not source_path.is_file():
                raise SeihonPathError(f"交換直前の現行文書が通常ファイルではない: {source_path}")

            # 1. 交換直前検証: 現行文書が既に並行編集されている場合は一切ファイル操作せず最新編集を保持する
            pre_sha = _sha256_bytes(source_path.read_bytes())
            if pre_sha not in expected_shas:
                raise SeihonPathError(
                    f"最終交換直前に現行文書が並行編集されたため上書きを中止し最新編集を保持した: {source_path}"
                )

            # 内容が既に目標バイト列と完全一致している場合は不要な交換を省略する（非対応FSでの abort 完了保証・M69-01対策）
            new_sha = _sha256_bytes(new_bytes)
            if pre_sha == new_sha:
                if tmp_path.exists():
                    os.unlink(tmp_path)
                return None

            # 2. 回収メタデータを交換前に記録する（ここで失敗しても現行パスは一切動かず無傷のまま残る）
            _write_captured_meta(
                cap_path,
                idx=item_idx,
                source_rel=source_rel,
                expected_shas=expected_shas,
                op=op,
                root_real=root_real,
            )

            # 3. 交換直前再検証（メタ記録中の並行編集を交換前に遮断）
            pre_sha2 = _sha256_bytes(source_path.read_bytes())
            if pre_sha2 not in expected_shas:
                raise SeihonPathError(
                    f"最終交換直前に現行文書が並行編集されたため上書きを中止し最新編集を保持した: {source_path}"
                )

            # 4. 現行パスを空けない原子的交換を実行する（非対応環境では並行編集消失防止のため安全停止・B68-01対策）
            used_exchange = _atomic_exchange_files(tmp_path, source_path)
            if not used_exchange:
                raise SeihonPathError(
                    f"実行環境またはファイルシステムが原子的ファイル交換（RENAME_EXCHANGE / RENAME_SWAP）に非対応のため、"
                    f"並行編集の消失を防ぐため現行ファイルを変更せずに停止した: {source_path}"
                )
            exchanged = True

            # 交換後の tmp_path には直前まで source_path にあった実体（並行編集含む）が入っている。
            # 一度公開した source_path は巻き戻さず（巻き戻しで直後の並行編集を上書きしない・B69-01対策）、
            # captured/ 移動に失敗しても tmp_path の回収実体を無削除で保全する（B68-02対策）。
            try:
                os.replace(tmp_path, cap_path)
            except OSError as e:
                raise OSError(
                    f"回収済み旧実体の管理領域移動に失敗したため現行パスを変更せず回収実体を "
                    f"{to_posix_relpath(tmp_path, root_real)} に無削除で保全した: {source_path}: {e}"
                ) from e

            # 5. 交換後の回収実体照合: 交換の瞬間の並行編集や既存fd追記を検知したら現行パスを上書きせず保全する（B6-01対策）
            post_captured_sha = _sha256_bytes(cap_path.read_bytes())
            if post_captured_sha not in expected_shas:
                preserved = _preserve_conflict_inode(root_real, tx_id, cap_path, safe_base)
                _fsync_dir(parent_real)
                raise SeihonPathError(
                    f"交換直前・直後に並行編集または既存ファイル記述子からの追記を検知したため、"
                    f"現行パスを保持しつつ回収実体を {to_posix_relpath(preserved, root_real)} へ保全して停止した"
                )

            _fsync_dir(parent_real)
            return cap_path
        else:
            try:
                os.link(tmp_path, source_path)
            except FileExistsError as e:
                raise SeihonPathError(
                    f"復元直前に現行パスへ新規ファイルが作成されたため上書きを中止した: {source_path}"
                ) from e
            os.unlink(tmp_path)
            _fsync_dir(parent_real)
            return None
    except BaseException:
        if not exchanged:
            if cap_path.exists() or cap_path.is_symlink():
                try:
                    os.unlink(cap_path)
                except OSError:
                    pass
            if meta_path.exists() or meta_path.is_symlink():
                try:
                    os.unlink(meta_path)
                except OSError:
                    pass
            if tmp_path.exists():
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
        raise


def _cas_unlink_active_file(
    source_path: Path,
    *,
    expected_sha: str,
    root_real: Path,
    tx_dir: Path,
    tx_id: str,
    safe_base: str,
    item_idx: int,
    source_rel: str,
) -> Path:
    """単独退避での現行削除直前に tx 管理下の `captured/` へ項目別期待SHA付きで回収し最終清掃まで保持する。"""
    parent_real = ensure_within_root(source_path.parent, root_real)
    if not source_path.exists() or source_path.is_symlink() or not source_path.is_file():
        raise SeihonPathError(f"削除直前の現行文書が欠損または通常ファイルではない: {source_path}")
    captured_dir = _ensure_no_symlink_chain(tx_dir, root_real) / "captured"
    captured_dir.mkdir(parents=True, exist_ok=True)
    cap_path = captured_dir / f"{safe_base}.{uuid.uuid4().hex[:8]}.cap"
    os.replace(source_path, cap_path)
    _write_captured_meta(
        cap_path,
        idx=item_idx,
        source_rel=source_rel,
        expected_shas={expected_sha},
        op="unlink",
        root_real=root_real,
    )
    if _sha256_bytes(cap_path.read_bytes()) != expected_sha:
        try:
            os.link(cap_path, source_path)
            _remove_captured_pair(cap_path)
            _fsync_dir(parent_real)
        except FileExistsError:
            _preserve_conflict_inode(root_real, tx_id, cap_path, safe_base)
        raise SeihonPathError(
            f"削除直前に現行文書が並行編集されたため削除を中止し最新編集を保持した: {source_path}"
        )
    _fsync_dir(parent_real)
    return cap_path


def _compute_planned_deleted_staging_dirs(
    root_real: Path,
    planned_deleted_files: set[Path],
    candidate_paths: set[Path] | None = None,
) -> set[Path]:
    """完了清掃で候補ファイル削除後に空となって `rmdir` される staging 祖先ディレクトリ集合を事前算出する。"""
    dir_seed_paths = candidate_paths if candidate_paths is not None else planned_deleted_files
    if not dir_seed_paths:
        return set()
    staging_root = _ensure_seihon_admin_dir(root_real, "staging", must_exist=False)
    if not staging_root.exists():
        return set()
    staging_real = staging_root.resolve()
    candidate_dirs: set[Path] = set()
    for fpath in dir_seed_paths:
        cur = fpath.parent
        while cur != staging_real and cur.is_relative_to(staging_real):
            candidate_dirs.add(cur)
            cur = cur.parent

    deleted_dirs: set[Path] = set()
    for d in sorted(candidate_dirs, key=lambda p: len(p.parts), reverse=True):
        if not d.exists() or d.is_symlink() or not d.is_dir():
            continue
        children = [c.resolve() if not c.is_symlink() else c for c in d.iterdir()]
        if all(c in planned_deleted_files or c in deleted_dirs for c in children):
            deleted_dirs.add(d.resolve())
    return deleted_dirs


def _build_tx_manifest(tx_data: dict[str, Any]) -> dict[str, Any]:
    """トランザクション準備時の不変フィールドのみを抽出したマニフェスト辞書を構築する。"""
    immutable_items = []
    for it in tx_data.get("items", []):
        immutable_items.append(
            {
                "index": it.get("index"),
                "source_rel": it.get("source_rel"),
                "retired_rel": it.get("retired_rel"),
                "hist_tmp_rel": it.get("hist_tmp_rel"),
                "replace_source_rel": it.get("replace_source_rel"),
                "backup_rel": it.get("backup_rel"),
                "staged_retired_rel": it.get("staged_retired_rel"),
                "staged_replace_rel": it.get("staged_replace_rel"),
                "doc_sha256": it.get("doc_sha256"),
                "retired_sha256": it.get("retired_sha256"),
                "replace_sha256": it.get("replace_sha256"),
                "preexisting_broken_links": list(it.get("preexisting_broken_links", [])),
            }
        )
    return {
        "schema_version": 1,
        "tx_id": tx_data.get("tx_id"),
        "generation_id": tx_data.get("generation_id"),
        "mode": tx_data.get("mode"),
        "allow_dangling_incoming": bool(tx_data.get("allow_dangling_incoming", False)),
        "staging_dirs": list(tx_data.get("staging_dirs", [])),
        "items": immutable_items,
    }


def _verify_replacement_candidate_links(
    root_real: Path,
    candidate_specs: list[tuple[str, str, str]],
    batch_source_rels: set[str],
) -> list[dict[str, Any]]:
    """置換候補群の相対リンクが最終配置先基点かつ完了清掃後もすべて解決できることを検証する。"""
    staging_root = _ensure_seihon_admin_dir(root_real, "staging", must_exist=False)
    staging_root_real = staging_root.resolve()
    tx_root_real = (root_real / ".seihon" / "tx").resolve()
    broken: list[dict[str, Any]] = []

    batch_source_reals: set[Path] = set()
    for rel in batch_source_rels:
        try:
            batch_source_reals.add((root_real / rel).resolve())
        except (OSError, RuntimeError):
            pass

    for source_rel, cand_rel, cand_text_lf in candidate_specs:
        active_parent_rel = posixpath.dirname(source_rel)
        for link in extract_markdown_links(cand_text_lf):
            if not _is_relative_file_link(link.raw_dest):
                continue
            path_part, _, _ = _split_dest_suffix(link.raw_dest)
            if not path_part:
                continue
            decoded = urllib.parse.unquote(path_part)
            logical_norm, resolved_target, target_in_root = _resolve_logical_link_target(
                root_real, active_parent_rel, decoded
            )
            if logical_norm in batch_source_rels:
                continue
            if target_in_root and resolved_target is not None and resolved_target in batch_source_reals:
                continue
            ok = (
                target_in_root
                and resolved_target is not None
                and not resolved_target.is_relative_to(staging_root_real)
                and not resolved_target.is_relative_to(tx_root_real)
            )
            if not ok:
                broken.append(
                    {
                        "doc": source_rel,
                        "candidate": cand_rel,
                        "line": link.line,
                        "link": link.raw_dest,
                    }
                )
    return broken


def _collect_protected_staging_paths_for_abort(
    root_real: Path,
    tx_data: dict[str, Any],
) -> set[Path]:
    """abort / cleaning_aborted 時に、復元済み原本および既存履歴から参照されている staging ファイル・ディレクトリを収集して清掃から保護する。"""
    staging_root = _ensure_seihon_admin_dir(root_real, "staging", must_exist=False)
    if not staging_root.exists():
        return set()
    staging_real = staging_root.resolve()
    protected: set[Path] = set()

    for item in tx_data.get("items", []):
        if not isinstance(item, dict):
            continue
        for rel_key in ("source_rel", "retired_rel"):
            rel_val = item.get(rel_key)
            if not isinstance(rel_val, str) or not rel_val:
                continue
            p = root_real / validate_path_chars(rel_val)
            if not p.exists() or p.is_symlink() or not p.is_file():
                continue
            parent_rel = posixpath.dirname(rel_val)
            try:
                text_lf = _normalize_to_lf(p.read_bytes().decode("utf-8-sig"))
            except UnicodeDecodeError:
                continue
            for link in extract_markdown_links(text_lf):
                if not _is_relative_file_link(link.raw_dest):
                    continue
                path_part, _, _ = _split_dest_suffix(link.raw_dest)
                if not path_part:
                    continue
                decoded = urllib.parse.unquote(path_part)
                _, resolved, in_root = _resolve_logical_link_target(root_real, parent_rel, decoded)
                if not in_root or resolved is None:
                    continue
                if resolved.is_relative_to(staging_real):
                    protected.add(resolved)
                    cur = resolved.parent
                    while cur != staging_real and cur.is_relative_to(staging_real):
                        protected.add(cur)
                        cur = cur.parent
    return protected


def _preserve_bytes_to_conflicts(
    root_real: Path,
    tx_id: str,
    label: str,
    data: bytes,
) -> Path:
    """清掃中の外部削除競合で全コピー消失を防ぐため、検証済みバイト列を `.seihon/conflicts/<tx_id>/` へ排他保全する（B9-01対策）。"""
    conflicts_dir = _ensure_seihon_admin_dir(root_real, "conflicts", tx_id)
    conflicts_dir.mkdir(parents=True, exist_ok=True)
    safe_label = re.sub(r"[^A-Za-z0-9._-]+", "_", label).strip("_") or "copy"
    dst = conflicts_dir / f"{safe_label}.{uuid.uuid4().hex[:8]}"
    fd = os.open(str(dst), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        _write_all_bytes(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    _fsync_dir(conflicts_dir)
    return dst


def _verify_committed_retired_files(
    root_real: Path,
    tx_data: dict[str, Any],
) -> dict[str, bytes]:
    """確定清掃の各段階で全正式履歴ファイルの実在とSHA-256を検証し、検証済みバイト列辞書を返す（B9-01対策）。"""
    verified: dict[str, bytes] = {}
    for item in tx_data.get("items", []):
        if not isinstance(item, dict):
            continue
        ret_rel = str(item.get("retired_rel") or "")
        ret_sha = str(item.get("retired_sha256") or "")
        retired_p = _ensure_no_symlink_chain(root_real / validate_path_chars(ret_rel), root_real)
        if not retired_p.exists() or retired_p.is_symlink() or not retired_p.is_file():
            raise OSError(f"清掃中の最終確認で正式履歴が欠損している: {ret_rel}")
        raw = retired_p.read_bytes()
        if _sha256_bytes(raw) != ret_sha:
            raise OSError(f"清掃中の最終確認で正式履歴のSHA-256が不一致である: {ret_rel}")
        verified[ret_rel] = raw
    return verified


def _preserve_if_retired_compromised(
    root_real: Path,
    tx_data: dict[str, Any],
    bak_snaps: dict[str, bytes],
    ret_snaps: dict[str, bytes],
) -> list[str]:
    """例外経路で正式履歴の欠損・不正化を確認した場合に限り、保持スナップショットを `.seihon/conflicts/<tx_id>/` へ排他保全する（B9-01複合障害対策）。"""
    if not bak_snaps and not ret_snaps:
        return []
    try:
        _verify_committed_retired_files(root_real, tx_data)
        return []
    except Exception:
        tx_id_cur = str(tx_data.get("tx_id") or "")
        saved: list[str] = []
        for lbl, raw_b in bak_snaps.items():
            saved.append(
                to_posix_relpath(
                    _preserve_bytes_to_conflicts(root_real, tx_id_cur, f"backup-{lbl}", raw_b),
                    root_real,
                )
            )
        for rel_k, raw_r in ret_snaps.items():
            saved.append(
                to_posix_relpath(
                    _preserve_bytes_to_conflicts(root_real, tx_id_cur, f"retired-{posixpath.basename(rel_k)}", raw_r),
                    root_real,
                )
            )
        return saved


def _verify_committed_retired_or_preserve(
    root_real: Path,
    tx_data: dict[str, Any],
    bak_snaps: dict[str, bytes],
    ret_snaps: dict[str, bytes],
    stage_label: str,
) -> dict[str, bytes]:
    """全正式履歴を検証し、`SeihonPathError`（symlink差替え等）や `OSError` を含む全検証失敗時に保持スナップショットを排他保全する（B9-01対策）。"""
    try:
        return _verify_committed_retired_files(root_real, tx_data)
    except Exception as exc:
        tx_id_cur = str(tx_data.get("tx_id") or "")
        saved_paths: list[str] = []
        for lbl, raw_b in bak_snaps.items():
            saved_paths.append(
                to_posix_relpath(
                    _preserve_bytes_to_conflicts(root_real, tx_id_cur, f"backup-{lbl}", raw_b),
                    root_real,
                )
            )
        for rel_k, raw_r in ret_snaps.items():
            saved_paths.append(
                to_posix_relpath(
                    _preserve_bytes_to_conflicts(root_real, tx_id_cur, f"retired-{posixpath.basename(rel_k)}", raw_r),
                    root_real,
                )
            )
        raise OSError(
            f"{type(exc).__name__}: {exc}（{stage_label}直後に競合消失または不正化を検知したため "
            f"{', '.join(saved_paths)} へ保全し停止した）"
        ) from exc


def _read_existing_backup_snapshots(
    root_real: Path,
    tx_data: dict[str, Any],
) -> dict[str, bytes]:
    """バックアップ破棄直前の全コピー消失防御用に、存在する検証済み原本バックアップをメモリへ退避する。"""
    snaps: dict[str, bytes] = {}
    for item in tx_data.get("items", []):
        if not isinstance(item, dict):
            continue
        bak_rel = item.get("backup_rel")
        doc_sha = item.get("doc_sha256")
        if isinstance(bak_rel, str) and bak_rel and isinstance(doc_sha, str) and doc_sha:
            bak_p = _ensure_no_symlink_chain(root_real / validate_path_chars(bak_rel), root_real)
            if bak_p.exists() and not bak_p.is_symlink() and bak_p.is_file():
                raw = bak_p.read_bytes()
                if _sha256_bytes(raw) == doc_sha:
                    snaps[posixpath.basename(bak_rel)] = raw
    return snaps


def _cleanup_tx_artifacts(
    root_real: Path,
    tx_dir: Path,
    tx_data: dict[str, Any],
    *,
    protected_staging_paths: set[Path] | None = None,
) -> tuple[dict[str, bytes], dict[str, bytes]]:
    """終端清掃を安全順序（①回収inode項目別照合→②残存一時履歴清掃→③外部staging CAS清掃＆空祖先再構成→④内部資材・最後にmanifest削除）で実行し、最終確定検証用の原本・履歴スナップショットを返す。"""
    tx_root = _ensure_seihon_admin_dir(root_real, "tx")
    tx_dir_checked = _ensure_no_symlink_chain(tx_dir, root_real)
    tx_id = str(tx_data.get("tx_id") or tx_dir_checked.name)
    protected = protected_staging_paths or set()

    # Step 1: 回収済みinode（captured/）は項目別 .meta.json 期待SHAと Linux F_SETLEASE(F_RDLCK) により書込可能fd非存在を事前確認する（B3-01対策）
    captured_dir = tx_dir_checked / "captured"
    if captured_dir.exists() and not captured_dir.is_symlink() and captured_dir.is_dir():
        preserved_conflicts: list[str] = []
        for cap_f in sorted(captured_dir.iterdir(), key=lambda p: p.name):
            if cap_f.name.endswith(".meta.json") or cap_f.is_symlink() or not cap_f.is_file():
                continue
            meta_f = cap_f.with_suffix(".meta.json")
            expected_item_shas: set[str] | None = None
            cap_op: str | None = None
            cap_src_rel: str | None = None
            if meta_f.exists() and not meta_f.is_symlink() and meta_f.is_file():
                try:
                    meta_obj = load_json_strict(meta_f)
                    if isinstance(meta_obj, dict) and isinstance(meta_obj.get("expected_shas"), list):
                        expected_item_shas = {str(s) for s in meta_obj["expected_shas"] if isinstance(s, str)}
                        if isinstance(meta_obj.get("op"), str):
                            cap_op = meta_obj["op"]
                        if isinstance(meta_obj.get("source_rel"), str):
                            cap_src_rel = meta_obj["source_rel"]
                except SeihonJsonError:
                    expected_item_shas = None
            if expected_item_shas is not None:
                lease_state = _lease_verify_and_optionally_unlink(cap_f, expected_item_shas, do_unlink=False)
                if lease_state == "ok":
                    continue
            restored_staging = False
            if cap_op == "staging_cleanup" and cap_src_rel:
                try:
                    staging_root_chk = _ensure_seihon_admin_dir(root_real, "staging", must_exist=False)
                    if staging_root_chk.exists():
                        orig_cand = _ensure_no_symlink_chain(root_real / validate_path_chars(cap_src_rel), root_real)
                        if (
                            orig_cand.is_relative_to(staging_root_chk.resolve())
                            and orig_cand.parent.exists()
                            and not orig_cand.parent.is_symlink()
                        ):
                            try:
                                os.link(cap_f, orig_cand)
                                _remove_captured_pair(cap_f)
                                _fsync_dir(orig_cand.parent)
                                restored_staging = True
                            except FileExistsError:
                                st_orig = os.lstat(orig_cand)
                                st_cap = os.lstat(cap_f)
                                if st_orig.st_dev == st_cap.st_dev and st_orig.st_ino == st_cap.st_ino:
                                    _remove_captured_pair(cap_f)
                                    restored_staging = True
                except (SeihonPathError, SeihonJsonError, OSError):
                    restored_staging = False
            if not restored_staging:
                preserved = _preserve_conflict_inode(root_real, tx_id, cap_f, cap_f.name)
                preserved_conflicts.append(to_posix_relpath(preserved, root_real))
        if preserved_conflicts:
            raise OSError(
                f"清掃直前に回収済みinodeへの項目別SHA不一致または書込可能fdの保持を検知したため "
                f"{', '.join(preserved_conflicts)} へ保全し清掃を停止した"
            )

    # Step 2: マニフェスト拘束の決定論的一時履歴（hist_tmp_rel）のみを厳格検証の上で清掃する（B8-01・N7-01対策）
    tx_status_now = str(tx_data.get("status") or "")
    for item in tx_data.get("items", []):
        if not isinstance(item, dict):
            continue
        if "pending_hist_tmp" in item:
            raise SeihonJsonError("tx.json に未許可の pending_hist_tmp フィールドが含まれているため清掃を拒否した")
        idx_val = item.get("index")
        ret_rel = item.get("retired_rel")
        src_rel = item.get("source_rel")
        ret_sha = item.get("retired_sha256")
        if not isinstance(idx_val, int) or not isinstance(ret_rel, str) or not isinstance(src_rel, str):
            continue
        expected_tmp_rel = _derive_expected_hist_tmp_rel(tx_id, idx_val, ret_rel)
        if item.get("hist_tmp_rel") != expected_tmp_rel:
            raise SeihonJsonError(
                f"tx.json の一時履歴パス hist_tmp_rel が規約と一致しないため拒否した: {item.get('hist_tmp_rel')!r}"
            )
        tmp_p = _ensure_no_symlink_chain(root_real / validate_path_chars(expected_tmp_rel), root_real)
        retired_p = _ensure_no_symlink_chain(root_real / validate_path_chars(ret_rel), root_real)
        source_p = _ensure_no_symlink_chain(root_real / validate_path_chars(src_rel), root_real)
        if (
            tmp_p == retired_p
            or tmp_p == source_p
            or tmp_p.parent != retired_p.parent
            or not tmp_p.name.endswith(".seihon-tmp")
        ):
            raise SeihonPathError(f"一時履歴パスが正式履歴または原本と衝突しているため拒否した: {expected_tmp_rel}")
        if tmp_p.exists() and not tmp_p.is_symlink() and tmp_p.is_file():
            if isinstance(ret_sha, str) and ret_sha and _sha256_bytes(tmp_p.read_bytes()) == ret_sha:
                # 確定清掃時は正式履歴本体が別パスとして健全に実在することを必須確認してから一時ファイルのみ削除する
                if tx_status_now == "cleaning_committed":
                    if (
                        not retired_p.exists()
                        or retired_p.is_symlink()
                        or not retired_p.is_file()
                        or _sha256_bytes(retired_p.read_bytes()) != ret_sha
                    ):
                        raise OSError(f"確定済み正式履歴が欠損しているため一時履歴清掃を中止した: {ret_rel}")
                os.unlink(tmp_p)
                _fsync_dir(tmp_p.parent)

    # Step 3: 外部 staging の清掃（manifest.json 削除より前に実行し、候補は CAS 回収＋F_SETLEASE原子検証後に削除＋祖先ディレクトリを毎回再構成する）
    if tx_data.get("mode") == "replace":
        staging_root = _ensure_seihon_admin_dir(root_real, "staging", must_exist=False)
        if staging_root.exists():
            staging_real = staging_root.resolve()
            candidate_dirs_to_prune: set[Path] = set()
            for item in tx_data.get("items", []):
                if not isinstance(item, dict):
                    continue
                rel_src = item.get("replace_source_rel")
                expected_sha = item.get("replace_sha256")
                if not isinstance(rel_src, str) or not isinstance(expected_sha, str) or not expected_sha:
                    continue
                raw_src = validate_path_chars(rel_src)
                parts = Path(raw_src).parts
                if len(parts) < 4 or parts[0] != ".seihon" or parts[1] != "staging" or not _TX_ID_RE.match(parts[2]):
                    continue
                cand_path = _ensure_no_symlink_chain(root_real / raw_src, root_real)
                if not cand_path.is_relative_to(staging_real):
                    continue
                # M5-01: 候補ファイルが前回削除済みでも、検証済み候補パスから空ディレクトリ清掃対象を毎回再構成する
                cur = cand_path.parent
                while cur != staging_real and cur.is_relative_to(staging_real):
                    candidate_dirs_to_prune.add(cur)
                    cur = cur.parent

                if cand_path.resolve() in protected:
                    continue
                if not cand_path.exists() or cand_path.is_symlink() or not cand_path.is_file():
                    continue
                if _sha256_bytes(cand_path.read_bytes()) != expected_sha:
                    continue
                # B7-01: 直接 unlink せず tx 管理下へメタデータ付きで原子的回収し、F_SETLEASE(F_RDLCK)＋SHA照合の連続原子削除で書込可能fdや直前編集の消失を防ぐ
                captured_dir.mkdir(parents=True, exist_ok=True)
                cand_cap = captured_dir / f"cand-{cand_path.name}.{uuid.uuid4().hex[:8]}.cap"
                _write_captured_meta(
                    cand_cap,
                    idx=int(item.get("index", 0)),
                    source_rel=rel_src,
                    expected_shas={expected_sha},
                    op="staging_cleanup",
                    root_real=root_real,
                )
                os.replace(cand_path, cand_cap)
                del_state = _lease_verify_and_optionally_unlink(cand_cap, {expected_sha}, do_unlink=True)
                if del_state != "deleted":
                    try:
                        os.link(cand_cap, cand_path)
                        _remove_captured_pair(cand_cap)
                        _fsync_dir(cand_path.parent)
                    except FileExistsError:
                        st_orig = os.lstat(cand_path)
                        st_cap = os.lstat(cand_cap)
                        if st_orig.st_dev == st_cap.st_dev and st_orig.st_ino == st_cap.st_ino:
                            _remove_captured_pair(cand_cap)
                        else:
                            preserved_cand = _preserve_conflict_inode(root_real, tx_id, cand_cap, f"cand-{cand_path.name}")
                            raise OSError(
                                f"staging 候補の清掃中に別編集者の新編集と二重競合したため "
                                f"{to_posix_relpath(preserved_cand, root_real)} へ保全し清掃を停止した"
                            )
                    continue
                cand_meta = cand_cap.with_suffix(".meta.json")
                if cand_meta.exists() and not cand_meta.is_symlink():
                    os.unlink(cand_meta)
                _fsync_dir(cand_path.parent)

            for d in sorted(candidate_dirs_to_prune, key=lambda p: len(p.parts), reverse=True):
                if d.resolve() in protected:
                    continue
                if d.exists() and not d.is_symlink() and d.is_dir() and not any(d.iterdir()):
                    os.rmdir(d)

    # Step 3.5〜Step 4: 回収実体→バックアップ→staged_replace→staged_retired→manifest の順で各段の前後すべてに正式履歴の生存照合を挟み、外部同時削除による全コピー消失を構造的に遮断する（B9-01・B8-01・B3-01・B2-01対策）
    verified_ret_snaps: dict[str, bytes] = {}
    verified_bak_snaps: dict[str, bytes] = {}
    if tx_status_now == "cleaning_committed":
        verified_ret_snaps = _verify_committed_retired_files(root_real, tx_data)
        verified_bak_snaps = _read_existing_backup_snapshots(root_real, tx_data)

    if tx_dir_checked.is_relative_to(tx_root.resolve()):
        preserved_in_step4 = False
        try:
            # Step 4a: captured/ の各 .cap を F_SETLEASE(F_RDLCK)＋SHA原子照合で個別削除してからディレクトリ除去
            if captured_dir.exists() and not captured_dir.is_symlink() and captured_dir.is_dir():
                late_conflicts: list[str] = []
                for cap_f in sorted(captured_dir.iterdir(), key=lambda p: p.name):
                    if cap_f.name.endswith(".meta.json") or cap_f.is_symlink() or not cap_f.is_file():
                        continue
                    meta_f = cap_f.with_suffix(".meta.json")
                    expected_item_shas = None
                    if meta_f.exists() and not meta_f.is_symlink() and meta_f.is_file():
                        try:
                            meta_obj = load_json_strict(meta_f)
                            if isinstance(meta_obj, dict) and isinstance(meta_obj.get("expected_shas"), list):
                                expected_item_shas = {str(s) for s in meta_obj["expected_shas"] if isinstance(s, str)}
                        except SeihonJsonError:
                            expected_item_shas = None
                    if expected_item_shas is not None:
                        res_del = _lease_verify_and_optionally_unlink(cap_f, expected_item_shas, do_unlink=True)
                        if res_del == "deleted":
                            if meta_f.exists() and not meta_f.is_symlink():
                                os.unlink(meta_f)
                            continue
                    preserved = _preserve_conflict_inode(root_real, tx_id, cap_f, cap_f.name)
                    late_conflicts.append(to_posix_relpath(preserved, root_real))
                if late_conflicts:
                    raise OSError(
                        f"回収実体の破棄直前に並行書込・書込可能fd・またはlease非対応を検知したため "
                        f"{', '.join(late_conflicts)} へ保全し清掃を停止した"
                    )
                cap_real = _ensure_no_symlink_chain(captured_dir, root_real)
                if cap_real.is_relative_to(tx_dir_checked):
                    shutil.rmtree(cap_real)

            # Step 4b: captured/ 削除直後・backups/ 削除直前に正式履歴の生存を再照合（削除中の競合なら backups/ と staged_retired/ を無傷で停止）
            if tx_status_now == "cleaning_committed":
                verified_ret_snaps = _verify_committed_retired_files(root_real, tx_data)

            # Step 4c: backups/ を削除し、直後に正式履歴の生存を再照合（symlink差替え含む全例外時に conflicts/ へ保全して停止）
            backups_sub = tx_dir_checked / "backups"
            if backups_sub.exists() and not backups_sub.is_symlink() and backups_sub.is_dir():
                bak_real = _ensure_no_symlink_chain(backups_sub, root_real)
                if bak_real.is_relative_to(tx_dir_checked):
                    shutil.rmtree(bak_real)
            if tx_status_now == "cleaning_committed":
                try:
                    verified_ret_snaps = _verify_committed_retired_or_preserve(
                        root_real, tx_data, verified_bak_snaps, verified_ret_snaps, "backups削除"
                    )
                except BaseException:
                    preserved_in_step4 = True
                    raise

            # Step 4d: staged_replace/ 削除後に正式履歴を再照合し、最後の staged_retired/ を削除
            for sub_name in ("staged_replace", "staged_retired"):
                sub = tx_dir_checked / sub_name
                if sub.exists() and not sub.is_symlink() and sub.is_dir():
                    sub_real = _ensure_no_symlink_chain(sub, root_real)
                    if sub_real.is_relative_to(tx_dir_checked):
                        shutil.rmtree(sub_real)
                if tx_status_now == "cleaning_committed":
                    try:
                        verified_ret_snaps = _verify_committed_retired_or_preserve(
                            root_real, tx_data, verified_bak_snaps, verified_ret_snaps, f"{sub_name}削除"
                        )
                    except BaseException:
                        preserved_in_step4 = True
                        raise

            # Step 4e: 最後に manifest.json を削除し、直後にも正式履歴生存を照合（symlink差替え含む全例外時に全コピー保全・B9-01対策）
            manifest_path = tx_dir_checked / "manifest.json"
            if manifest_path.exists() and not manifest_path.is_symlink() and manifest_path.is_file():
                os.unlink(manifest_path)
            if tx_status_now == "cleaning_committed":
                try:
                    verified_ret_snaps = _verify_committed_retired_or_preserve(
                        root_real, tx_data, verified_bak_snaps, verified_ret_snaps, "manifest.json削除"
                    )
                except BaseException:
                    preserved_in_step4 = True
                    raise
        except BaseException:
            # B9-01複合障害: 清掃操作自体が例外送出した際に正式履歴も欠損・不正化していた場合は例外伝播前に必ずスナップショットを保全する
            if tx_status_now == "cleaning_committed" and not preserved_in_step4:
                _preserve_if_retired_compromised(root_real, tx_data, verified_bak_snaps, verified_ret_snaps)
            raise

    return verified_bak_snaps, verified_ret_snaps


def _derive_expected_staging_dir(replace_source_rel: str) -> str:
    """候補パス `.seihon/staging/<tx_id>/...` から清掃対象の staging ディレクトリを導出する。"""
    raw = validate_path_chars(replace_source_rel)
    parts = Path(raw).parts
    if len(parts) < 4 or parts[0] != ".seihon" or parts[1] != "staging" or not _TX_ID_RE.match(parts[2]):
        raise SeihonPathError(f"tx.json の replace_source_rel が staging 隔離規約に反している: {replace_source_rel!r}")
    return f".seihon/staging/{parts[2]}"


def _validate_tx_item_paths_and_integrity(
    root_real: Path,
    tx_dir: Path,
    tx_data: dict[str, Any],
    *,
    for_abort: bool = False,
) -> list[dict[str, Any]]:
    """復旧（--resume / --abort）およびコミット開始前に全項目の完全性・境界・実体一致を一括検証する。"""
    _ensure_seihon_admin_dir(root_real, "tx", must_exist=True)
    # 単独退避でも管理領域 .seihon/staging の symlink 改ざんを確定前に検出する
    _ensure_seihon_admin_dir(root_real, "staging", must_exist=False)

    tx_id = tx_data.get("tx_id")
    if not isinstance(tx_id, str) or not _TX_ID_RE.match(tx_id):
        raise SeihonJsonError(f"tx.json の tx_id が不正である: {tx_id!r}")
    gen_id = tx_data.get("generation_id")
    if not isinstance(gen_id, str) or not _GEN_ID_RE.match(gen_id):
        raise SeihonJsonError(f"tx.json の generation_id が欠落または不正である: {gen_id!r}")
    mode = tx_data.get("mode")
    if mode not in ("retire", "replace"):
        raise SeihonJsonError(f"不正なトランザクションモードである: {mode!r}")
    raw_staging_dirs = tx_data.get("staging_dirs")
    if not isinstance(raw_staging_dirs, list) or not all(isinstance(s, str) for s in raw_staging_dirs):
        raise SeihonJsonError("tx.json の staging_dirs が文字列配列ではない")
    if not isinstance(tx_data.get("dangling_incoming_links"), list):
        raise SeihonJsonError("tx.json の dangling_incoming_links が配列ではない")
    items = tx_data.get("items")
    if not isinstance(items, list) or not items:
        raise SeihonJsonError("tx.json の items が空または配列ではない")

    tx_dir_real = _ensure_no_symlink_chain(tx_dir, root_real)
    manifest_file = _ensure_no_symlink_chain(tx_dir_real / "manifest.json", root_real)
    if not manifest_file.exists() or manifest_file.is_symlink() or not manifest_file.is_file():
        raise SeihonJsonError("トランザクションの不変マニフェスト manifest.json が欠損している")
    manifest_data = load_json_strict(manifest_file)
    if manifest_data != _build_tx_manifest(tx_data):
        raise SeihonJsonError("tx.json の不変項目が準備時マニフェスト manifest.json と一致しない（改ざん疑い）")

    backups_root = _ensure_no_symlink_chain(tx_dir_real / "backups", root_real)
    staged_ret_root = _ensure_no_symlink_chain(tx_dir_real / "staged_retired", root_real)
    staged_rep_root = tx_dir_real / "staged_replace"
    if not backups_root.is_dir() or not staged_ret_root.is_dir():
        raise SeihonPathError("トランザクションの backups または staged_retired ディレクトリが存在しない")

    if mode == "replace":
        staged_rep_root = _ensure_no_symlink_chain(staged_rep_root, root_real)
        if not staged_rep_root.is_dir():
            raise SeihonPathError("置換モードの staged_replace ディレクトリが存在しない")
    else:
        if staged_rep_root.exists() or staged_rep_root.is_symlink():
            raise SeihonJsonError("単独退避モードに staged_replace が存在するためモード改ざん疑いで拒否した")

    # ディスク上の backups / staged_retired / staged_replace 実体集合と items 記録の1対1完全一致を検証する
    actual_backup_names = {p.name for p in backups_root.iterdir() if p.is_file() and not p.is_symlink()}
    actual_ret_names = {p.name for p in staged_ret_root.iterdir() if p.is_file() and not p.is_symlink()}
    if len(actual_backup_names) != len(list(backups_root.iterdir())) or len(actual_ret_names) != len(list(staged_ret_root.iterdir())):
        raise SeihonPathError("backups または staged_retired に通常ファイル以外の要素が混入している")
    actual_rep_names: set[str] = set()
    if mode == "replace":
        actual_rep_names = {p.name for p in staged_rep_root.iterdir() if p.is_file() and not p.is_symlink()}
        if len(actual_rep_names) != len(list(staged_rep_root.iterdir())):
            raise SeihonPathError("staged_replace に通常ファイル以外の要素が混入している")

    validated: list[dict[str, Any]] = []
    seen_sources: set[Path] = set()
    seen_retired: set[Path] = set()
    recorded_backup_names: set[str] = set()
    recorded_ret_names: set[str] = set()
    recorded_rep_names: set[str] = set()
    derived_staging_dirs: set[str] = set()

    for expected_idx, item in enumerate(items):
        if not isinstance(item, dict):
            raise SeihonJsonError("tx.json の items 要素がオブジェクトではない")
        if item.get("index") != expected_idx:
            raise SeihonJsonError(f"tx.json の items index が連続していない: expected={expected_idx}, got={item.get('index')!r}")
        if not isinstance(item.get("retired_committed"), bool) or not isinstance(item.get("active_updated"), bool):
            raise SeihonJsonError("tx.json の状態フラグ（retired_committed / active_updated）が真偽値ではない")
        if not isinstance(item.get("rewritten_links"), list) or not isinstance(item.get("preexisting_broken_links"), list):
            raise SeihonJsonError("tx.json のリンク記録配列が不正である")
        if "pending_hist_tmp" in item:
            raise SeihonJsonError("tx.json に未許可の pending_hist_tmp フィールドが混入しているため拒否した")

        source_rel = validate_path_chars(str(item.get("source_rel") or ""))
        retired_rel = validate_path_chars(str(item.get("retired_rel") or ""))
        expected_hist_tmp_rel = _derive_expected_hist_tmp_rel(tx_id, expected_idx, retired_rel)
        if item.get("hist_tmp_rel") != expected_hist_tmp_rel:
            raise SeihonJsonError(
                f"tx.json の hist_tmp_rel が規約値と一致しないため拒否した: {item.get('hist_tmp_rel')!r}"
            )
        backup_rel = validate_path_chars(str(item.get("backup_rel") or ""))
        staged_retired_rel = validate_path_chars(str(item.get("staged_retired_rel") or ""))
        doc_sha256 = str(item.get("doc_sha256") or "")
        retired_sha256 = str(item.get("retired_sha256") or "")
        replace_sha256 = item.get("replace_sha256")
        replace_source_rel = item.get("replace_source_rel")
        staged_replace_rel = item.get("staged_replace_rel")

        if not doc_sha256 or not retired_sha256:
            raise SeihonJsonError("tx.json に必須ハッシュ（doc_sha256 / retired_sha256）が欠落している")

        # モード固有フィールドの必須・禁止制約（mode改ざん防止）
        if mode == "retire":
            if replace_source_rel is not None or staged_replace_rel is not None or replace_sha256 is not None:
                raise SeihonJsonError("単独退避モードに置換専用フィールドが混入しているため拒否した")
        else:
            if not isinstance(replace_source_rel, str) or not isinstance(staged_replace_rel, str) or not isinstance(replace_sha256, str) or not replace_sha256:
                raise SeihonJsonError("置換モードの必須フィールドが欠落している")
            derived_staging_dirs.add(_derive_expected_staging_dir(replace_source_rel))

        # 退避元・退避先の境界および親子関係（同階層 old/ 配下かつ同名由来）を検証する
        source_path = _ensure_no_symlink_chain(root_real / source_rel, root_real)
        retired_path = _ensure_no_symlink_chain(root_real / retired_rel, root_real)
        if source_path in seen_sources or retired_path in seen_retired:
            raise SeihonJsonError("tx.json 内に重複する対象パスまたは退避パスが存在する")
        seen_sources.add(source_path)
        seen_retired.add(retired_path)

        src_parts = to_posix_relpath(source_path, root_real).split("/")
        if any(is_excluded_dir_name(part) for part in src_parts[:-1]):
            raise SeihonPathError(f"除外ディレクトリ配下のパスは復旧対象にできない: {source_rel}")
        expected_old_dir = source_path.parent / "old"
        if retired_path.parent != expected_old_dir:
            raise SeihonPathError(
                f"tx.json の退避先が退避元の同階層 old/ と一致しない: {source_rel} -> {retired_rel}"
            )
        stem = source_path.stem
        suffix = source_path.suffix
        if not re.match(
            rf"^\d{{4}}-\d{{2}}-\d{{2}}-{re.escape(stem)}(?:-\d{{2,}})?{re.escape(suffix)}$",
            retired_path.name,
        ):
            raise SeihonPathError(
                f"tx.json の退避ファイル名が退避元ファイル名と整合しない: {source_rel} -> {retired_rel}"
            )

        # index と退避元文書名から期待ファイル名を再構築し、項目間のファイル取り違え・入替を構造的に遮断する
        expected_safe_base = f"{expected_idx:03d}-{source_path.name}"

        # バックアップの配置・ファイル名・SHA-256 を検証する
        backup_path = _ensure_no_symlink_chain(root_real / backup_rel, root_real)
        if (
            backup_path.parent != backups_root
            or backup_path.name != expected_safe_base
            or not backup_path.is_file()
        ):
            raise SeihonPathError(f"原本バックアップが欠損または対応名不一致である: {backup_rel}")
        recorded_backup_names.add(backup_path.name)
        backup_bytes = backup_path.read_bytes()
        if _sha256_bytes(backup_bytes) != doc_sha256:
            raise SeihonJsonError(f"原本バックアップのSHA-256が一致しない: {backup_rel}")

        # ステージ済み退避物の配置・ファイル名・UTF-8・SHA-256・退避ヘッダ内対応を無条件検証する
        staged_retired_path = _ensure_no_symlink_chain(root_real / staged_retired_rel, root_real)
        if (
            staged_retired_path.parent != staged_ret_root
            or staged_retired_path.name != expected_safe_base
            or not staged_retired_path.is_file()
        ):
            raise SeihonPathError(f"ステージ済み退避物が欠損または対応名不一致である: {staged_retired_rel}")
        recorded_ret_names.add(staged_retired_path.name)
        staged_retired_bytes = staged_retired_path.read_bytes()
        if _sha256_bytes(staged_retired_bytes) != retired_sha256:
            raise SeihonJsonError(f"ステージ済み退避物のSHA-256が一致しない: {staged_retired_rel}")
        try:
            staged_ret_text = _normalize_to_lf(staged_retired_bytes.decode("utf-8-sig"))
        except UnicodeDecodeError as e:
            raise SeihonJsonError(f"ステージ済み退避物がUTF-8ではない: {staged_retired_rel}: {e}") from e
        ret_meta = _parse_retire_header_metadata(staged_ret_text)
        if (
            ret_meta is None
            or ret_meta.get("source_path") != source_rel
            or ret_meta.get("doc_sha256") != doc_sha256
            or ret_meta.get("generation_id") != gen_id
        ):
            raise SeihonJsonError(
                f"tx.json とステージ済み退避ヘッダの対応関係が矛盾している（改ざん疑い）: {source_rel}"
            )

        # 置換モード時はステージ済み候補の配置・ファイル名・UTF-8・SHA-256 を検証する
        staged_replace_bytes: bytes | None = None
        if mode == "replace":
            staged_replace_path = _ensure_no_symlink_chain(root_real / str(staged_replace_rel), root_real)
            if (
                staged_replace_path.parent != staged_rep_root
                or staged_replace_path.name != expected_safe_base
                or not staged_replace_path.is_file()
            ):
                raise SeihonPathError(f"ステージ済み置換候補が欠損または対応名不一致である: {staged_replace_rel}")
            recorded_rep_names.add(staged_replace_path.name)
            staged_replace_bytes = staged_replace_path.read_bytes()
            if _sha256_bytes(staged_replace_bytes) != str(replace_sha256):
                raise SeihonJsonError(f"ステージ済み置換候補のSHA-256が一致しない: {staged_replace_rel}")
            try:
                staged_replace_bytes.decode("utf-8")
            except UnicodeDecodeError as e:
                raise SeihonJsonError(f"ステージ済み置換候補がUTF-8ではない: {staged_replace_rel}: {e}") from e

        # 確定済みと記録された履歴ファイルが実在しSHA一致することを検証する（--resume 必須）
        if not for_abort and item.get("retired_committed"):
            if not retired_path.exists() or retired_path.is_symlink() or not retired_path.is_file():
                raise SeihonPathError(f"確定済み履歴ファイルが欠損しているため再開できない: {retired_rel}")
            if _sha256_bytes(retired_path.read_bytes()) != retired_sha256:
                raise SeihonJsonError(f"確定済み履歴ファイルの内容が期待SHAと一致しない: {retired_rel}")

        # 現行パスの実状態が期待（元原本・適用済み候補・削除済みのいずれか）と一致するか検証する
        if source_path.exists():
            if source_path.is_symlink() or not source_path.is_file():
                raise SeihonPathError(f"現行対象パスが通常ファイルではない: {source_rel}")
            cur_sha = _sha256_bytes(source_path.read_bytes())
            if for_abort:
                allowed_shas = {doc_sha256}
                if mode == "replace" and replace_sha256:
                    allowed_shas.add(str(replace_sha256))
                if cur_sha not in allowed_shas:
                    raise SeihonPathError(
                        f"現行ファイルが原本・適用済み候補のどちらとも一致しないため上書き復元を拒否した: {source_rel}"
                    )
            else:
                if item.get("active_updated"):
                    if mode == "retire":
                        raise SeihonPathError(
                            f"削除済みのはずの現行パスに別ファイルが存在するため再開を拒否した: {source_rel}"
                        )
                    if cur_sha != str(replace_sha256):
                        raise SeihonPathError(
                            f"適用済み現行ファイルが中断中に変更されたため再開を拒否した: {source_rel}"
                        )
                else:
                    # 原子交換直後かつ tx.json 更新前の中断は、履歴確定済みかつ現行が新候補SHA完全一致なら冪等再開を許す
                    already_swapped = (
                        mode == "replace"
                        and bool(replace_sha256)
                        and item.get("retired_committed") is True
                        and cur_sha == str(replace_sha256)
                    )
                    if cur_sha != doc_sha256 and not already_swapped:
                        raise SeihonPathError(
                            f"現行ファイルが中断中に変更されたか無関係な文書のため再開を拒否した: {source_rel}"
                        )
        else:
            if not for_abort:
                if mode == "replace" or not item.get("active_updated"):
                    # 連続I/O障害で回収後に元パスへ戻せなかった場合、tx_dir/captured に期待SHA一致の元inodeがあれば排他復元して再開可能にする
                    restored_from_cap = False
                    cap_dir = tx_dir_real / "captured"
                    if not item.get("active_updated") and cap_dir.exists() and not cap_dir.is_symlink() and cap_dir.is_dir():
                        for meta_p in sorted(cap_dir.glob("*.meta.json"), key=lambda p: p.name):
                            if meta_p.is_symlink() or not meta_p.is_file():
                                continue
                            try:
                                meta_obj = load_json_strict(meta_p)
                            except SeihonJsonError:
                                continue
                            if (
                                isinstance(meta_obj, dict)
                                and meta_obj.get("op") != "staging_cleanup"
                                and meta_obj.get("index") == expected_idx
                                and meta_obj.get("source_rel") == source_rel
                            ):
                                cap_p = meta_p.with_name(meta_p.name[: -len(".meta.json")] + ".cap")
                                if (
                                    cap_p.exists()
                                    and not cap_p.is_symlink()
                                    and cap_p.is_file()
                                    and _sha256_bytes(cap_p.read_bytes()) == doc_sha256
                                ):
                                    os.link(cap_p, source_path)
                                    _remove_captured_pair(cap_p)
                                    _fsync_dir(source_path.parent)
                                    restored_from_cap = True
                                    break
                    if not restored_from_cap:
                        raise SeihonPathError(f"期待される現行ファイルが存在しないため再開できない: {source_rel}")

        validated.append(
            {
                "item": item,
                "source_path": source_path,
                "retired_path": retired_path,
                "backup_bytes": backup_bytes,
                "staged_retired_bytes": staged_retired_bytes,
                "staged_replace_bytes": staged_replace_bytes,
                "doc_sha256": doc_sha256,
            }
        )

    # 記録項目集合とディスク上のバックアップ・ステージ物集合、および清掃対象 staging_dirs の完全一致を要求する
    if recorded_backup_names != actual_backup_names or recorded_ret_names != actual_ret_names:
        raise SeihonJsonError("tx.json の items 集合が backups / staged_retired 実体集合と一致しない（項目欠落・改ざん疑い）")
    if mode == "replace" and recorded_rep_names != actual_rep_names:
        raise SeihonJsonError("tx.json の items 集合が staged_replace 実体集合と一致しない")
    if sorted(raw_staging_dirs) != sorted(derived_staging_dirs):
        raise SeihonJsonError(
            f"tx.json の staging_dirs が候補から導出される清掃対象と一致しない: "
            f"recorded={sorted(raw_staging_dirs)}, expected={sorted(derived_staging_dirs)}"
        )

    return validated


def _verify_retired_links_against_cleanup(
    root_real: Path,
    tx_data: dict[str, Any],
    validated_entries: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """再開・清掃再開時に単独退避・置換の双方で履歴リンク先の実在および完了清掃後の残存整合を再検証する（M3-01・M7-01対策）。"""
    staging_root = _ensure_seihon_admin_dir(root_real, "staging", must_exist=False)
    staging_real = staging_root.resolve()
    tx_root_real = (root_real / ".seihon" / "tx").resolve()
    items_iter = (
        [e["item"] for e in validated_entries]
        if validated_entries is not None
        else [it for it in tx_data.get("items", []) if isinstance(it, dict)]
    )
    planned_deleted_files: set[Path] = set()
    all_staging_candidates: set[Path] = set()
    if tx_data.get("mode") == "replace" and staging_root.exists():
        for item in items_iter:
            rel_src = item.get("replace_source_rel")
            expected_sha = item.get("replace_sha256")
            if isinstance(rel_src, str) and isinstance(expected_sha, str) and expected_sha:
                raw_src = validate_path_chars(rel_src)
                parts = Path(raw_src).parts
                if len(parts) < 4 or parts[0] != ".seihon" or parts[1] != "staging" or not _TX_ID_RE.match(parts[2]):
                    continue
                cand_p = _ensure_no_symlink_chain(root_real / raw_src, root_real)
                if not cand_p.is_relative_to(staging_real):
                    continue
                all_staging_candidates.add(cand_p)
                if (
                    cand_p.exists()
                    and not cand_p.is_symlink()
                    and cand_p.is_file()
                    and _sha256_bytes(cand_p.read_bytes()) == expected_sha
                ):
                    planned_deleted_files.add(cand_p.resolve())
    planned_deleted_dirs = _compute_planned_deleted_staging_dirs(
        root_real, planned_deleted_files, candidate_paths=all_staging_candidates
    )
    deleted_after = planned_deleted_files | planned_deleted_dirs
    batch_retired_reals = {(root_real / str(it["retired_rel"])).resolve() for it in items_iter}
    if tx_data.get("mode") == "retire":
        for it in items_iter:
            deleted_after.add((root_real / str(it["source_rel"])).resolve())

    broken: list[dict[str, Any]] = []
    if validated_entries is not None:
        source_pairs = [(e["item"], e["staged_retired_bytes"]) for e in validated_entries]
    else:
        source_pairs = []
        for item in items_iter:
            retired_p = _ensure_no_symlink_chain(root_real / validate_path_chars(str(item["retired_rel"])), root_real)
            if retired_p.exists() and not retired_p.is_symlink() and retired_p.is_file():
                source_pairs.append((item, retired_p.read_bytes()))

    for item, ret_bytes in source_pairs:
        retired_rel = str(item["retired_rel"])
        retired_parent_rel = posixpath.dirname(retired_rel)
        preexisting_afters = {
            str(x.get("after", ""))
            for x in item.get("preexisting_broken_links", [])
            if isinstance(x, dict)
        }
        ret_lf = _normalize_to_lf(ret_bytes.decode("utf-8-sig"))
        for link in extract_markdown_links(ret_lf):
            if not _is_relative_file_link(link.raw_dest):
                continue
            if link.raw_dest in preexisting_afters:
                continue
            path_part, _, _ = _split_dest_suffix(link.raw_dest)
            if not path_part:
                continue
            decoded = urllib.parse.unquote(path_part)
            _, resolved_target, target_in_root = _resolve_logical_link_target(
                root_real, retired_parent_rel, decoded
            )
            if resolved_target is None:
                broken.append(
                    {"doc": str(item["source_rel"]), "retired": retired_rel, "line": link.line, "link": link.raw_dest}
                )
                continue
            if resolved_target in batch_retired_reals:
                continue
            if (
                not target_in_root
                or resolved_target in deleted_after
                or resolved_target.is_relative_to(tx_root_real)
            ):
                broken.append(
                    {
                        "doc": str(item["source_rel"]),
                        "retired": retired_rel,
                        "line": link.line,
                        "link": link.raw_dest,
                    }
                )
    return broken


def _verify_cleaning_state_evidence(
    root_real: Path,
    tx_dir: Path,
    tx_data: dict[str, Any],
    *,
    expect_status: str,
) -> None:
    """`cleaning_committed` / `cleaning_aborted` 再開前に、不変マニフェスト（外部清掃残存時は必須）および実体SHAを検証する。"""
    if tx_data.get("status") != expect_status:
        raise SeihonJsonError(f"予期しない清掃待ち状態である: {tx_data.get('status')!r}")
    tx_dir_real = _ensure_no_symlink_chain(tx_dir, root_real)
    manifest_file = tx_dir_real / "manifest.json"
    mode = tx_data.get("mode")
    items = tx_data.get("items")
    if not isinstance(items, list) or not items:
        raise SeihonJsonError("清掃待ち tx.json の items が空または不正である")

    # 外部 staging 候補・空ディレクトリ・未清掃内部資材・残存一時履歴がある場合は manifest.json の実在と一致を必須とする（B2-01対策）
    has_pending_cleanup = any(
        (tx_dir_real / sub_name).exists() or (tx_dir_real / sub_name).is_symlink()
        for sub_name in ("captured", "backups", "staged_retired", "staged_replace")
    )
    if not has_pending_cleanup:
        tx_id_ev = str(tx_data.get("tx_id") or tx_dir_real.name)
        for item in items:
            if not isinstance(item, dict):
                continue
            if "pending_hist_tmp" in item:
                raise SeihonJsonError("清掃待ち tx.json に未許可の pending_hist_tmp フィールドが混入しているため拒否した")
            idx_ev = item.get("index")
            ret_rel_ev = item.get("retired_rel")
            if isinstance(idx_ev, int) and isinstance(ret_rel_ev, str) and ret_rel_ev:
                expected_tmp_ev = _derive_expected_hist_tmp_rel(tx_id_ev, idx_ev, ret_rel_ev)
                if item.get("hist_tmp_rel") != expected_tmp_ev:
                    raise SeihonJsonError(
                        f"清掃待ち tx.json の hist_tmp_rel が規約値と一致しないため拒否した: {item.get('hist_tmp_rel')!r}"
                    )
                tmp_p = _ensure_no_symlink_chain(root_real / validate_path_chars(expected_tmp_ev), root_real)
                if tmp_p.exists() or tmp_p.is_symlink():
                    has_pending_cleanup = True
                    break
    if not has_pending_cleanup and mode == "replace":
        staging_root = _ensure_seihon_admin_dir(root_real, "staging", must_exist=False)
        if staging_root.exists():
            staging_real = staging_root.resolve()
            for item in items:
                if not isinstance(item, dict):
                    continue
                rel_src = item.get("replace_source_rel")
                expected_sha = item.get("replace_sha256")
                if not isinstance(rel_src, str) or not rel_src:
                    continue
                raw_src = validate_path_chars(rel_src)
                parts = Path(raw_src).parts
                if len(parts) < 4 or parts[0] != ".seihon" or parts[1] != "staging" or not _TX_ID_RE.match(parts[2]):
                    continue
                cand_p = _ensure_no_symlink_chain(root_real / raw_src, root_real)
                if not cand_p.is_relative_to(staging_real):
                    continue
                if cand_p.exists() and not cand_p.is_symlink() and cand_p.is_file():
                    if isinstance(expected_sha, str) and expected_sha and _sha256_bytes(cand_p.read_bytes()) == expected_sha:
                        has_pending_cleanup = True
                        break
                cur = cand_p.parent
                while cur != staging_real and cur.is_relative_to(staging_real):
                    if cur.exists() and not cur.is_symlink() and cur.is_dir() and not any(cur.iterdir()):
                        has_pending_cleanup = True
                        break
                    cur = cur.parent
                if has_pending_cleanup:
                    break

    if manifest_file.exists() or manifest_file.is_symlink():
        _ensure_no_symlink_chain(manifest_file, root_real)
        if manifest_file.is_symlink() or not manifest_file.is_file():
            raise SeihonPathError("manifest.json が通常ファイルではない")
        if load_json_strict(manifest_file) != _build_tx_manifest(tx_data):
            raise SeihonJsonError("清掃待ち tx.json が manifest.json と一致しない（改ざん疑い）")
    elif has_pending_cleanup:
        raise SeihonJsonError("未清掃の外部 staging または内部資材が残存しているにもかかわらず manifest.json が欠損しているため拒否した")
    for item in items:
        if not isinstance(item, dict):
            raise SeihonJsonError("清掃待ち tx.json の items 要素が不正である")
        source_path = _ensure_no_symlink_chain(root_real / validate_path_chars(str(item["source_rel"])), root_real)
        retired_path = _ensure_no_symlink_chain(root_real / validate_path_chars(str(item["retired_rel"])), root_real)
        if expect_status == "cleaning_committed":
            if item.get("retired_committed") is not True or item.get("active_updated") is not True:
                raise SeihonJsonError("cleaning_committed に未完了項目が含まれている")
            if not retired_path.exists() or retired_path.is_symlink() or not retired_path.is_file():
                raise SeihonPathError(f"清掃再開検証で確定済み履歴が欠損している: {item['retired_rel']}")
            if _sha256_bytes(retired_path.read_bytes()) != str(item["retired_sha256"]):
                raise SeihonJsonError(f"清掃再開検証で確定済み履歴のSHAが不一致である: {item['retired_rel']}")
            if mode == "replace":
                if not source_path.exists() or source_path.is_symlink() or not source_path.is_file():
                    raise SeihonPathError(f"清掃再開検証で置換後現行文書が欠損している: {item['source_rel']}")
                if _sha256_bytes(source_path.read_bytes()) != str(item["replace_sha256"]):
                    raise SeihonJsonError(f"清掃再開検証で置換後現行文書のSHAが不一致である: {item['source_rel']}")
            else:
                if source_path.exists() or source_path.is_symlink():
                    raise SeihonPathError(f"清掃再開検証で退避済み現行パスにファイルが残存している: {item['source_rel']}")
        else:
            if not source_path.exists() or source_path.is_symlink() or not source_path.is_file():
                raise SeihonPathError(f"中止清掃再開検証で復元済み原本が欠損している: {item['source_rel']}")
            if _sha256_bytes(source_path.read_bytes()) != str(item["doc_sha256"]):
                raise SeihonJsonError(f"中止清掃再開検証で復元済み原本のSHAが不一致である: {item['source_rel']}")


class _RetirePreconditionError(Exception):
    """現行文書の削除・置換直前の再検証で前提違反（着信リンク新規追加・参照先消失等）を検出した例外（M40-01対策）。"""

    def __init__(self, status: str, message: str, extra: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.extra: dict[str, Any] = extra or {}


def _has_unrecorded_incoming_links(recorded: list[Any], current: list[dict[str, Any]]) -> bool:
    """着信リンクの出現回数付きマルチセット比較で、履歴ヘッダ未記録の新規着信または同一行リンク増を検出する（M40-01対策）。"""
    recorded_counts: Counter[tuple[str, int, str, str, str]] = Counter(
        (
            str(x.get("source", "")),
            int(x.get("line", 0)),
            str(x.get("target", "")),
            str(x.get("raw_link", "")),
            str(x.get("fragment", "")),
        )
        for x in recorded
        if isinstance(x, dict)
    )
    current_counts: Counter[tuple[str, int, str, str, str]] = Counter(
        (
            str(x["source"]),
            int(x["line"]),
            str(x["target"]),
            str(x["raw_link"]),
            str(x.get("fragment", "")),
        )
        for x in current
    )
    return any(cnt > recorded_counts.get(key, 0) for key, cnt in current_counts.items())


def _execute_tx_commit(
    root_real: Path,
    tx_dir: Path,
    tx_data: dict[str, Any],
    *,
    validated_entries: list[dict[str, Any]],
    cleanup_on_uncommitted_fail: bool = True,
    fail_hook: Callable[[str, int, dict[str, Any]], None] | None = None,
) -> tuple[dict[str, Any], int]:
    """tx.json の残項目を `old/` 排他確定→履歴実在＆現行CAS交換→最終照合→`cleaning_committed`→清掃→`committed` の順で適用する。"""
    tx_file = tx_dir / "tx.json"
    mode = tx_data["mode"]
    batch_source_rels = {str(e["item"]["source_rel"]) for e in validated_entries}
    try:
        # 初回 in_progress 記録も old/ 確定前例外清掃の範囲に含める（prepared 残留防止）
        tx_data["status"] = "in_progress"
        tx_data.pop("error", None)
        atomic_write_json(tx_file, tx_data, root_real)

        for entry in validated_entries:
            item = entry["item"]
            idx = int(item["index"])
            source_path: Path = entry["source_path"]
            retired_path: Path = entry["retired_path"]
            expected_doc_sha: str = entry["doc_sha256"]
            expected_ret_sha: str = str(item["retired_sha256"])

            if not item.get("retired_committed"):
                if fail_hook is not None:
                    fail_hook("before_retire_write", idx, item)
                expected_hist_tmp_rel = _derive_expected_hist_tmp_rel(
                    str(tx_data["tx_id"]), idx, str(item["retired_rel"])
                )
                hist_tmp_path = _ensure_no_symlink_chain(root_real / expected_hist_tmp_rel, root_real)
                # 履歴公開直後・一時ファイル削除前の強制終了（N7-01）から初回resumeで安全復旧する
                already_linked_by_self = False
                if retired_path.exists() or retired_path.is_symlink():
                    if (
                        not retired_path.is_symlink()
                        and retired_path.is_file()
                        and hist_tmp_path.exists()
                        and not hist_tmp_path.is_symlink()
                        and hist_tmp_path.is_file()
                    ):
                        st_ret = os.lstat(retired_path)
                        st_tmp = os.lstat(hist_tmp_path)
                        if (
                            st_ret.st_dev == st_tmp.st_dev
                            and st_ret.st_ino == st_tmp.st_ino
                            and _sha256_bytes(retired_path.read_bytes()) == expected_ret_sha
                        ):
                            os.unlink(hist_tmp_path)
                            _fsync_dir(hist_tmp_path.parent)
                            already_linked_by_self = True
                    if not already_linked_by_self:
                        raise OSError(f"退避先ファイルが既に存在するため上書きを中止した: {item['retired_rel']}")

                if not already_linked_by_self:
                    def _persist_retired_committed(_item: dict[str, Any] = item) -> None:
                        _item["retired_committed"] = True
                        atomic_write_json(tx_file, tx_data, root_real)

                    _atomic_create_exclusive_bytes(
                        retired_path,
                        entry["staged_retired_bytes"],
                        root_real,
                        suffix=".md",
                        fixed_tmp_path=hist_tmp_path,
                        on_linked=_persist_retired_committed,
                    )
                else:
                    item["retired_committed"] = True
                    atomic_write_json(tx_file, tx_data, root_real)

            if not item.get("active_updated"):
                if fail_hook is not None:
                    fail_hook("before_active_update", idx, item)
                if not retired_path.exists() or retired_path.is_symlink() or not retired_path.is_file():
                    raise OSError(
                        f"確定済み履歴ファイルが消失または不正化されたため現行更新を中止した: {item['retired_rel']}"
                    )
                if _sha256_bytes(retired_path.read_bytes()) != expected_ret_sha:
                    raise OSError(
                        f"確定済み履歴ファイルのSHA-256が一致しないため現行更新を中止した: {item['retired_rel']}"
                    )
                # 現行削除・置換の直前に着信リンク・履歴リンク・置換候補リンクを再検証し、事前走査後の変更による無警告リンク切れを防ぐ（M40-01対策）
                if mode == "retire":
                    cur_incoming, cur_scan_errors = _scan_incoming_links(root_real, batch_source_rels)
                    item_incoming = [x for x in cur_incoming if x["target"] == str(item["source_rel"])]
                    if cur_scan_errors:
                        raise _RetirePreconditionError(
                            "verification_failed",
                            (
                                "現行削除直前の着信相対リンク再検査を完了できなかったため削除を拒否し原本を保持した"
                                f"（走査不能 {len(cur_scan_errors)} 件）"
                            ),
                            {
                                "dangling_incoming_links": item_incoming,
                                "unreadable_incoming_docs": cur_scan_errors,
                            },
                        )
                    if not bool(tx_data.get("allow_dangling_incoming", False)):
                        if item_incoming:
                            raise _RetirePreconditionError(
                                "rejected_dangling_incoming",
                                "現行文書削除直前の再検査で新規着信リンクを検出したため削除を拒否し原本を保持した",
                                {"dangling_incoming_links": item_incoming},
                            )
                    else:
                        if _has_unrecorded_incoming_links(tx_data.get("dangling_incoming_links", []), item_incoming):
                            raise _RetirePreconditionError(
                                "rejected_dangling_incoming",
                                (
                                    "許可済み単独退避の現行削除直前に未記録の新規着信リンクが追加されており履歴ヘッダへ記録できないため、"
                                    "--abort 後に再実行すること"
                                ),
                                {"dangling_incoming_links": item_incoming},
                            )
                    ret_broken_live = _verify_retired_links_against_cleanup(root_real, tx_data, validated_entries)
                    if ret_broken_live:
                        raise _RetirePreconditionError(
                            "verification_failed",
                            "現行削除直前に退避履歴の参照先消失を検出したため原本とバックアップを保持して中断した",
                            {"newly_broken_links": ret_broken_live},
                        )
                else:
                    cand_lf_live = _normalize_to_lf(entry["staged_replace_bytes"].decode("utf-8-sig"))
                    cand_broken_live = _verify_replacement_candidate_links(
                        root_real,
                        [(str(item["source_rel"]), str(item["replace_source_rel"]), cand_lf_live)],
                        batch_source_rels,
                    )
                    ret_broken_live = _verify_retired_links_against_cleanup(root_real, tx_data, validated_entries)
                    if cand_broken_live or ret_broken_live:
                        extra_live: dict[str, Any] = {}
                        if cand_broken_live:
                            extra_live["candidate_broken_links"] = cand_broken_live
                        if ret_broken_live:
                            extra_live["newly_broken_links"] = ret_broken_live
                        raise _RetirePreconditionError(
                            "verification_failed",
                            "現行置換直前の置換候補または退避履歴リンク再検証に失敗したため原本とバックアップを保持して中断した",
                            extra_live,
                        )
                safe_base = f"{idx:03d}-{source_path.name}"
                if mode == "replace":
                    already_swapped_now = (
                        source_path.exists()
                        and not source_path.is_symlink()
                        and source_path.is_file()
                        and _sha256_bytes(source_path.read_bytes()) == str(item["replace_sha256"])
                    )
                    if not already_swapped_now:
                        _cas_replace_active_file(
                            source_path,
                            entry["staged_replace_bytes"],
                            expected_shas={expected_doc_sha},
                            root_real=root_real,
                            tx_dir=tx_dir,
                            tx_id=str(tx_data["tx_id"]),
                            safe_base=safe_base,
                            item_idx=idx,
                            source_rel=str(item["source_rel"]),
                            op="replace",
                        )
                else:
                    _cas_unlink_active_file(
                        source_path,
                        expected_sha=expected_doc_sha,
                        root_real=root_real,
                        tx_dir=tx_dir,
                        tx_id=str(tx_data["tx_id"]),
                        safe_base=safe_base,
                        item_idx=idx,
                        source_rel=str(item["source_rel"]),
                    )
                item["active_updated"] = True
                atomic_write_json(tx_file, tx_data, root_real)

        # 清掃段階へ入る直前に全対象の履歴実在・SHAおよび現行実状態を最終照合する
        for entry in validated_entries:
            item = entry["item"]
            retired_path = entry["retired_path"]
            source_path = entry["source_path"]
            if not retired_path.exists() or retired_path.is_symlink() or not retired_path.is_file():
                raise OSError(f"最終照合で確定済み履歴ファイルが欠損している: {item['retired_rel']}")
            if _sha256_bytes(retired_path.read_bytes()) != str(item["retired_sha256"]):
                raise OSError(f"最終照合で確定済み履歴ファイルのSHA-256が不一致である: {item['retired_rel']}")
            if mode == "replace":
                if not source_path.exists() or source_path.is_symlink() or not source_path.is_file():
                    raise OSError(f"最終照合で置換後の現行文書が欠損している: {item['source_rel']}")
                if _sha256_bytes(source_path.read_bytes()) != str(item["replace_sha256"]):
                    raise OSError(f"最終照合で置換後の現行文書SHA-256が不一致である: {item['source_rel']}")
            else:
                if source_path.exists() or source_path.is_symlink():
                    raise OSError(f"最終照合で退避済み現行パスにファイルが残存している: {item['source_rel']}")

        # 2相終端: 清掃失敗でも --resume で清掃のみ冪等再実行できるよう cleaning_committed を先に記録する
        tx_data["status"] = "cleaning_committed"
        tx_data.pop("error", None)
        atomic_write_json(tx_file, tx_data, root_real)
    except _RetirePreconditionError as exc:
        # 履歴確定後に前提違反を検出した場合は現行文書を無変更で保持し、partial_failed を記録して復旧経路を残す（M40-01対策）
        for entry in validated_entries:
            it = entry["item"]
            ret_p: Path = entry["retired_path"]
            if (
                not it.get("retired_committed")
                and ret_p.exists()
                and not ret_p.is_symlink()
                and ret_p.is_file()
                and _sha256_bytes(ret_p.read_bytes()) == str(it["retired_sha256"])
            ):
                it["retired_committed"] = True
        tx_data["status"] = "partial_failed"
        tx_data["error"] = exc.message
        tx_data["failed_at"] = _utc_now_iso()
        tx_data.pop("completed_at", None)
        try:
            atomic_write_json(tx_file, tx_data, root_real)
        except Exception:
            pass
        res = _format_tx_result(tx_data)
        res["status"] = exc.status
        res["error"] = exc.message
        res.update(exc.extra)
        return res, 1
    except Exception as exc:
        # 履歴公開（os.link）成功直後の一時ファイル削除失敗でも、正式履歴がディスク上に公開済みなら partial_failed として復旧記録を保持する
        for entry in validated_entries:
            it = entry["item"]
            ret_p: Path = entry["retired_path"]
            if (
                not it.get("retired_committed")
                and ret_p.exists()
                and not ret_p.is_symlink()
                and ret_p.is_file()
                and _sha256_bytes(ret_p.read_bytes()) == str(it["retired_sha256"])
            ):
                it["retired_committed"] = True
        any_committed = any(
            it.get("retired_committed") or it.get("active_updated") for it in tx_data["items"]
        )
        if not any_committed and cleanup_on_uncommitted_fail:
            tx_dir_checked = _ensure_no_symlink_chain(tx_dir, root_real)
            tx_root = _ensure_seihon_admin_dir(root_real, "tx")
            if tx_dir_checked.exists() and tx_dir_checked.is_relative_to(tx_root.resolve()):
                shutil.rmtree(tx_dir_checked)
            return (
                {
                    "status": "aborted_before_commit",
                    "tx_id": None,
                    "retired_paths": [],
                    "replaced_paths": [],
                    "generation_id": None,
                    "rewritten_links": [],
                    "preexisting_broken_links": [],
                    "dangling_incoming_links": tx_data.get("dangling_incoming_links", []),
                    "error": f"{type(exc).__name__}: {exc}",
                },
                1,
            )
        tx_data["status"] = "partial_failed"
        tx_data["error"] = f"{type(exc).__name__}: {exc}"
        tx_data["failed_at"] = _utc_now_iso()
        tx_data.pop("completed_at", None)
        try:
            atomic_write_json(tx_file, tx_data, root_real)
        except Exception:
            pass
        return _format_tx_result(tx_data), 1

    try:
        cleanup_res = _cleanup_tx_artifacts(root_real, tx_dir, tx_data)
        bak_snaps, ret_snaps = cleanup_res if isinstance(cleanup_res, tuple) and len(cleanup_res) == 2 else ({}, {})
        tx_data["status"] = "committed"
        tx_data["completed_at"] = _utc_now_iso()
        tx_data.pop("error", None)
        try:
            atomic_write_json(tx_file, tx_data, root_real)
        except BaseException:
            _preserve_if_retired_compromised(root_real, tx_data, bak_snaps, ret_snaps)
            raise
        _verify_committed_retired_or_preserve(root_real, tx_data, bak_snaps, ret_snaps, "最終確定")
    except Exception as exc:
        tx_data["status"] = "cleaning_committed"
        tx_data["error"] = f"{type(exc).__name__}: {exc}"
        tx_data.pop("completed_at", None)
        try:
            atomic_write_json(tx_file, tx_data, root_real)
        except Exception:
            pass
        return _format_tx_result(tx_data), 1

    return _format_tx_result(tx_data), 0


def _format_tx_result(tx_data: dict[str, Any]) -> dict[str, Any]:
    """`v2-contracts.md §6` の `retire --json` 出力キーを整列して返す。"""
    items = tx_data.get("items", [])
    retired_paths = [it["retired_rel"] for it in items if it.get("retired_committed")]
    replaced_paths = [
        it["source_rel"] for it in items if tx_data.get("mode") == "replace" and it.get("active_updated")
    ]
    rewritten_links = [lnk for it in items for lnk in it.get("rewritten_links", [])]
    preexisting_broken = [lnk for it in items for lnk in it.get("preexisting_broken_links", [])]
    res: dict[str, Any] = {
        "status": tx_data["status"],
        "tx_id": tx_data["tx_id"],
        "retired_paths": retired_paths,
        "replaced_paths": replaced_paths,
        "generation_id": tx_data["generation_id"],
        "rewritten_links": rewritten_links,
        "preexisting_broken_links": preexisting_broken,
        "dangling_incoming_links": tx_data.get("dangling_incoming_links", []),
    }
    if tx_data.get("incoming_anchor_warnings"):
        res["incoming_anchor_warnings"] = tx_data["incoming_anchor_warnings"]
    if tx_data.get("error"):
        res["error"] = tx_data["error"]
    return res


def run_retire(
    root_real: Path,
    doc_paths: list[str | os.PathLike[str]],
    *,
    reasons: list[str],
    replace_with: list[str | os.PathLike[str]] | None = None,
    allow_dangling_incoming: bool = False,
    force: bool = False,
    base_dir: Path | None = None,
    date_str: str | None = None,
    fail_hook: Callable[[str, int, dict[str, Any]], None] | None = None,
) -> tuple[dict[str, Any], int]:
    """文書退避（単独退避または `--replace-with` 置換モード）を排他ロック下で実行する。"""
    with _tx_process_lock(root_real):
        return _run_retire_locked(
            root_real,
            doc_paths,
            reasons=reasons,
            replace_with=replace_with,
            allow_dangling_incoming=allow_dangling_incoming,
            force=force,
            base_dir=base_dir,
            date_str=date_str,
            fail_hook=fail_hook,
        )


def _run_retire_locked(
    root_real: Path,
    doc_paths: list[str | os.PathLike[str]],
    *,
    reasons: list[str],
    replace_with: list[str | os.PathLike[str]] | None = None,
    allow_dangling_incoming: bool = False,
    force: bool = False,
    base_dir: Path | None = None,
    date_str: str | None = None,
    fail_hook: Callable[[str, int, dict[str, Any]], None] | None = None,
) -> tuple[dict[str, Any], int]:
    """排他ロック取得済みの文書退避処理本体。"""
    cwd = base_dir if base_dir is not None else Path.cwd().resolve()
    if not doc_paths:
        raise SeihonPathError("退避対象ドキュメントを1件以上指定する必要がある")
    clean_reasons = [r.strip() for r in reasons if r and r.strip()]
    if not clean_reasons:
        raise SeihonPathError("--reason で空でない陳腐化理由を1件以上指定する必要がある")

    replace_list = list(replace_with) if replace_with else []
    is_replace = len(replace_list) > 0
    if is_replace and len(replace_list) != len(doc_paths):
        raise SeihonPathError(
            f"--replace-with の件数（{len(replace_list)}）が退避対象件数（{len(doc_paths)}）と一致しない"
        )

    # 未完了トランザクション存在時は同一状態抑止を含め新規退避を拒否し復旧へ誘導する（終了コード2）
    incomplete = _find_incomplete_transactions(root_real)
    if incomplete:
        tx_list = ", ".join(f"{t['tx_id']}({t['status']})" for t in incomplete)
        raise SeihonPathError(
            f"未完了トランザクションが存在するため新規退避を拒否した（--resume または --abort で復旧すること）: {tx_list}"
        )

    # 全対象ドキュメントと置換候補のパス・境界・UTF-8を事前検証する
    resolved_docs: list[tuple[Path, str]] = []
    seen_docs: set[Path] = set()
    for raw_doc in doc_paths:
        doc_real = _validate_not_direct_symlink(raw_doc, cwd, root_real)
        if doc_real in seen_docs:
            raise SeihonPathError(f"同一ドキュメントが重複指定されている: {raw_doc}")
        rel_posix = to_posix_relpath(doc_real, root_real)
        rel_parts = rel_posix.split("/")
        if any(part == "old" for part in rel_parts[:-1]):
            raise SeihonPathError(f"既に old/ 配下にある退避済み文書の入れ子退避は禁止されている: {rel_posix}")
        if any(is_excluded_dir_name(part) for part in rel_parts[:-1]):
            raise SeihonPathError(f"除外ディレクトリ配下のファイルは退避対象にできない: {rel_posix}")
        seen_docs.add(doc_real)
        resolved_docs.append((doc_real, rel_posix))

    resolved_candidates: list[tuple[Path, str, bytes, str]] = []
    staging_dirs_set: set[str] = set()
    seen_cands: set[Path] = set()
    for raw_cand in replace_list:
        cand_real, staging_rel_dir = _validate_staging_candidate(raw_cand, cwd, root_real)
        if cand_real in seen_cands:
            raise SeihonPathError(f"同一の置換候補が重複指定されている: {raw_cand}")
        cand_text, cand_raw, cand_err = read_utf8_bounded(cand_real)
        if cand_text is None or cand_raw is None or cand_err is not None:
            raise SeihonPathError(f"置換候補を読み込めない（{cand_err}）: {raw_cand}")
        seen_cands.add(cand_real)
        staging_dirs_set.add(staging_rel_dir)
        resolved_candidates.append((cand_real, to_posix_relpath(cand_real, root_real), cand_raw, _normalize_to_lf(cand_text)))

    # 対象原本の読み込み（BOM・改行規約・未加工バイト列・ハッシュを確定）
    loaded_docs: list[dict[str, Any]] = []
    for doc_real, rel_posix in resolved_docs:
        text, raw_bytes, err = read_utf8_bounded(doc_real)
        if text is None or raw_bytes is None or err is not None:
            raise SeihonPathError(f"退避対象ファイルをUTF-8で読み込めない（{err}）: {rel_posix}")
        has_bom = raw_bytes.startswith(b"\xef\xbb\xbf")
        eol = _detect_eol(text)
        text_lf = _normalize_to_lf(text)
        loaded_docs.append(
            {
                "real": doc_real,
                "rel": rel_posix,
                "raw_bytes": raw_bytes,
                "doc_sha256": _sha256_bytes(raw_bytes),
                "has_bom": has_bom,
                "eol": eol,
                "text_lf": text_lf,
            }
        )

    code_hashes_by_doc = _collect_doc_code_hashes(
        root_real,
        [(d["rel"], d["text_lf"]) for d in loaded_docs],
    )

    # 単独退避時の同一状態抑止チェック（未完了tx不在・置換モード外・--force なし）
    if not is_replace and not force:
        same_state_paths: list[str] = []
        last_gen_id = ""
        all_same = True
        for d in loaded_docs:
            latest = _find_latest_retired_meta(d["real"].parent, d["real"].name, d["rel"], root_real)
            if latest is None:
                all_same = False
                break
            lat_rel, lat_meta = latest
            if (
                lat_meta.get("doc_sha256") == d["doc_sha256"]
                and lat_meta.get("code_hashes") == code_hashes_by_doc[d["rel"]]
            ):
                same_state_paths.append(lat_rel)
                last_gen_id = str(lat_meta.get("generation_id") or "")
            else:
                all_same = False
                break
        if all_same:
            return (
                {
                    "status": "already_retired_same_state",
                    "tx_id": None,
                    "retired_paths": same_state_paths,
                    "replaced_paths": [],
                    "generation_id": last_gen_id,
                    "rewritten_links": [],
                    "preexisting_broken_links": [],
                    "dangling_incoming_links": [],
                },
                0,
            )

    # 着信相対リンク検査
    batch_rel_set = {d["rel"] for d in loaded_docs}
    incoming_links, incoming_scan_errors = _scan_incoming_links(root_real, batch_rel_set)
    incoming_anchor_warnings: list[dict[str, Any]] = []
    dangling_incoming_links: list[dict[str, Any]] = []

    if is_replace:
        # 置換モードは現行パスを維持するため着信リンク切れにならず、見出しアンカー不一致のみ警告する
        cand_slugs_by_rel = {
            loaded_docs[i]["rel"]: _extract_heading_slugs(resolved_candidates[i][3])
            for i in range(len(loaded_docs))
        }
        for inc in incoming_links:
            frag = inc["fragment"]
            if frag:
                decoded_frag = urllib.parse.unquote(frag).lower()
                if decoded_frag not in cand_slugs_by_rel[inc["target"]]:
                    incoming_anchor_warnings.append(inc)
    else:
        if incoming_scan_errors:
            detail_preview = ", ".join(
                f"{e['path']} ({e['reason']})" for e in incoming_scan_errors[:5]
            )
            return (
                {
                    "status": "verification_failed",
                    "tx_id": None,
                    "retired_paths": [],
                    "replaced_paths": [],
                    "generation_id": None,
                    "rewritten_links": [],
                    "preexisting_broken_links": [],
                    "dangling_incoming_links": incoming_links,
                    "unreadable_incoming_docs": incoming_scan_errors,
                    "error": (
                        "現行他文書の着信相対リンク検査を完了できなかったため退避を拒否し原本を保持した"
                        f"（走査不能 {len(incoming_scan_errors)} 件: {detail_preview}）"
                    ),
                },
                1,
            )
        if incoming_links and not allow_dangling_incoming:
            return (
                {
                    "status": "rejected_dangling_incoming",
                    "tx_id": None,
                    "retired_paths": [],
                    "replaced_paths": [],
                    "generation_id": None,
                    "rewritten_links": [],
                    "preexisting_broken_links": [],
                    "dangling_incoming_links": incoming_links,
                    "error": "現行他文書からの着信相対リンクが存在するため退避を拒否した（意図的な廃止は --allow-dangling-incoming を指定すること）",
                },
                1,
            )
        dangling_incoming_links = incoming_links

    # 全対象の退避先連番パスを割り当てて同一バッチ写像を確定する
    eff_date = date_str or _utc_date_str()
    reserved_paths: set[Path] = set()
    batch_map: dict[str, str] = {}
    for d in loaded_docs:
        old_dir_check = d["real"].parent / "old"
        if old_dir_check.exists() and (old_dir_check.is_symlink() or not old_dir_check.is_dir()):
            raise SeihonPathError(f"退避先 old が通常ディレクトリではない: {old_dir_check}")
        retired_abs = _allocate_retired_path(d["real"].parent, d["real"].name, eff_date, reserved_paths)
        retired_rel = to_posix_relpath(retired_abs, root_real)
        d["retired_abs"] = retired_abs
        d["retired_rel"] = retired_rel
        batch_map[d["rel"]] = retired_rel

    # 全件のリンク再相対化・検証・退避ヘッダ挿入をメモリ上で完了する（1件でも失敗なら原本無傷で終了コード1）
    now_iso = _utc_now_iso()
    tx_id = f"tx-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}"
    generation_id = f"gen-{eff_date.replace('-', '')}-{uuid.uuid4().hex[:8]}"

    all_newly_broken: list[dict[str, Any]] = []
    # 完了清掃で消失する候補ファイル群および空になって削除される祖先 staging ディレクトリ群を事前算出する
    planned_deleted_files: set[Path] = {c[0].resolve() for c in resolved_candidates} if is_replace else set()
    planned_deleted_dirs: set[Path] = _compute_planned_deleted_staging_dirs(root_real, planned_deleted_files)
    planned_deleted_reals: set[Path] = planned_deleted_files | planned_deleted_dirs
    if not is_replace:
        for d in loaded_docs:
            planned_deleted_reals.add((root_real / d["rel"]).resolve())

    for d in loaded_docs:
        rewritten_text, rewritten_links, preexisting_broken, newly_broken = _re_relativize_links(
            d["text_lf"],
            source_rel=d["rel"],
            retired_rel=d["retired_rel"],
            root_real=root_real,
            batch_map=batch_map,
            planned_deleted_reals=planned_deleted_reals,
        )
        if newly_broken:
            all_newly_broken.extend(newly_broken)
        doc_dangling = [inc for inc in dangling_incoming_links if inc["target"] == d["rel"]]
        header = _build_retire_header(
            generation_id=generation_id,
            retired_at=now_iso,
            source_rel=d["rel"],
            doc_sha256=d["doc_sha256"],
            code_hashes=code_hashes_by_doc[d["rel"]],
            reasons=clean_reasons,
            preexisting_broken=preexisting_broken,
            dangling_incoming=doc_dangling,
        )
        final_lf = _insert_retire_header_idempotent(rewritten_text, header)
        final_bytes = _encode_preserving_bom_and_eol(final_lf, has_bom=d["has_bom"], eol=d["eol"])
        d["retired_bytes"] = final_bytes
        d["rewritten_links"] = rewritten_links
        d["preexisting_broken_links"] = preexisting_broken

    # 置換モード時は新規候補自体の相対リンクも最終配置先（現行パス親）＋清掃後の残存配置で事前検証する
    candidate_broken_links: list[dict[str, Any]] = []
    if is_replace:
        cand_specs = [
            (d["rel"], resolved_candidates[idx][1], resolved_candidates[idx][3])
            for idx, d in enumerate(loaded_docs)
        ]
        candidate_broken_links = _verify_replacement_candidate_links(
            root_real, cand_specs, set(batch_map.keys())
        )

    if all_newly_broken or candidate_broken_links:
        return (
            {
                "status": "verification_failed",
                "tx_id": None,
                "retired_paths": [],
                "replaced_paths": [],
                "generation_id": None,
                "rewritten_links": [],
                "preexisting_broken_links": [],
                "dangling_incoming_links": dangling_incoming_links,
                "newly_broken_links": all_newly_broken,
                "candidate_broken_links": candidate_broken_links,
                "error": "退避後または置換候補のリンク解決検証に失敗したため原本を保持して中断した",
            },
            1,
        )

    # トランザクション準備（例外安全: tx.json 確定前に失敗した場合は未公開の一時領域を完全清掃する）
    tx_root = _ensure_seihon_admin_dir(root_real, "tx")
    tx_dir = tx_root / tx_id
    backups_dir = tx_dir / "backups"
    staged_ret_dir = tx_dir / "staged_retired"
    staged_rep_dir = tx_dir / "staged_replace"

    tx_items: list[dict[str, Any]] = []
    try:
        for idx, d in enumerate(loaded_docs):
            safe_base = f"{idx:03d}-{d['real'].name}"
            backup_path = backups_dir / safe_base
            staged_ret_path = staged_ret_dir / safe_base
            if fail_hook is not None:
                fail_hook("before_backup_write", idx, d)
            atomic_write_bytes(backup_path, d["raw_bytes"], root_real, suffix=".bak")
            if fail_hook is not None:
                fail_hook("before_staged_retired_write", idx, d)
            atomic_write_bytes(staged_ret_path, d["retired_bytes"], root_real, suffix=".ret")

            staged_rep_rel: str | None = None
            replace_src_rel: str | None = None
            replace_sha256: str | None = None
            if is_replace:
                _, cand_rel, cand_raw, _ = resolved_candidates[idx]
                staged_rep_path = staged_rep_dir / safe_base
                if fail_hook is not None:
                    fail_hook("before_staged_replace_write", idx, d)
                atomic_write_bytes(staged_rep_path, cand_raw, root_real, suffix=".rep")
                staged_rep_rel = to_posix_relpath(staged_rep_path, root_real)
                replace_src_rel = cand_rel
                replace_sha256 = _sha256_bytes(cand_raw)

            tx_items.append(
                {
                    "index": idx,
                    "source_rel": d["rel"],
                    "retired_rel": d["retired_rel"],
                    "hist_tmp_rel": _derive_expected_hist_tmp_rel(tx_id, idx, d["retired_rel"]),
                    "replace_source_rel": replace_src_rel,
                    "backup_rel": to_posix_relpath(backup_path, root_real),
                    "staged_retired_rel": to_posix_relpath(staged_ret_path, root_real),
                    "staged_replace_rel": staged_rep_rel,
                    "doc_sha256": d["doc_sha256"],
                    "retired_sha256": _sha256_bytes(d["retired_bytes"]),
                    "replace_sha256": replace_sha256,
                    "code_hashes": code_hashes_by_doc[d["rel"]],
                    "retired_committed": False,
                    "active_updated": False,
                    "rewritten_links": d["rewritten_links"],
                    "preexisting_broken_links": d["preexisting_broken_links"],
                }
            )

        tx_data: dict[str, Any] = {
            "schema_version": 1,
            "tx_id": tx_id,
            "generation_id": generation_id,
            "mode": "replace" if is_replace else "retire",
            "allow_dangling_incoming": bool(allow_dangling_incoming),
            "status": "prepared",
            "created_at": now_iso,
            "reasons": clean_reasons,
            "staging_dirs": sorted(staging_dirs_set),
            "dangling_incoming_links": dangling_incoming_links,
            "incoming_anchor_warnings": incoming_anchor_warnings,
            "items": tx_items,
        }
        atomic_write_json(tx_dir / "manifest.json", _build_tx_manifest(tx_data), root_real)
        atomic_write_json(tx_dir / "tx.json", tx_data, root_real)
        validated_entries = _validate_tx_item_paths_and_integrity(root_real, tx_dir, tx_data, for_abort=False)
    except BaseException:
        if tx_dir.exists() and not tx_dir.is_symlink() and tx_dir.resolve().is_relative_to(tx_root.resolve()):
            shutil.rmtree(tx_dir)
        raise

    return _execute_tx_commit(
        root_real,
        tx_dir,
        tx_data,
        validated_entries=validated_entries,
        cleanup_on_uncommitted_fail=True,
        fail_hook=fail_hook,
    )


def _load_tx_for_recovery(root_real: Path, tx_id: str) -> tuple[Path, dict[str, Any]]:
    """`--resume` / `--abort` 対象のトランザクションを symlink 禁止＋厳格検証で読み込む。"""
    raw_id = validate_path_chars(tx_id)
    if not _TX_ID_RE.match(raw_id):
        raise SeihonPathError(f"不正なトランザクションIDである: {raw_id!r}")
    tx_root = _ensure_seihon_admin_dir(root_real, "tx", must_exist=True)
    tx_dir = _ensure_seihon_admin_dir(root_real, "tx", raw_id, must_exist=True)
    tx_file = tx_dir / "tx.json"
    if tx_file.is_symlink() or not tx_file.exists() or not tx_file.is_file():
        raise SeihonPathError(f"トランザクション記録が存在しないか symlink である: {raw_id}")
    _ensure_no_symlink_chain(tx_file, root_real)
    data = load_json_strict(tx_file)
    if not isinstance(data, dict) or data.get("tx_id") != raw_id or not isinstance(data.get("items"), list):
        raise SeihonJsonError(f"tx.json の構造が不正である: {tx_file}")
    del tx_root
    return tx_dir, data


def run_retire_resume(
    root_real: Path,
    tx_id: str,
    *,
    fail_hook: Callable[[str, int, dict[str, Any]], None] | None = None,
) -> tuple[dict[str, Any], int]:
    """未完了トランザクション（`prepared` / `in_progress` / `partial_failed` / `cleaning_committed`）の残処理を完遂する。"""
    with _tx_process_lock(root_real):
        tx_dir, tx_data = _load_tx_for_recovery(root_real, tx_id)
        st = tx_data.get("status")
        if st == "committed":
            err_msg = _verify_terminal_tx_consistency(
                tx_dir, tx_data, root_real=root_real, verify_retired_exists=True
            )
            if err_msg is not None:
                raise SeihonJsonError(f"tx.json の終端状態 committed が実態と矛盾している: {err_msg}")
            return _format_tx_result(tx_data), 0
        if st == "aborted":
            err_msg = _verify_terminal_tx_consistency(tx_dir, tx_data)
            if err_msg is not None:
                raise SeihonJsonError(f"tx.json の終端状態 aborted が実態と矛盾している: {err_msg}")
            raise SeihonPathError(f"中止済みトランザクションは再開できない: {tx_id}")
        if st == "cleaning_aborted":
            raise SeihonPathError(f"中止清掃待ちのトランザクションは --abort で完了させる必要がある: {tx_id}")
        if st == "cleaning_committed":
            _verify_cleaning_state_evidence(root_real, tx_dir, tx_data, expect_status="cleaning_committed")
            # 清掃再開時にも単独・置換双方の履歴リンク実在と置換候補リンク整合を再検証する（M3-01・M3-02・M7-01対策）
            cand_broken: list[dict[str, Any]] = []
            if tx_data.get("mode") == "replace":
                items_list = [it for it in tx_data.get("items", []) if isinstance(it, dict)]
                batch_rels = {str(it["source_rel"]) for it in items_list}
                cand_specs: list[tuple[str, str, str]] = []
                for it in items_list:
                    sp = _ensure_no_symlink_chain(root_real / validate_path_chars(str(it["source_rel"])), root_real)
                    cand_lf = _normalize_to_lf(sp.read_bytes().decode("utf-8-sig"))
                    cand_specs.append((str(it["source_rel"]), str(it.get("replace_source_rel") or ""), cand_lf))
                cand_broken = _verify_replacement_candidate_links(root_real, cand_specs, batch_rels)
            ret_broken = _verify_retired_links_against_cleanup(root_real, tx_data, None)
            if cand_broken or ret_broken:
                res = _format_tx_result(tx_data)
                res["status"] = "verification_failed"
                if cand_broken:
                    res["candidate_broken_links"] = cand_broken
                if ret_broken:
                    res["newly_broken_links"] = ret_broken
                res["error"] = "清掃再開時のリンク再検証に失敗したため清掃を停止した"
                return res, 1
            try:
                cleanup_res = _cleanup_tx_artifacts(root_real, tx_dir, tx_data)
                bak_snaps, ret_snaps = cleanup_res if isinstance(cleanup_res, tuple) and len(cleanup_res) == 2 else ({}, {})
                tx_data["status"] = "committed"
                tx_data["completed_at"] = _utc_now_iso()
                tx_data.pop("error", None)
                try:
                    atomic_write_json(tx_dir / "tx.json", tx_data, root_real)
                except BaseException:
                    _preserve_if_retired_compromised(root_real, tx_data, bak_snaps, ret_snaps)
                    raise
                _verify_committed_retired_or_preserve(root_real, tx_data, bak_snaps, ret_snaps, "resume最終確定")
            except Exception as exc:
                tx_data["status"] = "cleaning_committed"
                tx_data["error"] = f"{type(exc).__name__}: {exc}"
                tx_data.pop("completed_at", None)
                try:
                    atomic_write_json(tx_dir / "tx.json", tx_data, root_real)
                except Exception:
                    pass
                return _format_tx_result(tx_data), 1
            return _format_tx_result(tx_data), 0
        if st not in ("prepared", "in_progress", "partial_failed"):
            raise SeihonJsonError(f"不明なトランザクション状態である: {st!r}")
        validated_entries = _validate_tx_item_paths_and_integrity(root_real, tx_dir, tx_data, for_abort=False)

        # 単独退避・置換の双方で、再開時に履歴リンク先の実在および完了清掃後の残存整合を再検証する（M7-01・M3-01対策）
        ret_broken_resume = _verify_retired_links_against_cleanup(root_real, tx_data, validated_entries)
        if ret_broken_resume:
            res = _format_tx_result(tx_data)
            res["status"] = "verification_failed"
            res["newly_broken_links"] = ret_broken_resume
            res["error"] = "再開時に退避履歴の参照先消失を検出したため原本とバックアップを保持して中断した"
            return res, 1

        # 単独退避モードの再開時は許可フラグによらず未削除対象への着信リンクを再走査する
        if tx_data.get("mode") == "retire":
            pending_target_rels = {
                str(e["item"]["source_rel"]) for e in validated_entries if not e["item"].get("active_updated")
            }
            if pending_target_rels:
                current_incoming, current_scan_errors = _scan_incoming_links(root_real, pending_target_rels)
                if current_scan_errors:
                    res = _format_tx_result(tx_data)
                    res["status"] = "verification_failed"
                    res["dangling_incoming_links"] = current_incoming
                    res["unreadable_incoming_docs"] = current_scan_errors
                    res["error"] = (
                        "再開時に現行他文書の着信相対リンク検査を完了できなかったため削除を拒否しバックアップを保持した"
                        f"（走査不能 {len(current_scan_errors)} 件）"
                    )
                    return res, 1
                if not bool(tx_data.get("allow_dangling_incoming", False)):
                    if current_incoming:
                        res = _format_tx_result(tx_data)
                        res["status"] = "rejected_dangling_incoming"
                        res["dangling_incoming_links"] = current_incoming
                        res["error"] = "再開時に未削除対象への新規着信リンクを検出したため削除を拒否しバックアップを保持した"
                        return res, 1
                else:
                    # 許可済みでも準備時に未記録だった新規着信・同一行リンク増加がある場合、固定済み履歴ヘッダに記録できないため再準備を要求する（M40-01対策）
                    if _has_unrecorded_incoming_links(tx_data.get("dangling_incoming_links", []), current_incoming):
                        res = _format_tx_result(tx_data)
                        res["status"] = "rejected_dangling_incoming"
                        res["dangling_incoming_links"] = current_incoming
                        res["error"] = (
                            "許可済み単独退避の再開時に未記録の新規着信リンクが追加されており履歴ヘッダへ記録できないため、"
                            "--abort 後に再実行すること"
                        )
                        return res, 1

        # 置換モードの再開時は全対象候補の相対リンクおよび完了清掃後の履歴リンク先を再検証する
        if tx_data.get("mode") == "replace":
            batch_source_rels = {str(e["item"]["source_rel"]) for e in validated_entries}
            all_cand_specs: list[tuple[str, str, str]] = []
            for entry in validated_entries:
                item = entry["item"]
                cand_lf = _normalize_to_lf(entry["staged_replace_bytes"].decode("utf-8-sig"))
                all_cand_specs.append((str(item["source_rel"]), str(item["replace_source_rel"]), cand_lf))
            cand_broken = (
                _verify_replacement_candidate_links(root_real, all_cand_specs, batch_source_rels)
                if all_cand_specs
                else []
            )
            ret_broken = _verify_retired_links_against_cleanup(root_real, tx_data, validated_entries)
            if cand_broken or ret_broken:
                res = _format_tx_result(tx_data)
                res["status"] = "verification_failed"
                if cand_broken:
                    res["candidate_broken_links"] = cand_broken
                if ret_broken:
                    res["newly_broken_links"] = ret_broken
                res["error"] = "再開時の置換候補または退避履歴リンク再検証に失敗したため原本とバックアップを保持して中断した"
                return res, 1

        return _execute_tx_commit(
            root_real,
            tx_dir,
            tx_data,
            validated_entries=validated_entries,
            cleanup_on_uncommitted_fail=False,
            fail_hook=fail_hook,
        )


def run_retire_abort(
    root_real: Path,
    tx_id: str,
    *,
    fail_hook: Callable[[str, int, dict[str, Any]], None] | None = None,
) -> tuple[dict[str, Any], int]:
    """未完了トランザクションを排他ロック下で中止し、CAS復元と2相清掃を経て原本をバックアップから復元する。"""
    with _tx_process_lock(root_real):
        tx_dir, tx_data = _load_tx_for_recovery(root_real, tx_id)
        st = tx_data.get("status")
        if st == "aborted":
            err_msg = _verify_terminal_tx_consistency(tx_dir, tx_data)
            if err_msg is not None:
                raise SeihonJsonError(f"tx.json の終端状態 aborted が実態と矛盾している: {err_msg}")
            return _format_tx_result(tx_data), 0
        if st == "committed":
            err_msg = _verify_terminal_tx_consistency(tx_dir, tx_data)
            if err_msg is not None:
                raise SeihonJsonError(f"tx.json の終端状態 committed が実態と矛盾している: {err_msg}")
            raise SeihonPathError(f"完了済みトランザクションは中止できない: {tx_id}")
        if st == "cleaning_committed":
            raise SeihonPathError(f"確定済み清掃待ちのトランザクションは --resume で清掃を完了させる必要がある: {tx_id}")
        if st == "cleaning_aborted":
            _verify_cleaning_state_evidence(root_real, tx_dir, tx_data, expect_status="cleaning_aborted")
            protected_abort = _collect_protected_staging_paths_for_abort(root_real, tx_data)
            try:
                _cleanup_tx_artifacts(root_real, tx_dir, tx_data, protected_staging_paths=protected_abort)
                tx_data["status"] = "aborted"
                tx_data["completed_at"] = _utc_now_iso()
                tx_data.pop("error", None)
                atomic_write_json(tx_dir / "tx.json", tx_data, root_real)
            except Exception as exc:
                tx_data["status"] = "cleaning_aborted"
                tx_data["error"] = f"{type(exc).__name__}: {exc}"
                tx_data.pop("completed_at", None)
                try:
                    atomic_write_json(tx_dir / "tx.json", tx_data, root_real)
                except Exception:
                    pass
                return _format_tx_result(tx_data), 1
            return _format_tx_result(tx_data), 0
        if st not in ("prepared", "in_progress", "partial_failed"):
            raise SeihonJsonError(f"不明なトランザクション状態である: {st!r}")

        validated_entries = _validate_tx_item_paths_and_integrity(root_real, tx_dir, tx_data, for_abort=True)
        mode = tx_data.get("mode")

        for entry in validated_entries:
            item = entry["item"]
            idx = int(item["index"])
            source_path: Path = entry["source_path"]
            raw_bak: bytes = entry["backup_bytes"]
            expected_hash: str = entry["doc_sha256"]
            replace_sha = item.get("replace_sha256")

            if fail_hook is not None:
                fail_hook("before_abort_restore", idx, item)

            _ensure_no_symlink_chain(source_path, root_real)
            allowed_shas = {expected_hash}
            if mode == "replace" and isinstance(replace_sha, str) and replace_sha:
                allowed_shas.add(replace_sha)
            safe_base = f"{idx:03d}-{source_path.name}"
            _cas_replace_active_file(
                source_path,
                raw_bak,
                expected_shas=allowed_shas,
                root_real=root_real,
                tx_dir=tx_dir,
                tx_id=str(tx_data["tx_id"]),
                safe_base=safe_base,
                item_idx=idx,
                source_rel=str(item["source_rel"]),
                op="abort_restore",
            )
            if _sha256_bytes(source_path.read_bytes()) != expected_hash:
                raise OSError(f"復元後のSHA-256検証に失敗した: {source_path}")

        # 全対象復元後・清掃前に、先行復元済み原本が並行再編集されていないかを全件一括照合する（M6-03対策）
        for entry in validated_entries:
            source_path = entry["source_path"]
            expected_hash = entry["doc_sha256"]
            _ensure_no_symlink_chain(source_path, root_real)
            if not source_path.exists() or source_path.is_symlink() or not source_path.is_file():
                raise SeihonPathError(
                    f"abort 最終照合で復元対象ファイルが欠損している（バックアップ保持）: {entry['item']['source_rel']}"
                )
            if _sha256_bytes(source_path.read_bytes()) != expected_hash:
                raise SeihonPathError(
                    f"abort 最終照合で復元済み原本の再編集を検知したため並行編集とバックアップを保持して停止した: "
                    f"{entry['item']['source_rel']}"
                )

        tx_data["status"] = "cleaning_aborted"
        tx_data.pop("error", None)
        atomic_write_json(tx_dir / "tx.json", tx_data, root_real)
        protected_abort = _collect_protected_staging_paths_for_abort(root_real, tx_data)
        try:
            _cleanup_tx_artifacts(root_real, tx_dir, tx_data, protected_staging_paths=protected_abort)
            tx_data["status"] = "aborted"
            tx_data["completed_at"] = _utc_now_iso()
            tx_data.pop("error", None)
            atomic_write_json(tx_dir / "tx.json", tx_data, root_real)
        except Exception as exc:
            tx_data["status"] = "cleaning_aborted"
            tx_data["error"] = f"{type(exc).__name__}: {exc}"
            tx_data.pop("completed_at", None)
            try:
                atomic_write_json(tx_dir / "tx.json", tx_data, root_real)
            except Exception:
                pass
            return _format_tx_result(tx_data), 1
        return _format_tx_result(tx_data), 0
