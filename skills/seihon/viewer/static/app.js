/* seihon v2 専用ローカル閲覧アプリ — Vanilla ES Module エントリ
   全 DOM 構築は createElement + textContent のみ（innerHTML 不使用）。 */

import { createBrandLogo, createDocTypeIcon, createUiIcon } from "./icons.js";
import { renderMarkdown } from "./markdown.js";
import { initHints } from "./hint.js";

const THEME_STORAGE_KEY = "seihon-viewer-theme";

const state = {
  projects: [],
  currentProjectId: null,
  treeData: null,
  currentDocId: null,
  currentDoc: null,
  viewMode: "active", // "active" | "history"
  methodFilter: "all", // "all" | "waterfall" | "agile" | "common"
  searchQuery: "",
  isComposing: false,
  collapsedDirs: new Set(),
  detailClosed: window.innerWidth <= 1080,
  projectReqSeq: 0,
  docReqSeq: 0,
};

const els = {
  brandSlot: document.getElementById("brand-slot"),
  btnProjects: document.getElementById("btn-projects"),
  btnViewActive: document.getElementById("btn-view-active"),
  btnViewHistory: document.getElementById("btn-view-history"),
  btnRefresh: document.getElementById("btn-refresh"),
  btnTheme: document.getElementById("btn-theme"),
  btnDetailToggle: document.getElementById("btn-detail-toggle"),
  btnDetailClose: document.getElementById("btn-detail-close"),
  btnDialogClose: document.getElementById("btn-dialog-close"),
  btnMobileSide: document.getElementById("btn-mobile-side"),
  btnMobileTheme: document.getElementById("btn-mobile-theme"),
  btnMobileDetail: document.getElementById("btn-mobile-detail"),
  mobileTitle: document.getElementById("mobile-title"),
  projectTrigger: document.getElementById("project-trigger"),
  projectName: document.getElementById("project-name"),
  projectCounts: document.getElementById("project-counts"),
  projectChevron: document.getElementById("project-chevron"),
  tabActive: document.getElementById("tab-active"),
  tabHistory: document.getElementById("tab-history"),
  countActive: document.getElementById("count-active"),
  countHistory: document.getElementById("count-history"),
  searchIc: document.getElementById("search-ic"),
  searchInput: document.getElementById("search-input"),
  methodBtns: Array.from(document.querySelectorAll(".method-btn")),
  navList: document.getElementById("nav-list"),
  sideFoot: document.getElementById("side-foot"),
  paper: document.getElementById("paper"),
  docMetaIcon: document.getElementById("doc-meta-icon"),
  docMetaType: document.getElementById("doc-meta-type"),
  docMetaCode: document.getElementById("doc-meta-code"),
  docMetaState: document.getElementById("doc-meta-state"),
  docMetaPath: document.getElementById("doc-meta-path"),
  retiredBanner: document.getElementById("retired-banner"),
  retiredGen: document.getElementById("retired-gen"),
  retiredDate: document.getElementById("retired-date"),
  retiredParentBtn: document.getElementById("retired-parent-btn"),
  retiredReasons: document.getElementById("retired-reasons"),
  docBody: document.getElementById("doc-body"),
  countToc: document.getElementById("count-toc"),
  tocList: document.getElementById("toc-list"),
  countDefs: document.getElementById("count-defs"),
  traceList: document.getElementById("trace-list"),
  secHistoryTitle: document.getElementById("sec-history-title"),
  countDocHistory: document.getElementById("count-doc-history"),
  docHistoryList: document.getElementById("doc-history-list"),
  projectsDialog: document.getElementById("projects-dialog"),
  projectsList: document.getElementById("projects-list"),
  liveStatus: document.getElementById("live-status"),
};

function announce(msg) {
  els.liveStatus.textContent = msg;
}

function normalizeQuery(raw) {
  return String(raw || "")
    .normalize("NFKC")
    .toLowerCase()
    .replace(/[\u30a1-\u30f6]/g, (ch) => String.fromCharCode(ch.charCodeAt(0) - 0x60))
    .trim();
}

function matchesFilter(doc) {
  if (state.methodFilter !== "all" && doc.method !== state.methodFilter) {
    return false;
  }
  const q = normalizeQuery(state.searchQuery);
  if (!q) return true;
  const hay = normalizeQuery(`${doc.title} ${doc.rel_path} ${doc.doc_type} ${doc.doc_type_label}`);
  return q.split(/\s+/).every((tok) => hay.includes(tok));
}

