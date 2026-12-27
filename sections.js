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
  }
  const data = window.REPLAY, plate = $("replay-peek");
  if (data && data.days.length) {
    window.drawProviders();
    if (plate) window.mountReplay(plate, { compact: true });
    window.mountReplay($("replay-mount"));
  } else {
    if (plate) plate.parentNode.hidden = true;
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

  function named(hash) {
    const id = hash.slice(1), d = $(WAS[id] || id);
    return d && all.indexOf(d) >= 0 ? d : null;
  }
  // what an address points at: a section, or the map for one of its views
  function target(hash) {
    const d = named(hash);
    if (d) return { box: d, at: d };
    const map = /^#(team|job|kind|repo)(\.|$)/.test(hash) && document.querySelector("#who .asm-stage");
    return map ? { box: $("who"), at: map } : null;
  }
  // Work and replay mount above later sections and move them. The place is held until the reader takes over.
  let held = null;
  function hold() { if (held) held.scrollIntoView({ behavior: "instant" }); }
  ["wheel", "touchstart", "pointerdown", "keydown"].forEach((type) => { window.addEventListener(type, () => { held = null; }, { passive: true }); });
  if (window.ResizeObserver) new ResizeObserver(hold).observe(document.body);
  function go(hash) {
    const t = target(hash);
    if (!t) return;
    t.box.open = true;
    held = t.at;
    hold();
  }
  window.addEventListener("hashchange", () => { go(location.hash); });
  document.addEventListener("click", (e) => {
    const a = e.target.closest && e.target.closest('a[href^="#"]');
    if (a && named(a.hash) && a.hash === location.hash) { e.preventDefault(); go(a.hash); }
  });
  go(location.hash);
  window.addEventListener("load", hold);

  // paper shows every section
  let shut = [];
  window.addEventListener("beforeprint", () => { shut = Array.prototype.slice.call(document.querySelectorAll("details:not([open])")); shut.forEach((d) => { d.open = true; }); });
  window.addEventListener("afterprint", () => { shut.forEach((d) => { d.open = false; }); });
}
initSections();
