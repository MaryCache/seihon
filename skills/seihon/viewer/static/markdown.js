/* 安全な Markdown サブセット描画器（DOM 生成＋textContent のみ、innerHTML 禁止）。
   生 HTML タグをエスケープし、javascript:/vbscript:/data:text/html リンクを無効化し、
   外部ホスト画像は自動取得せず URL テキスト表示にとどめる（v2-contracts.md §7）。 */

const SAFE_EXTERNAL_SCHEME = /^(?:https?:|mailto:)/i;
const DANGEROUS_SCHEME = /^(?:javascript:|vbscript:|data:)/i;

function isTableSeparator(line) {
  const trimmed = line.trim();
  if (!trimmed.includes("|")) return false;
  const cells = splitTableRow(trimmed);
  return cells.length > 0 && cells.every((c) => /^:?-{3,}:?$/.test(c.trim()));
}

function splitTableRow(line) {
  let s = line.trim();
  if (s.startsWith("|")) s = s.slice(1);
  if (s.endsWith("|")) s = s.slice(0, -1);
  const cells = [];
  let cur = "";
  let escaped = false;
  for (let i = 0; i < s.length; i += 1) {
    const ch = s[i];
    if (escaped) {
      cur += ch;
      escaped = false;
    } else if (ch === "\\") {
      escaped = true;
    } else if (ch === "|") {
      cells.push(cur.trim());
      cur = "";
    } else {
      cur += ch;
    }
  }
  cells.push(cur.trim());
  return cells;
}

function makeSlugger() {
  const counts = new Map();
  return (title, lineNo) => {
    // Python 側 doc_types.make_heading_slug と同一の NFKC 規則で一致させる
    const base =
      String(title || "")
        .normalize("NFKC")
        .toLowerCase()
        .replace(/[^a-z0-9\u3040-\u30ff\u3400-\u9fff-]+/g, "-")
        .replace(/^-+|-+$/g, "") || `h-${lineNo}`;
    const n = counts.get(base) || 0;
    counts.set(base, n + 1);
    return n === 0 ? base : `${base}-${n}`;
  };
}

/**
 * 入れ子括弧・山括弧 `<...>`・任意タイトル部を考慮して Markdown リンク宛先を抽出する。
 */
function parseBalancedDest(text, openParenIdx) {
  const n = text.length;
  let i = openParenIdx + 1;
  while (i < n && (text[i] === " " || text[i] === "\t")) i += 1;
  if (i >= n) return null;

  if (text[i] === "<") {
    const end = text.indexOf(">", i + 1);
    if (end === -1) return null;
    const dest = text.slice(i + 1, end).trim();
    const closeParen = text.indexOf(")", end + 1);
    if (closeParen === -1) return null;
    return { dest, nextIdx: closeParen + 1 };
  }

  let depth = 0;
  let dest = "";
  while (i < n) {
    const ch = text[i];
    if (ch === "\\" && i + 1 < n) {
      dest += text[i + 1];
      i += 2;
      continue;
    }
    if (ch === "(") {
      depth += 1;
      dest += ch;
      i += 1;
      continue;
    }
    if (ch === ")") {
      if (depth === 0) {
        return { dest: dest.trim(), nextIdx: i + 1 };
      }
      depth -= 1;
      dest += ch;
      i += 1;
      continue;
    }
    if ((ch === " " || ch === "\t") && depth === 0) {
      // タイトル部を飛ばして閉じ括弧へ進める
      let j = i;
      while (j < n && text[j] !== ")") j += 1;
      if (j >= n) return null;
      return { dest: dest.trim(), nextIdx: j + 1 };
    }
    dest += ch;
    i += 1;
  }
  return null;
}

/**
 * インライン要素（コード・画像・リンク・強調・打消し）を安全に DOM へ追加する。
 */
