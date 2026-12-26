#!/usr/bin/env python3
"""seihon（正本）の横組みロックアップ SVG 一式を幾何学作図＋Orbitron 900 アウトラインで生成する。

使い方:
  python3 build_seihon_logo.py /path/to/Orbitron[wght].ttf [/path/to/geom.js]
  （第2引数を省略した場合は環境変数 LOGO_LAB_GEOM_JS を参照する）
"""
import json
import os
import subprocess
import sys
from pathlib import Path

from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import instantiateVariableFont


def build_symbol_paths(logo_js: Path, geom_js: Path):
    """logo-lab の seihon.logo.js を Node.js で評価し、正確なシンボル SVG パスを取得する。"""
    code = (
        f"import * as g from {json.dumps(str(geom_js))};"
        f"import mod from {json.dumps(str(logo_js))};"
        "const p = Object.fromEntries(Object.entries(mod.params).map(([k, v]) => [k, v.value]));"
        "const out = mod.build(p, g);"
        "console.log(JSON.stringify({layers: out.layers, themes: mod.themes}));"
    )
    proc = subprocess.run(["node", "--input-type=module", "-e", code], capture_output=True, text=True, check=True)
    return json.loads(proc.stdout)


def extract_wordmark_path(font_path: Path, text: str, weight: int = 900, font_size: float = 48.0, tracking_em: float = 0.02):
    """可変フォントの指定ウェイトから文字列の SVG パスとバウンディングボックスを抽出する。"""
    tt = TTFont(str(font_path))
    if "fvar" in tt:
        tt = instantiateVariableFont(tt, {"wght": weight})
    upm = tt["head"].unitsPerEm
    scale = font_size / upm
    cmap = tt.getBestCmap()
    gset = tt.getGlyphSet()
    hmtx = tt["hmtx"].metrics
    tracking_units = tracking_em * upm

    cursor_x = 0.0
    svg_cmds = []
    min_x = float("inf")
    min_y = float("inf")
    max_x = float("-inf")
    max_y = float("-inf")

    for idx, ch in enumerate(text):
        gname = cmap[ord(ch)]
        glyph = gset[gname]
        bpen = BoundsPen(gset)
        glyph.draw(bpen)
        if bpen.bounds is not None:
            bx0, by0, bx1, by1 = bpen.bounds
            min_x = min(min_x, cursor_x + bx0)
            max_x = max(max_x, cursor_x + bx1)
            # SVG は Y 下向きのためフォント座標の Y を反転する
            min_y = min(min_y, -by1)
            max_y = max(max_y, -by0)

        pen = SVGPathPen(gset)
        glyph.draw(pen)
        raw_d = pen.getCommands()
        if raw_d:
            svg_cmds.append((cursor_x * scale, raw_d))

        adv, _ = hmtx[gname]
        cursor_x += adv + (tracking_units if idx < len(text) - 1 else 0.0)

    return {
        "scale": scale,
        "glyphs": svg_cmds,
        "bbox": (min_x * scale, min_y * scale, max_x * scale, max_y * scale),
    }


def make_lockup_svg(symbol_layers, wm, main_color: str, accent_color: str):
    """シンボル（62px相当）＋空白（20px）＋ワードマーク（Orbitron 900・48px相当）を1つの SVG に組む。"""
    sym_size = 62.0
    gap = 20.0
    pad_x = 4.0
    pad_y = 4.0

    bx0, by0, bx1, by1 = wm["bbox"]
    wm_w = bx1 - bx0
    wm_h = by1 - by0

    total_h = sym_size + pad_y * 2
    sym_x = pad_x
    sym_y = pad_y
    wm_x = sym_x + sym_size + gap - bx0
    # シンボルの幾何中心とワードマークの視覚中心を揃える
    wm_y = (total_h / 2.0) - (by0 + by1) / 2.0
    total_w = sym_x + sym_size + gap + wm_w + pad_x

    sym_scale = sym_size / 100.0
    s = wm["scale"]
    glyph_els = []
    for gx, d in wm["glyphs"]:
        tx = wm_x + gx
        glyph_els.append(
            f'    <path d="{d}" transform="translate({tx:.2f} {wm_y:.2f}) scale({s:.6f} {-s:.6f})"/>'
        )

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {total_w:.2f} {total_h:.2f}" '
        f'width="{round(total_w)}" height="{round(total_h)}" role="img" aria-label="seihon">\n'
        f'  <g id="symbol" transform="translate({sym_x:.2f} {sym_y:.2f}) scale({sym_scale:.4f})">\n'
        f'    <path id="frame" fill="{main_color}" d="{symbol_layers[0]["d"]}"/>\n'
        f'    <path id="datum" fill="{accent_color}" d="{symbol_layers[1]["d"]}"/>\n'
        f'  </g>\n'
        f'  <g id="wordmark" fill="{main_color}">\n'
        + "\n".join(glyph_els)
        + "\n  </g>\n"
        "</svg>\n"
    )


def main():
    if len(sys.argv) not in (2, 3):
        print("usage: build_seihon_logo.py <path/to/Orbitron[wght].ttf> [path/to/geom.js]", file=sys.stderr)
        sys.exit(2)
    font_path = Path(sys.argv[1])
    geom_arg = sys.argv[2] if len(sys.argv) == 3 else os.environ.get("LOGO_LAB_GEOM_JS", "")
    if not geom_arg:
        print("error: geom.js のパスを第2引数か環境変数 LOGO_LAB_GEOM_JS で指定してください", file=sys.stderr)
        sys.exit(2)
    logo_dir = Path(__file__).resolve().parent.parent
    geom_js = Path(geom_arg)
    logo_js = logo_dir / "seihon.logo.js"

    sym = build_symbol_paths(logo_js, geom_js)
    wm = extract_wordmark_path(font_path, "seihon", weight=900, font_size=48.0, tracking_em=0.02)

    themes = sym["themes"]
    outputs = {
        "seihon.svg": (themes["light"]["main"], themes["light"]["accent"]),
        "seihon-dark.svg": (themes["dark"]["main"], themes["dark"]["accent"]),
        "seihon-mono-black.svg": ("#161B26", "#161B26"),
        "seihon-mono-white.svg": ("#E2E7F0", "#E2E7F0"),
    }
    for name, (mc, ac) in outputs.items():
        svg = make_lockup_svg(sym["layers"], wm, mc, ac)
        (logo_dir / name).write_text(svg, encoding="utf-8")
        print(f"wrote {logo_dir / name} ({len(svg)} bytes)")


if __name__ == "__main__":
    main()
