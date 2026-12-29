#!/usr/bin/env python3
"""seihon v2 機械一次検疫: 対外文体検疫（口語縮約・主観一人称・曖昧契約語・敬体常体混在）。

設計根拠: ADR-0004・ADR-0005・skills/seihon/references/v2-contracts.md §8。
- 日本語形態素解析や自動置換を行わず、閉じた高適合率辞書と構造的文末集計による検出専用CLI。
- コードフェンス・HTMLコメント・引用行・インラインコード・URL・限定UIカギ括弧を行番号と列幅を保ったままマスクする。
- 日本の仕様書で標準的な常体統一（〜とする／〜である）自体は正当として許容し、混在時の少数派のみ報告する。
- 既存 vocab/ 辞書（check_vocabulary.py）と同一行・同一スパンで重なる検出語は単独実行時に
  `overlap_with_vocab: true` を付与し、統合CLI `seihon_cli.py check --tone` では重複表示を抑止する。

使い方:
  python3 check_tone.py <markdown_path> [doc_type] [--dict PATH] [--json]

終了コード（単独実行時）:
  0: pass または skipped（fail-open）
  1: deviation（逸脱検出）
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

import check_vocabulary

DEFAULT_DICT_PATH = _SCRIPT_DIR / "tone" / "ja-client.json"

_FENCE_OPEN_RE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_BLOCKQUOTE_LINE_RE = re.compile(r"^[ \t]{0,3}>")
_HEADING_LINE_RE = re.compile(r"^[ \t]{0,3}(#{1,6})[ \t]+(.+?)[ \t]*$")
_HR_LINE_RE = re.compile(r"^[ \t]{0,3}(?:[-*_][ \t]*){3,}$")
_TABLE_SEP_RE = re.compile(r"^[ \t]*\|?[\s:|-]+\|[\s:|-]*$")
_MD_LINK_DEST_RE = re.compile(r"\]\(([^)\n]+)\)")
_BARE_URL_RE = re.compile(r"(?:https?://|mailto:|file://)[^\s<>)\]。、・「」『』（）！？]+")
_LIST_PREFIX_RE = re.compile(r"^[ \t]*(?:[-*+]|\d+[.)])[ \t]+")
_UI_BEFORE_CONNECTOR_RE = re.compile(r"(?:(?:の|は|が|を|に|で|へ|として|には|では|とは|にて)?[：:、, \t]*)$")
_UI_AFTER_CONNECTOR_RE = re.compile(r"^[：:、, \t]*(?:の|という|との)?")

# 敬体・常体の文末判定（句点「。」の直前。体言止めはどちらにも該当させず除外する）
_POLITE_END_RE = re.compile(
    r"(?:です|(?<![澄済冷醒覚])ます|ました|ません|ませんでした|でしょう|ましょう|ください|下さい)$"
)
_PLAIN_EXPLICIT_END_RE = re.compile(
    r"(?:である|ではない|でない|とする|となる|とした|となった|できる|できない|できた|できなかった"
    r"|しない|した|する|される|された|させる|させた|られる|られた|ある|あった|ない|なかった|いる|いた|なる|なった"
    r"|べき|よい|良い|高い|低い|大きい|小さい|多い|少ない|長い|短い|強い|弱い|広い|狭い|速い|遅い|重い|軽い"
    r"|古い|新しい|正しい|等しい|近い|遠い|やすい|にくい|ほしい|欲しい|難しい|易しい|厳しい|詳しい|望ましい|好ましい)$"
)
_PLAIN_VERB_END_RE = re.compile(
    r"(?<=[ぁ-ゖ一-龥])(?:[うくぐすつぬぶむる]|[いきぎしちびみ]た|[んっ]だ|[っい]た|ず)$"
)
_NOMINAL_END_SUFFIXES = (
    "こと",
    "もの",
    "ため",
    "よう",
    "ほど",
    "のみ",
    "など",
    "まで",
    "から",
    "より",
    "つつ",
    "ところ",
    "とおり",
    "通り",
)


def _spaces_preserving_newlines(text: str) -> str:
    return "".join("\n" if ch == "\n" else " " for ch in text)


def _normalize_newlines(text: str) -> str:
    if text.startswith("\ufeff"):
        text = " " + text[1:]
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _is_backslash_escaped(s: str, idx: int) -> bool:
    """位置 idx の直前に奇数個のバックスラッシュが連続しているかを判定する（CommonMark §2.4・Pass 4 MAJOR-1対策）。"""
    bs = 0
    p = idx - 1
    while p >= 0 and s[p] == "\\":
        bs += 1
        p -= 1
    return (bs % 2) == 1


def _mask_fences_and_html_comments(lines: list[str]) -> tuple[list[str], list[bool]]:
    """コードフェンス・引用行・複数行インラインコード・HTMLコメントを出現順の単一パスでマスクする（m2・MAJOR-3対策）。"""
    total = len(lines)
    out: list[list[str]] = [list(line) for line in lines]
    excluded_flags: list[bool] = [False] * total
    fence_char = ""
    fence_len = 0
    in_comment = False

    def _is_paragraph_break(line_idx: int) -> bool:
        s = lines[line_idx]
        if not s.strip() or _BLOCKQUOTE_LINE_RE.match(s) or _HEADING_LINE_RE.match(s) or _HR_LINE_RE.match(s):
            return True
        m_f = _FENCE_OPEN_RE.match(s)
        if m_f is not None:
            mk = m_f.group(1)
            if not (mk[0] == "`" and "`" in s[m_f.end() :]):
                return True
        return False

    def _find_closing_backticks(start_line: int, start_col: int, tick_len: int) -> tuple[int, int] | None:
        """同一段落内（空行・見出し・引用・フェンスを越えない範囲）で同長の閉じバッククォートを探す。"""
        li = start_line
        col = start_col
        while li < total:
            if li > start_line and _is_paragraph_break(li):
                return None
            cur = lines[li]
            n_cur = len(cur)
            while col < n_cur:
                if cur[col] == "`":
                    end_c = col
                    while end_c < n_cur and cur[end_c] == "`":
                        end_c += 1
                    if end_c - col == tick_len:
                        return (li, end_c)
                    col = end_c
                else:
                    col += 1
            li += 1
            col = 0
        return None

    # 複数行コードスパンで途中行までマスク済みの開始位置を保持する
    resume_col_for_line: dict[int, int] = {}

    for li in range(total):
        line = lines[li]
        if fence_char:
            out[li] = [" "] * len(line)
            excluded_flags[li] = True
            stripped = line.strip()
            if stripped and set(stripped) == {fence_char} and len(stripped) >= fence_len:
                fence_char = ""
                fence_len = 0
            continue

        start_col = resume_col_for_line.pop(li, 0)
        if start_col >= len(line) and start_col > 0:
            # この行全体が前行開始の複数行インラインコードスパンでマスク済み
            continue

        if not in_comment and start_col == 0:
            m = _FENCE_OPEN_RE.match(line)
            if m is not None:
                marker = m.group(1)
                if not (marker[0] == "`" and "`" in line[m.end() :]):
                    fence_char = marker[0]
                    fence_len = len(marker)
                    out[li] = [" "] * len(line)
                    excluded_flags[li] = True
                    continue
            if _BLOCKQUOTE_LINE_RE.match(line):
                out[li] = [" "] * len(line)
                excluded_flags[li] = True
                continue

        # 通常行または HTML コメント継続行を左から走査する。
        # コメント外で出会った単一行・複数行インラインコードスパンは先に消費し、コメント誤開始を防ぐ（MAJOR-3対策）。
        n = len(line)
        i = start_col
        while i < n:
            if in_comment:
                end_pos = line.find("-->", i)
                if end_pos == -1:
                    for p in range(i, n):
                        out[li][p] = " "
                    i = n
                else:
                    for p in range(i, end_pos + 3):
                        out[li][p] = " "
                    in_comment = False
                    i = end_pos + 3
            else:
                if line[i] == "`":
                    if _is_backslash_escaped(line, i):
                        i += 1
                        continue
                    j = i
                    while j < n and line[j] == "`":
                        j += 1
                    tick_len = j - i
                    found = _find_closing_backticks(li, j, tick_len)
                    if found is not None:
                        end_li, end_col = found
                        if end_li == li:
                            for p in range(i, end_col):
                                out[li][p] = " "
                            i = end_col
                        else:
                            for p in range(i, n):
                                out[li][p] = " "
                            for mid in range(li + 1, end_li):
                                out[mid] = [" "] * len(lines[mid])
                                resume_col_for_line[mid] = len(lines[mid])
                            for p in range(0, end_col):
                                out[end_li][p] = " "
                            resume_col_for_line[end_li] = end_col
                            i = n
                    else:
                        i = j
                    continue
                if line.startswith("<!--", i) and not _is_backslash_escaped(line, i):
                    in_comment = True
                    for p in range(i, i + 4):
                        out[li][p] = " "
                    i += 4
                    continue
                i += 1

    return ["".join(chars) for chars in out], excluded_flags


def _mask_inline_code_on_line(line: str) -> str:
    """CommonMark の複数バッククォート対応でインラインコードスパンを同長空白へ置換する。"""
    n = len(line)
    chars = list(line)
    i = 0
    while i < n:
        if chars[i] != "`" or _is_backslash_escaped(line, i):
            i += 1
            continue
        j = i
        while j < n and chars[j] == "`":
            j += 1
        tick_len = j - i
        # 同じ長さの閉じバッククォート列を探す
        k = j
        closed = -1
        while k < n:
            if chars[k] == "`":
                m = k
                while m < n and chars[m] == "`":
                    m += 1
                if m - k == tick_len:
                    closed = m
                    break
                k = m
            else:
                k += 1
        if closed != -1:
            for p in range(i, closed):
                chars[p] = " "
            i = closed
        else:
            i = j
    return "".join(chars)


def _split_table_cells_with_spans(line: str) -> list[tuple[int, int, str]]:
    """Markdown 表の1行をエスケープ考慮でセルの (start_col, end_col, text) リストへ分解する。"""
    n = len(line)
    pipes: list[int] = []
    i = 0
    while i < n:
        if line[i] == "\\":
            i += 2
            continue
        if line[i] == "|":
            pipes.append(i)
        i += 1
    if not pipes:
        return []
    stripped = line.strip()
    has_leading = stripped.startswith("|")
    has_trailing = stripped.endswith("|") and not stripped.endswith(r"\|")
    boundaries: list[tuple[int, int]] = []
    if has_leading:
        for idx in range(len(pipes) - 1):
            boundaries.append((pipes[idx] + 1, pipes[idx + 1]))
        if not has_trailing and pipes[-1] + 1 <= n:
            boundaries.append((pipes[-1] + 1, n))
    else:
        prev = 0
        for p in pipes:
            boundaries.append((prev, p))
            prev = p + 1
        if not has_trailing:
            boundaries.append((prev, n))
    return [(s, e, line[s:e]) for s, e in boundaries]


def _detect_table_rows(
    lines: list[str],
    ui_col_keywords: tuple[str, ...],
) -> dict[int, set[int]]:
    """Markdown 表の本体行インデックス -> UI文言列のインデックス集合のマップを返す。"""
    table_ui_cols: dict[int, set[int]] = {}
    n = len(lines)
    i = 0
    while i < n:
        line = lines[i]
        if "|" in line and i + 1 < n and _TABLE_SEP_RE.match(lines[i + 1]):
            header_cells = _split_table_cells_with_spans(_mask_inline_code_on_line(line))
            ui_cols: set[int] = set()
            for col_idx, (_, _, cell_text) in enumerate(header_cells):
                if any(kw in cell_text for kw in ui_col_keywords):
                    ui_cols.add(col_idx)
            # ヘッダ行・区切り行も表行としてマーク（UI列は空集合）
            table_ui_cols[i] = set()
            table_ui_cols[i + 1] = set()
            j = i + 2
            while j < n and "|" in lines[j] and not _TABLE_SEP_RE.match(lines[j]):
                table_ui_cols[j] = ui_cols
                j += 1
            i = j
        else:
            i += 1
    return table_ui_cols


def _iter_top_level_quotes(segment: str) -> list[tuple[int, int]]:
    """入れ子カギ括弧「...「...」...」に対応して最外周の (open_idx, close_idx) 一覧を返す（m1対策）。"""
    spans: list[tuple[int, int]] = []
    depth = 0
    start_idx = -1
    for idx, ch in enumerate(segment):
        if ch == "「":
            if depth == 0:
                start_idx = idx
            depth += 1
        elif ch == "」" and depth > 0:
            depth -= 1
            if depth == 0 and start_idx != -1:
                spans.append((start_idx, idx))
                start_idx = -1
    return spans


def _is_quote_adjacent_to_ui_label(
    segment: str,
    q_start: int,
    q_end: int,
    ui_label_keywords: tuple[str, ...],
) -> bool:
    """カギ括弧の直前または直後に UI ラベル明示語が直接修飾しているかを判定する（M4対策）。"""
    before = segment[:q_start]
    m_before = _UI_BEFORE_CONNECTOR_RE.search(before)
    before_core = before[: m_before.start()] if m_before else before
    if any(before_core.endswith(kw) for kw in ui_label_keywords):
        return True

    after = segment[q_end + 1 :]
    m_after = _UI_AFTER_CONNECTOR_RE.match(after)
    after_core = after[m_after.end() :] if m_after else after
    if any(after_core.startswith(kw) for kw in ui_label_keywords):
        return True

    return False


def _prev_line_introduces_ui_label(prev_line: str, ui_label_keywords: tuple[str, ...]) -> bool:
    """直前行の末尾が UI ラベル明示語＋コロン等で次行のカギ括弧を導入しているかを判定する。"""
    stripped = prev_line.rstrip()
    if not stripped:
        return False
    tail = stripped.rstrip("：: 　")
    return any(tail.endswith(kw) for kw in ui_label_keywords)


def _is_leading_quote_on_line(segment: str, q_start: int) -> bool:
    """直前行の UI 導入語が掛かる先頭カギ括弧（行頭または箇条書き記号の直後）かを判定する（MAJOR-2対策）。"""
    prefix = segment[:q_start]
    return prefix.strip() == "" or _LIST_PREFIX_RE.fullmatch(prefix) is not None


def _mask_ui_quotes_in_segment(
    segment: str,
    *,
    allow_all_quotes: bool,
    allow_leading_quote: bool = False,
    ui_label_keywords: tuple[str, ...],
) -> str:
    """条件を満たすカギ括弧「...」のみ中身を同長空白へマスクする（入れ子対応・カッコ文字自体は保持）。"""
    spans = _iter_top_level_quotes(segment)
    if not spans:
        return segment
    buf = list(segment)
    for q_start, q_end in spans:
        is_leading = allow_leading_quote and _is_leading_quote_on_line(segment, q_start)
        if (
            allow_all_quotes
            or is_leading
            or _is_quote_adjacent_to_ui_label(segment, q_start, q_end, ui_label_keywords)
        ):
            for p in range(q_start + 1, q_end):
                buf[p] = " "
    return "".join(buf)


def mask_markdown_preserving_lines(
    md_text: str,
    *,
    ui_label_keywords: tuple[str, ...],
    ui_col_keywords: tuple[str, ...],
) -> tuple[list[str], dict[int, set[int]], list[bool]]:
    """Markdown から非検査対象を行番号・文字幅を保持したままマスクする。

    戻り値: (masked_lines, table_rows_map, excluded_line_flags)
    """
    normalized = _normalize_newlines(md_text)
    raw_lines = normalized.split("\n")

    # 1. コードフェンス・引用行・インラインコード・HTML コメントを出現順の単一パスでマスク
    lines, excluded_flags = _mask_fences_and_html_comments(raw_lines)

    table_rows = _detect_table_rows(lines, ui_col_keywords)

    # 2. リンク先URL・裸URL・限定UIカギ括弧をマスク
    final_lines: list[str] = []
    prev_line = ""
    for idx, line in enumerate(lines):
        if excluded_flags[idx]:
            final_lines.append(line)
            prev_line = ""
            continue

        work = _MD_LINK_DEST_RE.sub(lambda m: "](" + (" " * len(m.group(1))) + ")", line)
        work = _BARE_URL_RE.sub(lambda m: " " * len(m.group(0)), work)

        if idx in table_rows:
            ui_cols = table_rows[idx]
            cells = _split_table_cells_with_spans(work)
            if cells:
                buf = list(work)
                for col_idx, (s, e, cell_text) in enumerate(cells):
                    masked_cell = _mask_ui_quotes_in_segment(
                        cell_text,
                        allow_all_quotes=(col_idx in ui_cols),
                        ui_label_keywords=ui_label_keywords,
                    )
                    buf[s:e] = list(masked_cell)
                work = "".join(buf)
            prev_line = ""
        else:
            # 空行を挟んだ場合は直前行ではないため prev_line が空となり、直前行導入は先頭カギ括弧のみへ適用する（M4・MAJOR-2対策）
            prev_intro = _prev_line_introduces_ui_label(prev_line, ui_label_keywords)
            work = _mask_ui_quotes_in_segment(
                work,
                allow_all_quotes=False,
                allow_leading_quote=prev_intro,
                ui_label_keywords=ui_label_keywords,
            )
            prev_line = work

        final_lines.append(work)

    return final_lines, table_rows, excluded_flags


def load_tone_dict(dict_path: Path | str | None = None) -> dict[str, Any]:
    path = Path(dict_path) if dict_path is not None else DEFAULT_DICT_PATH
    if not path.is_file():
        raise OSError(f"not a regular file: {path}")
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("tone dictionary root must be a JSON object")
    for list_key in ("rules", "ui_label_keywords", "ui_table_column_keywords"):
        if list_key in data and not isinstance(data[list_key], list):
            raise ValueError(f"tone dictionary field '{list_key}' must be a list")
    return data


def _compute_vocab_spans_by_line(
    raw_text: str,
    doc_type: str | None,
    vocab_hits: list[dict[str, Any]] | None,
) -> dict[int, list[tuple[int, int]]]:
    """check_vocabulary.py 側の禁止語と同一行・同一スパン重複を判定するための行別スパン表を構築する。"""
    terms: list[str] = []
    if vocab_hits is not None:
        for h in vocab_hits:
            if isinstance(h, dict) and isinstance(h.get("term"), str) and h["term"]:
                terms.append(h["term"])
    elif doc_type:
        try:
            vocab = check_vocabulary.load_vocab(doc_type)
        except (OSError, json.JSONDecodeError):
            vocab = None
        if isinstance(vocab, dict):
            for entry in vocab.get("forbidden", []):
                if isinstance(entry, dict) and isinstance(entry.get("term"), str) and entry["term"]:
                    terms.append(entry["term"])

    if not terms:
        return {}

    unique_terms = sorted(set(terms), key=len, reverse=True)
    normalized = _normalize_newlines(raw_text)
    fence_masked, _ = _mask_fences_and_html_comments(normalized.split("\n"))
    spans_by_line: dict[int, list[tuple[int, int]]] = {}
    for lineno, line in enumerate(fence_masked, start=1):
        low = line.lower()
        found: list[tuple[int, int]] = []
        for t in unique_terms:
            tl = t.lower()
            start = 0
            while True:
                pos = low.find(tl, start)
                if pos == -1:
                    break
                found.append((pos, pos + len(t)))
                start = pos + 1
        if found:
            spans_by_line[lineno] = found
    return spans_by_line


def _matches_vocab_span(start: int, end: int, spans: list[tuple[int, int]]) -> bool:
    """同一行で vocab ヒットと同一スパンである場合のみ重複とみなす（M2・MINOR-1対策）。"""
    for vs, ve in spans:
        if start == vs and end == ve:
            return True
    return False


def _split_period_sentences_outside_brackets(line: str) -> list[tuple[int, int, str]]:
    """カギ括弧・丸括弧の外側にある句点「。」で文を区切り、(start, end, sentence_without_period) を返す。"""
    results: list[tuple[int, int, str]] = []
    depth_quote = 0
    depth_paren = 0
    seg_start = 0
    for idx, ch in enumerate(line):
        if ch in ("「", "『"):
            depth_quote += 1
        elif ch in ("」", "』") and depth_quote > 0:
            depth_quote -= 1
        elif ch in ("（", "("):
            depth_paren += 1
        elif ch in ("）", ")") and depth_paren > 0:
            depth_paren -= 1
        elif ch == "。" and depth_quote == 0 and depth_paren == 0:
            raw_seg = line[seg_start:idx]
            stripped = raw_seg.strip()
            if stripped:
                # リスト記号を除いた実質文で判定する
                m_list = _LIST_PREFIX_RE.match(raw_seg)
                adj_start = seg_start + (m_list.end() if m_list else 0)
                body = line[adj_start:idx].strip()
                if body:
                    results.append((adj_start, idx + 1, body))
            seg_start = idx + 1
    return results


def _classify_sentence_register(sentence_body: str) -> str | None:
    """句点直前の散文末を polite（敬体）/ plain（常体）/ None（体言止め等）に分類する。"""
    # 文末の括弧補足や閉じ括弧を落として述語末尾を抽出する
    trimmed = re.sub(r"(?:（[^（）]*）|\([^()]*\))\s*$", "", sentence_body).strip()
    if not trimmed:
        return None
    if _POLITE_END_RE.search(trimmed):
        return "polite"
    if any(trimmed.endswith(suf) for suf in _NOMINAL_END_SUFFIXES):
        return None
    if _PLAIN_EXPLICIT_END_RE.search(trimmed):
        return "plain"
    if _PLAIN_VERB_END_RE.search(trimmed):
        return "plain"
    return None


def _detect_register_mixing(
    masked_lines: list[str],
    table_rows: dict[int, set[int]],
    excluded_flags: list[bool],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """文書全体および各セクションの句点付き散文段落から敬体・常体混在の少数派を検出する。"""
    current_section_id = 0
    current_section_title = "(intro)"
    classified: list[dict[str, Any]] = []
    # 同名の小見出しが異なる章で合算されないよう見出し出現IDで節を識別する（MAJOR-1対策）
    section_counts: dict[int, dict[str, Any]] = {}

    for idx, line in enumerate(masked_lines):
        if excluded_flags[idx] or idx in table_rows:
            continue
        if not line.strip() or _HR_LINE_RE.match(line):
            continue
        m_head = _HEADING_LINE_RE.match(line)
        if m_head is not None:
            current_section_id += 1
            current_section_title = m_head.group(2).strip()
            continue

        for start_col, end_col, body in _split_period_sentences_outside_brackets(line):
            reg = _classify_sentence_register(body)
            if reg is None:
                continue
            classified.append(
                {
                    "line": idx + 1,
                    "span": [start_col, end_col],
                    "section_id": current_section_id,
                    "section": current_section_title,
                    "register": reg,
                    "snippet": body[-20:] + "。",
                }
            )
            sec_entry = section_counts.setdefault(
                current_section_id,
                {"section": current_section_title, "polite": 0, "plain": 0},
            )
            sec_entry[reg] += 1

    doc_polite = sum(1 for item in classified if item["register"] == "polite")
    doc_plain = sum(1 for item in classified if item["register"] == "plain")

    if doc_polite == 0 and doc_plain == 0:
        dominant = "none"
    elif doc_polite == 0:
        dominant = "plain"
    elif doc_plain == 0:
        dominant = "polite"
    elif doc_polite > doc_plain:
        dominant = "polite"
    elif doc_plain > doc_polite:
        dominant = "plain"
    else:
        # 同数時は文書先頭の文体を基準とする
        dominant = classified[0]["register"]

    # 文書全体および各セクション内の双方で少数派の文末箇所を報告する（M1・MAJOR-1対策）
    section_items: dict[int, list[dict[str, Any]]] = {}
    for item in classified:
        section_items.setdefault(item["section_id"], []).append(item)

    section_dominant: dict[int, str] = {}
    for sec_id, items in section_items.items():
        sp = section_counts[sec_id]["polite"]
        sd = section_counts[sec_id]["plain"]
        if sp > 0 and sd > 0:
            if sp > sd:
                section_dominant[sec_id] = "polite"
            elif sd > sp:
                section_dominant[sec_id] = "plain"
            else:
                section_dominant[sec_id] = items[0]["register"]

    hits: list[dict[str, Any]] = []
    for item in classified:
        doc_mismatch = (doc_polite > 0 and doc_plain > 0) and (item["register"] != dominant)
        sec_dom = section_dominant.get(item["section_id"])
        sec_mismatch = sec_dom is not None and (item["register"] != sec_dom)
        if not doc_mismatch and not sec_mismatch:
            continue
        scopes: list[str] = []
        if doc_mismatch:
            scopes.append("document")
        if sec_mismatch:
            scopes.append("section")
        expected_reg = dominant if doc_mismatch else str(sec_dom)
        expected_label = "常体" if expected_reg == "plain" else "敬体"
        actual_label = "敬体" if item["register"] == "polite" else "常体"
        scope_label = "文書全体" if doc_mismatch else f"セクション「{item['section']}」内"
        hits.append(
            {
                "rule_id": "REG-001",
                "category": "register_mixing",
                "term": f"{expected_label}基準に対する{actual_label}混在",
                "match": item["snippet"],
                "line": item["line"],
                "span": item["span"],
                "section": item["section"],
                "scopes": scopes,
                "expected_register": expected_reg,
                "actual_register": item["register"],
                "reason": f"{scope_label}の基準である{expected_label}に対し{actual_label}が混在している",
                "suggestion": f"文書全体およびセクション内の方針に合わせ{expected_label}へ統一する",
                "overlap_with_vocab": False,
            }
        )

    summary = {
        "dominant": dominant,
        "document": {"polite": doc_polite, "plain": doc_plain},
        "sections": [
            {"section": cnt["section"], "polite": cnt["polite"], "plain": cnt["plain"]}
            for _, cnt in sorted(section_counts.items())
        ],
    }
    return hits, summary


def analyze_text(
    md_text: str,
    *,
    tone_dict: dict[str, Any],
    doc_type: str | None = None,
    vocab_hits: list[dict[str, Any]] | None = None,
    suppress_vocab_overlaps: bool = False,
) -> dict[str, Any]:
    """Markdown 文字列に対外文体一次検疫を適用し、構造化結果辞書を返す。"""
    ui_label_keywords = tuple(tone_dict.get("ui_label_keywords", ()))
    ui_col_keywords = tuple(tone_dict.get("ui_table_column_keywords", ()))

    masked_lines, table_rows, excluded_flags = mask_markdown_preserving_lines(
        md_text,
        ui_label_keywords=ui_label_keywords,
        ui_col_keywords=ui_col_keywords,
    )
    vocab_spans = _compute_vocab_spans_by_line(md_text, doc_type, vocab_hits)

    compiled_rules: list[tuple[dict[str, Any], re.Pattern[str]]] = []
    for entry in tone_dict.get("rules", []):
        if not isinstance(entry, dict):
            continue
        pat = entry.get("pattern")
        if not isinstance(pat, str) or not pat:
            continue
        try:
            compiled_rules.append((entry, re.compile(pat)))
        except re.error:
            continue

    raw_hits: list[dict[str, Any]] = []
    for idx, line in enumerate(masked_lines):
        if excluded_flags[idx] or not line.strip() or _HR_LINE_RE.match(line):
            continue
        lineno = idx + 1
        line_vocab_spans = vocab_spans.get(lineno, [])
        for entry, regex in compiled_rules:
            for m in regex.finditer(line):
                start_col, end_col = m.start(), m.end()
                overlapped = _matches_vocab_span(start_col, end_col, line_vocab_spans)
                raw_hits.append(
                    {
                        "rule_id": str(entry.get("id", "")),
                        "category": str(entry.get("category", "")),
                        "term": str(entry.get("term", "")),
                        "match": m.group(0),
                        "line": lineno,
                        "span": [start_col, end_col],
                        "reason": str(entry.get("reason", "")),
                        "suggestion": str(entry.get("suggestion", "")),
                        "overlap_with_vocab": overlapped,
                    }
                )

    reg_hits, reg_summary = _detect_register_mixing(masked_lines, table_rows, excluded_flags)
    raw_hits.extend(reg_hits)
    raw_hits.sort(key=lambda h: (h["line"], h["span"][0], h["span"][1], h["rule_id"]))

    suppressed_count = 0
    if suppress_vocab_overlaps:
        final_hits = []
        for h in raw_hits:
            if h.get("overlap_with_vocab"):
                suppressed_count += 1
            else:
                final_hits.append(h)
    else:
        final_hits = raw_hits

    counts_by_category: dict[str, int] = {
        cat: 0 for cat in tone_dict.get("categories", [])
    }
    for h in final_hits:
        cat = h["category"]
        counts_by_category[cat] = counts_by_category.get(cat, 0) + 1

    return {
        "status": "deviation" if final_hits else "pass",
        "locale": tone_dict.get("locale", "ja-client"),
        "doc_type": doc_type,
        "hits": final_hits,
        "counts_by_category": counts_by_category,
        "suppressed_vocab_overlaps": suppressed_count,
        "register_summary": reg_summary,
    }


def check(
    md_path: Path | str,
    doc_type: str | None = None,
    *,
    vocab_hits: list[dict[str, Any]] | None = None,
    suppress_vocab_overlaps: bool = False,
    dict_path: Path | str | None = None,
) -> dict[str, Any]:
    """md_path に対して対外文体検疫を実行する（読込・辞書異常時は fail-open で skipped）。"""
    try:
        tone_dict = load_tone_dict(dict_path)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as e:
        return {
            "status": "skipped",
            "doc_type": doc_type,
            "reason": f"invalid tone dictionary: {e} (fail-open)",
            "hits": [],
        }

    try:
        text = Path(md_path).read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as e:
        return {
            "status": "skipped",
            "doc_type": doc_type,
            "reason": f"read error: {e} (fail-open)",
            "hits": [],
        }

    return analyze_text(
        text,
        tone_dict=tone_dict,
        doc_type=doc_type,
        vocab_hits=vocab_hits,
        suppress_vocab_overlaps=suppress_vocab_overlaps,
    )


def _format_text(result: dict[str, Any], md_path: str) -> str:
    status = str(result.get("status", "unknown")).upper()
    lines = [f"[TONE: {status}] {md_path}"]
    if result.get("status") == "skipped" and result.get("reason"):
        lines.append(f"  - skipped: {result['reason']}")
        return "\n".join(lines)
    for h in result.get("hits", []):
        ov = " [overlap_with_vocab]" if h.get("overlap_with_vocab") else ""
        lines.append(
            f"  - L{h['line']} [{h['category']}] {h['match']!r} ({h['rule_id']}){ov}: {h['reason']}"
        )
    if result.get("suppressed_vocab_overlaps"):
        lines.append(f"  - suppressed_vocab_overlaps: {result['suppressed_vocab_overlaps']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="check_tone.py",
        description="客先提出向け 対外文体一次検疫（検出専用・自動置換なし）",
        allow_abbrev=False,
    )
    parser.add_argument("markdown_path", help="検査対象の Markdown ファイルパス")
    parser.add_argument("doc_type", nargs="?", default=None, help="文書種別（任意・vocab重複照合に使用）")
    parser.add_argument("--dict", dest="dict_path", default=None, help="文体検疫辞書 JSON パス（任意）")
    parser.add_argument("--json", action="store_true", dest="as_json", help="JSON形式で出力する")
    try:
        args = parser.parse_args(argv)
    except SystemExit:
        return 0  # 個別チェッカーは使い方ミスも fail-open（check_vocabulary.py と同規約）

    result = check(args.markdown_path, args.doc_type, dict_path=args.dict_path)
    if args.as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(_format_text(result, args.markdown_path))
    return 1 if result.get("status") == "deviation" else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
