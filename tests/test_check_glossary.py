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


def test_glossary_context_exact_token_match_and_check_doc_forwarding(tmp_path):
    """--context 公開 が 非公開 コンテキストに部分一致誤爆せず、check_doc/seihon_cli からも転送される。"""
    import check_doc
    import seihon_cli

    glossary = tmp_path / "glossary.md"
    glossary.write_text(
        "# 用語集\n\n"
        "## 用語定義\n\n"
        "| 正名 | コンテキスト | 非推奨の同義語 |\n"
        "|---|---|---|\n"
        "| 公開記事 | 公開 / 外部 | 投稿 |\n"
        "| 内部メモ | 非公開 | 備忘録 |\n",
        encoding="utf-8",
    )
    target = tmp_path / "srs.md"
    target.write_text(
        "# 要件定義書\n\n"
        "## 機能要件\n\n"
        "備忘録を残す。\n\n"
        "## 非機能要件\n\n"
        "性能基準。\n\n"
        "## 制約条件\n\n"
        "特になし。\n\n"
        "## トレーサビリティ\n\n"
        "| 要件ID | 出典 |\n"
        "|---|---|\n"
        "| REQ-01 | 業務要件 |\n",
        encoding="utf-8",
    )
    # 「公開」指定では「非公開」行の「備忘録」が適用されない
    res_pub = cg.check(str(target), str(glossary), context="公開")
    assert res_pub["status"] == "pass"
    assert res_pub["hits"] == []

    # 「非公開」指定では「備忘録」が検出される
    res_priv = cg.check(str(target), str(glossary), context="非公開")
    assert res_priv["status"] == "deviation"
    assert res_priv["hits"] == [{"avoid": "備忘録", "canonical": "内部メモ", "line": 5}]

    # check_doc.py と seihon_cli.py の --context 転送を確認
    assert check_doc.main([str(target), "srs", "--glossary", str(glossary), "--context", "公開"]) == 0
    assert check_doc.main([str(target), "srs", "--glossary", str(glossary), "--context", "非公開"]) == 1
    assert seihon_cli.main(["check", str(target), "srs", "--glossary", str(glossary), "--context", "公開"]) == 0
    assert seihon_cli.main(["check", str(target), "srs", "--glossary", str(glossary), "--context", "非公開"]) == 1


def test_skill_md_within_8000_byte_budget():
    """配布用 SKILL.md が Codex 等でも安全に読まれる 8,000 bytes 上限内に収まる。"""
    skill_md = Path(__file__).resolve().parents[1] / "skills" / "seihon" / "SKILL.md"
    assert skill_md.stat().st_size <= 8000


