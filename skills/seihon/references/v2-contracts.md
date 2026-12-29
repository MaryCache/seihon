# seihon v2 共通仕様

本書はseihon v2の4本柱（対外文体検疫・コード連動追跡・陳腐化退避と逆生成・専用閲覧アプリ）が共有するデータ構造・判定規則・CLI境界・セキュリティ要件の単一仕様を定める。
技術選定の比較と却下理由はリポジトリ内のADR-0001〜0005（`docs/adr/`）へ、作業順序は実装計画書へ、一般文章の推敲とコード一般の品質規約は外部の専用スキルへ委譲する。全4本柱は決定論の層A（物理安全・原子的退避置換・越境防御・コード単体時の純粋意図層拒否）・決定論の層B（Python標準`ast`静的宣言・`@seihon*`追跡・検証済み生抜粋とGit履歴および明示`--context-log`の収集・閉じた高適合率辞書による文体一次検疫）・LLM推論の層C（多言語コードとSQL方言の意味読解・文脈統合・仕様書執筆・文脈依存の対外文体変換）の3層境界に従い、手書きSQL/他言語コンパイラ・Python動的改変監視・日本語形態素解析器・ホーム配下の私的ログ自動走査を非目標とする。

## 1. 定義ID・宣言と参照・アンカー帰属

定義IDは正規表現 `^[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+$`（英大文字始まり・ハイフン区切り2セグメント以上・各セグメントは英大文字または数字）に完全一致するトークンのみを受理し、`REQ-V2-02` や `NFR-SEC-01` を含む多段IDに対応しつつ小文字トークンと単一語は対象外とする。
仕様書内でのID宣言はコードフェンスとHTMLコメントの外にある見出し（H2〜H6）先頭または定義表（トレーサビリティ節の外にあり、第1列見出しが `id`（大文字小文字不問）または「番号」を含み、かつ「対応」「上位」「参照」を含まない表）の第1列に限定し、トレーサビリティ節配下の全表・定義表の第2列以降・地の文に出現するIDはすべて参照として扱う。
現行文書群における同一IDの宣言はプロジェクト内一意とする一方、定義IDとコード実体は多対多（M:N）で紐づけ、Pythonファイルでは `@seihon: <ID[, ID...]>` を直後の空行・コメント・デコレータを飛ばした最初のシンボル定義へ自動帰属させ、非Python言語では構文非依存の明示範囲マーカー（`@seihon-start: <ID[, ID...]>` 〜 `@seihon-end: <ID[, ID...]>`）またはファイル全体アンカー（`@seihon-file: <ID[, ID...]>`）を用いる二層規約とする。

| 項目 | 仕様・判定規則 | 診断・扱い |
|---|---|---|
| 宣言箇所のアンラップ | 定義表第1列の単独バッククォート囲み（`` `REQ-V2-01` ``）は見出し先頭の角括弧（`[REQ-V2-01]`）と同様にアンラップして宣言として受理する | 正常宣言 |
| Python複数ID・連続アンカー | Pythonファイルで1行のカンマ区切り（`@seihon: A-01, B-02`）または連続する複数行の `@seihon:` は、直後の同一シンボルへ全IDを共有帰属させる | M:N正常紐づけ |
| ネスト定義の独立性 | Pythonのクラス・外枠関数と内側メソッド・ネスト関数、および明示範囲マーカーの包含ネスト（`A`開始→`B`開始→`B`終了→`A`終了）は互いに独立記録する | 独立バインディング |
| 明示範囲マーカー | `@seihon-start: <ID[, ID...]>`（開始行 `S`）と `@seihon-end: <ID[, ID...]>`（終了行 `E`）で閉区間 `[S+1, E-1]` の実体を抽出する（全言語で利用可・1行複数ID開始は同集合一括終了および先頭フレーム内順次終了を受理） | `scope: "range"`（正常紐づけ） |
| ファイルスコープ | 設定ファイルやモジュール全体を対象とする場合は明示的な `@seihon-file: <ID[, ID...]>` を用い、通常アンカーや未閉範囲をファイル全体へ自動昇格しない | 後続なし・未閉は各 `error` |
| 文字列内アンカー | Layer 1（Python）および Layer 2A（文脈非依存6拡張子）では文字列リテラル・コードフェンス・CSS `url(...)`・XML/SVG属性値やCDATA内の `@seihon*` をコメントではないため除外する。Layer 2B（構文依存25拡張子）では専用コメント行マーカー抽出のため複数行文字列や埋め込み要素行頭の偽アンカー除外は対象外とする | Layer 1・2Aは無視 |
| `unsupported_anchor_scope` | 非Pythonファイルに無印 `@seihon: <ID>` が出現した状態（自動終端推定による見逃しを防止し `@seihon-start`/`@seihon-end` または `@seihon-file` の利用を案内） | `error`（終了コード1） |
| `unclosed_range_marker` | `@seihon-start` に対応する `@seihon-end` がファイル末尾まで存在しない状態 | `error`（終了コード1） |
| `unmatched_end_marker` | 対応する開いた `@seihon-start` がない `@seihon-end`（空IDを含む） | `error`（終了コード1） |
| `nested_duplicate_range_marker` | 同一IDが未閉のまま再度 `@seihon-start` された状態 | `error`（終了コード1） |
| `crossing_range_marker` | 内側フレームが未閉のまま外側フレームを閉じる部分交差（`A`開始→`B`開始→`A`終了→`B`終了） | `error`（終了コード1） |
| `empty_range_marker` | `E <= S + 1` または開始行と終了行の間が空行・コメントのみ（Layer 2Bでは空白・改行のみ）で対象テキストが空の状態 | `error`（終了コード1） |
| `duplicate_declaration` | 現行文書群（第6節の走査除外ディレクトリを除く）内で同一IDが2か所以上宣言された状態 | `error`（終了コード1） |
| `undeclared_reference` | 文書内参照またはコード側バインディングが現行文書に未宣言のIDを指す状態 | `warn`（`--strict` 時は `error`） |
| `orphaned_anchor` | Pythonの `@seihon:` 後続に帰属可能なシンボル定義が存在しない、または外部リンク先が不在・読込不能の状態 | `error`（終了コード1） |
| `unlinked_definition` | 宣言されたIDにコード実体が1つも紐づいていない状態（純粋意図層や未実装要件では正常） | `info` |
| `binding_drop_alert` | 基準索引と比較して同一IDのコード紐づき数が減少または0になった状態 | `warn`（アンカー喪失疑い） |

