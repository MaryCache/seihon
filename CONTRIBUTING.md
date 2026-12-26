# CONTRIBUTING — 原則変更時の下流同期チェックリスト

この文書は、`seihon` ライブラリの原則・レシピ・機械判定・ルーブリックを更新するときの同期手順を定めます。

## アーキテクチャと投影の向き

このライブラリは**原則層（`skills/seihon/principles/`）を唯一の真実源**とし、レシピ・スキーマ・語彙・ルーブリックはその投影として位置づけます。

```text
skills/seihon/
├── SKILL.md                  Agent Skill 本体（8KB未満のハブ）
├── references/doc-types.md   21 doc_type の索引表
├── principles/               手法非依存の原則（P2/P4/P5/P6/P9/P11）と責務対照表
├── waterfall/ , agile/ , common/  種別ごとのレシピ
├── rubric/                   機械で測れない質的判定基準
└── scripts/
    ├── check_doc.py          一括チェッカー CLI
    ├── check_headings.py     必須見出しチェッカー（alias・除外語対応）
    ├── check_vocabulary.py   禁止語チェッカー
    ├── check_traceability.py トレーサビリティ表の空セルチェッカー
    ├── check_glossary.py     ユビキタス言語の非推奨同義語チェッカー
    ├── schema/               21 doc_type の見出しスキーマ（JSON）
    └── vocab/                21 doc_type の禁止語定義（JSON）
tests/                        チェッカーの単体・契約テストと fixture
```

レシピ層は原則層を**参照するだけで再定義しない**規約（制約 S3）を守ります。下流と原則が矛盾した場合は、常に原則層を真として下流を修正してください。

## 1. principles/ を変更したら

`granularity-axis.md` の不変量（P2 / P4 / P5 / P6 / P9 / P11）または `responsibility-map.md` の境界表を変更したら、次の順に下流を同期します。

1. **レシピの整合確認**: `skills/seihon/{waterfall,agile,common}/` の該当レシピで、境界記述と原則アンカーリンクが矛盾しないか確認します。
2. **スキーマ・語彙の更新**: 必須見出しや禁止語の前提が変わった場合は `skills/seihon/scripts/schema/*.json`・`vocab/*.json` と `tests/fixtures/` を更新します。
3. **ルーブリックの更新**: `skills/seihon/rubric/*.md` の判定問い・合格基準・参照原則アンカーを更新します。機械判定と質的判定で同じ項目を重複させないようにします。
4. **索引とドキュメントの更新**: doc_type の増減や CLI 仕様の変更がある場合は `references/doc-types.md`・`SKILL.md`・`README.md`・`README.en.md` を同期します。
5. **変更根拠の記録**: なぜ変更したか、どの一次規格や実測に基づくかを PR の説明に残します。

## 2. テストと品質チェック

変更後は次のテストを実行し、すべて通過することを確認してください。

```bash
python3 -m pytest tests/
```

新しい `doc_type` を追加する場合は、レシピ本体に対しても一括チェッカーが `pass` することをテストで検証します。

```bash
python3 skills/seihon/scripts/check_doc.py <path/to/recipe.md> <doc_type>
```

スクリプトは Python 3 の標準ライブラリのみに依存する制約を維持してください。