async function fetchJson(url) {
  const res = await fetch(url, { credentials: "same-origin" });
  if (!res.ok) {
    throw new Error(`HTTP ${res.status}`);
  }
  return res.json();
}

function applyTheme(theme) {
  const next = theme === "dark" ? "dark" : "light";
  document.body.dataset.theme = next;
  try {
    localStorage.setItem(THEME_STORAGE_KEY, next);
  } catch {
    // ストレージ無効環境でも閲覧を継続する
  }
  els.btnTheme.textContent = "";
  els.btnTheme.appendChild(createUiIcon(next === "dark" ? "theme-light" : "theme-dark"));
  els.btnTheme.setAttribute("aria-pressed", next === "dark" ? "true" : "false");
}

function applyDetailState() {
  document.body.classList.toggle("detail-closed", state.detailClosed);
  const expanded = state.detailClosed ? "false" : "true";
  els.btnDetailToggle.setAttribute("aria-expanded", expanded);
  els.btnMobileDetail.setAttribute("aria-expanded", expanded);
}

function applyViewMode(mode) {
  state.viewMode = mode === "history" ? "history" : "active";
  document.body.dataset.view = state.viewMode;
  const isActive = state.viewMode === "active";
  els.btnViewActive.setAttribute("aria-current", isActive ? "true" : "false");
  els.btnViewHistory.setAttribute("aria-current", isActive ? "false" : "true");
  els.tabActive.setAttribute("aria-selected", isActive ? "true" : "false");
  els.tabHistory.setAttribute("aria-selected", isActive ? "false" : "true");
  renderSidebarList();
}

function mountStaticIcons() {
  els.brandSlot.textContent = "";
  els.brandSlot.appendChild(createBrandLogo());
  els.btnProjects.appendChild(createUiIcon("projects"));
  els.btnViewActive.appendChild(createUiIcon("active"));
  els.btnViewHistory.appendChild(createUiIcon("history"));
  els.btnRefresh.appendChild(createUiIcon("refresh"));
  els.btnDetailToggle.appendChild(createUiIcon("panel-toggle"));
  els.btnDetailClose.appendChild(createUiIcon("close"));
  els.btnDialogClose.appendChild(createUiIcon("close"));
  els.searchIc.appendChild(createUiIcon("search"));
  if (els.projectChevron) {
    els.projectChevron.appendChild(createUiIcon("chevron"));
  }
}

function createDocRowButton(doc, inTree = false) {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = doc.archived ? "doc-item is-archived" : "doc-item";
  btn.dataset.docId = doc.id;
  btn.dataset.docType = doc.doc_type;
  btn.setAttribute("data-hint", doc.rel_path);
  if (doc.id === state.currentDocId) {
    btn.setAttribute("aria-current", "page");
  }

  btn.appendChild(createDocTypeIcon(doc.doc_type));

  const main = document.createElement("span");
  main.className = "doc-item-main";
  const title = document.createElement("span");
  title.className = "doc-item-title";
  title.textContent = doc.title;
  const sub = document.createElement("span");
  sub.className = "doc-item-sub";
  const fileLabel = doc.name || doc.rel_path.split("/").pop() || doc.rel_path;
  sub.textContent = doc.archived
    ? `${doc.doc_type_label} · ${doc.generation_id || "old"}`
    : `${doc.doc_type_label} · ${inTree ? fileLabel : doc.rel_path}`;
  main.append(title, sub);
  btn.appendChild(main);

  const stat = document.createElement("span");
  stat.className = "doc-item-stat";
  if (!doc.archived && doc.history_count > 0) {
    stat.textContent = `履歴${doc.history_count}`;
  } else if (!doc.archived && doc.def_count > 0) {
    stat.textContent = `${doc.def_count}`;
  }
  btn.appendChild(stat);

  btn.addEventListener("click", () => {
    document.body.classList.remove("mobile-side-open");
    els.btnMobileSide.setAttribute("aria-expanded", "false");
    openDocument(doc.id);
  });
  return btn;
}

