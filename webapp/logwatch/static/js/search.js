/* Page de recherche : filtres (niveau, service, dates), dernieres recherches (historique MongoDB). */
(function () {
  "use strict";

  var form = document.getElementById("search-form");
  var RESULTS_URL = form.getAttribute("action");

  function byId(id) {
    return document.getElementById(id);
  }

  function getJson(url) {
    return fetch(url, { credentials: "same-origin", headers: { Accept: "application/json" } }).then(function (resp) {
      if (resp.status === 401) {
        window.location.href = "/login?next=/recherche";
        throw new Error("session expiree");
      }
      if (!resp.ok) { throw new Error("Erreur " + resp.status); }
      return resp.json();
    });
  }

  function checkedValues(menu) {
    return Array.prototype.map.call(menu.querySelectorAll("input[type=checkbox]:checked"), function (c) { return c.value; });
  }

  function refreshLabel(menuId, buttonId) {
    var values = checkedValues(byId(menuId));
    byId(buttonId).textContent = values.length ? values.join(", ") : "Tous";
  }

  function bindMenu(menuId, buttonId) {
    byId(menuId).addEventListener("change", function () { refreshLabel(menuId, buttonId); });
  }

  // ---------- pre-remplissage (retour depuis la page de resultats) ----------
  function applyParams(params) {
    byId("q").value = params.get("q") || "";
    byId("date_from").value = params.get("date_from") || "";
    byId("date_to").value = params.get("date_to") || "";
    ["level", "service"].forEach(function (name) {
      var wanted = [];
      params.getAll(name).forEach(function (v) { v.split(",").forEach(function (x) { wanted.push(x.trim()); }); });
      Array.prototype.forEach.call(byId(name + "-menu").querySelectorAll("input[type=checkbox]"), function (c) {
        c.checked = wanted.indexOf(c.value) >= 0;
      });
      refreshLabel(name + "-menu", name + "-btn");
    });
  }

  // ---------- services ----------
  function loadServices(params) {
    var menu = byId("service-menu");
    getJson("/api/v1/services").then(function (data) {
      menu.textContent = "";
      if (data.services.length === 0) {
        var none = document.createElement("span");
        none.className = "small text-muted";
        none.textContent = "Aucun service";
        menu.appendChild(none);
      }
      data.services.forEach(function (name, i) {
        var wrap = document.createElement("div");
        wrap.className = "form-check";
        var input = document.createElement("input");
        input.className = "form-check-input";
        input.type = "checkbox";
        input.name = "service";
        input.value = name;
        input.id = "service-" + i;
        var label = document.createElement("label");
        label.className = "form-check-label";
        label.htmlFor = input.id;
        label.textContent = name;
        wrap.appendChild(input);
        wrap.appendChild(label);
        menu.appendChild(wrap);
      });
      applyParams(params);
    }).catch(function () {
      menu.textContent = "Services indisponibles.";
    });
  }

  // ---------- dernieres recherches ----------
  function frDate(iso) {
    var p = iso.split("-");
    return p.length === 3 ? p[2] + "/" + p[1] + "/" + p[0] : iso;
  }

  function describe(entry) {
    var f = entry.filters || {};
    var parts = [];
    if (entry.query_text) { parts.push(entry.query_text); }
    if (f.level && f.level.length) { parts.push("level:" + f.level.join(",")); }
    if (f.service && f.service.length) { parts.push("service:" + f.service.join(",")); }
    if (f.date_from || f.date_to) {
      parts.push((f.date_from ? "du " + frDate(f.date_from) : "") + (f.date_from && f.date_to ? " " : "") + (f.date_to ? "au " + frDate(f.date_to) : ""));
    }
    return parts.length ? parts.join(" ") : "(tous les logs)";
  }

  function linkFor(entry) {
    var f = entry.filters || {};
    var params = new URLSearchParams();
    if (entry.query_text) { params.set("q", entry.query_text); }
    (f.level || []).forEach(function (v) { params.append("level", v); });
    (f.service || []).forEach(function (v) { params.append("service", v); });
    if (f.date_from) { params.set("date_from", f.date_from); }
    if (f.date_to) { params.set("date_to", f.date_to); }
    return RESULTS_URL + "?" + params.toString();
  }

  function loadRecent() {
    var box = byId("recent-searches");
    getJson("/api/v1/history?page_size=5").then(function (data) {
      box.textContent = "";
      if (data.history.length === 0) {
        var none = document.createElement("span");
        none.className = "small text-muted";
        none.textContent = "Aucune recherche pour le moment.";
        box.appendChild(none);
        return;
      }
      data.history.forEach(function (entry) {
        var a = document.createElement("a");
        a.className = "btn btn-outline-primary btn-sm lw-chip";
        a.href = linkFor(entry);
        a.textContent = "\u21BB " + describe(entry);
        a.title = entry.results_count + " r\u00e9sultat(s)";
        box.appendChild(a);
      });
    }).catch(function () {
      box.textContent = "Historique indisponible.";
    });
  }

  // ---------- formulaire ----------
  form.addEventListener("submit", function (e) {
    var from = byId("date_from").value;
    var to = byId("date_to").value;
    var box = byId("search-error");
    if (from && to && from > to) {
      e.preventDefault();
      box.textContent = "La date de d\u00e9but doit \u00eatre ant\u00e9rieure ou \u00e9gale \u00e0 la date de fin.";
      box.classList.remove("d-none");
      return;
    }
    box.classList.add("d-none");
  });

  form.addEventListener("reset", function () {
    window.setTimeout(function () {
      refreshLabel("level-menu", "level-btn");
      refreshLabel("service-menu", "service-btn");
      byId("search-error").classList.add("d-none");
    }, 0);
  });

  bindMenu("level-menu", "level-btn");
  bindMenu("service-menu", "service-btn");
  var initial = new URLSearchParams(window.location.search);
  applyParams(initial);
  loadServices(initial);
  loadRecent();
})();
