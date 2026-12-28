/* OrbitHub – Funkgeräte-Umschalter (IC-705 / IC-7300) in der Navigation.
 * Zeigt das aktive Gerät, schaltet um und bietet beim IC-7300 „Abstimmen“.
 * Ist der IC-7300 aktiv, werden Texte „IC-705“ auf der Seite durch den
 * Namen des aktiven Geräts ersetzt (außer in [data-rig-keep]). */
(function () {
  "use strict";
  var state = { active: "ic705", rigs: [] };

  function api(method, url, body) {
    return fetch(url, {
      method: method,
      headers: body ? { "Content-Type": "application/json" } : {},
      body: body ? JSON.stringify(body) : undefined,
    }).then(function (r) {
      return r.json().then(function (d) {
        if (!r.ok) throw new Error(d.detail || d.error || "Fehler " + r.status);
        return d;
      });
    });
  }

  function activeRig() {
    for (var i = 0; i < state.rigs.length; i++) if (state.rigs[i].id === state.active) return state.rigs[i];
    return null;
  }

  // ---- Texte an das aktive Gerät anpassen
  var replacing = false;
  function fixText(root) {
    var rig = activeRig();
    if (!rig || !root) return;
    if (rig.id === "ic705") { headingBadge(rig); return; }
    replacing = true;
    var walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, null);
    var n;
    while ((n = walker.nextNode())) {
      if (n.nodeValue.indexOf("IC-705") === -1) continue;
      var p = n.parentElement;
      if (!p || p.closest("[data-rig-keep],script,style,textarea")) continue;
      n.nodeValue = n.nodeValue.replace(/IC-705/g, rig.name);
    }
    if (root.querySelectorAll) {
      root.querySelectorAll("[title*='IC-705'],[placeholder*='IC-705']").forEach(function (el) {
        if (el.closest("[data-rig-keep]")) return;
        ["title", "placeholder"].forEach(function (a) {
          var v = el.getAttribute(a);
          if (v && v.indexOf("IC-705") !== -1) el.setAttribute(a, v.replace(/IC-705/g, rig.name));
        });
      });
    }
    if (document.title.indexOf("IC-705") !== -1) document.title = document.title.replace(/IC-705/g, rig.name);
    adjustForRig(rig);
    headingBadge(rig);
    replacing = false;
  }

  // Auf den Funkbetrieb-Seiten steht das aktive Gerät immer in der Überschrift
  function headingBadge(rig) {
    if (!/^\/(digital|ic705|relais)/.test(window.location.pathname)) return;
    var h = document.querySelector("h1");
    if (!h || h.querySelector(".rig-heading-badge")) return;
    var s = document.createElement("span");
    s.className = "rig-heading-badge";
    s.setAttribute("data-rig-keep", "");
    s.textContent = rig.name;
    h.appendChild(s);
  }

  // Gerätespezifisches: Bänder, die das aktive Gerät nicht hat, sperren;
  // IC-7300 bekommt den Sendeton per USB statt WLAN.
  function adjustForRig(rig) {
    var root = document;  // immer die ganze Seite: Tasten werden laufend neu aufgebaut
    var bands = rig.bands || [];
    root.querySelectorAll("#dg-bands [data-band], [data-band].dg-key").forEach(function (b) {
      if (bands.indexOf(b.getAttribute("data-band")) === -1 && b.style.display !== "none") {
        b.disabled = true;
        b.style.display = "none";
      }
    });
    root.querySelectorAll("option[value='2m'],option[value='70cm']").forEach(function (o) {
      if (bands.indexOf(o.value) === -1 && !o.hidden) { o.hidden = true; o.disabled = true; }
    });
    root.querySelectorAll("#dg-txbands label").forEach(function (l) {
      var name = (l.textContent || "").trim();
      if (name && bands.indexOf(name) === -1) l.style.display = "none";
    });
    if (rig.id === "ic7300") {
      root.querySelectorAll(".dg-hint").forEach(function (h) {
        if (h.innerHTML.indexOf("DATA MOD = WLAN") !== -1) {
          h.innerHTML = "Am IC-7300: USB-D mit <b>DATA MOD = USB</b> (Menu › Set › Connectors), Leistungsgrenze unter " +
            '<a href="/rigs">Funkgeräte</a>, vor dem ersten Senden je Band einmal <b>⟲ Abstimmen</b>, ALC möglichst ruhig.';
        }
      });
    }
  }

  function observe() {
    if (!window.MutationObserver) return;
    new MutationObserver(function (muts) {
      if (replacing) return;
      muts.forEach(function (m) {
        if (m.type === "characterData") fixText(m.target.parentElement || document.body);
        m.addedNodes.forEach(function (node) {
          if (node.nodeType === 1) fixText(node);
          else if (node.nodeType === 3 && node.parentElement) fixText(node.parentElement);
        });
      });
    }).observe(document.body, { childList: true, subtree: true, characterData: true });
  }

  // ---- Umschalter in der Navigation
  function render() {
    var box = document.getElementById("rig-switch");
    if (!box) return;
    box.setAttribute("data-rig-keep", "");
    var rig = activeRig();
    var html = '<div class="rig-switch-seg" role="radiogroup" aria-label="Aktives Funkgerät">';
    state.rigs.forEach(function (r) {
      html += '<button type="button" role="radio" class="rig-switch-btn' + (r.id === state.active ? " is-active" : "") +
        '" aria-checked="' + (r.id === state.active) + '" data-rig="' + r.id + '" title="' + r.connection + '">' + r.name + "</button>";
    });
    html += "</div>";
    if (rig && rig.tuner) {
      html += '<button type="button" class="rig-switch-tune" data-step="0" title="Antenne mit dem eingebauten Tuner abstimmen (sendet kurz einen Träger)">⟲ Abstimmen</button>';
    }
    if (rig && rig.volume) {
      html += '<label class="rig-switch-vol" title="Lautstärke am ' + rig.name + ' (AF-Regler)"><span>🔊</span>' +
        '<input type="range" min="0" max="100" step="1" value="0" disabled><b>–</b></label>';
    }
    html += '<div class="rig-switch-msg" aria-live="polite"></div>';
    box.innerHTML = html;
    box.querySelectorAll(".rig-switch-btn").forEach(function (b) {
      b.addEventListener("click", function () { select(b.getAttribute("data-rig")); });
    });
    var tune = box.querySelector(".rig-switch-tune");
    if (tune) tune.addEventListener("click", function () { tuneClick(tune); });
    var vol = box.querySelector(".rig-switch-vol input");
    if (vol) initVolume(vol, box.querySelector(".rig-switch-vol b"));
  }

  var volTimer = null;
  function initVolume(input, label) {
    api("GET", "/api/rigs/volume").then(function (d) {
      if (d.af == null) { label.textContent = "?"; return; }
      input.value = Math.round(d.af * 100);
      label.textContent = input.value + " %";
      input.disabled = false;
    }).catch(function () { label.textContent = "?"; });
    input.addEventListener("input", function () {
      label.textContent = input.value + " %";
      clearTimeout(volTimer);
      volTimer = setTimeout(function () {
        api("POST", "/api/rigs/volume", { af: input.value / 100 }).catch(function (e) { msg(e.message, true); });
      }, 150);
    });
  }

  function msg(text, isError) {
    var el = document.querySelector("#rig-switch .rig-switch-msg");
    if (!el) return;
    el.textContent = text || "";
    el.classList.toggle("is-error", !!isError);
  }

  function select(id) {
    if (id === state.active) return;
    msg("Wechsle …");
    api("POST", "/api/rigs/select", { rig: id }).then(function () {
      window.location.reload();
    }).catch(function (e) { msg(e.message, true); });
  }

  var tuneTimer = null;
  function tuneClick(btn) {
    if (btn.getAttribute("data-step") === "0") {
      btn.setAttribute("data-step", "1");
      btn.classList.add("is-armed");
      btn.textContent = "Senden zum Abstimmen? Klick";
      clearTimeout(tuneTimer);
      tuneTimer = setTimeout(function () {
        btn.setAttribute("data-step", "0");
        btn.classList.remove("is-armed");
        btn.textContent = "⟲ Abstimmen";
      }, 4000);
      return;
    }
    clearTimeout(tuneTimer);
    btn.disabled = true;
    btn.textContent = "Stimmt ab …";
    msg("");
    api("POST", "/api/rigs/tuner", { action: "tune" }).then(function (d) {
      msg(d.message, d.state !== 1);
    }).catch(function (e) { msg(e.message, true); }).then(function () {
      btn.disabled = false;
      btn.setAttribute("data-step", "0");
      btn.classList.remove("is-armed");
      btn.textContent = "⟲ Abstimmen";
    });
  }

  window.OrbitRigs = { state: state, api: api, reload: load };

  function load() {
    return api("GET", "/api/rigs").then(function (d) {
      state.active = d.active;
      state.rigs = d.rigs;
      document.documentElement.setAttribute("data-active-rig", d.active);
      render();
      fixText(document.body);
      document.dispatchEvent(new CustomEvent("orbithub:rigs", { detail: d }));
      return d;
    }).catch(function () { /* Navigation bleibt ohne Umschalter */ });
  }

  function init() {
    load().then(observe);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