function renderTreeNodes(nodes, container) {
  let renderedCount = 0;
  for (const node of nodes) {
    if (node.kind === "dir") {
      const childWrap = document.createElement("div");
      childWrap.className = "tree-children";
      const subCount = renderTreeNodes(node.children || [], childWrap);
      if (subCount === 0) continue;

      const group = document.createElement("div");
      group.className = "tree-group";

      const isCollapsed = !state.searchQuery && state.collapsedDirs.has(node.path);
      const dirBtn = document.createElement("button");
      dirBtn.type = "button";
      dirBtn.className = "tree-dir-btn";
      dirBtn.setAttribute("aria-expanded", isCollapsed ? "false" : "true");
      dirBtn.appendChild(createUiIcon("chevron", "ic chev"));

      const name = document.createElement("span");
      name.className = "tree-dir-name";
      name.textContent = node.name;
      const count = document.createElement("span");
      count.className = "tree-dir-count";
      count.textContent = String(subCount);
      dirBtn.append(name, count);

      childWrap.hidden = isCollapsed;
      dirBtn.addEventListener("click", () => {
        const nextCollapsed = !childWrap.hidden;
        childWrap.hidden = nextCollapsed;
        dirBtn.setAttribute("aria-expanded", nextCollapsed ? "false" : "true");
        if (nextCollapsed) {
          state.collapsedDirs.add(node.path);
        } else {
          state.collapsedDirs.delete(node.path);
        }
      });

      group.append(dirBtn, childWrap);
      container.appendChild(group);
      renderedCount += subCount;
    } else if (node.kind === "doc") {
      if (!matchesFilter(node)) continue;
      container.appendChild(createDocRowButton(node, true));
      renderedCount += 1;
    }
  }
  return renderedCount;
}

function renderSidebarList() {
  els.navList.textContent = "";
  if (!state.treeData) return;

  if (state.viewMode === "active") {
    const count = renderTreeNodes(state.treeData.active_tree || [], els.navList);
    if (count === 0) {
      const p = document.createElement("p");
      p.className = "empty-msg";
      p.textContent = "条件に一致する現行ドキュメントがありません。";
      els.navList.appendChild(p);
    }
  } else {
    const archived = (state.treeData.archived_docs || []).filter(matchesFilter);
    if (archived.length === 0) {
      const p = document.createElement("p");
      p.className = "empty-msg";
      p.textContent = "退避履歴（old/）に一致するドキュメントがありません。";
      els.navList.appendChild(p);
    } else {
      for (const doc of archived) {
        els.navList.appendChild(createDocRowButton(doc));
      }
    }
  }

  // 非 UTF-8 スキップや走査除外があればサイドバー下部へ控えめに告知する
  const skipped = state.treeData.skipped || [];
  if (skipped.length > 0) {
    els.sideFoot.hidden = false;
    els.sideFoot.textContent = `読込スキップ ${skipped.length} 件（非UTF-8 等）`;
  } else {
    els.sideFoot.hidden = true;
    els.sideFoot.textContent = "";
  }
}

function resetDocumentView(emptyMessage) {
  state.currentDoc = null;
  state.currentDocId = null;
  document.title = "seihon — ドキュメント閲覧";
  els.mobileTitle.textContent = "seihon";
  els.docMetaIcon.textContent = "";
  els.docMetaType.textContent = "—";
  if (els.docMetaCode) {
    els.docMetaCode.hidden = true;
    els.docMetaCode.textContent = "";
  }
  els.docMetaState.textContent = "";
  els.docMetaState.className = "doc-meta-state";
  els.docMetaPath.textContent = "";
  els.retiredBanner.hidden = true;
  els.retiredGen.textContent = "";
  els.retiredDate.textContent = "";
  els.retiredReasons.textContent = "";
  els.retiredParentBtn.hidden = true;
  els.retiredParentBtn.onclick = null;

  els.docBody.textContent = "";
  if (emptyMessage) {
    const p = document.createElement("p");
    p.className = "empty-msg";
    p.textContent = emptyMessage;
    els.docBody.appendChild(p);
  }

  els.countToc.textContent = "0";
  els.tocList.textContent = "";
  els.countDefs.textContent = "0";
  els.traceList.textContent = "";
  if (els.secHistoryTitle) {
    els.secHistoryTitle.textContent = "退避世代（old/）";
  }
  els.countDocHistory.textContent = "0";
  els.docHistoryList.textContent = "";
}

