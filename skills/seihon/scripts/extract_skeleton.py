#!/usr/bin/env python3
"""seihon v2 全21種doc_type 3層判定・4種一次データ証拠束JSON抽出エンジン。

仕様契約: skills/seihon/references/v2-contracts.md §4・§5・§6・§7、ADR-0002、ADR-0005
責務:
- 全21種 `doc_type` を純粋意図層（6種）・ハイブリッド契約層（9種）・構造投影層（6種）へ完全分類
- 純粋意図層（6種）はコード単体での逆生成を終了コード2で拒否し、
  明示指定の `--context-log` がある場合のみ `mode: "context_guided"` で文脈根拠付き証拠束を出力
- 4種一次データ（現行コード・自動 `git log`/`git diff`・明示 `--context-log`・現行仕様書＋上位要求）を
  読取専用で収集し、3系統の出典区分（`observed_from_code` / `from_context_log` / `normative_from_req`）を必須付与
- Python（`.py`）は標準 `ast.parse`＋`compile` で静的宣言を抽出し、SQL含む全非Python言語は
  検証済み上限付き生抜粋（`code_excerpt`）として層C（LLM推論）へそのまま引き渡す
"""
from __future__ import annotations

import ast
import hashlib
import os
import re
import stat
import subprocess
import sys
import unicodedata
import warnings
from pathlib import Path
from typing import Any

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from seihon_fs import (
    DEFAULT_MAX_FILE_BYTES,
    SeihonPathError,
    _fsync_dir,
    ensure_within_root,
    is_excluded_dir_name,
    iter_active_files,
    read_utf8_bounded,
    stage_atomic_json,
    to_posix_relpath,
    validate_path_chars,
)
import trace_index

# v2-contracts.md §5: 全21種 doc_type の3層区分完全対応表（未分類0件・重複0件）
DOC_TYPE_TIERS: dict[str, dict[str, Any]] = {
    # 純粋意図層（6種: コード単体の逆生成禁止、--context-log 明示時のみ context_guided 許可）
    "pr-faq": {
        "methodology": "agile",
        "tier": "pure_intent",
        "retire_policy": "manual_only",
        "reverse_allowed": False,
        "preserved_sections": ["プレスリリース", "想定問答", "成功指標", "トレーサビリティ"],
        "target_sections": [],
        "normative_slots": [],
    },
    "rfc": {
        "methodology": "agile",
        "tier": "pure_intent",
        "retire_policy": "manual_only",
        "reverse_allowed": False,
        "preserved_sections": ["提案内容", "代替案", "未解決の論点", "トレーサビリティ"],
        "target_sections": [],
        "normative_slots": [],
    },
    "adr": {
        "methodology": "agile",
        "tier": "pure_intent",
        "retire_policy": "manual_only",
        "reverse_allowed": False,
        "preserved_sections": ["Context", "Decision", "Status", "却下案", "Consequences"],
        "target_sections": [],
        "normative_slots": [],
    },
    "user-story": {
        "methodology": "agile",
        "tier": "pure_intent",
        "retire_policy": "manual_only",
        "reverse_allowed": False,
        "preserved_sections": ["ユーザーストーリー", "受入基準"],
        "target_sections": [],
        "normative_slots": [],
    },
    "test-strategy": {
        "methodology": "waterfall",
        "tier": "pure_intent",
        "retire_policy": "manual_only",
        "reverse_allowed": False,
        "preserved_sections": ["テスト方針", "テストレベル", "トレーサビリティ"],
        "target_sections": [],
        "normative_slots": [],
    },
    "implementation-plan": {
        "methodology": "common",
        "tier": "pure_intent",
        "retire_policy": "manual_only",
        "reverse_allowed": False,
        "preserved_sections": ["作業の順番", "順番の理由", "トレーサビリティ"],
        "target_sections": [],
        "normative_slots": [],
    },
    # ハイブリッド契約層（9種: 意図枠保持・契約枠のみ部分更新）
    "srs": {
        "methodology": "waterfall",
        "tier": "hybrid_contract",
        "retire_policy": "allowed",
        "reverse_allowed": True,
        "preserved_sections": ["業務背景", "目的", "非機能目標の意図"],
        "target_sections": ["機能要件一覧", "非機能要件の差分突合", "トレーサビリティ"],
        "normative_slots": ["機能要件の業務保証条件", "非機能目標の規範根拠"],
    },
    "design-doc": {
        "methodology": "agile",
        "tier": "hybrid_contract",
        "retire_policy": "allowed",
        "reverse_allowed": True,
        "preserved_sections": ["Context", "Goals / Non-Goals", "検討した代替案"],
        "target_sections": ["設計の全体像", "横断懸念", "トレーサビリティ"],
        "normative_slots": ["設計判断の制約・非目標の根拠"],
    },
    "glossary": {
        "methodology": "common",
        "tier": "hybrid_contract",
        "retire_policy": "allowed",
        "reverse_allowed": True,
        "preserved_sections": ["用語定義", "コンテキスト境界"],
        "target_sections": ["コード識別子対応列の差分突合"],
        "normative_slots": ["業務ドメイン用語の意味定義"],
    },
    "architecture-design": {
        "methodology": "waterfall",
        "tier": "hybrid_contract",
        "retire_policy": "allowed",
        "reverse_allowed": True,
        "preserved_sections": ["技術選定", "却下案", "横断懸念"],
        "target_sections": ["アーキテクチャ方式の構成要素", "トレーサビリティ"],
        "normative_slots": ["方式選定の非機能・業務制約根拠"],
    },
    "nonfunctional-design": {
        "methodology": "waterfall",
        "tier": "hybrid_contract",
        "retire_policy": "allowed",
        "reverse_allowed": True,
        "preserved_sections": ["非機能目標値（SLA/SLOの規範根拠）"],
        "target_sections": ["測定方法", "実設定との差分突合", "トレーサビリティ"],
        "normative_slots": ["SLA/SLO目標値の合意根拠"],
    },
    "operations-design": {
        "methodology": "waterfall",
        "tier": "hybrid_contract",
        "retire_policy": "allowed",
        "reverse_allowed": True,
        "preserved_sections": ["運用方針", "移行方針"],
        "target_sections": ["監視項目", "構成対応", "トレーサビリティ"],
        "normative_slots": ["運用・移行の業務許容停止条件"],
    },
    "test-plan": {
        "methodology": "waterfall",
        "tier": "hybrid_contract",
        "retire_policy": "allowed",
        "reverse_allowed": True,
        "preserved_sections": ["終了基準", "リスク方針"],
        "target_sections": ["スコープ対象一覧", "トレーサビリティ"],
        "normative_slots": ["終了基準・出荷判定の合意根拠"],
    },
    "test-design-spec": {
        "methodology": "waterfall",
        "tier": "hybrid_contract",
        "retire_policy": "allowed",
        "reverse_allowed": True,
        "preserved_sections": ["網羅方針", "同値分割の設計意図"],
        "target_sections": ["テスト条件の対象対応", "トレーサビリティ"],
        "normative_slots": ["テスト条件の業務網羅根拠"],
    },
    "acceptance-criteria": {
        "methodology": "agile",
        "tier": "hybrid_contract",
        "retire_policy": "allowed",
        "reverse_allowed": True,
        "preserved_sections": ["受入シナリオの業務期待結果"],
        "target_sections": ["対象画面・API条件の突合", "トレーサビリティ"],
        "normative_slots": ["受入シナリオの業務期待結果（Then）"],
    },
    # 構造投影層（6種: 骨格抽出可・規範事項は上位要求/文脈ログ照合またはTBD）
    "external-design": {
        "methodology": "waterfall",
        "tier": "structural_projection",
        "retire_policy": "allowed",
        "reverse_allowed": True,
        "preserved_sections": ["外部IFの保証条件"],
        "target_sections": ["画面設計", "外部インターフェース", "トレーサビリティ"],
        "normative_slots": ["外部インターフェースの保証条件・契約応答"],
    },
    "data-design": {
        "methodology": "waterfall",
        "tier": "structural_projection",
        "retire_policy": "allowed",
        "reverse_allowed": True,
        "preserved_sections": ["論理データの業務制約・多重度根拠"],
        "target_sections": ["論理ER", "エンティティ構成", "トレーサビリティ"],
        "normative_slots": ["論理データの業務制約・多重度根拠"],
    },
    "detailed-design-data": {
        "methodology": "waterfall",
        "tier": "structural_projection",
        "retire_policy": "allowed",
        "reverse_allowed": True,
        "preserved_sections": ["制約の業務理由参照リンク"],
        "target_sections": ["物理ER", "テーブル定義", "制約とインデックス", "トレーサビリティ"],
        "normative_slots": ["物理制約・インデックスの業務理由参照"],
    },
    "detailed-design-process": {
        "methodology": "waterfall",
        "tier": "structural_projection",
        "retire_policy": "allowed",
        "reverse_allowed": True,
        "preserved_sections": ["処理仕様の業務例外根拠参照"],
        "target_sections": ["モジュール構造", "処理仕様", "トレーサビリティ"],
        "normative_slots": ["処理仕様の業務例外・エラー保証根拠"],
    },
    "test-case-spec": {
        "methodology": "waterfall",
        "tier": "structural_projection",
        "retire_policy": "allowed",
        "reverse_allowed": True,
        "preserved_sections": ["各ケースの期待結果"],
        "target_sections": ["テストケース一覧", "入力条件", "トレーサビリティ"],
        "normative_slots": ["各テストケースの期待結果"],
    },
    "test-procedure-spec": {
        "methodology": "waterfall",
        "tier": "structural_projection",
        "retire_policy": "allowed",
        "reverse_allowed": True,
        "preserved_sections": ["確認観点の規範参照"],
        "target_sections": ["前提", "実行手順", "トレーサビリティ"],
        "normative_slots": ["確認観点・合否基準の規範参照"],
    },
}