## 2. 追跡索引の比較基準・変更判定・言語別正規化

追跡索引は保存済みの基準索引（`.seihon/trace-index.json`）と現行走査でメモリ上に生成する候補索引を分離し、初回基準不在時は `baseline_missing`、`schema_version`・`normalizer_version`・言語別 `parser_versions` の不一致時は `baseline_incompatible` を返す。
基準索引の原子的作成・更新（同一ディレクトリ一時ファイル＋`os.replace`）は、①`trace build`（初回構築・非互換再構築・明示再生成。比較不要）で `error` 級診断0件かつ `unparseable` 0件（`--allow-unparseable` 指定時を除く）のとき、②`trace diff --update-baseline` で基準が有効であり、`error` 級診断0件・`unparseable` 0件（`trace diff` では解析不能の許可例外を認めない）のときに限定し、一時ファイル書込後に比較結果のJSON前半を標準出力へ書き出して `flush` してから `os.replace` を実行し、置換成功時は `baseline_updated: true`・置換失敗時は `baseline_updated: false` および `status: "error"`（終了コード2）で単一JSONを完結させて既存基準を保護する。
影響判定は各言語の意味ハッシュ入力（後述の言語別表で定義）から算出するSHA-256ハッシュ（以下、外形ハッシュ）を主判定、`git diff` ハンク交差を補助信号とし、Pythonの `ast.parse` 層（Layer 1）と非Pythonの構文非依存汎用層（文脈非依存言語を字句分離するLayer 2Aと、構文依存言語をコメント非除去のLF正規化生テキストで比較するLayer 2B）へ分離するとともに、全出力配列を位置・種別・ID順で決定論的に整列する。
再帰探索では `.seihon/` ディレクトリ全体を常に除外する一方、アンカーを埋め込めない外部コードや生成物を紐づける `.seihon/external-links.json` は、プロジェクトルート基点の独立設定ローダーが固定パスとして明示読み込みする。

| 観測状態（基準索引 vs 候補索引） | `git diff` ハンク交差 | 変更区分（`change_type`） | 影響定義としての扱い・基準更新可否 |
|---|---|---|---|
| 基準索引が存在しない | 問わず | `baseline_missing` | `trace diff` は終了コード2で更新不可。`trace build` で初回基準を作成 |
| スキーマ・正規化・パーサのバージョンが不一致 | 問わず | `baseline_incompatible` | `trace diff` は終了コード2で更新不可。`trace build` で再構築 |
| 新規IDまたは新規コード実体が追加 | 問わず | `added` | 影響あり通知（終了コード1）。`error` 級・`unparseable` 0件かつ `--update-baseline` 指定時のみ更新可 |
| 基準にあったIDまたはコード実体が消失 | 問わず | `deleted` | 影響あり通知（終了コード1・紐づき減は `binding_drop_alert` 併記）。同上条件でのみ更新可 |
| 同一・移動先シンボルの外形ハッシュ変化 | あり / なし | `content_changed` | 影響あり通知（終了コード1・Git未初期化でも検知）。同上条件でのみ更新可 |
| 外形ハッシュ不変で紐づくID集合のみ変化 | 問わず | `link_changed` | 影響あり通知（終了コード1）。同上条件でのみ更新可 |
| 外形ハッシュ不変でパスまたは行番号のみ変化 | あり / なし | `moved` | 影響なし（`--include-cosmetic` 時のみ表示）。`--update-baseline` 指定時は位置更新可 |
| 外形ハッシュ不変でコメント・空白のみ変化 | あり | `cosmetic_only` | 影響なし（`--include-cosmetic` 時のみ表示）。`--update-baseline` 指定時は更新可 |
| 外形ハッシュ不変・位置不変 | なし | `unchanged` | 影響なし（終了コード0） |
| 解析不能ファイルでバイトハッシュ変化または差分あり | あり / なし | `unparseable` | 影響あり（保守的フォールバック。`unchanged` 扱い禁止・既定では基準更新を禁止） |

