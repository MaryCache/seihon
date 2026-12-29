#!/usr/bin/env python3
"""seihon v2 追跡索引（trace build / trace diff）二層アーキテクチャ実装。

仕様契約: skills/seihon/references/v2-contracts.md §1・§2・§6・§7
責務:
- 仕様書Markdownからの定義ID宣言・参照抽出（コードフェンス・HTMLコメント除外、
  見出しH2〜H6先頭・定義表第1列のみ宣言、トレーサビリティ表・地の文は参照）
- Layer 1（Python `.py`）: `ast.parse` + `tokenize` による `@seihon:` 直後シンボル自動帰属、
  `@seihon-start:` / `@seihon-end:` 明示範囲、`@seihon-file:` ファイル全体帰属
- Layer 2（非Python全言語）: 構文非依存の明示範囲マーカー `@seihon-start:` / `@seihon-end:`
  および `@seihon-file:` 抽出、無印 `@seihon:` と不整合範囲マーカーの Fail-Closed 拒否、
  言語別コメント／文字列字句分離による偽アンカー除外と意味ハッシュ正規化
- 独立固定パスローダーによる `.seihon/external-links.json` 読み込み
- 基準索引（`.seihon/trace-index.json`）と候補索引の分離比較・`git diff` ハンク補助・原子的更新
"""
from __future__ import annotations

import ast
import bisect
import hashlib
import heapq
import io
import json
import re
import subprocess
import tokenize
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from seihon_fs import (
    SeihonJsonError,
    SeihonPathError,
    StagedAtomicFile,
    ensure_within_root,
    is_excluded_dir_name,
    iter_active_files,
    load_json_strict,
    read_utf8_bounded,
    sha256_file_streaming,
    stage_atomic_json,
    to_posix_relpath,
)

# 索引スキーマ・正規化・パーサのバージョン（いずれかが不一致なら baseline_incompatible）
SCHEMA_VERSION: int = 1
NORMALIZER_VERSION: int = 2
PARSER_VERSIONS: dict[str, str] = {
    "python": "stdlib-ast-2",
    "generic_range": "2",
    "generic_raw_range": "1",
    "external": "byte-hash-1",
}

INDEX_REL_PATH: str = ".seihon/trace-index.json"
EXTERNAL_LINKS_REL_PATH: str = ".seihon/external-links.json"
# 索引の読込・書込で統一する上限（50 MiB・保存前に検証し再読込不能を防ぐ）
INDEX_MAX_BYTES: int = 50 * 1024 * 1024

# v2-contracts.md §1: 定義ID文法（英大文字始まり・ハイフン区切り2セグメント以上）
DEF_ID_RE = re.compile(r"^[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+$")
DEF_ID_FIND_RE = re.compile(r"(?<![A-Za-z0-9_-])([A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+)(?![A-Za-z0-9_-])")

# 見出し・表の認識パターン（H1 もトレーサビリティ節の階層判定に含めるため 1..6 を捉える）
# CommonMark §4.2 の ATX 見出し規約に合わせ行頭 0〜3 半角空白および本文空見出し（`##`）を許容する
_HEADING_RE = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?)|[ \t]*)$")
# CommonMark §4.3: Setext 見出し下線（`===` = H1、`---` = H2）
_SETEXT_UNDERLINE_RE = re.compile(r"^ {0,3}(=+|-+)[ \t]*$")
# GFM §4.10: 表本体を終了させるブロック開始（ATX見出し・引用・テーマ区切り・リスト項目・HTMLブロック Type 1〜6）
_GFM_TABLE_BREAK_RE = re.compile(
    r"^ {0,3}(?:"
    r"#{1,6}(?:[ \t]|$)"
    r"|>"
    r"|(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})$"
    r"|(?:[-+*]|\d{1,9}[.)])(?:[ \t]|$)"
    r"|<!|<\?"
    r"|</?(?:pre|script|style|textarea|address|article|aside|base|basefont|blockquote|body|caption|center|col|colgroup|dd|details|dialog|dir|div|dl|dt|fieldset|figcaption|figure|footer|form|frame|frameset|h[1-6]|head|header|hr|html|iframe|legend|li|link|main|menu|menuitem|nav|noframes|ol|optgroup|option|p|param|search|section|summary|table|tbody|td|tfoot|th|thead|title|tr|track|ul)(?:[ \t/?>]|$)"
    r")",
    re.IGNORECASE,
)
_DELIMITER_CELL_RE = re.compile(r"^:?-+:?$")
# CommonMark §4.5 準拠: コードフェンスの字下げは 0〜3 個の半角空白のみ（4空白・タブはインデントコードブロック）
_FENCE_OPEN_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_MD_LINK_DEST_RE = re.compile(r"\]\([^)\n]*\)")
_MD_REF_DEF_RE = re.compile(r"^[ \t]{0,3}\[[^\]]+\]:[ \t]*\S+.*$")

_TRACE_SECTION_KEYWORDS: tuple[str, ...] = ("トレーサビリティ", "traceability", "トレース", "追跡性")
_DEF_TABLE_FORBIDDEN_KEYWORDS: tuple[str, ...] = ("対応", "上位", "参照")

