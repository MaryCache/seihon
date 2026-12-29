<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/brand/logo/seihon-dark.svg">
  <img alt="seihon" src="assets/brand/logo/seihon.svg" width="380">
</picture>

# seihon

日本語 | [English](README.en.md)

ソフトウェア開発の工程ドキュメントを適切な粒度と統一された用語で作成するための標準ライブラリと、Agent Skillの実装です。
要件定義に実装手順が混ざったり、基本設計の「会員」がテスト仕様で「顧客」に言い換えられたりすると、仕様とコードの対応が崩れます。
`seihon`は工程ごとに記載する範囲を区切る粒度標準と、ユビキタス言語に基づく用語集チェックを組み合わせ、はみ出した記述や言い換えを検出します。
AIがSSOT（Single Source of Truth）を直訳してドキュメントへ書き散らかす「正本」という言葉自体が、現場のユビキタス言語を脅かす良くない表現です。
そのAI語録の「正本」を駆逐するための、真のあるべき姿としてあえて`seihon`と名付けました。

## 何ができるか

- **工程ごとの粒度境界（縦の軸）**: ウォーターフォール13種・アジャイル6種・共通2種の計21文書について、記載する内容・記載しない内容・次の工程へ渡す内容を定めています。
- **ユビキタス言語の一貫性（横の軸）**: 共通の用語集（`glossary`）に統一する正式な用語（正名）と非推奨の同義語を定義しておくと、コンテキスト境界を保ちつつ他の工程ドキュメントへの同義語混入を機械で検出できます。
- **機械判定と質的判定の二層チェック・対外文体検疫**: Pythonチェッカーで見出し欠落・禁止語・要件に紐付かない孤立要素・同義語に加え、客先提出前の口語や文体混在（`--tone`）も検出し、文脈判断が必要な観点はルーブリックで点検します。
- **仕様とコードの追跡（`trace`）**: 仕様書の定義IDとコード側の`@seihon:`アンカーを索引化し、コード変更時に影響を受ける仕様箇所を自動で抽出します。
- **非破壊退避と事実骨格の逆引き（`retire`・`reverse`）**: 古い仕様書を同階層の`old/`へ退避理由と相対リンク再計算付きで保存でき、コードやGit履歴から仕様更新用の事実骨格JSONを抽出できます。
- **専用ローカル閲覧アプリ（`serve`）**: Python標準ライブラリのみで動作する読取専用のローカル閲覧アプリを起動し、21種別アイコン付きの階層ツリー・追跡状態・`old/`退避履歴をブラウザで一覧できます。

## 導入方法

### Agent Skillとして導入する

