#!/usr/bin/env python3
"""doc-standards 機械判定: トレーサビリティ表の空セル（孤立設計要素）検出。

使い方: python3 check_traceability.py <markdown_path> <doc_type>

F5（cycle-10 レビュー検出）対応の3つ目の決定論チェッカー。全 rubric が
「トレーサビリティ表の空セル検出は機械の担当」と書くのに、既存2チェッカー
（check_headings＝見出し部分一致／check_vocabulary＝禁止語部分一致）には表解析が
無く、対応要件 ID が空欄の孤立設計要素（スコープクリープ候補・P4 違反）がどの層でも
未検出の穴になっていた。本チェッカーが「対応要件 ID 列が空の行」を決定論で検出し、
rubric の主張を真にする。

fail-open 厳守: 判定できない構造（トレーサビリティ節なし／表なし／ID 列を一意同定
不可）は deviation でなく status=skipped で exit 0 に倒す。「機械判定の対象外」を
握りつぶさず明示するため。逸脱（空セル＝孤立設計要素）検出時のみ exit 1。検出は
報告し、ブロックは利用側判断。stdlib のみ（json/re/sys/pathlib）。

既存 check_headings.py / check_vocabulary.py は変更しない（新規ファイル追加のみ）。
共通の strip_code_blocks は import でなくコピーした。理由: 既存スクリプトを import
すると check_vocabulary を実行依存に巻き込み（壊すリスク）、かつ実装はワンライナ
正規表現で重複コストが小さいため、独立性（既存を壊さない）を優先した。
"""
import json
import re
import sys
from pathlib import Path

# コードフェンス除去用。DOTALL で複数行対応。check_vocabulary.py と同パリティ。
# 既知の限界: 未閉鎖フェンス・`~~~` チルダフェンス・4スペースインデントブロックは
# 除去対象外。トレーサビリティ表は ``` 三連フェンスを規約とする前提で十分。
_FENCE_RE = re.compile(r'```.*?```', re.DOTALL)

# CommonMark §4.2: H1〜H6 の ATX 見出し（0〜3 空白字下げ・空本文見出し `##` を含む）を捉える。
_HEADING_RE = re.compile(r'^ {0,3}(#{1,6})(?:[ \t]+(.*?)|[ \t]*)$')
# CommonMark §4.3: Setext 見出し下線（`===` = H1、`---` = H2）
_SETEXT_UNDERLINE_RE = re.compile(r'^ {0,3}(=+|-+)[ \t]*$')

# GFM §4.10: 表ヘッダ直後の区切り行セル（1個以上のハイフンと任意の両端コロン）
_DELIMITER_CELL_RE = re.compile(r"^:?-+:?$")

# GFM §4.10: 表本体を終了させる別ブロック構造の開始（ATX見出し・引用・テーマ区切り・リスト・HTMLブロック）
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

# 空欄（=孤立）とみなす「無し」記号の集合。各種ダッシュ（ハイフン/全角長音/em ダッシュ/
# 全角ハイフンマイナス/半角カナ長音）とスラッシュ・N/A。「横断」等の記入済みは含めない。
# 大小無視で比較するため小文字で持つ。
_EMPTY_TOKENS = {"", "-", "—", "ー", "/", "n/a", "none", "なし", "無し", "ｰ", "－", "‐", "–"}

# トレーサビリティ節として認識する見出しのキーワード（大小無視・スキーマの alias と同期）
_TRACE_SECTION_KEYWORDS = ("トレーサビリティ", "traceability", "トレース", "追跡性")

# ID 列として認識するヘッダキーワード（3段優先順・第1列は常に主語として除外）
# Group 1（既知の要求ID系見出し）> Group 2（汎用「対応」）> Group 3（汎用「requirement」）
_ID_COL_PRIORITY_GROUPS = (
    (
        "対応要件",
        "対応要求",
        "上位要求",
        "要件 id",
        "要求 id",
        "requirement id",
        "req id",
        "story id",
        "design id",
        "trace id",
    ),
    ("対応",),
    ("requirement",),
)
# 説明・概要列およびコード参照列を要件ID列と誤認しないための除外語
_NON_ID_COL_KEYWORDS = (
    "description",
    "desc",
    "summary",
    "detail",
    "note",
    "説明",
    "概要",
    "備考",
    "コードアンカー",
    "対応コード",
    "対応実装",
    "実装箇所",
    "code",
    "implementation",
)


