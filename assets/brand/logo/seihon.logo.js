// seihon（正本）のシンボル（直交2軸と中央データム）の作図ファイル。
// logo-lab（~/design-library/tools/logo-lab/）で開き、つまみで詰める。
// 元にしたのは assets/brand/logo/raw/seihon-rough-3.jpg（案3）で、16px縮小でも
// すき間が1px以上空く比率（gap=6.5）を初期値にしている。

const seihonSymbol = {
	name: 'seihon-symbol',
	title: 'seihon シンボル（直交2軸とデータム）',

	params: {
		// ── 形
		size: { label: '全体の大きさ', group: '形', min: 70, max: 96, step: 0.5, value: 92 },
		datum: { label: '中央データム', group: '形', min: 10, max: 24, step: 0.2, value: 17.6 },
		stroke: { label: '棒の太さ', group: '形', min: 8, max: 18, step: 0.2, value: 13.2 },
		// 元絵（案3）の締まった比率。ファビコン（16px）対象外のため 32px で 1px 以上を基準にする
		gap: { label: 'すき間', group: '形', min: 2, max: 10, step: 0.1, value: 3.7 },

		// ── 視覚補正（knowledge/logo/geometry.md 2章）
		barCorrection: { label: '横棒の細め（倍）', group: '視覚補正', min: 0.88, max: 1, step: 0.005, value: 0.96 },
		opticalLift: { label: '光学的中心（%）', group: '視覚補正', min: -3, max: 3, step: 0.1, value: 0 },

		// ── ロックアップ
		lockupSize: { label: 'シンボルの大きさ（px）', group: 'ロックアップ', min: 20, max: 56, step: 1, value: 36 },
		lockupGap: { label: '文字との間（px）', group: 'ロックアップ', min: 4, max: 24, step: 1, value: 12 },
	},

	// DESIGN.md の OKLCH 基準色（純白・純黒を避けたインク色＋1点差し色）
	themes: {
		dark: { bg: '#0E131E', main: '#E2E7F0', accent: '#4EA8DE' },
		light: { bg: '#F7F8FA', main: '#161B26', accent: '#0E6BA8' },
	},

	lockup: {
		panelBg: '#F7F8FA',
		width: 240,
		paddingLeft: 16,
		kick: 'DOC STANDARDS',
		font: "'Space Grotesk', 'Inter', sans-serif",
		fontSize: 30,
		fontWeight: 700,
		skewDeg: 0,
		parts: [{ text: 'seihon', style: 'fill' }],
	},

	/**
	 * 値 p からシンボルを作図する。座標は 0〜100 の正方形、180°点対称。
	 */
	build(p, g) {
		const lift = -(p.opticalLift / 100) * p.size;
		const cx = 50;
		const cy = 50 + lift;
		const half = p.size / 2;
		const left = cx - half;
		const right = cx + half;
		const top = cy - half;
		const bottom = cy + half;

		const dHalf = p.datum / 2;
		const vStroke = p.stroke;
		const hStroke = p.stroke * p.barCorrection;

		// 左・右の縦棒 X 座標
		const lx1 = cx - dHalf - p.gap;
		const lx0 = lx1 - vStroke;
		const rx0 = cx + dHalf + p.gap;
		const rx1 = rx0 + vStroke;

		// 上・下の横棒 Y 座標
		const ty1 = cy - dHalf - p.gap;
		const ty0 = ty1 - hStroke;
		const by0 = cy + dHalf + p.gap;
		const by1 = by0 + hStroke;

		const rect = (x0, y0, x1, y1) => [
			[x0, y0],
			[x1, y0],
			[x1, y1],
			[x0, y1],
		];

		// 6つの主色パーツ（すべて塗りの矩形・重なりなし）
		const parts = [
			rect(left, ty0, rx0 - p.gap, ty1),      // 上の横棒
			rect(lx1 + p.gap, by0, right, by1),     // 下の横棒（対称）
			rect(lx0, ty1 + p.gap, lx1, by1),       // 左の縦棒
			rect(rx0, ty0, rx1, by0 - p.gap),       // 右の縦棒（対称）
			rect(lx0, top, lx1, ty0 - p.gap),       // 上の突き出し柱
			rect(rx0, by1 + p.gap, rx1, bottom),    // 下の突き出し柱（対称）
		];

		const datumRect = rect(cx - dHalf, cy - dHalf, cx + dHalf, cy + dHalf);
		const stubLen = ty0 - p.gap - top;
		const px32 = (v) => (v * 32) / 100;

		return {
			layers: [
				{ id: 'frame', role: 'main', d: parts.map((pts) => g.polyPath(pts)).join(' ') },
				{ id: 'datum', role: 'accent', d: g.polyPath(datumRect) },
			],
			guides: [
				{ d: `M${g.fmt(cx)} 0 V100 M0 ${g.fmt(cy)} H100`, label: '中心軸' },
				{ d: g.polyPath(rect(left, top, right, bottom)), label: '外接枠' },
			],
			checks: [
				{
					label: '棒の太さ @32px',
					value: `${px32(Math.min(vStroke, hStroke)).toFixed(2)}px`,
					ok: px32(Math.min(vStroke, hStroke)) >= 2,
				},
				{
					label: 'すき間 @32px',
					value: `${px32(p.gap).toFixed(2)}px`,
					ok: px32(p.gap) >= 1,
				},
				{
					label: '中央データム @32px',
					value: `${px32(p.datum).toFixed(2)}px`,
					ok: px32(p.datum) >= 4,
				},
				{
					label: '突き出し柱の長さ @32px',
					value: `${px32(stubLen).toFixed(2)}px`,
					ok: stubLen > 0 && px32(stubLen) >= 3,
				},
			],
		};
	},
};

export default seihonSymbol;