function appendInline(parent, text, ctx) {
  const n = text.length;
  let i = 0;
  let buf = "";

  const flush = () => {
    if (buf) {
      parent.appendChild(document.createTextNode(buf));
      buf = "";
    }
  };

  while (i < n) {
    const ch = text[i];

    // インラインコード（`...`）
    if (ch === "`") {
      let ticks = 1;
      while (i + ticks < n && text[i + ticks] === "`") ticks += 1;
      const delim = "`".repeat(ticks);
      const close = text.indexOf(delim, i + ticks);
      if (close !== -1) {
        flush();
        const code = document.createElement("code");
        code.textContent = text.slice(i + ticks, close);
        parent.appendChild(code);
        i = close + ticks;
        continue;
      }
    }

    // 画像 ![alt](dest) またはリンク [label](dest)
    const isImg = ch === "!" && i + 1 < n && text[i + 1] === "[";
    if (isImg || ch === "[") {
      const bStart = isImg ? i + 1 : i;
      const bEnd = text.indexOf("]", bStart + 1);
      if (bEnd !== -1 && bEnd + 1 < n && text[bEnd + 1] === "(") {
        const parsed = parseBalancedDest(text, bEnd + 1);
        if (parsed && parsed.dest) {
          flush();
          const label = text.slice(bStart + 1, bEnd);
          parent.appendChild(
            isImg ? renderImageNode(label, parsed.dest, ctx) : renderLinkNode(label, parsed.dest, ctx)
          );
          i = parsed.nextIdx;
          continue;
        }
      }
    }

    // 太字 **...**
    if (ch === "*" && text[i + 1] === "*") {
      const close = text.indexOf("**", i + 2);
      if (close !== -1 && close > i + 2) {
        flush();
        const strong = document.createElement("strong");
        appendInline(strong, text.slice(i + 2, close), ctx);
        parent.appendChild(strong);
        i = close + 2;
        continue;
      }
    }

    // 打消し ~~...~~
    if (ch === "~" && text[i + 1] === "~") {
      const close = text.indexOf("~~", i + 2);
      if (close !== -1 && close > i + 2) {
        flush();
        const del = document.createElement("del");
        appendInline(del, text.slice(i + 2, close), ctx);
        parent.appendChild(del);
        i = close + 2;
        continue;
      }
    }

    // 斜体 *...*
    if (ch === "*" && text[i + 1] !== "*") {
      const close = text.indexOf("*", i + 1);
      if (close !== -1 && close > i + 1) {
        flush();
        const em = document.createElement("em");
        appendInline(em, text.slice(i + 1, close), ctx);
        parent.appendChild(em);
        i = close + 1;
        continue;
      }
    }

    buf += ch;
    i += 1;
  }

  flush();
}

function _ownString(map, key) {
  if (!map || typeof map !== "object") return null;
  if (!Object.prototype.hasOwnProperty.call(map, key)) return null;
  const val = map[key];
  return typeof val === "string" ? val : null;
}

function renderImageNode(alt, rawDest, ctx) {
  const assetUrl = _ownString(ctx.assetsMap, rawDest);
  if (assetUrl && assetUrl.startsWith("/api/projects/")) {
    const figure = document.createElement("figure");
    figure.className = "md-figure";
    const img = document.createElement("img");
    img.src = assetUrl;
    img.alt = alt;
    img.loading = "lazy";
    figure.appendChild(img);
    if (alt) {
      const cap = document.createElement("figcaption");
      cap.textContent = alt;
      figure.appendChild(cap);
    }
    return figure;
  }

  // 外部ホスト画像や未解決画像は外部取得せず URL テキストのみ安全表示する
  const box = document.createElement("span");
  box.className = "md-ext-image";
  const tag = document.createElement("span");
  tag.className = "md-ext-image-tag";
  tag.textContent = "外部・未解決画像（読込抑止）";
  const url = document.createElement("code");
  url.className = "md-ext-image-url";
  url.textContent = alt ? `${alt} — ${rawDest}` : rawDest;
  box.append(tag, url);
  return box;
}

function renderLinkNode(label, rawDest, ctx) {
  const trimmed = rawDest.trim();

  // 同一プロジェクト内の文書リンク（不透明 docId で遷移）
  const targetDocId = _ownString(ctx.docLinksMap, trimmed);
  if (targetDocId) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "md-doc-link";
    btn.textContent = label;
    btn.addEventListener("click", () => {
      if (typeof ctx.onOpenDoc === "function") {
        ctx.onOpenDoc(targetDocId);
      }
    });
    return btn;
  }

  // 文書内見出しアンカー
  if (trimmed.startsWith("#")) {
    const a = document.createElement("a");
    a.className = "md-link";
    a.href = `#h-${trimmed.slice(1)}`;
    a.textContent = label;
    return a;
  }

  // 制御文字・空白を除去して難読化スキーム（java\tscript: 等）も確実に遮断する
  const schemeProbe = trimmed.replace(/[\u0000-\u0020]+/g, "");
  if (DANGEROUS_SCHEME.test(schemeProbe) || !SAFE_EXTERNAL_SCHEME.test(schemeProbe)) {
    const span = document.createElement("span");
    span.className = "md-blocked-link";
    span.textContent = `${label} (${trimmed})`;
    return span;
  }

  const a = document.createElement("a");
  a.className = "md-link";
  a.href = trimmed;
  a.target = "_blank";
  a.rel = "noopener noreferrer";
  a.textContent = label;
  return a;
}

/**
 * Markdown 文字列を DOM フラグメントへ変換する。
 */
