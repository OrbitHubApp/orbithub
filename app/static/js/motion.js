/* OrbitHub: rollende Ziffern, Boxen-Auftritt, Hochzaehlen, Polarplot-Spur */
(function () {
  "use strict";
  var calm = window.matchMedia("(prefers-reduced-motion: reduce)");
  window.OrbitRoll = function (e, str) {
    str = String(str);
    if (calm.matches) { e.textContent = str; return; }
    var old = e.dataset.roll;
    if (old === str) { return; }
    var cells = e.querySelectorAll(":scope > .g-z");
    if (old === undefined || cells.length !== str.length) {
      e.textContent = "";
      str.split("").forEach(function (c) {
        var z = document.createElement("span"), b = document.createElement("b"), i = document.createElement("i");
        z.className = "g-z"; z.setAttribute("aria-hidden", "true"); b.textContent = c; z.appendChild(b); z.appendChild(i); e.appendChild(z);
        z.addEventListener("animationend", function () { z.classList.remove("rollt"); });
      });
    } else {
      cells.forEach(function (z, n) {
        if (z.firstChild.textContent === str[n]) { return; }
        z.lastChild.textContent = z.firstChild.textContent; z.firstChild.textContent = str[n];
        z.classList.remove("rollt"); void z.offsetWidth; z.classList.add("rollt");
      });
    }
    e.dataset.roll = str; e.setAttribute("role", "text"); e.setAttribute("aria-label", str);
  };
  /* Taste "Alle verfolgen" am IC-705-Pult bedient die Live-Beobachtung */
  var key = document.getElementById("ic705-auto"), go = document.getElementById("ic705-live-start"), halt = document.getElementById("ic705-live-stop");
  if (key && go && halt) {
    var sync = function () { var on = !halt.hidden; key.classList.toggle("is-active", on); key.setAttribute("aria-pressed", on ? "true" : "false"); key.textContent = on ? "■ Automatik beenden" : "▶ Alle verfolgen"; };
    key.addEventListener("click", function () { (halt.hidden ? go : halt).click(); });
    new MutationObserver(sync).observe(halt, { attributes: true, attributeFilter: ["hidden"] }); sync();
  }
  if (calm.matches) { return; }
  var nav = performance.getEntriesByType("navigation")[0];
  if (nav && nav.type === "reload") { return; }
  var boxes = document.querySelectorAll(".mission-content :is(.globus-text,.globus-liste,.globus-bild,.himmel>article,.add-source-panel,.source-summary-card,.source-update-panel,.chart-panel,.passes-table-section,.history-panel,.download-table-panel,.tle-source-card,.rig-card,.icom-radio,.icom-menu,.dg-console,.dg-card)");
  var n = 0, timer = null;
  var io = new IntersectionObserver(function (list) {
    list.forEach(function (x) {
      if (!x.isIntersecting) { return; }
      io.unobserve(x.target); x.target.style.setProperty("--g-n", Math.min(n++, 8)); x.target.classList.add("g-auf");
      x.target.addEventListener("animationend", function f(ev) { if (ev.target === x.target) { x.target.classList.remove("g-auf"); x.target.removeEventListener("animationend", f); } });
      window.clearTimeout(timer); timer = window.setTimeout(function () { n = 0; }, 200);
    });
  }, { rootMargin: "0px 0px -4% 0px" });
  boxes.forEach(function (b) { if (!b.parentElement.closest(".add-source-panel,.g-kasten")) { io.observe(b); } });
  /* Zahlen der Datenkacheln hochzaehlen */
  document.querySelectorAll(".g-kasten .value.metric").forEach(function (e) {
    var raw = e.textContent.trim(), end = parseInt(raw.replace(/\D/g, ""), 10);
    if (!/^[\d.,]+$/.test(raw) || !end) { return; }
    var sep = (raw.match(/[.,]/) || [""])[0], start = null;
    var seen = new IntersectionObserver(function (l) {
      if (!l[0].isIntersecting) { return; }
      seen.disconnect();
      window.requestAnimationFrame(function step(ts) {
        start = start || ts; var f = Math.min(1, (ts - start) / 1100), v = Math.round(end * (1 - Math.pow(1 - f, 4)));
        e.textContent = f === 1 ? raw : String(v).replace(/\B(?=(\d{3})+(?!\d))/g, sep);
        if (f < 1) { window.requestAnimationFrame(step); }
      });
    });
    seen.observe(e);
  });
  /* Bahn im Polarplot zeichnen, auch nach Auswahl eines anderen Ueberflugs */
  document.querySelectorAll(".polarplot-track").forEach(function (p) {
    p.setAttribute("pathLength", "1"); p.classList.add("g-spur");
    new MutationObserver(function () { p.classList.remove("g-spur"); void p.getBoundingClientRect(); p.classList.add("g-spur"); }).observe(p, { attributes: true, attributeFilter: ["points", "d"] });
  });
})();
