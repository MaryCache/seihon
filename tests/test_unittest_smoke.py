"""標準ライブラリ unittest 単独環境でも主要契約を検証できるスモークテスト。"""

import json
import tempfile
import unittest
from pathlib import Path

import conftest  # noqa: F401
import check_doc as cd
import check_glossary as cg
import check_headings as ch
import check_traceability as ct
import check_vocabulary as cv

FIX = Path(__file__).parent / "fixtures"


class SeihonCliContractTest(unittest.TestCase):
    def test_data_design_good_passes_all_checks(self) -> None:
        target = str(FIX / "data-design-good.md")
        self.assertEqual(ch.check(target, "data-design")["status"], "pass")
        self.assertEqual(cv.check(target, "data-design")["status"], "pass")
        self.assertEqual(ct.check(target, "data-design")["status"], "pass")

    def test_missing_headings_and_vocab_deviation_detected(self) -> None:
        missing_res = ch.check(str(FIX / "data-design-missing-headings.md"), "data-design")
        self.assertEqual(missing_res["status"], "deviation")
        self.assertIn("トレーサビリティ", missing_res["missing"])

        vocab_res = cv.check(str(FIX / "data-design-vocab-violation.md"), "data-design")
        self.assertEqual(vocab_res["status"], "deviation")
        self.assertTrue(len(vocab_res["hits"]) > 0)

    def test_glossary_and_unified_check_doc(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            glossary = root / "glossary.md"
            glossary.write_text(
                "# ユビキタス言語定義\n\n"
                "## 用語定義\n\n"
                "| 正名 | コンテキスト | 定義 | 非推奨の同義語 | コード対応名 |\n"
                "|---|---|---|---|---|\n"
                "| 会員 | 会員管理 | 契約済みの個人。 | 顧客 | `Member` |\n",
                encoding="utf-8",
            )
            doc = root / "srs.md"
            doc.write_text(
                "# 要件定義書\n\n"
                "## 機能要件\n顧客を登録する。\n\n"
                "## 非機能要件\n応答は1秒以内。\n\n"
                "## 業務フロー\n登録して完了。\n\n"
                "## 制約・前提\n前提なし。\n\n"
                "## トレーサビリティ\n"
                "| 要件ID | 業務課題ID |\n|---|---|\n| FR-01 | BG-01 |\n",
                encoding="utf-8",
            )
            res = cg.check(str(doc), str(glossary))
            self.assertEqual(res["status"], "deviation")
            self.assertEqual(res["hits"][0]["avoid"], "顧客")

            summary = cd.run_all(str(doc), "srs", glossary_path=str(glossary))
            self.assertEqual(summary["status"], "deviation")
            self.assertEqual(summary["checks"]["headings"]["status"], "pass")
            self.assertEqual(summary["checks"]["glossary"]["status"], "deviation")
            # JSON 出力が直列化可能であることを確認する
            self.assertIn("status", json.loads(json.dumps(summary, ensure_ascii=False)))


if __name__ == "__main__":
    unittest.main()