| 言語区分 | 対象拡張子 | 構造範囲抽出 | 意味ハッシュ入力 | 解析不能時の扱い |
|---|---|---|---|---|
| Python（Layer 1） | `.py` | 標準ライブラリ `ast.parse` で `@seihon:` の直後ノードを特定（`parser_versions.python = "stdlib-ast-2"`）。明示範囲 `@seihon-start`〜`@seihon-end` および `@seihon-file` も併用可 | `@seihon:` は行番号・列位置・docstring・コメントを除いた正規化 `ast.dump`。明示範囲は `tokenize` の論理行終端（`NEWLINE`）・範囲内の相対インデント構造（`INDENT`/`DEDENT`）・デバッグ用f-string原文を保持し、意味を変えないコメント・化粧空行（`NL`）・化粧空白のみを除去（行継続直後の空行やコメント挿入による論理行分割は影響あり） | `SyntaxError` 等はファイル単位バイトハッシュ比較＋`unparseable` |
| 非Python字句分離層（Layer 2A） | `.java`, `.go`, `.rs`, `.css`, `.xml`, `.svg` | 構文非依存の明示範囲マーカー（`@seihon-start`〜`@seihon-end`）または `@seihon-file` で対象範囲を確定（`parser_versions.generic_range = "2"`、`normalizer_version = 2`）。無印 `@seihon:` は `unsupported_anchor_scope`（`error`） | 各言語のコメント・文字列リテラル・CSS `url(...)`・XML/SVG属性値やCDATAを字句分離・保護し、コメント・行末空白・空行を除き水平空白を単一化（文字列リテラル内容・CDATA本文・非空行間改行は保持） | 未閉文字列・未閉コメント・未閉CDATA・未閉CSS `url(...)`（引用符あり・なし両方）・非UTF-8はファイル単位バイトハッシュ比較＋`unparseable` |
| 非Python構文依存層（Layer 2B） | `.ts`, `.js`, `.mjs`, `.cjs`, `.jsx`, `.tsx`, `.cs`, `.php`, `.scss`, `.sh`, `.bash`, `.zsh`, `.rb`, `.yaml`, `.yml`, `.sql`, `.html`, `.htm`, `.c`, `.cc`, `.cpp`, `.cxx`, `.h`, `.hh`, `.hpp` | 専用コメント行（`//`・`/* ... */`（MySQL実行コメント `/*!...*/` を除く）・`{/* ... */}`・`#`・`--`・`<!-- ... -->` の単独行、ECMAScript行終端 `\u2028`/`\u2029` および `\u0085` 混在行を除外）の明示範囲マーカー（`@seihon-start`〜`@seihon-end`）または `@seihon-file` で対象範囲を確定（`parser_versions.generic_raw_range = "1"`）。無印 `@seihon:` は `unsupported_anchor_scope`（`error`） | 構文解析・ツリー構築・プリプロセッサ展開なしでは正規表現 `/`・コメント・補間・HTML名前空間混在・インデント依存ブロック境界・SQL方言ごとの引用規則・C/C++プリプロセッサとコンパイルフラグ依存の字句境界が確定しない言語のため、コメント除去・水平空白圧縮を行わず対象範囲（またはファイル全体）のLF正規化生テキストのSHA-256を算出（範囲外編集による行移動のみ `moved` 扱い） | 非UTF-8・読込不能はファイル単位バイトハッシュ比較＋`unparseable` |
| 外部リンク対象 | 任意（`.seihon/external-links.json` 指定） | 独立ローダーで固定パス読込（`parser_versions.external = "byte-hash-1"`） | 対象ファイルのバイト列SHA-256ハッシュ | 不在・読込不能は `orphaned_anchor`（`error`） |

## 3. 退避時のリンク再相対化と非破壊トランザクション

