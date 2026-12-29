"""seihon v2 Phase 3（REQ-V2-01 / ADR-0004 / v2-contracts.md §8）の自動テスト。

検証対象:
1. 固定コーパス（正例・負例）による適合率（Precision >= 95%）および再現率（Recall >= 90%）の自動計測
2. 4カテゴリ（口語縮約・主観一人称・曖昧契約語・敬体常体混在）の境界動作
3. 非検査対象の行番号保持マスク（コードフェンス・HTMLコメント・引用行・インラインコード・URL・限定UIカギ括弧）
4. 非UIカギ括弧（例: 「なるべく短く」）を誤除外しない契約（v2-contracts.md §8）
5. 日本の仕様書で標準的な常体統一（〜とする／〜である）の正当許容（ADR-0004）
6. 既存 vocab/ 辞書との同一行・同一スパン重複フラグ（単独実行）および重複抑止（check --tone）
7. CLI 終了コード（0/1/2）・fail-open・CRLF/BOM/非UTF-8・越境拒否
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "skills" / "seihon" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import check_tone
import seihon_cli

CLI_PATH = SCRIPTS_DIR / "seihon_cli.py"
TONE_PATH = SCRIPTS_DIR / "check_tone.py"
RUBRIC_PATH = Path(__file__).resolve().parent.parent / "skills" / "seihon" / "rubric" / "client-submission.md"


# =========================================================================
# 1. 固定正例・負例コーパス（Precision >= 95%, Recall >= 90% 計測用）
# =========================================================================

# 正例: (id, expected_category, markdown_text)
POSITIVE_CORPUS: list[tuple[str, str, str]] = [
    # --- 口語縮約 (colloquial_contraction) ---
    ("P-COL-01", "colloquial_contraction", "タイムアウトすると接続が切れちゃう。"),
    ("P-COL-02", "colloquial_contraction", "不正な値を入れるとエラーが出ちゃった。"),
    ("P-COL-03", "colloquial_contraction", "上限を超えると処理が止まっちゃいます。"),
    ("P-COL-04", "colloquial_contraction", "トークンが期限切れだとログインに失敗しちゃう。"),
    ("P-COL-05", "colloquial_contraction", "現在はキャッシュに入ってる値を返す。"),
    ("P-COL-06", "colloquial_contraction", "すでに処理が完了してる場合は再実行しない。"),
    ("P-COL-07", "colloquial_contraction", "ログファイルに結果が書き込まれてない場合はエラーとする。"),
    ("P-COL-08", "colloquial_contraction", "複数のワーカーが同時に動いてる状態で検証する。"),
    ("P-COL-09", "colloquial_contraction", "バックグラウンドでジョブが走ってます。"),
    ("P-COL-10", "colloquial_contraction", "初回起動時に設定ファイルを生成しとく。"),
    ("P-COL-11", "colloquial_contraction", "事前にバックアップを取っといてから移行する。"),
    ("P-COL-12", "colloquial_contraction", "再送前にトークンを更新しなきゃいけない。"),
    ("P-COL-13", "colloquial_contraction", "この項目は必須じゃないため省略できる。"),
    ("P-COL-14", "colloquial_contraction", "権限がない場合は実行できないけど、閲覧のみ許可する。"),
    ("P-COL-15", "colloquial_contraction", "管理画面っぽいレイアウトで一覧を表示する。"),
    ("P-COL-16", "colloquial_contraction", "監査ログみたいな形式で出力する。"),
    ("P-COL-17", "colloquial_contraction", "要するに再認証が必要ってことである。"),
    ("P-COL-18", "colloquial_contraction", "管理者画面から履歴を見れる仕様とする。"),
    ("P-COL-19", "colloquial_contraction", "負荷がすごく高くなる可能性がある。"),
    ("P-COL-20", "colloquial_contraction", "空文字を入力するのはダメとする。"),
    ("P-COL-21", "colloquial_contraction", "CSVとかJSON形式でエクスポートする。"),
    ("P-COL-22", "colloquial_contraction", "この処理は同期実行でよいかな。"),
    ("P-COL-23", "colloquial_contraction", "通信断のときはリトライするんだよね。"),
    ("P-COL-24", "colloquial_contraction", "すでに設定は反映できてる。"),
    # --- 主観一人称 (subjective_first_person) ---
    ("P-SUB-01", "subjective_first_person", "私は本方式が保守性に優れると判断する。"),
    ("P-SUB-02", "subjective_first_person", "わたしの環境では問題なく動作した。"),
    ("P-SUB-03", "subjective_first_person", "僕はこのテーブル分割でよいと考える。"),
    ("P-SUB-04", "subjective_first_person", "私見では現行の認証基盤を流用すべきである。"),
    ("P-SUB-05", "subjective_first_person", "同時接続数は100件程度で足りると思う。"),
    ("P-SUB-06", "subjective_first_person", "レスポンス劣化は発生しないと思います。"),
    ("P-SUB-07", "subjective_first_person", "障害時は自動的に復旧するはずだ。"),
    ("P-SUB-08", "subjective_first_person", "移行時間は30分以内に収まるでしょう。"),
    ("P-SUB-09", "subjective_first_person", "個人的にはPostgreSQLの採用を推奨する。"),
    ("P-SUB-10", "subjective_first_person", "たぶん夜間バッチの枠内に完了する。"),
    ("P-SUB-11", "subjective_first_person", "おそらくキャッシュヒット率は高い。"),
    ("P-SUB-12", "subjective_first_person", "体感では遅延は気にならない水準である。"),
    # --- 曖昧契約語 (vague_contract_term) ---
    ("P-VAG-01", "vague_contract_term", "初期版ではとりあえずメモリ上に保持する。"),
    ("P-VAG-02", "vague_contract_term", "詳細ルールはあとで決める。"),
    ("P-VAG-03", "vague_contract_term", "応答時間は「なるべく短く」する。"),
    ("P-VAG-04", "vague_contract_term", "エラー発生時はできるだけ早期に通知する。"),
    ("P-VAG-05", "vague_contract_term", "データ整合性は極力維持する。"),
    ("P-VAG-06", "vague_contract_term", "例外時はシステムがいい感じにリトライする。"),
    ("P-VAG-07", "vague_contract_term", "運用担当者がよしなにデータ補正を行う。"),
    ("P-VAG-08", "vague_contract_term", "閾値は適当に設定して運用を開始する。"),
    ("P-VAG-09", "vague_contract_term", "障害発生時は適宜エスカレーションを実施する。"),
    ("P-VAG-10", "vague_contract_term", "異常入力を受けた場合は適切に処理する。"),
    ("P-VAG-11", "vague_contract_term", "画面一覧が正しく表示されること。"),
    ("P-VAG-12", "vague_contract_term", "検索画面はユーザーが使いやすく構成する。"),
    ("P-VAG-13", "vague_contract_term", "バッチ処理は迅速に完了すること。"),
    ("P-VAG-14", "vague_contract_term", "項目数はだいたい20件前後を想定する。"),
    ("P-VAG-15", "vague_contract_term", "負荷急増時も柔軟にスケールする。"),
    ("P-VAG-16", "vague_contract_term", "処理がうまく進まない場合は再試行する。"),
    # --- 敬体常体混在 (register_mixing) ---
    (
        "P-REG-01",
        "register_mixing",
        "## 概要\n\n"
        "本システムは受注データを管理する。\n"
        "認証にはOAuth 2.0を使用する。\n"
        "セッション有効期限は30分とする。\n"
        "期限切れ時は再ログインを要求します。\n",
    ),
    (
        "P-REG-02",
        "register_mixing",
        "## 処理仕様\n\n"
        "入力値を検証します。\n"
        "不備がある場合は400エラーを返却します。\n"
        "正常時はデータベースへ登録します。\n"
        "登録後に監査ログを出力する。\n",
    ),
    (
        "P-REG-03",
        "register_mixing",
        "## 第1節\n\n"
        "本機能はCSV出力を提供する。\n"
        "文字コードはUTF-8とする。\n\n"
        "## 第2節\n\n"
        "出力上限は10,000件とします。\n",
    ),
    (
        "P-REG-04",
        "register_mixing",
        "## 方針\n\n"
        "利用者の権限を検証します。\n"
        "権限不足時は403を返す。\n",
    ),
]

# 負例: (id, markdown_text) — すべて 0 件（pass）であること
NEGATIVE_CORPUS: list[tuple[str, str]] = [
    # --- 日本語語幹の誤検知トラップ（ADR-0004） ---
    ("N-WORD-01", "古いキャッシュエントリを捨てる。"),
    ("N-WORD-02", "競合条件で先にロックを獲得した処理が勝てる設計とする。"),
    ("N-WORD-03", "請求金額の内訳を明細テーブルへ記録する。"),
    ("N-WORD-04", "権限と役割の使い分けをアクセス制御表で定義する。"),
    ("N-WORD-05", "新規プロジェクトを立ち上げて基準を立てる。"),
    ("N-WORD-06", "入力値に対してバリデーション規則を当てる。"),
    ("N-WORD-07", "私立機関および私鉄事業者向けプランは対象外である。"),
    ("N-WORD-08", "利用者は自分のプロフィール画像を更新できる。"),
    ("N-WORD-09", "不適切な入力値を受けた場合はHTTP 400を返却する。"),
    ("N-WORD-10", "値がNULLでないことを検証する。"),
    ("N-WORD-11", "画面更新を一旦停止してからデータ移行を実施する。"),
    ("N-WORD-12", "後から追加されたレコードも同一の順序規則に従う。"),
    ("N-WORD-13", "外部システムから元から保持している識別子を取り込む。"),
    ("N-WORD-14", "システムは認証トークンを発行し、有効期限を30分とする。"),
    ("N-WORD-15", "異常終了時の扱い。"),
    ("N-WORD-16", "画面構成の違い。"),
    ("N-WORD-17", "検証を済ます。"),
    ("N-WORD-18", "利用者が納得できる証跡として監査ログを90日間保存する。"),
    # --- 常体統一仕様書・敬体統一仕様書（ADR-0004: 常体統一は正当） ---
    (
        "N-REG-01",
        "## 要件\n\n"
        "本システムは在庫数を管理する。\n"
        "発注点を超過した場合は管理者へメール通知を行う。\n"
        "応答時間は95パーセンタイルで200ms以内とする。\n"
        "対象外の業務フローは別紙に委ねる。\n"
        "未確定事項はTBD（要確認: 保留期間の日数）である。\n",
    ),
    (
        "N-REG-02",
        "## 概要\n\n"
        "本機能は請求書PDFを生成します。\n"
        "生成したファイルは暗号化ストレージへ保存します。\n"
        "保存期間は7年間とします。\n"
        "期限満了後に自動削除を実施します。\n",
    ),
    (
        "N-REG-03",
        "## 箇条書き体言止め混在\n\n"
        "本APIは以下の項目を返却します。\n"
        "- ユーザーID。\n"
        "- 作成日時。\n"
        "- 更新日時。\n",
    ),
    # --- マスク対象（コードフェンス・HTMLコメント・引用・インラインコード・URL） ---
    (
        "N-MASK-01",
        "## コード例\n\n"
        "```python\n"
        "# とりあえず動いてるから私見でよしなに処理しちゃう\n"
        'msg = "なるべく早く見れるようにするけど"\n'
        "```\n",
    ),
    (
        "N-MASK-02",
        "## チルダフェンス\n\n"
        "~~~text\n"
        "たぶん大丈夫だと思うけど、適当にやっといて\n"
        "~~~\n",
    ),
    (
        "N-MASK-03",
        "## コメント\n\n"
        "<!-- HTMLコメント例: とりあえず仮で入れてる。あとで決める -->\n"
        "認証トークンの有効期限は3,600秒とする。\n",
    ),
    (
        "N-MASK-04",
        "## 顧客ヒアリング引用\n\n"
        "> 私はとりあえずなるべく早く動いてる画面を見れるようにしてほしいと思う。\n\n"
        "上記ヒアリングを受け、初回リリース目標は2027年3月31日とする。\n",
    ),
    (
        "N-MASK-05",
        "設定キー `kedo_mode` および識別子 `とりあえず` は互換維持のため保持する。\n",
    ),
    (
        "N-MASK-06",
        "仕様の詳細は [参照資料](https://example.com/とりあえず/なるべく) および https://example.com/よしなに を参照する。\n",
    ),
    # --- 限定UIカギ括弧マスク（UIラベル明示語・表のUI文言列） ---
    ("N-UI-01", "保存ボタンに「保存しちゃう」を表示する。"),
    ("N-UI-02", "エラー表示として「入力が足りてないよ。ちょっと確認してね」を出力する。"),
    ("N-UI-03", "確認ダイアログで「本当に消しちゃいますか？」と提示する。"),
    ("N-UI-04", "通知として「処理が終わってるよ」を送信する。"),
    ("N-UI-05", "画面表示は「とりあえず保存しました」とする。"),
    ("N-UI-06", "リンク「詳しく見れるページへ」をフッターに配置する。"),
    ("N-UI-07", "ラベル「だいたいの予算」を入力欄の左に表示する。"),
    ("N-UI-08", "メッセージ:\n「うまく読み込めなかったけど再試行してね」\n"),
    (
        "N-UI-09",
        "| コード | メッセージ | 対処 |\n"
        "|---|---|---|\n"
        "| E001 | 「入力が足りてないよ」 | 再入力を促す |\n"
        "| E002 | 「とりあえず再読み込みしてね」 | ページを再取得する |\n",
    ),
    (
        "N-UI-10",
        "| 項目 | 表示文言 | 仕様 |\n"
        "|---|---|---|\n"
        "| 確認 | 「消しちゃってもいい？」 | 削除前に1回確認する |\n",
    ),
]


def test_fixed_corpus_precision_and_recall() -> None:
    """固定コーパス（正例56件・負例37件）で Precision >= 95% かつ Recall >= 90% を自動検証する（v2-contracts.md §8）。"""
    tone_dict = check_tone.load_tone_dict()

    tp = 0
    fn_cases: list[str] = []
    for case_id, expected_cat, text in POSITIVE_CORPUS:
        res = check_tone.analyze_text(text, tone_dict=tone_dict)
        hit_cats = {h["category"] for h in res["hits"]}
        if expected_cat in hit_cats:
            tp += 1
        else:
            fn_cases.append(f"{case_id} (expected={expected_cat}, got={sorted(hit_cats)})")

    fp = 0
    fp_cases: list[str] = []
    for case_id, text in NEGATIVE_CORPUS:
        res = check_tone.analyze_text(text, tone_dict=tone_dict)
        if res["hits"]:
            fp += 1
            fp_cases.append(f"{case_id} (hits={[(h['category'], h['match']) for h in res['hits']]})")

    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / len(POSITIVE_CORPUS)

    assert precision >= 0.95, f"Precision {precision:.3f} < 0.95; FP={fp_cases}"
    assert recall >= 0.90, f"Recall {recall:.3f} < 0.90; FN={fn_cases}"
    assert not fp_cases, f"Unexpected false positives on negative corpus: {fp_cases}"
    assert not fn_cases, f"Unexpected false negatives on positive corpus: {fn_cases}"


def test_non_ui_quotes_are_not_masked() -> None:
    """非UI文脈のカギ括弧（契約条件「なるべく短く」や括弧内キーワード自己トリガ）を誤除外しないこと（v2-contracts.md §8）。"""
    tone_dict = check_tone.load_tone_dict()

    # 契約条件のカギ括弧は検出される
    r1 = check_tone.analyze_text("応答時間は「なるべく短く」維持する。\n", tone_dict=tone_dict)
    assert r1["status"] == "deviation"
    assert any(h["category"] == "vague_contract_term" and h["match"] == "なるべく" for h in r1["hits"])

    # カギ括弧の内部だけに UI 語（ボタン・通知等）があっても自己マスクしない
    r2 = check_tone.analyze_text("「ボタン押下後はなるべく早く応答する」と合意する。\n", tone_dict=tone_dict)
    assert r2["status"] == "deviation"
    assert any(h["match"] == "なるべく" for h in r2["hits"])

    # 表の非UI列（備考）のカギ括弧は、同一行に UI文言列があってもマスクされない
    table_md = (
        "| 画面項目 | 表示文言 | 備考 |\n"
        "|---|---|---|\n"
        "| 保存ボタン | 「保存しちゃう」 | 「なるべく早く」反映する |\n"
    )
    r3 = check_tone.analyze_text(table_md, tone_dict=tone_dict)
    assert r3["status"] == "deviation"
    matches = [h["match"] for h in r3["hits"]]
    assert "なるべく" in matches
    assert not any("ちゃう" in m for m in matches)


def test_vocab_overlap_flag_and_cli_suppression(tmp_path: Path) -> None:
    """単独 check_tone.py は overlap_with_vocab: true を付与し、seihon_cli.py check --tone は vocab 側を優先して重複抑止する。"""
    proj = tmp_path / "proj"
    (proj / ".seihon").mkdir(parents=True)
    doc = proj / "ac.md"
    doc.write_text(
        "# 受入基準\n\n"
        "## 受入シナリオ\n\n"
        "異常入力を受けた場合は適切に処理する。\n"
        "レスポンスはなるべく短く維持する。\n\n"
        "## トレーサビリティ\n\n"
        "| シナリオ | 上位要求 ID |\n"
        "|---|---|\n"
        "| AC-01 | REQ-01 |\n",
        encoding="utf-8",
    )

    # 1. 単独実行: 「適切に処理」は acceptance-criteria の vocab と重複するため overlap_with_vocab=True
    standalone = check_tone.check(doc, "acceptance-criteria")
    assert standalone["status"] == "deviation"
    by_match = {h["match"]: h for h in standalone["hits"]}
    assert "適切に処理" in by_match
    assert by_match["適切に処理"]["overlap_with_vocab"] is True
    assert "なるべく" in by_match
    assert by_match["なるべく"]["overlap_with_vocab"] is False

    # 2. 統合 CLI `check --tone --json`: vocab 重複分を抑止し、「なるべく」のみ tone 側へ残す
    proc = subprocess.run(
        [sys.executable, str(CLI_PATH), "check", str(doc), "acceptance-criteria", "--root", str(proj), "--tone", "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 1, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["status"] == "deviation"
    assert payload["checks"]["vocabulary"]["status"] == "deviation"
    assert any(h["term"] == "適切に処理" for h in payload["checks"]["vocabulary"]["hits"])
    tone_part = payload["checks"]["tone"]
    assert tone_part["suppressed_vocab_overlaps"] == 1
    assert [h["match"] for h in tone_part["hits"]] == ["なるべく"]


def test_vocab_only_overlap_suppresses_tone_deviation_without_losing_overall_deviation(tmp_path: Path) -> None:
    """tone ヒットがすべて vocab 重複のとき、check --tone は tone 側の重複を 0 件に抑止しつつ全体の deviation を維持する。"""
    proj = tmp_path / "proj"
    (proj / ".seihon").mkdir(parents=True)
    doc = proj / "ac_only_vocab.md"
    doc.write_text(
        "# 受入基準\n\n"
        "## 受入シナリオ\n\n"
        "異常入力を受けた場合は適切に処理する。\n\n"
        "## トレーサビリティ\n\n"
        "| シナリオ | 上位要求 ID |\n"
        "|---|---|\n"
        "| AC-01 | REQ-01 |\n",
        encoding="utf-8",
    )
    proc = subprocess.run(
        [sys.executable, str(CLI_PATH), "check", str(doc), "acceptance-criteria", "--root", str(proj), "--tone", "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 1
    payload = json.loads(proc.stdout)
    assert payload["status"] == "deviation"
    assert payload["checks"]["vocabulary"]["status"] == "deviation"
    assert payload["checks"]["tone"]["status"] == "pass"
    assert payload["checks"]["tone"]["hits"] == []
    assert payload["checks"]["tone"]["suppressed_vocab_overlaps"] == 1


def test_line_numbers_preserved_across_multiline_masks_crlf_and_bom(tmp_path: Path) -> None:
    """BOM・CRLF・複数行コードフェンス・複数行HTMLコメントを経ても正確な1始まりの行番号と列スパンを返す。"""
    doc = tmp_path / "lines.md"
    raw = (
        "\ufeff# 仕様\r\n"
        "```python\r\n"
        "とりあえず\r\n"
        "```\r\n"
        "<!--\r\n"
        "よしなに\r\n"
        "-->\r\n"
        "> 動いてる\r\n"
        "応答時間はなるべく短くする。\r\n"
    )
    doc.write_bytes(raw.encode("utf-8"))
    res = check_tone.check(doc)
    assert res["status"] == "deviation"
    assert len(res["hits"]) == 1
    hit = res["hits"][0]
    assert hit["line"] == 9
    assert hit["match"] == "なるべく"
    assert hit["span"] == [5, 9]


def test_fail_open_and_cli_exit_codes(tmp_path: Path) -> None:
    """単独 check_tone.py の fail-open（欠損・非UTF-8・壊れた辞書）と seihon_cli.py の終了コード 0/1/2 を検証する。"""
    # 存在しないファイル -> 単独実行は fail-open (skipped, exit 0)
    missing = tmp_path / "no_such.md"
    p_missing = subprocess.run(
        [sys.executable, str(TONE_PATH), str(missing), "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p_missing.returncode == 0
    assert json.loads(p_missing.stdout)["status"] == "skipped"

    # 非UTF-8ファイル -> 単独実行は fail-open (skipped, exit 0)
    bad_utf8 = tmp_path / "bad.md"
    bad_utf8.write_bytes(b"\xff\xfe\x80\x81")
    res_bad = check_tone.check(bad_utf8)
    assert res_bad["status"] == "skipped"

    # 壊れた辞書 -> fail-open (skipped)
    bad_dict = tmp_path / "bad_dict.json"
    bad_dict.write_text("{broken", encoding="utf-8")
    good_doc = tmp_path / "good.md"
    good_doc.write_text("応答時間は200ms以内とする。\n", encoding="utf-8")
    res_dict = check_tone.check(good_doc, dict_path=bad_dict)
    assert res_dict["status"] == "skipped"

    # 統合 CLI: clean doc -> exit 0 / root escape -> exit 2
    proj = tmp_path / "proj"
    (proj / ".seihon").mkdir(parents=True)
    clean_adr = proj / "adr.md"
    clean_adr.write_text(
        "# ADR-0001: テスト\n\n"
        "## Status\n\n承認済み。\n\n"
        "## Context\n\n性能要件は95パーセンタイルで200ms以内とする。\n\n"
        "## Decision\n\n標準ライブラリのみを採用する。\n\n"
        "## 却下案\n\n外部ライブラリは依存増加を招くため却下した。\n\n"
        "## Consequences\n\n配布物の構成を最小限に保てる。\n",
        encoding="utf-8",
    )
    p_ok = subprocess.run(
        [sys.executable, str(CLI_PATH), "check", str(clean_adr), "adr", "--root", str(proj), "--tone", "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p_ok.returncode == 0, p_ok.stdout
    assert json.loads(p_ok.stdout)["status"] == "pass"

    outside = tmp_path / "outside.md"
    outside.write_text("# 外\n", encoding="utf-8")
    p_esc = subprocess.run(
        [sys.executable, str(CLI_PATH), "check", str(outside), "adr", "--root", str(proj), "--tone", "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p_esc.returncode == 2
    assert json.loads(p_esc.stdout)["status"] == "error"


def test_seihon_cli_check_without_tone_omits_tone_key(tmp_path: Path) -> None:
    """--tone 未指定時は checks に tone キーを含めず v1 互換出力を維持する（v2-contracts.md §6）。"""
    proj = tmp_path / "proj"
    (proj / ".seihon").mkdir(parents=True)
    doc = proj / "adr.md"
    doc.write_text(
        "# ADR-0001: テスト\n\n## Status\n\n承認済み\n\n## Context\n\nとりあえず試す。\n\n"
        "## Decision\n\n決定する。\n\n## 却下案\n\nなし。\n\n## Consequences\n\n結果。\n",
        encoding="utf-8",
    )
    p = subprocess.run(
        [sys.executable, str(CLI_PATH), "check", str(doc), "adr", "--root", str(proj), "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p.returncode == 0
    payload = json.loads(p.stdout)
    assert "tone" not in payload["checks"]


def test_client_submission_rubric_exists_and_enforces_tbd_rule() -> None:
    """rubric/client-submission.md が実在し、捏造禁止と TBD（要確認: <確認項目>）化および fail-open/根拠抜粋必須を備える。"""
    assert RUBRIC_PATH.is_file(), f"Missing rubric: {RUBRIC_PATH}"
    text = RUBRIC_PATH.read_text(encoding="utf-8")
    assert "TBD（要確認:" in text
    assert "fail-open" in text
    assert "根拠抜粋" in text
    assert "check_tone.py" in text
    # ルーブリック自身も check_tone.py で誤検知 0 件（pass）であること
    dogfood = check_tone.check(RUBRIC_PATH)
    assert dogfood["status"] == "pass", dogfood


def test_seihon_cli_check_tone_text_output_includes_hit_details(tmp_path: Path) -> None:
    """--json なしの seihon_cli.py check --tone がテキスト出力に tone ヒット詳細を含むことを検証する。"""
    proj = tmp_path / "proj"
    (proj / ".seihon").mkdir(parents=True)
    doc = proj / "adr.md"
    doc.write_text(
        "# ADR-0001: テスト\n\n## Status\n\n承認済み。\n\n## Context\n\nとりあえず試す。\n\n"
        "## Decision\n\n決定する。\n\n## 却下案\n\nなし。\n\n## Consequences\n\n結果。\n",
        encoding="utf-8",
    )
    p = subprocess.run(
        [sys.executable, str(CLI_PATH), "check", str(doc), "adr", "--root", str(proj), "--tone"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p.returncode == 1
    assert "tone: deviation" in p.stdout
    assert "vague_contract_term:とりあえず" in p.stdout


def test_audit_pass1_regressions(tmp_path: Path) -> None:
    """Phase 3 独立監査第1巡（M1〜M4・m1〜m4）の回帰試験。"""
    tone_dict = check_tone.load_tone_dict()

    # M1: 文書全体だけでなく各セクション内の少数派も報告されること
    sec_mix = (
        "## A節\n\n"
        "入力を検証する。\n"
        "結果を保存する。\n"
        "ログを出力する。\n\n"
        "## B節\n\n"
        "結果を返却します。\n"
        "通知を送信します。\n"
        "例外時は終了する。\n"
    )
    r_m1 = check_tone.analyze_text(sec_mix, tone_dict=tone_dict)
    reg_hits = [h for h in r_m1["hits"] if h["category"] == "register_mixing"]
    by_line = {h["line"]: h for h in reg_hits}
    assert 9 in by_line and "document" in by_line[9]["scopes"]
    assert 10 in by_line and "document" in by_line[10]["scopes"]
    assert 11 in by_line and "section" in by_line[11]["scopes"]

    # M2: vocab「実装中」と tone「仮に実装」の部分重複は同一スパンではないため抑止しないこと
    proj = tmp_path / "p_m2"
    (proj / ".seihon").mkdir(parents=True)
    doc_m2 = proj / "dd.md"
    doc_m2.write_text(
        "# Design Doc\n\n## Context\n\n仮に実装中の機能は除外する。\n\n"
        "## Goals / Non-Goals\n\n目標。\n\n## 設計の全体像\n\n全体像。\n\n"
        "## 検討した代替案\n\n代替案。\n\n## 横断懸念\n\nセキュリティ。\n",
        encoding="utf-8",
    )
    standalone_m2 = check_tone.check(doc_m2, "design-doc")
    assert standalone_m2["status"] == "deviation"
    assert any(h["match"] == "仮に実装" and h["overlap_with_vocab"] is False for h in standalone_m2["hits"])
    cli_m2 = subprocess.run(
        [sys.executable, str(CLI_PATH), "check", str(doc_m2), "design-doc", "--root", str(proj), "--tone", "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert cli_m2.returncode == 1
    payload_m2 = json.loads(cli_m2.stdout)
    assert payload_m2["checks"]["tone"]["status"] == "deviation"
    assert payload_m2["checks"]["tone"]["suppressed_vocab_overlaps"] == 0
    assert any(h["match"] == "仮に実装" for h in payload_m2["checks"]["tone"]["hits"])

    # M3: 標準仕様表現（「ただし」「従って事前」「そのうち3件」）で誤検知0件
    for clean_text in (
        "ただし、再送時は除外する。\n",
        "規約に従って事前に登録する。\n",
        "全部で10件あり、そのうち3件を返す。\n",
        "見出し、本文の順に出力する。\n",
    ):
        r_m3 = check_tone.analyze_text(clean_text, tone_dict=tone_dict)
        assert r_m3["status"] == "pass", f"False positive on {clean_text!r}: {r_m3['hits']}"

    # M4: 非隣接UI語（「通知の遅延は「なるべく短く」とする。」）と空行挟み直前行はマスクしないこと
    r_m4_a = check_tone.analyze_text("通知の遅延は「なるべく短く」とする。\n", tone_dict=tone_dict)
    assert any(h["match"] == "なるべく" for h in r_m4_a["hits"])
    r_m4_b = check_tone.analyze_text("通知：\n\n「なるべく短く」を条件とする。\n", tone_dict=tone_dict)
    assert any(h["match"] == "なるべく" for h in r_m4_b["hits"])

    # m1: 入れ子カギ括弧を含むUI文言を完全にマスクすること
    r_m1_min = check_tone.analyze_text("メッセージ「項目「名前」をなるべく短く」\n", tone_dict=tone_dict)
    assert r_m1_min["status"] == "pass", r_m1_min["hits"]

    # m2: HTMLコメント内の三連バッククォートで後続が消失せず、裸URL直後の句点以降も検出すること
    r_m2_a = check_tone.analyze_text("<!--\n```\n-->\nなるべく早く返す。\n", tone_dict=tone_dict)
    assert any(h["line"] == 4 and h["match"] == "なるべく" for h in r_m2_a["hits"])
    r_m2_b = check_tone.analyze_text("https://example.org/a。なるべく早く返す。\n", tone_dict=tone_dict)
    assert any(h["match"] == "なるべく" for h in r_m2_b["hits"])

    # m3: 「ファイルを見てる。」のい抜き縮約を検出すること
    r_m3_min = check_tone.analyze_text("ファイルを見てる。\n", tone_dict=tone_dict)
    assert any(h["category"] == "colloquial_contraction" for h in r_m3_min["hits"])

    # m4: 非UTF-8辞書指定時も fail-open（skipped・exit 0）となること
    bad_bin_dict = tmp_path / "bad_bin.json"
    bad_bin_dict.write_bytes(b"\xff")
    sample_doc = tmp_path / "sample.md"
    sample_doc.write_text("応答時間は200ms以内とする。\n", encoding="utf-8")
    p_m4 = subprocess.run(
        [sys.executable, str(TONE_PATH), str(sample_doc), "--dict", str(bad_bin_dict), "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p_m4.returncode == 0, p_m4.stderr
    assert json.loads(p_m4.stdout)["status"] == "skipped"


def test_audit_pass2_regressions(tmp_path: Path) -> None:
    """Phase 3 独立監査第2巡（MAJOR-1〜MAJOR-3・MINOR-1）の回帰試験。"""
    tone_dict = check_tone.load_tone_dict()

    # MAJOR-1: 異なる章にある同名の小見出し（### 仕様）が合算されず各節独立に判定されること
    same_sub = (
        "## A章\n\n"
        "### 仕様\n\n"
        "入力を検証する。\n"
        "結果を保存する。\n"
        "ログを出力する。\n\n"
        "## B章\n\n"
        "### 仕様\n\n"
        "結果を返却します。\n"
        "通知を送信します。\n"
        "例外時は終了する。\n"
    )
    r_j1 = check_tone.analyze_text(same_sub, tone_dict=tone_dict)
    reg_hits = [h for h in r_j1["hits"] if h["category"] == "register_mixing"]
    by_line = {h["line"]: h for h in reg_hits}
    assert 13 in by_line and "document" in by_line[13]["scopes"]
    assert 14 in by_line and "document" in by_line[14]["scopes"]
    assert 15 in by_line and "section" in by_line[15]["scopes"]

    # MAJOR-2: 直前行の UI 導入語は次行の先頭カギ括弧のみへ適用し、同一行後続の契約条件は除外しないこと
    prev_lead = "メッセージ:\n「完了しちゃう」を表示する。遅延は「なるべく短く」とする。\n"
    r_j2 = check_tone.analyze_text(prev_lead, tone_dict=tone_dict)
    matches_j2 = [h["match"] for h in r_j2["hits"]]
    assert "なるべく" in matches_j2
    assert not any("ちゃう" in m for m in matches_j2)

    # MAJOR-3: インラインコード内の `<!--` や引用行内の `<!--` が後続行を消失させないこと
    inline_comment = "開始記号は `<!--` とする。\nなるべく早く返す。\n私はそう思う。\n"
    r_j3 = check_tone.analyze_text(inline_comment, tone_dict=tone_dict)
    matches_j3 = [h["match"] for h in r_j3["hits"]]
    assert "なるべく" in matches_j3
    assert "私は" in matches_j3

    bq_comment = "> <!-- 引用内の未閉鎖コメント\nなるべく早く返す。\n"
    r_j3_bq = check_tone.analyze_text(bq_comment, tone_dict=tone_dict)
    assert any(h["match"] == "なるべく" for h in r_j3_bq["hits"])

    # MINOR-1: 部分包含（tone「適切に」と vocab「適切に処理」）は同一スパンではないため overlap_with_vocab=False
    custom_dict = {
        "schema_version": 1,
        "locale": "ja-client",
        "categories": ["vague_contract_term"],
        "ui_label_keywords": [],
        "ui_table_column_keywords": [],
        "rules": [
            {
                "id": "CUSTOM-1",
                "category": "vague_contract_term",
                "term": "適切に",
                "pattern": "適切に",
                "reason": "曖昧",
                "suggestion": "具体化",
            }
        ],
    }
    r_min1 = check_tone.analyze_text(
        "異常入力は適切に処理する。\n",
        tone_dict=custom_dict,
        doc_type="acceptance-criteria",
    )
    assert len(r_min1["hits"]) == 1
    assert r_min1["hits"][0]["overlap_with_vocab"] is False


def test_audit_pass3_multiline_inline_code_comment_guard() -> None:
    """Phase 3 第3巡 MAJOR-3: 複数行インラインコード内の `<!--` で後続本文が消失しないこと。"""
    tone_dict = check_tone.load_tone_dict()
    md = (
        "開始記号は `<!--\n"
        "例` とする。\n\n"
        "なるべく早く返す。\n"
        "私は必要だと思う。\n"
    )
    res = check_tone.analyze_text(md, tone_dict=tone_dict)
    assert res["status"] == "deviation"
    by_line_match = {(h["line"], h["match"]) for h in res["hits"]}
    assert (4, "なるべく") in by_line_match
    assert (5, "私は") in by_line_match
    assert (5, "と思う") in by_line_match

    # 複数行インラインコード内部の禁止語はマスクされ、閉じ後の本文は検査されること
    md2 = "識別子 `とりあえず\nなるべく` を保持する。\n"
    res2 = check_tone.analyze_text(md2, tone_dict=tone_dict)
    assert res2["status"] == "pass", res2["hits"]


def test_audit_pass4_escaped_backtick_and_comment_guard() -> None:
    """Phase 3 第4巡 MAJOR-1: エスケープ済みバッククォートや `\\<!--` でコード境界・コメント境界が崩れないこと。"""
    tone_dict = check_tone.load_tone_dict()
    md = (
        "記号は \\`、開始記号は `<!--\n"
        "例` とする。\n\n"
        "なるべく早く返す。\n"
        "私は必要だと思う。\n"
    )
    res = check_tone.analyze_text(md, tone_dict=tone_dict)
    by_line_match = {(h["line"], h["match"]) for h in res["hits"]}
    assert (4, "なるべく") in by_line_match
    assert (5, "私は") in by_line_match
    assert (5, "と思う") in by_line_match

    # 偶数個のバックスラッシュ直後の ` は通常のコード開始として機能し、コード内の `\` は終端を妨げない
    md_even = "表記は \\\\`とりあえず\\` であり、応答はなるべく短くする。\n"
    res_even = check_tone.analyze_text(md_even, tone_dict=tone_dict)
    assert [h["match"] for h in res_even["hits"]] == ["なるべく"]

    # エスケープ済み `\<!--` は HTML コメントを開始しない
    md_esc_comment = "文字列 \\<!-- は開始記号である。\nなるべく早く返す。\n"
    res_esc = check_tone.analyze_text(md_esc_comment, tone_dict=tone_dict)
    assert [h["match"] for h in res_esc["hits"]] == ["なるべく"]





