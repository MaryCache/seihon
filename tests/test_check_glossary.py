from pathlib import Path
import conftest  # noqa: F401
import check_glossary as cg


def test_glossary_detects_avoid_terms_with_line_numbers(tmp_path):
    glossary = tmp_path / "glossary.md"
    glossary.write_text(
        "# ユビキタス言語定義\n\n"
        "## 用語定義\n\n"
        "| 正名 | コンテキスト | 定義 | 非推奨の同義語 | コード対応名 |\n"
        "|---|---|---|---|---|\n"
        "| 会員 | 会員管理 | 契約済みの個人。 | ユーザー、顧客 | `Member` |\n"
        "| 注文 | 受注 | 購入確定単位。 | order / 購入申請 | `Order` |\n",
        encoding="utf-8",
    )
    target = tmp_path / "srs.md"
    target.write_text(
        "# 要件定義書\n\n"
        "## 機能要件\n"
        "会員が商品を登録できる。\n"
        "ユーザーが購入申請を行う。\n"
        "border の幅は 1px とする。\n"
        "order を確定する。\n",
        encoding="utf-8",
    )
    result = cg.check(str(target), str(glossary))
    assert result["status"] == "deviation"
    avoids = [(h["avoid"], h["canonical"], h["line"]) for h in result["hits"]]
    assert ("ユーザー", "会員", 5) in avoids
    assert ("購入申請", "注文", 5) in avoids
    assert ("order", "注文", 7) in avoids
    # ASCII 単語境界により border は order に誤爆しない
    assert all(h["line"] != 6 for h in result["hits"])


def test_glossary_ignores_code_fences_and_passes_clean_doc(tmp_path):
    glossary = tmp_path / "glossary.md"
    glossary.write_text(
        "## 用語定義\n\n"
        "| 正名 | 非推奨の同義語 |\n"
        "|---|---|\n"
        "| 会員 | ユーザー |\n",
        encoding="utf-8",
    )
    target = tmp_path / "design.md"
    target.write_text(
        "# 設計書\n\n"
        "会員の情報を保存する。\n\n"
        "```sql\n"
        "-- ユーザー という語がコードフェンス内にあっても無視する\n"
        "SELECT * FROM members;\n"
        "```\n",
        encoding="utf-8",
    )
    result = cg.check(str(target), str(glossary))
    assert result["status"] == "pass"
    assert result["hits"] == []


def test_glossary_skips_when_target_is_glossary_itself(tmp_path):
    glossary = tmp_path / "glossary.md"
    glossary.write_text(
        "## 用語定義\n\n"
        "| 正名 | 非推奨の同義語 |\n"
        "|---|---|\n"
        "| 会員 | ユーザー |\n",
        encoding="utf-8",
    )
    result = cg.check(str(glossary), str(glossary))
    assert result["status"] == "skipped"


def test_glossary_failopen_when_missing_or_no_avoid_terms(tmp_path):
    target = tmp_path / "srs.md"
    target.write_text("# SRS\n", encoding="utf-8")
    assert cg.check(str(target), str(tmp_path / "missing.md"))["status"] == "skipped"

    empty_glossary = tmp_path / "empty.md"
    empty_glossary.write_text(
        "## 用語定義\n\n| 正名 | 非推奨の同義語 |\n|---|---|\n| 会員 | - |\n",
        encoding="utf-8",
    )
    assert cg.check(str(target), str(empty_glossary))["status"] == "skipped"


def test_glossary_handles_reversed_columns_escaped_pipes_and_multiword_ascii(tmp_path):
    glossary = tmp_path / "glossary.md"
    glossary.write_text(
        "## Glossary\n\n"
        "| Deprecated Terms | Term | Definition |\n"
        "|---|---|---|\n"
        "| end user, client | Member | A\\|B member |\n"
        "| 顧客 | 会員 | 契約済みの A\\|B 個人 |\n",
        encoding="utf-8",
    )
    target = tmp_path / "srs.md"
    target.write_text(
        "# SRS\n\n"
        "backend users are not matched.\n"
        "The end user logs in.\n"
        "顧客が登録する。\n",
        encoding="utf-8",
    )
    result = cg.check(str(target), str(glossary))
    assert result["status"] == "deviation"
    hits = [(h["avoid"], h["canonical"], h["line"]) for h in result["hits"]]
    assert ("end user", "Member", 4) in hits
    assert ("顧客", "会員", 5) in hits
    assert all(h["line"] != 3 for h in result["hits"])


def test_glossary_multi_section_context_isolation_and_inline_masking(tmp_path):
    glossary = tmp_path / "glossary.md"
    glossary.write_text(
        "# ユビキタス言語定義（用語集）\n\n"
        "## この用語集の目的\n"
        "導入文だけで表はない。\n\n"
        "## 受注の用語定義\n\n"
        "| 用語ID | 正名 | コンテキスト | 英語別名 | 非推奨の同義語 | コード対応名 |\n"
        "|---|---|---|---|---|---|\n"
        "| T-01 | 会員 | 会員管理 | Member | ユーザー、顧客 | `Member` |\n"
        "| T-02 | 注文 | 受注 | Order | order | `Order` |\n\n"
        "## 営業の用語定義\n\n"
        "| 正名 | コンテキスト | 非推奨の同義語 |\n"
        "|---|---|---|\n"
        "| 顧客 | 営業 | クライアント |\n",
        encoding="utf-8",
    )
    target = tmp_path / "user-story.md"
    target.write_text(
        "# ユーザーストーリー\n\n"
        "## ユーザーストーリー\n"
        "会員は `Order` を登録できる（[US-01](./user-story.md)）。\n"
        "顧客は別コンテキストの正名なのでコンテキスト未指定時は一律禁止にならない。\n"
        "クライアントが操作する。\n",
        encoding="utf-8",
    )
    result = cg.check(str(target), str(glossary))
    assert result["status"] == "deviation"
    # 2節めの「クライアント -> 顧客」が検出され、見出し・インラインコード・URL・他コンテキスト正名は誤爆しない
    assert result["hits"] == [{"avoid": "クライアント", "canonical": "顧客", "line": 6}]

    # --context 指定時はそのコンテキストの規則（会員管理の「顧客 -> 会員」）だけ適用される
    ctx_result = cg.check(str(target), str(glossary), context="会員管理")
    assert ctx_result["status"] == "deviation"
    assert ctx_result["hits"] == [{"avoid": "顧客", "canonical": "会員", "line": 5}]