def test_glossary_symmetric_context_cases_1_to_8(tmp_path):
    """対称な正名/非推奨ペアでの基本ケース1〜4・境界ケース5〜8を検証する。"""
    import check_doc
    import seihon_cli

    glossary = tmp_path / "glossary.md"
    glossary.write_text(
        "# 用語集\n\n"
        "## 用語定義\n\n"
        "| 正名 | 非推奨の同義語 | コンテキスト |\n"
        "|---|---|---|\n"
        "| 横浜 | 神奈川 | 個人用カード |\n"
        "| 神奈川 | 横浜 | 公開面 |\n",
        encoding="utf-8",
    )

    # ケース1: 公開面 × 神奈川 -> pass
    doc1 = tmp_path / "case1.md"
    doc1.write_text("# テスト文書\n\n神奈川の天気は晴れです\n", encoding="utf-8")
    res1 = cg.check(str(doc1), str(glossary), context="公開面")
    assert res1["status"] == "pass"
    assert res1["hits"] == []
    assert cg.main(["check_glossary.py", str(doc1), "--glossary", str(glossary), "--context", "公開面"]) == 0

    # ケース2: 公開面 × 横浜 -> deviation（行番号付き）
    doc2 = tmp_path / "case2.md"
    doc2.write_text("# テスト文書\n\n横浜の天気は晴れです\n", encoding="utf-8")
    res2 = cg.check(str(doc2), str(glossary), context="公開面")
    assert res2["status"] == "deviation"
    assert res2["hits"] == [{"avoid": "横浜", "canonical": "神奈川", "line": 3}]
    assert cg.main(["check_glossary.py", str(doc2), "--glossary", str(glossary), "--context", "公開面"]) == 1

    # ケース3: 個人用カード × 横浜 -> pass
    res3 = cg.check(str(doc2), str(glossary), context="個人用カード")
    assert res3["status"] == "pass"
    assert res3["hits"] == []
    assert cg.main(["check_glossary.py", str(doc2), "--glossary", str(glossary), "--context", "個人用カード"]) == 0

    # ケース4: 個人用カード × 神奈川 -> deviation（行番号付き）
    res4 = cg.check(str(doc1), str(glossary), context="個人用カード")
    assert res4["status"] == "deviation"
    assert res4["hits"] == [{"avoid": "神奈川", "canonical": "横浜", "line": 3}]
    assert cg.main(["check_glossary.py", str(doc1), "--glossary", str(glossary), "--context", "個人用カード"]) == 1

    # ケース5: 非公開面行を追加しても、公開面指定では非公開面側の非推奨語を拾わない
    glossary_c5 = tmp_path / "glossary_case5.md"
    glossary_c5.write_text(
        "# 用語集\n\n"
        "## 用語定義\n\n"
        "| 正名 | 非推奨の同義語 | コンテキスト |\n"
        "|---|---|---|\n"
        "| 横浜 | 神奈川 | 個人用カード |\n"
        "| 神奈川 | 横浜 | 公開面 |\n"
        "| 公開メモ | 内部メモ | 非公開面 |\n",
        encoding="utf-8",
    )
    doc5 = tmp_path / "case5.md"
    doc5.write_text("# テスト文書\n\n内部メモの天気は晴れです\n", encoding="utf-8")
    res5 = cg.check(str(doc5), str(glossary_c5), context="公開面")
    assert res5["status"] == "pass"
    assert res5["hits"] == []
    assert cg.main(["check_glossary.py", str(doc5), "--glossary", str(glossary_c5), "--context", "公開面"]) == 0

    # ケース6: 未定義コンテキスト（公開面ん） -> fail-open で status="skipped"、exit 0
    res6 = cg.check(str(doc1), str(glossary), context="公開面ん")
    assert res6["status"] == "skipped"
    assert res6["hits"] == []
    assert cg.main(["check_glossary.py", str(doc1), "--glossary", str(glossary), "--context", "公開面ん"]) == 0

    # ケース7: --context 未指定（全行対象・別行で正名定義された語は一律禁止から外れるため skipped）
    doc7 = tmp_path / "case7.md"
    doc7.write_text("# テスト文書\n\n横浜と神奈川の両方を含む行です\n", encoding="utf-8")
    res7 = cg.check(str(doc7), str(glossary), context=None)
    assert res7["status"] == "skipped"
    assert res7["hits"] == []
    assert cg.main(["check_glossary.py", str(doc7), "--glossary", str(glossary)]) == 0

    # ケース8: 例外文脈でも機械判定は deviation として報告（例外判定は人間／ルーブリック側）
    doc8 = tmp_path / "case8.md"
    doc8.write_text("# テスト文書\n\n神奈川（横浜地点の予報）\n", encoding="utf-8")
    res8 = cg.check(str(doc8), str(glossary), context="公開面")
    assert res8["status"] == "deviation"
    assert res8["hits"] == [{"avoid": "横浜", "canonical": "神奈川", "line": 3}]
    assert cg.main(["check_glossary.py", str(doc8), "--glossary", str(glossary), "--context", "公開面"]) == 1

    # check_doc.py / seihon_cli.py check の両経路でケース2とケース3の合否が反転する
    srs_yokohama = tmp_path / "srs.md"
    srs_yokohama.write_text(
        "# 要件定義書\n\n"
        "## 機能要件\n\n"
        "横浜の天気は晴れです\n\n"
        "## 非機能要件\n\n"
        "性能基準。\n\n"
        "## 制約条件\n\n"
        "特になし。\n\n"
        "## トレーサビリティ\n\n"
        "| 要件ID | 出典 |\n"
        "|---|---|\n"
        "| REQ-01 | 業務要件 |\n",
        encoding="utf-8",
    )
    assert check_doc.main([str(srs_yokohama), "srs", "--glossary", str(glossary), "--context", "公開面"]) == 1
    assert check_doc.main([str(srs_yokohama), "srs", "--glossary", str(glossary), "--context", "個人用カード"]) == 0
    assert seihon_cli.main(["check", str(srs_yokohama), "srs", "--glossary", str(glossary), "--context", "公開面"]) == 1
    assert seihon_cli.main(["check", str(srs_yokohama), "srs", "--glossary", str(glossary), "--context", "個人用カード"]) == 0



