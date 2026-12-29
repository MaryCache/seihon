#!/usr/bin/env python3
"""doc-standards 機械判定: 必須見出しスキーマの欠落検出（日英・別名 alias 対応）。

使い方: python3 check_headings.py <markdown_path> <doc_type>
fail-open: スキーマ未定義・読み込み不能なら status=skipped で exit 0（判定対象外）。
逸脱（必須見出し欠落）検出時のみ exit 1。検出は報告し、ブロックは利用側判断。
"""
import json
import re
import sys
from pathlib import Path

SCHEMA_DIR = Path(__file__).resolve().parent / "schema"
_SAFE_DOC_TYPE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_FENCE_RE = re.compile(r'```.*?```', re.DOTALL)
# H2〜H6 をセクション見出しとして抽出する（H1 文書タイトルへの誤マッチ＝デコイ化を防ぐ）。
# 水平空白 [ \t]+ を使い、空見出し直後の本文行を誤って取り込まない。
HEADING_RE = re.compile(r'^#{2,6}[ \t]+(.+?)[ \t]*$', re.MULTILINE)


def extract_headings(md_text):
    """コードフェンスを除外したうえで、markdown の見出しテキストを行単位で抽出する。"""
    cleaned = _FENCE_RE.sub("", md_text)
    return [m.group(1).strip() for m in HEADING_RE.finditer(cleaned)]


def load_schema(doc_type):
    """doc_type の必須見出しスキーマを読む。無ければ None（fail-open のトリガ）。"""
    if not isinstance(doc_type, str) or not _SAFE_DOC_TYPE_RE.match(doc_type):
        return None
    schema_root = SCHEMA_DIR.resolve()
    path = (schema_root / f"{doc_type}.json").resolve()
    if not path.is_relative_to(schema_root) or path.is_symlink() or not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError(f"schema root must be JSON object: {doc_type}")
    return data


def _normalize_requirement(entry):
    """スキーマ要素を (canonical, candidates, excludes) に正規化する。

    後方互換のため文字列そのままも許容し、オブジェクト形式では
    {"canonical": str, "aliases": [str, ...], "exclude": [str, ...]} を解釈する。
    """
    if isinstance(entry, str):
        return entry, [entry], []
    if isinstance(entry, dict):
        canonical = entry.get("canonical")
        if not isinstance(canonical, str) or not canonical:
            return None, [], []
        aliases = [a for a in entry.get("aliases", []) if isinstance(a, str) and a]
        excludes = [e.lower() for e in entry.get("exclude", []) if isinstance(e, str) and e]
        return canonical, [canonical] + aliases, excludes
    return None, [], []


def _heading_matches(norm_headings, candidates, excludes):
    """候補語のいずれかに部分一致し、かつ除外語を含まない見出しが存在するか判定する。"""
    lower_candidates = [c.lower() for c in candidates]
    for h in norm_headings:
        if any(ex in h for ex in excludes):
            continue
        if any(cand in h for cand in lower_candidates):
            return True
    return False


def find_missing(headings, required):
    """required 各項目が見出し集合に部分一致するか検査し、欠落した正名リストを返す。

    部分一致は意図的（「論理ER（エンティティ関連）」等が「論理ER」を満たせるようにするため）。
    別名（aliases）と除外語（exclude）により、自然な日英見出しを許容しつつ
    「機能要件」が「非機能要件」へ誤マッチする偽 pass を防ぐ。
    """
    norm = [h.lower() for h in headings]
    missing = []
    for entry in required:
        canonical, candidates, excludes = _normalize_requirement(entry)
        if canonical is None:
            continue  # 不正なスキーマ要素は無視（fail-open）
        if not _heading_matches(norm, candidates, excludes):
            missing.append(canonical)
    return missing


def check(md_path, doc_type):
    try:
        schema = load_schema(doc_type)
    except (json.JSONDecodeError, ValueError, OSError) as e:
        return {"doc_type": doc_type, "status": "skipped",
                "reason": f"invalid schema json: {e} (fail-open)", "missing": []}
    if schema is None:
        return {"doc_type": doc_type, "status": "skipped",
                "reason": "no schema (fail-open)", "missing": []}
    try:
        text = Path(md_path).read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as e:
        return {"doc_type": doc_type, "status": "skipped",
                "reason": f"read error: {e} (fail-open)", "missing": []}
    required = schema.get("required_headings", [])
    if not isinstance(required, list):
        return {"doc_type": doc_type, "status": "skipped",
                "reason": "invalid schema required_headings (fail-open)", "missing": []}
    missing = find_missing(extract_headings(text), required)
    return {"doc_type": doc_type, "status": "deviation" if missing else "pass",
            "missing": missing}


def main(argv):
    if len(argv) != 3:
        print("usage: check_headings.py <markdown_path> <doc_type>", file=sys.stderr)
        return 0  # 使い方ミスは fail-open
    result = check(argv[1], argv[2])
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if result["status"] == "deviation" else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