def strip_code_blocks(md_text):
    """行番号を保ったままコードフェンス(``` ... ```)の中身を空行へ置換する。"""
    return _FENCE_RE.sub(lambda m: "\n" * m.group(0).count("\n"), md_text)


def _consume_md_link_ref_def(lines, start_idx):
    """CommonMark §4.7 のリンク参照定義（単一行・複数行）を消費し、次行インデックスを返す。"""
    n = len(lines)
    if start_idx >= n:
        return start_idx
    m_open = re.match(r"^ {0,3}\[", lines[start_idx])
    if m_open is None:
        return start_idx

    idx = start_idx
    pos = m_open.end()
    label_chars = []
    closed_label = False
    while idx < n:
        ln = lines[idx]
        if idx > start_idx and not ln.strip():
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
        if idx >= n or not lines[idx].strip():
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

    def _try_consume_title(t_idx, t_pos):
        t_ln = lines[t_idx]
        if t_pos >= len(t_ln) or t_ln[t_pos] not in ('"', "'", "("):
            return None
        closer = ")" if t_ln[t_pos] == "(" else t_ln[t_pos]
        t_pos += 1
        while t_idx < n:
            cur = lines[t_idx]
            if t_idx > dest_line_idx and not cur.strip():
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
    if next_idx < n and lines[next_idx].strip():
        nl = lines[next_idx]
        npos = 0
        while npos < len(nl) and nl[npos] in (" ", "\t"):
            npos += 1
        after_title = _try_consume_title(next_idx, npos)
        if after_title is not None:
            return after_title
    return next_idx


def find_traceability_section(md_text):
    """「トレーサビリティ」を含む見出しから次の同レベル以上の見出しまでを返す。

    見出しテキストの部分一致は check_headings.py の find_missing と同じ寛容さ。CommonMark
    §4.2 の空本文 ATX 見出し（`##`）および §4.3 の Setext 見出し（`===` / `---`）でも
    節の開始・終了を認識し、参照定義やGFM表本体直後の水平線 `---` をSetext見出しと誤認しない。
    節が無ければ None を返す（fail-open のトリガ）。

    返り値: (lines, start_lineno) の組。lines は節内の行リスト、start_lineno は節内
    先頭行の元テキスト上の1始まり行番号（orphans の行番号目安に使う）。
    """
    lines = md_text.split("\n")
    n = len(lines)
    section_level = None
    start_idx = None
    in_paragraph = False
    para_start_idx = 0
    i = 0
    while i < n:
        line = lines[i]
        if in_paragraph:
            m_setext = _SETEXT_UNDERLINE_RE.match(line)
            if m_setext is not None:
                level = 1 if m_setext.group(1)[0] == "=" else 2
                title = " ".join(ln.strip() for ln in lines[para_start_idx:i]).strip()
                in_paragraph = False
                if section_level is None:
                    if level >= 2 and any(kw in title.lower() for kw in _TRACE_SECTION_KEYWORDS):
                        section_level = level
                        start_idx = i + 1
                elif level <= section_level:
                    return lines[start_idx:para_start_idx], start_idx + 1
                i += 1
                continue

        if not line.strip():
            in_paragraph = False
            i += 1
            continue

        m = _HEADING_RE.match(line)
        if m is not None:
            in_paragraph = False
            level = len(m.group(1))
            raw_title = (m.group(2) or "").strip()
            title = re.sub(r"(?:^|[ \t]+)#+[ \t]*$", "", raw_title).strip()
            if section_level is None:
                # まだ節に入っていない: H2〜H6 のトレーサビリティ見出しを探す（日英対応）
                if level >= 2 and any(kw in title.lower() for kw in _TRACE_SECTION_KEYWORDS):
                    section_level = level
                    start_idx = i + 1  # 見出し行の次行から節本体
            else:
                # 節に入っている: 同レベル以上（浅いか同じ）の見出しで節終了
                if level <= section_level:
                    return lines[start_idx:i], start_idx + 1  # 1始まり行番号
            i += 1
            continue

        # GFM 表本体は丸ごと消費し、表直後の水平線 `---` を Setext 見出しと誤認しない
        if "|" in line and i + 1 < n and _is_gfm_delimiter_row(lines[i + 1], len(_split_row(line))):
            in_paragraph = False
            j = i + 2
            while j < n and not _is_gfm_table_break_line(lines[j]):
                j += 1
            i = j
            continue

        if _GFM_TABLE_BREAK_RE.match(line):
            in_paragraph = False
            i += 1
            continue

        # 段落開始位置のリンク参照定義（単一行・複数行）は段落候補にせず消費する
        if not in_paragraph:
            ref_next = _consume_md_link_ref_def(lines, i)
            if ref_next > i:
                i = ref_next
                continue
            in_paragraph = True
            para_start_idx = i
        i += 1

    if section_level is None:
        return None
    # 節が文書末尾まで続く場合
    return lines[start_idx:], start_idx + 1