export function renderMarkdown(markdown, options = {}) {
  const frag = document.createDocumentFragment();
  const ctx = {
    assetsMap: options.assetsMap || {},
    docLinksMap: options.docLinksMap || {},
    onOpenDoc: options.onOpenDoc || null,
  };
  const lines = String(markdown || "").replace(/\r\n?/g, "\n").split("\n");
  const slugger = makeSlugger();

  let i = 0;
  // 先頭 YAML frontmatter を簡潔なメタ枠に退避（見出し判定と整合）
  if (lines[0] && lines[0].trim() === "---") {
    let end = -1;
    for (let j = 1; j < Math.min(lines.length, 40); j += 1) {
      if (lines[j].trim() === "---") {
        end = j;
        break;
      }
    }
    if (end > 0) {
      i = end + 1;
    }
  }

  while (i < lines.length) {
    const line = lines[i];

    // 空行
    if (!line.trim()) {
      i += 1;
      continue;
    }

    // コードフェンス
    const fenceMatch = line.match(/^[ \t]{0,3}(`{3,}|~{3,})(.*)$/);
    if (fenceMatch) {
      const marker = fenceMatch[1];
      const lang = fenceMatch[2].trim();
      const codeLines = [];
      i += 1;
      while (i < lines.length) {
        const closeMatch = lines[i].match(/^[ \t]{0,3}(`{3,}|~{3,})[ \t]*$/);
        if (closeMatch && closeMatch[1][0] === marker[0] && closeMatch[1].length >= marker.length) {
          i += 1;
          break;
        }
        codeLines.push(lines[i]);
        i += 1;
      }
      const wrap = document.createElement("div");
      wrap.className = "md-codeblock";
      if (lang) {
        const head = document.createElement("div");
        head.className = "md-code-lang";
        head.textContent = lang;
        wrap.appendChild(head);
      }
      const pre = document.createElement("pre");
      const code = document.createElement("code");
      code.textContent = codeLines.join("\n");
      pre.appendChild(code);
      wrap.appendChild(pre);
      frag.appendChild(wrap);
      continue;
    }

    // 見出し
    const hMatch = line.match(/^[ \t]{0,3}(#{1,6})[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$/);
    if (hMatch) {
      const level = hMatch[1].length;
      const text = hMatch[2].trim();
      const el = document.createElement(`h${level}`);
      el.id = `h-${slugger(text, i + 1)}`;
      appendInline(el, text, ctx);
      frag.appendChild(el);
      i += 1;
      continue;
    }

    // 水平線
    if (/^[ \t]{0,3}(?:[-*_][ \t]*){3,}$/.test(line)) {
      frag.appendChild(document.createElement("hr"));
      i += 1;
      continue;
    }

    // 引用ブロック
    if (/^[ \t]{0,3}>/.test(line)) {
      const qLines = [];
      while (i < lines.length && /^[ \t]{0,3}>/.test(lines[i])) {
        qLines.push(lines[i].replace(/^[ \t]{0,3}>[ \t]?/, ""));
        i += 1;
      }
      const bq = document.createElement("blockquote");
      bq.appendChild(renderMarkdown(qLines.join("\n"), options));
      frag.appendChild(bq);
      continue;
    }

    // GFM テーブル
    if (line.includes("|") && i + 1 < lines.length && isTableSeparator(lines[i + 1])) {
      const headerCells = splitTableRow(line);
      i += 2;
      const bodyRows = [];
      while (i < lines.length && lines[i].trim() && lines[i].includes("|")) {
        bodyRows.push(splitTableRow(lines[i]));
        i += 1;
      }
      const wrap = document.createElement("div");
      wrap.className = "md-table-wrap";
      const table = document.createElement("table");
      table.className = "md-table";
      const thead = document.createElement("thead");
      const trh = document.createElement("tr");
      for (const cell of headerCells) {
        const th = document.createElement("th");
        appendInline(th, cell, ctx);
        trh.appendChild(th);
      }
      thead.appendChild(trh);
      table.appendChild(thead);
      const tbody = document.createElement("tbody");
      for (const row of bodyRows) {
        const tr = document.createElement("tr");
        for (let c = 0; c < headerCells.length; c += 1) {
          const td = document.createElement("td");
          appendInline(td, row[c] || "", ctx);
          tr.appendChild(td);
        }
        tbody.appendChild(tr);
      }
      table.appendChild(tbody);
      wrap.appendChild(table);
      frag.appendChild(wrap);
      continue;
    }

    // リスト（順不同・順序付き）
    const ulMatch = line.match(/^[ \t]*[-+*][ \t]+(.*)$/);
    const olMatch = line.match(/^[ \t]*\d+[.)][ \t]+(.*)$/);
    if (ulMatch || olMatch) {
      const isOrdered = Boolean(olMatch);
      const listEl = document.createElement(isOrdered ? "ol" : "ul");
      const itemRe = isOrdered ? /^[ \t]*\d+[.)][ \t]+(.*)$/ : /^[ \t]*[-+*][ \t]+(.*)$/;
      while (i < lines.length) {
        const m = lines[i].match(itemRe);
        if (!m) break;
        const li = document.createElement("li");
        appendInline(li, m[1], ctx);
        listEl.appendChild(li);
        i += 1;
      }
      frag.appendChild(listEl);
      continue;
    }

    // 通常段落
    const pLines = [];
    while (
      i < lines.length &&
      lines[i].trim() &&
      !/^[ \t]{0,3}(?:`{3,}|~{3,}|#{1,6}[ \t]|>|[-+*][ \t]|\d+[.)][ \t])/.test(lines[i]) &&
      !(lines[i].includes("|") && i + 1 < lines.length && isTableSeparator(lines[i + 1]))
    ) {
      pLines.push(lines[i].trim());
      i += 1;
    }
    const p = document.createElement("p");
    appendInline(p, pLines.join(" "), ctx);
    frag.appendChild(p);
  }

  return frag;
}