function renderDocument(doc) {
  state.currentDoc = doc;
  state.currentDocId = doc.id;
  document.title = `${doc.title} — seihon`;
  els.mobileTitle.textContent = doc.title;

  // メタ帯（二重括弧を避け種別名と識別コードを分離表示する）
  els.docMetaIcon.textContent = "";
  els.docMetaIcon.appendChild(createDocTypeIcon(doc.doc_type));
  els.docMetaType.textContent = doc.doc_type_label;
  if (els.docMetaCode) {
    els.docMetaCode.hidden = false;
    els.docMetaCode.textContent = doc.doc_type;
  }
  els.docMetaState.textContent = doc.archived ? "old/ 退避履歴" : "現行仕様";
  els.docMetaState.className = doc.archived ? "doc-meta-state is-archived" : "doc-meta-state";
  els.docMetaPath.textContent = doc.rel_path;
  els.docMetaPath.setAttribute("data-hint", doc.rel_path);

  // old/ 退避バナー
  if (doc.archived) {
    els.retiredBanner.hidden = false;
    const meta = doc.retired_meta || {};
    els.retiredGen.textContent = doc.generation_id ? `世代 ${doc.generation_id}` : "";
    els.retiredDate.textContent = meta.retired_at ? `退避日時 ${meta.retired_at}` : "";
    els.retiredReasons.textContent = "";
    const reasons = Array.isArray(meta.reasons) && meta.reasons.length > 0
      ? meta.reasons
      : ["退避ヘッダに理由の記載がありません（old/ 配下の手動退避または旧形式）。"];
    for (const r of reasons) {
      const li = document.createElement("li");
      li.textContent = r;
      els.retiredReasons.appendChild(li);
    }
    if (doc.parent_active_doc_id) {
      els.retiredParentBtn.hidden = false;
      els.retiredParentBtn.onclick = () => {
        applyViewMode("active");
        openDocument(doc.parent_active_doc_id);
      };
    } else {
      els.retiredParentBtn.hidden = true;
      els.retiredParentBtn.onclick = null;
    }
  } else {
    els.retiredBanner.hidden = true;
  }

  // 本文描画（安全 Markdown サブセット）
  els.docBody.textContent = "";
  els.docBody.appendChild(
    renderMarkdown(doc.content, {
      assetsMap: doc.assets_map || {},
      docLinksMap: doc.doc_links_map || {},
      onOpenDoc: (targetId) => openDocument(targetId),
    })
  );
  els.paper.scrollTop = 0;

  renderInspector(doc);
  renderSidebarList();
}