Claude Code・Codex・AntigravityなどのAgent Skills対応エージェントでは、[skills](https://github.com/vercel-labs/skills)コマンドで導入できます。

```bash
npx skills add MaryCache/seihon -g
```

`-g`を付けると全プロジェクト共通のスキル領域に`seihon`として登録され、外すと現在開いているプロジェクトだけに入ります。

### 手元のCLIとして導入する

CLIとローカル閲覧アプリはすべてPython 3.10以上の標準ライブラリだけで動作するため、追加パッケージのインストールは不要です。

```bash
git clone https://github.com/MaryCache/seihon.git
cd seihon
```

## 使用方法

### エージェントから呼び出す

「要件定義のテンプレートを作って」「この設計書の粒度をチェックして」「ユビキタス言語の用語集を作って」のように依頼するとスキルが起動します。
生成時はレシピと用語集に沿ってドラフトを作成してセルフチェックを通し、チェック時は機械判定とルーブリックの判定を分けて報告します。

### コマンドラインから検査する

統合CLIの`seihon_cli.py`から検査・コード追跡・退避・ローカル閲覧アプリ起動を実行でき、基本的な文書検査は後方互換の`check_doc.py`でも実行できます。

```bash
# 基本の一括チェック（後方互換）
python3 skills/seihon/scripts/check_doc.py path/to/doc.md srs

# 用語集・コンテキスト指定と対外文体検疫（JSON出力）
python3 skills/seihon/scripts/seihon_cli.py check path/to/doc.md srs --glossary path/to/glossary.md --context 公開 --tone --json

# コード追跡索引の構築と差分影響抽出
python3 skills/seihon/scripts/seihon_cli.py trace build . --json
python3 skills/seihon/scripts/seihon_cli.py trace diff . --json

# 古い仕様書の非破壊退避と専用ローカル閲覧アプリの起動
python3 skills/seihon/scripts/seihon_cli.py retire docs/srs.md --reason "認証方式を変更したため" --json
python3 skills/seihon/scripts/seihon_cli.py serve . --port 8780
```

`check_doc.py`と`seihon_cli.py check`の終了コードは全件通過または判定見送り（`skipped`）で0、逸脱を1件以上検出したときに1、引数不正で2を返すため、CIで判定見送りも検出したい場合は`--json`出力の各検査結果を確認してください。
`skipped`は未定義の`doc_type`やトレーサビリティ表を持たない文書などで機械判定を見送った状態であり、合格（`pass`）とは異なります。
また、機械判定を通過した場合でも、抽象度の混入など文脈判断が必要な観点は`skills/seihon/rubric/<doc_type>.md`で併せて確認してください。

## 対応している文書

以下の21種類すべてに、レシピ・見出しスキーマ・禁止語定義・ルーブリックを用意しています。

| 手法 | 工程・成果物 | `doc_type` | レシピ |
|---|---|---|---|
| ウォーターフォール | 要件定義 | `srs` | [`waterfall/requirements/srs.md`](skills/seihon/waterfall/requirements/srs.md) |
| ウォーターフォール | 基本設計（論理データ） | `data-design` | [`waterfall/basic-design/data-design.md`](skills/seihon/waterfall/basic-design/data-design.md) |
| ウォーターフォール | 基本設計（外部設計） | `external-design` | [`waterfall/basic-design/external-design.md`](skills/seihon/waterfall/basic-design/external-design.md) |
| ウォーターフォール | 基本設計（方式設計） | `architecture-design` | [`waterfall/basic-design/architecture-design.md`](skills/seihon/waterfall/basic-design/architecture-design.md) |
| ウォーターフォール | 基本設計（非機能設計） | `nonfunctional-design` | [`waterfall/basic-design/nonfunctional-design.md`](skills/seihon/waterfall/basic-design/nonfunctional-design.md) |
| ウォーターフォール | 基本設計（運用・移行） | `operations-design` | [`waterfall/basic-design/operations-design.md`](skills/seihon/waterfall/basic-design/operations-design.md) |
| ウォーターフォール | 詳細設計（物理データ） | `detailed-design-data` | [`waterfall/detailed-design/data-design.md`](skills/seihon/waterfall/detailed-design/data-design.md) |
| ウォーターフォール | 詳細設計（処理詳細） | `detailed-design-process` | [`waterfall/detailed-design/process-design.md`](skills/seihon/waterfall/detailed-design/process-design.md) |
| ウォーターフォール | テスト戦略 | `test-strategy` | [`waterfall/test/test-strategy.md`](skills/seihon/waterfall/test/test-strategy.md) |
| ウォーターフォール | テスト計画 | `test-plan` | [`waterfall/test/test-plan.md`](skills/seihon/waterfall/test/test-plan.md) |
| ウォーターフォール | テスト設計仕様 | `test-design-spec` | [`waterfall/test/test-design-spec.md`](skills/seihon/waterfall/test/test-design-spec.md) |
| ウォーターフォール | テストケース仕様 | `test-case-spec` | [`waterfall/test/test-case-spec.md`](skills/seihon/waterfall/test/test-case-spec.md) |
| ウォーターフォール | テスト手順仕様 | `test-procedure-spec` | [`waterfall/test/test-procedure-spec.md`](skills/seihon/waterfall/test/test-procedure-spec.md) |
| アジャイル | ユーザーストーリー | `user-story` | [`agile/user-story.md`](skills/seihon/agile/user-story.md) |
| アジャイル | 受入基準（Given-When-Then） | `acceptance-criteria` | [`agile/acceptance-criteria.md`](skills/seihon/agile/acceptance-criteria.md) |
| アジャイル | Design Doc | `design-doc` | [`agile/design-doc.md`](skills/seihon/agile/design-doc.md) |
| アジャイル | ADR | `adr` | [`agile/adr.md`](skills/seihon/agile/adr.md) |
| アジャイル | RFC | `rfc` | [`agile/rfc.md`](skills/seihon/agile/rfc.md) |
| アジャイル | PR-FAQ | `pr-faq` | [`agile/pr-faq.md`](skills/seihon/agile/pr-faq.md) |
| 共通 | 実装計画 | `implementation-plan` | [`common/implementation-plan.md`](skills/seihon/common/implementation-plan.md) |
| 共通 | ユビキタス言語定義（用語集） | `glossary` | [`common/glossary.md`](skills/seihon/common/glossary.md) |

## 仕組みとディレクトリ構成

ライブラリは原則（`principles/`）、レシピ（`waterfall/`・`agile/`・`common/`）、判定（`scripts/`と`rubric/`）、および専用ローカル閲覧アプリ（`viewer/`）で構成しています。
原則は`principles/`にまとめ、各レシピやルーブリックから参照します。

```text
seihon/
├── skills/seihon/
│   ├── SKILL.md              Agent Skill本体（8KB未満のハブ）
│   ├── references/           21 doc_typeの索引表とv2契約仕様
│   ├── principles/           手法非依存の原則と責務対照表
│   ├── waterfall/            ウォーターフォールのレシピ
│   ├── agile/                アジャイルのレシピ
│   ├── common/               共通レシピ（implementation-plan・glossary）
│   ├── rubric/               質的判定ルーブリック（21種＋対外文体）
│   ├── scripts/              機械判定・追跡・退避・逆引き・文体検疫CLI
│   └── viewer/               読取専用ローカル閲覧アプリ（HTTPサーバー＋UI）
├── tests/                    チェッカーと閲覧アプリのテスト・fixture
├── assets/                   ブランドロゴ
├── CONTRIBUTING.md           原則変更時の同期手順
└── LICENSE                   MIT License
```

原則やスキーマを変更する際の同期手順は[CONTRIBUTING.md](CONTRIBUTING.md)にまとめています。
チェッカーやローカル閲覧アプリのテストはpytestで実行できます。

```bash
python3 -m pytest tests/
```

## ライセンス

本リポジトリは[MIT License](LICENSE)のもとで公開しています。
原則とレシピはIEEE 830、ISO/IEC/IEEE 29148、IEEE 829、およびEric Evans『Domain-Driven Design』などを参照しています。
