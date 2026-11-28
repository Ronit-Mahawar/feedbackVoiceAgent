// One tooltip for every chart mark. Marks carry data-tip-value / data-tip-label /
// data-tip-key. Text goes in via textContent only: labels can contain customer speech.
(() => {
  const tip = document.createElement("div");
  tip.id = "tip";
  tip.setAttribute("role", "tooltip");
  const value = document.createElement("div");
  value.className = "v";
  const label = document.createElement("div");
  label.className = "l";
  const key = document.createElement("i");
  const labelText = document.createElement("span");
  label.append(key, labelText);
  tip.append(value, label);
  document.body.append(tip);

  function show(el, x, y) {
    value.textContent = el.dataset.tipValue || "";
    labelText.textContent = el.dataset.tipLabel || "";
    key.style.background = el.dataset.tipKey ? getComputedStyle(el).backgroundColor : "transparent";
    tip.style.display = "block";
    const r = tip.getBoundingClientRect();
    const left = Math.min(x + 14, window.innerWidth - r.width - 8);
    const top = y - r.height - 12 < 8 ? y + 16 : y - r.height - 12;
    tip.style.left = `${Math.max(8, left)}px`;
    tip.style.top = `${top}px`;
  }
  const hide = () => { tip.style.display = "none"; };

  document.querySelectorAll("[data-tip]").forEach((el) => {
    if (!el.hasAttribute("tabindex")) el.tabIndex = 0;
    el.addEventListener("pointermove", (e) => show(el, e.clientX, e.clientY));
    el.addEventListener("pointerleave", hide);
    el.addEventListener("focus", () => {
      const r = el.getBoundingClientRect();
      show(el, r.left + r.width / 2, r.top);
    });
    el.addEventListener("blur", hide);
  });
})();