現行文書を同階層 `old/` へ退避するとディレクトリ階層が1段深くなるため、退避処理は退避前の親ディレクトリを基点に相対リンク先を論理確定し、1回の `retire` 呼び出しで同時退避する複数文書（同一バッチ）に含まれる参照先は退避先へ、それ以外は現行側参照先へ向かうよう退避先ディレクトリからの相対POSIXパスへ自動再相対化する。
逆生成を伴う更新は原本を一切削除しない `reverse`（事実骨格JSON抽出）→AIによる既定走査除外済みの `.seihon/staging/<tx_id>/` 配下への新規候補生成→`retire --replace-with <候補...>`（置換モード）の順で行い、退避ファイルと新規候補を同一ファイルシステム内の一時ファイルで全件検証してから、トランザクション記録（`.seihon/tx/<tx_id>/tx.json`）と原本の未加工バイト列バックアップ（`.seihon/tx/<tx_id>/backups/`）を書き出し、既存履歴を上書きしない連番名（`YYYY-MM-DD-<元のファイル名>`、衝突時は `-02` 以降）へ `old/` 退避ファイルを排他的 `os.link`＋`fsync` で非上書き確定した後に、現行パスを不在にしない原子的交換（Linuxは `renameat2(RENAME_EXCHANGE)`、macOSは `renamex_np(RENAME_SWAP)`、原子的交換非対応環境では並行編集消失防止のため現行を書き換えずに安全停止）＋`fsync` で新規候補へ置換する。
退避ヘッダはH1直下（H1不在時は先頭）へ `<!-- seihon:retired:start -->` 〜 `<!-- seihon:retired:end -->` 境界で冪等挿入し、世代ID・退避日時・陳腐化理由の箇条書き・元文書ハッシュ（`doc_sha256`）・紐づくコード外形ハッシュ集合（`code_hashes`）を記録する。
途中失敗で未完了トランザクション（`partial_failed`）が残った場合は履歴と `.seihon/tx/<tx_id>/backups/` を削除せず `retire --resume <tx_id> [--root PATH]` で残置換を完遂するか `retire --abort <tx_id> [--root PATH]` で全対象原本を未加工バイト列バックアップから原子的交換（内容一致時は無変更照合）で完全復元し（全対象の置換・復元とハッシュ照合完了後に `cleaning_committed` または `cleaning_aborted` へ遷移してからバックアップと `.seihon/staging/<tx_id>/` を清掃し、清掃完了後に `committed` または `aborted` を確定し、清掃または最終記録が失敗した場合は `cleaning_committed` / `cleaning_aborted`（終了コード1）を保持して `--resume` / `--abort` 再実行で完了できる）、未完了トランザクション存在時および新規候補ハッシュが異なる置換モードには同一状態抑止を適用せず（単独退避の連続実行のみ抑止）、単独退避で現行他文書からの着信相対リンクが存在する場合は既定で拒否（終了コード1・`--allow-dangling-incoming` 指定時のみ警告記録付き許可）し、出力時は元ファイルのUTF-8 BOM有無と改行コード（LFまたはCRLF）を保持する。

| 項目 | 仕様・判定規則 | 例外・検証条件 |
|---|---|---|
| 再相対化の対象構文 | インラインリンク `[text](path)`、画像 `![alt](path)`、参照リンク定義 `[id]: path`、フラグメント・クエリ付き相対パス（`#sec` と `?k=v` を保持） | 変換前に退避前親ディレクトリ基点で `posixpath.normpath` 解決し、退避先親から再相対化する |
| 非変換（保護）構文 | コードフェンス（```` ``` ```` / `~~~`）内の例示、インラインコード、絶対URL（`http://`, `https://`, `mailto:`, `file://`）、ルート相対パス（`/abs`）、ページ内アンカーのみ（`#id`） | 文字列を一切変更しない |
| 既存リンク切れの扱い | 退避前から参照先が実在しない相対リンクは再相対化後に退避ヘッダへ「元からリンク切れ」として記録し、退避自体は異常終了させない | 新たなリンク切れ（退避前に実在したのに退避後に解決不能）は検証失敗（終了コード1）とし原本保持 |
| 着信リンクの扱い | 置換モード（`--replace-with`）は現行パスへ新規候補を配置するため着信リンクを維持する（見出しアンカー不一致は警告）。単独退避モードは現行他文書からの着信相対リンクを事前走査し、1件以上あれば既定で退避拒否（終了コード1・参照元一覧出力・原本保持） | 単独退避で意図的に廃止する場合のみ `--allow-dangling-incoming` で許可し、退避ヘッダとJSON `dangling_incoming_links` へ記録する |
| 新規候補の隔離配置 | AIが生成する新規候補は既定走査除外済みの `.seihon/staging/<tx_id>/` 配下へ限定して隔離し、現行ドキュメントツリー内やプロジェクトルート外に配置された候補は `duplicate_declaration` および越境防止のため `retire --replace-with` が拒否（終了コード2）する | 全対象の置換・復元とハッシュ照合完了後の `cleaning_committed` / `cleaning_aborted` 段階で `.seihon/staging/<tx_id>/` を自動清掃し、完了後に `committed` / `aborted` を確定する |
| トランザクションと完全復旧 | 検証段階または `old/` 確定前の失敗は一時ファイルのみ破棄し原本無傷。`old/` 確定後の現行置換やバッチ2件目以降で失敗した場合は確定済み履歴と原本未加工バイト列（`.seihon/tx/<tx_id>/backups/`）および `.seihon/tx/<tx_id>/tx.json`（`partial_failed`）を保持して終了コード1を返す | `retire --resume <tx_id> [--root PATH]` で残置換を完遂、または `retire --abort <tx_id> [--root PATH]` で全対象原本を未加工バイト列から原子的交換（内容一致時は無変更照合）で復元する（復元後は全対象の `doc_sha256` が元原本と完全一致） |
| 同一状態の再退避 | 単独退避モードかつ未完了トランザクション不在時に直近の退避ファイルと `doc_sha256`・`code_hashes` が一致する場合は `status: "already_retired_same_state"`（終了コード0）で抑止する | 未完了トランザクション存在時は終了コード2で復旧誘導。新規候補が異なる `--replace-with` または `--force` 指定時は連番で新規履歴を作成 |
| 受入テスト必須項目 | ①全対象構文の相対リンク再解決100%、②逆生成検証失敗時の原本完全残存、③既存 `old/` 非上書き連番化、④CRLF/BOM保持、⑤単独退避の同一状態抑止、⑥着信リンクあり単独退避の既定拒否と許可フラグ、⑦複数文書バッチ2件目失敗時の `partial_failed` 記録・`--resume` 完遂・`--abort` 後の全対象原本SHA-256完全一致、⑧候補生成中・置換成功後・途中失敗後のいずれでも現行 `trace` 索引へ混入しないことと現行ツリー内およびルート外候補の拒否（終了コード2） | 単体・結合テストで全件自動検証する |