MAX_EXCERPT_LINES = 200
MAX_EXCERPT_BYTES = 16 * 1024
MAX_GIT_COMMITS = 20
MAX_GIT_DIFF_LINES = 200
MAX_GIT_DIFF_BYTES = 16 * 1024
MAX_GIT_PATH_ARGS = 100
GIT_TIMEOUT_SECONDS = 5.0

_UPPER_REQ_ID_PREFIXES = frozenset({"REQ", "NFR", "FR", "US", "AC", "UC", "SRS", "ADR", "RFC", "PRFAQ"})
_UPPER_REQ_PATH_TOKENS = frozenset(
    {
        "srs",
        "requirement",
        "requirements",
        "req",
        "story",
        "stories",
        "acceptance",
        "adr",
        "rfc",
        "prfaq",
    }
)
_UPPER_REQ_COMPOUND_STEMS = frozenset({"user-story", "user_story", "design-doc", "design_doc", "pr-faq", "pr_faq"})
_UPPER_REQ_HEADING_JA = (
    "機能要件",
    "非機能要件",
    "ユーザーストーリー",
    "受入基準",
    "受入シナリオ",
    "提案内容",
    "プレスリリース",
)
_UPPER_REQ_HEADING_EN = (
    "context",
    "decision",
    "requirements",
)
_NON_REQ_STEM_KEYWORDS = frozenset({"log", "logs", "changelog", "diary", "memo", "notes", "readme", "scratch"})

_ROUTE_DECORATOR_NAMES = frozenset({"route", "api_route", "get", "post", "put", "delete", "patch", "head", "options"})
_HTTP_METHODS = frozenset({"GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS", "TRACE", "CONNECT"})
_WEB_FRAMEWORK_MODULES = frozenset(
    {"fastapi", "flask", "starlette", "bottle", "sanic", "quart", "aiohttp", "litestar", "falcon", "tornado"}
)
_WEB_ROUTER_CTORS = frozenset(
    {"FastAPI", "APIRouter", "Flask", "Blueprint", "Starlette", "Router", "Bottle", "Sanic", "Quart", "Litestar", "RouteTableDef"}
)
_CONVENTIONAL_ROUTER_NAMES = frozenset(
    {"app", "router", "api", "api_router", "bp", "blueprint", "routes", "web_app", "server"}
)
_CONVENTIONAL_ROUTER_SUFFIXES = ("_app", "_router", "_bp", "_blueprint", "_routes")
_NON_ROUTER_CTOR_NAMES = frozenset(
    {
        "dict",
        "list",
        "set",
        "frozenset",
        "tuple",
        "str",
        "int",
        "float",
        "bool",
        "bytes",
        "bytearray",
        "defaultdict",
        "OrderedDict",
        "Counter",
        "ChainMap",
        "MappingProxyType",
        "SimpleNamespace",
    }
)

_LANGUAGE_BY_EXT: dict[str, str] = {
    ".py": "python",
    ".sql": "sql",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".go": "go",
    ".rs": "rust",
    ".java": "java",
    ".kt": "kotlin",
    ".kts": "kotlin",
    ".rb": "ruby",
    ".php": "php",
    ".cs": "csharp",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".cc": "cpp",
    ".cxx": "cpp",
    ".hpp": "cpp",
    ".hh": "cpp",
    ".swift": "swift",
    ".prisma": "prisma",
    ".graphql": "graphql",
    ".gql": "graphql",
    ".proto": "protobuf",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".json": "json",
    ".toml": "toml",
    ".sh": "shell",
    ".bash": "shell",
    ".html": "html",
    ".htm": "html",
    ".css": "css",
    ".scss": "scss",
}

# 未紐づけ時の既定観測対象に含めるソースコード・スキーマ拡張子（Markdown文書は除外）
_FALLBACK_CODE_EXTS = frozenset(
    {
        ".py",
        ".sql",
        ".ts",
        ".tsx",
        ".mts",
        ".cts",
        ".js",
        ".jsx",
        ".mjs",
        ".cjs",
        ".go",
        ".rs",
        ".java",
        ".kt",
        ".kts",
        ".rb",
        ".php",
        ".cs",
        ".c",
        ".h",
        ".cpp",
        ".cc",
        ".cxx",
        ".hpp",
        ".hh",
        ".swift",
        ".prisma",
        ".graphql",
        ".gql",
        ".proto",
    }
)

_TRANSPARENT_CONTROL_NODES: tuple[type[ast.AST], ...] = tuple(
    t
    for t in (
        ast.If,
        ast.For,
        ast.AsyncFor,
        ast.While,
        ast.With,
        ast.AsyncWith,
        ast.Try,
        getattr(ast, "TryStar", None),
        getattr(ast, "Match", None),
    )
    if t is not None
)


def _unparse_expr(node: ast.AST | None) -> str | None:
    if node is None:
        return None
    try:
        return ast.unparse(node)
    except Exception:
        return None


def _iter_control_bodies(ctrl: ast.AST) -> list[list[ast.stmt]]:
    """スコープを新設しない制御構文の文ブロック列を返す。"""
    bodies: list[list[ast.stmt]] = []
    for attr in ("body", "orelse", "finalbody"):
        stmts = getattr(ctrl, attr, None)
        if isinstance(stmts, list) and stmts:
            bodies.append(stmts)
    handlers = getattr(ctrl, "handlers", None)
    if isinstance(handlers, list):
        for h in handlers:
            if getattr(h, "body", None):
                bodies.append(h.body)
    cases = getattr(ctrl, "cases", None)
    if isinstance(cases, list):
        for case in cases:
            if getattr(case, "body", None):
                bodies.append(case.body)
    return bodies


def _binding_ids_for_span(
    bindings: list[dict[str, Any]],
    start_line: int,
    end_line: int,
) -> list[str]:
    """対象エンティティの行範囲と重なるバインディングのみから定義ID集合を抽出する。"""
    ids: set[str] = set()
    for bnd in bindings:
        if bnd.get("scope") == "file":
            ids.update(bnd.get("ids", []))
            continue
        b_start = int(bnd.get("start_line", 1))
        b_end = int(bnd.get("end_line", b_start))
        if not (end_line < b_start or start_line > b_end):
            ids.update(bnd.get("ids", []))
    return sorted(ids)


_INVISIBLE_LETTER_CODEPOINTS = frozenset({"\u115f", "\u1160", "\u3164", "\uffa0", "\u2800"})


def _has_meaningful_text(text: str) -> bool:
    """不可視文字・結合文字・空白のみを除外し、可視の基底文字（文字・数字・句読点・記号）が1文字以上あるか判定する（M70-02対策）。"""
    for ch in text:
        if ch.isspace() or ch in _INVISIBLE_LETTER_CODEPOINTS:
            continue
        cat = unicodedata.category(ch)
        # 結合記号（M*）・空白（Z*）・制御/フォーマット/未割当（C*）のみでは実質内容とみなさない
        if cat and cat[0] in ("L", "N", "P", "S"):
            return True
    return False


def _split_physical_lines(text: str) -> list[str]:
    """trace_index と同一規則（CRLF/LF/CR のみ）で物理行へ分割し、フォームフィード等の誤分割を防ぐ（M-03対策）。"""
    if not text:
        return []
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    if normalized.endswith("\n"):
        normalized = normalized[:-1]
    return normalized.split("\n")


def _slice_excerpt(
    lines: list[str],
    start_line: int,
    end_line: int,
    *,
    max_lines: int = MAX_EXCERPT_LINES,
    max_bytes: int = MAX_EXCERPT_BYTES,
) -> tuple[str, int, int, bool]:
    """1-based 両端閉区間の行範囲を上限付きで切り出し `(text, actual_end_line, span_line_count, truncated)` を返す。"""
    if not lines:
        return "", 1, 0, False
    lo = max(1, start_line)
    hi = min(len(lines), max(lo, end_line))
    span_lines = lines[lo - 1 : hi]
    total_count = len(span_lines)

    out_lines: list[str] = []
    used_bytes = 0
    truncated = False
    for idx, line in enumerate(span_lines):
        if idx >= max_lines:
            truncated = True
            break
        piece = line if idx == 0 else ("\n" + line)
        piece_bytes = len(piece.encode("utf-8"))
        if used_bytes + piece_bytes > max_bytes:
            # 最初の1行だけで上限を超える場合はUTF-8文字境界を保って先頭を切り出す
            if not out_lines:
                raw_cut = line.encode("utf-8")[:max_bytes].decode("utf-8", errors="ignore")
                out_lines.append(raw_cut)
            truncated = True
            break
        out_lines.append(line)
        used_bytes += piece_bytes

    actual_end = lo + max(0, len(out_lines) - 1)
    return "\n".join(out_lines), actual_end, total_count, truncated


