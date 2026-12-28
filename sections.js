/* Draw open sections on load, including those below the viewport in a full-page capture. */
function initSections() {
  "use strict";
  const $ = function (id) { return document.getElementById(id); };
  const all = Array.prototype.slice.call(document.querySelectorAll("details.sec"));
  // names the page had before still find their section
  const WAS = { moves: "talk", shift: "changed", spend: "tokens", teams: "who", "fleet-work": "finished", counting: "method" };

  function hideSection(id) {
    const sec = $(id); if (sec) sec.hidden = true;
    document.querySelectorAll('.asm-toc a[href="#' + id + '"]').forEach((a) => { const li = a.closest("li"); if (li) li.hidden = true; });
    document.querySelectorAll('.asm-links a[href="#' + id + '"]').forEach((a) => { a.hidden = true; });
  }
  const data = window.REPLAY;
  if (data && data.days.length) {
    window.drawProviders();
    const box = $("replay-mount");
    window.mountReplay(box, $(box.dataset.more));
  } else {
    hideSection("replay");
  }
  if (data && data.days.length && data.links.length && window.mountMycelium) {
    window.mountMycelium($("myc-mount"));
    if (!window.myceliumView) hideSection("mycelium");
  } else hideSection("mycelium");

  document.querySelectorAll(".wk-mount").forEach((el) => {
    window.mountWork(el, el.dataset.parts.split(","), $("work-rules"));
  });
  window.fillWork();

  // The visuals tilt in and out with the scroll (page.css). Where a browser has no scroll timelines, each settles
  // from a slight tilt instead, once, and is flat for good as soon as it is touched.
  const calm = !!(window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches);
  const flat = function (el) { el.classList.remove("is-tilted"); };
  if (!calm && window.IntersectionObserver && !location.hash && !(window.CSS && CSS.supports("animation-timeline: view()"))) {
    const rise = new IntersectionObserver((entries) => {
      entries.forEach((e) => { if (e.isIntersecting) { rise.unobserve(e.target); flat(e.target); } });
    }, { rootMargin: "0px 0px -35% 0px" });
    document.querySelectorAll(".asm-viz").forEach((el) => {
      if (el.getBoundingClientRect().top < window.innerHeight * .65) return;
      el.classList.add("is-tilted");
      ["pointerenter", "pointerdown", "focusin"].forEach((t) => { el.addEventListener(t, () => { flat(el); }); });
      rise.observe(el);
    });
  }

  function named(hash) {
    const id = hash.slice(1), d = $(WAS[id] || id);
    return d && all.indexOf(d) >= 0 ? d : null;
  }
  // what an address points at: a section, or the map for one of its views
  function target(hash) {
    const d = named(hash);
    if (d) return { box: d, at: d };
    const viz = /^#(replay|mycelium)$/.test(hash) ? $(hash.slice(1)) : /^#(map|team|job|kind|repo)(\.|$)/.test(hash) ? $("map-view") : null;
    return viz ? { at: viz } : null;
  }
  // Work and replay mount above later sections and move them. The place is held until the reader takes over.
  let held = null;
  function hold() { if (held) held.scrollIntoView({ behavior: "instant" }); }
  ["wheel", "touchstart", "pointerdown", "keydown"].forEach((type) => { window.addEventListener(type, () => { held = null; }, { passive: true }); });
  if (window.ResizeObserver) new ResizeObserver(hold).observe(document.body);
  function go(hash) {
    const t = target(hash);
    if (!t) return;
    if (t.box) t.box.open = true;
    held = t.at;
    if (held.classList.contains("asm-viz")) flat(held);
    hold();
  }
  window.addEventListener("hashchange", () => { go(location.hash); });
  document.addEventListener("click", (e) => {
    const a = e.target.closest && e.target.closest('a[href^="#"]');
    if (a && target(a.hash) && a.hash === location.hash) { e.preventDefault(); go(a.hash); }
  });
  go(location.hash);
  window.addEventListener("load", hold);

  // paper shows every section
  let shut = [];
  window.addEventListener("beforeprint", () => { shut = Array.prototype.slice.call(document.querySelectorAll("details:not([open])")); shut.forEach((d) => { d.open = true; }); });
  window.addEventListener("afterprint", () => { shut.forEach((d) => { d.open = false; }); });
}
initSections();
