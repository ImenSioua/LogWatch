/* Page des resultats : tableau pagine (50/page), tri, total, export CSV, detail d'un log en fenetre modale. */
(function () {
  "use strict";

  var root = document.getElementById("results-root");
  var MAX_PAGE = Number(root.dataset.maxPage);
  var EXPORT_MAX = Number(root.dataset.exportMax);
  var FILTER_KEYS = ["q", "level", "service", "date_from", "date_to"];
  var numberFormat = new Intl.NumberFormat("fr-FR");
  var params = new URLSearchParams(window.location.search);
  var state = {
    page: Math.max(1, Number.parseInt(params.get("page"), 10) || 1),
    sort: params.get("sort") || "date",
    order: params.get("order") || "desc"
  };
  var modal = null;

  function byId(id) {
    return document.getElementById(id);
  }

  function filterParams() {
    var out = new URLSearchParams();
    FILTER_KEYS.forEach(function (key) {
      params.getAll(key).forEach(function (value) { if (value !== "") { out.append(key, value); } });
    });
    return out;
  }

  function show(id, message) {
    var box = byId(id);
    box.textContent = message || "";
    box.classList.toggle("d-none", !message);
  }

  function getJson(url) {
    return fetch(url, { credentials: "same-origin", headers: { Accept: "application/json" } }).then(function (resp) {
      if (resp.status === 401) {
        window.location.href = "/login?next=" + encodeURIComponent(window.location.pathname + window.location.search);
        throw new Error("session expiree");
      }
      return resp.json().then(function (body) {
        if (!resp.ok) {
          var err = new Error(body.message || "Erreur " + resp.status);
          err.status = resp.status;
          throw err;
        }
        return body;
      });
    });
  }

  function cell(text, className) {
    var td = document.createElement("td");
    td.textContent = text;
    if (className) { td.className = className; }
    return td;
  }

  function formatDateTime(iso) {
    if (!iso) { return ""; }
    var d = new Date(iso);
    return d.toLocaleDateString("fr-FR") + " " + d.toLocaleTimeString("fr-FR");
  }

  // ---------- tableau ----------
  function renderRows(results) {
    var body = byId("results-body");
    body.textContent = "";
    if (results.length === 0) {
      var tr = document.createElement("tr");
      var td = cell("Aucun log ne correspond \u00e0 cette recherche.", "text-muted text-center");
      td.colSpan = 5;
      tr.appendChild(td);
      body.appendChild(tr);
      return;
    }
    results.forEach(function (item) {
      var row = document.createElement("tr");
      row.appendChild(cell(formatDateTime(item.timestamp)));
      row.appendChild(cell(item.level || "", "lw-level lw-level-" + item.level));
      row.appendChild(cell(item.service || ""));
      row.appendChild(cell(item.message || "", "lw-msg"));
      var actions = document.createElement("td");
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn btn-sm btn-outline-primary";
      btn.textContent = "D\u00e9tails";
      btn.dataset.id = item.id;
      actions.appendChild(btn);
      row.appendChild(actions);
      body.appendChild(row);
    });
  }

  function renderSortIndicators() {
    Array.prototype.forEach.call(document.querySelectorAll("th[data-sort]"), function (th) {
      var active = th.dataset.sort === state.sort;
      th.setAttribute("aria-sort", active ? (state.order === "asc" ? "ascending" : "descending") : "none");
      th.querySelector(".lw-arrows").textContent = active ? (state.order === "asc" ? "\u25B2" : "\u25BC") : "\u25B2\u25BC";
    });
  }

  // ---------- pagination ----------
  function pageItems(current, last) {
    var pages = [];
    for (var p = 1; p <= last; p++) {
      if (p === 1 || p === last || Math.abs(p - current) <= 2) { pages.push(p); }
    }
    var out = [];
    pages.forEach(function (p, i) {
      if (i > 0 && p - pages[i - 1] > 1) { out.push(null); }
      out.push(p);
    });
    return out;
  }

  function pagerItem(label, page, options) {
    var li = document.createElement("li");
    li.className = "page-item" + (options.active ? " active" : "") + (options.disabled ? " disabled" : "");
    var el = document.createElement(page === null || options.disabled ? "span" : "button");
    el.className = "page-link";
    el.textContent = label;
    if (page !== null && !options.disabled) {
      el.type = "button";
      el.dataset.page = String(page);
      if (options.label) { el.setAttribute("aria-label", options.label); }
    }
    if (options.active) { el.setAttribute("aria-current", "page"); }
    li.appendChild(el);
    return li;
  }

  function renderPager(current, last) {
    var pager = byId("pager");
    pager.textContent = "";
    if (last <= 1) { return; }
    pager.appendChild(pagerItem("\u00AB", current - 1, { disabled: current === 1, label: "Page pr\u00e9c\u00e9dente" }));
    pageItems(current, last).forEach(function (p) {
      pager.appendChild(p === null ? pagerItem("\u2026", null, { disabled: true }) : pagerItem(String(p), p, { active: p === current }));
    });
    pager.appendChild(pagerItem("\u00BB", current + 1, { disabled: current === last, label: "Page suivante" }));
  }

  // ---------- chargement ----------
  function syncUrl() {
    var url = filterParams();
    url.set("page", String(state.page));
    url.set("sort", state.sort);
    url.set("order", state.order);
    window.history.replaceState(null, "", window.location.pathname + "?" + url.toString());
  }

  function updateLinks(total) {
    var filters = filterParams().toString();
    byId("export-csv").href = "/search/export" + (filters ? "?" + filters : "");
    byId("export-csv").classList.toggle("d-none", total === 0);
    byId("edit-search").href = "/recherche" + (filters ? "?" + filters : "");
    byId("back-link").href = byId("edit-search").href;
  }

  function load() {
    var query = filterParams();
    query.set("page", String(state.page));
    query.set("sort", state.sort);
    query.set("order", state.order);
    show("results-error", "");
    getJson("/search?" + query.toString()).then(function (data) {
      var last = data.pages;
      byId("results-title").textContent = numberFormat.format(data.total) + " r\u00e9sultat" + (data.total > 1 ? "s" : "") +
        (last > 0 ? " \u2014 page " + data.page + "/" + numberFormat.format(last) : "");
      byId("page-info").textContent = "Affichage " + data.page_size + " logs / page";
      renderRows(data.results);
      renderSortIndicators();
      renderPager(data.page, Math.min(last, MAX_PAGE));
      updateLinks(data.total);
      var notices = [];
      if (last > MAX_PAGE) {
        notices.push("Seuls les " + numberFormat.format(MAX_PAGE * data.page_size) + " premiers logs sont consultables : affinez la recherche avec des filtres.");
      }
      if (data.total > EXPORT_MAX) {
        notices.push("L'export CSV est limit\u00e9 \u00e0 " + numberFormat.format(EXPORT_MAX) + " lignes.");
      }
      show("results-notice", notices.join(" "));
      syncUrl();
    }).catch(function (err) {
      byId("results-title").textContent = "R\u00e9sultats indisponibles";
      byId("results-body").textContent = "";
      show("results-error", err.message);
    });
  }

  // ---------- detail d'un log ----------
  function openDetail(id) {
    var body = byId("detail-body");
    body.textContent = "";
    show("detail-error", "");
    modal = modal || new window.bootstrap.Modal(byId("detail-modal"));
    modal.show();
    getJson("/api/v1/logs/" + encodeURIComponent(id)).then(function (data) {
      var rows = [["id", data.id], ["index", data.index]];
      Object.keys(data.log).forEach(function (key) { rows.push([key, data.log[key]]); });
      rows.forEach(function (pair) {
        var tr = document.createElement("tr");
        var th = document.createElement("th");
        th.scope = "row";
        th.className = "w-25";
        th.textContent = pair[0];
        tr.appendChild(th);
        tr.appendChild(cell(typeof pair[1] === "object" ? JSON.stringify(pair[1]) : String(pair[1])));
        body.appendChild(tr);
      });
    }).catch(function (err) {
      show("detail-error", err.message);
    });
  }

  // ---------- evenements ----------
  byId("results-body").addEventListener("click", function (e) {
    var btn = e.target.closest("button[data-id]");
    if (btn) { openDetail(btn.dataset.id); }
  });
  byId("pager").addEventListener("click", function (e) {
    var btn = e.target.closest("button[data-page]");
    if (!btn) { return; }
    state.page = Number(btn.dataset.page);
    load();
    window.scrollTo(0, 0);
  });
  Array.prototype.forEach.call(document.querySelectorAll("button.lw-sort"), function (btn) {
    btn.addEventListener("click", function () {
      var key = btn.dataset.key;
      state.order = state.sort === key && state.order === "desc" ? "asc" : (state.sort === key ? "desc" : (key === "date" ? "desc" : "asc"));
      state.sort = key;
      state.page = 1;
      load();
    });
  });
  renderSortIndicators();
  load();
})();
