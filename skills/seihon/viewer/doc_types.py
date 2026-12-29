"""全21種 doc_type のメタデータ定義と文書種別の自動推定。"""
from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path
from typing import Any

# 全21種 doc_type の表示名と手法分類（references/doc-types.md に準拠）
DOC_TYPE_CATALOG: dict[str, dict[str, str]] = {
    # Waterfall（13種）
    "srs": {"label": "要件定義（SRS）", "method": "waterfall"},
    "data-design": {"label": "データ設計（論理）", "method": "waterfall"},
    "external-design": {"label": "外部設計", "method": "waterfall"},
    "architecture-design": {"label": "方式設計", "method": "waterfall"},
    "nonfunctional-design": {"label": "非機能設計", "method": "waterfall"},
    "operations-design": {"label": "運用設計", "method": "waterfall"},
    "detailed-design-data": {"label": "詳細設計（データ）", "method": "waterfall"},
    "detailed-design-process": {"label": "詳細設計（処理）", "method": "waterfall"},
    "test-strategy": {"label": "テスト戦略", "method": "waterfall"},
    "test-plan": {"label": "テスト計画", "method": "waterfall"},
    "test-design-spec": {"label": "テスト設計仕様", "method": "waterfall"},
    "test-case-spec": {"label": "テストケース仕様", "method": "waterfall"},
    "test-procedure-spec": {"label": "テスト手順仕様", "method": "waterfall"},
    # Agile（6種）
    "user-story": {"label": "ユーザーストーリー", "method": "agile"},
    "acceptance-criteria": {"label": "受入基準", "method": "agile"},
    "design-doc": {"label": "Design Doc", "method": "agile"},
    "adr": {"label": "ADR（設計判断記録）", "method": "agile"},
    "rfc": {"label": "RFC（設計提案）", "method": "agile"},
    "pr-faq": {"label": "PR-FAQ", "method": "agile"},
    # Common（2種）
    "implementation-plan": {"label": "実装計画", "method": "common"},
    "glossary": {"label": "用語集（ユビキタス言語）", "method": "common"},
}

UNKNOWN_DOC_TYPE_META: dict[str, str] = {
    "label": "その他 Markdown",
    "method": "other",
}

_FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---(?:\r?\n|\Z)", re.DOTALL)
_FM_DOCTYPE_RE = re.compile(r"^[ \t]*doc_type[ \t]*:[ \t]*['\"]?([a-z0-9-]+)['\"]?[ \t]*$", re.MULTILINE)
_COMMENT_DOCTYPE_RE = re.compile(r"<!--\s*seihon:doc_type\s*:\s*([a-z0-9-]+)\s*-->", re.IGNORECASE)
_HEADING_RE = re.compile(r"^[ \t]{0,3}(#{1,6})[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$")
_FENCE_RE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")

