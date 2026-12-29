/* 21種 doc_type 24×24 ソリッド幾何学アイコン（2軸合成）＋ UI ユーティリティアイコン＋ブランドロゴ。
   全要素を createElementNS で構築し、innerHTML を使わない。最小塗り幅 2px 相当・単色 currentColor。 */

const SVG_NS = "http://www.w3.org/2000/svg";

// 軸1: 手法別外枠シルエット（24×24 整数グリッド・辺幅 2px）
const FRAME_WATERFALL = "M2 2H22V22H2ZM4 4V20H20V4Z";
const FRAME_AGILE = "M2 2H17L22 7V22H7L2 17ZM4 4V16.17L7.83 20H20V7.83L16.17 4Z";
const FRAME_COMMON =
  "M2 2H9V4H4V9H2ZM15 2H22V9H20V4H15ZM2 15H4V20H9V22H2ZM20 15H22V22H15V20H20Z";
// 未分類 Markdown は Common の四隅開放括弧と衝突しない閉じた最小直角フレーム（3..21）
const FRAME_UNKNOWN = "M3 3H21V21H3ZM5 5V19H19V5Z";

// 軸2: 全21種 doc_type 固有の内部構造グリフ（6..18 の安全域・塗り図形のみ）
export const DOC_TYPE_ICONS = {
  // Waterfall（13種）
  srs: {
    frame: FRAME_WATERFALL,
    glyph: "M6 6.5H8V9H6ZM9.5 6.5H18V9H9.5ZM6 10.75H8V13.25H6ZM9.5 10.75H16V13.25H9.5ZM6 15H8V17.5H6ZM9.5 15H14V17.5H9.5Z",
  },
  "data-design": {
    frame: FRAME_WATERFALL,
    glyph: "M6 7H11V17H6ZM13 7H18V17H13ZM11 11H13V13H11Z",
  },
  "external-design": {
    frame: FRAME_WATERFALL,
    glyph: "M6 7H10V17H6ZM10 11H15V8.5L18.5 12L15 15.5V13H10Z",
  },
  "architecture-design": {
    frame: FRAME_WATERFALL,
    glyph: "M6 6.5H18V9H6ZM6 10.75H18V13.25H6ZM6 15H18V17.5H6Z",
  },
  "nonfunctional-design": {
    frame: FRAME_WATERFALL,
    glyph: "M6 13H9V18H6ZM10.5 10H13.5V18H10.5ZM15 6.5H18V18H15Z",
  },
  "operations-design": {
    frame: FRAME_WATERFALL,
    glyph: "M6 9H14V7L18 10L14 13V11H6ZM18 15H10V17L6 14L10 11V13H18Z",
  },
  "detailed-design-data": {
    frame: FRAME_WATERFALL,
    glyph: "M6 6.5H11V11H6ZM13 6.5H18V11H13ZM6 13H11V17.5H6ZM13 13H18V17.5H13Z",
  },
  "detailed-design-process": {
    frame: FRAME_WATERFALL,
    glyph: "M10 6H14V9H10ZM11 9H13V12H11ZM7 11H17V13H7ZM6 13H10V17.5H6ZM14 13H18V17.5H14Z",
  },
  "test-strategy": {
    frame: FRAME_WATERFALL,
    glyph: "M6 6H18V18H6ZM8 8V16H16V8ZM10.5 10.5H13.5V13.5H10.5Z",
  },
  "test-plan": {
    frame: FRAME_WATERFALL,
    glyph: "M6 6.5H9V17.5H6ZM10.5 6.5H13.5V14.5H10.5ZM15 6.5H18V11.5H15Z",
  },
  "test-design-spec": {
    frame: FRAME_WATERFALL,
    glyph: "M6 6.5H11V11.5H6ZM13 12.5H18V17.5H13ZM14 7.5H17V10.5H14ZM7 13.5H10V16.5H7Z",
  },
  "test-case-spec": {
    frame: FRAME_WATERFALL,
    glyph: "M6 7.5H14V9.5H6ZM15 7.5H18V9.5H15ZM6 14.5H9V16.5H6ZM10 14.5H18V16.5H10ZM11 11H13V13H11Z",
  },
  "test-procedure-spec": {
    frame: FRAME_WATERFALL,
    glyph: "M6 6.5H11V9H6ZM9 10.75H15V13.25H9ZM12 15H18V17.5H12Z",
  },

  // Agile（6種）
  "user-story": {
    frame: FRAME_AGILE,
    glyph: "M10 6.5H14V10.5H10ZM7 12.5H17V17.5H7Z",
  },
  "acceptance-criteria": {
    frame: FRAME_AGILE,
    glyph: "M6.8 12.3L8.5 10.6L10.9 13L15.7 8.2L17.4 9.9L10.9 16.4Z",
  },
  "design-doc": {
    frame: FRAME_AGILE,
    glyph: "M6.5 7H10V17H6.5ZM12 7H17.5V11H12ZM12 13H17.5V17H12Z",
  },
  adr: {
    frame: FRAME_AGILE,
    glyph: "M6 6.5H10.5V10.5H6ZM13.5 6.5H18V10.5H13.5ZM10.5 10H13.5V18H10.5ZM7 10H11V13H7Z",
  },
  rfc: {
    frame: FRAME_AGILE,
    glyph: "M6.5 7H17.5V14.5H12L9 17.5V14.5H6.5Z",
  },
  "pr-faq": {
    frame: FRAME_AGILE,
    glyph: "M6.5 10H10.5L15.5 7V17L10.5 14H6.5ZM16.5 9.5H18.5V14.5H16.5Z",
  },

  // Common（2種）
  "implementation-plan": {
    frame: FRAME_COMMON,
    glyph: "M6 14H10V18H6ZM10 10H14V18H10ZM14 6H18V18H14Z",
  },
  glossary: {
    frame: FRAME_COMMON,
    glyph: "M6 7H18V9.5H6ZM8 11.25H16V13.25H8ZM6 15H18V17.5H6Z",
  },

  // 未分類フォールバック（最小直角フレーム＋中央 2×2 ドット）
  unknown: {
    frame: FRAME_UNKNOWN,
    glyph: "M7.5 7.5H11V11H7.5ZM13 7.5H16.5V11H13ZM7.5 13H11V16.5H7.5ZM13 13H16.5V16.5H13Z",
  },
};