function renderInspector(doc) {
  // 1. 目次（本文タイトルと重複する H1 を省き H2 以下の階層を明瞭に示す）
  const rawHeadings = doc.headings || [];
  const subHeadings = rawHeadings.filter((h) => (h.level || 2) >= 2);
  const headings = subHeadings.length > 0 ? subHeadings : rawHeadings;
  els.countToc.textContent = String(headings.length);
  els.tocList.textContent = "";
  if (headings.length === 0) {
    const p = document.createElement("p");
    p.className = "insp-empty";
    p.textContent = "見出しはありません。";
    els.tocList.appendChild(p);
  } else {
    for (const h of headings) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "toc-btn";
      btn.dataset.level = String(Math.min(Math.max(h.level || 2, 2), 4));
      btn.textContent = h.text;
      btn.addEventListener("click", () => {
        const target = document.getElementById(`h-${h.slug}`);
        if (target) {
          target.scrollIntoView({ behavior: "smooth", block: "start" });
        }
      });
      els.tocList.appendChild(btn);
    }
  }

  // 2. 定義ID・コード対応
  const defs = doc.definitions || [];
  els.countDefs.textContent = String(defs.length);
  els.traceList.textContent = "";
  if (doc.archived) {
    const p = document.createElement("p");
    p.className = "insp-empty";
    p.textContent = "退避履歴は現行の追跡索引へ混入しません。";
    els.traceList.appendChild(p);
  } else if (defs.length === 0) {
    const p = document.createElement("p");
    p.className = "insp-empty";
    const status = state.treeData && state.treeData.project ? state.treeData.project.trace_status : "missing";
    p.textContent =
      status === "loaded"
        ? "この文書に紐づく宣言定義IDはありません。"
        : "追跡索引（.seihon/trace-index.json）は未構築です。";
    els.traceList.appendChild(p);
  } else {
    for (const d of defs) {
      const card = document.createElement("div");
      card.className = "insp-card";
      const idEl = document.createElement("div");
      idEl.className = "def-id";
      idEl.textContent = d.id;
      const meta = document.createElement("div");
      meta.className = "def-meta";
      meta.textContent = `L${d.line} · 対応コード ${(d.bindings || []).length} 件`;
      card.append(idEl, meta);

      if (d.bindings && d.bindings.length > 0) {
        const ul = document.createElement("ul");
        ul.className = "binding-list";
        for (const b of d.bindings) {
          const li = document.createElement("li");
          li.className = "binding-item";
          li.appendChild(document.createTextNode(`${b.path}::${b.symbol} `));
          const span = document.createElement("span");
          span.className = "binding-lines";
          span.textContent = `(L${b.start_line}–L${b.end_line})`;
          li.appendChild(span);
          ul.appendChild(li);
        }
        card.appendChild(ul);
      }
      els.traceList.appendChild(card);
    }
  }

  // 3. 退避世代（退避文書閲覧時は見出し・件数とも関連する現行仕様へ切替）
  const gens = doc.history_generations || [];
  els.docHistoryList.textContent = "";
  if (doc.archived) {
    if (els.secHistoryTitle) {
      els.secHistoryTitle.textContent = "関連する現行仕様";
    }
    if (doc.parent_active_doc && doc.parent_active_doc_id) {
      els.countDocHistory.textContent = "1";
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "toc-btn";
      btn.textContent = `${doc.parent_active_doc.title} (${doc.parent_active_doc.rel_path})`;
      btn.addEventListener("click", () => {
        applyViewMode("active");
        openDocument(doc.parent_active_doc_id);
      });
      els.docHistoryList.appendChild(btn);
    } else {
      els.countDocHistory.textContent = "0";
      const p = document.createElement("p");
      p.className = "insp-empty";
      p.textContent = "対応する現行文書は現在存在しません。";
      els.docHistoryList.appendChild(p);
    }
  } else {
    if (els.secHistoryTitle) {
      els.secHistoryTitle.textContent = "退避世代（old/）";
    }
    els.countDocHistory.textContent = String(gens.length);
    if (gens.length === 0) {
      const p = document.createElement("p");
      p.className = "insp-empty";
      p.textContent = "この文書の退避世代（old/）はありません。";
      els.docHistoryList.appendChild(p);
    } else {
      for (const g of gens) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "hist-card-btn";
        const gen = document.createElement("span");
        gen.className = "hist-gen";
        gen.textContent = `${g.generation_id || "old"}${g.retired_at ? ` · ${g.retired_at}` : ""}`;
        const reason = document.createElement("span");
        reason.className = "hist-reason";
        reason.textContent = (g.reasons && g.reasons[0]) || g.rel_path;
        btn.append(gen, reason);
        btn.addEventListener("click", () => {
          applyViewMode("history");
          openDocument(g.id);
        });
        els.docHistoryList.appendChild(btn);
      }
    }
  }
}

async function openDocument(docId) {
  const projectId = state.currentProjectId;
  if (!projectId || !docId) return;
  if (!state.treeData || !state.treeData.project || state.treeData.project.id !== projectId) {
    return;
  }
  const reqSeq = ++state.docReqSeq;
  const projSeq = state.projectReqSeq;
  try {
    const doc = await fetchJson(`/api/projects/${encodeURIComponent(projectId)}/docs/${encodeURIComponent(docId)}`);
    // プロジェクト切替や後続文書要求が先に進んでいた場合は古い応答を破棄する
    if (reqSeq !== state.docReqSeq || projSeq !== state.projectReqSeq || projectId !== state.currentProjectId) {
      return;
    }
    renderDocument(doc);
    announce(`${doc.title} を表示しました`);
  } catch (err) {
    if (reqSeq !== state.docReqSeq || projSeq !== state.projectReqSeq || projectId !== state.currentProjectId) {
      return;
    }
    resetDocumentView(`ドキュメントの読み込みに失敗しました（${err.message}）。`);
  }
}