def _is_gfm_delimiter_row(line, expected_cols):
    """GFM §4.10 に従い、ヘッダ直後の区切り行（各セル1個以上のハイフンかつ列数一致）かを判定する。"""
    if "|" not in line or expected_cols <= 0:
        return False
    cells = _split_row(line)
    if len(cells) != expected_cols:
        return False
    return all(bool(_DELIMITER_CELL_RE.fullmatch(c)) for c in cells)


def _is_gfm_table_break_line(line):
    """GFM §4.10 に従い、空行または別ブロック構造の開始で表本体が終了するかを判定する。"""
    return (not line.strip()) or bool(_GFM_TABLE_BREAK_RE.match(line))


def extract_tables(section_lines):
    """節内の markdown 表を抽出して [(header_cells, rows)] のリストで返す。

    表の検出規約（GFM §4.10 準拠）:
      - 「`|` を含む行」+「直後が区切り行（列数一致・各セル `:?-+:?`）」で表開始を確定する。
      - 表本体は空行または別ブロック構造の開始まで継続し、途中の空セル行やハイフン行で打ち切らない。
    rows の各要素は (cells, lineno) の組。lineno は section_lines 内での1始まりオフセット
    （呼び出し側が節先頭行番号を足して元テキスト行番号に直す）。
    header_cells / cells はパイプで分割しトリムしたセル文字列のリスト。
    """
    tables = []
    n = len(section_lines)
    i = 0
    while i < n:
        line = section_lines[i]
        # ヘッダ候補: パイプを含む行で、次行が列数一致の区切り行
        if "|" in line and i + 1 < n:
            header = _split_row(line)
            if _is_gfm_delimiter_row(section_lines[i + 1], len(header)):
                rows = []
                j = i + 2  # 区切り行の次からデータ行
                while j < n and not _is_gfm_table_break_line(section_lines[j]):
                    rows.append((_split_row(section_lines[j]), j + 1))  # 1始まりオフセット
                    j += 1
                tables.append((header, rows))
                i = j
                continue
        i += 1
    return tables


def _split_row(line):
    """markdown 表の1行をセル文字列のリストに分割する（GFM §4.10 左右独立外枠パイプ・エスケープ \\| 対応）。"""
    stripped = line.strip()
    parts = []
    buf = []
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


def resolve_id_column(header):
    """ヘッダ行から「対応要件 ID（トレース対象）」列のインデックスと曖昧候補一覧を返す。

    第1列は常に主語として除外し、第2列以降から説明列・コード参照列を除いたうえで
    3段優先順（既知の要求ID系見出し > 汎用「対応」 > 汎用「requirement」）で評価する。
    同一優先グループ内に複数候補が残った場合は先頭列を採用せず、(None, 候補列名一覧)
    を返して呼び出し側で ambiguous_id_column（fail-open）として扱う。
    """
    for group in _ID_COL_PRIORITY_GROUPS:
        candidates = []
        for idx in range(1, len(header)):
            lower_col = re.sub(r"\s+", " ", header[idx].strip()).lower()
            if any(bad in lower_col for bad in _NON_ID_COL_KEYWORDS):
                continue
            if any(kw in lower_col for kw in group):
                candidates.append(idx)
        if not candidates:
            continue
        if len(candidates) > 1:
            return None, [header[idx] for idx in candidates]
        return candidates[0], []
    return None, []