export const UI_ICONS = {
  projects: "M3 3H10V10H3ZM14 3H21V10H14ZM3 14H10V21H3ZM14 14H21V21H14Z",
  active: "M3 4H21V7H3ZM3 10.5H16V13.5H3ZM3 17H21V20H3Z",
  history:
    "M12 3A9 9 0 1 1 4.2 16.5L6 15.4A7 7 0 1 0 12 5V8L7.5 4.5L12 1ZM11 8H13V12.5L16 14.3L15 16L11 13.5Z",
  "theme-dark": "M14.5 3.2A9 9 0 1 0 20.8 14.5A7.2 7.2 0 0 1 14.5 3.2Z",
  "theme-light":
    "M11 2H13V5H11ZM11 19H13V22H11ZM2 11H5V13H2ZM19 11H22V13H19ZM4.9 6.3L6.3 4.9L8.4 7L7 8.4ZM15.6 17L17 15.6L19.1 17.7L17.7 19.1ZM17 4.9L19.1 7L17.7 8.4L15.6 6.3ZM4.9 17.7L7 15.6L8.4 17L6.3 19.1ZM8 12A4 4 0 1 1 16 12A4 4 0 1 1 8 12Z",
  "panel-toggle": "M3 4H21V20H3ZM5 6V18H13V6ZM15 6V18H19V6Z",
  refresh:
    "M12 4A8 8 0 0 1 19.5 9.2L17.6 10A6 6 0 1 0 17.4 14.8L19.2 15.8A8 8 0 1 1 12 4ZM19.5 4V10H13.5L15.6 7.9Z",
  search:
    "M10.5 4A6.5 6.5 0 1 0 14.4 15.7L18.6 19.9L20 18.5L15.8 14.3A6.5 6.5 0 0 0 10.5 4ZM10.5 6A4.5 4.5 0 1 1 10.5 15A4.5 4.5 0 1 1 10.5 6Z",
  folder: "M3 5H10L12 7.5H21V19H3ZM5 9.5V17H19V9.5Z",
  chevron: "M9 6L15 12L9 18L7.5 16.5L12 12L7.5 7.5Z",
  close: "M6.4 5L12 10.6L17.6 5L19 6.4L13.4 12L19 17.6L17.6 19L12 13.4L6.4 19L5 17.6L10.6 12L5 6.4Z",
  code: "M8.6 7.4L4 12L8.6 16.6L10 15.2L6.8 12L10 8.8ZM15.4 7.4L14 8.8L17.2 12L14 15.2L15.4 16.6L20 12Z",
  warning: "M12 3L22 20H2ZM11 9V14H13V9ZM11 15.5V17.5H13V15.5Z",
  check: "M5 12.5L9.5 17L19 7.5L17.5 6L9.5 14L6.5 11Z",
};

function createSvgEl(tag, attrs = {}) {
  const el = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) {
    el.setAttribute(k, String(v));
  }
  return el;
}

/**
 * 21種 doc_type の24×24ソリッド幾何学 SVG 要素を生成する。
 */
export function createDocTypeIcon(docType, className = "ic doc-ic") {
  const spec = DOC_TYPE_ICONS[docType] || DOC_TYPE_ICONS.unknown;
  const svg = createSvgEl("svg", {
    viewBox: "0 0 24 24",
    width: "20",
    height: "20",
    class: className,
    "aria-hidden": "true",
    focusable: "false",
  });
  svg.appendChild(createSvgEl("path", { d: spec.frame, fill: "currentColor", "fill-rule": "evenodd" }));
  svg.appendChild(createSvgEl("path", { d: spec.glyph, fill: "currentColor", "fill-rule": "evenodd" }));
  return svg;
}