async function selectProject(projectId) {
  const projSeq = ++state.projectReqSeq;
  state.docReqSeq += 1;
  state.currentProjectId = projectId;
  state.treeData = null;
  state.collapsedDirs.clear();

  // 切替開始時点で旧案件のサイドバー一覧と本文を直ちに無効化する
  const targetMeta = state.projects.find((p) => p.id === projectId);
  els.projectName.textContent = targetMeta ? targetMeta.name : "読込中…";
  els.projectCounts.textContent = targetMeta
    ? `現行 ${targetMeta.active_count} · old/ ${targetMeta.archived_count}`
    : "";
  els.countActive.textContent = targetMeta ? String(targetMeta.active_count) : "0";
  els.countHistory.textContent = targetMeta ? String(targetMeta.archived_count) : "0";
  els.navList.textContent = "";
  const loadingP = document.createElement("p");
  loadingP.className = "empty-msg";
  loadingP.textContent = "読み込み中…";
  els.navList.appendChild(loadingP);
  els.sideFoot.hidden = true;
  els.sideFoot.textContent = "";
  resetDocumentView("読み込み中…");

  let data;
  try {
    data = await fetchJson(`/api/projects/${encodeURIComponent(projectId)}/tree`);
  } catch (err) {
    if (projSeq !== state.projectReqSeq) {
      return;
    }
    state.treeData = null;
    els.navList.textContent = "";
    const errP = document.createElement("p");
    errP.className = "empty-msg";
    errP.textContent = "プロジェクト一覧の取得に失敗しました。再選択して再試行してください。";
    els.navList.appendChild(errP);
    resetDocumentView(`プロジェクトの読み込みに失敗しました（${err.message}）。`);
    renderProjectsDialog();
    return;
  }

  if (projSeq !== state.projectReqSeq) {
    return;
  }
  state.treeData = data;

  const proj = data.project;
  els.projectName.textContent = proj.name;
  els.projectCounts.textContent = `現行 ${proj.active_count} · old/ ${proj.archived_count}`;
  els.countActive.textContent = String(proj.active_count);
  els.countHistory.textContent = String(proj.archived_count);

  if (proj.active_count === 0 && proj.archived_count > 0) {
    applyViewMode("history");
  } else {
    applyViewMode("active");
  }

  if (proj.default_doc_id) {
    await openDocument(proj.default_doc_id);
  } else {
    resetDocumentView("このプロジェクトに閲覧可能な Markdown ドキュメントはありません。");
  }
  if (projSeq === state.projectReqSeq) {
    renderProjectsDialog();
  }
}

function renderProjectsDialog() {
  els.projectsList.textContent = "";
  for (const proj of state.projects) {
    const li = document.createElement("li");
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "dlg-proj-btn";
    if (proj.id === state.currentProjectId) {
      btn.setAttribute("aria-current", "true");
    }
    const name = document.createElement("span");
    name.className = "dlg-proj-name";
    name.textContent = proj.name;
    const meta = document.createElement("span");
    meta.className = "dlg-proj-meta";
    meta.textContent = `現行 ${proj.active_count} · old/ ${proj.archived_count}`;
    btn.append(name, meta);
    btn.addEventListener("click", async () => {
      els.projectsDialog.close();
      // 読み込み失敗時（state.treeData === null）は同一案件の再選択でも再試行を許可する
      if (proj.id !== state.currentProjectId || !state.treeData) {
        await selectProject(proj.id);
      }
    });
    li.appendChild(btn);
    els.projectsList.appendChild(li);
  }
}

let projectsReqSeq = 0;

async function loadProjects(refresh = false) {
  const seq = ++projectsReqSeq;
  const url = refresh ? "/api/projects?refresh=1" : "/api/projects";
  const data = await fetchJson(url);
  if (seq !== projectsReqSeq) return;
  state.projects = data.projects || [];
  renderProjectsDialog();
  if (state.projects.length === 0) return;

  const keep = state.projects.find((p) => p.id === state.currentProjectId);
  const nextId = keep ? keep.id : state.projects[0].id;
  await selectProject(nextId);
}

