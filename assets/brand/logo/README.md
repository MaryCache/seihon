# seihon ロゴ

`seihon`（正本）のブランドロゴ一式です。直交する2軸（縦の粒度境界・横のユビキタス言語）と中央のデータム（正本）を表す180°点対称の幾何学シンボルと、`Orbitron`（wght=900・SIL OFL）の小文字ワードマークを完全アウトライン化して組んでいます。

## ファイル一覧

| ファイル | 用途 |
|---|---|
| `seihon.svg` | 横組みロックアップ（ライト背景用） |
| `seihon-dark.svg` | 横組みロックアップ（ダーク背景用） |
| `seihon-mono-black.svg` | 横組みロックアップ（単色・暗色） |
| `seihon-mono-white.svg` | 横組みロックアップ（単色・明色） |
| `seihon-symbol.svg` | シンボル単体（ライト背景用） |
| `seihon-symbol-dark.svg` | シンボル単体（ダーク背景用） |
| `seihon-symbol-mono-black.svg` | シンボル単体（単色・暗色） |
| `seihon-symbol-mono-white.svg` | シンボル単体（単色・明色） |
| `seihon.logo.js` | `logo-lab` 用の幾何学作図ソース |
| `build/build_seihon_logo.py` | `seihon.logo.js` と `Orbitron[wght].ttf` から横組みSVG一式を再生成するスクリプト |

## 再生成コマンド

```bash
python3 assets/brand/logo/build/build_seihon_logo.py /path/to/Orbitron[wght].ttf
```
