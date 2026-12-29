#!/usr/bin/env python3
"""seihon v2 共通ファイルシステム境界・走査・原子的保存ユーティリティ。

責務:
- プロジェクトルート（root_real）の3段決定規則（v2-contracts.md §7）
- Path.resolve() による1回正規化と is_relative_to(root_real) の包含検証
- パス文字列中の危険制御文字（NUL・改行・Bidi/ゼロ幅文字）の拒否
- 既定走査除外ディレクトリと外向き symlink の安全な走査
- 同一ディレクトリ一時ファイル＋fsync＋os.replace による原子的JSON保存
- 重複キーを拒否する厳格JSON読み込み
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
import unicodedata
from pathlib import Path
from typing import Any, Iterator

# v2-contracts.md §6: 現行走査の既定除外ディレクトリ名（*.tsuzuri は接尾辞で別途判定）
DEFAULT_EXCLUDE_DIRS: frozenset[str] = frozenset(
    {
        "old",
        ".seihon",
        ".git",
        "node_modules",
        "__pycache__",
    }
)

# 結合絵文字の ZWJ と異体字セレクタはファイル名として正当なため許可する（SEC-10-F1）
_ALLOWED_FORMAT_CHARS: frozenset[str] = frozenset({"\u200d", "\ufe0e", "\ufe0f"})

# 単一ファイルの読み込み上限（既定 10 MiB・BATCH-10-A8）
DEFAULT_MAX_FILE_BYTES: int = 10 * 1024 * 1024


class SeihonPathError(ValueError):
    """パス検証・ルート解決・境界包含違反を表す例外（CLI終了コード2へ写像）。"""


class SeihonJsonError(ValueError):
    """JSON構文エラー・重複キー・スキーマ不正を表す例外。"""


def validate_path_chars(raw: str | os.PathLike[str]) -> str:
    """パス文字列から NUL・制御文字・Bidi/ゼロ幅文字を拒否し、検証済み文字列を返す。"""
    text = os.fspath(raw)
    if not text:
        raise SeihonPathError("空のパスは指定できない")
    for ch in text:
        if ch == "\x00" or ch in ("\r", "\n"):
            raise SeihonPathError(f"パスに制御文字が含まれている: {text!r}")
        if ch in _ALLOWED_FORMAT_CHARS:
            continue
        category = unicodedata.category(ch)
        if category in ("Cc", "Cf"):
            raise SeihonPathError(
                f"パスに禁止された制御・書式文字 U+{ord(ch):04X} が含まれている: {text!r}"
            )
    return text


def is_excluded_dir_name(name: str) -> bool:
    """現行走査で除外すべきディレクトリ名かを判定する。"""
    return name in DEFAULT_EXCLUDE_DIRS or name.endswith(".tsuzuri")


def _parse_ceiling_dirs() -> set[Path]:
    """GIT_CEILING_DIRECTORIES 環境変数に指定された探索停止ディレクトリ集合を返す（SEC-10-B5）。"""
    raw = os.environ.get("GIT_CEILING_DIRECTORIES", "")
    if not raw:
        return set()
    ceilings: set[Path] = set()
    for part in raw.split(os.pathsep):
        if not part:
            continue
        try:
            ceilings.add(Path(part).resolve())
        except OSError:
            continue
    return ceilings


def _find_ancestor_root(start_dir: Path) -> Path | None:
    """start_dir から親方向へ最初に .seihon/ または .git が現れるディレクトリを返す。"""
    current = start_dir.resolve()
    ceilings = _parse_ceiling_dirs()
    for candidate in (current, *current.parents):
        if candidate in ceilings:
            break
        if (candidate / ".seihon").is_dir() or (candidate / ".git").exists():
            return candidate
    return None


def resolve_root(
    explicit_root: str | os.PathLike[str] | None,
    target_path: str | os.PathLike[str] | None = None,
    *,
    allow_parent_fallback: bool = False,
    require_explicit: bool = False,
    missing_hint: str = "--root",
) -> Path:
    """v2-contracts.md §7 の3段決定規則で root_real を確定する。

    1. explicit_root 指定時（または require_explicit=True）はその実体ディレクトリを採用する。
    2. 未指定時は target_path の親（または現在ディレクトリ）から祖先方向へ .seihon/ または .git を探索する。
    3. ともに不在のときは allow_parent_fallback=True（check のみ）に限り対象親ディレクトリを採用し、
       それ以外は SeihonPathError を送出する。
    """
    if require_explicit and explicit_root is None:
        raise SeihonPathError(f"プロジェクトルートの指定が必須である（{missing_hint} を指定すること）")

    if explicit_root is not None:
        raw_root = validate_path_chars(explicit_root)
        root_path = Path(raw_root)
        if not root_path.exists():
            raise SeihonPathError(f"指定されたルートが存在しない: {raw_root}")
        root_real = root_path.resolve()
        if not root_real.is_dir():
            raise SeihonPathError(f"指定されたルートはディレクトリではない: {raw_root}")
        return root_real

    probe_dir: Path
    if target_path is not None:
        raw_target = validate_path_chars(target_path)
        t_path = Path(raw_target)
        if t_path.exists() and t_path.is_dir():
            probe_dir = t_path.resolve()
        else:
            # 未存在パスでも親の実体からルートを探索する
            probe_dir = t_path.parent.resolve() if t_path.parent != Path("") else Path.cwd().resolve()
    else:
        probe_dir = Path.cwd().resolve()

    found = _find_ancestor_root(probe_dir)
    if found is not None:
        return found

    if allow_parent_fallback and target_path is not None:
        raw_target = validate_path_chars(target_path)
        t_path = Path(raw_target)
        # 指定パスが外向き symlink でもリンク先へルートが逃げないよう、指定パス自体の親を固定する
        base_parent = t_path.parent if t_path.is_absolute() else (Path.cwd() / t_path).parent
        parent_real = base_parent.resolve()
        if parent_real.is_dir():
            return parent_real

    raise SeihonPathError(
        f"プロジェクトルート（.seihon/ または .git）を特定できないため、{missing_hint} を明示指定すること"
    )


def ensure_within_root(
    path: str | os.PathLike[str],
    root_real: Path,
    *,
    base_dir: Path | None = None,
) -> Path:
    """対象パスを1回だけ実体解決し、root_real 配下に収まることを検証して実体Pathを返す。"""
    raw = validate_path_chars(path)
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = (base_dir if base_dir is not None else root_real) / candidate
    resolved = candidate.resolve()
    if not resolved.is_relative_to(root_real):
        raise SeihonPathError(
            f"プロジェクトルート外へのアクセスは拒否された: {raw} (root={root_real})"
        )
    return resolved


def ensure_regular_external_file(path: str | os.PathLike[str]) -> Path:
    """--glossary / --registry 用のプロジェクト外読取専用通常ファイルを検証する。

    v2-contracts.md §7 の契約どおり symlink・ディレクトリ・特殊ファイル（FIFO 等）を
    O_NOFOLLOW / O_NONBLOCK で開いて拒否する。
    """
    raw = validate_path_chars(path)
    cand = Path(raw)
    try:
        lst = os.lstat(cand)
    except OSError as e:
        raise SeihonPathError(f"指定された通常ファイルが存在しない: {raw}") from e
    if stat.S_ISLNK(lst.st_mode):
        raise SeihonPathError(f"シンボリックリンクは指定できない: {raw}")
    if not stat.S_ISREG(lst.st_mode):
        raise SeihonPathError(f"指定されたパスは通常ファイルではない: {raw}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(str(cand), flags)
    except OSError as e:
        raise SeihonPathError(f"通常ファイルとして開けない: {raw} ({e})") from e
    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode):
            raise SeihonPathError(f"指定されたパスは通常ファイルではない: {raw}")
    finally:
        os.close(fd)
    return cand.resolve()


def to_posix_relpath(resolved_path: Path, root_real: Path) -> str:
    """root_real 配下の実体パスをプロジェクト相対POSIXパス文字列へ変換する。"""
    if not resolved_path.is_relative_to(root_real):
        raise SeihonPathError(
            f"プロジェクトルート外のパスは相対化できない: {resolved_path}"
        )
    return resolved_path.relative_to(root_real).as_posix()


def _open_regular_file_nonblocking(path: Path) -> tuple[int, os.stat_result]:
    """通常ファイルのみを非ブロッキングで開き (fd, fstat_result) を返す（FIFO等のハング防止）。"""
    st = path.stat()
    if not stat.S_ISREG(st.st_mode):
        raise OSError(f"通常ファイルではない: {path}")
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(str(path), flags)
    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode):
            raise OSError(f"通常ファイルではない: {path}")
        return fd, fst
    except BaseException:
        os.close(fd)
        raise


def load_json_strict(path: Path, *, max_bytes: int = DEFAULT_MAX_FILE_BYTES) -> Any:
    """重複キーを拒否しつつ UTF-8 JSON を安全に読み込む（SEC-10-A5 / BATCH-10-A8）。"""
    try:
        fd, fst = _open_regular_file_nonblocking(path)
    except OSError as e:
        raise SeihonJsonError(f"JSONファイルを通常ファイルとして開けない: {path}: {e}") from e
    try:
        if fst.st_size > max_bytes:
            os.close(fd)
            raise SeihonJsonError(
                f"JSONファイルが上限サイズ（{max_bytes}バイト）を超えている: {path}"
            )
        with os.fdopen(fd, "rb") as f:
            raw_bytes = f.read(max_bytes + 1)
    except SeihonJsonError:
        raise
    except OSError as e:
        raise SeihonJsonError(f"JSONファイルを読み込めない: {path}: {e}") from e
    if len(raw_bytes) > max_bytes:
        raise SeihonJsonError(
            f"JSONファイルが上限サイズ（{max_bytes}バイト）を超えている: {path}"
        )
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as e:
        raise SeihonJsonError(f"JSONファイルがUTF-8ではない: {path}: {e}") from e

    def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        obj: dict[str, Any] = {}
        for k, v in pairs:
            if k in obj:
                raise SeihonJsonError(f"JSON内に重複キーがある: {k!r} ({path})")
            obj[k] = v
        return obj

    try:
        return json.loads(text, object_pairs_hook=_reject_duplicate_keys)
    except json.JSONDecodeError as e:
        raise SeihonJsonError(f"JSON構文エラー: {path}: {e}") from e


def _fsync_dir(directory: Path) -> None:
    """POSIX環境で親ディレクトリを fsync し、rename後のディレクトリ項目を永続化する。"""
    if os.name != "posix":
        return
    flags = os.O_RDONLY
    if hasattr(os, "O_DIRECTORY"):
        flags |= os.O_DIRECTORY
    try:
        dir_fd = os.open(str(directory), flags)
    except OSError:
        return
    try:
        os.fsync(dir_fd)
    except OSError:
        pass
    finally:
        try:
            os.close(dir_fd)
        except OSError:
            pass


class StagedAtomicFile:
    """2相原子的保存ハンドル（prepare で書込+fsyncを完了し、commit で os.replace のみ実行する）。"""

    def __init__(self, tmp_path: Path, target_path: Path, parent_real: Path) -> None:
        self.tmp_path = tmp_path
        self.target_path = target_path
        self.parent_real = parent_real
        self._closed = False

    def commit(self) -> None:
        if self._closed:
            return
        try:
            os.replace(self.tmp_path, self.target_path)
        except BaseException:
            self.abort()
            raise
        # os.replace 成功時点で置換は確定済みのため、後続の親ディレクトリ fsync 失敗を置換失敗と混同しない
        self._closed = True
        try:
            _fsync_dir(self.parent_real)
        except OSError:
            pass

    def abort(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.tmp_path.unlink(missing_ok=True)
        except OSError:
            pass


def stage_atomic_bytes(
    target: Path,
    raw_bytes: bytes,
    root_real: Path,
    *,
    suffix: str = ".tmp",
) -> StagedAtomicFile:
    """同一ディレクトリ一時ファイルへ生バイト列を書き出して fsync 済みハンドルを返す（置換前）。"""
    parent = target.parent
    check_ancestor = parent
    while not check_ancestor.exists() and check_ancestor != check_ancestor.parent:
        check_ancestor = check_ancestor.parent
    ensure_within_root(check_ancestor, root_real)
    parent.mkdir(parents=True, exist_ok=True)
    parent_real = ensure_within_root(parent, root_real)
    target_candidate = parent_real / target.name
    if target_candidate.is_symlink():
        ensure_within_root(target_candidate, root_real)

    fd, tmp_name = tempfile.mkstemp(
        dir=str(parent_real),
        prefix=".seihon-tmp-",
        suffix=suffix,
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw_bytes)
            f.flush()
            os.fsync(f.fileno())
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return StagedAtomicFile(tmp_path, target_candidate, parent_real)


def atomic_write_bytes(
    target: Path,
    raw_bytes: bytes,
    root_real: Path,
    *,
    suffix: str = ".tmp",
) -> None:
    """root_real 内の target へ生バイト列を同一ディレクトリ一時ファイル＋fsync＋os.replace で保存する。"""
    staged = stage_atomic_bytes(target, raw_bytes, root_real, suffix=suffix)
    staged.commit()


def stage_atomic_json(
    target: Path,
    payload: Any,
    root_real: Path,
    *,
    max_bytes: int | None = None,
) -> StagedAtomicFile:
    """JSONをシリアライズ・上限検査し、同一ディレクトリ一時ファイルへ fsync 済みハンドルを返す。"""
    serialized = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    raw_bytes = serialized.encode("utf-8")
    if max_bytes is not None and len(raw_bytes) > max_bytes:
        raise SeihonJsonError(
            f"JSON出力サイズが上限（{max_bytes}バイト）を超えているため保存できない: {len(raw_bytes)}バイト ({target})"
        )
    return stage_atomic_bytes(target, raw_bytes, root_real, suffix=".json")


def atomic_write_json(
    target: Path,
    payload: Any,
    root_real: Path,
    *,
    max_bytes: int | None = None,
) -> None:
    """root_real 内の target へ同一ディレクトリ一時ファイル＋fsync＋os.replace で原子的に保存する。"""
    staged = stage_atomic_json(target, payload, root_real, max_bytes=max_bytes)
    staged.commit()


def sha256_file_streaming(path: Path, *, chunk_size: int = 1024 * 1024) -> str | None:
    """大容量ファイル（上限超過時など）を一定メモリでストリーミング走査し SHA-256 16進文字列を返す。"""
    h = hashlib.sha256()
    try:
        fd, _ = _open_regular_file_nonblocking(path)
        with os.fdopen(fd, "rb") as f:
            while True:
                chunk = f.read(chunk_size)
                if not chunk:
                    break
                h.update(chunk)
    except OSError:
        return None
    return h.hexdigest()


def read_utf8_bounded(path: Path, *, max_bytes: int = DEFAULT_MAX_FILE_BYTES) -> tuple[str | None, bytes | None, str | None]:
    """ファイルを上限サイズ付きで読み込み、(text, raw_bytes, error_reason) を返す。

    非UTF-8ファイルはクラッシュさせず error_reason="encoding_error" と raw_bytes を返す。
    サイズ超過・非通常ファイル・I/Oエラー時は (None, None, reason) を返す。
    """
    try:
        fd, fst = _open_regular_file_nonblocking(path)
    except OSError as e:
        return None, None, f"stat_error: {e}"
    if fst.st_size > max_bytes:
        os.close(fd)
        return None, None, f"file_too_large: {fst.st_size} > {max_bytes}"
    try:
        with os.fdopen(fd, "rb") as f:
            raw = f.read(max_bytes + 1)
    except OSError as e:
        return None, None, f"read_error: {e}"
    if len(raw) > max_bytes:
        return None, None, f"file_too_large: > {max_bytes}"
    try:
        # BOM 付き UTF-8 もデコード時にテキスト先頭 BOM を剥がして解析互換を保つ
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None, raw, "encoding_error"
    return text, raw, None


def iter_active_files(
    root_real: Path,
    *,
    extra_exclude_dirs: frozenset[str] = frozenset(),
    skip_outward_symlinks: bool = False,
) -> tuple[list[tuple[str, Path]], list[dict[str, str]]]:
    """現行走査規約に従い root_real 配下の通常ファイルを (rel_posix, resolved_path) の昇順で列挙する。

    外向き symlink および走査エラーは除外しつつ scan_issues リストへ記録する。
    """
    results: list[tuple[str, Path]] = []
    scan_issues: list[dict[str, str]] = []
    seen_realpaths: set[Path] = set()

    def _on_walk_error(err: OSError) -> None:
        scan_issues.append(
            {
                "code": "walk_error",
                "path": str(getattr(err, "filename", "") or ""),
                "detail": str(err),
            }
        )

    for dirpath, dirnames, filenames in os.walk(
        root_real, topdown=True, followlinks=False, onerror=_on_walk_error
    ):
        cur_dir = Path(dirpath)
        kept_dirs: list[str] = []
        for dname in sorted(dirnames):
            if is_excluded_dir_name(dname) or dname in extra_exclude_dirs:
                continue
            validate_path_chars(dname)
            dpath = cur_dir / dname
            if dpath.is_symlink():
                try:
                    resolved_d = dpath.resolve()
                except OSError as e:
                    scan_issues.append({"code": "symlink_error", "path": str(dpath), "detail": str(e)})
                    continue
                if not resolved_d.is_relative_to(root_real):
                    rel_d = dpath.relative_to(root_real).as_posix()
                    if skip_outward_symlinks:
                        scan_issues.append(
                            {
                                "code": "outward_symlink_excluded",
                                "path": rel_d,
                                "detail": "プロジェクトルート外を指すディレクトリsymlinkを除外した",
                            }
                        )
                        continue
                    raise SeihonPathError(
                        f"プロジェクトルート外を指すディレクトリsymlinkを検出した: {rel_d}"
                    )
                # 内向きディレクトリ symlink は循環防止のため os.walk で辿らない
                continue
            kept_dirs.append(dname)
        dirnames[:] = kept_dirs

        for fname in sorted(filenames):
            validate_path_chars(fname)
            fpath = cur_dir / fname
            try:
                resolved_f = fpath.resolve()
            except OSError as e:
                scan_issues.append({"code": "resolve_error", "path": str(fpath), "detail": str(e)})
                continue
            if not resolved_f.is_relative_to(root_real):
                rel_f = fpath.relative_to(root_real).as_posix()
                if skip_outward_symlinks:
                    scan_issues.append(
                        {
                            "code": "outward_symlink_excluded",
                            "path": rel_f,
                            "detail": "プロジェクトルート外を指すファイルsymlinkを除外した",
                        }
                    )
                    continue
                raise SeihonPathError(
                    f"プロジェクトルート外を指すファイルsymlinkを検出した: {rel_f}"
                )
            if not resolved_f.is_file():
                continue
            # 解決先が除外ディレクトリ（old/ や .seihon/ 等）配下なら内向きsymlink経由でも除外する
            rel_parts = resolved_f.relative_to(root_real).parts
            if any(
                is_excluded_dir_name(part) or part in extra_exclude_dirs
                for part in rel_parts[:-1]
            ):
                continue
            if resolved_f in seen_realpaths:
                continue
            seen_realpaths.add(resolved_f)
            rel_posix = to_posix_relpath(resolved_f, root_real)
            results.append((rel_posix, resolved_f))

    results.sort(key=lambda item: item[0])
    return results, scan_issues
