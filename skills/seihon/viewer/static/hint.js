/* tsuzuri 継承のすりガラス独自ツールチップ（ネイティブ title 不使用・WCAG 1.4.13 準拠）。 */

export function initHints() {
  const tip = document.createElement("div");
  tip.className = "hint";
  tip.setAttribute("role", "tooltip");
  tip.hidden = true;
  document.body.appendChild(tip);

  let timer = null;
  let activeEl = null;

  function hide() {
    clearTimeout(timer);
    timer = null;
    activeEl = null;
    tip.classList.remove("on");
    tip.hidden = true;
  }

  function show(target) {
    const text = target.getAttribute("data-hint");
    if (!text) return;
    const kbd = target.getAttribute("data-hint-kbd");
    tip.textContent = "";
    tip.appendChild(document.createTextNode(text));
    if (kbd) {
      const k = document.createElement("kbd");
      k.className = "hint-kbd";
      k.textContent = kbd;
      tip.appendChild(k);
    }
    tip.hidden = false;
    tip.classList.remove("on");

    const rect = target.getBoundingClientRect();
    const tw = tip.offsetWidth;
    const th = tip.offsetHeight;
    let left = rect.right + 10;
    let top = rect.top + (rect.height - th) / 2;

    if (left + tw > window.innerWidth - 12) {
      left = Math.max(12, rect.left - tw - 10);
    }
    if (top < 12) top = 12;
    if (top + th > window.innerHeight - 12) {
      top = Math.max(12, window.innerHeight - th - 12);
    }
    tip.style.left = `${Math.round(left)}px`;
    tip.style.top = `${Math.round(top)}px`;
    requestAnimationFrame(() => tip.classList.add("on"));
  }

  function schedule(target) {
    clearTimeout(timer);
    activeEl = target;
    timer = setTimeout(() => {
      if (activeEl === target) show(target);
    }, 280);
  }

  document.addEventListener("pointerover", (e) => {
    const target = e.target instanceof Element ? e.target.closest("[data-hint]") : null;
    if (!target) return;
    if (target !== activeEl) schedule(target);
  });

  document.addEventListener("pointerout", (e) => {
    const target = e.target instanceof Element ? e.target.closest("[data-hint]") : null;
    if (!target) return;
    const related = e.relatedTarget instanceof Element ? e.relatedTarget.closest("[data-hint]") : null;
    if (related !== target) hide();
  });

  document.addEventListener("focusin", (e) => {
    const target = e.target instanceof Element ? e.target.closest("[data-hint]") : null;
    if (target) schedule(target);
  });

  document.addEventListener("focusout", hide);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") hide();
  });
}