## 4. 事実骨格JSONの出典分離とバグ合法化の防止

`seihon_cli.py reverse` から呼び出す `skills/seihon/scripts/extract_skeleton.py` は、AIによる最新仕様書執筆の中間入力として4種一次データ（現行コード・前回更新以降の自動`git log`/`git diff`・明示指定の会話と判断のログ`--context-log`・旧仕様書と上位要求）を束ねた証拠骨格JSON（`doc_type`・`tier`・`mode`・`facts`・`git_history`・`context_logs`・`llm_handoff`）を出力し、各項目へ `observed_from_code`（Python標準`ast.parse`＋`compile`による静的宣言およびSQL含む全非Python言語の検証済み上限付き生抜粋`code_excerpt`）・`from_context_log`（`--context-log`で明示渡された会話・PR・判断記録の抜粋）・`normative_from_req`（上位要求の規範事項）の3系統の出典区分（`provenance`）を必須属性として付与する。Pythonの動的改変監視・手書きSQLコンパイラ・行正規表現パース・ホーム配下ログの自動探索は行わず、意味読解は証拠束と現行セッション文脈を受け取るLLM推論（層C）へ委ねる。
構造投影層の逆生成であっても、テストケースの期待結果・論理データモデルの業務制約・外部インターフェースの保証条件など `normative_from_req` に属する項目はコードの現行挙動だけで確定してはならず、上位要求文書（`req_evidence`）または明示指定された会話・判断ログ（`from_context_log`）との照合で根拠を確認し、いずれにも根拠が不在のときは `TBD（上位要求未確認）` として明示する。

## 5. 全21種 doc_type の3層区分完全対応表

[doc-types.md](doc-types.md) が定義する全21種の正式 `doc_type` ID（ウォーターフォール13種・アジャイル6種・共通2種）を、未分類0件・重複0件で純粋意図層（6種）・ハイブリッド契約層（9種）・構造投影層（6種）の3層へ割り当て、退避と逆生成の許可範囲および保持すべき節を次の表で確定する（純粋意図層6種はコード単体での逆生成を終了コード2で拒否する一方、`--context-log` により意図と判断根拠の一次データが明示提供された場合のみ `mode: "context_guided"` として文脈根拠付きの更新証拠束を出力できる）。