def select_id_column(header):
    """ヘッダ行から「対応要件 ID（トレース対象）」列のインデックスを選ぶ。

    一意同定できない場合（候補なし・同一優先グループ内の複数候補衝突）は None を返す。
    """
    col_idx, _ = resolve_id_column(header)
    return col_idx


def is_empty_cell(cell):
    """セル文字列が空欄（=孤立設計要素）かを判定する。

    空・空白のみ・各種ダッシュ/「無し」記号（- — ー / N/A 等）を空欄とみなす。
    「横断」「横断 NFR-USE-01」のような記入済みはトレース済みであり空欄でない
    （レシピの横断運用を孤立と誤検出しないため）。比較は trim + 小文字化。
    """
    return cell.strip().lower() in _EMPTY_TOKENS


def _scan_tables(tables, section_start_lineno):
    """表群を走査して (orphans, identified, ambiguous_columns) を返す。"""
    orphans = []
    identified = False
    ambiguous_columns = []
    for header, rows in tables:
        id_col, ambiguous = resolve_id_column(header)
        if ambiguous:
            ambiguous_columns.extend(ambiguous)
            continue
        if id_col is None:
            continue  # ID 列を同定できない表は対象外（fail-open）
        identified = True
        for cells, offset in rows:
            # GFM §4.10: データ行の列数がヘッダより少ない場合は末尾セルを空セルとして補完する
            cell_val = cells[id_col] if id_col < len(cells) else ""
            if is_empty_cell(cell_val):
                # 第1列を設計要素名として記録（無ければ空文字）
                element = cells[0] if cells else ""
                orphans.append({
                    "element": element,
                    "line": section_start_lineno + offset - 1,
                })
    dedup_ambiguous = list(dict.fromkeys(ambiguous_columns))
    return orphans, identified, dedup_ambiguous


def find_orphans(tables, section_start_lineno):
    """表群から孤立設計要素（ID 列が空セルの行）を抽出する。

    返り値: (orphans, identified) の組。
      orphans: [{"element": str, "line": int}]
      identified: ID 列を同定できた表が1つでもあれば True（False なら呼び出し側で skipped）
    """
    orphans, identified, _ = _scan_tables(tables, section_start_lineno)
    return orphans, identified


def check(md_path, doc_type):
    """md_path のトレーサビリティ表を検査し、結果辞書を返す。

    total fail-open: ファイル読み込み不能・節なし・表なし・ID 列同定不可・同一優先
    グループ内の複数候補衝突のいずれでも status=skipped を返す（exit 0）。孤立設計要素
    （空セル）検出時のみ status=deviation（exit 1）。それ以外は pass。
    """
    try:
        text = Path(md_path).read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as e:
        return {"doc_type": doc_type, "status": "skipped",
                "reason": f"read error: {e} (fail-open)", "orphans": []}

    # フェンス内の例表は検査対象外（地の文の実表のみ対象）
    prose = strip_code_blocks(text)

    section = find_traceability_section(prose)
    if section is None:
        return {"doc_type": doc_type, "status": "skipped",
                "reason": "no traceability section (fail-open)", "orphans": []}
    section_lines, section_start_lineno = section

    tables = extract_tables(section_lines)
    if not tables:
        return {"doc_type": doc_type, "status": "skipped",
                "reason": "no table in traceability section (fail-open)", "orphans": []}

    orphans, identified, ambiguous_columns = _scan_tables(tables, section_start_lineno)
    if orphans:
        return {"doc_type": doc_type, "status": "deviation", "orphans": orphans}
    if ambiguous_columns:
        return {
            "doc_type": doc_type,
            "status": "skipped",
            "reason": "ambiguous_id_column",
            "candidates": ambiguous_columns,
            "orphans": [],
        }
    if not identified:
        return {"doc_type": doc_type, "status": "skipped",
                "reason": "id column not identifiable (fail-open)", "orphans": []}

    return {"doc_type": doc_type, "status": "pass", "orphans": []}


def main(argv):
    """CLI エントリポイント。逸脱で exit 1、それ以外（pass / skipped / 引数誤り）で exit 0。"""
    if len(argv) != 3:
        print("usage: check_traceability.py <markdown_path> <doc_type>", file=sys.stderr)
        return 0  # 使い方ミスは fail-open
    result = check(argv[1], argv[2])
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if result["status"] == "deviation" else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