def _extract_python_facts(
    source: str | bytes,
    rel_path: str,
    linked_ids_by_symbol: dict[str, list[str]],
    file_ids: list[str],
    path_bindings: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    """Python ファイルから標準 `ast.parse`＋`compile` で静的宣言（クラス・関数・ルート・例外）を抽出する。

    動的改変・モンキーパッチ抑止は行わず、静的に観測できる構文事実のみを `observed_from_code` として返す。
    深い式での再帰限界超過はファイル単位の診断へ閉じ込め、他ファイルの証拠収集を継続させる。
    """
    try:
        return _extract_python_facts_inner(
            source,
            rel_path,
            linked_ids_by_symbol,
            file_ids,
            path_bindings,
        )
    except RecursionError as e:
        return [], f"Python RecursionError: {e}"


def _extract_python_facts_inner(
    source: str | bytes,
    rel_path: str,
    linked_ids_by_symbol: dict[str, list[str]],
    file_ids: list[str],
    path_bindings: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    raw_bytes = source if isinstance(source, bytes) else source.encode("utf-8")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            tree = ast.parse(raw_bytes)
            # `ast.parse` だけでは捕捉できないコンパイル時意味エラーを実行せず検証する（自身の __future__ は継承しない・m72-01対策）
            compile(tree, rel_path, "exec", dont_inherit=True)
    except (SyntaxError, ValueError, RecursionError) as e:
        return [], f"Python {type(e).__name__}: {e}"

    has_explicit_bindings = path_bindings is not None
    symbol_bindings = [b for b in (path_bindings or []) if b.get("scope") == "symbol"]
    range_bindings = [b for b in (path_bindings or []) if b.get("scope") == "range"]

    def _symbol_binding_ids(qname: str, span_start: int, def_lineno: int, end_line: int) -> list[str]:
        if not has_explicit_bindings:
            return list(linked_ids_by_symbol.get(qname, []))
        matched: set[str] = set()
        for bnd in symbol_bindings:
            if bnd.get("symbol") != qname:
                continue
            b_start = int(bnd.get("start_line", 0))
            b_end = int(bnd.get("end_line", 0))
            if b_start in (span_start, def_lineno) and b_end == end_line:
                matched.update(bnd.get("ids", []))
        return sorted(matched)

    # スコープ別AST束縛カウント（LEGB + global/nonlocal + ImportFrom）により、
    # 無条件トップレベル単一束縛のルータ構築・ファクトリ・慣用import、または純粋未束縛の慣用名だけを静的ルート候補とする（M72-01・M72-02・M73-01・m73-01対策）
    web_modules: set[str] = set()
    web_ctors: set[str] = set()
    route_funcs: dict[str, str] = {}
    mod_store_counts: dict[str, int] = {}
    has_mod_star_import = False

    def _is_web_module(mod_name: str | None) -> bool:
        if not mod_name:
            return False
        return mod_name.split(".", 1)[0] in _WEB_FRAMEWORK_MODULES

    def _is_conventional_name(name: str) -> bool:
        low = name.lower()
        return low in _CONVENTIONAL_ROUTER_NAMES or low.endswith(_CONVENTIONAL_ROUTER_SUFFIXES)

    def _collect_scope_bindings(
        stmts: list[ast.stmt],
        *,
        is_module: bool,
    ) -> tuple[dict[str, int], set[str], dict[str, int], bool]:
        """同一スコープ内の束縛回数・global宣言集合・全ネスト階層のglobal再束縛・star import有無を集計する。"""
        counts: dict[str, int] = {}
        globals_decl: set[str] = set()
        global_rebinds: dict[str, int] = {}
        star_found = False

        def _inc(name: str | None) -> None:
            if name:
                counts[name] = counts.get(name, 0) + 1

        def _merge_child_globals(
            sub_counts: dict[str, int],
            sub_globals: set[str],
            sub_global_rebinds: dict[str, int],
        ) -> None:
            # 子スコープ自身の global 再束縛と孫以降の global 再束縛をすべて上位へ伝播する（M74-02対策）
            for gname in sub_globals:
                c = sub_counts.get(gname, 0)
                if c:
                    global_rebinds[gname] = global_rebinds.get(gname, 0) + c
            for gname, c in sub_global_rebinds.items():
                if c:
                    global_rebinds[gname] = global_rebinds.get(gname, 0) + c

        def _walk_comp_expr(node: ast.AST | None) -> None:
            """内包表記内部の式を走査する。反復変数は内包表記ローカルのため無視し、PEP 572のNamedExprのみ外側スコープへ計上する（m74-01対策）。"""
            if node is None:
                return
            if isinstance(node, ast.NamedExpr):
                _walk_comp_expr(node.value)
                if isinstance(node.target, ast.Name):
                    _inc(node.target.id)
                return
            if isinstance(node, ast.Lambda):
                for d in node.args.defaults:
                    _walk_comp_expr(d)
                for d in node.args.kw_defaults:
                    _walk_comp_expr(d)
                return
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                return
            for ch in ast.iter_child_nodes(node):
                _walk_comp_expr(ch)

        def _walk_expr(node: ast.AST | None) -> None:
            if node is None:
                return
            if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
                _inc(node.id)
                return
            if isinstance(node, ast.NamedExpr):
                _walk_expr(node.value)
                if isinstance(node.target, ast.Name):
                    _inc(node.target.id)
                return
            if isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
                # 最外周ジェネレータの iterable のみ外側スコープで評価され、本体と反復変数は内包表記スコープとなる
                if node.generators:
                    _walk_expr(node.generators[0].iter)
                    for if_expr in node.generators[0].ifs:
                        _walk_comp_expr(if_expr)
                    _walk_comp_expr(node.generators[0].target)
                    for gen in node.generators[1:]:
                        _walk_comp_expr(gen.iter)
                        _walk_comp_expr(gen.target)
                        for if_expr in gen.ifs:
                            _walk_comp_expr(if_expr)
                if isinstance(node, ast.DictComp):
                    _walk_comp_expr(node.key)
                    _walk_comp_expr(node.value)
                else:
                    _walk_comp_expr(node.elt)
                return
            if isinstance(node, ast.Lambda):
                for d in node.args.defaults:
                    _walk_expr(d)
                for d in node.args.kw_defaults:
                    _walk_expr(d)
                return
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                return
            for ch in ast.iter_child_nodes(node):
                _walk_expr(ch)

        def _walk_stmt_list(block: list[ast.stmt]) -> None:
            nonlocal star_found
            for st in block:
                if isinstance(st, ast.Global):
                    globals_decl.update(st.names)
                elif isinstance(st, ast.Import):
                    for alias in st.names:
                        _inc(alias.asname or alias.name.split(".", 1)[0])
                elif isinstance(st, ast.ImportFrom):
                    for alias in st.names:
                        if alias.name == "*":
                            star_found = True
                        else:
                            _inc(alias.asname or alias.name)
                elif hasattr(ast, "TypeAlias") and isinstance(st, ast.TypeAlias):
                    _walk_expr(st.name)
                elif isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    _inc(st.name)
                    for dec in st.decorator_list:
                        _walk_expr(dec)
                    for d in st.args.defaults:
                        _walk_expr(d)
                    for d in st.args.kw_defaults:
                        _walk_expr(d)
                    for a in (*st.args.posonlyargs, *st.args.args, *st.args.kwonlyargs):
                        _walk_expr(a.annotation)
                    if st.args.vararg is not None:
                        _walk_expr(st.args.vararg.annotation)
                    if st.args.kwarg is not None:
                        _walk_expr(st.args.kwarg.annotation)
                    _walk_expr(st.returns)
                    sub_c, sub_g, sub_gr, _ = _collect_scope_bindings(st.body, is_module=False)
                    _merge_child_globals(sub_c, sub_g, sub_gr)
                elif isinstance(st, ast.ClassDef):
                    _inc(st.name)
                    for dec in st.decorator_list:
                        _walk_expr(dec)
                    for b in st.bases:
                        _walk_expr(b)
                    for kw in st.keywords:
                        _walk_expr(kw.value)
                    sub_c, sub_g, sub_gr, _ = _collect_scope_bindings(st.body, is_module=False)
                    _merge_child_globals(sub_c, sub_g, sub_gr)
                elif isinstance(st, _TRANSPARENT_CONTROL_NODES):
                    # 制御構文ヘッダ・例外変数・matchパターン束縛・各分岐本体を同一スコープとして走査する
                    for attr in ("test", "iter", "subject", "target"):
                        _walk_expr(getattr(st, attr, None))
                    if isinstance(st, (ast.With, ast.AsyncWith)):
                        for wi in st.items:
                            _walk_expr(wi.context_expr)
                            _walk_expr(wi.optional_vars)
                    if isinstance(st, ast.Try) or (hasattr(ast, "TryStar") and isinstance(st, ast.TryStar)):
                        for h in getattr(st, "handlers", []):
                            _walk_expr(h.type)
                            _inc(h.name)
                    if hasattr(ast, "Match") and isinstance(st, ast.Match):
                        for case in st.cases:
                            _walk_expr(case.guard)
                            for pnode in ast.walk(case.pattern):
                                if hasattr(ast, "MatchAs") and isinstance(pnode, ast.MatchAs):
                                    _inc(pnode.name)
                                elif hasattr(ast, "MatchStar") and isinstance(pnode, ast.MatchStar):
                                    _inc(pnode.name)
                                elif hasattr(ast, "MatchMapping") and isinstance(pnode, ast.MatchMapping):
                                    _inc(pnode.rest)
                    for sub_body in _iter_control_bodies(st):
                        _walk_stmt_list(sub_body)
                else:
                    _walk_expr(st)

        _walk_stmt_list(stmts)
        if is_module:
            for gname, c in global_rebinds.items():
                counts[gname] = counts.get(gname, 0) + c
        return counts, globals_decl, global_rebinds, star_found

    mod_store_counts, _, _, has_mod_star_import = _collect_scope_bindings(tree.body, is_module=True)

    # 1. トップレベルの単一束縛 Web フレームワーク import のみを静的収集する（star import 存在時はモジュール束縛が不定のため全抑止・M74-01対策）
    imported_routers: set[str] = set()
    if not has_mod_star_import:
        for stmt in tree.body:
            if isinstance(stmt, ast.Import):
                for alias in stmt.names:
                    local_name = alias.asname or alias.name.split(".", 1)[0]
                    if _is_web_module(alias.name) and mod_store_counts.get(local_name, 0) == 1:
                        web_modules.add(local_name)
            elif isinstance(stmt, ast.ImportFrom):
                for alias in stmt.names:
                    if alias.name == "*":
                        continue
                    local_name = alias.asname or alias.name
                    if mod_store_counts.get(local_name, 0) != 1:
                        continue
                    if stmt.level == 0 and _is_web_module(stmt.module):
                        if alias.name in _WEB_ROUTER_CTORS:
                            web_ctors.add(local_name)
                        if alias.name.lower() in _ROUTE_DECORATOR_NAMES:
                            route_funcs[local_name] = alias.name.lower()
                        if alias.name == "web":
                            web_modules.add(local_name)
                    elif _is_conventional_name(alias.name) and _is_conventional_name(local_name):
                        # `from .server import app` のような単一束縛の慣用ルータ import のみ許可（`mapping as app` は除外・M73-01対策）
                        imported_routers.add(local_name)

    # 2. トップレベル単純代入かつモジュールスコープで束縛回数ちょうど1回の変数のみ、右辺の静的種別を判定する
    proven_routers: set[str] = set()
    factory_routers: set[str] = set()

    def _classify_top_call(val: ast.expr) -> str | None:
        if not isinstance(val, ast.Call):
            return None
        fn = val.func
        if isinstance(fn, ast.Name):
            if fn.id in _NON_ROUTER_CTOR_NAMES or mod_store_counts.get(fn.id, 0) > 1:
                return None
            if fn.id in web_ctors:
                return "proven"
            return "factory"
        if isinstance(fn, ast.Attribute):
            if fn.attr in _NON_ROUTER_CTOR_NAMES:
                return None
            if isinstance(fn.value, ast.Name):
                if mod_store_counts.get(fn.value.id, 0) > 1:
                    return None
                if fn.value.id in web_modules and fn.attr in _WEB_ROUTER_CTORS:
                    return "proven"
            return "factory"
        return None

    if not has_mod_star_import:
        for stmt in tree.body:
            tgt_name: str | None = None
            rhs_val: ast.expr | None = None
            if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
                tgt_name = stmt.targets[0].id
                rhs_val = stmt.value
            elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.value is not None:
                tgt_name = stmt.target.id
                rhs_val = stmt.value
            if tgt_name is None or rhs_val is None or mod_store_counts.get(tgt_name, 0) != 1:
                continue
            cls = _classify_top_call(rhs_val)
            if cls == "proven":
                proven_routers.add(tgt_name)
            elif cls == "factory":
                factory_routers.add(tgt_name)

    def _collect_raises(node: ast.AST) -> list[str]:
        raised: set[str] = set()

        def _walk_same_scope(cur: ast.AST) -> None:
            for child in ast.iter_child_nodes(cur):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                    continue
                if isinstance(child, ast.Raise) and child.exc is not None:
                    exc = child.exc
                    name = _unparse_expr(exc.func) if isinstance(exc, ast.Call) else _unparse_expr(exc)
                    if name:
                        raised.add(name)
                _walk_same_scope(child)

        _walk_same_scope(node)
        return sorted(raised)

    def _extract_route_path_arg(dec: ast.Call) -> str | None:
        if dec.args and isinstance(dec.args[0], ast.Constant) and isinstance(dec.args[0].value, str):
            return dec.args[0].value
        for kw in dec.keywords:
            if kw.arg in ("path", "rule") and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                return kw.value.value
        return None

    def _extract_route_methods(dec: ast.Call, method_name: str) -> list[str | None]:
        """HTTP メソッドを抽出する。`route`/`api_route` で静的確定できない場合は `None` を返す。"""
        if method_name in ("route", "api_route"):
            for kw in dec.keywords:
                if kw.arg in ("methods", "http_method"):
                    if isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                        v = kw.value.value.strip().upper()
                        return [v] if v in _HTTP_METHODS else [None]
                    if isinstance(kw.value, (ast.List, ast.Tuple, ast.Set)) and kw.value.elts:
                        vals: list[str] = []
                        for elt in kw.value.elts:
                            if not (isinstance(elt, ast.Constant) and isinstance(elt.value, str)):
                                return [None]
                            v = elt.value.strip().upper()
                            if v not in _HTTP_METHODS:
                                return [None]
                            vals.append(v)
                        return vals
                    return [None]
            return [None]
        return [method_name.upper()]

    def _extract_routes(decorators: list[ast.expr], shadowed_names: set[str]) -> list[dict[str, str | None]]:
        if has_mod_star_import:
            return []
        routes: list[dict[str, str | None]] = []
        for dec in decorators:
            if not isinstance(dec, ast.Call):
                continue
            path_arg = _extract_route_path_arg(dec)
            if path_arg is None:
                continue
            if isinstance(dec.func, ast.Attribute):
                if not isinstance(dec.func.value, ast.Name):
                    continue
                recv_name = dec.func.value.id
                method_name = dec.func.attr.lower()
                if method_name not in _ROUTE_DECORATOR_NAMES or recv_name in shadowed_names:
                    continue
                is_proven = recv_name in proven_routers or recv_name in web_modules
                is_conventional = (
                    not has_mod_star_import
                    and (
                        mod_store_counts.get(recv_name, 0) == 0
                        or recv_name in factory_routers
                        or recv_name in imported_routers
                    )
                    and _is_conventional_name(recv_name)
                )
                if not is_proven and not is_conventional:
                    continue
                if is_proven:
                    if not (path_arg == "" or path_arg.startswith("/")):
                        continue
                else:
                    if not path_arg.startswith("/"):
                        continue
                for m in _extract_route_methods(dec, method_name):
                    routes.append({"method": m, "path": path_arg})
            elif isinstance(dec.func, ast.Name):
                canonical_method = route_funcs.get(dec.func.id)
                if (
                    canonical_method is None
                    or canonical_method not in _ROUTE_DECORATOR_NAMES
                    or dec.func.id in shadowed_names
                ):
                    continue
                if not (path_arg == "" or path_arg.startswith("/")):
                    continue
                for m in _extract_route_methods(dec, canonical_method):
                    routes.append({"method": m, "path": path_arg})
        return routes

    def _collect_class_fields(stmts: list[ast.stmt]) -> list[dict[str, Any]]:
        fields: list[dict[str, Any]] = []
        for stmt in stmts:
            if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                fields.append({"name": stmt.target.id, "type": _unparse_expr(stmt.annotation)})
            elif isinstance(stmt, _TRANSPARENT_CONTROL_NODES):
                for sub_body in _iter_control_bodies(stmt):
                    fields.extend(_collect_class_fields(sub_body))
        return fields

    facts: list[dict[str, Any]] = []

    def _visit_stmts(
        stmts: list[ast.stmt],
        prefix: list[str],
        shadowed_names: set[str],
        *,
        conditional: bool = False,
    ) -> None:
        for child in stmts:
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qname = ".".join((*prefix, child.name))
                params: list[dict[str, Any]] = []
                for arg in child.args.posonlyargs:
                    params.append(
                        {"name": arg.arg, "type": _unparse_expr(arg.annotation), "kind": "positional_only"}
                    )
                for arg in child.args.args:
                    params.append(
                        {"name": arg.arg, "type": _unparse_expr(arg.annotation), "kind": "positional_or_keyword"}
                    )
                if child.args.vararg is not None:
                    params.append(
                        {
                            "name": f"*{child.args.vararg.arg}",
                            "type": _unparse_expr(child.args.vararg.annotation),
                            "kind": "var_positional",
                        }
                    )
                for arg in child.args.kwonlyargs:
                    params.append(
                        {"name": arg.arg, "type": _unparse_expr(arg.annotation), "kind": "keyword_only"}
                    )
                if child.args.kwarg is not None:
                    params.append(
                        {
                            "name": f"**{child.args.kwarg.arg}",
                            "type": _unparse_expr(child.args.kwarg.annotation),
                            "kind": "var_keyword",
                        }
                    )
                node_span_start = min(
                    [child.lineno, *(getattr(d, "lineno", child.lineno) for d in child.decorator_list)]
                )
                end_line = getattr(child, "end_lineno", child.lineno)
                sym_ids = _symbol_binding_ids(qname, node_span_start, child.lineno, end_line)
                span_ids = _binding_ids_for_span(range_bindings, node_span_start, end_line)
                ids = sorted(set(sym_ids) | set(file_ids) | set(span_ids))
                routes = _extract_routes(child.decorator_list, shadowed_names)
                raises = _collect_raises(child)
                facts.append(
                    {
                        "category": "python_route" if routes else "python_function",
                        "provenance": "observed_from_code",
                        "source": {
                            "path": rel_path,
                            "symbol": qname,
                            "start_line": child.lineno,
                            "end_line": end_line,
                        },
                        "linked_ids": ids,
                        "details": {
                            "async": isinstance(child, ast.AsyncFunctionDef),
                            "conditional": conditional,
                            "parameters": params,
                            "return_type": _unparse_expr(child.returns),
                            "routes": routes,
                            "raises": raises,
                        },
                    }
                )
                # 関数本体では仮引数とローカル束縛名が外側ルータを遮蔽する（外側スコープへは漏らさない・m73-01対策）
                fn_arg_names = {
                    a.arg
                    for a in (*child.args.posonlyargs, *child.args.args, *child.args.kwonlyargs)
                }
                if child.args.vararg is not None:
                    fn_arg_names.add(child.args.vararg.arg)
                if child.args.kwarg is not None:
                    fn_arg_names.add(child.args.kwarg.arg)
                tp_names = {tp.name for tp in getattr(child, "type_params", ()) if hasattr(tp, "name")}
                sub_counts, sub_globals, _, _ = _collect_scope_bindings(child.body, is_module=False)
                child_shadow = shadowed_names | fn_arg_names | tp_names | (set(sub_counts.keys()) - sub_globals)
                _visit_stmts(child.body, [*prefix, child.name], child_shadow, conditional=conditional)
            elif isinstance(child, ast.ClassDef):
                qname = ".".join((*prefix, child.name))
                bases = [b for b in (_unparse_expr(base) for base in child.bases) if b]
                fields = _collect_class_fields(child.body)
                cls_span_start = min(
                    [child.lineno, *(getattr(d, "lineno", child.lineno) for d in child.decorator_list)]
                )
                cls_end = getattr(child, "end_lineno", child.lineno)
                sym_ids = _symbol_binding_ids(qname, cls_span_start, child.lineno, cls_end)
                span_ids = _binding_ids_for_span(range_bindings, cls_span_start, cls_end)
                ids = sorted(set(sym_ids) | set(file_ids) | set(span_ids))
                facts.append(
                    {
                        "category": "python_class",
                        "provenance": "observed_from_code",
                        "source": {
                            "path": rel_path,
                            "symbol": qname,
                            "start_line": child.lineno,
                            "end_line": cls_end,
                        },
                        "linked_ids": ids,
                        "details": {
                            "conditional": conditional,
                            "bases": bases,
                            "fields": fields,
                        },
                    }
                )
                tp_names = {tp.name for tp in getattr(child, "type_params", ()) if hasattr(tp, "name")}
                sub_counts, sub_globals, _, _ = _collect_scope_bindings(child.body, is_module=False)
                child_shadow = shadowed_names | tp_names | (set(sub_counts.keys()) - sub_globals)
                _visit_stmts(child.body, [*prefix, child.name], child_shadow, conditional=conditional)
            elif isinstance(child, _TRANSPARENT_CONTROL_NODES):
                for sub_body in _iter_control_bodies(child):
                    _visit_stmts(sub_body, prefix, shadowed_names, conditional=True)

    _visit_stmts(tree.body, [], set(), conditional=False)
    return facts, None


def _detect_language(rel_path: str) -> str:
    ext = Path(rel_path).suffix.lower()
    if ext in _LANGUAGE_BY_EXT:
        return _LANGUAGE_BY_EXT[ext]
    return ext.lstrip(".") if ext else "text"


def _extract_code_excerpt_facts(
    source_text: str,
    raw_bytes: bytes,
    rel_path: str,
    path_bindings: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """SQL含む全非Pythonコードに対し、手書きパーサを置かず検証済み上限付き生抜粋（`code_excerpt`）を生成する。"""
    lines = _split_physical_lines(source_text)
    file_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    lang = _detect_language(rel_path)

    file_ids = sorted(
        {
            i
            for b in path_bindings
            if b.get("scope") == "file"
            for i in b.get("ids", [])
        }
    )
    scoped_bindings = [b for b in path_bindings if b.get("scope") in ("symbol", "range")]

    facts: list[dict[str, Any]] = []
    if scoped_bindings:
        seen_spans: set[tuple[str, str, int, int]] = set()
        for bnd in sorted(
            scoped_bindings,
            key=lambda b: (
                int(b.get("start_line", 1)),
                int(b.get("end_line", b.get("start_line", 1))),
                str(b.get("symbol", "")),
                str(b.get("scope", "")),
            ),
        ):
            scope = str(bnd.get("scope", "range"))
            start_line = max(1, int(bnd.get("start_line", 1)))
            end_line = max(start_line, int(bnd.get("end_line", start_line)))
            symbol = str(bnd.get("symbol") or f"{Path(rel_path).name}:L{start_line}-L{end_line}")
            span_key = (scope, symbol, start_line, end_line)
            if span_key in seen_spans:
                continue
            seen_spans.add(span_key)
            excerpt, actual_end, span_count, truncated = _slice_excerpt(lines, start_line, end_line)
            linked_ids = sorted(set(file_ids) | set(_binding_ids_for_span(scoped_bindings, start_line, end_line)))
            facts.append(
                {
                    "category": "code_excerpt",
                    "provenance": "observed_from_code",
                    "source": {
                        "path": rel_path,
                        "symbol": symbol,
                        "start_line": start_line,
                        "end_line": actual_end,
                    },
                    "linked_ids": linked_ids,
                    "details": {
                        "language": lang,
                        "scope": scope,
                        "parse_mode": "verified_raw_excerpt",
                        "sha256": file_sha256,
                        "line_count": span_count,
                        "truncated": truncated,
                        "excerpt": excerpt,
                    },
                }
            )
    else:
        excerpt, actual_end, total_count, truncated = _slice_excerpt(lines, 1, max(1, len(lines)))
        facts.append(
            {
                "category": "code_excerpt",
                "provenance": "observed_from_code",
                "source": {
                    "path": rel_path,
                    "symbol": Path(rel_path).name,
                    "start_line": 1,
                    "end_line": actual_end,
                },
                "linked_ids": file_ids,
                "details": {
                    "language": lang,
                    "scope": "file",
                    "parse_mode": "verified_raw_excerpt",
                    "sha256": file_sha256,
                    "line_count": total_count,
                    "truncated": truncated,
                    "excerpt": excerpt,
                },
            }
        )
    return facts


def _open_regular_no_symlink_chain(cand: Path, base_dir: Path, raw_display: str) -> int:
    """全祖先コンポーネントを含めて symlink を一切辿らずに通常ファイルを開く（M-01対策）。"""
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    file_flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)

    if cand.is_absolute():
        parts = list(cand.parts)
        if len(parts) < 2:
            raise SeihonPathError(f"--context-log は通常ファイルのみ受理する: {raw_display}")
        anchor = parts[0]
        comps = parts[1:]
        try:
            cur_fd = os.open(anchor, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        except OSError as e:
            raise SeihonPathError(f"--context-log を通常ファイルとして開けない: {raw_display} ({e})") from e
    else:
        comps = [p for p in cand.parts if p and p != "."]
        if not comps:
            raise SeihonPathError(f"--context-log は通常ファイルのみ受理する: {raw_display}")
        try:
            cur_fd = os.open(str(base_dir.resolve()), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        except OSError as e:
            raise SeihonPathError(f"--context-log の起点ディレクトリを開けない: {raw_display} ({e})") from e

    try:
        for comp in comps[:-1]:
            if comp == ".":
                continue
            try:
                nxt_fd = os.open(comp, dir_flags, dir_fd=cur_fd)
            except OSError as e:
                raise SeihonPathError(
                    f"--context-log の経路にシンボリックリンクまたは不正なディレクトリが含まれている: {raw_display} ({e})"
                ) from e
            os.close(cur_fd)
            cur_fd = nxt_fd

        last = comps[-1]
        if last in ("", ".", ".."):
            raise SeihonPathError(f"--context-log は通常ファイルのみ受理する: {raw_display}")
        try:
            file_fd = os.open(last, file_flags, dir_fd=cur_fd)
        except OSError as e:
            raise SeihonPathError(f"--context-log を通常ファイルとして開けない: {raw_display} ({e})") from e
        return file_fd
    finally:
        try:
            os.close(cur_fd)
        except OSError:
            pass


def _read_regular_context_log(
    raw_path: str | os.PathLike[str],
    base_dir: Path,
    root_real: Path,
) -> tuple[Path, str, bool, str, str]:
    """`--context-log` で明示指定された読取専用通常ファイルを検証・読込する（親含むsymlink・特殊ファイル・空ファイル拒否）。

    戻り値: `(resolved_path, display_path, within_root, text, sha256)`。
    """
    raw = validate_path_chars(raw_path)
    cand = Path(raw)
    fd = _open_regular_no_symlink_chain(cand, base_dir, raw)

    fd_owned = True
    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode):
            raise SeihonPathError(f"--context-log は通常ファイルのみ受理する: {raw}")
        if fst.st_size > DEFAULT_MAX_FILE_BYTES:
            raise SeihonPathError(
                f"--context-log が上限サイズ（{DEFAULT_MAX_FILE_BYTES}バイト）を超えている: {raw}"
            )
        fd_owned = False
        with os.fdopen(fd, "rb") as f:
            raw_bytes = f.read(DEFAULT_MAX_FILE_BYTES + 1)
    except SeihonPathError:
        raise
    except OSError as e:
        raise SeihonPathError(f"--context-log を読み込めない: {raw} ({e})") from e
    finally:
        if fd_owned:
            try:
                os.close(fd)
            except OSError:
                pass

    if len(raw_bytes) > DEFAULT_MAX_FILE_BYTES:
        raise SeihonPathError(
            f"--context-log が上限サイズ（{DEFAULT_MAX_FILE_BYTES}バイト）を超えている: {raw}"
        )
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as e:
        raise SeihonPathError(f"--context-log は UTF-8 テキストである必要がある: {raw} ({e})") from e

    if not _has_meaningful_text(text):
        raise SeihonPathError(f"--context-log が実質空（空白・BOM・結合文字・不可視制御文字のみ）のため根拠として受理できない: {raw}")

    full_cand = cand if cand.is_absolute() else (base_dir / cand)
    resolved = full_cand.resolve()
    within_root = resolved.is_relative_to(root_real)
    display_path = to_posix_relpath(resolved, root_real) if within_root else resolved.as_posix()
    file_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    return resolved, display_path, within_root, text, file_sha256


def _run_git_readonly(root_real: Path, args: list[str]) -> tuple[int, str, str]:
    """読取専用 git コマンドをシェル非経由・外部フック抑止・リテラル pathspec 固定・タイムアウト付きで安全に実行する。"""
    try:
        proc = subprocess.run(
            [
                "git",
                "-c",
                "core.fsmonitor=false",
                "-c",
                "diff.external=",
                "-c",
                "core.quotepath=false",
                "--literal-pathspecs",
                "-C",
                str(root_real),
                *args,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=GIT_TIMEOUT_SECONDS,
            shell=False,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except FileNotFoundError:
        return 127, "", "git command not found"
    except subprocess.TimeoutExpired:
        return 124, "", "git command timed out"
    except OSError as e:
        return 1, "", str(e)


def _collect_git_history(
    root_real: Path,
    doc_rel: str,
    target_code_rels: list[str],
) -> dict[str, Any]:
    """対象仕様書の最終更新以降の `git log`/`git diff` を自動収集する（非git環境でも安全に縮退）。"""
    empty: dict[str, Any] = {
        "available": False,
        "reason": None,
        "since_commit": None,
        "commits": [],
        "diff_stat": "",
        "diff_excerpt": "",
        "truncated": False,
    }
    rc, out, err = _run_git_readonly(root_real, ["rev-parse", "--is-inside-work-tree"])
    if rc != 0 or out.strip() != "true":
        empty["reason"] = "git_unavailable" if rc == 127 else ("git_timeout" if rc == 124 else "not_a_git_repository")
        return empty

    # 対象仕様書の最終更新コミットを特定する
    rc_doc, out_doc, _ = _run_git_readonly(
        root_real, ["log", "--no-show-signature", "-n", "1", "--format=%H", "--", doc_rel]
    )
    since_commit = out_doc.strip() if rc_doc == 0 and out_doc.strip() else None

    pathspec: list[str] = ["--", "."]
    if target_code_rels and len(target_code_rels) <= MAX_GIT_PATH_ARGS:
        pathspec = ["--", *target_code_rels]

    log_args = ["log", "--no-show-signature", f"-n{MAX_GIT_COMMITS}", "--format=%H\x1f%cI\x1f%s"]
    if since_commit:
        log_args.append(f"{since_commit}..HEAD")
    log_args.extend(pathspec)

    commits: list[dict[str, str]] = []
    rc_log, out_log, _ = _run_git_readonly(root_real, log_args)
    if rc_log == 0:
        for line in out_log.splitlines():
            parts = line.split("\x1f", 2)
            if len(parts) == 3:
                commits.append({"hash": parts[0], "date": parts[1], "subject": parts[2]})

    diff_stat = ""
    diff_excerpt = ""
    diff_truncated = False

    # since_commit 単体を基準にすることで、最終仕様書更新以降のコミット済み差分と未コミット作業差分をまとめて取得する
    diff_base = since_commit if since_commit else "HEAD"
    stat_args = ["diff", "--no-ext-diff", "--no-textconv", "--no-color", "--stat", diff_base, *pathspec]
    diff_args = ["diff", "--no-ext-diff", "--no-textconv", "--no-color", "-U3", diff_base, *pathspec]

    rc_stat, out_stat, _ = _run_git_readonly(root_real, stat_args)
    if rc_stat == 0:
        diff_stat = out_stat.strip()

    rc_diff, out_diff, _ = _run_git_readonly(root_real, diff_args)
    if rc_diff == 0 and out_diff:
        diff_lines = _split_physical_lines(out_diff)
        diff_excerpt, _, _, diff_truncated = _slice_excerpt(
            diff_lines,
            1,
            len(diff_lines),
            max_lines=MAX_GIT_DIFF_LINES,
            max_bytes=MAX_GIT_DIFF_BYTES,
        )

    return {
        "available": True,
        "reason": None,
        "since_commit": since_commit,
        "commits": commits,
        "diff_stat": diff_stat,
        "diff_excerpt": diff_excerpt,
        "truncated": diff_truncated,
    }


def _validate_target_doc(raw_path: str | os.PathLike[str], base_dir: Path, root_real: Path) -> tuple[Path, str]:
    raw = validate_path_chars(raw_path)
    cand = Path(raw)
    if not cand.is_absolute():
        cand = base_dir / cand
    parent_real = ensure_within_root(cand.parent, root_real)
    direct = parent_real / cand.name
    if direct.is_symlink():
        raise SeihonPathError(f"シンボリックリンクは逆生成対象にできない: {raw}")
    resolved = ensure_within_root(direct, root_real)
    if not resolved.exists() or not resolved.is_file() or not stat.S_ISREG(resolved.stat().st_mode):
        raise SeihonPathError(f"対象文書が存在しないか通常ファイルではない: {raw}")
    rel_posix = to_posix_relpath(resolved, root_real)
    if any(is_excluded_dir_name(part) for part in rel_posix.split("/")[:-1]):
        raise SeihonPathError(f"除外ディレクトリ配下のファイルは逆生成対象にできない: {rel_posix}")
    return resolved, rel_posix


def _validate_out_path(
    raw_out: str | os.PathLike[str],
    base_dir: Path,
    root_real: Path,
    doc_real: Path,
) -> Path:
    raw = validate_path_chars(raw_out)
    cand = Path(raw)
    if not cand.is_absolute():
        cand = base_dir / cand
    # 未存在ファイルでも親階層まで root_real 包含を検証し、既存ファイルや symlink の上書きを全面拒否する
    check_anc = cand.parent
    while not check_anc.exists() and check_anc != check_anc.parent:
        check_anc = check_anc.parent
    ensure_within_root(check_anc, root_real)
    if cand.parent.exists():
        parent_real = ensure_within_root(cand.parent, root_real)
        direct = parent_real / cand.name
        if direct.is_symlink():
            raise SeihonPathError(f"シンボリックリンクを --out 出力先に指定できない: {raw}")
        if direct.exists():
            raise SeihonPathError(
                f"既存ファイルを --out で上書きすることは禁止されている（新規パスを指定すること）: {raw}"
            )
    out_real = ensure_within_root(cand, root_real)
    if out_real == doc_real or out_real.exists():
        raise SeihonPathError(
            f"既存ファイルを --out で上書きすることは禁止されている（新規パスを指定すること）: {raw}"
        )
    rel_parts = to_posix_relpath(out_real, root_real).split("/")
    if any(part in ("old", ".git") for part in rel_parts[:-1]):
        raise SeihonPathError(f"保護ディレクトリ配下へは出力できない: {raw}")
    if len(rel_parts) >= 2 and rel_parts[0] == ".seihon" and rel_parts[1] == "tx":
        raise SeihonPathError(f"トランザクション管理領域へは出力できない: {raw}")
    return out_real


def _atomic_create_new_json(target: Path, payload: Any, root_real: Path) -> None:
    """新規作成専用の原子的JSON保存（POSIXでは hardlink により既存ファイル上書きを原子的拒否する）。"""
    staged = stage_atomic_json(target, payload, root_real)
    try:
        if os.name == "posix":
            os.link(staged.tmp_path, staged.target_path)
            staged.tmp_path.unlink(missing_ok=True)
            staged._closed = True
            _fsync_dir(staged.parent_real)
        else:
            if staged.target_path.exists():
                raise FileExistsError(f"出力先ファイルが既に存在する: {staged.target_path}")
            staged.commit()
    except FileExistsError as e:
        staged.abort()
        raise SeihonPathError(f"既存ファイルを --out で上書きすることは禁止されている: {target}") from e
    except BaseException:
        staged.abort()
        raise


def _is_upper_requirement_evidence(
    def_id: str,
    def_rel_path: str,
    def_file_path: Path | None,
    def_line: int | None = None,
) -> bool:
    """参照先が上位要求文書の有効本文宣言（YAML・フェンス・コメント・インデントコード外）であるかを厳格判定する。"""
    prefix = def_id.split("-", 1)[0]
    if prefix not in _UPPER_REQ_ID_PREFIXES:
        return False
    stem_lower = Path(def_rel_path).stem.lower()
    stem_tokens = [t for t in re.split(r"[^a-z0-9]+", stem_lower) if t]
    if stem_lower in _NON_REQ_STEM_KEYWORDS or any(t in _NON_REQ_STEM_KEYWORDS for t in stem_tokens):
        return False

    lines: list[str] | None = None
    body_start = 0
    fenced: list[bool] = []
    if def_file_path is not None and def_file_path.exists():
        text, _, err = read_utf8_bounded(def_file_path)
        if text is not None and err is None:
            from retire_doc import _find_fenced_line_mask, _skip_yaml_frontmatter_end

            lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
            body_start = _skip_yaml_frontmatter_end(lines)
            fenced = _find_fenced_line_mask(lines)
            if def_line is not None:
                line_idx = def_line - 1
                if line_idx < body_start or line_idx >= len(lines) or fenced[line_idx]:
                    return False
                in_c = False
                for i in range(body_start, line_idx + 1):
                    if fenced[i]:
                        continue
                    w = lines[i]
                    if in_c:
                        ec = w.find("-->")
                        if ec == -1:
                            if i == line_idx:
                                return False
                            continue
                        w = w[ec + 3 :]
                        in_c = False
                    w = re.sub(r"<!--.*?-->", "", w)
                    sc = w.find("<!--")
                    if sc != -1:
                        w = w[:sc]
                        in_c = True
                    if i == line_idx:
                        if not w.strip() or w.startswith("\t") or w.startswith("    "):
                            return False
                        if def_id not in w:
                            return False

    if stem_lower in _UPPER_REQ_COMPOUND_STEMS or any(t in _UPPER_REQ_PATH_TOKENS for t in stem_tokens):
        return True
    dir_tokens = [
        t
        for part in Path(def_rel_path).parts[:-1]
        for t in re.split(r"[^a-z0-9]+", part.lower())
        if t
    ]
    if any(t in _UPPER_REQ_PATH_TOKENS for t in dir_tokens):
        return True
    if lines is not None:
        in_html_comment = False
        for idx in range(body_start, len(lines)):
            if fenced[idx]:
                continue
            line = lines[idx]
            work = line
            if in_html_comment:
                end_c = work.find("-->")
                if end_c == -1:
                    continue
                work = work[end_c + 3 :]
                in_html_comment = False
            work = re.sub(r"<!--.*?-->", "", work)
            start_c = work.find("<!--")
            if start_c != -1:
                work = work[:start_c]
                in_html_comment = True
            if re.match(r"^ {0,3}#{1,6}[ \t]+", work):
                heading_lower = work.lower()
                if any(kw in work for kw in _UPPER_REQ_HEADING_JA):
                    return True
                if any(
                    re.search(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])", heading_lower)
                    for kw in _UPPER_REQ_HEADING_EN
                ):
                    return True
    return False


def _normative_status_value(has_upper_req: bool, has_context_log: bool) -> str:
    if has_upper_req and has_context_log:
        return "上位要求・文脈ログ参照あり（要照合）"
    if has_upper_req:
        return "上位要求参照あり（要照合）"
    if has_context_log:
        return "文脈ログ参照あり（要照合）"
    return "TBD（上位要求未確認）"


def _build_llm_handoff(doc_rel: str, doc_type: str, tier: str, mode: str) -> dict[str, Any]:
    return {
        "workflow": [
            "facts（observed_from_code / from_context_log / normative_from_req）・git_history・現行セッション文脈・旧仕様書を突合する",
            f"新版の {doc_type} 仕様書を .seihon/staging/<tx_id>/ 配下へ執筆し、現行仕様書（{doc_rel}）を直接上書きしない",
            "各記述は3系統の出典区分に従い、根拠が不在の規範条件・数値は推測せず TBD（上位要求未確認）として明示する",
            "seihon_cli.py check で標準検証を通した後、seihon_cli.py retire --replace-with で原子的に置換する",
        ],
        "provenance_rules": {
            "observed_from_code": "現行コードの事実のみを記述する。SQLや非Python言語の code_excerpt は文脈と合わせて意味読解する",
            "from_context_log": "明示指定された --context-log や現行セッションで合意された意思決定・変更理由を根拠として引用する",
            "normative_from_req": "上位要求（req_evidence）または文脈ログに根拠がある場合のみ確定し、不在時は TBD（上位要求未確認）とする",
        },
        "mode": mode,
        "tier": tier,
        "live_session_context_hint": "外部ログの自動探索は行わない。本セッション内の会話文脈や追加の判断記録があれば、--context-log で渡された抜粋と合わせて参照する。",
        "staging_hint": ".seihon/staging/<tx_id>/",
    }


def run_reverse(
    root_real: Path,
    doc_path: str | os.PathLike[str],
    doc_type: str,
    *,
    out_path: str | os.PathLike[str] | None = None,
    context_logs: list[str | os.PathLike[str]] | None = None,
    base_dir: Path | None = None,
) -> tuple[dict[str, Any], int]:
    """全21種3層判定と4種一次データ証拠束JSONの抽出を実行する（現行仕様書は読取専用）。"""
    cwd = base_dir if base_dir is not None else Path.cwd().resolve()

    if doc_type not in DOC_TYPE_TIERS:
        raise SeihonPathError(
            f"未定義の doc_type である: {doc_type!r}（有効な21種: {', '.join(sorted(DOC_TYPE_TIERS))}）"
        )

    tier_spec = DOC_TYPE_TIERS[doc_type]
    doc_real, doc_rel = _validate_target_doc(doc_path, cwd, root_real)

    raw_context_logs = list(context_logs or [])

    # 純粋意図層（6種）はコード単体での逆生成を拒否し、--context-log 明示時のみ context_guided で許可する
    if not tier_spec["reverse_allowed"] and not raw_context_logs:
        return (
            {
                "status": "rejected_pure_intent",
                "doc_path": doc_rel,
                "doc_type": doc_type,
                "tier": tier_spec["tier"],
                "mode": "code_and_req",
                "methodology": tier_spec["methodology"],
                "facts": [],
                "context_logs": [],
                "error": (
                    f"doc_type={doc_type} は純粋意図層（pure_intent）のためコード単体での逆生成は禁止されている"
                    "（会話・判断ログがある場合は --context-log を明示指定すること。ADR-0002 / ADR-0005 / v2-contracts.md §5）"
                ),
            },
            2,
        )

    # 明示指定の --context-log を検証・読込する（重複する実体パスは1件へ統合）
    loaded_context_logs: list[dict[str, Any]] = []
    seen_log_paths: set[Path] = set()
    for raw_log in raw_context_logs:
        resolved_log, display_path, within_root, log_text, log_sha256 = _read_regular_context_log(
            raw_log, cwd, root_real
        )
        if resolved_log in seen_log_paths:
            continue
        seen_log_paths.add(resolved_log)
        norm_lines = _split_physical_lines(log_text)
        excerpt, actual_end, total_count, truncated = _slice_excerpt(norm_lines, 1, max(1, len(norm_lines)))
        loaded_context_logs.append(
            {
                "path": display_path,
                "within_root": within_root,
                "sha256": log_sha256,
                "line_count": total_count,
                "end_line": actual_end,
                "truncated": truncated,
                "excerpt": excerpt,
            }
        )

    mode = "context_guided" if loaded_context_logs else "code_and_req"

    out_real: Path | None = None
    if out_path is not None:
        out_real = _validate_out_path(out_path, cwd, root_real, doc_real)

    doc_text, _, doc_err = read_utf8_bounded(doc_real)
    if doc_text is None or doc_err is not None:
        raise SeihonPathError(f"対象仕様書を読み込めない（{doc_err}）: {doc_rel}")

    decls, refs = trace_index.extract_doc_ids(doc_text, doc_rel)
    declared_ids = sorted({d["id"] for d in decls})
    referenced_ids = sorted({r["id"] for r in refs})

    active_files, _ = iter_active_files(root_real)
    active_by_rel = {rel: resolved for rel, resolved in active_files}

    candidate, trace_diags = trace_index.build_candidate_index(root_real, strict=False)
    all_defs: dict[str, dict[str, Any]] = candidate.get("definitions", {})
    upper_evidence: list[dict[str, Any]] = []
    for ref_id in referenced_ids:
        defn = all_defs.get(ref_id)
        if not defn or defn.get("path") == doc_rel:
            continue
        def_rel = str(defn["path"])
        if _is_upper_requirement_evidence(ref_id, def_rel, active_by_rel.get(def_rel), def_line=int(defn["line"])):
            upper_evidence.append(
                {
                    "id": ref_id,
                    "path": def_rel,
                    "line": defn["line"],
                }
            )

    all_bindings: list[dict[str, Any]] = candidate.get("bindings", [])
    if declared_ids:
        declared_set = set(declared_ids)
        matched_bindings = [
            b for b in all_bindings if any(i in declared_set for i in b.get("ids", []))
        ]
    else:
        matched_bindings = list(all_bindings)

    bindings_by_path: dict[str, list[dict[str, Any]]] = {}
    for bnd in matched_bindings:
        bindings_by_path.setdefault(bnd["path"], []).append(bnd)

    target_code_rels = sorted(bindings_by_path.keys())
    if not target_code_rels:
        target_code_rels = sorted(
            rel
            for rel, resolved in active_files
            if resolved.suffix.lower() in _FALLBACK_CODE_EXTS
        )

    observed_facts: list[dict[str, Any]] = []
    diagnostics: list[dict[str, Any]] = []
    inconsistent = False

    unparseable_map: dict[str, Any] = candidate.get("unparseable_files", {})
    for code_rel in target_code_rels:
        if code_rel in unparseable_map:
            inconsistent = True
            diagnostics.append(
                {
                    "code": "unparseable_linked_code",
                    "severity": "error",
                    "path": code_rel,
                    "message": f"紐づくコードファイルが解析不能である: {unparseable_map[code_rel].get('reason', '')}",
                }
            )
            continue
        code_path = active_by_rel.get(code_rel)
        if code_path is None:
            continue
        code_text, code_bytes, code_err = read_utf8_bounded(code_path)
        if code_text is None or code_bytes is None or code_err is not None:
            inconsistent = True
            diagnostics.append(
                {
                    "code": "unreadable_linked_code",
                    "severity": "error",
                    "path": code_rel,
                    "message": f"コードファイルを読み込めない: {code_err}",
                }
            )
            continue
        ext = code_path.suffix.lower()
        path_bindings = bindings_by_path.get(code_rel, [])
        if ext == ".py":
            by_sym: dict[str, list[str]] = {}
            file_ids: list[str] = []
            for b in path_bindings:
                if b.get("scope") == "file":
                    file_ids.extend(b.get("ids", []))
                elif b.get("scope") == "symbol":
                    by_sym.setdefault(b.get("symbol", ""), []).extend(b.get("ids", []))
            py_facts, py_err = _extract_python_facts(
                code_bytes,
                code_rel,
                by_sym,
                sorted(set(file_ids)),
                path_bindings,
            )
            if py_err:
                inconsistent = True
                diagnostics.append(
                    {"code": "python_parse_error", "severity": "error", "path": code_rel, "message": py_err}
                )
            observed_facts.extend(py_facts)
        else:
            observed_facts.extend(_extract_code_excerpt_facts(code_text, code_bytes, code_rel, path_bindings))

    # 紐づくコードおよび対象文書に対する trace 側の error 診断を不整合として伝播する
    target_code_set = set(target_code_rels)
    for td in trace_diags:
        if td.get("severity") == "error" and td.get("path") in (target_code_set | {doc_rel}):
            inconsistent = True
            diagnostics.append(td)

    # 文脈ログ由来の事実（from_context_log）
    context_log_facts: list[dict[str, Any]] = []
    context_log_summaries: list[dict[str, Any]] = []
    for cl in loaded_context_logs:
        context_log_summaries.append(
            {
                "path": cl["path"],
                "within_root": cl["within_root"],
                "sha256": cl["sha256"],
                "line_count": cl["line_count"],
                "truncated": cl["truncated"],
            }
        )
        context_log_facts.append(
            {
                "category": "context_log_excerpt",
                "provenance": "from_context_log",
                "source": {
                    "path": cl["path"],
                    "symbol": Path(cl["path"]).name,
                    "start_line": 1,
                    "end_line": cl["end_line"],
                },
                "linked_ids": declared_ids,
                "details": {
                    "within_root": cl["within_root"],
                    "sha256": cl["sha256"],
                    "line_count": cl["line_count"],
                    "truncated": cl["truncated"],
                    "excerpt": cl["excerpt"],
                },
            }
        )

    # 規範項目（normative_from_req）: コードの現行挙動だけで確定せず、上位要求/文脈ログ照合または TBD を強制する
    context_log_refs = [cl["path"] for cl in loaded_context_logs]
    normative_val = _normative_status_value(bool(upper_evidence), bool(context_log_refs))
    normative_facts: list[dict[str, Any]] = []
    for sec in tier_spec["preserved_sections"]:
        normative_facts.append(
            {
                "category": "preserved_intent_section",
                "provenance": "normative_from_req",
                "source": {"path": doc_rel, "symbol": sec, "start_line": 1, "end_line": 1},
                "linked_ids": declared_ids,
                "details": {
                    "section": sec,
                    "policy": "退避前の現行文書から意図枠を継承し、コード実体で上書きしない",
                    "req_evidence": upper_evidence,
                    "context_log_refs": context_log_refs,
                    "value": normative_val,
                    "requires_req_verification": True,
                },
            }
        )
    for slot in tier_spec["normative_slots"]:
        normative_facts.append(
            {
                "category": "normative_requirement",
                "provenance": "normative_from_req",
                "source": {"path": doc_rel, "symbol": slot, "start_line": 1, "end_line": 1},
                "linked_ids": declared_ids,
                "details": {
                    "slot": slot,
                    "req_evidence": upper_evidence,
                    "context_log_refs": context_log_refs,
                    "value": normative_val,
                    "requires_req_verification": True,
                },
            }
        )

    provenance_order = {
        "observed_from_code": 0,
        "from_context_log": 1,
        "normative_from_req": 2,
    }
    all_facts = observed_facts + context_log_facts + normative_facts
    all_facts.sort(
        key=lambda f: (
            provenance_order.get(f["provenance"], 9),
            f["source"]["path"],
            int(f["source"]["start_line"]),
            f["category"],
            f["source"]["symbol"],
        )
    )
    for idx, fact in enumerate(all_facts, start=1):
        fact["fact_id"] = f"FACT-{idx:04d}"

    git_history = _collect_git_history(root_real, doc_rel, target_code_rels)

    payload: dict[str, Any] = {
        "status": "inconsistent" if inconsistent else "ok",
        "doc_path": doc_rel,
        "doc_type": doc_type,
        "tier": tier_spec["tier"],
        "mode": mode,
        "methodology": tier_spec["methodology"],
        "preserved_sections": list(tier_spec["preserved_sections"]),
        "target_sections": list(tier_spec["target_sections"]),
        "declared_ids": declared_ids,
        "referenced_ids": referenced_ids,
        "facts": all_facts,
        "git_history": git_history,
        "context_logs": context_log_summaries,
        "llm_handoff": _build_llm_handoff(doc_rel, doc_type, tier_spec["tier"], mode),
        "diagnostics": diagnostics,
        "out_path": to_posix_relpath(out_real, root_real) if out_real is not None else None,
    }

    if out_real is not None:
        _atomic_create_new_json(out_real, payload, root_real)

    return payload, (1 if inconsistent else 0)