| `doc_type`（正式ID） | 手法 | 3層区分 | 退避可否 | 逆生成可否 | 保持節（意図枠） | コード突合・生成対象節（契約・投影枠） |
|---|---|---|---|---|---|---|
| `pr-faq` | アジャイル | 純粋意図層 | 手動のみ | 禁止（コード単体。`--context-log`明示時のみ可） | 全節（プレスリリース・想定問答・成功指標・トレーサビリティ） | なし |
| `rfc` | アジャイル | 純粋意図層 | 手動のみ | 禁止（コード単体。`--context-log`明示時のみ可） | 全節（提案内容・代替案・未解決の論点・トレーサビリティ） | なし |
| `adr` | アジャイル | 純粋意図層 | 手動のみ | 禁止（コード単体。`--context-log`明示時のみ可） | 全節（Context・Decision・Status・却下案・Consequences） | なし |
| `user-story` | アジャイル | 純粋意図層 | 手動のみ | 禁止（コード単体。`--context-log`明示時のみ可） | 全節（ユーザーストーリー・受入基準） | なし |
| `test-strategy` | ウォーターフォール | 純粋意図層 | 手動のみ | 禁止（コード単体。`--context-log`明示時のみ可） | 全節（テスト方針・テストレベル・トレーサビリティ） | なし |
| `implementation-plan` | 共通 | 純粋意図層 | 手動のみ | 禁止（コード単体。`--context-log`明示時のみ可） | 全節（作業の順番・順番の理由・トレーサビリティ） | なし |
| `srs` | ウォーターフォール | ハイブリッド契約層 | 可 | 部分更新のみ | 業務背景・目的・非機能目標の意図 | 機能要件一覧・非機能要件の差分突合・トレーサビリティ |
| `design-doc` | アジャイル | ハイブリッド契約層 | 可 | 部分更新のみ | Context・Goals / Non-Goals・検討した代替案 | 設計の全体像・横断懸念・トレーサビリティ |
| `glossary` | 共通 | ハイブリッド契約層 | 可 | 部分更新のみ | 用語定義の業務意味・コンテキスト境界 | コード識別子対応列の差分突合 |
| `architecture-design` | ウォーターフォール | ハイブリッド契約層 | 可 | 部分更新のみ | 技術選定理由・却下案・横断方針 | アーキテクチャ方式の構成要素・トレーサビリティ |
| `nonfunctional-design` | ウォーターフォール | ハイブリッド契約層 | 可 | 部分更新のみ | 非機能目標値（SLA/SLOの規範根拠） | 測定方法・実設定との差分突合・トレーサビリティ |
| `operations-design` | ウォーターフォール | ハイブリッド契約層 | 可 | 部分更新のみ | 運用方針・移行方針の業務制約 | 監視項目・構成対応・トレーサビリティ |
| `test-plan` | ウォーターフォール | ハイブリッド契約層 | 可 | 部分更新のみ | 終了基準の合意根拠・リスク方針 | スコープ対象一覧・トレーサビリティ |
| `test-design-spec` | ウォーターフォール | ハイブリッド契約層 | 可 | 部分更新のみ | 網羅方針・同値分割の設計意図 | テスト条件の対象対応・トレーサビリティ |
| `acceptance-criteria` | アジャイル | ハイブリッド契約層 | 可 | 部分更新のみ | 受入シナリオの業務期待結果（`normative_from_req`） | 対象画面・API条件の突合・トレーサビリティ |
| `external-design` | ウォーターフォール | 構造投影層 | 可 | 可（規範は照合/TBD） | 外部IFの保証条件（上位要求照合） | 画面設計・外部インターフェース・トレーサビリティ |
| `data-design` | ウォーターフォール | 構造投影層 | 可 | 可（規範は照合/TBD） | 論理データの業務制約・多重度根拠（上位要求照合） | 論理ER・エンティティ構成・トレーサビリティ |
| `detailed-design-data` | ウォーターフォール | 構造投影層 | 可 | 可（規範は照合/TBD） | 制約の業務理由参照リンク | 物理ER・テーブル定義・制約とインデックス・トレーサビリティ |
| `detailed-design-process` | ウォーターフォール | 構造投影層 | 可 | 可（規範は照合/TBD） | 処理仕様の業務例外根拠参照 | モジュール構造・処理仕様（コード逐語禁止・構造抽象化）・トレーサビリティ |
| `test-case-spec` | ウォーターフォール | 構造投影層 | 可 | 可（規範は照合/TBD） | 各ケースの期待結果（`normative_from_req`・上位要求照合） | テストケース一覧・入力条件・トレーサビリティ |
| `test-procedure-spec` | ウォーターフォール | 構造投影層 | 可 | 可（規範は照合/TBD） | 確認観点の規範参照 | 前提・実行手順・トレーサビリティ |

## 6. 統合CLI・走査除外・トレーサビリティ列選択

既存の `skills/seihon/scripts/check_doc.py` は位置引数・`--glossary`・`--json`・4チェック出力形式・終了コード（`0/1/2`）を一切変更せず後方互換として維持し、v2の全機能は統合CLI `skills/seihon/scripts/seihon_cli.py` のサブコマンドとして提供する。
走査経路は①現行走査（`trace` および `serve` の現行ツリーで `old/`・`*.tsuzuri/`・`.seihon/`・`.git/`・`node_modules/`・`__pycache__/` を既定除外）、②履歴専用走査（`serve` のみが現行ディレクトリ直下の `old/*.md` を走査して入れ子 `old/old/` とsymlink越境を拒否し、`archived: true`・`generation_id`・`parent_active_doc_id` 付きの不透明 `docId` を採番して閲覧APIへ提供。現行の `trace` 索引とID一意性チェックへは混入禁止）、③単一ファイル明示指定（`check_doc.py` および `seihon_cli.py check` で除外せず検査）の3経路へ分離する。

