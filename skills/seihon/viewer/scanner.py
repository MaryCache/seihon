"""プロジェクト走査（現行ツリーと old/*.md 履歴の完全分離）・不透明ID採番・レジストリ読込。"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote

# scripts/ 配下の共通 FS 境界ユーティリティを再利用する
_SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from seihon_fs import (  # noqa: E402
    DEFAULT_MAX_FILE_BYTES,
    SeihonJsonError,
    SeihonPathError,
    ensure_within_root,
    is_excluded_dir_name,
    iter_active_files,
    read_utf8_bounded,
    resolve_root,
    to_posix_relpath,
    validate_path_chars,
)
from .doc_types import DOC_TYPE_CATALOG, classify_doc_type, extract_headings, get_doc_type_meta  # noqa: E402

_MD_EXTS = frozenset({".md", ".markdown"})
# 開発ツールの一時キャッシュや仮想環境は閲覧ツリーから除外する（.pytest_cache 混入防止）
VIEWER_EXTRA_EXCLUDE_DIRS = frozenset(
    {
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".tox",
        ".eggs",
        ".venv",
        "venv",
        ".cache",
        ".next",
    }
)
_ALLOWED_IMAGE_MIMES: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
}
_MAX_ASSET_BYTES = 10 * 1024 * 1024
_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_RETIRE_BLOCK_RE = re.compile(
    r"<!--\s*seihon:retired:start\s*-->(.*?)<!--\s*seihon:retired:end\s*-->",
    re.DOTALL,
)
_GEN_FILENAME_RE = re.compile(r"^(.+?)\.(gen-[0-9]{8}-[0-9a-f]{8})(\.(?:md|markdown))$", re.IGNORECASE)
_DATED_RETIRE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-(.+?)(?:-\d+)?(\.(?:md|markdown))$", re.IGNORECASE)
_FENCE_RE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")


@dataclass(frozen=True)
class ProjectSpec:
    """閲覧対象プロジェクトの解決済み仕様。"""

    project_id: str
    name: str
    root_real: Path


@dataclass
class DocRecord:
    """不透明 ID で公開される1件のドキュメント記録（現行または退避済み）。"""

    doc_id: str
    rel_path: str
    resolved_path: Path
    title: str
    doc_type: str
    doc_type_label: str
    method: str
    archived: bool
    content: str
    headings: list[dict[str, Any]]
    generation_id: str | None = None
    parent_active_doc_id: str | None = None
    retired_meta: dict[str, Any] | None = None
    definitions: list[dict[str, Any]] = field(default_factory=list)
    bindings: list[dict[str, Any]] = field(default_factory=list)
    history_generations: list[dict[str, Any]] = field(default_factory=list)
    assets_map: dict[str, str] = field(default_factory=dict)
    doc_links_map: dict[str, str] = field(default_factory=dict)


@dataclass
class AssetRecord:
    """不透明 assetId に対応するプロジェクト内画像資産。"""

    asset_id: str
    rel_path: str
    resolved_path: Path
    content_type: str


@dataclass
class ProjectSnapshot:
    """1プロジェクト分の読取専用スナップショット。"""

    spec: ProjectSpec
    active_docs: dict[str, DocRecord]
    archived_docs: dict[str, DocRecord]
    assets: dict[str, AssetRecord]
    active_tree: list[dict[str, Any]]
    skipped: list[dict[str, str]]
    scan_issues: list[dict[str, str]]
    trace_status: str
    trace_summary: dict[str, int]
    default_doc_id: str | None


def _opaque_id(prefix: str, seed: str) -> str:
    """サーバー内部で決定論的に不透明 ID を採番する（生パスをAPIへ露出しない）。"""
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16]
    return f"{prefix}_{digest}"


def _read_regular_non_symlink_json(path_raw: str | os.PathLike[str], *, max_bytes: int = DEFAULT_MAX_FILE_BYTES) -> Any:
    """symlink・特殊ファイル・ディレクトリを拒否して JSON ファイルを安全に読み込む。"""
    raw_str = validate_path_chars(path_raw)
    p = Path(raw_str)
    try:
        lst = os.lstat(p)
    except OSError as e:
        raise SeihonPathError(f"レジストリファイルを開けない: {raw_str} ({e})") from e
    if stat.S_ISLNK(lst.st_mode):
        raise SeihonPathError(f"symlink はレジストリとして受理できない: {raw_str}")
    if not stat.S_ISREG(lst.st_mode):
        raise SeihonPathError(f"通常ファイル以外はレジストリとして受理できない: {raw_str}")

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(str(p), flags)
    except OSError as e:
        raise SeihonPathError(f"レジストリファイルの読込に失敗した: {raw_str} ({e})") from e
    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode):
            raise SeihonPathError(f"通常ファイル以外はレジストリとして受理できない: {raw_str}")
        if fst.st_size > max_bytes:
            raise SeihonPathError(f"レジストリファイルが上限サイズを超過している: {fst.st_size} > {max_bytes}")
        with os.fdopen(fd, "rb") as f:
            fd = -1
            raw_bytes = f.read(max_bytes + 1)
    finally:
        if fd >= 0:
            os.close(fd)

    if len(raw_bytes) > max_bytes:
        raise SeihonPathError(f"レジストリファイルが上限サイズを超過している: > {max_bytes}")
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise SeihonJsonError(f"レジストリファイルの UTF-8 デコードに失敗した: {raw_str}") from e

    def _reject_const(tok: str) -> Any:
        raise SeihonJsonError(f"非標準 JSON 定数 {tok} は受理できない: {raw_str}")

    try:
        return json.loads(text, parse_constant=_reject_const)
    except json.JSONDecodeError as e:
        raise SeihonJsonError(f"レジストリ JSON の構文エラー: {raw_str} ({e})") from e


def load_project_specs(
    *,
    project_root: str | None = None,
    registry_path: str | None = None,
    cwd: Path | None = None,
) -> list[ProjectSpec]:
    """CLI 引数と任意レジストリからプロジェクト仕様一覧を決定する。

    `--registry` 未指定かつ `<project_root>` 未指定時は現在ディレクトリから親方向へ
    `.seihon/` / `.git/` を探索し、不在なら `SeihonPathError`（終了コード2）を送出する。
    """
    specs: list[ProjectSpec] = []
    seen_roots: set[Path] = set()

    def _add_root(root_real: Path, custom_name: str | None = None) -> None:
        if root_real in seen_roots:
            return
        seen_roots.add(root_real)
        name = (custom_name or root_real.name or "project").strip() or "project"
        pid = _opaque_id("prj", root_real.as_posix())
        specs.append(ProjectSpec(project_id=pid, name=name, root_real=root_real))

    if project_root is not None:
        raw_pr = validate_path_chars(project_root)
        pr_path = Path(raw_pr)
        if not pr_path.is_absolute() and cwd is not None:
            pr_path = cwd / pr_path
        root_real = resolve_root(
            pr_path,
            missing_hint="<project_root>",
        )
        _add_root(root_real)

    if registry_path is not None:
        data = _read_regular_non_symlink_json(registry_path)
        entries: Any
        if isinstance(data, dict) and isinstance(data.get("projects"), list):
            entries = data["projects"]
        elif isinstance(data, list):
            entries = data
        else:
            raise SeihonJsonError("レジストリ JSON は配列または {\"projects\": [...]} 形式である必要がある")

        for idx, item in enumerate(entries):
            if isinstance(item, str):
                raw_path = item
                custom_name = None
            elif isinstance(item, dict) and isinstance(item.get("path"), str):
                raw_path = item["path"]
                raw_name = item.get("name")
                custom_name = raw_name if isinstance(raw_name, str) and raw_name.strip() else None
            else:
                raise SeihonJsonError(f"レジストリ項目 #{idx} に有効な path が無い")
            root_real = resolve_root(
                raw_path,
                missing_hint="<project_root>",
            )
            _add_root(root_real, custom_name=custom_name)

        if not specs:
            raise SeihonPathError("レジストリに有効なプロジェクトが1件も登録されていない")
        return specs

    if not specs:
        # --registry なし・<project_root> なし時は cwd の親探索（ホーム配下の自動探索は禁止）
        root_real = resolve_root(
            None,
            target_path=cwd,
            allow_parent_fallback=False,
            require_explicit=False,
            missing_hint="<project_root>",
        )
        _add_root(root_real)
    return specs


_H1_LINE_RE = re.compile(r"^ {0,3}#[ \t]+\S")
_SETEXT_H1_UNDERLINE_RE = re.compile(r"^ {0,3}=+[ \t]*$")
_RETIRE_START_LINE_RE = re.compile(r"^[ \t]*<!--\s*seihon:retired:start\s*-->[ \t]*$")
_RETIRE_END_LINE_RE = re.compile(r"^[ \t]*<!--\s*seihon:retired:end\s*-->[ \t]*$")


def _find_retired_header_span(text: str) -> tuple[int, int, str] | None:
    """retire_doc.py と整合する配置（文書先頭または先頭 H1 直下）の構造化退避ヘッダだけを検出する。

    YAML フロントマター・先頭 HTML コメント（`<!-- seihon:doc_type: ... -->` 等）・ATX/Setext H1 を
    retire_doc.py と同じ規則で飛ばしつつ、コードフェンス内や本文途中の記述例は誤認しない。
    """
    lines = text.splitlines(keepends=True)
    n = len(lines)
    offsets: list[int] = []
    pos = 0
    for ln in lines:
        offsets.append(pos)
        pos += len(ln)

    idx = 0
    # 先頭 YAML frontmatter を任意長でスキップ（YAML 1.2 の --- / ... 終端に対応）
    if n >= 3 and re.match(r"^---[ \t]*$", lines[0].lstrip("\ufeff").rstrip("\r\n")):
        for j in range(1, n):
            if re.match(r"^(?:---|\.\.\.)[ \t]*$", lines[j].rstrip("\r\n")):
                idx = j + 1
                break

    # 先頭の空行と退避ヘッダ以外の HTML コメント（seihon:doc_type 等）を飛ばす
    while idx < n:
        stripped = lines[idx].lstrip("\ufeff").rstrip("\r\n")
        if not stripped.strip():
            idx += 1
            continue
        if _RETIRE_START_LINE_RE.match(stripped):
            break
        if stripped.lstrip().startswith("<!--"):
            if "-->" in stripped:
                idx += 1
                continue
            j = idx + 1
            while j < n and "-->" not in lines[j]:
                j += 1
            if j < n:
                idx = j + 1
                continue
            return None
        break
    if idx >= n:
        return None

    # 先頭が ATX H1 または Setext H1（題名 + === 下線）ならその直後の空行を飛ばした位置を許可する
    cur_line = lines[idx].lstrip("\ufeff").rstrip("\r\n")
    if _H1_LINE_RE.match(cur_line):
        idx += 1
        while idx < n and not lines[idx].strip():
            idx += 1
    elif (
        idx + 1 < n
        and cur_line.strip()
        and not _RETIRE_START_LINE_RE.match(cur_line)
        and _SETEXT_H1_UNDERLINE_RE.match(lines[idx + 1].rstrip("\r\n"))
    ):
        idx += 2
        while idx < n and not lines[idx].strip():
            idx += 1
    if idx >= n:
        return None

    if not _RETIRE_START_LINE_RE.match(lines[idx].lstrip("\ufeff").rstrip("\r\n")):
        return None

    start_idx = idx
    end_idx = -1
    for j in range(start_idx + 1, n):
        if _RETIRE_END_LINE_RE.match(lines[j].rstrip("\r\n")):
            end_idx = j
            break
    if end_idx == -1:
        return None

    span_start = offsets[start_idx]
    span_end = offsets[end_idx] + len(lines[end_idx])
    inner = "".join(lines[start_idx + 1 : end_idx])
    return span_start, span_end, inner


def _parse_retired_header(text: str, rel_posix: str) -> dict[str, Any]:
    """retire_doc.py が付与する退避ヘッダを抽出する。手動配置 old/*.md も安全に受理する。"""
    meta: dict[str, Any] = {
        "generation_id": None,
        "retired_at": None,
        "source_path": None,
        "reasons": [],
        "preexisting_broken": [],
        "dangling_incoming": [],
        "has_structured_header": False,
    }
    found = _find_retired_header_span(text)
    if found is not None:
        meta["has_structured_header"] = True
        block = found[2]
        section: str | None = None
        for raw_line in block.splitlines():
            line = raw_line.lstrip()
            if line.startswith(">"):
                line = line[1:]
            stripped = line.strip()
            kv = re.match(r"^-\s+`(generation_id|retired_at|source_path)`\s*:\s*`([^`]*)`", stripped)
            if kv:
                meta[kv.group(1)] = kv.group(2).strip() or None
                section = None
                continue
            if stripped.startswith("- 陳腐化理由"):
                section = "reasons"
                continue
            if stripped.startswith("- 元からリンク切れ"):
                section = "preexisting_broken"
                continue
            if stripped.startswith("- 着信リンク警告"):
                section = "dangling_incoming"
                continue
            if stripped.startswith("- "):
                item_text = stripped[2:].strip()
                if section == "reasons" and item_text:
                    meta["reasons"].append(item_text)
                elif section == "preexisting_broken" and item_text:
                    meta["preexisting_broken"].append(item_text)
                elif section == "dangling_incoming" and item_text:
                    meta["dangling_incoming"].append(item_text)
                else:
                    section = None

    if not meta["generation_id"]:
        gm = _GEN_FILENAME_RE.match(Path(rel_posix).name)
        meta["generation_id"] = gm.group(2) if gm else Path(rel_posix).stem
    return meta


def _strip_retired_header(text: str) -> str:
    """本文表示時に構造化退避ヘッダ（先頭または H1 直下）が専用バナーと二重表示されないよう除去する。"""
    found = _find_retired_header_span(text)
    if found is None:
        return text
    span_start, span_end, _ = found
    before = text[:span_start].rstrip("\r\n")
    after = text[span_end:].lstrip("\r\n")
    if before and after:
        return f"{before}\n\n{after}"
    return before or after


def _extract_title(text: str, headings: list[dict[str, Any]], rel_posix: str) -> str:
    """最初の H1 見出し、無ければファイル名（拡張子除く）をタイトルとして返す。"""
    for h in headings:
        if h.get("level") == 1 and str(h.get("text", "")).strip():
            return str(h["text"]).strip()
    if headings and str(headings[0].get("text", "")).strip():
        return str(headings[0]["text"]).strip()
    return Path(rel_posix).stem


def _load_trace_index_readonly(root_real: Path) -> tuple[str, dict[str, list[dict[str, Any]]], dict[str, int]]:
    """`.seihon/trace-index.json` を読取専用で読み込み、文書相対パス別の定義・コード対応を返す。"""
    trace_path = root_real / ".seihon" / "trace-index.json"
    if not trace_path.exists():
        return "missing", {}, {"definitions": 0, "bindings": 0, "unparseable": 0}
    try:
        lst = os.lstat(trace_path)
        if stat.S_ISLNK(lst.st_mode) or not stat.S_ISREG(lst.st_mode):
            return "invalid", {}, {"definitions": 0, "bindings": 0, "unparseable": 0}
        resolved = ensure_within_root(trace_path, root_real)
    except (OSError, SeihonPathError):
        return "invalid", {}, {"definitions": 0, "bindings": 0, "unparseable": 0}

    text, _raw, err = read_utf8_bounded(resolved)
    if err is not None or text is None:
        return "invalid", {}, {"definitions": 0, "bindings": 0, "unparseable": 0}
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return "invalid", {}, {"definitions": 0, "bindings": 0, "unparseable": 0}
    if not isinstance(data, dict):
        return "invalid", {}, {"definitions": 0, "bindings": 0, "unparseable": 0}

    defs = data.get("definitions")
    bindings = data.get("bindings")
    unp = data.get("unparseable_files")
    if not isinstance(defs, dict) or not isinstance(bindings, list):
        return "invalid", {}, {"definitions": 0, "bindings": 0, "unparseable": 0}

    by_id_bindings: dict[str, list[dict[str, Any]]] = {}
    valid_bindings_count = 0
    for b in bindings:
        if not isinstance(b, dict):
            continue
        ids = b.get("ids")
        if not isinstance(ids, list):
            continue
        entry = {
            "path": str(b.get("path", "")),
            "symbol": str(b.get("symbol", "")),
            "start_line": int(b.get("start_line", 0)) if isinstance(b.get("start_line"), int) else 0,
            "end_line": int(b.get("end_line", 0)) if isinstance(b.get("end_line"), int) else 0,
            "language": str(b.get("language", "")),
            "parse_mode": str(b.get("parse_mode", "")),
        }
        valid_bindings_count += 1
        for def_id in ids:
            if isinstance(def_id, str):
                by_id_bindings.setdefault(def_id, []).append(entry)

    by_doc: dict[str, list[dict[str, Any]]] = {}
    valid_defs_count = 0
    for def_id, info in sorted(defs.items()):
        if not isinstance(def_id, str) or not isinstance(info, dict):
            continue
        doc_path = info.get("path")
        if not isinstance(doc_path, str):
            continue
        valid_defs_count += 1
        by_doc.setdefault(doc_path, []).append(
            {
                "id": def_id,
                "line": int(info.get("line", 0)) if isinstance(info.get("line"), int) else 0,
                "kind": str(info.get("kind", "definition")),
                "bindings": by_id_bindings.get(def_id, []),
            }
        )

    summary = {
        "definitions": valid_defs_count,
        "bindings": valid_bindings_count,
        "unparseable": len(unp) if isinstance(unp, dict) else 0,
    }
    return "loaded", by_doc, summary


def _iter_history_markdown_files(
    root_real: Path,
) -> tuple[list[tuple[str, Path, Path]], list[dict[str, str]]]:
    """履歴専用走査: 各現行ディレクトリ直下の `old/*.md` のみを列挙する。

    入れ子 `old/old/` やルート外・`old/` 外への symlink 越境はすべて拒否する。
    """
    results: list[tuple[str, Path, Path]] = []
    issues: list[dict[str, str]] = []
    seen_real: set[Path] = set()

    def _on_err(err: OSError) -> None:
        issues.append({"code": "history_walk_error", "path": str(getattr(err, "filename", "") or ""), "detail": str(err)})

    for dirpath, dirnames, _filenames in os.walk(root_real, topdown=True, followlinks=False, onerror=_on_err):
        cur_dir = Path(dirpath)
        kept: list[str] = []
        has_old = False
        for dname in sorted(dirnames):
            if dname == "old":
                has_old = True
                continue
            if is_excluded_dir_name(dname) or dname in VIEWER_EXTRA_EXCLUDE_DIRS:
                continue
            try:
                validate_path_chars(dname)
            except SeihonPathError as e:
                issues.append({"code": "invalid_dir_name", "path": str(cur_dir / dname), "detail": str(e)})
                continue
            dpath = cur_dir / dname
            if dpath.is_symlink():
                # 履歴専用走査ではディレクトリ symlink を辿らない
                continue
            kept.append(dname)
        dirnames[:] = kept

        if not has_old:
            continue

        old_dir = cur_dir / "old"
        if old_dir.is_symlink():
            issues.append(
                {
                    "code": "old_dir_symlink_rejected",
                    "path": old_dir.relative_to(root_real).as_posix(),
                    "detail": "symlink による old/ ディレクトリは履歴走査で拒否した",
                }
            )
            continue
        try:
            old_real = ensure_within_root(old_dir, root_real)
        except SeihonPathError as e:
            issues.append({"code": "old_dir_escape_rejected", "path": str(old_dir), "detail": str(e)})
            continue
        if not old_real.is_dir():
            continue

        try:
            entries = sorted(os.scandir(old_real), key=lambda e: e.name)
        except OSError as e:
            issues.append({"code": "old_scandir_error", "path": to_posix_relpath(old_real, root_real), "detail": str(e)})
            continue

        for entry in entries:
            ename = entry.name
            epath = old_real / ename
            if ename == "old":
                issues.append(
                    {
                        "code": "nested_old_rejected",
                        "path": f"{to_posix_relpath(old_real, root_real)}/old",
                        "detail": "入れ子 old/old/ は仕様により拒否した",
                    }
                )
                continue
            if entry.is_symlink():
                issues.append(
                    {
                        "code": "history_symlink_rejected",
                        "path": f"{to_posix_relpath(old_real, root_real)}/{ename}",
                        "detail": "old/ 配下の symlink は越境防止のため拒否した",
                    }
                )
                continue
            if entry.is_dir(follow_symlinks=False):
                # old/ 配下のサブディレクトリは走査対象外（直下 *.md のみ）
                continue
            if Path(ename).suffix.lower() not in _MD_EXTS:
                continue
            try:
                validate_path_chars(ename)
                file_real = ensure_within_root(epath, root_real)
            except SeihonPathError as e:
                issues.append({"code": "history_path_rejected", "path": str(epath), "detail": str(e)})
                continue
            if not file_real.is_file() or not file_real.is_relative_to(old_real):
                continue
            if file_real in seen_real:
                continue
            seen_real.add(file_real)
            rel_posix = to_posix_relpath(file_real, root_real)
            results.append((rel_posix, file_real, cur_dir.resolve()))

    results.sort(key=lambda item: item[0])
    return results, issues


def _parse_link_destination(line: str, open_paren_idx: int) -> tuple[str, int] | None:
    """入れ子括弧と `<...>` を許容して Markdown リンク宛先を抽出する。"""
    n = len(line)
    i = open_paren_idx + 1
    while i < n and line[i] in " \t":
        i += 1
    if i >= n:
        return None
    if line[i] == "<":
        end = line.find(">", i + 1)
        if end == -1:
            return None
        dest = line[i + 1 : end].strip()
        j = end + 1
        while j < n and line[j] != ")":
            j += 1
        if j >= n:
            return None
        return dest, j + 1

    depth = 0
    dest_chars: list[str] = []
    while i < n:
        ch = line[i]
        if ch == "\\" and i + 1 < n:
            dest_chars.append(line[i + 1])
            i += 2
            continue
        if ch == "(":
            depth += 1
            dest_chars.append(ch)
            i += 1
            continue
        if ch == ")":
            if depth == 0:
                return "".join(dest_chars).strip(), i + 1
            depth -= 1
            dest_chars.append(ch)
            i += 1
            continue
        if ch in " \t" and depth == 0:
            # タイトル部（"..." / '...'）を読み飛ばして閉じ括弧まで進める
            j = i
            while j < n and line[j] != ")":
                j += 1
            if j >= n:
                return None
            return "".join(dest_chars).strip(), j + 1
        dest_chars.append(ch)
        i += 1
    return None


def _extract_markdown_targets(text: str) -> list[tuple[bool, str]]:
    """コードフェンス外の Markdown 画像・リンク宛先を (is_image, raw_dest) で返す。"""
    targets: list[tuple[bool, str]] = []
    in_fence = False
    fence_char = ""
    fence_len = 0
    for line in text.splitlines():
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
        idx = 0
        n = len(line)
        while idx < n:
            if line[idx] == "`":
                # インラインコード内はリンク対象外
                ticks = 1
                while idx + ticks < n and line[idx + ticks] == "`":
                    ticks += 1
                close = line.find("`" * ticks, idx + ticks)
                idx = (close + ticks) if close != -1 else (idx + ticks)
                continue
            is_img = line[idx] == "!" and idx + 1 < n and line[idx + 1] == "["
            if is_img or line[idx] == "[":
                bracket_start = idx + 1 if is_img else idx
                close_bracket = line.find("]", bracket_start + 1)
                if close_bracket != -1 and close_bracket + 1 < n and line[close_bracket + 1] == "(":
                    parsed = _parse_link_destination(line, close_bracket + 1)
                    if parsed is not None:
                        raw, next_idx = parsed
                        if raw:
                            targets.append((is_img, raw))
                        idx = next_idx
                        continue
            idx += 1
    return targets


def _build_active_tree(active_docs: dict[str, DocRecord]) -> list[dict[str, Any]]:
    """現行ドキュメント一覧から階層ツリー構造（フォルダ昇順→ファイル昇順）を構築する。"""
    root_node: dict[str, Any] = {"dirs": {}, "files": []}
    for doc in sorted(active_docs.values(), key=lambda d: d.rel_path):
        parts = doc.rel_path.split("/")
        cursor = root_node
        for seg in parts[:-1]:
            cursor = cursor["dirs"].setdefault(seg, {"dirs": {}, "files": []})
        cursor["files"].append(doc)

    def _serialize(node: dict[str, Any], prefix: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for dirname in sorted(node["dirs"].keys()):
            sub_prefix = f"{prefix}/{dirname}" if prefix else dirname
            children = _serialize(node["dirs"][dirname], sub_prefix)
            items.append(
                {
                    "kind": "dir",
                    "name": dirname,
                    "path": sub_prefix,
                    "count": _count_files(children),
                    "children": children,
                }
            )
        for doc in node["files"]:
            items.append(
                {
                    "kind": "doc",
                    "id": doc.doc_id,
                    "name": Path(doc.rel_path).name,
                    "title": doc.title,
                    "rel_path": doc.rel_path,
                    "doc_type": doc.doc_type,
                    "doc_type_label": doc.doc_type_label,
                    "method": doc.method,
                    "archived": False,
                    "def_count": len(doc.definitions),
                    "binding_count": len(doc.bindings),
                    "history_count": len(doc.history_generations),
                }
            )
        return items

    def _count_files(nodes: list[dict[str, Any]]) -> int:
        total = 0
        for n in nodes:
            if n["kind"] == "doc":
                total += 1
            else:
                total += int(n.get("count", 0))
        return total

    return _serialize(root_node, "")


def scan_project(spec: ProjectSpec) -> ProjectSnapshot:
    """1プロジェクトの現行ツリー・`old/*.md` 履歴・追跡索引・画像資産を読取専用で走査する。"""
    root_real = spec.root_real
    # 閲覧アプリは v2-contracts.md §7 に従い、外向き symlink でサーバーを落とさず対象除外＋記録へ統一する
    active_files, scan_issues = iter_active_files(
        root_real,
        extra_exclude_dirs=VIEWER_EXTRA_EXCLUDE_DIRS,
        skip_outward_symlinks=True,
    )
    trace_status, trace_by_doc, trace_summary = _load_trace_index_readonly(root_real)

    active_docs: dict[str, DocRecord] = {}
    active_by_rel: dict[str, DocRecord] = {}
    skipped: list[dict[str, str]] = []
    assets: dict[str, AssetRecord] = {}

    for rel_posix, resolved_path in active_files:
        if resolved_path.suffix.lower() not in _MD_EXTS:
            continue
        text, _raw, err = read_utf8_bounded(resolved_path)
        if err is not None or text is None:
            skipped.append({"rel_path": rel_posix, "reason": err or "read_error", "archived": "false"})
            continue
        headings = extract_headings(text)
        doc_type = classify_doc_type(rel_posix, text, headings=headings)
        meta = get_doc_type_meta(doc_type)
        title = _extract_title(text, headings, rel_posix)
        doc_id = _opaque_id("doc", f"{spec.project_id}:active:{rel_posix}")
        defs = trace_by_doc.get(rel_posix, [])
        flat_bindings: list[dict[str, Any]] = []
        seen_binding_keys: set[tuple[str, str, int]] = set()
        for d in defs:
            for b in d.get("bindings", []):
                bkey = (b["path"], b["symbol"], b["start_line"])
                if bkey not in seen_binding_keys:
                    seen_binding_keys.add(bkey)
                    flat_bindings.append(b)

        record = DocRecord(
            doc_id=doc_id,
            rel_path=rel_posix,
            resolved_path=resolved_path,
            title=title,
            doc_type=doc_type,
            doc_type_label=meta["label"],
            method=meta["method"],
            archived=False,
            content=text,
            headings=headings,
            definitions=defs,
            bindings=flat_bindings,
        )
        active_docs[doc_id] = record
        active_by_rel[rel_posix] = record

    # 履歴専用走査（現行索引と完全分離）
    history_files, history_issues = _iter_history_markdown_files(root_real)
    scan_issues.extend(history_issues)

    archived_docs: dict[str, DocRecord] = {}
    archived_by_rel: dict[str, DocRecord] = {}

    for rel_posix, resolved_path, parent_dir_real in history_files:
        text, _raw, err = read_utf8_bounded(resolved_path)
        if err is not None or text is None:
            skipped.append({"rel_path": rel_posix, "reason": err or "read_error", "archived": "true"})
            continue
        retired_meta = _parse_retired_header(text, rel_posix)
        body_text = _strip_retired_header(text) if retired_meta["has_structured_header"] else text
        headings = extract_headings(body_text)
        source_path = retired_meta.get("source_path")
        classify_path = source_path if isinstance(source_path, str) and source_path.strip() else rel_posix
        doc_type = classify_doc_type(classify_path, body_text, headings=headings)
        meta = get_doc_type_meta(doc_type)
        title = _extract_title(body_text, headings, rel_posix)
        doc_id = _opaque_id("old", f"{spec.project_id}:archived:{rel_posix}")

        # 親となる現行文書への対応付け（退避ヘッダの source_path、または retire の日付接頭辞/gen 名から解決）
        parent_active_doc_id: str | None = None
        if isinstance(source_path, str) and source_path in active_by_rel:
            parent_active_doc_id = active_by_rel[source_path].doc_id
        else:
            cand_name: str | None = None
            gm = _GEN_FILENAME_RE.match(resolved_path.name)
            dm = _DATED_RETIRE_RE.match(resolved_path.name)
            if gm:
                cand_name = f"{gm.group(1)}{gm.group(3)}"
            elif dm:
                cand_name = f"{dm.group(1)}{dm.group(2)}"
            if cand_name:
                candidate_path = parent_dir_real / cand_name
                if candidate_path.is_relative_to(root_real):
                    cand_rel = to_posix_relpath(candidate_path, root_real)
                    if cand_rel in active_by_rel:
                        parent_active_doc_id = active_by_rel[cand_rel].doc_id

        record = DocRecord(
            doc_id=doc_id,
            rel_path=rel_posix,
            resolved_path=resolved_path,
            title=title,
            doc_type=doc_type,
            doc_type_label=meta["label"],
            method=meta["method"],
            archived=True,
            content=body_text,
            headings=headings,
            generation_id=retired_meta.get("generation_id"),
            parent_active_doc_id=parent_active_doc_id,
            retired_meta=retired_meta,
        )
        archived_docs[doc_id] = record
        archived_by_rel[rel_posix] = record

        if parent_active_doc_id and parent_active_doc_id in active_docs:
            active_docs[parent_active_doc_id].history_generations.append(
                {
                    "id": doc_id,
                    "rel_path": rel_posix,
                    "title": title,
                    "generation_id": record.generation_id,
                    "retired_at": retired_meta.get("retired_at"),
                    "reasons": retired_meta.get("reasons", []),
                }
            )

    # 履歴世代を新しい順（retired_at / rel_path 降順）へ整列する
    for doc in active_docs.values():
        doc.history_generations.sort(
            key=lambda g: (str(g.get("retired_at") or ""), str(g.get("rel_path") or "")),
            reverse=True,
        )

    # ローカル画像資産とプロジェクト内文書リンクを不透明 ID へ解決する
    all_by_rel: dict[str, DocRecord] = {**active_by_rel, **archived_by_rel}
    for doc in [*active_docs.values(), *archived_docs.values()]:
        base_dir = doc.resolved_path.parent
        for is_img, raw_dest in _extract_markdown_targets(doc.content):
            if raw_dest.startswith("#") or raw_dest.startswith("//") or _SCHEME_RE.match(raw_dest):
                continue
            clean_dest = raw_dest.split("#", 1)[0].split("?", 1)[0].strip()
            if not clean_dest:
                continue
            # retire_doc.py によるパーセント符号化（%20/%28/%29 等）を復号して実体パスへ解決する
            decoded_dest = unquote(clean_dest)
            candidates = [decoded_dest] if decoded_dest == clean_dest else [decoded_dest, clean_dest]
            target_path: Path | None = None
            for cand_dest in candidates:
                try:
                    validate_path_chars(cand_dest)
                    cand_path = ensure_within_root(cand_dest, root_real, base_dir=base_dir)
                except SeihonPathError:
                    continue
                if cand_path.is_file():
                    target_path = cand_path
                    break
            if target_path is None:
                continue
            target_rel = to_posix_relpath(target_path, root_real)
            if is_img:
                ext = target_path.suffix.lower()
                mime = _ALLOWED_IMAGE_MIMES.get(ext)
                if not mime:
                    continue
                try:
                    if target_path.stat().st_size > _MAX_ASSET_BYTES:
                        continue
                except OSError:
                    continue
                asset_id = _opaque_id("ast", f"{spec.project_id}:{target_rel}")
                if asset_id not in assets:
                    assets[asset_id] = AssetRecord(
                        asset_id=asset_id,
                        rel_path=target_rel,
                        resolved_path=target_path,
                        content_type=mime,
                    )
                doc.assets_map[raw_dest] = f"/api/projects/{spec.project_id}/assets/{asset_id}"
            else:
                linked = all_by_rel.get(target_rel)
                if linked is not None:
                    doc.doc_links_map[raw_dest] = linked.doc_id

    active_tree = _build_active_tree(active_docs)

    # 既定表示文書: 21種分類済み工程ドキュメントを優先し、無ければ先頭の現行文書・退避文書
    default_doc_id: str | None = None
    classified = [d for d in sorted(active_docs.values(), key=lambda x: x.rel_path) if d.doc_type in DOC_TYPE_CATALOG]
    if classified:
        default_doc_id = classified[0].doc_id
    elif active_docs:
        default_doc_id = sorted(active_docs.values(), key=lambda x: x.rel_path)[0].doc_id
    elif archived_docs:
        default_doc_id = sorted(archived_docs.values(), key=lambda x: x.rel_path)[0].doc_id

    return ProjectSnapshot(
        spec=spec,
        active_docs=active_docs,
        archived_docs=archived_docs,
        assets=assets,
        active_tree=active_tree,
        skipped=skipped,
        scan_issues=scan_issues,
        trace_status=trace_status,
        trace_summary=trace_summary,
        default_doc_id=default_doc_id,
    )


class ViewerState:
    """スレッドセーフな読取専用プロジェクトスナップショット管理。"""

    def __init__(
        self,
        specs: list[ProjectSpec],
        *,
        project_root: str | None = None,
        registry_path: str | None = None,
        cwd: Path | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._specs = list(specs)
        self._project_root = project_root
        self._registry_path = registry_path
        self._cwd = cwd
        self._snapshots: dict[str, ProjectSnapshot] = {}
        self.refresh_all()

    def refresh_all(self) -> None:
        with self._lock:
            current_specs = list(self._specs)
        next_specs = current_specs
        if self._registry_path is not None:
            try:
                next_specs = load_project_specs(
                    project_root=self._project_root,
                    registry_path=self._registry_path,
                    cwd=self._cwd,
                )
            except (SeihonPathError, SeihonJsonError, OSError, ValueError):
                next_specs = current_specs
        # ディスク走査はロック外で完了させ、並行 GET の待機を最小化する
        next_snapshots = {spec.project_id: scan_project(spec) for spec in next_specs}
        with self._lock:
            self._specs = next_specs
            self._snapshots = next_snapshots

    def list_projects_payload(self) -> list[dict[str, Any]]:
        with self._lock:
            result: list[dict[str, Any]] = []
            for spec in self._specs:
                snap = self._snapshots[spec.project_id]
                method_counts = {"waterfall": 0, "agile": 0, "common": 0, "other": 0}
                for d in snap.active_docs.values():
                    method_counts[d.method] = method_counts.get(d.method, 0) + 1
                result.append(
                    {
                        "id": spec.project_id,
                        "name": spec.name,
                        "active_count": len(snap.active_docs),
                        "archived_count": len(snap.archived_docs),
                        "skipped_count": len(snap.skipped),
                        "trace_status": snap.trace_status,
                        "trace_summary": snap.trace_summary,
                        "method_counts": method_counts,
                        "default_doc_id": snap.default_doc_id,
                    }
                )
            return result

    def get_tree_payload(self, project_id: str) -> dict[str, Any] | None:
        with self._lock:
            snap = self._snapshots.get(project_id)
            if snap is None:
                return None
            active_list = [
                {
                    "id": d.doc_id,
                    "rel_path": d.rel_path,
                    "title": d.title,
                    "doc_type": d.doc_type,
                    "doc_type_label": d.doc_type_label,
                    "method": d.method,
                    "archived": False,
                    "def_count": len(d.definitions),
                    "binding_count": len(d.bindings),
                    "history_count": len(d.history_generations),
                }
                for d in sorted(snap.active_docs.values(), key=lambda x: x.rel_path)
            ]
            archived_list = [
                {
                    "id": d.doc_id,
                    "rel_path": d.rel_path,
                    "title": d.title,
                    "doc_type": d.doc_type,
                    "doc_type_label": d.doc_type_label,
                    "method": d.method,
                    "archived": True,
                    "generation_id": d.generation_id,
                    "parent_active_doc_id": d.parent_active_doc_id,
                    "retired_at": (d.retired_meta or {}).get("retired_at"),
                    "reasons": (d.retired_meta or {}).get("reasons", []),
                }
                for d in sorted(
                    snap.archived_docs.values(),
                    key=lambda x: (str((x.retired_meta or {}).get("retired_at") or ""), x.rel_path),
                    reverse=True,
                )
            ]
            return {
                "project": {
                    "id": snap.spec.project_id,
                    "name": snap.spec.name,
                    "active_count": len(snap.active_docs),
                    "archived_count": len(snap.archived_docs),
                    "trace_status": snap.trace_status,
                    "trace_summary": snap.trace_summary,
                    "default_doc_id": snap.default_doc_id,
                },
                "active_tree": snap.active_tree,
                "active_docs": active_list,
                "archived_docs": archived_list,
                "skipped": snap.skipped,
                "scan_issues": snap.scan_issues,
            }

    def get_doc_payload(self, project_id: str, doc_id: str) -> dict[str, Any] | None:
        with self._lock:
            snap = self._snapshots.get(project_id)
            if snap is None:
                return None
            doc = snap.active_docs.get(doc_id) or snap.archived_docs.get(doc_id)
            if doc is None:
                return None
            parent_doc_summary: dict[str, str] | None = None
            if doc.parent_active_doc_id and doc.parent_active_doc_id in snap.active_docs:
                parent = snap.active_docs[doc.parent_active_doc_id]
                parent_doc_summary = {
                    "id": parent.doc_id,
                    "title": parent.title,
                    "rel_path": parent.rel_path,
                }
            return {
                "id": doc.doc_id,
                "project_id": snap.spec.project_id,
                "rel_path": doc.rel_path,
                "title": doc.title,
                "doc_type": doc.doc_type,
                "doc_type_label": doc.doc_type_label,
                "method": doc.method,
                "archived": doc.archived,
                "generation_id": doc.generation_id,
                "parent_active_doc_id": doc.parent_active_doc_id,
                "parent_active_doc": parent_doc_summary,
                "retired_meta": doc.retired_meta,
                "content": doc.content,
                "headings": doc.headings,
                "definitions": doc.definitions,
                "bindings": doc.bindings,
                "history_generations": doc.history_generations,
                "assets_map": doc.assets_map,
                "doc_links_map": doc.doc_links_map,
            }

    def get_asset(self, project_id: str, asset_id: str) -> tuple[AssetRecord, Path] | None:
        with self._lock:
            snap = self._snapshots.get(project_id)
            if snap is None:
                return None
            asset = snap.assets.get(asset_id)
            if asset is None:
                return None
            return asset, snap.spec.root_real