function bindEvents() {
  els.btnProjects.addEventListener("click", () => els.projectsDialog.showModal());
  els.projectTrigger.addEventListener("click", () => els.projectsDialog.showModal());
  els.btnDialogClose.addEventListener("click", () => els.projectsDialog.close());
  els.projectsDialog.addEventListener("click", (e) => {
    if (e.target === els.projectsDialog) els.projectsDialog.close();
  });

  els.btnViewActive.addEventListener("click", () => applyViewMode("active"));
  els.btnViewHistory.addEventListener("click", () => applyViewMode("history"));
  els.tabActive.addEventListener("click", () => applyViewMode("active"));
  els.tabHistory.addEventListener("click", () => applyViewMode("history"));

  els.btnRefresh.addEventListener("click", async () => {
    try {
      await loadProjects(true);
      announce("プロジェクトを再読込しました");
    } catch (err) {
      announce(`再読込に失敗しました（${err.message}）`);
    }
  });

  const toggleTheme = () => {
    const cur = document.body.dataset.theme === "dark" ? "dark" : "light";
    applyTheme(cur === "dark" ? "light" : "dark");
  };
  els.btnTheme.addEventListener("click", toggleTheme);
  els.btnMobileTheme.addEventListener("click", toggleTheme);

  const toggleDetail = () => {
    state.detailClosed = !state.detailClosed;
    applyDetailState();
  };
  els.btnDetailToggle.addEventListener("click", toggleDetail);
  els.btnDetailClose.addEventListener("click", () => {
    state.detailClosed = true;
    applyDetailState();
  });
  els.btnMobileDetail.addEventListener("click", toggleDetail);

  els.btnMobileSide.addEventListener("click", () => {
    const open = document.body.classList.toggle("mobile-side-open");
    els.btnMobileSide.setAttribute("aria-expanded", open ? "true" : "false");
  });

  // IME 確定中を避けたインクリメンタル検索
  els.searchInput.addEventListener("compositionstart", () => {
    state.isComposing = true;
  });
  els.searchInput.addEventListener("compositionend", () => {
    state.isComposing = false;
    state.searchQuery = els.searchInput.value;
    renderSidebarList();
  });
  els.searchInput.addEventListener("input", () => {
    if (state.isComposing) return;
    state.searchQuery = els.searchInput.value;
    renderSidebarList();
  });

  for (const btn of els.methodBtns) {
    btn.addEventListener("click", () => {
      state.methodFilter = btn.dataset.method || "all";
      for (const b of els.methodBtns) {
        b.setAttribute("aria-pressed", b === btn ? "true" : "false");
      }
      renderSidebarList();
    });
  }

  document.addEventListener("keydown", (e) => {
    const tag = document.activeElement ? document.activeElement.tagName : "";
    const inInput = tag === "INPUT" || tag === "TEXTAREA";
    if (e.key === "/" && !inInput && !els.projectsDialog.open) {
      e.preventDefault();
      els.searchInput.focus();
      els.searchInput.select();
    } else if (e.key === "Escape" && document.activeElement === els.searchInput) {
      if (els.searchInput.value) {
        els.searchInput.value = "";
        state.searchQuery = "";
        renderSidebarList();
      } else {
        els.searchInput.blur();
      }
    } else if (!inInput && !e.ctrlKey && !e.metaKey && !e.altKey) {
      if (e.key === "]") {
        toggleDetail();
      } else if (e.key === "1") {
        applyViewMode("active");
      } else if (e.key === "2") {
        applyViewMode("history");
      } else if (e.key === "p" || e.key === "P") {
        if (!els.projectsDialog.open) els.projectsDialog.showModal();
      } else if (e.key === "t" || e.key === "T") {
        toggleTheme();
      } else if (e.key === "r" || e.key === "R") {
        loadProjects(true).catch((err) => {
          els.docBody.textContent = "";
          const p = document.createElement("p");
          p.className = "empty-msg";
          p.textContent = `再読込に失敗しました（${err.message}）。`;
          els.docBody.appendChild(p);
        });
      }
    }
  });
}

function init() {
  mountStaticIcons();
  initHints();

  let savedTheme = "light";
  try {
    savedTheme = localStorage.getItem(THEME_STORAGE_KEY) || "light";
  } catch {
    savedTheme = "light";
  }
  applyTheme(savedTheme);
  applyDetailState();
  bindEvents();
  loadProjects(false).catch((err) => {
    els.docBody.textContent = "";
    const p = document.createElement("p");
    p.className = "empty-msg";
    p.textContent = `初期化に失敗しました（${err.message}）。`;
    els.docBody.appendChild(p);
  });
}

init();