| サブコマンド | 主な引数 | `--json` 主出力キー | 終了コード（0 / 1 / 2） | ファイル書込 |
|---|---|---|---|---|
| `check` | `<path> <doc_type> [--root PATH] [--glossary PATH] [--tone] [--json]` | `status`, `checks`（`--tone` 時のみ `tone` 追加） | 0:全pass/skipped / 1:deviationあり / 2:引数・越境・実行エラー | なし |
| `trace build` | `<root> [--strict] [--allow-unparseable] [--json]` | `status`, `index_path`, `baseline_updated`, `counts`, `diagnostics` | 0:構築成功 / 1:error級診断・未許可unparseableあり / 2:実行エラー | 診断・解析条件合格時のみ `.seihon/trace-index.json` を原子的書込 |
| `trace diff` | `<root> [--update-baseline] [--include-cosmetic] [--strict] [--json]` | `status`, `baseline_updated`, `impacted_ids`, `changes`, `diagnostics` | 0:影響なし / 1:影響あり・error級診断 / 2:`baseline_missing`・`baseline_incompatible`・実行エラー | `--update-baseline` かつ基準有効・error級0件・unparseable0件（例外なし）時のみ原子的更新 |
| `retire` | `<doc_path...> --reason TEXT... [--replace-with PATH...] [--root PATH] [--allow-dangling-incoming] [--force] [--json]` / `retire --resume <tx_id> [--root PATH] [--json]` / `retire --abort <tx_id> [--root PATH] [--json]` | `status`, `tx_id`, `retired_paths`, `replaced_paths`, `generation_id`, `rewritten_links`, `preexisting_broken_links`, `dangling_incoming_links` | 0:成功・抑止・復旧完了 / 1:検証・着信リンク拒否・`partial_failed` / 2:入力・未完tx・候補非隔離・越境エラー | `.seihon/tx/<tx_id>/`（tx.json＋原本バックアップ）・`old/` 確定後に置換または原本削除（完了時にバックアップとstaging削除） |
| `reverse` | `<doc_path> <doc_type> [--root PATH] [--context-log PATH...] [--out PATH] [--json]` | `status`, `mode`, `tier`, `doc_type`, `facts`（3系統 `provenance` 付き）, `git_history`, `context_logs`, `llm_handoff` | 0:証拠束抽出成功 / 1:対象不整合 / 2:コード単体時の純粋意図層拒否・ルート未解決・入力/実行エラー | `--out` 指定先のみ（現行仕様書とログは読取専用・上書きしない） |
| `serve` | `[<project_root>] [--port PORT] [--registry PATH]` | 起動ログ（バインドURL・プロジェクト数） | 0:正常終了 / 2:起動・設定エラー | なし（現行ツリー＋`old/*.md` 履歴専用走査の読取専用API） |

`check_traceability.py` のID列選択では第1列を主語として除外した第2列以降に対し、除外語（既存の `description`・`desc`・`summary`・`detail`・`note`・`説明`・`概要`・`備考` に加え、コード参照列の `コードアンカー`・`対応コード`・`対応実装`・`実装箇所`・`code`・`implementation`）を含む列を除いたうえで、①既知の要求ID系見出し（`対応要件`・`対応要求`・`上位要求`・`要件 id`・`要求 id`・`requirement id`・`req id`・`story id`・`design id`・`trace id`）、②汎用 `対応`、③汎用 `requirement` の3段優先順で評価する。
同一優先グループ内で複数候補が残り一意同定できない場合は先頭列を採用せず、`status: "skipped"` かつ `reason: "ambiguous_id_column"`（候補列名一覧付き）を返す。
列選択修正の回帰テストとして、`要素 | 対応コード | 対応要件 ID` および `要素 | 対応実装 | 上位要求 ID` の2形式で空セル孤立要素が確実に `deviation` 検出されることと、曖昧複数候補時に `skipped` が返ることを自動テストで検証する。

## 7. ローカルHTTPセキュリティ・FS境界・UIアイコン基準

専用閲覧アプリのローカルサーバーはループバック接続（`127.0.0.1`）限定に加え、DNS Rebinding・クロスオリジン漏洩・パストラバーサル・XSS・外部画像ビーコンを防ぐため、次の表のHTTPセキュリティ境界とファイルシステム保護規則を必須とする。