# パス・ファイル名からの明確なヒント（誤判定を避けるため固有名寄りのみ）
_PATH_HINTS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(?:^|/)(?:adr|adrs)/[^/]+\.md$", re.IGNORECASE), "adr"),
    (re.compile(r"(?:^|/)adr[-_ ]?\d+[^/]*\.md$", re.IGNORECASE), "adr"),
    (re.compile(r"(?:^|/)rfc[-_ ]?\d*[^/]*\.md$", re.IGNORECASE), "rfc"),
    (re.compile(r"(?:^|/)pr[-_]?faq[^/]*\.md$", re.IGNORECASE), "pr-faq"),
    (re.compile(r"(?:^|/)glossary[^/]*\.md$", re.IGNORECASE), "glossary"),
    (re.compile(r"(?:^|/)design[-_]?doc[^/]*\.md$", re.IGNORECASE), "design-doc"),
    (re.compile(r"(?:^|/)implementation[-_]?plan[^/]*\.md$", re.IGNORECASE), "implementation-plan"),
    (re.compile(r"(?:^|/)user[-_]?stor(?:y|ies)[^/]*\.md$", re.IGNORECASE), "user-story"),
    (re.compile(r"(?:^|/)acceptance[-_]?criteria[^/]*\.md$", re.IGNORECASE), "acceptance-criteria"),
    (re.compile(r"(?:^|/)srs(?:[-_][^/]*)?\.md$", re.IGNORECASE), "srs"),
    (re.compile(r"(?:^|/)detailed[-_]?design[-_]?data[^/]*\.md$", re.IGNORECASE), "detailed-design-data"),
    (re.compile(r"(?:^|/)detailed[-_]?design[-_]?process[^/]*\.md$", re.IGNORECASE), "detailed-design-process"),
    (re.compile(r"(?:^|/)data[-_]?design[^/]*\.md$", re.IGNORECASE), "data-design"),
    (re.compile(r"(?:^|/)external[-_]?design[^/]*\.md$", re.IGNORECASE), "external-design"),
    (re.compile(r"(?:^|/)architecture[-_]?design[^/]*\.md$", re.IGNORECASE), "architecture-design"),
    (re.compile(r"(?:^|/)nonfunctional[-_]?design[^/]*\.md$", re.IGNORECASE), "nonfunctional-design"),
    (re.compile(r"(?:^|/)operations[-_]?design[^/]*\.md$", re.IGNORECASE), "operations-design"),
    (re.compile(r"(?:^|/)test[-_]?strategy[^/]*\.md$", re.IGNORECASE), "test-strategy"),
    (re.compile(r"(?:^|/)test[-_]?plan[^/]*\.md$", re.IGNORECASE), "test-plan"),
    (re.compile(r"(?:^|/)test[-_]?design[-_]?spec[^/]*\.md$", re.IGNORECASE), "test-design-spec"),
    (re.compile(r"(?:^|/)test[-_]?case[-_]?spec[^/]*\.md$", re.IGNORECASE), "test-case-spec"),
    (re.compile(r"(?:^|/)test[-_]?procedure[-_]?spec[^/]*\.md$", re.IGNORECASE), "test-procedure-spec"),
]

_SCHEMA_CACHE: dict[str, list[list[str]]] | None = None


def _normalize_heading(text: str) -> str:
    """見出し比較用に番号接頭辞と記号・空白を除去して小文字化する。"""
    cleaned = re.sub(r"`([^`]*)`", r"\1", text).strip()
    cleaned = re.sub(r"^\d+(?:\.\d+)*\.?\s+", "", cleaned)
    cleaned = re.sub(r"[\s　\-_:：/（）()\[\]【】]+", "", cleaned)
    return cleaned.lower()


def _load_schema_headings() -> dict[str, list[list[str]]]:
    """scripts/schema/*.json から各 doc_type の必須見出し別名群を1回だけ読み込む。"""
    global _SCHEMA_CACHE
    if _SCHEMA_CACHE is not None:
        return _SCHEMA_CACHE
    schema_dir = Path(__file__).resolve().parent.parent / "scripts" / "schema"
    loaded: dict[str, list[list[str]]] = {}
    if schema_dir.is_dir():
        for doc_type in DOC_TYPE_CATALOG:
            path = schema_dir / f"{doc_type}.json"
            if not path.is_file():
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            groups: list[list[str]] = []
            for entry in data.get("required_headings", []):
                if not isinstance(entry, dict):
                    continue
                aliases: list[str] = []
                for key in ("name", "canonical"):
                    val = entry.get(key)
                    if isinstance(val, str) and val.strip():
                        aliases.append(_normalize_heading(val))
                for alias in entry.get("aliases", []):
                    if isinstance(alias, str) and alias.strip():
                        aliases.append(_normalize_heading(alias))
                dedup = [a for a in dict.fromkeys(aliases) if a]
                if dedup:
                    groups.append(dedup)
            if groups:
                loaded[doc_type] = groups
    _SCHEMA_CACHE = loaded
    return loaded


def make_heading_slug(title: str, line_no: int) -> str:
    """Python / JS 間で完全一致する NFKC ベースの見出しアンカースラグを生成する。"""
    norm = unicodedata.normalize("NFKC", title).lower()
    slug = re.sub(r"[^a-z0-9\u3040-\u30ff\u3400-\u9fff-]+", "-", norm).strip("-")
    return slug or f"h-{line_no}"