/**
 * UI ユーティリティ用の24×24ソリッド SVG 要素を生成する。
 */
export function createUiIcon(name, className = "ic") {
  const d = UI_ICONS[name] || UI_ICONS.active;
  const svg = createSvgEl("svg", {
    viewBox: "0 0 24 24",
    width: "20",
    height: "20",
    class: className,
    "aria-hidden": "true",
    focusable: "false",
  });
  svg.appendChild(createSvgEl("path", { d, fill: "currentColor", "fill-rule": "evenodd" }));
  return svg;
}

/**
 * 公式 seihon ブランド横組み SVG（assets/brand/logo/seihon.svg と同一幾何・色変数追従）を生成する。
 */
export function createBrandLogo() {
  const svg = createSvgEl("svg", {
    viewBox: "0 0 265.73 70.00",
    width: "148",
    height: "39",
    class: "brand-logo",
    role: "img",
    "aria-label": "seihon",
  });
  const sym = createSvgEl("g", { transform: "translate(4.00 4.00) scale(0.6200)" });
  sym.appendChild(
    createSvgEl("path", {
      class: "logo-frame",
      d: "M4 24.83 L58.8 24.83 L58.8 37.5 L4 37.5 Z M41.2 62.5 L96 62.5 L96 75.17 L41.2 75.17 Z M24.3 41.2 L37.5 41.2 L37.5 75.17 L24.3 75.17 Z M62.5 24.83 L75.7 24.83 L75.7 58.8 L62.5 58.8 Z M24.3 4 L37.5 4 L37.5 21.13 L24.3 21.13 Z M62.5 78.87 L75.7 78.87 L75.7 96 L62.5 96 Z",
    })
  );
  sym.appendChild(
    createSvgEl("path", {
      class: "logo-datum",
      d: "M41.2 41.2 L58.8 41.2 L58.8 58.8 L41.2 58.8 Z",
    })
  );
  svg.appendChild(sym);

  const wm = createSvgEl("g", { class: "logo-frame" });
  const letters = [
    [
      "M193 0Q153.625 0 120.8125 20.0Q88 40 68.0 72.8125Q48 105.625 48 145V174H201V153H483V213H193Q153.625 213 120.8125 233.0Q88 253 68.0 285.8125Q48 318.625 48 358V435Q48 474.375 68.0 507.1875Q88 540 120.8125 560.0Q153.625 580 193 580H491Q531.4943820224719 580 564.2471910112359 560.0Q597 540 617.0 507.1875Q637 474.375 637 435V406H483V427H201V367H491Q531.4943820224719 367 564.2471910112359 347.0Q597 327 617.0 294.1875Q637 261.375 637 222V145Q637 105.625 617.0 72.8125Q597 40 564.2471910112359 20.0Q531.4943820224719 0 491 0H193Z",
      "translate(83.70 53.48) scale(0.048000 -0.048000)",
    ],
    [
      "M196 0Q156.625 0 123.8125 20.0Q91 40 71.0 72.8125Q51 105.625 51 145V435Q51 474.375 71.0 507.1875Q91 540 123.8125 560.0Q156.625 580 196 580H494Q534.4098360655738 580 567.094262295082 560.125Q599.7786885245902 540.25 619.389344262295 507.125Q639 474 639 435V213H204V153H639V0H196ZM204 347H486V427H204Z",
      "translate(117.58 53.48) scale(0.048000 -0.048000)",
    ],
    ["M52 0V580H205V0ZM52 616V770H205V616Z", "translate(151.76 53.48) scale(0.048000 -0.048000)"],
    [
      "M54 0V770H207V580H497Q536.375 580 569.1875 560.0Q602 540 622.0 507.1875Q642 474.375 642 435V0H489V427H207V0Z",
      "translate(163.71 53.48) scale(0.048000 -0.048000)",
    ],
    [
      "M196 0Q156.625 0 123.8125 20.0Q91 40 71.0 72.8125Q51 105.625 51 145V435Q51 474.375 71.0 507.1875Q91 540 123.8125 560.0Q156.625 580 196 580H494Q534.4098360655738 580 567.094262295082 560.125Q599.7786885245902 540.25 619.389344262295 507.125Q639 474 639 435V145Q639 105.625 619.5 72.8125Q600 40 567.2471910112359 20.0Q534.4943820224719 0 494 0H196ZM204 153H486V427H204Z",
      "translate(196.74 53.48) scale(0.048000 -0.048000)",
    ],
    [
      "M54 0V580H497Q536.75 580 569.875 560.0Q603 540 622.5 507.1875Q642 474.375 642 435V0H489V427H207V0Z",
      "translate(230.91 53.48) scale(0.048000 -0.048000)",
    ],
  ];
  for (const [d, transform] of letters) {
    wm.appendChild(createSvgEl("path", { d, transform }));
  }
  svg.appendChild(wm);
  return svg;
}