| 境界領域 | 必須仕様 | 拒否・エラー時の挙動 |
|---|---|---|
| Hostヘッダ検証（DNS Rebinding対策） | バインドした `127.0.0.1:<port>` または `localhost:<port>` の完全一致のみ受理する | 不一致・欠落は `403 Forbidden` |
| CORS・Origin検証 | CORS許可ヘッダは出力しない。`Origin` ヘッダが存在し自ホスト（`http://127.0.0.1:<port>` / `http://localhost:<port>`）と不一致の場合は拒否する | 不一致は `403 Forbidden` |
| IDベース読取専用API | `GET` のみ受理し、生ファイルパスを受け取らずサーバー採番の不透明ID（`projectId`・現行および履歴の `docId`・`assetId`）で文書・ツリー・画像資産を返す | 未知IDは `404`、`GET` 以外は `405` |
| CSP・XSS・外部画像遮断 | 全HTMLへ `Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'` と `X-Content-Type-Options: nosniff` を付与し、生HTMLタグをエスケープ、`javascript:`・`vbscript:`・`data:text/html` URLと外部ホスト画像自動取得を禁止し、DOM構築は `textContent` と要素生成APIで行う | 危険URLは無効化、外部画像はURLテキスト表示のみ |
| `root_real` の決定規則とプロジェクト外ファイル | ①`trace build <root>`・`trace diff <root>` は必須位置引数 `<root>` の `Path.resolve()` を常に採用する（親探索の対象外）。②`--root` または `<project_root>` が省略可能な `check`・`retire`（`--resume`/`--abort` を含む）・`reverse`・`serve` は、明示指定があれば①を適用し、未指定時は対象文書または現在ディレクトリから親方向で最初に見つかる `.seihon/` または `.git/` を採用する。③①②ともに不在時は読取専用 `check` のみ対象親ディレクトリを採用する。既存 `check_doc.py` は後方互換のまま単一ファイルを受理し、案件横断で正当なプロジェクト外参照となる `--glossary`・`--registry`（既定 `~/.config/seihon/projects.json`）・`--context-log` は `root_real` 包含対象外とし、実体通常ファイル（symlink・特殊ファイル・ディレクトリ拒否、ホーム配下の自動探索禁止）の読取専用のみ検証する | `retire`（`--resume`/`--abort` 含む）・`reverse`・`serve`（`--registry` なし）で①②ともに不在なら終了コード2で `--root` 明示指定を要求 |
| 実体パス包含と越境拒否 | 全CLIおよびサーバー（履歴専用走査を含む）は読込・書込・退避前に `Path.resolve()` で実体パスを確定し、`is_relative_to(root_real)` を検証する。プロジェクトルート外を指すsymlinkや `..` 脱出パス、既に `old/` 配下にある退避済み文書の入れ子退避、および `old/old/` 入れ子履歴を拒否する | CLIは終了コード2、APIは `403` または対象除外 |
| 相対POSIX統一と非UTF-8処理 | 索引・API・退避ヘッダのパスはすべてプロジェクト相対POSIX区切り（`/`）へ正規化する。Windows/WSLの大文字小文字差・ドライブレター混在を吸収し、非UTF-8ファイルはクラッシュさせず `encoding_error` として記録する | 追跡時は `unparseable`、閲覧時は理由付きスキップ |

リポジトリの `DESIGN.md` が定める最小32px規定はブランドロゴ単体（`seihon-symbol.svg`）のみに適用し、閲覧アプリで実表示16px〜20pxとして用いる24×24整数グリッドのUIアイコンには独立した受入基準を適用する。
UIアイコンは最小塗り幅2px相当以上で潰れがないこと・ライトとダークおよび単色 `currentColor` でWCAG非テキストコントラスト比3:1以上を満たすこと・`doc_type` テキスト名と併用すること・装飾アイコンへの `aria-hidden="true"` と操作要素へのアクセシブルネーム付与を受入基準とする。

## 8. 対外文体検疫の精度基準と SKILL.md バイト上限

対外文体検疫CLI `skills/seihon/scripts/check_tone.py` が画面文言の誤検知を防ぐために行うカギ括弧内文字列の検査除外（カギ括弧マスク）は、直前または同一行にUIラベル明示語（`ボタン`・`ラベル`・`メッセージ`・`エラー表示`・`画面表示`・`文言`・`リンク`・`ダイアログ`・`通知`）を伴う場合および表のUI文言列（見出しに `文言`・`メッセージ`・`表示`・`ラベル` を含む列）のみに限定し、地の文の契約条件に含まれるカギ括弧（例: 「なるべく短く」）を誤って除外しない仕様とする。
敬体と常体の混在は文書全体および各セクション内の句点付き散文段落（見出し・表セル短句・箇条書きの体言止めを除く）を母数として少数派の文末箇所を報告し、既存 `check_vocabulary.py`（`vocab/` 辞書）と同一行・同一スパンで重なる検出語は統合CLI `check --tone` で `vocab` 側を優先して重複表示を抑止する（`check_tone.py` 単独実行時は `overlap_with_vocab: true` フラグを付与する）。
対外文体検疫CLI（`check_tone.py`）は日本語形態素解析や自動置換を行わず閉じた高適合率辞書による機械的一次検疫に徹し、4カテゴリ（口語縮約・主観一人称・曖昧契約語・文体混在）の正例と負例を収録した固定コーパステストで適合率（Precision）95%以上・再現率（Recall）90%以上を自動計測するとともに、責任主体欠落・二重敬語・文脈依存の曖昧語判定と客先提出向け文体変換はLLMおよびルーブリック（`skills/seihon/rubric/client-submission.md`、資料に根拠のない数値や条件を創作せず `TBD（要確認: <確認項目>）` へ落とす規則を明記）へ委ねる。
v2全機能の統合時には `skills/seihon/SKILL.md` へ4機能の短い責務説明と本書への参照リンクのみを追記し、マルチエージェント配布上限である8,000バイト以下をUTF-8バイト長計測（`wc -c` またはPython自動テスト）により継続検証する。