def extract_headings(text: str) -> list[dict[str, Any]]:
    """コードフェンス外の Markdown 見出しを順序付きで抽出する。"""
    headings: list[dict[str, Any]] = []
    in_fence = False
    fence_char = ""
    fence_len = 0
    seen_slugs: dict[str, int] = {}

    lines = text.splitlines()
    start_idx = 0
    # 先頭 YAML フロントマター（--- 〜 --- / ...）内の `# コメント` を見出しと誤認しないよう除外しつつ元の行番号を保持する
    if lines and re.match(r"^---[ \t]*$", lines[0].lstrip("\ufeff")):
        for j in range(1, len(lines)):
            if re.match(r"^(?:---|\.\.\.)[ \t]*$", lines[j]):
                start_idx = j + 1
                break

    for idx, line in enumerate(lines[start_idx:], start=start_idx + 1):
        fm = _FENCE_RE.match(line)
        if fm:
            marker = fm.group(1)
            if not in_fence:
                in_fence = True
                fence_char = marker[0]
                fence_len = len(marker)
            elif marker[0] == fence_char and len(marker) >= fence_len:
                in_fence = False
            continue
        if in_fence:
            continue
        hm = _HEADING_RE.match(line)
        if not hm:
            continue
        level = len(hm.group(1))
        title = hm.group(2).strip()
        base_slug = make_heading_slug(title, idx)
        count = seen_slugs.get(base_slug, 0)
        seen_slugs[base_slug] = count + 1
        slug = base_slug if count == 0 else f"{base_slug}-{count}"
        headings.append(
            {
                "level": level,
                "text": title,
                "line": idx,
                "slug": slug,
            }
        )
    return headings


def classify_doc_type(
    rel_posix: str,
    text: str,
    headings: list[dict[str, Any]] | None = None,
) -> str:
    """frontmatter・明示コメント・パス・見出しスキーマの順で21種 doc_type を推定する。"""
    fm = _FRONTMATTER_RE.match(text)
    if fm:
        m = _FM_DOCTYPE_RE.search(fm.group(1))
        if m and m.group(1) in DOC_TYPE_CATALOG:
            return m.group(1)

    cm = _COMMENT_DOCTYPE_RE.search(text[:2048])
    if cm and cm.group(1) in DOC_TYPE_CATALOG:
        return cm.group(1)

    # old/ 退避ファイルは退避前ファイル名（日付接頭辞・連番・gen接尾辞を除去）へ正規化して判定する
    norm_path = re.sub(r"/old/", "/", f"/{rel_posix}").lstrip("/")
    norm_path = re.sub(r"(?:^|(?<=/))\d{4}-\d{2}-\d{2}-", "", norm_path)
    norm_path = re.sub(r"-\d+(?=\.(?:md|markdown)$)", "", norm_path)
    norm_path = re.sub(r"\.gen-[0-9]{8}-[0-9a-f]{8}(?=\.(?:md|markdown)$)", "", norm_path)
    for pattern, dtype in _PATH_HINTS:
        if pattern.search(norm_path):
            # README.md は adr/ 配下でも索引文書であるため除外する
            if Path(norm_path).name.lower() == "readme.md":
                continue
            return dtype

    # 見出しスキーマ一致による推定
    parsed_headings = headings if headings is not None else extract_headings(text)
    norm_headings = [_normalize_heading(h["text"]) for h in parsed_headings if h.get("level", 6) >= 2]
    if not norm_headings:
        return "unknown"

    schemas = _load_schema_headings()
    best_type = "unknown"
    best_score: tuple[float, int] = (0.0, 0)
    for dtype, groups in schemas.items():
        matched = 0
        for aliases in groups:
            if any(
                nh == alias or (len(alias) >= 3 and alias in nh)
                for nh in norm_headings
                for alias in aliases
            ):
                matched += 1
        total = len(groups)
        if total == 0:
            continue
        ratio = matched / total
        # 2見出し以上一致かつ過半数一致（または必須2見出し以下で全一致）を採用する
        if (matched >= 2 and ratio >= 0.5) or (total <= 2 and matched == total):
            score = (ratio, matched)
            if score > best_score:
                best_score = score
                best_type = dtype
    return best_type


def get_doc_type_meta(doc_type: str) -> dict[str, str]:
    """doc_type の表示名と手法分類を返す。"""
    return DOC_TYPE_CATALOG.get(doc_type, UNKNOWN_DOC_TYPE_META)