# Layer 1 / Layer 2A（文脈非依存字句分離）/ Layer 2B（構文・プリプロセッサ・マクロ依存生範囲）言語拡張子分類
PYTHON_EXTS: frozenset[str] = frozenset({".py"})
_C_FAMILY_EXTS: frozenset[str] = frozenset({".java", ".go", ".css"})
_MARKUP_EXTS: frozenset[str] = frozenset({".xml", ".svg"})
# Layer 2B: 構文解析・ツリー構築・プリプロセッサ・マクロ・方言指定なしではコメント・引用境界が確定しない言語群（専用行マーカー＋LF正規化生テキストハッシュ）
_RAW_RANGE_EXTS: frozenset[str] = frozenset(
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

GENERIC_CODE_EXTS: frozenset[str] = (
    _C_FAMILY_EXTS | _MARKUP_EXTS | _RAW_RANGE_EXTS
)
DOC_EXTS: frozenset[str] = frozenset({".md"})

# `--@seihon-file:` や `<!--@seihon-start:` の直前ハイフンを許容するため英数字と `_` のみ否定後読みする
_ANCHOR_TAG_RE = re.compile(r"(?<![A-Za-z0-9_])@seihon(?:-(start|end|file))?[ \t]*:")
_ECMA_SCRIPT_EXTS: frozenset[str] = frozenset({".js", ".mjs", ".cjs", ".ts", ".jsx", ".tsx"})
_LAYER2A_HWS_CHARS: dict[str, str] = {
    ".java": " \t\f",
    ".go": " \t",
    ".css": " \t\f",
    ".xml": " \t",
    ".svg": " \t",
}
_LAYER2A_HWS_RE: dict[str, re.Pattern[str]] = {
    ext: re.compile(f"[{re.escape(chars)}]+")
    for ext, chars in _LAYER2A_HWS_CHARS.items()
}
_DEFAULT_HWS_RE = re.compile(r"[ \t]+")
_LAYER2A_WS_CHARS: dict[str, frozenset[str]] = {
    # 各言語の水平空白集合に物理改行 CR/LF を加えた完全空白集合（Java は §3.3 展開後に適用）
    ext: frozenset(chars + "\r\n")
    for ext, chars in _LAYER2A_HWS_CHARS.items()
}
_ECMA_WS_CLASS = r" \t\f\v\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000\ufeff"
_CS_WS_CLASS = r" \t\f\v\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000"
_RUST_WS_CLASS = r" \t\f\v\u200e\u200f"
_MARKER_WS_CLASS = _ECMA_WS_CLASS + r"\u200e\u200f"
_BARE_END_COMMENT_RE = re.compile(
    rf"^[{_MARKER_WS_CLASS}]*(?://+|#+|/\*+|--+|<!--)[{_MARKER_WS_CLASS}]*@seihon-end[{_MARKER_WS_CLASS}]*:?[{_MARKER_WS_CLASS}]*(?:\*+/|-->)?[{_MARKER_WS_CLASS}]*$"
)
_BARE_END_INNER_LINE_RE = re.compile(
    rf"^[{_MARKER_WS_CLASS}]*(?:\*+[{_MARKER_WS_CLASS}]*)?@seihon-end[{_MARKER_WS_CLASS}]*:?[{_MARKER_WS_CLASS}]*(?:\*+/|-->)?[{_MARKER_WS_CLASS}]*$"
)

# Python 3.12+ の分割 f-string トークンも含めて文字列領域として保護する
_PYTHON_STRING_TOKEN_TYPES: frozenset[int] = frozenset(
    t
    for t in (
        tokenize.STRING,
        getattr(tokenize, "FSTRING_START", None),
        getattr(tokenize, "FSTRING_MIDDLE", None),
        getattr(tokenize, "FSTRING_END", None),
    )
    if isinstance(t, int)
)

IMPACTING_CHANGE_TYPES: frozenset[str] = frozenset(
    {"added", "deleted", "content_changed", "link_changed", "unparseable"}
)
_SEVERITY_ORDER: dict[str, int] = {"error": 0, "warn": 1, "info": 2}


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_text(text: str) -> str:
    # Java の孤立サロゲート展開結果でも単射性を保ちつつ例外終了を防ぐため surrogatepass を使う
    return hashlib.sha256(text.encode("utf-8", errors="surrogatepass")).hexdigest()


def _diag(code: str, severity: str, message: str, **extra: Any) -> dict[str, Any]:
    d: dict[str, Any] = {"code": code, "severity": severity, **extra, "message": message}
    return d


def _compute_line_starts(src: str) -> list[int]:
    """LF・CRLF・単独 CR のすべてを行境界として 0 始まり文字オフセット表を構築する。"""
    starts: list[int] = [0]
    i, n = 0, len(src)
    while i < n:
        ch = src[i]
        if ch == "\r":
            i += 2 if (i + 1 < n and src[i + 1] == "\n") else 1
            starts.append(i)
        elif ch == "\n":
            i += 1
            starts.append(i)
        else:
            i += 1
    return starts


def _find_line_end(src: str, pos: int) -> int:
    i, n = pos, len(src)
    while i < n and src[i] not in ("\n", "\r"):
        i += 1
    return i


def _offset_to_line_col(line_starts: list[int], offset: int) -> tuple[int, int]:
    lo, hi = 0, len(line_starts) - 1
    while lo <= hi:
        mid = (lo + hi) // 2
        if line_starts[mid] <= offset:
            lo = mid + 1
        else:
            hi = mid - 1
    idx = max(0, hi)
    return idx + 1, offset - line_starts[idx]


def _line_span_offsets(
    src: str, line_starts: list[int], start_line: int, end_line: int
) -> tuple[int, int]:
    total_lines = max(1, len(line_starts) - (1 if src.endswith(("\n", "\r")) else 0))
    if start_line > end_line or start_line < 1 or start_line > total_lines:
        return 0, 0
    start_off = line_starts[start_line - 1]
    end_off = _find_line_end(src, line_starts[min(end_line - 1, len(line_starts) - 1)])
    return start_off, end_off


# ---------------------------------------------------------------------------
# 1. Markdown 解析（定義ID宣言と参照の厳密分離）
# ---------------------------------------------------------------------------


_MD_ASCII_PUNCT: frozenset[str] = frozenset(r"""!"#$%&'()*+,-./:;<=>?@[\]^_`{|}~""")


def _find_closing_code_span(line: str, start: int, tick_len: int) -> int:
    """CommonMark §6.1 に従い、同一行内で正確に `tick_len` 個連続する閉じバッククォート列の終端直後を返す（無ければ -1）。"""
    j, n = start, len(line)
    while j < n:
        if line[j] == "`":
            run_start = j
            while j < n and line[j] == "`":
                j += 1
            if j - run_start == tick_len:
                return j
            continue
        j += 1
    return -1


_MD_THEMATIC_BREAK_RE = re.compile(
    r"^ {0,3}(?:(?:-[ \t]*){3,}|(?:\*[ \t]*){3,}|(?:_[ \t]*){3,})$"
)
_MD_LIST_MARKER_RE = re.compile(r"^([-+*]|\d{1,9}[.)])(?:([ \t]+)(.*)|[ \t]*)$")
_MD_HTML_BLOCK_TYPE1_RE = re.compile(r"^ {0,3}<(?:pre|script|style|textarea)(?:[ \t>]|$)", re.IGNORECASE)
_MD_HTML_BLOCK_TYPE1_END_RE = re.compile(r"</(?:pre|script|style|textarea)>", re.IGNORECASE)
_MD_HTML_BLOCK_TYPE2_RE = re.compile(r"^ {0,3}<!--")
_MD_HTML_BLOCK_TYPE2_END_RE = re.compile(r"-->")
_MD_HTML_BLOCK_TYPE3_RE = re.compile(r"^ {0,3}<\?")
_MD_HTML_BLOCK_TYPE3_END_RE = re.compile(r"\?>")
_MD_HTML_BLOCK_TYPE4_RE = re.compile(r"^ {0,3}<![A-Za-z]")
_MD_HTML_BLOCK_TYPE4_END_RE = re.compile(r">")
_MD_HTML_BLOCK_TYPE5_RE = re.compile(r"^ {0,3}<!\[CDATA\[")
_MD_HTML_BLOCK_TYPE5_END_RE = re.compile(r"\]\]>")
_MD_HTML_BLOCK_TYPE6_RE = re.compile(
    r"^ {0,3}</?(?:address|article|aside|base|basefont|blockquote|body|caption|center|col|colgroup|dd|details|dialog|dir|div|dl|dt|fieldset|figcaption|figure|footer|form|frame|frameset|h[1-6]|head|header|hr|html|iframe|legend|li|link|main|menu|menuitem|nav|noframes|ol|optgroup|option|p|param|search|section|summary|table|tbody|td|tfoot|th|thead|title|tr|track|ul)(?:[ \t/>]|$)",
    re.IGNORECASE,
)
# CommonMark §4.6 Type 7: 段落を中断しない単一行完結の開始タグまたは閉じタグ
_MD_HTML_BLOCK_TYPE7_RE = re.compile(
    r"^ {0,3}(?:"
    r'<[A-Za-z][A-Za-z0-9-]*(?:[ \t]+[A-Za-z_:][A-Za-z0-9_.:-]*(?:[ \t]*=[ \t]*(?:[^ \t"\'=<>`]+|\'[^\']*\'|"[^"]*"))?)*[ \t]*/?>'
    r"|</[A-Za-z][A-Za-z0-9-]*[ \t]*>"
    r")[ \t]*$"
)
_MD_HTML_BLOCK_1_6_RE = re.compile(
    r"^ {0,3}(?:"
    r"<(?:pre|script|style|textarea)(?:[ \t>]|$)"
    r"|<!--"
    r"|<\?"
    r"|<![A-Za-z]"
    r"|<!\[CDATA\["
    r"|</?(?:address|article|aside|base|basefont|blockquote|body|caption|center|col|colgroup|dd|details|dialog|dir|div|dl|dt|fieldset|figcaption|figure|footer|form|frame|frameset|h[1-6]|head|header|hr|html|iframe|legend|li|link|main|menu|menuitem|nav|noframes|ol|optgroup|option|p|param|search|section|summary|table|tbody|td|tfoot|th|thead|title|tr|track|ul)(?:[ \t/>]|$)"
    r")",
    re.IGNORECASE,
)


def _match_md_html_block_start(
    norm_line: str, *, in_para: bool = False
) -> tuple[int, re.Pattern[str] | None] | None:
    """CommonMark §4.6 の HTML ブロック Type 1〜7 開始行なら `(type_no, end_re)` を返す。"""
    if _MD_HTML_BLOCK_TYPE1_RE.match(norm_line):
        return 1, _MD_HTML_BLOCK_TYPE1_END_RE
    if _MD_HTML_BLOCK_TYPE2_RE.match(norm_line):
        return 2, _MD_HTML_BLOCK_TYPE2_END_RE
    if _MD_HTML_BLOCK_TYPE3_RE.match(norm_line):
        return 3, _MD_HTML_BLOCK_TYPE3_END_RE
    if _MD_HTML_BLOCK_TYPE4_RE.match(norm_line):
        return 4, _MD_HTML_BLOCK_TYPE4_END_RE
    if _MD_HTML_BLOCK_TYPE5_RE.match(norm_line):
        return 5, _MD_HTML_BLOCK_TYPE5_END_RE
    if _MD_HTML_BLOCK_TYPE6_RE.match(norm_line):
        return 6, None
    if not in_para and _MD_HTML_BLOCK_TYPE7_RE.match(norm_line):
        return 7, None
    return None


def _is_valid_inline_html_comment_body(body: str) -> bool:
    """CommonMark §6.6 に従い、`<!--` と `-->` の間の本文が妥当なインライン HTML コメントかを判定する。"""
    if body.startswith(">") or body.startswith("->") or body.endswith("-"):
        return False
    return "--" not in body


def _mask_gfm_table_row_cells(work_line: str) -> tuple[str, list[str]]:
    """GFM §4.10 に従い、マスク前の原文から外枠パイプとセル境界を確定したうえで各セル内部だけをマスクする。"""
    raw_cells = _split_md_row(work_line)
    masked_cells: list[str] = []
    for cell in raw_cells:
        out: list[str] = []
        pos, n_cell = 0, len(cell)
        while pos < n_cell:
            ch = cell[pos]
            if ch == "\\" and pos + 1 < n_cell and cell[pos + 1] in _MD_ASCII_PUNCT:
                out.append(cell[pos : pos + 2])
                pos += 2
                continue
            if ch == "`":
                run_end = pos
                while run_end < n_cell and cell[run_end] == "`":
                    run_end += 1
                tick_len = run_end - pos
                close_end = _find_closing_code_span(cell, run_end, tick_len)
                if close_end != -1:
                    out.append(cell[pos:close_end])
                    pos = close_end
                else:
                    out.append(cell[pos:run_end])
                    pos = run_end
                continue
            if cell.startswith("](", pos):
                link_end = _consume_md_inline_link_tail(cell, pos)
                if link_end is not None:
                    out.append(cell[pos:link_end])
                    pos = link_end
                    continue
            if cell.startswith("<!--", pos):
                end_c = cell.find("-->", pos + 4)
                if end_c != -1 and _is_valid_inline_html_comment_body(cell[pos + 4 : end_c]):
                    out.append(" " * (end_c + 3 - pos))
                    pos = end_c + 3
                    continue
                out.append("<!--")
                pos += 4
                continue
            out.append(ch)
            pos += 1
        masked_cells.append("".join(out).strip())
    return "| " + " | ".join(masked_cells) + " |", masked_cells


def _is_gfm_table_start_at(
    lines: list[str],
    line_idx: int,
    norm_inner: str,
    containers: list[tuple[str, int, int]],
) -> bool:
    """GFM §4.10 に従い、line_idx が同一コンテナ内の表ヘッダ行（次行が列数一致の区切り行）かを判定する。"""
    if "|" not in norm_inner or line_idx + 1 >= len(lines):
        return False
    lead_h, _ = _expand_leading_ws_cols(norm_inner, 0)
    if lead_h > 3:
        return False
    matched, next_rem, next_col = _match_md_containers(lines[line_idx + 1], containers)
    if len(matched) != len(containers):
        return False
    lead_d, rest_d = _expand_leading_ws_cols(next_rem, next_col)
    if lead_d > 3:
        return False
    next_norm = (" " * lead_d) + rest_d
    if _GFM_TABLE_BREAK_RE.match(next_norm):
        return False
    header = _split_md_row(norm_inner)
    return _is_gfm_delimiter_row(next_norm, len(header))


def _has_closing_html_comment_in_paragraph(
    lines: list[str],
    start_line_idx: int,
    containers: list[tuple[str, int, int]] | None = None,
    first_line_body: str = "",
) -> bool:
    """CommonMark §6.6 に従い、同一段落の後続行に妥当な `-->` が存在する場合のみ複数行インラインコメントとして認める。"""
    if first_line_body.startswith(">") or first_line_body.startswith("->") or "--" in first_line_body:
        return False
    active = containers or []
    body_parts: list[str] = [first_line_body]
    for idx in range(start_line_idx, len(lines)):
        matched, rem, col = _match_md_containers(lines[idx], active)
        if _is_md_paragraph_interrupt(rem, col):
            return False
        if len(matched) == len(active):
            lc, rst = _expand_leading_ws_cols(rem, col)
            if lc <= 3 and _is_gfm_table_start_at(lines, idx, (" " * lc) + rst, active):
                return False
        end_pos = rem.find("-->")
        if end_pos != -1:
            body_parts.append(rem[:end_pos])
            return _is_valid_inline_html_comment_body("\n".join(body_parts))
        if "--" in rem:
            return False
        body_parts.append(rem)
    return False


def _consume_md_inline_link_tail(line: str, pos: int) -> int | None:
    """`line[pos:]` がインラインリンクの `](dest "title")` なら閉じ `)` の直後位置を返す（タイトル内の `<!--` を保護）。"""
    n = len(line)
    if not line.startswith("](", pos):
        return None
    j = pos + 2
    while j < n and line[j] in (" ", "\t"):
        j += 1
    if j >= n:
        return None
    if line[j] == ")":
        return j + 1
    if line[j] == "<":
        j += 1
        while j < n:
            if line[j] == "\\" and j + 1 < n:
                j += 2
                continue
            if line[j] == ">":
                j += 1
                break
            if line[j] == "<":
                return None
            j += 1
        else:
            return None
    else:
        depth = 0
        while j < n:
            ch = line[j]
            if ch in (" ", "\t"):
                break
            if ch == "\\" and j + 1 < n:
                j += 2
                continue
            if ch == "(":
                depth += 1
            elif ch == ")":
                if depth == 0:
                    return j + 1
                depth -= 1
            j += 1
        if depth != 0:
            return None
    while j < n and line[j] in (" ", "\t"):
        j += 1
    if j < n and line[j] == ")":
        return j + 1
    if j < n and line[j] in ('"', "'", "("):
        closer = ")" if line[j] == "(" else line[j]
        j += 1
        while j < n:
            if line[j] == "\\" and j + 1 < n:
                j += 2
                continue
            if closer == ")" and line[j] == "(":
                return None
            if line[j] == closer:
                j += 1
                break
            j += 1
        else:
            return None
        while j < n and line[j] in (" ", "\t"):
            j += 1
        if j < n and line[j] == ")":
            return j + 1
    return None


def _expand_leading_ws_cols(text: str, start_col: int) -> tuple[int, str]:
    """先頭の半角空白・タブを CommonMark §2.2 の4桁タブ境界で桁数換算し、(桁数, 空白除去後文字列) を返す。"""
    col = start_col
    idx = 0
    n = len(text)
    while idx < n:
        ch = text[idx]
        if ch == " ":
            col += 1
            idx += 1
        elif ch == "\t":
            col += 4 - (col % 4)
            idx += 1
        else:
            break
    return col - start_col, text[idx:]


def _strip_md_columns(text: str, need_cols: int, start_col: int) -> tuple[str | None, int]:
    """CommonMark §2.2 のタブ展開（4桁境界）に従い、先頭空白から need_cols 桁を消費して残文字列を返す。"""
    col = start_col
    target = start_col + need_cols
    idx = 0
    n = len(text)
    while idx < n and col < target:
        ch = text[idx]
        if ch == " ":
            col += 1
            idx += 1
        elif ch == "\t":
            tab_stop = col + (4 - (col % 4))
            idx += 1
            if tab_stop >= target:
                rem_spaces = tab_stop - target
                return (" " * rem_spaces) + text[idx:], target
            col = tab_stop
        else:
            return None, start_col
    if col < target:
        return None, start_col
    return text[idx:], col


def _match_md_containers(
    line: str, containers: list[tuple[str, int, int]]
) -> tuple[list[tuple[str, int, int]], str, int]:
    """開いている CommonMark コンテナ（引用 `>`・リスト項目）を先頭から照合し、(継続コンテナ, 残文字列, 現在桁) を返す。"""
    matched: list[tuple[str, int, int]] = []
    rem = line
    col = 0
    for kind, width, cid in containers:
        if kind == "quote":
            lead_cols, rest = _expand_leading_ws_cols(rem, col)
            if lead_cols <= 3 and rest.startswith(">"):
                rem = rest[1:]
                col = col + lead_cols + 1
                if rem.startswith(" "):
                    rem = rem[1:]
                    col += 1
                elif rem.startswith("\t"):
                    tab_stop = col + (4 - (col % 4))
                    rem = (" " * (tab_stop - (col + 1))) + rem[1:]
                    col += 1
                matched.append((kind, width, cid))
                continue
            break
        # kind == "list"
        if rem.strip(" \t") == "":
            # CommonMark §5.2: 空行はリスト項目コンテナを閉じない
            matched.append((kind, width, cid))
            rem = ""
            continue
        stripped, next_col = _strip_md_columns(rem, width, col)
        if stripped is not None:
            matched.append((kind, width, cid))
            rem = stripped
            col = next_col
            continue
        break
    return matched, rem, col


def _open_md_containers(
    rem: str,
    col: int,
    containers: list[tuple[str, int, int]],
    next_cid: int,
    *,
    in_para: bool = False,
) -> tuple[list[tuple[str, int, int]], str, int, int]:
    """現在行の残文字列先頭から新しく開く引用・リストコンテナを CommonMark §5.1/§5.2 準拠で積む。"""
    cur_containers = list(containers)
    local_in_para = in_para
    while rem:
        lead_cols, rest = _expand_leading_ws_cols(rem, col)
        if lead_cols > 3 or not rest:
            break
        # 1. 引用ブロック `>`
        if rest.startswith(">"):
            rem = rest[1:]
            col = col + lead_cols + 1
            if rem.startswith(" "):
                rem = rem[1:]
                col += 1
            elif rem.startswith("\t"):
                tab_stop = col + (4 - (col % 4))
                rem = (" " * (tab_stop - (col + 1))) + rem[1:]
                col += 1
            cur_containers.append(("quote", 0, next_cid))
            next_cid += 1
            local_in_para = False
            continue

        # 2. 段落継続中は Setext 下線（`-` 等）を優先し、水平線および中断不可リスト項目を除外する
        norm_check = (" " * lead_cols) + rest
        if local_in_para and _SETEXT_UNDERLINE_RE.match(norm_check):
            break
        if _MD_THEMATIC_BREAK_RE.match(norm_check):
            break
        m_list = _MD_LIST_MARKER_RE.match(rest)
        if not m_list:
            break
        marker, sep_ws, after = (
            m_list.group(1),
            m_list.group(2) or "",
            m_list.group(3) or "",
        )
        if local_in_para:
            # CommonMark §5.2: 段落中断できるリストは非空かつ箇条書きまたは `1.`/`1)` のみ
            if not sep_ws or after.strip(" \t") == "":
                break
            if marker not in ("-", "+", "*", "1.", "1)"):
                break
        marker_end_col = col + lead_cols + len(marker)
        if not sep_ws or after.strip(" \t") == "":
            width = lead_cols + len(marker) + 1
            cur_containers.append(("list", width, next_cid))
            next_cid += 1
            rem = ""
            col = marker_end_col + 1
            break
        ws_col = marker_end_col
        for ch in sep_ws:
            ws_col = ws_col + (4 - (ws_col % 4)) if ch == "\t" else ws_col + 1
        ws_width = ws_col - marker_end_col
        if ws_width >= 5:
            # CommonMark §5.2: 5桁以上の空白はインデントコード開始のため 1 桁のみ消費し残空白を本文へ残す
            width = lead_cols + len(marker) + 1
            rem = (" " * (ws_width - 1)) + after
            col = marker_end_col + 1
        else:
            width = lead_cols + len(marker) + ws_width
            rem = after
            col = ws_col
        cur_containers.append(("list", width, next_cid))
        next_cid += 1
        local_in_para = False
    return cur_containers, rem, col, next_cid


def _is_md_paragraph_interrupt(rem: str, col: int) -> bool:
    """CommonMark 準拠で、段落を中断するブロック要素の開始行かを判定する。"""
    if rem.strip(" \t") == "":
        return True
    lead_cols, rest = _expand_leading_ws_cols(rem, col)
    if lead_cols > 3:
        return False
    norm = (" " * lead_cols) + rest
    if rest.startswith(">"):
        return True
    if _HEADING_RE.match(norm) or _MD_THEMATIC_BREAK_RE.match(norm) or _SETEXT_UNDERLINE_RE.match(norm):
        return True
    if _MD_HTML_BLOCK_1_6_RE.match(norm):
        return True
    m_f = _FENCE_OPEN_RE.match(norm)
    if m_f and not (m_f.group(1)[0] == "`" and "`" in m_f.group(2)):
        return True
    m_list = _MD_LIST_MARKER_RE.match(rest)
    if m_list:
        marker, sep_ws, after = m_list.group(1), m_list.group(2) or "", m_list.group(3) or ""
        # CommonMark §5.2: 段落を中断できるリスト項目は非空で、番号付きは 1. / 1) に限る
        if sep_ws and after.strip(" \t") != "":
            if marker in ("-", "+", "*") or marker in ("1.", "1)"):
                return True
    return False


def _has_closing_code_span_in_paragraph(
    lines: list[str],
    start_line_idx: int,
    tick_len: int,
    containers: list[tuple[str, int, int]] | None = None,
) -> bool:
    """CommonMark §6.1 に従い、同一段落の後続行に一致する閉じバッククォート列が存在するかを先読み確認する。"""
    active = containers or []
    for idx in range(start_line_idx, len(lines)):
        ln = lines[idx]
        matched, rem, col = _match_md_containers(ln, active)
        if _is_md_paragraph_interrupt(rem, col):
            return False
        if len(matched) == len(active):
            lc, rst = _expand_leading_ws_cols(rem, col)
            if lc <= 3 and _is_gfm_table_start_at(lines, idx, (" " * lc) + rst, active):
                return False
        if _find_closing_code_span(rem, 0, tick_len) != -1:
            return True
    return False


def _try_consume_link_ref_in_mask(
    lines: list[str],
    start_idx: int,
    norm_first: str,
    containers: list[tuple[str, int, int]],
) -> int:
    """マスク段階で段落先頭の CommonMark §4.7 リンク参照定義を同一コンテナ内に限って先読み消費し、消費行数（0なら非該当）を返す。"""
    if not re.match(r"^ {0,3}\[", norm_first):
        return 0
    slice_lines: list[str] = [norm_first]
    for probe in range(start_idx + 1, len(lines)):
        matched, rem, col = _match_md_containers(lines[probe], containers)
        if len(matched) < len(containers):
            break
        if rem.strip(" \t") == "":
            break
        lc, rst = _expand_leading_ws_cols(rem, col)
        slice_lines.append((" " * lc) + rst)
    consumed = _consume_md_link_ref_def(slice_lines, 0)
    return consumed if consumed > 0 else 0


def _mask_markdown_non_prose_with_containers(
    md_text: str,
) -> list[tuple[str, tuple[int, ...], bool, str, list[str] | None]]:
    """コードフェンス・HTMLブロック・リンク参照定義・HTMLコメントを除去し、(行, コンテナID列, 段落内マスク継続か, GFM表役割, 確定済み表セル列) を返す。"""
    lines = md_text.split("\n")
    out_rows: list[tuple[str, tuple[int, ...], bool, str, list[str] | None]] = []
    containers: list[tuple[str, int, int]] = []
    next_cid = 1
    in_para = False
    fence_char: str | None = None
    fence_len = 0
    fence_containers: list[tuple[str, int, int]] = []
    html_block_type: int | None = None
    html_block_end_re: re.Pattern[str] | None = None
    html_block_containers: list[tuple[str, int, int]] = []
    in_comment = False
    comment_containers: list[tuple[str, int, int]] = []
    in_table = False
    table_expect_delim = False
    table_containers: list[tuple[str, int, int]] = []
    code_span_ticks = 0
    skip_until_idx = -1

    for line_idx, line in enumerate(lines):
        if line_idx <= skip_until_idx:
            out_rows.append(("", tuple(c[2] for c in containers), False, "", None))
            continue

        if fence_char is not None:
            matched, inner, col = _match_md_containers(line, fence_containers)
            if len(matched) == len(fence_containers):
                lead_cols, rest = _expand_leading_ws_cols(inner, col)
                # CommonMark §4.5/§2.2: コンテナ内の閉じフェンスはタブ展開後 0〜3 桁空白 + 同記号 fence_len 個以上 + 末尾空白のみ
                if lead_cols <= 3 and re.match(rf"^{re.escape(fence_char)}{{{fence_len},}}[ \t]*$", rest):
                    fence_char, fence_len = None, 0
                    containers = list(fence_containers)
                    fence_containers = []
                out_rows.append(("", tuple(c[2] for c in matched), False, "", None))
                continue
            # コンテナ脱出（CommonMark §5.1/§5.2）により内側のコードフェンスも自動的に閉じる
            fence_char, fence_len = None, 0
            containers = matched
            fence_containers = []
            in_para = False

        if html_block_type is not None:
            matched, inner, _ = _match_md_containers(line, html_block_containers)
            if len(matched) == len(html_block_containers):
                if html_block_type in (6, 7) and inner.strip(" \t") == "":
                    # CommonMark §4.6 Type 6・7: 空行で HTML ブロック終了
                    html_block_type = None
                    html_block_end_re = None
                    containers = list(html_block_containers)
                    html_block_containers = []
                    out_rows.append(("", tuple(c[2] for c in matched), False, "", None))
                    continue
                if html_block_end_re is not None and html_block_end_re.search(inner):
                    html_block_type = None
                    html_block_end_re = None
                    containers = list(html_block_containers)
                    html_block_containers = []
                out_rows.append(("", tuple(c[2] for c in matched), False, "", None))
                continue
            # コンテナ脱出（CommonMark §5.1/§5.2）により内側の HTML ブロックも自動的に閉じる
            html_block_type = None
            html_block_end_re = None
            containers = matched
            html_block_containers = []
            in_para = False

        if in_table:
            matched, inner, col = _match_md_containers(line, table_containers)
            if len(matched) < len(table_containers):
                in_table = False
                table_expect_delim = False
                containers = matched
                table_containers = []
                in_para = False
            elif table_expect_delim:
                lead_cols, rest = _expand_leading_ws_cols(inner, col)
                norm_inner = (" " * lead_cols) + rest
                table_expect_delim = False
                containers = list(table_containers)
                out_rows.append((norm_inner, tuple(c[2] for c in table_containers), False, "delim", None))
                continue
            else:
                lead_cols, rest = _expand_leading_ws_cols(inner, col)
                norm_inner = (" " * lead_cols) + rest
                m_tf = _FENCE_OPEN_RE.match(norm_inner) if lead_cols <= 3 else None
                is_table_fence = bool(m_tf and not (m_tf.group(1)[0] == "`" and "`" in m_tf.group(2)))
                if inner.strip(" \t") == "" or lead_cols >= 4 or is_table_fence or _GFM_TABLE_BREAK_RE.match(norm_inner):
                    in_table = False
                    containers = list(table_containers)
                    table_containers = []
                    in_para = False
                else:
                    containers = list(table_containers)
                    masked_row, masked_cells = _mask_gfm_table_row_cells(norm_inner)
                    out_rows.append((masked_row, tuple(c[2] for c in table_containers), False, "body", masked_cells))
                    continue

        comment_tail_inline = False
        if in_comment:
            matched, inner, col = _match_md_containers(line, comment_containers)
            comment_lazy = (
                len(matched) < len(comment_containers)
                and inner.strip(" \t") != ""
                and not _is_md_paragraph_interrupt(inner, col)
            )
            if (len(matched) < len(comment_containers) and not comment_lazy) or inner.strip(" \t") == "":
                in_comment = False
                containers = matched
                comment_containers = []
                in_para = False
            else:
                active_sig = tuple(c[2] for c in comment_containers)
                end_idx = inner.find("-->")
                if end_idx == -1:
                    # 段落内インラインコメント継続行: 実空行と区別し直後の Setext 下線を成立させる
                    out_rows.append(("", active_sig, True, "", None))
                    continue
                in_comment = False
                containers = list(comment_containers)
                comment_containers = []
                tail = inner[end_idx + 3 :]
                if not tail.strip():
                    out_rows.append(("", active_sig, True, "", None))
                    continue
                # インラインコメント終了後の残余は同一段落の継続文であり、独立フェンス・見出し開始として再解釈させない
                comment_tail_inline = True
                cur_sig = active_sig
                work_line = "    " + tail.lstrip(" \t")
                in_para = True

        if comment_tail_inline:
            pass
        elif code_span_ticks == 0:
            matched, inner, col = _match_md_containers(line, containers)
            is_lazy = False
            if (
                len(matched) < len(containers)
                and in_para
                and inner.strip(" \t") != ""
                and not _is_md_paragraph_interrupt(inner, col)
            ):
                # CommonMark §5.1/§5.2: 段落内の字下げ省略継続行では親リスト・引用コンテナを維持する
                is_lazy = True
            else:
                containers = matched

            if not is_lazy:
                prev_sig = tuple(c[2] for c in containers)
                containers, inner, col, next_cid = _open_md_containers(
                    inner, col, containers, next_cid, in_para=in_para
                )
                if tuple(c[2] for c in containers) != prev_sig:
                    in_para = False

            cur_sig = tuple(c[2] for c in containers)
            if inner.strip(" \t") == "":
                in_para = False
                out_rows.append(("", cur_sig, False, "", None))
                continue

            lead_cols, rest = _expand_leading_ws_cols(inner, col)
            norm_inner = (" " * lead_cols) + rest
            if lead_cols >= 4 and not in_para:
                # CommonMark §4.4: 段落外の4桁字下げ行はインデントコードブロックのため `<!--` 等を解釈せず空白化する
                in_para = False
                out_rows.append(("", cur_sig, False, "", None))
                continue

            if lead_cols <= 3:
                m_fence = _FENCE_OPEN_RE.match(norm_inner)
                if m_fence:
                    marker, info = m_fence.group(1), m_fence.group(2)
                    # CommonMark §4.5: バッククォートフェンスの info string にバッククォートが含まれる場合はコードスパンでありフェンスではない
                    if not (marker[0] == "`" and "`" in info):
                        fence_char, fence_len = marker[0], len(marker)
                        fence_containers = list(containers)
                        in_para = False
                        out_rows.append(("", cur_sig, False, "", None))
                        continue
                if (
                    not is_lazy
                    and not _HEADING_RE.match(norm_inner)
                    and not _MD_THEMATIC_BREAK_RE.match(norm_inner)
                    and not (in_para and _SETEXT_UNDERLINE_RE.match(norm_inner))
                    and _is_gfm_table_start_at(lines, line_idx, norm_inner, containers)
                ):
                    # GFM §4.10: `<!-- memo --> | ID` 等の先頭コメント表見出しを HTML ブロックより先に表として確定する
                    in_table = True
                    table_expect_delim = True
                    table_containers = list(containers)
                    in_para = False
                    masked_row, masked_cells = _mask_gfm_table_row_cells(norm_inner)
                    out_rows.append((masked_row, cur_sig, False, "header", masked_cells))
                    continue
                html_start = _match_md_html_block_start(norm_inner, in_para=in_para)
                if html_start is not None:
                    h_type, h_end_re = html_start
                    in_para = False
                    # 開始行自身に終了記号があれば1行完結、無ければ複数行 HTML ブロックへ遷移する
                    if h_end_re is None or not h_end_re.search(norm_inner):
                        html_block_type = h_type
                        html_block_end_re = h_end_re
                        html_block_containers = list(containers)
                    out_rows.append(("", cur_sig, False, "", None))
                    continue
                if not in_para:
                    # CommonMark §4.7: 段落先頭のリンク参照定義は段落を構成しないため、直後の Type 7 HTML ブロック開始を妨げない
                    ref_span = _try_consume_link_ref_in_mask(lines, line_idx, norm_inner, containers)
                    if ref_span > 0:
                        in_para = False
                        skip_until_idx = line_idx + ref_span - 1
                        out_rows.append(("", cur_sig, False, "", None))
                        continue

            if (
                _HEADING_RE.match(norm_inner)
                or _MD_THEMATIC_BREAK_RE.match(norm_inner)
                or (in_para and _SETEXT_UNDERLINE_RE.match(norm_inner))
            ):
                in_para = False
            else:
                in_para = True
            work_line = norm_inner
        else:
            matched, inner, col = _match_md_containers(line, containers)
            cur_sig = tuple(c[2] for c in containers)
            work_line = inner

        buf: list[str] = []
        pos, n_line = 0, len(work_line)
        if code_span_ticks > 0:
            close_end = _find_closing_code_span(work_line, 0, code_span_ticks)
            if close_end == -1:
                out_rows.append((work_line, cur_sig, False, "", None))
                continue
            buf.append(work_line[:close_end])
            pos = close_end
            code_span_ticks = 0

        while pos < n_line:
            ch = work_line[pos]
            if ch == "\\" and pos + 1 < n_line and work_line[pos + 1] in _MD_ASCII_PUNCT:
                buf.append(work_line[pos : pos + 2])
                pos += 2
                continue
            if ch == "`":
                run_end = pos
                while run_end < n_line and work_line[run_end] == "`":
                    run_end += 1
                tick_len = run_end - pos
                close_end = _find_closing_code_span(work_line, run_end, tick_len)
                if close_end != -1:
                    buf.append(work_line[pos:close_end])
                    pos = close_end
                elif in_para and _has_closing_code_span_in_paragraph(lines, line_idx + 1, tick_len, containers):
                    # 同一段落内で次行以降に閉じる複数行コードスパン（ATX見出し等の単一行ブロックでは越境させない）
                    buf.append(work_line[pos:])
                    code_span_ticks = tick_len
                    break
                else:
                    buf.append(work_line[pos:run_end])
                    pos = run_end
                continue
            if work_line.startswith("](", pos):
                link_end = _consume_md_inline_link_tail(work_line, pos)
                if link_end is not None:
                    buf.append(work_line[pos:link_end])
                    pos = link_end
                    continue
            if work_line.startswith("<!--", pos):
                end_c = work_line.find("-->", pos + 4)
                if end_c != -1:
                    if _is_valid_inline_html_comment_body(work_line[pos + 4 : end_c]):
                        buf.append(" " * (end_c + 3 - pos))
                        pos = end_c + 3
                        continue
                    buf.append("<!--")
                    pos += 4
                    continue
                if in_para and _has_closing_html_comment_in_paragraph(
                    lines, line_idx + 1, containers, work_line[pos + 4 :]
                ):
                    in_comment = True
                    comment_containers = list(containers)
                    break
                buf.append("<!--")
                pos += 4
                continue
            buf.append(ch)
            pos += 1
        out_rows.append(("".join(buf), cur_sig, False, "", None))

    return out_rows


def _mask_markdown_non_prose(md_text: str) -> str:
    """コードフェンスと HTML コメントを除去した行配列を改行連結して返す。"""
    return "\n".join(row[0] for row in _mask_markdown_non_prose_with_containers(md_text))

def _split_physical_lines(src: str) -> list[str]:
    """CRLF / LF / CR のみを物理改行として分割する（U+2028・U+2029・フォームフィード等で誤分割しない）。"""
    if not src:
        return []
    norm = src.replace("\r\n", "\n").replace("\r", "\n")
    if norm.endswith("\n"):
        norm = norm[:-1]
    return norm.split("\n")


def _split_md_row(line: str) -> list[str]:
    """GFM §4.10 に従い、左右の外枠パイプを独立に除去してセル分割する。"""
    stripped = line.strip()
    parts: list[str] = []
    buf: list[str] = []
    i = 0
    n = len(stripped)
    while i < n:
        ch = stripped[i]
        if ch == "\\" and i + 1 < n and stripped[i + 1] == "\\":
            buf.append("\\\\")
            i += 2
            continue
        if ch == "\\" and i + 1 < n and stripped[i + 1] == "|":
            buf.append("|")
            i += 2
            continue
        if ch == "|":
            parts.append("".join(buf))
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    parts.append("".join(buf))

    if stripped.startswith("|") and parts:
        parts = parts[1:]
    # 末尾パイプが非エスケープ（直前の連続バックスラッシュが偶数個）なら左端パイプ有無によらず外枠として除去する
    if stripped.endswith("|") and parts:
        bs = 0
        k = n - 2
        while k >= 0 and stripped[k] == "\\":
            bs += 1
            k -= 1
        if bs % 2 == 0:
            parts = parts[:-1]
    return [p.strip() for p in parts]


def _unwrap_single_token(cell: str) -> str:
    s = cell.strip()
    if len(s) >= 2 and ((s[0] == "`" and s[-1] == "`") or (s[0] == "[" and s[-1] == "]")):
        inner = s[1:-1].strip()
        if "`" not in inner and "[" not in inner and "]" not in inner:
            return inner
    return s


def _extract_heading_declaration(title: str) -> tuple[str | None, str]:
    """見出し先頭の定義ID宣言を抽出し、`REQ-01-lower` 等の部分一致誤宣言を防ぐ。"""
    s = title.strip()
    if not s:
        return None, ""
    if s[0] in ("`", "["):
        closer = "`" if s[0] == "`" else "]"
        close_idx = s.find(closer, 1)
        if close_idx > 1:
            token, rest = s[1:close_idx].strip(), s[close_idx + 1 :]
            if DEF_ID_RE.fullmatch(token) and (rest == "" or not re.match(r"^[A-Za-z0-9_-]", rest)):
                return token, rest

    m_bare = re.match(r"^([A-Za-z0-9_-]+)(.*)$", s)
    if m_bare:
        token, rest = m_bare.group(1), m_bare.group(2)
        # 参照抽出（DEF_ID_FIND_RE）と同一のトークン境界（[A-Za-z0-9_-] 以外で区切り）を適用する
        if DEF_ID_RE.fullmatch(token):
            return token, rest
    return None, s


def _is_definition_table_header(first_col: str) -> bool:
    lowered = first_col.strip().lower()
    if any(bad in lowered for bad in _DEF_TABLE_FORBIDDEN_KEYWORDS):
        return False
    return ("id" in lowered) or ("番号" in lowered)


def _find_ids_in_prose_fragment(text: str) -> list[str]:
    cleaned = _MD_LINK_DEST_RE.sub("]()", text)
    return [m.group(1) for m in DEF_ID_FIND_RE.finditer(cleaned)]


def _is_gfm_delimiter_row(line: str, expected_cols: int) -> bool:
    """GFM §4.10 に従い、ヘッダ直後の区切り行（各セルが1個以上のハイフンかつ列数一致）かを判定する。"""
    if "|" not in line or expected_cols <= 0:
        return False
    cells = _split_md_row(line)
    if len(cells) != expected_cols:
        return False
    return all(bool(_DELIMITER_CELL_RE.fullmatch(c)) for c in cells)


def _is_gfm_table_break_line(line: str) -> bool:
    """GFM §4.10 に従い、空行または別ブロック構造の開始で表本体が終了するかを判定する。"""
    return (not line.strip()) or bool(_GFM_TABLE_BREAK_RE.match(line))


def _consume_md_link_ref_def(
    lines: list[str],
    start_idx: int,
    c_sigs: list[tuple[int, ...]] | None = None,
) -> int:
    """CommonMark §4.7 のリンク参照定義（単一行・複数行）を同一コンテナ・同一段落内に限って消費し、次行インデックスを返す。"""
    n = len(lines)
    if start_idx >= n:
        return start_idx
    m_open = re.match(r"^ {0,3}\[", lines[start_idx])
    if m_open is None:
        return start_idx

    base_csig = c_sigs[start_idx] if c_sigs is not None else None

    def _can_continue_line(line_idx: int) -> bool:
        if line_idx >= n:
            return False
        if base_csig is not None and c_sigs is not None and c_sigs[line_idx] != base_csig:
            return False
        ln_chk = lines[line_idx]
        if not ln_chk.strip():
            return False
        if _is_md_paragraph_interrupt(ln_chk, 0):
            return False
        return True

    idx = start_idx
    pos = m_open.end()
    label_chars: list[str] = []
    closed_label = False
    while idx < n:
        ln = lines[idx]
        if idx > start_idx and not _can_continue_line(idx):
            return start_idx
        while pos < len(ln):
            ch = ln[pos]
            if ch == "\\" and pos + 1 < len(ln):
                label_chars.append(ln[pos : pos + 2])
                pos += 2
                continue
            if ch == "[":
                return start_idx
            if ch == "]":
                closed_label = True
                pos += 1
                break
            label_chars.append(ch)
            pos += 1
        if closed_label:
            break
        label_chars.append("\n")
        idx += 1
        pos = 0
    if not closed_label or not "".join(label_chars).strip():
        return start_idx

    ln = lines[idx]
    if pos >= len(ln) or ln[pos] != ":":
        return start_idx
    pos += 1

    while pos < len(ln) and ln[pos] in (" ", "\t"):
        pos += 1
    if pos >= len(ln):
        idx += 1
        if not _can_continue_line(idx):
            return start_idx
        ln = lines[idx]
        pos = 0
        while pos < len(ln) and ln[pos] in (" ", "\t"):
            pos += 1
    if pos >= len(ln):
        return start_idx

    if ln[pos] == "<":
        pos += 1
        closed_dest = False
        while pos < len(ln):
            ch = ln[pos]
            if ch == "\\" and pos + 1 < len(ln):
                pos += 2
                continue
            if ch == "<":
                return start_idx
            if ch == ">":
                closed_dest = True
                pos += 1
                break
            pos += 1
        if not closed_dest:
            return start_idx
    else:
        dest_start = pos
        paren_depth = 0
        while pos < len(ln):
            ch = ln[pos]
            if ch in (" ", "\t") or ord(ch) < 0x20 or ord(ch) == 0x7F:
                break
            if ch == "\\" and pos + 1 < len(ln):
                pos += 2
                continue
            if ch == "(":
                paren_depth += 1
                if paren_depth > 32:
                    return start_idx
            elif ch == ")":
                if paren_depth == 0:
                    return start_idx
                paren_depth -= 1
            pos += 1
        if pos == dest_start or paren_depth != 0:
            return start_idx

    dest_line_idx = idx
    ws_before_title = 0
    while pos < len(ln) and ln[pos] in (" ", "\t"):
        pos += 1
        ws_before_title += 1

    def _try_consume_title(t_idx: int, t_pos: int) -> int | None:
        t_ln = lines[t_idx]
        if t_pos >= len(t_ln) or t_ln[t_pos] not in ('"', "'", "("):
            return None
        closer = ")" if t_ln[t_pos] == "(" else t_ln[t_pos]
        t_pos += 1
        while t_idx < n:
            cur = lines[t_idx]
            if t_idx > dest_line_idx and not _can_continue_line(t_idx):
                return None
            while t_pos < len(cur):
                ch = cur[t_pos]
                if ch == "\\" and t_pos + 1 < len(cur):
                    t_pos += 2
                    continue
                if closer == ")" and ch == "(":
                    return None
                if ch == closer:
                    t_pos += 1
                    if cur[t_pos:].strip(" \t") != "":
                        return None
                    return t_idx + 1
                t_pos += 1
            t_idx += 1
            t_pos = 0
        return None

    if pos < len(ln):
        if ws_before_title == 0:
            return start_idx
        after_title = _try_consume_title(idx, pos)
        return start_idx if after_title is None else after_title

    next_idx = dest_line_idx + 1
    if _can_continue_line(next_idx):
        nl = lines[next_idx]
        npos = 0
        while npos < len(nl) and nl[npos] in (" ", "\t"):
            npos += 1
        after_title = _try_consume_title(next_idx, npos)
        if after_title is not None:
            return after_title
    return next_idx


def _normalize_atx_title(raw_title: str | None) -> str:
    """CommonMark §4.2 に従い、ATX 見出しの末尾閉じ `#` シーケンスと前後空白を除去する。"""
    s = (raw_title or "").strip()
    if not s:
        return ""
    return re.sub(r"(?:^|[ \t]+)#+[ \t]*$", "", s).strip()


def extract_doc_ids(md_text: str, rel_path: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Markdown 文書から定義IDの宣言一覧と参照一覧を決定論順で抽出する。"""
    masked_rows = _mask_markdown_non_prose_with_containers(md_text)
    lines = [row[0] for row in masked_rows]
    c_sigs = [row[1] for row in masked_rows]
    para_cont_flags = [row[2] for row in masked_rows]
    table_roles = [row[3] for row in masked_rows]
    table_cells_list = [row[4] for row in masked_rows]
    n = len(lines)
    declarations: list[dict[str, Any]] = []
    references: list[dict[str, Any]] = []
    trace_section_level: int | None = None
    trace_section_csig: tuple[int, ...] | None = None
    para_lines: list[tuple[int, str]] = []
    para_csig: tuple[int, ...] | None = None
    i = 0

    def _flush_paragraph() -> None:
        nonlocal para_csig
        if not para_lines:
            para_csig = None
            return
        for p_lineno, p_line in para_lines:
            for ref_id in _find_ids_in_prose_fragment(p_line):
                references.append({"id": ref_id, "path": rel_path, "line": p_lineno, "kind": "prose"})
        para_lines.clear()
        para_csig = None

    def _record_heading(level: int, title: str, lineno: int, csig: tuple[int, ...]) -> None:
        nonlocal trace_section_level, trace_section_csig
        lower_title = title.lower()
        if trace_section_level is not None and csig == trace_section_csig and level <= trace_section_level:
            trace_section_level = None
            trace_section_csig = None
        if trace_section_level is None and any(kw in lower_title for kw in _TRACE_SECTION_KEYWORDS):
            trace_section_level = level
            trace_section_csig = csig

        ref_fragment = title
        if level >= 2:
            decl_id, rest = _extract_heading_declaration(title)
            if decl_id is not None:
                declarations.append({"id": decl_id, "path": rel_path, "line": lineno, "kind": "heading"})
                ref_fragment = rest
        for ref_id in _find_ids_in_prose_fragment(ref_fragment):
            references.append({"id": ref_id, "path": rel_path, "line": lineno, "kind": "heading_ref"})

    while i < n:
        line, lineno, csig = lines[i], i + 1, c_sigs[i]

        if trace_section_csig is not None and csig[: len(trace_section_csig)] != trace_section_csig:
            trace_section_level = None
            trace_section_csig = None

        if para_lines and csig != para_csig:
            _flush_paragraph()

        # CommonMark §4.3: 同一コンテナ内の段落行直後に Setext 下線（=== / ---）が来れば H1 / H2 見出しとして確定する
        if para_lines:
            m_setext = _SETEXT_UNDERLINE_RE.match(line)
            if m_setext:
                level = 1 if m_setext.group(1)[0] == "=" else 2
                first_lineno = para_lines[0][0]
                joined_title = " ".join(ln.strip() for _, ln in para_lines).strip()
                para_lines.clear()
                para_csig = None
                _record_heading(level, joined_title, first_lineno, csig)
                i += 1
                continue

        if not line.strip():
            if para_cont_flags[i] and para_lines:
                # インラインコメントのマスクで空になった段落継続行では段落を切らず Setext 判定へつなぐ
                i += 1
                continue
            _flush_paragraph()
            i += 1
            continue

        m_head = _HEADING_RE.match(line)
        if m_head:
            _flush_paragraph()
            level = len(m_head.group(1))
            title = _normalize_atx_title(m_head.group(2))
            _record_heading(level, title, lineno, csig)
            i += 1
            continue

        if table_roles[i] == "header" and i + 1 < n and table_roles[i + 1] == "delim":
            header = table_cells_list[i] if table_cells_list[i] is not None else _split_md_row(line)
            _flush_paragraph()
            is_def_table = trace_section_level is None and bool(header) and _is_definition_table_header(header[0])
            header_kind = "trace_table" if trace_section_level is not None else "table_ref"
            for cell in header:
                for ref_id in _find_ids_in_prose_fragment(cell):
                    references.append({"id": ref_id, "path": rel_path, "line": lineno, "kind": header_kind})
            j = i + 2
            # GFM §4.10: マスク前に確定済みのセル列を直接使い、コメント消去による列縮退や列ずれを防ぐ
            while j < n and table_roles[j] == "body":
                row_lineno = j + 1
                raw_row_cells = table_cells_list[j] if table_cells_list[j] is not None else _split_md_row(lines[j])
                for col_idx, cell in enumerate(raw_row_cells[: len(header)]):
                    if is_def_table and col_idx == 0:
                        unwrapped = _unwrap_single_token(cell)
                        if DEF_ID_RE.fullmatch(unwrapped):
                            declarations.append({"id": unwrapped, "path": rel_path, "line": row_lineno, "kind": "table"})
                            continue
                        kind = "table_ref"
                    else:
                        kind = "trace_table" if trace_section_level is not None else "table_ref"
                    for ref_id in _find_ids_in_prose_fragment(cell):
                        references.append({"id": ref_id, "path": rel_path, "line": row_lineno, "kind": kind})
                j += 1
            i = j
            continue

        # ブロック要素（引用・リスト・テーマ区切り・HTMLブロック）は段落を中断し、直後の `---` を Setext 見出しにしない
        if _GFM_TABLE_BREAK_RE.match(line):
            _flush_paragraph()
            for ref_id in _find_ids_in_prose_fragment(line):
                references.append({"id": ref_id, "path": rel_path, "line": lineno, "kind": "prose"})
            i += 1
            continue

        # 段落開始位置のリンク参照定義（単一行・複数行）は段落を構成しないため全体を一括消費する
        if not para_lines:
            ref_next = _consume_md_link_ref_def(lines, i, c_sigs)
            if ref_next > i:
                i = ref_next
                continue

        if not para_lines:
            para_csig = csig
        para_lines.append((lineno, line))
        i += 1

    _flush_paragraph()
    declarations.sort(key=lambda d: (d["path"], d["line"], d["id"], d["kind"]))
    references.sort(key=lambda r: (r["path"], r["line"], r["id"], r["kind"]))
    return declarations, references


# ---------------------------------------------------------------------------
# 2. アンカーコメント抽出・意味ハッシュ正規化・明示範囲状態機械
# ---------------------------------------------------------------------------


@dataclass
class _AnchorDirective:
    kind: str  # "symbol" | "file" | "start" | "end" | "end_empty"
    line: int
    col: int
    ids: list[str]


@dataclass
class _RangeGroupFrame:
    start_line: int
    ordered_ids: list[str]
    remaining_ids: set[str]


@dataclass
class _LexResult:
    segments: list[tuple[int, int, str]]
    comments: list[tuple[int, int, str]]
    line_starts: list[int]
    preserve_relative_indent: bool = False
    preserve_comment_space: bool = False
    is_unparseable: bool = False
    error_detail: str = ""
    fail_offset: int = -1
    recovery_offset: int | None = None
    alt_recovery_offsets: tuple[int, ...] = ()
    python_tokens: list[tuple[int, int, str, str | None]] | None = None
    decoded_src: str | None = None
    orig_spans: list[tuple[int, int]] | None = None


class _LexBuilder:
    """言語別字句分離で共通するコード・文字列・コメント区間の蓄積を担うビルダ。"""

    def __init__(
        self,
        src: str,
        *,
        preserve_relative_indent: bool = False,
        preserve_comment_space: bool = False,
        default_comment_kind: str = "comment",
    ) -> None:
        self.src = src
        self.line_starts = _compute_line_starts(src)
        self.segments: list[tuple[int, int, str]] = []
        self.comments: list[tuple[int, int, str]] = []
        self.preserve_relative_indent = preserve_relative_indent
        self.preserve_comment_space = preserve_comment_space
        self.default_comment_kind = default_comment_kind
        self.code_start = 0
        self.decoded_src: str | None = None
        self.orig_spans: list[tuple[int, int]] | None = None

    def flush_code(self, end: int) -> None:
        if end > self.code_start:
            self.segments.append((self.code_start, end, "code"))
        self.code_start = end

    def add_comment(
        self,
        start: int,
        end: int,
        *,
        text: str | None = None,
        record_anchor: bool = True,
        comment_kind: str | None = None,
    ) -> None:
        self.flush_code(start)
        if end > start:
            seg_kind = self.default_comment_kind if comment_kind is None else comment_kind
            self.segments.append((start, end, seg_kind))
            if record_anchor:
                line, col = _offset_to_line_col(self.line_starts, start)
                self.comments.append((line, col, self.src[start:end] if text is None else text))
        self.code_start = end

    def add_string(self, start: int, end: int) -> None:
        self.flush_code(start)
        if end > start:
            self.segments.append((start, end, "string"))
        self.code_start = end

    def add_css_escape_ident(self, start: int, end: int) -> None:
        self.flush_code(start)
        if end > start:
            self.segments.append((start, end, "css_escape_ident"))
        self.code_start = end

    def finish(self) -> _LexResult:
        self.flush_code(len(self.src))
        return _LexResult(
            segments=self.segments,
            comments=self.comments,
            line_starts=self.line_starts,
            preserve_relative_indent=self.preserve_relative_indent,
            preserve_comment_space=self.preserve_comment_space,
            decoded_src=self.decoded_src,
            orig_spans=self.orig_spans,
        )

    def fail(
        self,
        detail: str,
        fail_offset: int | None = None,
        *,
        recovery_offset: int | None = None,
        alt_recovery_offsets: tuple[int, ...] = (),
    ) -> _LexResult:
        return _LexResult(
            segments=self.segments,
            comments=self.comments,
            line_starts=self.line_starts,
            preserve_relative_indent=self.preserve_relative_indent,
            preserve_comment_space=self.preserve_comment_space,
            is_unparseable=True,
            error_detail=detail,
            fail_offset=self.code_start if fail_offset is None else fail_offset,
            recovery_offset=recovery_offset,
            alt_recovery_offsets=alt_recovery_offsets,
            decoded_src=self.decoded_src,
            orig_spans=self.orig_spans,
        )


def _strip_comment_closers(raw_list: str) -> str:
    s = raw_list
    for closer in ("*/", "-->"):
        idx = s.find(closer)
        if idx != -1:
            s = s[:idx]
    return s


def _split_valid_ids(raw_list: str) -> list[str]:
    s = _strip_comment_closers(raw_list)
    # Python の str.strip() は Format 文字の U+FEFF（ECMAScript WhiteSpace）や U+200E/U+200F（Rust Pattern_White_Space）を剥がさないため明示的に除去する
    ids = [
        tok
        for part in s.split(",")
        if (tok := re.sub(r"^[\s\ufeff\u200e\u200f]+|[\s\ufeff\u200e\u200f]+$", "", part)) and DEF_ID_RE.fullmatch(tok)
    ]
    return list(dict.fromkeys(ids))


def _extract_directives_from_comments(
    comments: list[tuple[int, int, str]],
) -> list[_AnchorDirective]:
    """確定済みコメント一覧からアンカー指示を `(line, col)` のソース出現順で抽出する。"""
    directives: list[_AnchorDirective] = []
    for start_line, start_col, comment_text in comments:
        for rel_idx, line_text in enumerate(re.split(r"\r\n|\n|\r", comment_text)):
            lineno = start_line + rel_idx
            base_col = start_col if rel_idx == 0 else 0
            if _BARE_END_COMMENT_RE.match(line_text) or (rel_idx > 0 and _BARE_END_INNER_LINE_RE.match(line_text)):
                directives.append(_AnchorDirective("end_empty", lineno, base_col, []))
                continue
            matches = list(_ANCHOR_TAG_RE.finditer(line_text))
            for idx, m in enumerate(matches):
                arg_end = matches[idx + 1].start() if idx + 1 < len(matches) else len(line_text)
                raw_arg = line_text[m.end() : arg_end]
                ids = _split_valid_ids(raw_arg)
                if ids:
                    kind = m.group(1) or "symbol"
                    directives.append(_AnchorDirective(kind, lineno, base_col + m.start(), ids))
                elif m.group(1) == "end" and re.sub(r"[\s\ufeff\u200e\u200f,]+", "", _strip_comment_closers(raw_arg)) == "":
                    directives.append(_AnchorDirective("end_empty", lineno, base_col + m.start(), []))

    directives.sort(key=lambda d: (d.line, d.col, d.kind, tuple(d.ids)))
    return directives


def _normalize_semantic_slice(
    src: str,
    segments: list[tuple[int, int, str]],
    start_offset: int,
    end_offset: int,
    *,
    preserve_relative_indent: bool = False,
    preserve_comment_space: bool = False,
    lex: _LexResult | None = None,
    ext: str = "",
) -> str:
    """字句分離済みセグメントから範囲の意味ハッシュ入力文字列を生成する。

    コメント・行末空白・空行を除去し、コード領域の連続水平空白を単一空白へ正規化しつつ、
    文字列リテラル内容と非空行間の改行 `\\n`（相対字下げ保持時は最小字下げ基準の相対字下げも）を保持する。
    """
    hws_chars = _LAYER2A_HWS_CHARS.get(ext, " \t")
    hws_re = _LAYER2A_HWS_RE.get(ext, _DEFAULT_HWS_RE)
    rebuilt_lines: list[list[tuple[str, str]]] = [[]]
    for seg_start, seg_end, kind in segments:
        if seg_end <= start_offset:
            continue
        if seg_start >= end_offset:
            break
        s, e = max(seg_start, start_offset), min(seg_end, end_offset)
        if s >= e:
            continue
        chunk = src[s:e]
        if kind == "comment":
            if "\n" in chunk or "\r" in chunk:
                rebuilt_lines.append([])
            else:
                rebuilt_lines[-1].append(("comment_sep", ""))
        elif kind == "css_comment":
            # W3C CSS Syntax §4.3.2: CSS コメントは改行の有無に関わらず空白トークン（子孫結合子）へ変換しない
            rebuilt_lines[-1].append(("css_comment_sep", ""))
        elif kind == "markup_comment":
            # XML / SVG のコメントは本文へ空白や改行を補完せず純粋に除去する
            continue
        elif kind == "css_escape_ident":
            # エスケープ終端空白を含む CSS 識別子は独立種別で保持し、実入力との区切り文字衝突を構造的に防ぐ
            rebuilt_lines[-1].append(("css_escape_ident", chunk))
        elif kind == "string":
            rebuilt_lines[-1].append(("string", chunk))
            # 相対インデント保持対象で改行終端の文字列セグメント直後は新行として切り離し、CSS の `\\61\\n .b` 等では後続空白を失わない
            if preserve_relative_indent and chunk.endswith(("\n", "\r")):
                rebuilt_lines.append([])
        else:
            # Java の JLS §3.3 展開済みコード区間をそのまま正規化し、エスケープ由来空白も実空白と統一する
            code_chunk = _decoded_slice_for_orig_range(src, lex, s, e) if lex is not None else chunk
            for idx, part in enumerate(re.split(r"\r\n|\n|\r", code_chunk)):
                if idx > 0:
                    rebuilt_lines.append([])
                if part:
                    rebuilt_lines[-1].append(("code", part))

    def _needs_comment_space(left_ch: str, right_ch: str, prev_text: str = "") -> bool:
        # 言語仕様上の空白文字のみを既存空白として扱い、非空白文字でのトークン境界消失を防ぐ
        if (
            not left_ch
            or not right_ch
            or left_ch in hws_chars
            or left_ch in "\n\r"
            or right_ch in hws_chars
            or right_ch in "\n\r"
        ):
            return False
        # Rust（macro_rules!・接尾辞）では常に単一空白境界とする
        if preserve_comment_space:
            return True
        # Java JLS §3.3: 直前が Unicode エスケープ（\u+XXXX）終端なら展開後の癒合（1\u0065/**/+2・\u002f/**/* 等）を局所防止する
        if prev_text and re.search(r"\\u+[0-9a-fA-F]{4}$", prev_text):
            return True
        # 安全側デフォルト: Java/Go でも 1 文字完結 ASCII 区切り記号または非癒合 ASCII 演算子-数字/識別子境界のみ空白省略を許す
        if left_ch in "()[]{};," or right_ch in "()[]{};,":
            return False
        ascii_ops = "+-*/%=!<>&|^~?:"
        left_ascii_word = ("0" <= left_ch <= "9") or ("a" <= left_ch <= "z") or ("A" <= left_ch <= "Z") or left_ch in ("_", "$")
        right_ascii_word = ("0" <= right_ch <= "9") or ("a" <= right_ch <= "z") or ("A" <= right_ch <= "Z") or right_ch in ("_", "$")
        # 例: `1+/*c*/2` や `x=/*c*/1`（演算子と ASCII 数字/識別子。`.`・`\`・非 ASCII 文字は安全側 True に残す）
        if left_ch in ascii_ops and right_ascii_word:
            return False
        # 例: `1/*c*/+2` や `x/*c*/=1`（ただし 10進/16進浮動小数点指数 `1e+2`・`0x1p-2` は除外）
        if left_ascii_word and right_ch in ascii_ops:
            if not (left_ch in ("e", "E", "p", "P") and right_ch in ("+", "-")):
                return False
        return True

    def _needs_css_comment_boundary(left_ch: str, right_ch: str, *, left_is_ident: bool = False) -> bool:
        # W3C CSS Syntax §3.3 / §4.2: U+0000 は U+FFFD へ前処理し、CSS 空白は SP / HT / LF / CR / FF のみとする
        if left_ch == "\x00":
            left_ch = "\ufffd"
        if right_ch == "\x00":
            right_ch = "\ufffd"
        if not right_ch or right_ch in " \t\n\r\f":
            return False
        right_ident = ("0" <= right_ch <= "9") or ("a" <= right_ch <= "z") or ("A" <= right_ch <= "Z") or right_ch in ("_", "-", "\\") or ord(right_ch) >= 0x80
        # エスケープ識別子の終端空白は CSS 空白トークンではないため、識別子末尾として後続識別子・`(` との境界を保持する
        if left_is_ident:
            return right_ident or right_ch == "("
        if not left_ch or left_ch in " \t\n\r\f":
            return False
        left_ident = ("0" <= left_ch <= "9") or ("a" <= left_ch <= "z") or ("A" <= left_ch <= "Z") or left_ch in ("_", "-", "\\") or ord(left_ch) >= 0x80
        if left_ch == "\\":
            return True
        if left_ident and (right_ident or right_ch == "("):
            return True
        if left_ch in ("e", "E", "u", "U") and right_ch in ("+", "-"):
            return True
        if left_ch in ("#", "@") and right_ident:
            return True
        # 数値符号（+2 / -.5）および unicode-range（U+ABCD / U+? / U+0-F / U+A?）の境界を保持する
        if left_ch in ("+", "-") and (("0" <= right_ch <= "9") or right_ch == "." or right_ch in "abcdefABCDEF?"):
            return True
        if left_ch in "0123456789abcdefABCDEF?" and right_ch == "?":
            return True
        if left_ch == "." and ("0" <= right_ch <= "9"):
            return True
        if ("0" <= left_ch <= "9") and right_ch in (".", "%"):
            return True
        if (left_ch, right_ch) in ((":", ":"), ("|", "|"), ("<", "!"), ("!", "-"), ("-", ">"), ("/", "*")):
            return True
        if left_ch in ("~", "|", "^", "$", "*") and right_ch == "=":
            return True
        return False

    structured_lines: list[tuple[int, list[list[str]]]] = []
    for line_pieces in rebuilt_lines:
        resolved_pieces: list[tuple[str, str]] = []
        for idx, (k, val) in enumerate(line_pieces):
            if k not in ("comment_sep", "css_comment_sep"):
                resolved_pieces.append((k, val))
                continue
            prev_ch = ""
            prev_kind = ""
            prev_text = ""
            for pk, pval in reversed(resolved_pieces):
                if pk == "css_comment_boundary":
                    continue
                if pval:
                    prev_ch = pval[-1]
                    prev_kind = pk
                    prev_text = pval
                    break
            next_ch = ""
            for nk, nval in line_pieces[idx + 1 :]:
                if nk not in ("comment_sep", "css_comment_sep"):
                    if nval:
                        next_ch = nval[0]
                        break
            if k == "css_comment_sep":
                if _needs_css_comment_boundary(prev_ch, next_ch, left_is_ident=(prev_kind == "css_escape_ident")):
                    if not (resolved_pieces and resolved_pieces[-1][0] == "css_comment_boundary"):
                        resolved_pieces.append(("css_comment_boundary", ""))
            elif _needs_comment_space(prev_ch, next_ch, prev_text):
                resolved_pieces.append(("code", " "))

        merged: list[tuple[str, str]] = []
        for k, val in resolved_pieces:
            if k == "code" and merged and merged[-1][0] == "code":
                merged[-1] = ("code", merged[-1][1] + val)
            else:
                merged.append((k, val))

        indent_cols = 0
        code_norm_start = 0
        if merged and merged[0][0] == "code":
            raw_head = merged[0][1]
            stripped_head = raw_head.lstrip(" \t\f") if preserve_relative_indent else raw_head.lstrip(hws_chars)
            lead_ws = raw_head[: len(raw_head) - len(stripped_head)]
            # Python 言語仕様 §2.1.8: タブは 8 桁展開し、フォームフィード（\f）は桁位置を 0 へリセットする
            indent_src = lead_ws.rsplit("\f", 1)[-1] if preserve_relative_indent else lead_ws
            indent_cols = len(indent_src.expandtabs(8))
            if stripped_head:
                merged[0] = ("code", hws_re.sub(" ", stripped_head))
                code_norm_start = 1
            else:
                merged.pop(0)

        for idx in range(code_norm_start, len(merged)):
            if merged[idx][0] == "code":
                merged[idx] = ("code", hws_re.sub(" ", merged[idx][1]))

        if merged and merged[-1][0] == "code":
            trimmed = merged[-1][1].rstrip(" ")
            if trimmed:
                merged[-1] = ("code", trimmed)
            else:
                merged.pop()

        if merged:
            structured_lines.append((indent_cols, [[k, val] for k, val in merged]))

    if not structured_lines:
        return ""
    # 種別付きトークン列を単射 JSON として直列化し、内部境界と実入力制御文字（\x1f・\x1e 等）の衝突を防ぐ
    min_indent = min(ind for ind, _ in structured_lines) if preserve_relative_indent else 0
    payload = [
        [(ind - min_indent) if preserve_relative_indent else 0, pieces]
        for ind, pieces in structured_lines
    ]
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _normalize_raw_range_slice(source: str, start_off: int, end_off: int, ext: str = "") -> str:
    """Layer 2B 用にコメント除去・空白圧縮を行わず、LF正規化した生テキストを返す。"""
    raw = source[start_off:end_off].replace("\r\n", "\n").replace("\r", "\n")
    # ECMAScript §12.2（U+FEFF）および Rust Pattern_White_Space（U+200E/U+200F）は Python str.strip() で落ちないため言語別に除去する
    if ext in _ECMA_SCRIPT_EXTS:
        if not re.sub(r"[\s\ufeff]+", "", raw):
            return ""
    elif ext == ".rs":
        if not re.sub(r"[\s\u200e\u200f]+", "", raw):
            return ""
    elif not raw.strip():
        return ""
    return raw


def _strip_comment_spans(
    source: str, start_off: int, end_off: int, comment_spans: list[tuple[int, int]]
) -> str:
    """指定範囲からコメント区間のみを除いた原文スライスを返す。"""
    parts: list[str] = []
    cur = start_off
    for cs, ce in comment_spans:
        if ce <= cur:
            continue
        if cs >= end_off:
            break
        if cs > cur:
            parts.append(source[cur:cs])
        cur = max(cur, ce)
    if cur < end_off:
        parts.append(source[cur:end_off])
    return "".join(parts)


def _normalize_python_range_tokens(
    py_tokens: list[tuple[int, int, str, str | None]],
    body_start: int,
    body_end: int,
    end_marker_line: int,
) -> str:
    """Python 明示範囲の公式 tokenize トークン列を正規化 JSON へ変換する。

    CPython の tokenize が確定した論理行終端（NEWLINE）とインデント構造（INDENT/DEDENT）、
    およびデバッグ用 f-string の原文（FSTRING_DEBUG）を保持しつつ、
    コメント・化粧空行（NL）・化粧水平空白を除去する。
    """
    items: list[list[str]] = []
    has_code_token = False
    for s_line, _e_line, kind, val in py_tokens:
        if body_start <= s_line <= body_end:
            if val is None:
                # 範囲先頭コード前の INDENT/DEDENT は範囲外コンテキスト依存のため除外し、範囲内の相対構造のみ保持する
                if has_code_token:
                    items.append([kind])
            else:
                items.append([kind, val])
                has_code_token = True
        elif (
            kind == "NEWLINE"
            and s_line == end_marker_line
            and has_code_token
            and (not items or items[-1] != ["NEWLINE"])
        ):
            # 範囲末尾の行継続直後に @seihon-end コメント行が来て論理行が確定した場合の終端を保持する
            items.append(["NEWLINE"])
    if not has_code_token:
        return ""
    return json.dumps(items, ensure_ascii=False, separators=(",", ":"))


def _decoded_slice_for_orig_range(
    source: str, lex: _LexResult, start_off: int, end_off: int
) -> str:
    """原文オフセット範囲に対応する字句解析前処理済み文字列を返す。"""
    if lex.decoded_src is None or not lex.orig_spans:
        return source[start_off:end_off]
    spans = lex.orig_spans
    idx = bisect.bisect_left(spans, start_off, key=lambda span: span[0])
    if idx > 0 and spans[idx - 1][1] > start_off:
        idx -= 1
    end_idx = idx
    n_spans = len(spans)
    while end_idx < n_spans and spans[end_idx][0] < end_off:
        end_idx += 1
    return lex.decoded_src[idx:end_idx]


def _slice_has_semantic_code(
    source: str, lex: _LexResult, start_off: int, end_off: int, ext: str
) -> bool:
    """指定オフセット範囲にコメント・言語別空白以外のコード実体または文字列が存在するかを返す。"""
    ws_chars = _LAYER2A_WS_CHARS.get(ext)
    for seg_start, seg_end, kind in lex.segments:
        if seg_end <= start_off:
            continue
        if seg_start >= end_off:
            break
        if kind in ("comment", "css_comment", "markup_comment"):
            continue
        s_off, e_off = max(seg_start, start_off), min(seg_end, end_off)
        if s_off >= e_off:
            continue
        if kind in ("string", "css_escape_ident"):
            return True
        chunk = _decoded_slice_for_orig_range(source, lex, s_off, e_off)
        if ws_chars is not None:
            if any(ch not in ws_chars for ch in chunk):
                return True
        elif chunk.strip():
            return True
    return False


def _line_has_non_ws_code(source: str, lex: _LexResult, lineno: int, ext: str = "") -> bool:
    """指定物理行にコメント・言語別空白以外のコード／文字列が存在するかを返す。"""
    if lineno < 1 or lineno > len(lex.line_starts):
        return False
    line_start = lex.line_starts[lineno - 1]
    line_end = lex.line_starts[lineno] if lineno < len(lex.line_starts) else len(source)
    return _slice_has_semantic_code(source, lex, line_start, line_end, ext)


def _extract_range_bindings(
    source: str,
    rel_path: str,
    directives: list[_AnchorDirective],
    lex: _LexResult,
    *,
    language: str,
    parse_mode: str,
    ext: str = "",
    comment_only_region: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """`@seihon-start` / `@seihon-end` をグループスタック状態機械で検証しバインディングを抽出する。

    Fail-Closed 規約に従い、不整合を起こした範囲（未閉・孤立終了・二重開始・部分交差・空範囲）は
    バインディングもファイル全体フォールバックも一切生成せず error 診断を発行する。
    """
    lines = _split_physical_lines(source)
    stack: list[_RangeGroupFrame] = []
    dup_depth: dict[str, int] = {}
    tainted_ids: set[str] = set()
    bindings: list[dict[str, Any]] = []
    diagnostics: list[dict[str, Any]] = []

    def _all_open_ids() -> set[str]:
        return {i for frame in stack for i in frame.remaining_ids}

    def _emit_closed_range(start_marker_line: int, end_marker_line: int, closed_ids: list[str]) -> None:
        clean_ids = [i for i in closed_ids if i not in tainted_ids]
        if not clean_ids:
            return
        if end_marker_line <= start_marker_line + 1:
            diagnostics.append(
                _diag(
                    "empty_range_marker",
                    "error",
                    f"@seihon-start (L{start_marker_line}) と @seihon-end (L{end_marker_line}) の間にコード実体行が存在しない",
                    path=rel_path,
                    line=start_marker_line,
                    ids=clean_ids,
                )
            )
            return

        body_start, body_end = start_marker_line + 1, min(end_marker_line - 1, max(1, len(lines)))
        start_off, end_off = _line_span_offsets(source, lex.line_starts, body_start, body_end)
        effective_ext = ext.lower() if ext else Path(rel_path).suffix.lower()
        if comment_only_region:
            # 未閉コメント内部の閉区間はコメント本文のみで構成されるため常に空範囲として拒否する
            sem_text = ""
        elif parse_mode == "range_raw":
            sem_text = _normalize_raw_range_slice(source, start_off, end_off, ext=effective_ext)
        elif lex.python_tokens is not None:
            sem_text = _normalize_python_range_tokens(lex.python_tokens, body_start, body_end, end_marker_line)
        elif not _slice_has_semantic_code(source, lex, start_off, end_off, effective_ext):
            sem_text = ""
        else:
            sem_text = _normalize_semantic_slice(
                source,
                lex.segments,
                start_off,
                end_off,
                preserve_relative_indent=lex.preserve_relative_indent,
                preserve_comment_space=lex.preserve_comment_space,
                lex=lex,
                ext=effective_ext,
            )
        if not sem_text:
            diagnostics.append(
                _diag(
                    "empty_range_marker",
                    "error",
                    f"@seihon-start (L{start_marker_line}) と @seihon-end (L{end_marker_line}) の間が空行またはコメントのみでコード実体を含まない",
                    path=rel_path,
                    line=start_marker_line,
                    ids=clean_ids,
                )
            )
            return

        bindings.append(
            {
                "path": rel_path,
                "symbol": "<range>",
                "scope": "range",
                "start_line": body_start,
                "end_line": body_end,
                "ids": clean_ids,
                "shape_hash": _sha256_text(sem_text),
                "raw_hash": _sha256_text(source[start_off:end_off]),
                "language": language,
                "parse_mode": parse_mode,
            }
        )

    for d in directives:
        if d.kind == "end_empty":
            diagnostics.append(
                _diag(
                    "unmatched_end_marker",
                    "error",
                    "@seihon-end に対応する定義IDが指定されていない",
                    path=rel_path,
                    line=d.line,
                    ids=[],
                )
            )
            continue

        # 範囲マーカー行自体は [S+1, E-1] に含まれないため、実コード同居行（Java \u000a 混在含む）は Fail-Closed 拒否する
        effective_line_ext = ext.lower() if ext else Path(rel_path).suffix.lower()
        if (
            parse_mode != "range_raw"
            and (not comment_only_region)
            and _line_has_non_ws_code(source, lex, d.line, ext=effective_line_ext)
        ):
            diagnostics.append(
                _diag(
                    "unsupported_anchor_scope",
                    "error",
                    f"L{d.line} に実コードと混在した @seihon-{d.kind} が存在する（専用コメント行へ分離してください）",
                    path=rel_path,
                    line=d.line,
                    ids=d.ids,
                )
            )
            tainted_ids.update(d.ids)
            continue

        if d.kind == "start":
            open_now = _all_open_ids()
            dup_ids = [i for i in d.ids if i in open_now]
            fresh_ids = [i for i in d.ids if i not in open_now]
            if dup_ids:
                for dup_id in dup_ids:
                    dup_depth[dup_id] = dup_depth.get(dup_id, 0) + 1
                    tainted_ids.add(dup_id)
                diagnostics.append(
                    _diag(
                        "nested_duplicate_range_marker",
                        "error",
                        f"未閉の同一IDが再度 @seihon-start された: {', '.join(dup_ids)}",
                        path=rel_path,
                        line=d.line,
                        ids=dup_ids,
                    )
                )
            if fresh_ids:
                stack.append(_RangeGroupFrame(d.line, fresh_ids, set(fresh_ids)))
            continue

        if d.kind == "end":
            # 二重開始されたIDの超過終了を先に吸収して偽の孤立終了エラーを防ぐ
            filtered_end_ids: list[str] = []
            for eid in d.ids:
                if dup_depth.get(eid, 0) > 0:
                    dup_depth[eid] -= 1
                else:
                    filtered_end_ids.append(eid)
            if not filtered_end_ids:
                continue

            open_now = _all_open_ids()
            unmatched = [i for i in filtered_end_ids if i not in open_now]
            if unmatched:
                diagnostics.append(
                    _diag(
                        "unmatched_end_marker",
                        "error",
                        f"対応する @seihon-start のない @seihon-end を検出した: {', '.join(unmatched)}",
                        path=rel_path,
                        line=d.line,
                        ids=unmatched,
                    )
                )

            valid_eids = [i for i in filtered_end_ids if i in open_now]
            valid_set = set(valid_eids)

            while stack and (valid_set & stack[-1].remaining_ids):
                top = stack[-1]
                closing_now = [i for i in top.ordered_ids if i in valid_set and i in top.remaining_ids]
                top.remaining_ids.difference_update(closing_now)
                valid_set.difference_update(closing_now)
                _emit_closed_range(top.start_line, d.line, closing_now)
                if not top.remaining_ids:
                    stack.pop()
                else:
                    break

            if valid_set:
                crossing_ids = [i for i in valid_eids if i in valid_set]
                tainted_ids.update(valid_set)
                # 交差された側（スタック上層の未閉フレーム）も境界汚染としてバインディング生成を禁止する
                for idx_f in range(len(stack) - 1, -1, -1):
                    if stack[idx_f].remaining_ids & valid_set:
                        for upper_f in stack[idx_f + 1 :]:
                            tainted_ids.update(upper_f.remaining_ids)
                        break
                diagnostics.append(
                    _diag(
                        "crossing_range_marker",
                        "error",
                        f"内側範囲が未閉のまま外側の @seihon-end が現れた（部分交差は禁止）: {', '.join(crossing_ids)}",
                        path=rel_path,
                        line=d.line,
                        ids=crossing_ids,
                    )
                )
                stack = [
                    frame
                    for frame in stack
                    if not frame.remaining_ids.difference_update(valid_set) and frame.remaining_ids
                ]

    for frame in stack:
        rem = [i for i in frame.ordered_ids if i in frame.remaining_ids]
        diagnostics.append(
            _diag(
                "unclosed_range_marker",
                "error",
                f"@seihon-start に対応する @seihon-end が存在しない: {', '.join(rem)}",
                path=rel_path,
                line=frame.start_line,
                ids=rem,
            )
        )

    return bindings, diagnostics


# ---------------------------------------------------------------------------
# 3. Layer 1: Python 言語認識パーサー層（tokenize + ast + 明示範囲マーカー）
# ---------------------------------------------------------------------------


def _dump_python_ast_without_docstrings(root: ast.AST) -> str:
    """copy.deepcopy や再帰呼び出しを使わず、docstring を除いた正規化 AST 文字列表現を生成する。"""
    out: list[str] = []
    # ("lit", str) はそのまま出力、("val", obj) は値を展開する
    stack: list[tuple[str, Any]] = [("val", root)]
    while stack:
        kind, item = stack.pop()
        if kind == "lit":
            out.append(item)
            continue
        if isinstance(item, ast.AST):
            is_doc_holder = isinstance(item, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            field_items: list[tuple[str, Any]] = []
            for fname in item._fields:
                try:
                    fval = getattr(item, fname)
                except AttributeError:
                    continue
                if (
                    is_doc_holder
                    and fname == "body"
                    and isinstance(fval, list)
                    and fval
                    and isinstance(fval[0], ast.Expr)
                    and isinstance(fval[0].value, ast.Constant)
                    and isinstance(fval[0].value.value, str)
                ):
                    fval = fval[1:]
                field_items.append((fname, fval))
            out.append(f"{item.__class__.__name__}(")
            stack.append(("lit", ")"))
            for idx in range(len(field_items) - 1, -1, -1):
                fname, fval = field_items[idx]
                stack.append(("val", fval))
                stack.append(("lit", f"{fname}="))
                if idx > 0:
                    stack.append(("lit", ", "))
        elif isinstance(item, list):
            out.append("[")
            stack.append(("lit", "]"))
            for idx in range(len(item) - 1, -1, -1):
                stack.append(("val", item[idx]))
                if idx > 0:
                    stack.append(("lit", ", "))
        elif isinstance(item, int) and not isinstance(item, bool):
            # 巨大整数リテラルで sys.int_max_str_digits 上限に抵触しないよう 16 進表記で直列化する
            out.append(hex(item))
        else:
            out.append(repr(item))
    return "".join(out)


def _python_symbol_name(node: ast.AST) -> str:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return node.name
    if isinstance(node, ast.Assign) and node.targets and isinstance(node.targets[0], ast.Name):
        return node.targets[0].id
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        return node.target.id
    type_alias_cls = getattr(ast, "TypeAlias", None)
    if type_alias_cls is not None and isinstance(node, type_alias_cls):
        name_node = getattr(node, "name", None)
        if isinstance(name_node, ast.Name):
            return name_node.id
    return f"line:{getattr(node, 'lineno', 0)}"


def _collect_python_symbols(
    tree: ast.Module,
    decorator_spans: list[tuple[int, int]] | None = None,
) -> list[tuple[ast.AST, str, int, int, set[int]]]:
    """ASTから帰属可能シンボルを複合文（if/try/with/for/match等）配下も含めて非再帰で列挙する。"""
    results: list[tuple[ast.AST, str, int, int, set[int]]] = []
    dec_spans = decorator_spans or []
    type_alias_cls = getattr(ast, "TypeAlias", None)
    match_cls = getattr(ast, "Match", None)
    trystar_cls = getattr(ast, "TryStar", None)

    work: list[tuple[list[ast.stmt], str, bool]] = [(tree.body, "", True)]
    while work:
        body, prefix, allow_assign = work.pop()
        pending_sub: list[tuple[list[ast.stmt], str, bool]] = []
        for stmt in body:
            is_def = isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            is_const = allow_assign and isinstance(stmt, (ast.Assign, ast.AnnAssign))
            is_alias = type_alias_cls is not None and isinstance(stmt, type_alias_cls)
            if is_def or is_const or is_alias:
                name = _python_symbol_name(stmt)
                qname = f"{prefix}.{name}" if prefix else name
                decorators = getattr(stmt, "decorator_list", [])
                anchor_lines: set[int] = {stmt.lineno}
                start_candidates: list[int] = [stmt.lineno]
                for dec in decorators:
                    anchor_lines.add(dec.lineno)
                    start_candidates.append(dec.lineno)
                    # 括弧で複数行に跨ぐデコレータは @ トークン行から終端行までを帰属候補に含める
                    for d_start, d_end in dec_spans:
                        if d_start <= dec.lineno <= d_end:
                            start_candidates.append(d_start)
                            anchor_lines.update(range(d_start, d_end + 1))
                            break
                start_line = min(start_candidates)
                end_line = getattr(stmt, "end_lineno", stmt.lineno) or stmt.lineno
                results.append((stmt, qname, start_line, end_line, anchor_lines))
                if isinstance(stmt, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                    pending_sub.append((stmt.body, qname, isinstance(stmt, ast.ClassDef)))
                continue

            if isinstance(stmt, (ast.If, ast.For, ast.AsyncFor, ast.While)):
                pending_sub.append((stmt.body, prefix, allow_assign))
                pending_sub.append((stmt.orelse, prefix, allow_assign))
            elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                pending_sub.append((stmt.body, prefix, allow_assign))
            elif isinstance(stmt, ast.Try) or (trystar_cls is not None and isinstance(stmt, trystar_cls)):
                pending_sub.append((stmt.body, prefix, allow_assign))
                for handler in stmt.handlers:
                    pending_sub.append((handler.body, prefix, allow_assign))
                pending_sub.append((stmt.orelse, prefix, allow_assign))
                pending_sub.append((stmt.finalbody, prefix, allow_assign))
            elif match_cls is not None and isinstance(stmt, match_cls):
                for case in stmt.cases:
                    pending_sub.append((case.body, prefix, allow_assign))
        for item in reversed(pending_sub):
            work.append(item)

    return results


def _build_python_lex_result(
    source: str,
    special_spans: list[tuple[int, int, str]],
    comments: list[tuple[int, int, str]],
    *,
    python_tokens: list[tuple[int, int, str, str | None]] | None = None,
) -> _LexResult:
    # コメント区間を最優先で保持し、ネストした f-string デバッグ式を含む文字列区間からコメント区間を差し引く
    comment_spans = sorted((s, e) for s, e, k in special_spans if k == "comment" and e > s)
    raw_strings = sorted((s, e) for s, e, k in special_spans if k != "comment" and e > s)
    merged_strings: list[tuple[int, int]] = []
    for s, e in raw_strings:
        if merged_strings and s <= merged_strings[-1][1]:
            merged_strings[-1] = (merged_strings[-1][0], max(merged_strings[-1][1], e))
        else:
            merged_strings.append((s, e))

    disjoint: list[tuple[int, int, str]] = [(s, e, "comment") for s, e in comment_spans]
    c_idx = 0
    for s, e in merged_strings:
        cur = s
        while c_idx < len(comment_spans) and comment_spans[c_idx][1] <= cur:
            c_idx += 1
        j = c_idx
        while j < len(comment_spans) and comment_spans[j][0] < e:
            cs, ce = comment_spans[j]
            if cs > cur:
                disjoint.append((cur, cs, "string"))
            cur = max(cur, ce)
            if cur >= e:
                break
            j += 1
        if cur < e:
            disjoint.append((cur, e, "string"))

    disjoint.sort(key=lambda x: (x[0], x[1]))
    segments: list[tuple[int, int, str]] = []
    pos = 0
    for s_off, e_off, kind in disjoint:
        if s_off < pos:
            continue
        if s_off > pos:
            segments.append((pos, s_off, "code"))
        if e_off > s_off:
            segments.append((s_off, e_off, kind))
            pos = e_off
    if pos < len(source):
        segments.append((pos, len(source), "code"))
    return _LexResult(
        segments=segments,
        comments=comments,
        line_starts=_compute_line_starts(source),
        preserve_relative_indent=True,
        python_tokens=python_tokens,
    )


def _unparseable_fallback(
    source: str,
    raw_bytes: bytes,
    rel_path: str,
    *,
    directives: list[_AnchorDirective],
    lex: _LexResult,
    language: str,
    message: str,
    recovery_directive_groups: list[list[_AnchorDirective]] | None = None,
    recovery_lexes: list[_LexResult] | None = None,
    unterminated_comment_directive_groups: list[list[_AnchorDirective]] | None = None,
    recovery_truncated: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
    """解析不能時の保守フォールバック。

    Fail-Closed 規約に従い、確定領域と字句エラー境界ごとの各回復区間を完全に分離したスタックで検証し、
    エラー境界をまたいだ偽終了マーカーによる未閉範囲の誤閉鎖および違反IDの昇格を防止する。
    """
    diagnostics: list[dict[str, Any]] = []
    valid_ids: list[str] = []
    rec_groups = recovery_directive_groups or []
    rec_lex_list = recovery_lexes or []
    unterm_groups = unterminated_comment_directive_groups or []
    all_rec_directives = [d for grp in (*rec_groups, *unterm_groups) for d in grp]

    if language == "generic":
        seen_symbol_keys: set[tuple[int, int, tuple[str, ...]]] = set()
        for d in sorted(
            [d for d in (*directives, *all_rec_directives) if d.kind == "symbol"],
            key=lambda x: (x.line, x.col, tuple(x.ids)),
        ):
            # 複数分岐の回復走査で同一位置の無印アンカーが重複検出された場合は1件へ統合する
            sym_key = (d.line, d.col, tuple(d.ids))
            if sym_key in seen_symbol_keys:
                continue
            seen_symbol_keys.add(sym_key)
            diagnostics.append(
                _diag(
                    "unsupported_anchor_scope",
                    "error",
                    "非Pythonファイルでは `@seihon-start: <ID>` / `@seihon-end: <ID>` または `@seihon-file: <ID>` を使用してください",
                    path=rel_path,
                    line=d.line,
                    ids=d.ids,
                )
            )
    else:
        for d in (d for d in directives if d.kind == "symbol"):
            valid_ids.extend(d.ids)

    for d in (d for d in directives if d.kind == "file"):
        valid_ids.extend(d.ids)

    # 確定済み領域（字句エラー前）の範囲を単独検証し、エラー後の回復区間とスタックを絶対に結合しない
    confirmed_ranges = [d for d in directives if d.kind in ("start", "end", "end_empty")]
    if confirmed_ranges:
        closed_bnds, range_diags = _extract_range_bindings(
            source,
            rel_path,
            confirmed_ranges,
            lex,
            language=language,
            parse_mode="range_semantic",
        )
        diagnostics.extend(range_diags)
        for bnd in closed_bnds:
            valid_ids.extend(bnd["ids"])

    seen_range_diag_keys: set[tuple[Any, ...]] = {
        (d["code"], d["severity"], d.get("path"), d.get("line"), tuple(d.get("ids") or ()), d.get("message"))
        for d in diagnostics
    }

    def _extend_dedup_diags(items: list[dict[str, Any]]) -> None:
        for d in items:
            key = (d["code"], d["severity"], d.get("path"), d.get("line"), tuple(d.get("ids") or ()), d.get("message"))
            if key not in seen_range_diag_keys:
                seen_range_diag_keys.add(key)
                diagnostics.append(d)

    # 各回復区間も字句エラー境界・分岐ごとに独立したスタックと字句区間で違反検査のみ実行し、バインディングへは昇格させない
    for idx, grp in enumerate(rec_groups):
        grp_ranges = [d for d in grp if d.kind in ("start", "end", "end_empty")]
        if grp_ranges:
            grp_lex = rec_lex_list[idx] if idx < len(rec_lex_list) else lex
            _, rec_range_diags = _extract_range_bindings(
                source,
                rel_path,
                grp_ranges,
                grp_lex,
                language=language,
                parse_mode="range_semantic",
            )
            _extend_dedup_diags(rec_range_diags)

    # 未閉コメント内部のグループはコメント本文のみで構成されるため comment_only_region=True で空範囲・未閉を厳格検証する
    for grp in unterm_groups:
        grp_ranges = [d for d in grp if d.kind in ("start", "end", "end_empty")]
        if grp_ranges:
            _, unterm_range_diags = _extract_range_bindings(
                source,
                rel_path,
                grp_ranges,
                lex,
                language=language,
                parse_mode="range_semantic",
                comment_only_region=True,
            )
            _extend_dedup_diags(unterm_range_diags)

    if recovery_truncated:
        # 回復走査が上限で打ち切られ未走査領域が残った場合は禁止アンカー不在を保証できないため error 扱いで基準更新を拒否する
        diagnostics.append(
            _diag(
                "unparseable_file",
                "error",
                f"{message}（回復走査の上限に到達し未走査領域が残存したため基準更新を拒否した）",
                path=rel_path,
            )
        )
    else:
        diagnostics.append(_diag("unparseable_file", "warn", message, path=rel_path))
    dedup_ids = list(dict.fromkeys(valid_ids))
    byte_hash = _sha256_bytes(raw_bytes)
    bindings: list[dict[str, Any]] = []
    if dedup_ids:
        bindings.append(
            {
                "path": rel_path,
                "symbol": "<unparseable>",
                "scope": "file",
                "start_line": 1,
                "end_line": max(1, len(_split_physical_lines(source))),
                "ids": dedup_ids,
                "shape_hash": byte_hash,
                "raw_hash": byte_hash,
                "language": language,
                "parse_mode": "unparseable",
            }
        )
    return bindings, diagnostics, True


def analyze_python_file(
    source: str, raw_bytes: bytes, rel_path: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
    """Layer 1: Python ソースを解析し、(bindings, diagnostics, is_unparseable) を返す。"""
    # PEP 263: CR 単独改行を含めて CPython と同一規則で文字コード宣言（# coding: ...）を解決する
    py_bytes = raw_bytes if raw_bytes else source.encode("utf-8")
    py_bytes_lf = py_bytes.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    encoding_err: str | None = None
    try:
        py_enc, _ = tokenize.detect_encoding(io.BytesIO(py_bytes_lf).readline)
        decoded_source = py_bytes_lf.decode(py_enc)
        # 復号後の孤立サロゲート（unicode_escape / raw_unicode_escape / utf-7 等）で tokenize が失敗する前に遮断する
        decoded_source.encode("utf-8")
        source = decoded_source
    except (SyntaxError, LookupError, UnicodeError, ValueError, TypeError) as e:
        encoding_err = str(e)

    # Python 言語仕様 §2.1.2: 物理改行は CRLF / LF / CR のみであり、AST・tokenize・行配列で統一する
    source = source.replace("\r\n", "\n").replace("\r", "\n")
    lf_starts: list[int] = [0]
    for idx, ch in enumerate(source):
        if ch == "\n":
            lf_starts.append(idx + 1)

    def _tok_pos_to_offset(rc: tuple[int, int]) -> int:
        row, col = rc
        return min(len(source), lf_starts[row - 1] + col) if row - 1 < len(lf_starts) else len(source)

    lines = _split_physical_lines(source)
    comment_lines: set[int] = set()
    comments: list[tuple[int, int, str]] = []
    special_spans: list[tuple[int, int, str]] = []
    decorator_spans: list[tuple[int, int]] = []
    at_stmt_start = True
    active_dec_start: int | None = None
    token_err: str | None = None
    last_tok_line = 0
    err_line = 1
    fstring_start_tok = getattr(tokenize, "FSTRING_START", None)
    fstring_end_tok = getattr(tokenize, "FSTRING_END", None)
    fstring_stack: list[list[dict[str, Any]]] = []
    comment_spans: list[tuple[int, int]] = []
    py_tokens: list[tuple[int, int, str, str | None]] = []

    try:
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            last_tok_line = max(last_tok_line, tok.end[0])
            # Python 3.12+ のデバッグ用 f-string（`f"{expr =}"`）は式原文の空白が出力値に含まれるため文字列として保護する
            if fstring_start_tok is not None and tok.type == fstring_start_tok:
                fstring_stack.append([])
            elif fstring_end_tok is not None and tok.type == fstring_end_tok:
                if fstring_stack:
                    fstring_stack.pop()
            elif fstring_stack:
                fields = fstring_stack[-1]
                if not fields or fields[-1]["in_format_spec"]:
                    if tok.type == tokenize.OP and tok.string == "{":
                        fields.append(
                            {
                                "expr_start": _tok_pos_to_offset(tok.end),
                                "expr_start_line": tok.end[0],
                                "nest": 0,
                                "in_format_spec": False,
                                "seen_eq": False,
                            }
                        )
                    elif fields and tok.type == tokenize.OP and tok.string == "}":
                        fields.pop()
                else:
                    top_field = fields[-1]
                    if top_field["seen_eq"]:
                        if tok.type not in (tokenize.NL, tokenize.COMMENT):
                            dbg_end = _tok_pos_to_offset(tok.start)
                            if dbg_end > top_field["expr_start"]:
                                special_spans.append((top_field["expr_start"], dbg_end, "string"))
                                dbg_text = _strip_comment_spans(
                                    source, top_field["expr_start"], dbg_end, comment_spans
                                )
                                py_tokens.append(
                                    (top_field["expr_start_line"], tok.start[0], "FSTRING_DEBUG", dbg_text)
                                )
                            top_field["seen_eq"] = False
                            if tok.type == tokenize.OP and tok.string == ":":
                                top_field["in_format_spec"] = True
                            elif tok.type == tokenize.OP and tok.string == "}":
                                fields.pop()
                    elif tok.type == tokenize.OP:
                        if tok.string in ("(", "[", "{"):
                            top_field["nest"] += 1
                        elif tok.string in (")", "]"):
                            top_field["nest"] = max(0, top_field["nest"] - 1)
                        elif tok.string == "}":
                            if top_field["nest"] > 0:
                                top_field["nest"] -= 1
                            else:
                                fields.pop()
                        elif top_field["nest"] == 0 and tok.string == "=":
                            top_field["seen_eq"] = True
                        elif top_field["nest"] == 0 and tok.string == ":":
                            top_field["in_format_spec"] = True

            if tok.type == tokenize.COMMENT:
                lineno, col = tok.start
                s_off, e_off = _tok_pos_to_offset(tok.start), _tok_pos_to_offset(tok.end)
                if lineno - 1 < len(lf_starts) and source[lf_starts[lineno - 1] : s_off].strip() == "":
                    comment_lines.add(lineno)
                comments.append((lineno, col, tok.string))
                comment_spans.append((s_off, e_off))
                special_spans.append((s_off, e_off, "comment"))
            elif tok.type in _PYTHON_STRING_TOKEN_TYPES:
                special_spans.append((_tok_pos_to_offset(tok.start), _tok_pos_to_offset(tok.end), "string"))
                py_tokens.append((tok.start[0], tok.end[0], tokenize.tok_name.get(tok.type, str(tok.type)), tok.string))
                at_stmt_start = False
            elif tok.type == tokenize.NEWLINE:
                py_tokens.append((tok.start[0], tok.end[0], "NEWLINE", None))
                if active_dec_start is not None:
                    decorator_spans.append((active_dec_start, tok.start[0]))
                    active_dec_start = None
                at_stmt_start = True
            elif tok.type == tokenize.INDENT:
                py_tokens.append((tok.start[0], tok.end[0], "INDENT", None))
            elif tok.type == tokenize.DEDENT:
                py_tokens.append((tok.start[0], tok.end[0], "DEDENT", None))
            elif tok.type in (tokenize.NL, tokenize.ENCODING):
                pass
            elif tok.type == tokenize.OP and tok.string == "@" and at_stmt_start:
                py_tokens.append((tok.start[0], tok.end[0], "OP", tok.string))
                active_dec_start = tok.start[0]
                at_stmt_start = False
            elif tok.type != tokenize.ENDMARKER:
                py_tokens.append((tok.start[0], tok.end[0], tokenize.tok_name.get(tok.type, str(tok.type)), tok.string))
                at_stmt_start = False
    except tokenize.TokenError as e:
        token_err = str(e)
        if len(e.args) >= 2 and isinstance(e.args[1], tuple) and e.args[1]:
            err_line = max(1, int(e.args[1][0]))
        else:
            err_line = max(1, last_tok_line)
    except IndentationError as e:
        token_err = str(e)
        err_line = max(1, int(e.lineno or last_tok_line or 1))

    directives = _extract_directives_from_comments(comments)
    if token_err is not None:
        rec_directive_groups: list[list[_AnchorDirective]] = []
        rec_spans: list[tuple[int, int, str]] = list(special_spans)
        next_idx = err_line
        while next_idx < len(lf_starts):
            start_off = lf_starts[next_idx]
            if start_off >= len(source):
                break
            tail_src = source[start_off:]
            chunk_comments: list[tuple[int, int, str]] = []
            sub_last_line = 0
            sub_err_line: int | None = None
            try:
                for tok in tokenize.generate_tokens(io.StringIO(tail_src).readline):
                    sub_last_line = max(sub_last_line, tok.end[0])
                    if tok.type == tokenize.COMMENT:
                        r_line, r_col = next_idx + tok.start[0], tok.start[1]
                        s_off = _tok_pos_to_offset((r_line, tok.start[1]))
                        e_off = _tok_pos_to_offset((next_idx + tok.end[0], tok.end[1]))
                        chunk_comments.append((r_line, r_col, tok.string))
                        rec_spans.append((s_off, e_off, "comment"))
                    elif tok.type in _PYTHON_STRING_TOKEN_TYPES:
                        s_off = _tok_pos_to_offset((next_idx + tok.start[0], tok.start[1]))
                        e_off = _tok_pos_to_offset((next_idx + tok.end[0], tok.end[1]))
                        rec_spans.append((s_off, e_off, "string"))
            except tokenize.TokenError as sub_e:
                if len(sub_e.args) >= 2 and isinstance(sub_e.args[1], tuple) and sub_e.args[1]:
                    sub_err_line = max(1, int(sub_e.args[1][0]))
                else:
                    sub_err_line = max(1, sub_last_line)
            except IndentationError as sub_e:
                sub_err_line = max(1, int(sub_e.lineno or sub_last_line or 1))
            if chunk_comments:
                rec_directive_groups.append(_extract_directives_from_comments(chunk_comments))
            if sub_err_line is None:
                break
            next_idx += max(1, sub_err_line)

        py_lex = _build_python_lex_result(source, rec_spans, comments)
        py_lex.is_unparseable = True
        py_lex.fail_offset = lf_starts[err_line - 1] if err_line - 1 < len(lf_starts) else len(source)
        return _unparseable_fallback(
            source,
            raw_bytes,
            rel_path,
            directives=directives,
            lex=py_lex,
            language="python",
            message=f"Python構文解析に失敗したためバイトハッシュへフォールバックした: {token_err}",
            recovery_directive_groups=rec_directive_groups,
        )

    if encoding_err is not None:
        py_lex = _build_python_lex_result(source, special_spans, comments)
        return _unparseable_fallback(
            source,
            raw_bytes,
            rel_path,
            directives=directives,
            lex=py_lex,
            language="python",
            message=f"Python文字コード宣言の解決に失敗したためバイトハッシュへフォールバックした: {encoding_err}",
        )

    try:
        tree = ast.parse(py_bytes, filename=rel_path)
    except (SyntaxError, ValueError, RecursionError, UnicodeError) as e:
        py_lex = _build_python_lex_result(source, special_spans, comments)
        return _unparseable_fallback(
            source,
            raw_bytes,
            rel_path,
            directives=directives,
            lex=py_lex,
            language="python",
            message=f"Python構文解析に失敗したためバイトハッシュへフォールバックした: {e}",
        )

    if not directives:
        return [], [], False

    bindings: list[dict[str, Any]] = []
    diagnostics: list[dict[str, Any]] = []
    file_directives = [d for d in directives if d.kind == "file"]
    symbol_directives = [d for d in directives if d.kind == "symbol"]
    range_directives = [d for d in directives if d.kind in ("start", "end", "end_empty")]

    if file_directives:
        all_file_ids = list(dict.fromkeys(i for d in file_directives for i in d.ids))
        norm_mod = _dump_python_ast_without_docstrings(tree)
        bindings.append(
            {
                "path": rel_path,
                "symbol": "<file>",
                "scope": "file",
                "start_line": 1,
                "end_line": max(1, len(lines)),
                "ids": all_file_ids,
                "shape_hash": _sha256_text(norm_mod),
                "raw_hash": _sha256_bytes(raw_bytes),
                "language": "python",
                "parse_mode": "ast",
            }
        )

    if symbol_directives:
        symbols = _collect_python_symbols(tree, decorator_spans)
        grouped: dict[tuple[str, int, int], dict[str, Any]] = {}
        for d in symbol_directives:
            scan_line = d.line + 1
            target_sym = None
            while scan_line <= len(lines):
                stripped = lines[scan_line - 1].strip()
                if stripped == "" or scan_line in comment_lines:
                    scan_line += 1
                    continue
                matches = [s for s in symbols if scan_line in s[4]]
                if matches:
                    matches.sort(key=lambda s: (s[3] - s[2], s[2]))
                    target_sym = matches[0]
                    break
                break

            if target_sym is None:
                diagnostics.append(
                    _diag(
                        "orphaned_anchor",
                        "error",
                        "アンカーの後続に帰属可能なシンボル定義が存在しない",
                        path=rel_path,
                        line=d.line,
                        ids=d.ids,
                    )
                )
                continue

            node, qname, start_line, end_line, _ = target_sym
            key = (qname, start_line, end_line)
            if key not in grouped:
                norm_dump = _dump_python_ast_without_docstrings(node)
                raw_slice = "\n".join(lines[start_line - 1 : end_line])
                grouped[key] = {
                    "path": rel_path,
                    "symbol": qname,
                    "scope": "symbol",
                    "start_line": start_line,
                    "end_line": end_line,
                    "ids": [],
                    "shape_hash": _sha256_text(norm_dump),
                    "raw_hash": _sha256_text(raw_slice),
                    "language": "python",
                    "parse_mode": "ast",
                }
            for i in d.ids:
                if i not in grouped[key]["ids"]:
                    grouped[key]["ids"].append(i)
        bindings.extend(grouped.values())

    if range_directives:
        py_lex = _build_python_lex_result(source, special_spans, comments, python_tokens=py_tokens)
        range_bnds, range_diags = _extract_range_bindings(
            source, rel_path, range_directives, py_lex, language="python", parse_mode="range_semantic"
        )
        bindings.extend(range_bnds)
        diagnostics.extend(range_diags)

    return bindings, diagnostics, False


# ---------------------------------------------------------------------------
# 4. Layer 2: 構文非依存の汎用範囲層（言語別コメント／文字列字句分離）
# ---------------------------------------------------------------------------


def _scan_escaped_quote_detail(
    src: str,
    start: int,
    quote: str,
    *,
    allow_multiline: bool,
    allow_escaped_newline: bool = False,
    reject_form_feed: bool = False,
    css_escapes: bool = False,
) -> tuple[int | None, int]:
    """バックスラッシュエスケープ付き引用符を走査し、(終端直後 or None, 失敗時の回復開始位置) を返す。"""
    j, n = start + 1, len(src)
    while j < n:
        c = src[j]
        if c == "\\":
            if j + 1 >= n:
                return None, n
            nxt_c = src[j + 1]
            if nxt_c in ("\n", "\r") or (reject_form_feed and nxt_c == "\f"):
                next_after = j + 3 if (nxt_c == "\r" and j + 2 < n and src[j + 2] == "\n") else j + 2
                if not allow_escaped_newline:
                    return None, next_after
                j = next_after
                continue
            if css_escapes:
                # W3C CSS Syntax §4.3.5 / §4.3.7: 16進エスケープ終端の単一空白（LF/CR/CRLF/FF含む）を消費する
                esc_end = _consume_css_escape(src, j)
                if esc_end is None:
                    return None, n
                j = esc_end
                continue
            j += 2
            continue
        if c == quote:
            return j + 1, j + 1
        if c in ("\n", "\r") and not allow_multiline:
            next_after = j + 2 if (c == "\r" and j + 1 < n and src[j + 1] == "\n") else j + 1
            return None, next_after
        if c == "\f" and reject_form_feed:
            return None, j + 1
        j += 1
    return None, n


def _scan_escaped_quote(
    src: str,
    start: int,
    quote: str,
    *,
    allow_multiline: bool,
    allow_escaped_newline: bool = False,
    reject_form_feed: bool = False,
    css_escapes: bool = False,
) -> int | None:
    """バックスラッシュエスケープ付き引用符の終端直後オフセットを返す（未閉なら None）。"""
    end_pos, _ = _scan_escaped_quote_detail(
        src,
        start,
        quote,
        allow_multiline=allow_multiline,
        allow_escaped_newline=allow_escaped_newline,
        reject_form_feed=reject_form_feed,
        css_escapes=css_escapes,
    )
    return end_pos


_HEX_DIGITS: frozenset[str] = frozenset("0123456789abcdefABCDEF")


def _translate_java_unicode_escapes(src: str) -> tuple[str, list[tuple[int, int]], int | None]:
    r"""Java JLS §3.3 に従い、字句解析に先行して Unicode エスケープ `\u+XXXX` を展開する。

    JLS §3.3 の適格性規則どおり、直前の変換結果文字が Unicode エスケープ由来か、
    そうでなければ変換結果末尾の連続 `\`（生入力・`\u005c` 由来を問わない）が偶数個かを判定する。
    不正な `\u` 並びは JLS 違反として失敗位置を返す。
    """
    if "\\" not in src:
        return src, [], None

    out_chars: list[str] = []
    spans: list[tuple[int, int]] = []
    first_err: int | None = None
    last_from_escape = False
    trailing_backslashes = 0
    i, n = 0, len(src)

    while i < n:
        ch = src[i]
        if ch == "\\":
            eligible = last_from_escape or (trailing_backslashes % 2 == 0)
            if eligible and i + 1 < n and src[i + 1] == "u":
                j = i + 1
                while j < n and src[j] == "u":
                    j += 1
                if j + 4 > n or any(h not in _HEX_DIGITS for h in src[j : j + 4]):
                    # 最初の不正位置を記録しつつ翻訳と位置対応表はファイル末尾まで完走させ、前後・同行・ブロック内のアンカー検査を維持する
                    if first_err is None:
                        first_err = i
                    out_chars.append("\\")
                    spans.append((i, i + 1))
                    last_from_escape = False
                    trailing_backslashes += 1
                    i += 1
                    continue
                decoded_ch = chr(int(src[j : j + 4], 16))
                # 有効な UTF-16 サロゲートペア（上位 0xD800..0xDBFF＋下位 0xDC00..0xDFFF）を単一スカラー値へ結合する
                if (
                    0xDC00 <= ord(decoded_ch) <= 0xDFFF
                    and out_chars
                    and 0xD800 <= ord(out_chars[-1]) <= 0xDBFF
                ):
                    hi = ord(out_chars[-1])
                    lo = ord(decoded_ch)
                    out_chars[-1] = chr(0x10000 + ((hi - 0xD800) << 10) + (lo - 0xDC00))
                    spans[-1] = (spans[-1][0], j + 4)
                else:
                    out_chars.append(decoded_ch)
                    spans.append((i, j + 4))
                last_from_escape = True
                trailing_backslashes = (trailing_backslashes + 1) if decoded_ch == "\\" else 0
                i = j + 4
                continue
            out_chars.append("\\")
            spans.append((i, i + 1))
            last_from_escape = False
            trailing_backslashes += 1
            i += 1
            continue

        out_chars.append(ch)
        spans.append((i, i + 1))
        last_from_escape = False
        trailing_backslashes = 0
        i += 1

    return "".join(out_chars), spans, first_err


_GO_RUNE_RE: re.Pattern[str] = re.compile(
    r"'(?:\\(?:[0-7]{3}|x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4}|U[0-9a-fA-F]{8}|[^\n\r])|[^'\\\n\r])'"
)
_JAVA_CHAR_RE: re.Pattern[str] = re.compile(
    r"'(?:\\(?:[0-3]?[0-7]{1,2}|[^\n\r])|[^'\\\n\r])'"
)


def _match_java_text_block_end(src: str, pos: int) -> int | None:
    """`pos` から始まる閉じた Java テキストブロック（\"\"\"...\"\"\"）の終端直後を返す。"""
    if src[pos : pos + 3] != '"""':
        return None
    m_jtb = re.match(r'"""[ \t\f]*(?:\r\n|\n|\r)', src[pos:])
    if not m_jtb:
        return None
    j, n = pos + m_jtb.end(), len(src)
    while j < n:
        if src[j] == "\\":
            j += 2
            continue
        if src[j : j + 3] == '"""':
            return j + 3
        j += 1
    return None


def _match_local_go_java_string_end(
    src: str,
    pos: int,
    *,
    is_go: bool = False,
    is_java: bool = False,
) -> tuple[int, str] | None:
    """`pos` から始まる閉じた Go/Java 文字列の `(終端直後, 区切り文字)` を返す。

    Go・Java は `return"x"` のようにキーワードや識別子直後に空白なしで文字列を置けるため、
    前後文字の識別子制限は課さず、リテラル自身の閉合のみを判定する。
    """
    c = src[pos]
    if is_java and c == '"' and src[pos : pos + 3] == '"""':
        tb_end = _match_java_text_block_end(src, pos)
        if tb_end is not None:
            return tb_end, '"""'
    if c == '"':
        end_dq = _scan_escaped_quote(src, pos, '"', allow_multiline=False, allow_escaped_newline=False)
        if end_dq is not None:
            return end_dq, '"'
    if is_go and c == "`":
        close_bt = src.find("`", pos + 1)
        if close_bt != -1:
            return close_bt + 1, "`"
    return None


def _scan_single_char_recovery_offsets(
    src: str,
    quote_pos: int,
    *,
    is_go: bool = False,
    is_java: bool = False,
) -> tuple[int, ...]:
    """不正な Go ルーン／Java 文字リテラルの回復開始オフセット候補を返す。

    構文破損行で単一引用符の閉じ位置（`j + 1`）と、手前にある閉じた文字列またはコメントの
    開始位置の双方があり得る場合は、Fail-Closed 規約に従い両方の回復起点を返して違反アンカーの
    見逃しを防ぐ。正常な Go ルーン／Java 文字リテラルは先に確定するため本関数へは到達しない。
    """
    n = len(src)
    j = quote_pos + 1
    line_end = _find_line_end(src, quote_pos)
    first_str_pos: int | None = None
    first_comment_pos: int | None = None
    while j < line_end:
        c = src[j]
        if c == "'":
            first_alt = first_str_pos if first_str_pos is not None else first_comment_pos
            if first_alt is None:
                return (j + 1,)
            return (j + 1, first_alt)
        if (
            first_str_pos is None
            and first_comment_pos is None
            and c == "/"
            and j + 1 < line_end
            and src[j + 1] in ("/", "*")
        ):
            first_comment_pos = j
        if first_str_pos is None and first_comment_pos is None and (c == '"' or (is_go and c == "`")):
            if _match_local_go_java_string_end(src, j, is_go=is_go, is_java=is_java) is not None:
                first_str_pos = j
        if c == "\\" and j + 1 < line_end and src[j + 1] in ("\\", "'"):
            # 破損単一引用符内で実在する `\\`・`\'` のみ飛ばし、不正エスケープ直後の `/`・`"`・`` ` `` は回復候補に残す
            j += 2
            continue
        j += 1
    if first_str_pos is not None:
        return (first_str_pos,)
    if first_comment_pos is not None:
        return (first_comment_pos,)
    if line_end < n:
        next_line = (
            line_end + 2
            if (src[line_end] == "\r" and line_end + 1 < n and src[line_end + 1] == "\n")
            else line_end + 1
        )
        return (next_line,)
    return (n,)


def _consume_css_bad_url_end(src: str, start: int) -> int:
    """W3C CSS Syntax §4.3.14 に従い、bad-url 残余を未エスケープ `)` 直後または EOF まで消費する。"""
    k, n = start, len(src)
    while k < n:
        c = src[k]
        if c == ")":
            return k + 1
        if c == "\\":
            esc_end = _consume_css_escape(src, k)
            if esc_end is None:
                # W3C CSS Syntax §4.3.14: `\` 直後が改行／EOF の場合は `\` 単体のみ消費して次の未エスケープ `)` を探す
                k += 1
                continue
            k = esc_end
            continue
        k += 1
    return n


def _decode_css_escape(src: str, pos: int) -> tuple[int, str] | None:
    r"""W3C CSS Syntax §4.3.7 に従い、`\` 開始の CSS エスケープをデコードして (終端直後, 展開文字) を返す。"""
    n = len(src)
    nxt = pos + 1
    if nxt >= n or src[nxt] in ("\n", "\r", "\f"):
        return None
    if src[nxt] in _HEX_DIGITS:
        k = nxt
        limit = min(n, nxt + 6)
        while k < limit and src[k] in _HEX_DIGITS:
            k += 1
        cp = int(src[nxt:k], 16)
        # 1〜6 桁の 16 進数字列の直後にある単一空白（CRLF は 1 空白扱い）もエスケープ終端として消費する
        if k < n:
            if src[k] == "\r":
                k += 2 if (k + 1 < n and src[k + 1] == "\n") else 1
            elif src[k] in (" ", "\t", "\n", "\f"):
                k += 1
        decoded = "\ufffd" if (cp == 0 or 0xD800 <= cp <= 0xDFFF or cp > 0x10FFFF) else chr(cp)
        return k, decoded
    return nxt + 1, src[nxt]


def _consume_css_escape(src: str, pos: int) -> int | None:
    r"""W3C CSS Syntax §4.3.7 に従い、`\` 開始の CSS エスケープ終端直後を返す（不正改行・EOF なら None）。"""
    res = _decode_css_escape(src, pos)
    return None if res is None else res[0]


def _starts_css_ident(src: str, pos: int) -> bool:
    """W3C CSS Syntax §4.3.9 に従い、pos から CSS 識別子列が開始するか判定する。"""
    n = len(src)
    if pos >= n:
        return False
    c = src[pos]
    if ("a" <= c <= "z") or ("A" <= c <= "Z") or c == "_" or ord(c) >= 0x80:
        return True
    if c == "\\":
        return _consume_css_escape(src, pos) is not None
    if c == "-" and pos + 1 < n:
        nxt = src[pos + 1]
        if ("a" <= nxt <= "z") or ("A" <= nxt <= "Z") or nxt in ("_", "-") or ord(nxt) >= 0x80:
            return True
        if nxt == "\\":
            return _consume_css_escape(src, pos + 1) is not None
    return False


def _consume_css_ident_token(src: str, pos: int) -> tuple[int, str]:
    """W3C CSS Syntax §4.3.4 / §4.3.12 に従い、エスケープを展開しつつ CSS 識別子 1 トークンを消費する。"""
    n = len(src)
    k = pos
    chars: list[str] = []
    while k < n:
        c = src[k]
        if c == "\\":
            dec = _decode_css_escape(src, k)
            if dec is None:
                break
            k, ch_dec = dec
            chars.append(ch_dec)
            continue
        if ("0" <= c <= "9") or ("a" <= c <= "z") or ("A" <= c <= "Z") or c in ("_", "-") or ord(c) >= 0x80:
            chars.append(c)
            k += 1
            continue
        break
    return k, "".join(chars)


def _lex_c_family_source(src: str, ext: str) -> _LexResult:
    """Go/Java/CSS 系ソースからコメントと文字列を字句分離する。"""
    is_go, is_css = ext == ".go", ext == ".css"
    is_java = ext == ".java"
    b = _LexBuilder(
        src,
        preserve_comment_space=False,
        default_comment_kind="css_comment" if is_css else "comment",
    )
    # W3C CSS Syntax §4.3.5: CSS 文字列はエスケープ済み改行のみ継続可とし、生の改行・FF は未閉文字列とする
    allows_multiline_dq = False
    allows_multiline_sq = False

    work_src = src
    orig_spans: list[tuple[int, int]] = []
    java_u_err: int | None = None
    if is_java:
        decoded, orig_spans, java_u_err = _translate_java_unicode_escapes(src)
        work_src = decoded
        b.decoded_src = decoded
        b.orig_spans = orig_spans
    elif is_css and "\x00" in src:
        # W3C CSS Syntax §3.3: U+0000 を U+FFFD へ 1:1 前処理し、識別子・url() 判定を一貫させる
        work_src = src.replace("\x00", "\ufffd")

    def _m_start(idx: int) -> int:
        if not orig_spans:
            return idx
        return orig_spans[idx][0] if idx < len(orig_spans) else len(src)

    def _m_end(idx: int) -> int:
        if not orig_spans:
            return idx
        return orig_spans[idx - 1][1] if idx > 0 else 0

    def _add_mapped_comment(c_start_idx: int, c_end_idx: int) -> None:
        if not orig_spans:
            b.add_comment(c_start_idx, c_end_idx, text=src[c_start_idx:c_end_idx])
            return
        # Java の Unicode エスケープ展開後コメントは各論理行の先頭を orig_spans で原文物理行へ逆変換する
        b.add_comment(_m_start(c_start_idx), _m_end(c_end_idx), record_anchor=False)
        decoded_text = work_src[c_start_idx:c_end_idx]
        pos = 0
        line_idx = 0
        for m_nl in re.finditer(r"\r\n|\n|\r", decoded_text):
            sub_text = decoded_text[pos : m_nl.start()]
            if sub_text:
                line_no, col_no = _offset_to_line_col(b.line_starts, _m_start(c_start_idx + pos))
                if line_idx > 0 and _BARE_END_INNER_LINE_RE.match(sub_text):
                    b.comments.append((line_no, col_no, "/* @seihon-end */"))
                else:
                    b.comments.append((line_no, col_no, sub_text))
            pos = m_nl.end()
            line_idx += 1
        tail_text = decoded_text[pos:]
        if tail_text:
            line_no, col_no = _offset_to_line_col(b.line_starts, _m_start(c_start_idx + pos))
            if line_idx > 0 and _BARE_END_INNER_LINE_RE.match(tail_text):
                b.comments.append((line_no, col_no, "/* @seihon-end */"))
            else:
                b.comments.append((line_no, col_no, tail_text))

    n = len(work_src)
    i = 0
    while i < n:
        ch = work_src[i]
        nxt = work_src[i + 1] if i + 1 < n else ""

        # W3C CSS Syntax §4.3.1/§4.3.3: CDO（<!--）・CDC（-->）・hash・at-keyword・dimension を先に消費し、
        # 独立した url(...) 関数の判定と誤認しない（<!--url(...) は保護、1url/#url/@url は非保護）
        if is_css and work_src[i : i + 4] == "<!--":
            i += 4
            continue

        if is_css and work_src[i : i + 3] == "-->":
            i += 3
            continue

        if is_css and ch == "#":
            j_hash = i + 1
            while j_hash < n:
                hc = work_src[j_hash]
                if hc == "\\":
                    esc_end = _consume_css_escape(work_src, j_hash)
                    if esc_end is None:
                        break
                    j_hash = esc_end
                    continue
                if ("0" <= hc <= "9") or ("a" <= hc <= "z") or ("A" <= hc <= "Z") or hc in ("_", "-") or ord(hc) >= 0x80:
                    j_hash += 1
                    continue
                break
            if j_hash > i + 1:
                if "\\" in work_src[i:j_hash]:
                    b.add_css_escape_ident(_m_start(i), _m_end(j_hash))
                i = j_hash
                continue

        if is_css and ch == "@" and _starts_css_ident(work_src, i + 1):
            at_end, _ = _consume_css_ident_token(work_src, i + 1)
            if at_end > i + 1:
                if "\\" in work_src[i:at_end]:
                    b.add_css_escape_ident(_m_start(i), _m_end(at_end))
                i = at_end
                continue

        if is_css and (
            ("0" <= ch <= "9")
            or (ch == "." and ("0" <= nxt <= "9"))
            or (ch in ("+", "-") and (("0" <= nxt <= "9") or (nxt == "." and i + 2 < n and ("0" <= work_src[i + 2] <= "9"))))
        ):
            m_css_num = re.match(r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?", work_src[i:], re.ASCII)
            if m_css_num:
                num_end = i + m_css_num.end()
                if _starts_css_ident(work_src, num_end):
                    dim_end, _ = _consume_css_ident_token(work_src, num_end)
                    if dim_end > num_end:
                        if "\\" in work_src[num_end:dim_end]:
                            b.add_css_escape_ident(_m_start(num_end), _m_end(dim_end))
                        i = dim_end
                        continue
                i = num_end
                continue

        # W3C CSS Syntax §4.3.4: エスケープ済み識別子（u\72l 等）を含めて url(...) 関数を判定し閉じ括弧まで保護する
        if is_css and _starts_css_ident(work_src, i):
            ident_end, ident_val = _consume_css_ident_token(work_src, i)
            if ident_end == i:
                i += 1
                continue
            if ident_val.lower() != "url" or ident_end >= n or work_src[ident_end] != "(":
                # W3C CSS Syntax §4.3.7: エスケープを含む識別子の終端空白は字句要素であり、後続の子孫結合子と合体圧縮させない
                if "\\" in work_src[i:ident_end]:
                    b.add_css_escape_ident(_m_start(i), _m_end(ident_end))
                i = ident_end
                continue
            j_url = ident_end + 1
            while j_url < n and work_src[j_url] in (" ", "\t", "\n", "\r", "\f"):
                j_url += 1
            if j_url < n and work_src[j_url] in ('"', "'"):
                # W3C CSS Syntax §4.3.4 / §4.3.2: 引用符付き url("...") は function-token であり、
                # 文字列終了後〜閉じ括弧 `)` の間の空白および閉鎖済み `/* ... */` コメントを正常分離する
                q_end, q_rec = _scan_escaped_quote_detail(
                    work_src,
                    j_url,
                    work_src[j_url],
                    allow_multiline=False,
                    allow_escaped_newline=True,
                    reject_form_feed=True,
                    css_escapes=True,
                )
                if q_end is None:
                    return b.fail("unterminated_css_url", _m_start(i), recovery_offset=_m_start(q_rec))
                if "\\" in work_src[i:ident_end]:
                    b.add_css_escape_ident(_m_start(i), _m_end(ident_end))
                b.add_string(_m_start(j_url), _m_end(q_end))
                k_after = q_end
                while k_after < n:
                    if work_src[k_after] in (" ", "\t", "\n", "\r", "\f"):
                        k_after += 1
                        continue
                    if work_src[k_after : k_after + 2] == "/*":
                        c_end = work_src.find("*/", k_after + 2)
                        if c_end == -1:
                            return b.fail("unterminated_block_comment", _m_start(k_after))
                        b.add_comment(_m_start(k_after), _m_end(c_end + 2))
                        k_after = c_end + 2
                        continue
                    break
                if k_after >= n or work_src[k_after] != ")":
                    return b.fail("unterminated_css_url", _m_start(i), recovery_offset=_m_start(k_after))
                i = k_after + 1
                continue
            # W3C CSS Syntax §4.3.6: 引用符なし url(...) は末尾の空白・改行の直後に `)` が来れば正常終了
            k_url = j_url
            close_url = -1
            while k_url < n:
                uc = work_src[k_url]
                if uc == "\\":
                    esc_end = _consume_css_escape(work_src, k_url)
                    if esc_end is None:
                        bad_end = _consume_css_bad_url_end(work_src, k_url + 1)
                        return b.fail("unterminated_css_url", _m_start(i), recovery_offset=_m_start(bad_end))
                    k_url = esc_end
                    continue
                if uc in (" ", "\t", "\n", "\r", "\f"):
                    k_after = k_url
                    while k_after < n and work_src[k_after] in (" ", "\t", "\n", "\r", "\f"):
                        k_after += 1
                    if k_after < n and work_src[k_after] == ")":
                        close_url = k_after
                        break
                    bad_end = _consume_css_bad_url_end(work_src, k_after)
                    return b.fail("unterminated_css_url", _m_start(i), recovery_offset=_m_start(bad_end))
                if uc in ('"', "'", "("):
                    bad_end = _consume_css_bad_url_end(work_src, k_url)
                    return b.fail("unterminated_css_url", _m_start(i), recovery_offset=_m_start(bad_end))
                if uc == ")":
                    close_url = k_url
                    break
                k_url += 1
            if close_url == -1:
                return b.fail("unterminated_css_url", _m_start(i), recovery_offset=len(src))
            b.add_string(_m_start(i), _m_end(close_url + 1))
            i = close_url + 1
            continue

        if not is_css and ch == "/" and nxt == "/":
            end = _find_line_end(work_src, i)
            _add_mapped_comment(i, end)
            i = end
            continue

        if ch == "/" and nxt == "*":
            close_idx = work_src.find("*/", i + 2)
            if close_idx == -1:
                return b.fail("unterminated_block_comment", _m_start(i))
            end = close_idx + 2
            _add_mapped_comment(i, end)
            i = end
            continue

        # Java テキストブロック（"""..."""、JLS §3.10.6 の開始区切り空白は SP/HT/FF）
        if is_java and ch == '"' and work_src[i : i + 3] == '"""':
            m_jtb = re.match(r'"""[ \t\f]*(?:\r\n|\n|\r)', work_src[i:])
            if m_jtb:
                j, closed = i + m_jtb.end(), False
                while j < n:
                    if work_src[j] == "\\":
                        j += 2
                        continue
                    if work_src[j : j + 3] == '"""':
                        closed, j = True, j + 3
                        break
                    j += 1
                if not closed:
                    return b.fail("unterminated_java_text_block", _m_start(i), recovery_offset=len(src))
                b.add_string(_m_start(i), _m_end(j))
                i = j
                continue

        if ch == '"':
            end_q, rec_q = _scan_escaped_quote_detail(
                work_src,
                i,
                '"',
                allow_multiline=allows_multiline_dq,
                allow_escaped_newline=is_css,
                reject_form_feed=is_css,
                css_escapes=is_css,
            )
            if end_q is None:
                return b.fail("unterminated_double_quote", _m_start(i), recovery_offset=_m_start(rec_q))
            b.add_string(_m_start(i), _m_end(end_q))
            i = end_q
            continue

        if ch == "'":
            if is_go or is_java:
                m_sc = (_GO_RUNE_RE if is_go else _JAVA_CHAR_RE).match(work_src, i)
                if m_sc:
                    end_sc = m_sc.end()
                    b.add_string(_m_start(i), _m_end(end_sc))
                    i = end_sc
                    continue
                rec_offsets = _scan_single_char_recovery_offsets(work_src, i, is_go=is_go, is_java=is_java)
                mapped_offsets = tuple(dict.fromkeys(_m_start(off) for off in rec_offsets))
                return b.fail(
                    "unterminated_single_quote",
                    _m_start(i),
                    recovery_offset=mapped_offsets[0],
                    alt_recovery_offsets=mapped_offsets[1:],
                )
            end_q, rec_q = _scan_escaped_quote_detail(
                work_src,
                i,
                "'",
                allow_multiline=allows_multiline_sq,
                allow_escaped_newline=is_css,
                reject_form_feed=is_css,
                css_escapes=is_css,
            )
            if end_q is None:
                return b.fail("unterminated_single_quote", _m_start(i), recovery_offset=_m_start(rec_q))
            b.add_string(_m_start(i), _m_end(end_q))
            i = end_q
            continue

        if is_go and ch == "`":
            close_pos = work_src.find("`", i + 1)
            if close_pos == -1:
                return b.fail("unterminated_go_raw_string", _m_start(i), recovery_offset=len(src))
            b.add_string(_m_start(i), _m_end(close_pos + 1))
            i = close_pos + 1
            continue

        i += 1

    if java_u_err is not None:
        # ファイル末尾まで全コメント・セグメント抽出済みのため fail_offset=len(src) として二重回復走査を防ぐ
        b.flush_code(len(src))
        return b.fail("invalid_java_unicode_escape", len(src))

    return b.finish()

def _iter_source_lines(src: str, line_starts: list[int]) -> list[tuple[int, int, int, int]]:
    """(1始まり行番号, line_start, line_end, next_start) の一覧を返す。"""
    if not src:
        return []
    has_trailing_empty = len(line_starts) > 1 and line_starts[-1] == len(src)
    count = len(line_starts) - 1 if has_trailing_empty else len(line_starts)
    out: list[tuple[int, int, int, int]] = []
    for idx in range(count):
        ls = line_starts[idx]
        le = _find_line_end(src, ls)
        ns = line_starts[idx + 1] if idx + 1 < len(line_starts) else len(src)
        out.append((idx + 1, ls, le, ns))
    return out


# 最初の `*/` を越えた実コード混在行や C# U+0085・ECMAScript U+2028/U+2029・PHP `?>` 混在行を専用コメント行から除外する
# ECMAScript §12.2（Zs＋TAB/VT/FF/FEFF）・C# §6.3.4（Zs＋TAB/VT/FF）・C/C++/SCSS（SP/HT/FF/VT）の言語別空白規則に従う
_JSX_MARKER_LINE_RE = re.compile(
    rf"^[{_ECMA_WS_CLASS}]*(?:(?P<line>//[^\u0085\u2028\u2029]*)"
    rf"|(?P<block>/\*(?:(?!\*/)[^\u0085\u2028\u2029])*\*/)[{_ECMA_WS_CLASS}]*"
    rf"|\{{[{_ECMA_WS_CLASS}]*(?P<jsx>/\*(?:(?!\*/)[^\u0085\u2028\u2029])*\*/)[{_ECMA_WS_CLASS}]*\}}[{_ECMA_WS_CLASS}]*)$"
)
_JS_MARKER_LINE_RE = re.compile(
    rf"^[{_ECMA_WS_CLASS}]*(?:(?P<line>//[^\u0085\u2028\u2029]*)"
    rf"|(?P<block>/\*(?:(?!\*/)[^\u0085\u2028\u2029])*\*/)[{_ECMA_WS_CLASS}]*)$"
)
_CS_MARKER_LINE_RE = re.compile(
    rf"^[{_CS_WS_CLASS}]*(?:(?P<line>//[^\u0085\u2028\u2029]*)"
    rf"|(?P<block>/\*(?:(?!\*/)[^\u0085\u2028\u2029])*\*/)[{_CS_WS_CLASS}]*)$"
)
_SLASH_MARKER_LINE_RE = re.compile(
    r"^[ \t\f\v]*(?:(?P<line>//[^\u0085\u2028\u2029]*)"
    r"|(?P<block>/\*(?:(?!\*/)[^\u0085\u2028\u2029])*\*/)[ \t\f\v]*)$"
)
_PHP_MARKER_LINE_RE = re.compile(
    r"^[ \t]*(?:(?P<line>//(?:(?!\?>)[^\u0085\u2028\u2029])*)"
    r"|(?P<block>/\*(?:(?!\*/)[^\u0085\u2028\u2029])*\*/)[ \t]*"
    r"|(?P<hash>#(?!\[)(?:(?!\?>)[^\u0085\u2028\u2029])*))$"
)
_HASH_MARKER_LINE_RE = re.compile(r"^[ \t]*(?P<hash>#[^\u0085\u2028\u2029]*)$")
_RUBY_MARKER_LINE_RE = re.compile(r"^[ \t\f\v]*(?P<hash>#[^\u0085\u2028\u2029]*)$")
# MySQL 実行コメント `/*!...*/` は実コードのため SQL 専用コメント行マーカーから除外する
_SQL_MARKER_LINE_RE = re.compile(
    r"^[ \t\f\v]*(?:(?P<line>--[^\u0085\u2028\u2029]*)"
    r"|(?P<block>/\*(?!!)(?:(?!\*/)[^\u0085\u2028\u2029])*\*/)[ \t\f\v]*)$"
)
# HTML5 の短縮終端（<!-->, <!--->）や不正終端（--!>）を挟んだ実要素混在行を専用コメント行から除外し、ASCII 空白の FF を許容する
_HTML_MARKER_LINE_RE = re.compile(
    r"^[ \t\f]*(?P<block><!--(?!>|->)(?:(?!-->|--!>)[^\u0085\u2028\u2029])*-->)[ \t\f]*$"
)
_RUST_MARKER_LINE_RE = re.compile(
    rf"^[{_RUST_WS_CLASS}]*(?:(?P<line>//[^\u0085\u2028\u2029]*)"
    rf"|(?P<block>/\*(?:(?!\*/|/\*)[^\u0085\u2028\u2029])*\*/)[{_RUST_WS_CLASS}]*)$"
)


def _lex_raw_range_source(src: str, ext: str) -> _LexResult:
    """Layer 2B（構文依存言語）: 専用コメント行からのみマーカーを抽出し、本文は生テキストとして保持する。"""
    line_starts = _compute_line_starts(src)
    comments: list[tuple[int, int, str]] = []
    if ext in (".jsx", ".tsx"):
        line_re = _JSX_MARKER_LINE_RE
    elif ext in (".ts", ".js", ".mjs", ".cjs"):
        line_re = _JS_MARKER_LINE_RE
    elif ext == ".cs":
        line_re = _CS_MARKER_LINE_RE
    elif ext == ".rs":
        line_re = _RUST_MARKER_LINE_RE
    elif ext in (".scss", ".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp"):
        line_re = _SLASH_MARKER_LINE_RE
    elif ext == ".php":
        line_re = _PHP_MARKER_LINE_RE
    elif ext == ".sql":
        line_re = _SQL_MARKER_LINE_RE
    elif ext in (".html", ".htm"):
        line_re = _HTML_MARKER_LINE_RE
    elif ext == ".rb":
        line_re = _RUBY_MARKER_LINE_RE
    else:
        line_re = _HASH_MARKER_LINE_RE

    for lineno, ls, le, _ in _iter_source_lines(src, line_starts):
        line = src[ls:le]
        m = line_re.match(line)
        if m is None:
            continue
        marker_text = ""
        col = 0
        for gname in ("line", "block", "jsx", "hash"):
            if gname in m.groupdict() and m.group(gname):
                marker_text = m.group(gname)
                col = m.start(gname)
                break
        if _ANCHOR_TAG_RE.search(marker_text) or _BARE_END_COMMENT_RE.match(marker_text):
            comments.append((lineno, col, marker_text))

    segments = [(0, len(src), "string")] if src else []
    return _LexResult(segments=segments, comments=comments, line_starts=line_starts, preserve_relative_indent=True)


def _is_xml_name_start_char(ch: str) -> bool:
    """W3C XML 1.0 (5th Ed.) §2.3 Production [4] の NameStartChar に一致するか判定する。"""
    cp = ord(ch)
    return (
        ch == ":"
        or ch == "_"
        or (0x41 <= cp <= 0x5A)
        or (0x61 <= cp <= 0x7A)
        or (0xC0 <= cp <= 0xD6)
        or (0xD8 <= cp <= 0xF6)
        or (0xF8 <= cp <= 0x2FF)
        or (0x370 <= cp <= 0x37D)
        or (0x37F <= cp <= 0x1FFF)
        or (0x200C <= cp <= 0x200D)
        or (0x2070 <= cp <= 0x218F)
        or (0x2C00 <= cp <= 0x2FEF)
        or (0x3001 <= cp <= 0xD7FF)
        or (0xF900 <= cp <= 0xFDCF)
        or (0xFDF0 <= cp <= 0xFFFD)
        or (0x10000 <= cp <= 0xEFFFF)
    )


def _lex_markup_source(src: str, ext: str) -> _LexResult:
    """XML / SVG（XML 1.0 単一仕様）からコメント・CDATA・処理命令・DTD内部サブセット・属性文字列を分離する。"""
    del ext
    b = _LexBuilder(src, default_comment_kind="markup_comment")
    i, n = 0, len(src)
    in_tag = False
    in_doctype = False
    in_dtd_subset = False
    doctype_start = -1

    while i < n:
        if in_tag:
            ch = src[i]
            if ch in ('"', "'"):
                close_idx = src.find(ch, i + 1)
                if close_idx == -1:
                    return b.fail("unterminated_attribute_string", i, recovery_offset=len(src))
                b.add_string(i, close_idx + 1)
                i = close_idx + 1
            else:
                if ch == ">":
                    in_tag = False
                i += 1
            continue

        if in_doctype and not in_dtd_subset:
            ch = src[i]
            if ch in ('"', "'"):
                close_idx = src.find(ch, i + 1)
                if close_idx == -1:
                    return b.fail("unterminated_attribute_string", i, recovery_offset=len(src))
                b.add_string(i, close_idx + 1)
                i = close_idx + 1
            elif ch == "[":
                in_dtd_subset = True
                i += 1
            elif ch == ">":
                in_doctype = False
                i += 1
            else:
                i += 1
            continue

        if in_dtd_subset and src[i] == "]":
            in_dtd_subset = False
            i += 1
            continue

        if src.startswith("<!--", i):
            close_idx = src.find("-->", i + 4)
            if close_idx == -1:
                return b.fail("unterminated_html_comment", i)
            b.add_comment(i, close_idx + 3)
            i = close_idx + 3
        elif (not in_dtd_subset) and src.startswith("<![CDATA[", i):
            close_idx = src.find("]]>", i + 9)
            if close_idx == -1:
                return b.fail("unterminated_cdata", i, recovery_offset=len(src))
            b.add_string(i, close_idx + 3)
            i = close_idx + 3
        elif src.startswith("<?", i):
            # XML 1.0 §2.6: 通常本文および DTD 内部サブセットの処理命令を `?>` まで保護する
            close_idx = src.find("?>", i + 2)
            if close_idx == -1:
                return b.fail("unterminated_processing_instruction", i, recovery_offset=len(src))
            b.add_string(i, close_idx + 2)
            i = close_idx + 2
        elif (
            (not in_dtd_subset)
            and src.startswith("<!DOCTYPE", i)
            and (i + 9 >= n or src[i + 9] in (" ", "\t", "\n", "\r", "["))
        ):
            in_doctype = True
            doctype_start = i
            i += 9
        elif src[i] == "<" and i + 1 < n and (src[i + 1] in ("/", "!") or _is_xml_name_start_char(src[i + 1])):
            in_tag = True
            i += 1
        else:
            i += 1

    if in_dtd_subset:
        return b.fail("unterminated_doctype_subset", doctype_start, recovery_offset=len(src))
    return b.finish()


def _lex_generic_source(source: str, ext: str) -> _LexResult:
    if ext in _RAW_RANGE_EXTS:
        return _lex_raw_range_source(source, ext)
    if ext in _MARKUP_EXTS:
        return _lex_markup_source(source, ext)
    return _lex_c_family_source(source, ext)


def _extract_unterminated_comment_lines(
    source: str,
    lex: _LexResult,
    fail_off: int,
    *,
    base_line_offset: int = 0,
    base_col_offset: int = 0,
) -> list[tuple[int, int, str]]:
    """未閉ブロック／XMLコメントの開始位置から末尾までの全論理行を (1始まり行番号, 列, テキスト) で返す。"""
    if lex.error_detail not in ("unterminated_block_comment", "unterminated_html_comment"):
        return []
    start_off = max(0, min(fail_off, len(source)))
    if start_off >= len(source):
        return []
    entries: list[tuple[int, int, str]] = []

    def _append(rel_line: int, col_no: int, text: str, is_continuation: bool) -> None:
        abs_line = base_line_offset + rel_line
        abs_col = (base_col_offset + col_no) if rel_line == 1 else col_no
        out_text = "/* @seihon-end */" if (is_continuation and _BARE_END_INNER_LINE_RE.match(text)) else text
        entries.append((abs_line, abs_col, out_text))

    if lex.decoded_src is not None and lex.orig_spans:
        spans = lex.orig_spans
        idx = bisect.bisect_left(spans, start_off, key=lambda span: span[0])
        if idx > 0 and spans[idx - 1][1] > start_off:
            idx -= 1
        tail_text_all = lex.decoded_src[idx:]
        pos = 0
        line_idx = 0
        for m_nl in re.finditer(r"\r\n|\n|\r", tail_text_all):
            sub_text = tail_text_all[pos : m_nl.start()]
            if sub_text and (idx + pos) < len(spans):
                rel_line, col_no = _offset_to_line_col(lex.line_starts, spans[idx + pos][0])
                _append(rel_line, col_no, sub_text, line_idx > 0)
            pos = m_nl.end()
            line_idx += 1
        rem_text = tail_text_all[pos:]
        if rem_text and (idx + pos) < len(spans):
            rel_line, col_no = _offset_to_line_col(lex.line_starts, spans[idx + pos][0])
            _append(rel_line, col_no, rem_text, line_idx > 0)
        return entries

    tail_raw = source[start_off:]
    pos = 0
    line_idx = 0
    for m_nl in re.finditer(r"\r\n|\n|\r", tail_raw):
        sub_text = tail_raw[pos : m_nl.start()]
        if sub_text:
            rel_line, col_no = _offset_to_line_col(lex.line_starts, start_off + pos)
            _append(rel_line, col_no, sub_text, line_idx > 0)
        pos = m_nl.end()
        line_idx += 1
    rem_text = tail_raw[pos:]
    if rem_text:
        rel_line, col_no = _offset_to_line_col(lex.line_starts, start_off + pos)
        _append(rel_line, col_no, rem_text, line_idx > 0)
    return entries


def _next_recovery_start_offset(source: str, lex: _LexResult, fail_off: int) -> int:
    """字句失敗位置の次の論理行先頭の原文オフセットを返す（Java の Unicode 改行・CSS の未エスケープ FF に対応）。"""
    if lex.recovery_offset is not None:
        return max(0, min(lex.recovery_offset, len(source)))
    clamped = max(0, min(fail_off, len(source)))
    if lex.decoded_src is not None and lex.orig_spans:
        spans = lex.orig_spans
        idx = bisect.bisect_left(spans, clamped, key=lambda span: span[0])
        if idx > 0 and spans[idx - 1][1] > clamped:
            idx -= 1
        dec = lex.decoded_src
        n_dec = len(dec)
        k = idx
        while k < n_dec and dec[k] not in ("\n", "\r"):
            k += 1
        if k >= n_dec:
            return len(source)
        next_dec = k + 2 if (dec[k] == "\r" and k + 1 < n_dec and dec[k + 1] == "\n") else k + 1
        if next_dec >= len(spans):
            return len(source)
        return spans[next_dec][0]

    fail_line, _ = _offset_to_line_col(lex.line_starts, clamped)
    return lex.line_starts[fail_line] if fail_line < len(lex.line_starts) else len(source)


def _next_recovery_start_offsets(source: str, lex: _LexResult, fail_off: int) -> tuple[int, ...]:
    """字句失敗位置からの回復開始オフセット候補（原文インデックス）を返す。"""
    primary = _next_recovery_start_offset(source, lex, fail_off)
    if not lex.alt_recovery_offsets:
        return (primary,)
    offsets: list[int] = [primary]
    for alt in lex.alt_recovery_offsets:
        clamped_alt = max(0, min(alt, len(source)))
        if clamped_alt not in offsets:
            offsets.append(clamped_alt)
    return tuple(offsets)


def _collect_recovery_generic(
    source: str,
    ext: str,
    lex: _LexResult,
) -> tuple[list[tuple[list[tuple[int, int, str]], _LexResult]], list[list[tuple[int, int, str]]], bool]:
    """字句失敗行の次論理行以降を字句エラー境界・分岐ごとの独立区間として回復走査する。

    未閉ブロック／XMLコメントは開始位置からファイル末尾まで全体がコメント領域のため、
    通常コードとしての後続再字句解析は行わず、開始位置〜EOF を単一の未閉コメントグループとして回収する。
    """
    recovered_groups: list[tuple[list[tuple[int, int, str]], _LexResult]] = []
    unterminated_groups: list[list[tuple[int, int, str]]] = []
    fail_off = max(0, min(lex.fail_offset, len(source))) if lex.fail_offset >= 0 else 0

    if lex.error_detail in ("unterminated_block_comment", "unterminated_html_comment"):
        entries = _extract_unterminated_comment_lines(source, lex, fail_off, base_line_offset=0)
        if entries:
            unterminated_groups.append(entries)
        return recovered_groups, unterminated_groups, False

    queue: list[int] = []
    seen_starts: set[int] = set()
    seen_unterminated: set[int] = set()

    def _enqueue(off: int) -> None:
        if 0 <= off < len(source) and off not in seen_starts:
            seen_starts.add(off)
            heapq.heappush(queue, off)

    for init_off in _next_recovery_start_offsets(source, lex, fail_off):
        _enqueue(init_off)

    # 重複開始位置の排除と上限ステップにより、複数破損行が連続しても計算量を線形域へ抑える
    max_steps = max(256, len(lex.line_starts) * 8)
    steps = 0
    while queue and steps < max_steps:
        start_off = heapq.heappop(queue)
        steps += 1
        base_line, base_col = _offset_to_line_col(lex.line_starts, start_off)
        base_line_offset = base_line - 1
        sub_source = source[start_off:]
        sub = _lex_generic_source(sub_source, ext)
        chunk_comments = [
            (
                base_line_offset + rel_line,
                (base_col + rel_col) if rel_line == 1 else rel_col,
                text,
            )
            for rel_line, rel_col, text in sub.comments
        ]
        if chunk_comments:
            chunk_segments = [
                (start_off + s_seg, start_off + e_seg, k_seg)
                for s_seg, e_seg, k_seg in sub.segments
            ]
            sub_fail_abs = (
                start_off + max(0, min(sub.fail_offset, len(sub_source)))
                if sub.is_unparseable and sub.fail_offset >= 0
                else len(source)
            )
            chunk_lex = _LexResult(
                segments=chunk_segments,
                comments=chunk_comments,
                line_starts=lex.line_starts,
                preserve_relative_indent=lex.preserve_relative_indent,
                preserve_comment_space=lex.preserve_comment_space,
                is_unparseable=True,
                error_detail=sub.error_detail,
                fail_offset=sub_fail_abs,
                decoded_src=lex.decoded_src,
                orig_spans=lex.orig_spans,
            )
            recovered_groups.append((chunk_comments, chunk_lex))
        if not sub.is_unparseable:
            continue
        sub_fail = max(0, min(sub.fail_offset, len(sub_source))) if sub.fail_offset >= 0 else 0
        if sub.error_detail in ("unterminated_block_comment", "unterminated_html_comment"):
            abs_fail = start_off + sub_fail
            if abs_fail not in seen_unterminated:
                seen_unterminated.add(abs_fail)
                entries = _extract_unterminated_comment_lines(
                    sub_source,
                    sub,
                    sub_fail,
                    base_line_offset=base_line_offset,
                    base_col_offset=base_col,
                )
                if entries:
                    unterminated_groups.append(entries)
            continue
        for next_rel in _next_recovery_start_offsets(sub_source, sub, sub_fail):
            if next_rel > 0:
                _enqueue(start_off + next_rel)

    return recovered_groups, unterminated_groups, bool(queue)


def analyze_generic_file(
    source: str, raw_bytes: bytes, rel_path: str, ext: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
    """Layer 2: 非Pythonソースを解析し、(bindings, diagnostics, is_unparseable) を返す。"""
    lex = _lex_generic_source(source, ext)
    directives = _extract_directives_from_comments(lex.comments)

    if lex.is_unparseable:
        rec_groups, unterm_groups, recovery_truncated = _collect_recovery_generic(source, ext, lex)
        return _unparseable_fallback(
            source,
            raw_bytes,
            rel_path,
            directives=directives,
            lex=lex,
            language="generic",
            message=f"字句分離に失敗したためバイトハッシュへフォールバックした: {lex.error_detail}",
            recovery_directive_groups=[_extract_directives_from_comments(grp) for grp, _ in rec_groups],
            recovery_lexes=[grp_lex for _, grp_lex in rec_groups],
            unterminated_comment_directive_groups=[_extract_directives_from_comments(grp) for grp in unterm_groups],
            recovery_truncated=recovery_truncated,
        )

    if not directives:
        return [], [], False

    lines = _split_physical_lines(source)
    bindings: list[dict[str, Any]] = []
    diagnostics: list[dict[str, Any]] = []

    for d in (d for d in directives if d.kind == "symbol"):
        diagnostics.append(
            _diag(
                "unsupported_anchor_scope",
                "error",
                "非Pythonファイルでは `@seihon-start: <ID>` / `@seihon-end: <ID>` または `@seihon-file: <ID>` を使用してください",
                path=rel_path,
                line=d.line,
                ids=d.ids,
            )
        )

    is_raw_range = ext in _RAW_RANGE_EXTS
    file_directives = [d for d in directives if d.kind == "file"]
    if file_directives:
        all_file_ids = list(dict.fromkeys(i for d in file_directives for i in d.ids))
        if is_raw_range:
            sem_all = source.replace("\r\n", "\n").replace("\r", "\n")
            file_parse_mode = "generic_raw_range"
        else:
            sem_all = _normalize_semantic_slice(
                source,
                lex.segments,
                0,
                len(source),
                preserve_relative_indent=lex.preserve_relative_indent,
                preserve_comment_space=lex.preserve_comment_space,
                lex=lex,
                ext=ext,
            )
            file_parse_mode = "generic_semantic"
        bindings.append(
            {
                "path": rel_path,
                "symbol": "<file>",
                "scope": "file",
                "start_line": 1,
                "end_line": max(1, len(lines)),
                "ids": all_file_ids,
                "shape_hash": _sha256_text(sem_all),
                "raw_hash": _sha256_bytes(raw_bytes),
                "language": "generic",
                "parse_mode": file_parse_mode,
            }
        )

    range_directives = [d for d in directives if d.kind in ("start", "end", "end_empty")]
    if range_directives:
        range_bnds, range_diags = _extract_range_bindings(
            source,
            rel_path,
            range_directives,
            lex,
            language="generic",
            parse_mode="range_raw" if is_raw_range else "range_semantic",
            ext=ext,
        )
        bindings.extend(range_bnds)
        diagnostics.extend(range_diags)

    return bindings, diagnostics, False


# ---------------------------------------------------------------------------
# 5. 独立設定ローダー: .seihon/external-links.json
# ---------------------------------------------------------------------------


def _load_external_links(root_real: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """プロジェクトルート基点の固定パス `.seihon/external-links.json` を明示読み込みする。"""
    ext_path = root_real / EXTERNAL_LINKS_REL_PATH
    if not ext_path.exists() and not ext_path.is_symlink():
        return [], []
    resolved_ext = ensure_within_root(ext_path, root_real)
    if not resolved_ext.exists():
        raise SeihonJsonError(f"{EXTERNAL_LINKS_REL_PATH} の参照先が存在しない壊れたシンボリックリンクである")
    data = load_json_strict(resolved_ext)
    if not isinstance(data, dict) or not isinstance(data.get("links"), list):
        raise SeihonJsonError(f"{EXTERNAL_LINKS_REL_PATH} は links 配列を持つオブジェクトである必要がある")

    bindings: list[dict[str, Any]] = []
    diagnostics: list[dict[str, Any]] = []

    for idx, entry in enumerate(data["links"]):
        if not isinstance(entry, dict):
            raise SeihonJsonError(f"{EXTERNAL_LINKS_REL_PATH} の links[{idx}] がオブジェクトではない")
        def_id, rel_target, raw_symbol = entry.get("id"), entry.get("path"), entry.get("symbol")
        if not isinstance(def_id, str) or not DEF_ID_RE.fullmatch(def_id):
            raise SeihonJsonError(f"{EXTERNAL_LINKS_REL_PATH} の links[{idx}].id が不正: {def_id!r}")
        if not isinstance(rel_target, str) or not rel_target:
            raise SeihonJsonError(f"{EXTERNAL_LINKS_REL_PATH} の links[{idx}].path が不正: {rel_target!r}")
        if raw_symbol is not None and (not isinstance(raw_symbol, str) or not raw_symbol.strip()):
            raise SeihonJsonError(
                f"{EXTERNAL_LINKS_REL_PATH} の links[{idx}].symbol は文字列または null である必要がある: {raw_symbol!r}"
            )

        target_real = ensure_within_root(rel_target, root_real)
        if any(is_excluded_dir_name(part) for part in target_real.relative_to(root_real).parts[:-1]):
            raise SeihonPathError(f"{EXTERNAL_LINKS_REL_PATH} が除外ディレクトリ配下を参照している: {rel_target}")
        if not target_real.exists() or not target_real.is_file():
            diagnostics.append(
                _diag("orphaned_anchor", "error", "external-links.json の参照先ファイルが存在しない", path=rel_target, ids=[def_id])
            )
            continue

        rel_posix = to_posix_relpath(target_real, root_real)
        text, raw_bytes, err = read_utf8_bounded(target_real)
        if raw_bytes is None:
            diagnostics.append(
                _diag("orphaned_anchor", "error", f"external-links.json の参照先を読み込めない: {err}", path=rel_posix, ids=[def_id])
            )
            continue

        byte_hash = _sha256_bytes(raw_bytes)
        bindings.append(
            {
                "path": rel_posix,
                "symbol": raw_symbol.strip() if isinstance(raw_symbol, str) else "<external-file>",
                "scope": "external",
                "start_line": 1,
                "end_line": max(1, len(_split_physical_lines(text)) if text is not None else 1),
                "ids": [def_id],
                "shape_hash": byte_hash,
                "raw_hash": byte_hash,
                "language": "external",
                "parse_mode": "byte_hash",
            }
        )
    return bindings, diagnostics


# ---------------------------------------------------------------------------
# 6. 決定論ソートキー・候補索引の構築・診断集約
# ---------------------------------------------------------------------------


def _binding_sort_key(b: dict[str, Any]) -> tuple[Any, ...]:
    return (b["path"], b["start_line"], b["end_line"], b.get("scope", ""), b["symbol"], tuple(b["ids"]), b["shape_hash"])


def _diagnostic_sort_key(d: dict[str, Any]) -> tuple[Any, ...]:
    locs = d.get("locations")
    first_loc = locs[0] if isinstance(locs, list) and locs else {}
    path = d.get("path") if isinstance(d.get("path"), str) else first_loc.get("path", "")
    line = d.get("line") if type(d.get("line")) is int else first_loc.get("line", 0)
    ids_val = tuple(d["ids"]) if isinstance(d.get("ids"), list) else ()
    return (
        _SEVERITY_ORDER.get(d.get("severity", ""), 9),
        path,
        line,
        d.get("code", ""),
        d.get("id", ""),
        ids_val,
        d.get("source", ""),
        d.get("message", ""),
    )


def _change_sort_key(c: dict[str, Any]) -> tuple[Any, ...]:
    start_line = c["start_line"] if type(c.get("start_line")) is int else (c["line"] if type(c.get("line")) is int else 0)
    end_line = c["end_line"] if type(c.get("end_line")) is int else start_line
    ids_val = tuple(c["ids"]) if isinstance(c.get("ids"), list) else ()
    return (
        c.get("path", ""),
        start_line,
        end_line,
        c.get("target", ""),
        c.get("symbol", ""),
        c.get("change_type", ""),
        ids_val,
        c.get("previous_path", ""),
    )


_GIT_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}(?:[0-9a-fA-F]{24})?$")
_GIT_READONLY_CONFIG_ARGS = (
    "-c",
    "core.fsmonitor=false",
    "-c",
    "diff.external=",
    "-c",
    "core.quotepath=false",
)


def _is_valid_git_sha(value: Any) -> bool:
    return isinstance(value, str) and bool(_GIT_SHA_RE.match(value))


def _get_git_head(root_real: Path) -> str | None:
    try:
        proc = subprocess.run(
            ["git", *_GIT_READONLY_CONFIG_ARGS, "-C", str(root_real), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    out = proc.stdout.strip()
    return out if proc.returncode == 0 and _is_valid_git_sha(out) else None


_GIT_C_ESCAPES: dict[str, int] = {
    "a": 0x07,
    "b": 0x08,
    "f": 0x0C,
    "n": 0x0A,
    "r": 0x0D,
    "t": 0x09,
    "v": 0x0B,
    "\\": 0x5C,
    '"': 0x22,
}


def _unquote_git_path(raw: str) -> str:
    """Git の C 形式引用パス（例: `"b/\346\227\245.ts"`）を UTF-8 パスへ復元する。"""
    if len(raw) < 2 or not (raw.startswith('"') and raw.endswith('"')):
        return raw
    inner = raw[1:-1]
    buf = bytearray()
    i, n = 0, len(inner)
    while i < n:
        ch = inner[i]
        if ch == "\\" and i + 1 < n:
            nxt = inner[i + 1]
            if nxt in _GIT_C_ESCAPES:
                buf.append(_GIT_C_ESCAPES[nxt])
                i += 2
                continue
            if i + 3 < n and all(c in "01234567" for c in inner[i + 1 : i + 4]):
                buf.append(int(inner[i + 1 : i + 4], 8) & 0xFF)
                i += 4
                continue
        buf.extend(ch.encode("utf-8"))
        i += 1
    return buf.decode("utf-8", errors="replace")


def _parse_git_diff_plus_path(line: str) -> str | None:
    """`+++ ...` ヘッダ行から `b/` 接頭辞を除いた相対パスを抽出する（削除は None）。"""
    if not line.startswith("+++ "):
        return None
    raw = line[4:].rstrip("\r\n")
    if raw == "/dev/null":
        return None
    unquoted = _unquote_git_path(raw)
    if unquoted.startswith("b/"):
        return unquoted[2:]
    return None


def _get_git_diff_hunks(root_real: Path, base_head: str | None) -> dict[str, list[tuple[int, int]]]:
    safe_head = base_head if _is_valid_git_sha(base_head) else None
    diff_flags = [
        "--no-ext-diff",
        "--no-textconv",
        "--no-color",
        "--unified=0",
    ]
    args = [
        "git",
        *_GIT_READONLY_CONFIG_ARGS,
        "--literal-pathspecs",
        "-C",
        str(root_real),
        "diff",
        *diff_flags,
        *([safe_head] if safe_head else []),
        "--",
    ]
    try:
        proc = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15)
    except (OSError, subprocess.SubprocessError):
        return {}
    if proc.returncode != 0 and safe_head:
        try:
            proc = subprocess.run(
                [
                    "git",
                    *_GIT_READONLY_CONFIG_ARGS,
                    "--literal-pathspecs",
                    "-C",
                    str(root_real),
                    "diff",
                    *diff_flags,
                    "--",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
            )
        except (OSError, subprocess.SubprocessError):
            return {}
    if proc.returncode != 0:
        return {}

    hunks: dict[str, list[tuple[int, int]]] = {}
    current_path: str | None = None
    hunk_re = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
    for line in proc.stdout.splitlines():
        if line.startswith("+++ "):
            current_path = _parse_git_diff_plus_path(line)
            if current_path is not None:
                hunks.setdefault(current_path, [])
        elif current_path is not None and (m := hunk_re.match(line)):
            start = int(m.group(1))
            count = int(m.group(2)) if m.group(2) is not None else 1
            hunks[current_path].append((start, start + max(0, count - 1)))
    return hunks


def _build_candidate_index_internal(
    root_real: Path, *, strict: bool = False
) -> tuple[dict[str, Any], list[dict[str, Any]], set[str]]:
    """プロジェクト現行走査からインメモリ候補索引・診断一覧・現行相対パス集合を生成する。"""
    active_files, scan_issues = iter_active_files(root_real)
    active_rel_paths: set[str] = {rel_posix for rel_posix, _ in active_files}
    # walk_error はディレクトリ走査不能による実体欠落の危険があるため error 級とし、基準索引の誤更新を阻止する
    diagnostics = [
        _diag(iss["code"], "error" if iss["code"] == "walk_error" else "warn", iss["detail"], path=iss["path"])
        for iss in scan_issues
    ]

    all_declarations: list[dict[str, Any]] = []
    all_references: list[dict[str, Any]] = []
    all_bindings: list[dict[str, Any]] = []
    unparseable_files: dict[str, dict[str, Any]] = {}

    for rel_posix, resolved_path in active_files:
        ext = resolved_path.suffix.lower()
        is_doc, is_py, is_generic = ext in DOC_EXTS, ext in PYTHON_EXTS, ext in GENERIC_CODE_EXTS
        if not (is_doc or is_py or is_generic):
            continue

        text, raw_bytes, err = read_utf8_bounded(resolved_path)
        if err == "encoding_error":
            unparseable_files[rel_posix] = {
                "path": rel_posix,
                "reason": "encoding_error",
                "byte_hash": _sha256_bytes(raw_bytes or b""),
            }
            diagnostics.append(
                _diag("encoding_error", "warn", "非UTF-8ファイルのため解析をスキップし unparseable として記録した", path=rel_posix)
            )
            continue
        if err is not None or text is None or raw_bytes is None:
            # 10 MiB 上限超過時でもストリーミング SHA-256 を記録し、変更見逃しを防ぐ（算出不能時は空文字で比較不能扱い）
            stream_hash = sha256_file_streaming(resolved_path) or ""
            unparseable_files[rel_posix] = {
                "path": rel_posix,
                "reason": err or "read_error",
                "byte_hash": stream_hash,
            }
            diagnostics.append(_diag("unparseable_file", "warn", f"ファイル読み込みエラー: {err}", path=rel_posix))
            continue

        if is_doc:
            decls, refs = extract_doc_ids(text, rel_posix)
            all_declarations.extend(decls)
            all_references.extend(refs)
        elif is_py:
            bnds, diags, is_unp = analyze_python_file(text, raw_bytes, rel_posix)
            all_bindings.extend(bnds)
            diagnostics.extend(diags)
            if is_unp:
                unparseable_files[rel_posix] = {
                    "path": rel_posix,
                    "reason": "python_syntax_error",
                    "byte_hash": _sha256_bytes(raw_bytes),
                }
        else:
            bnds, diags, is_unp = analyze_generic_file(text, raw_bytes, rel_posix, ext)
            all_bindings.extend(bnds)
            diagnostics.extend(diags)
            if is_unp:
                unparseable_files[rel_posix] = {
                    "path": rel_posix,
                    "reason": "generic_lex_error",
                    "byte_hash": _sha256_bytes(raw_bytes),
                }

    ext_bindings, ext_diags = _load_external_links(root_real)
    all_bindings.extend(ext_bindings)
    diagnostics.extend(ext_diags)

    all_declarations.sort(key=lambda d: (d["path"], d["line"], d["id"], d["kind"]))
    all_references.sort(key=lambda r: (r["path"], r["line"], r["id"], r["kind"]))
    all_bindings.sort(key=_binding_sort_key)

    decls_by_id: dict[str, list[dict[str, Any]]] = {}
    for d in all_declarations:
        decls_by_id.setdefault(d["id"], []).append(d)

    unique_definitions: dict[str, dict[str, Any]] = {}
    for def_id in sorted(decls_by_id):
        entries = decls_by_id[def_id]
        unique_definitions[def_id] = entries[0]
        if len(entries) > 1:
            diagnostics.append(
                _diag(
                    "duplicate_declaration",
                    "error",
                    f"定義ID {def_id} が現行文書内で {len(entries)} か所に重複宣言されている",
                    id=def_id,
                    locations=[{"path": e["path"], "line": e["line"]} for e in entries],
                )
            )

    declared_set = set(unique_definitions)
    undeclared_sev = "error" if strict else "warn"

    seen_doc: set[tuple[str, str, int]] = set()
    for ref in all_references:
        key = (ref["id"], ref["path"], ref["line"])
        if ref["id"] not in declared_set and key not in seen_doc:
            seen_doc.add(key)
            diagnostics.append(
                _diag(
                    "undeclared_reference",
                    undeclared_sev,
                    f"文書内参照 {ref['id']} の宣言が現行文書に存在しない",
                    id=ref["id"],
                    path=ref["path"],
                    line=ref["line"],
                    source="doc",
                )
            )

    linked_ids: set[str] = set()
    seen_code: set[tuple[str, str, int]] = set()
    for bnd in all_bindings:
        for def_id in bnd["ids"]:
            linked_ids.add(def_id)
            ckey = (def_id, bnd["path"], bnd["start_line"])
            if def_id not in declared_set and ckey not in seen_code:
                seen_code.add(ckey)
                diagnostics.append(
                    _diag(
                        "undeclared_reference",
                        undeclared_sev,
                        f"コードアンカー {def_id} の宣言が現行文書に存在しない",
                        id=def_id,
                        path=bnd["path"],
                        line=bnd["start_line"],
                        source="code",
                    )
                )

    for def_id in sorted(declared_set - linked_ids):
        d = unique_definitions[def_id]
        diagnostics.append(
            _diag(
                "unlinked_definition",
                "info",
                f"定義ID {def_id} に紐づくコード実体が存在しない",
                id=def_id,
                path=d["path"],
                line=d["line"],
            )
        )

    diagnostics.sort(key=_diagnostic_sort_key)
    candidate: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "normalizer_version": NORMALIZER_VERSION,
        "parser_versions": dict(PARSER_VERSIONS),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "git_head": _get_git_head(root_real),
        "definitions": unique_definitions,
        "references": all_references,
        "bindings": all_bindings,
        "unparseable_files": {k: unparseable_files[k] for k in sorted(unparseable_files)},
    }
    return candidate, diagnostics, active_rel_paths


def build_candidate_index(
    root_real: Path, *, strict: bool = False
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """プロジェクト現行走査からインメモリ候補索引と診断一覧を決定論順で生成する。"""
    candidate, diagnostics, _ = _build_candidate_index_internal(root_real, strict=strict)
    return candidate, diagnostics


# ---------------------------------------------------------------------------
# 7. 基準索引の読み込み・スキーマ検証・ビルド・差分比較
# ---------------------------------------------------------------------------


def _count_errors(diagnostics: list[dict[str, Any]]) -> int:
    return sum(1 for d in diagnostics if d.get("severity") == "error")


def _validate_baseline_schema(data: Any) -> bool:
    """基準索引の必須キーと照合・比較で参照する全フィールドの型を検証する（BATCH-10-A4）。"""
    if not isinstance(data, dict):
        return False
    if type(data.get("schema_version")) is not int or data.get("schema_version") != SCHEMA_VERSION:
        return False
    if type(data.get("normalizer_version")) is not int or data.get("normalizer_version") != NORMALIZER_VERSION:
        return False
    if data.get("parser_versions") != PARSER_VERSIONS:
        return False
    if data.get("git_head") is not None and not _is_valid_git_sha(data.get("git_head")):
        return False

    defs, bindings, unp = data.get("definitions"), data.get("bindings"), data.get("unparseable_files", {})
    if not isinstance(defs, dict) or not isinstance(bindings, list) or not isinstance(unp, dict):
        return False
    for k, v in defs.items():
        if (
            not isinstance(k, str)
            or not isinstance(v, dict)
            or not isinstance(v.get("path"), str)
            or type(v.get("line")) is not int
            or ("kind" in v and not isinstance(v["kind"], str))
        ):
            return False
    for b in bindings:
        if not isinstance(b, dict):
            return False
        if (
            not isinstance(b.get("path"), str)
            or not isinstance(b.get("symbol"), str)
            or ("scope" in b and not isinstance(b["scope"], str))
            or type(b.get("start_line")) is not int
            or type(b.get("end_line")) is not int
            or not isinstance(b.get("shape_hash"), str)
            or ("raw_hash" in b and not isinstance(b["raw_hash"], str))
            or ("language" in b and not isinstance(b["language"], str))
            or ("parse_mode" in b and not isinstance(b["parse_mode"], str))
            or not isinstance(b.get("ids"), list)
            or not all(isinstance(x, str) for x in b["ids"])
        ):
            return False
    for k, v in unp.items():
        if (
            not isinstance(k, str)
            or not isinstance(v, dict)
            or ("byte_hash" in v and not isinstance(v["byte_hash"], str))
            or ("reason" in v and not isinstance(v["reason"], str))
        ):
            return False
    return True


def _load_baseline(root_real: Path) -> tuple[dict[str, Any] | None, str | None]:
    index_path = root_real / INDEX_REL_PATH
    if not index_path.exists() and not index_path.is_symlink():
        return None, "baseline_missing"
    resolved_index = ensure_within_root(index_path, root_real)
    if not resolved_index.exists():
        return None, "baseline_incompatible"
    try:
        data = load_json_strict(resolved_index, max_bytes=INDEX_MAX_BYTES)
    except SeihonJsonError:
        return None, "baseline_incompatible"
    return (data, None) if _validate_baseline_schema(data) else (None, "baseline_incompatible")


def stage_baseline_index(root_real: Path, candidate: dict[str, Any]) -> StagedAtomicFile:
    if not _validate_baseline_schema(candidate):
        raise SeihonJsonError("生成された索引がスキーマ検証を満たさないため保存を中止した")
    return stage_atomic_json(root_real / INDEX_REL_PATH, candidate, root_real, max_bytes=INDEX_MAX_BYTES)


def write_baseline_index(root_real: Path, candidate: dict[str, Any]) -> None:
    stage_baseline_index(root_real, candidate).commit()


def compute_trace_build(
    root_real: Path, *, strict: bool = False, allow_unparseable: bool = False
) -> tuple[dict[str, Any], int, dict[str, Any] | None]:
    """`trace build` を計算し、(result_dict, exit_code, pending_candidate_for_write) を返す。"""
    candidate, diagnostics = build_candidate_index(root_real, strict=strict)
    error_count = _count_errors(diagnostics)
    unparseable_count = len(candidate["unparseable_files"])
    can_update = (error_count == 0) and (unparseable_count == 0 or allow_unparseable)

    result = {
        "status": "ok" if can_update else "failed",
        "index_path": INDEX_REL_PATH,
        "baseline_updated": False,
        "counts": {
            "definitions": len(candidate["definitions"]),
            "references": len(candidate["references"]),
            "bindings": len(candidate["bindings"]),
            "unparseable_files": unparseable_count,
            "errors": error_count,
            "warnings": sum(1 for d in diagnostics if d.get("severity") == "warn"),
            "info": sum(1 for d in diagnostics if d.get("severity") == "info"),
        },
        "diagnostics": diagnostics,
    }
    return result, (0 if can_update else 1), (candidate if can_update else None)


def run_trace_build(
    root_real: Path, *, strict: bool = False, allow_unparseable: bool = False
) -> tuple[dict[str, Any], int]:
    result, exit_code, pending_candidate = compute_trace_build(
        root_real, strict=strict, allow_unparseable=allow_unparseable
    )
    if pending_candidate is not None:
        write_baseline_index(root_real, pending_candidate)
        result["baseline_updated"] = True
    return result, exit_code


def _hunk_overlaps(hunks: list[tuple[int, int]], start_line: int, end_line: int) -> bool:
    return any(hs <= end_line and he >= start_line for hs, he in hunks)


def _match_bindings(
    old_bindings: list[dict[str, Any]],
    new_bindings: list[dict[str, Any]],
) -> tuple[list[tuple[dict[str, Any], dict[str, Any]]], list[dict[str, Any]], list[dict[str, Any]]]:
    """基準と候補のバインディングを (matched_pairs, deleted_only, added_only) に3段階照合する。"""
    old_used: set[int] = set()
    new_used: set[int] = set()
    matched: list[tuple[dict[str, Any], dict[str, Any]]] = []

    # 1. 同一 (path, symbol, scope) 内の優先度付き照合（匿名 `<range>` の異ID誤結合を防止）
    by_key_old: dict[tuple[str, str, str], list[int]] = {}
    by_key_new: dict[tuple[str, str, str], list[int]] = {}
    for i, ob in enumerate(old_bindings):
        by_key_old.setdefault((ob["path"], ob["symbol"], ob.get("scope", "symbol")), []).append(i)
    for j, nb in enumerate(new_bindings):
        by_key_new.setdefault((nb["path"], nb["symbol"], nb.get("scope", "symbol")), []).append(j)

    for key in sorted(set(by_key_old) & set(by_key_new)):
        scored: list[tuple[int, int, int, int]] = []
        for i in by_key_old[key]:
            ob, o_ids = old_bindings[i], set(old_bindings[i]["ids"])
            for j in by_key_new[key]:
                nb, n_ids = new_bindings[j], set(new_bindings[j]["ids"])
                same_hash, same_ids, overlap_ids = (
                    ob["shape_hash"] == nb["shape_hash"],
                    o_ids == n_ids,
                    bool(o_ids & n_ids),
                )
                if same_hash and same_ids:
                    tier = 0
                elif same_hash and overlap_ids:
                    tier = 1
                elif same_hash:
                    tier = 2
                elif same_ids:
                    tier = 3
                elif overlap_ids:
                    tier = 4
                elif key[2] != "range":
                    tier = 5
                else:
                    continue
                scored.append((tier, abs(nb["start_line"] - ob["start_line"]), i, j))
        for _, _, i, j in sorted(scored):
            if i not in old_used and j not in new_used:
                old_used.add(i)
                new_used.add(j)
                matched.append((old_bindings[i], new_bindings[j]))

    # 1.5. 外部リンク（scope == "external"）はファイル単位バイトハッシュ追跡のため、
    # symbol ラベル変更とファイル内容変更が同時発生しても同一 path 同士を照合して基準更新保護を維持する
    ext_old_by_path: dict[str, list[int]] = {}
    ext_new_by_path: dict[str, list[int]] = {}
    for i, ob in enumerate(old_bindings):
        if i not in old_used and ob.get("scope") == "external":
            ext_old_by_path.setdefault(ob["path"], []).append(i)
    for j, nb in enumerate(new_bindings):
        if j not in new_used and nb.get("scope") == "external":
            ext_new_by_path.setdefault(nb["path"], []).append(j)

    for path_key in sorted(set(ext_old_by_path) & set(ext_new_by_path)):
        scored_ext: list[tuple[int, int, int]] = []
        for i in ext_old_by_path[path_key]:
            ob, o_ids = old_bindings[i], set(old_bindings[i]["ids"])
            for j in ext_new_by_path[path_key]:
                nb, n_ids = new_bindings[j], set(new_bindings[j]["ids"])
                same_hash = ob["shape_hash"] == nb["shape_hash"]
                same_ids = o_ids == n_ids
                overlap_ids = bool(o_ids & n_ids)
                if same_hash and same_ids:
                    tier = 0
                elif same_ids:
                    tier = 1
                elif same_hash and overlap_ids:
                    tier = 2
                elif overlap_ids:
                    tier = 3
                elif same_hash:
                    tier = 4
                else:
                    tier = 5
                scored_ext.append((tier, i, j))
        for _, i, j in sorted(scored_ext):
            if i not in old_used and j not in new_used:
                old_used.add(i)
                new_used.add(j)
                matched.append((old_bindings[i], new_bindings[j]))

    # 2. 外形ハッシュ一致組（無変更のファイル移動・リネーム・行移動）
    for i, ob in enumerate(old_bindings):
        if i in old_used:
            continue
        o_ids = set(ob["ids"])
        cands = [j for j, nb in enumerate(new_bindings) if j not in new_used and nb["shape_hash"] == ob["shape_hash"]]
        if cands:
            cands.sort(
                key=lambda j: (
                    0 if set(new_bindings[j]["ids"]) == o_ids else 1,
                    0 if new_bindings[j]["symbol"] == ob["symbol"] else 1,
                    new_bindings[j]["path"],
                    new_bindings[j]["start_line"],
                )
            )
            old_used.add(i)
            new_used.add(cands[0])
            matched.append((ob, new_bindings[cands[0]]))

    # 3. 移動と内容変更が同時に起きた組: (symbol, scope) 一致かつ ID 集合が重なる一意ペア
    rem_old = [i for i in range(len(old_bindings)) if i not in old_used]
    rem_new = [j for j in range(len(new_bindings)) if j not in new_used]
    for i in rem_old:
        ob, o_ids = old_bindings[i], set(old_bindings[i]["ids"])
        cands = [
            j
            for j in rem_new
            if j not in new_used
            and new_bindings[j]["symbol"] == ob["symbol"]
            and new_bindings[j].get("scope", "symbol") == ob.get("scope", "symbol")
            and bool(set(new_bindings[j]["ids"]) & o_ids)
        ]
        if len(cands) == 1:
            best_j = cands[0]
            reverse = [
                k
                for k in rem_old
                if k not in old_used
                and old_bindings[k]["symbol"] == ob["symbol"]
                and old_bindings[k].get("scope", "symbol") == ob.get("scope", "symbol")
                and bool(set(old_bindings[k]["ids"]) & set(new_bindings[best_j]["ids"]))
            ]
            if len(reverse) == 1:
                old_used.add(i)
                new_used.add(best_j)
                matched.append((ob, new_bindings[best_j]))

    return (
        matched,
        [ob for i, ob in enumerate(old_bindings) if i not in old_used],
        [nb for j, nb in enumerate(new_bindings) if j not in new_used],
    )


def compute_trace_diff(
    root_real: Path,
    *,
    update_baseline: bool = False,
    include_cosmetic: bool = False,
    strict: bool = False,
) -> tuple[dict[str, Any], int, dict[str, Any] | None]:
    """`trace diff` を計算し、(result_dict, exit_code, pending_candidate_for_write) を返す。"""
    baseline, base_err = _load_baseline(root_real)
    if base_err is not None or baseline is None:
        code = base_err or "baseline_missing"
        return (
            {
                "status": code,
                "baseline_updated": False,
                "impacted_ids": [],
                "changes": [],
                "diagnostics": [
                    _diag(
                        code,
                        "error",
                        "有効な基準索引が存在しないため trace build で基準を作成・再構築すること",
                        path=INDEX_REL_PATH,
                    )
                ],
            },
            2,
            None,
        )

    candidate, diagnostics, active_rel_paths = _build_candidate_index_internal(root_real, strict=strict)
    git_hunks = _get_git_diff_hunks(root_real, baseline.get("git_head"))
    changes: list[dict[str, Any]] = []
    impacted_ids: set[str] = set()

    old_defs, new_defs = baseline.get("definitions", {}), candidate.get("definitions", {})
    old_unp, new_unp = baseline.get("unparseable_files", {}), candidate.get("unparseable_files", {})

    for def_id in sorted(set(new_defs) - set(old_defs)):
        impacted_ids.add(def_id)
        changes.append(
            {"change_type": "added", "target": "definition", "ids": [def_id], "path": new_defs[def_id]["path"], "line": new_defs[def_id]["line"], "git_hunk_overlap": False}
        )
    for def_id in sorted(set(old_defs) - set(new_defs)):
        impacted_ids.add(def_id)
        changes.append(
            {"change_type": "deleted", "target": "definition", "ids": [def_id], "path": old_defs[def_id]["path"], "line": old_defs[def_id]["line"], "git_hunk_overlap": False}
        )

    old_bindings, new_bindings = baseline.get("bindings", []), candidate.get("bindings", [])
    matched, deleted_bnds, added_bnds = _match_bindings(old_bindings, new_bindings)

    for nb in added_bnds:
        impacted_ids.update(nb["ids"])
        changes.append(
            {
                "change_type": "unparseable" if nb.get("parse_mode") == "unparseable" else "added",
                "target": "binding",
                "ids": list(nb["ids"]),
                "path": nb["path"],
                "symbol": nb["symbol"],
                "start_line": nb["start_line"],
                "end_line": nb["end_line"],
                "git_hunk_overlap": _hunk_overlaps(git_hunks.get(nb["path"], []), nb["start_line"], nb["end_line"]),
            }
        )

    for ob in deleted_bnds:
        impacted_ids.update(ob["ids"])
        if ob["path"] in new_unp:
            changes.append(
                {"change_type": "unparseable", "target": "binding", "ids": list(ob["ids"]), "path": ob["path"], "symbol": ob["symbol"], "git_hunk_overlap": bool(git_hunks.get(ob["path"]))}
            )
        else:
            changes.append(
                {"change_type": "deleted", "target": "binding", "ids": list(ob["ids"]), "path": ob["path"], "symbol": ob["symbol"], "start_line": ob["start_line"], "end_line": ob["end_line"], "git_hunk_overlap": bool(git_hunks.get(ob["path"]))}
            )

    for ob, nb in matched:
        overlap = _hunk_overlaps(git_hunks.get(nb["path"], []), nb["start_line"], nb["end_line"])
        all_ids = sorted(set(ob["ids"]) | set(nb["ids"]))
        is_unp_mode = nb.get("parse_mode") == "unparseable" or ob.get("parse_mode") == "unparseable"
        is_byte_hash_changed = nb.get("parse_mode") == "byte_hash" and (ob["shape_hash"] != nb["shape_hash"] or overlap)

        if is_unp_mode or is_byte_hash_changed:
            ctype = "unparseable"
        elif ob["shape_hash"] != nb["shape_hash"]:
            ctype = "content_changed"
        elif set(ob["ids"]) != set(nb["ids"]):
            ctype = "link_changed"
        elif ob["path"] != nb["path"] or (ob["start_line"] != nb["start_line"] and ob.get("raw_hash") == nb.get("raw_hash")):
            ctype = "moved"
        elif ob.get("raw_hash") != nb.get("raw_hash") or overlap:
            ctype = "cosmetic_only"
        elif ob["start_line"] != nb["start_line"] or ob["end_line"] != nb["end_line"]:
            ctype = "moved"
        else:
            ctype = "unchanged"

        if ctype in IMPACTING_CHANGE_TYPES or (include_cosmetic and ctype in ("moved", "cosmetic_only")):
            if ctype in IMPACTING_CHANGE_TYPES:
                impacted_ids.update(all_ids)
            changes.append(
                {
                    "change_type": ctype,
                    "target": "binding",
                    "ids": all_ids,
                    "path": nb["path"],
                    "previous_path": ob["path"],
                    "symbol": nb["symbol"],
                    "start_line": nb["start_line"],
                    "end_line": nb["end_line"],
                    "git_hunk_overlap": overlap,
                }
            )

    reported_unp = {c["path"] for c in changes if c["change_type"] == "unparseable"}
    for upath in sorted(set(old_unp) | set(new_unp)):
        if upath in reported_unp:
            continue
        prev = old_unp.get(upath)
        cur = new_unp.get(upath)
        overlap = bool(git_hunks.get(upath))
        if cur is not None:
            prev_hash = prev.get("byte_hash", "") if prev is not None else ""
            cur_hash = cur.get("byte_hash", "")
            # 基準・候補のいずれかでバイトハッシュが欠落している場合は比較不能のため保守的に unparseable 扱いとする
            if prev is None or not prev_hash or not cur_hash or prev_hash != cur_hash or overlap:
                changes.append(
                    {
                        "change_type": "unparseable",
                        "target": "file",
                        "ids": [],
                        "path": upath,
                        "reason": cur.get("reason", "unparseable"),
                        "transition": "newly_unparseable" if prev is None else "still_unparseable",
                        "git_hunk_overlap": overlap,
                    }
                )
        elif prev is not None:
            # 基準側でのみ解析不能だったファイルが正常化または消失した遷移を影響ありとして記録する
            if upath in active_rel_paths:
                changes.append(
                    {
                        "change_type": "content_changed",
                        "target": "file",
                        "ids": [],
                        "path": upath,
                        "previous_reason": prev.get("reason", "unparseable"),
                        "transition": "recovered_from_unparseable",
                        "git_hunk_overlap": overlap,
                    }
                )
            else:
                changes.append(
                    {
                        "change_type": "deleted",
                        "target": "file",
                        "ids": [],
                        "path": upath,
                        "previous_reason": prev.get("reason", "unparseable"),
                        "transition": "deleted_unparseable",
                        "git_hunk_overlap": overlap,
                    }
                )

    old_counts: dict[str, int] = {}
    for ob in old_bindings:
        for i in ob["ids"]:
            old_counts[i] = old_counts.get(i, 0) + 1
    new_counts: dict[str, int] = {}
    for nb in new_bindings:
        for i in nb["ids"]:
            new_counts[i] = new_counts.get(i, 0) + 1
    for def_id, prev_cnt in sorted(old_counts.items()):
        cur_cnt = new_counts.get(def_id, 0)
        if cur_cnt < prev_cnt:
            diagnostics.append(
                _diag(
                    "binding_drop_alert",
                    "warn",
                    f"定義ID {def_id} のコード紐づき数が {prev_cnt} から {cur_cnt} へ減少した（アンカー喪失の疑い）",
                    id=def_id,
                    baseline_count=prev_cnt,
                    candidate_count=cur_cnt,
                )
            )

    changes.sort(key=_change_sort_key)
    diagnostics.sort(key=_diagnostic_sort_key)

    error_count = _count_errors(diagnostics)
    has_unp_change = any(c["change_type"] == "unparseable" for c in changes)
    has_impact = any(c["change_type"] in IMPACTING_CHANGE_TYPES for c in changes)
    can_update = update_baseline and error_count == 0 and len(new_unp) == 0 and not has_unp_change

    if error_count > 0:
        status, exit_code = "error", 1
    elif has_impact:
        status, exit_code = "impacted", 1
    else:
        status, exit_code = "unchanged", 0

    result = {
        "status": status,
        "baseline_updated": False,
        "impacted_ids": sorted(impacted_ids),
        "changes": changes,
        "diagnostics": diagnostics,
    }
    return result, exit_code, (candidate if can_update else None)


def run_trace_diff(
    root_real: Path,
    *,
    update_baseline: bool = False,
    include_cosmetic: bool = False,
    strict: bool = False,
) -> tuple[dict[str, Any], int]:
    result, exit_code, pending_candidate = compute_trace_diff(
        root_real, update_baseline=update_baseline, include_cosmetic=include_cosmetic, strict=strict
    )
    if pending_candidate is not None:
        write_baseline_index(root_real, pending_candidate)
        result["baseline_updated"] = True
    return result, exit_code
