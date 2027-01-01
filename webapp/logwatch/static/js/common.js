/* Fonctions partagees par les pages (tableaux pagines, appels JSON, historique des recherches). */
window.LW = (function () {
  "use strict";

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

  // Requete avec corps JSON et jeton CSRF (POST, PATCH, DELETE) ; les erreurs de l'API deviennent des Error(message).
  function sendJson(method, url, payload, csrf) {
    var options = { method: method, credentials: "same-origin",
      headers: { Accept: "application/json", "X-CSRFToken": csrf } };
    if (payload !== undefined) {
      options.headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(payload);
    }
    return fetch(url, options).then(function (resp) {
      if (resp.status === 401) {
        window.location.href = "/login?next=" + encodeURIComponent(window.location.pathname);
        throw new Error("session expiree");
      }
      return resp.json().then(function (data) {
        if (!resp.ok) { throw new Error(data.message || "Erreur " + resp.status); }
        return data;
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

  function emptyRow(body, columns, message) {
    var tr = document.createElement("tr");
    var td = cell(message, "text-muted text-center");
    td.colSpan = columns;
    tr.appendChild(td);
    body.textContent = "";
    body.appendChild(tr);
  }

  // ---------- pagination : « 1 2 3 ... 37 » ----------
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

  function renderPager(pager, current, last) {
    pager.textContent = "";
    if (last <= 1) { return; }
    pager.appendChild(pagerItem("\u00AB", current - 1, { disabled: current === 1, label: "Page pr\u00e9c\u00e9dente" }));
    pageItems(current, last).forEach(function (p) {
      pager.appendChild(p === null ? pagerItem("\u2026", null, { disabled: true }) : pagerItem(String(p), p, { active: p === current }));
    });
    pager.appendChild(pagerItem("\u00BB", current + 1, { disabled: current === last, label: "Page suivante" }));
  }

  function onPageClick(pager, callback) {
    pager.addEventListener("click", function (e) {
      var btn = e.target.closest("button[data-page]");
      if (btn) { callback(Number(btn.dataset.page)); }
    });
  }

  // ---------- en-tetes triables ----------
  function renderSortIndicators(sort, order) {
    Array.prototype.forEach.call(document.querySelectorAll("th[data-sort]"), function (th) {
      var active = th.dataset.sort === sort;
      th.setAttribute("aria-sort", active ? (order === "asc" ? "ascending" : "descending") : "none");
      th.querySelector(".lw-arrows").textContent = active ? (order === "asc" ? "\u25B2" : "\u25BC") : "\u25B2\u25BC";
    });
  }

  function nextOrder(state, key, defaultDescKey) {
    if (state.sort === key) { return state.order === "desc" ? "asc" : "desc"; }
    return key === defaultDescKey ? "desc" : "asc";
  }

  // ---------- historique des recherches ----------
  function frDate(iso) {
    var p = iso.split("-");
    return p.length === 3 ? p[2] + "/" + p[1] + "/" + p[0] : iso;
  }

  function describeSearch(entry) {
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

  function searchLink(entry) {
    var f = entry.filters || {};
    var params = new URLSearchParams();
    if (entry.query_text) { params.set("q", entry.query_text); }
    (f.level || []).forEach(function (v) { params.append("level", v); });
    (f.service || []).forEach(function (v) { params.append("service", v); });
    if (f.date_from) { params.set("date_from", f.date_from); }
    if (f.date_to) { params.set("date_to", f.date_to); }
    return "/resultats?" + params.toString();
  }

  return {
    getJson: getJson, sendJson: sendJson, cell: cell, formatDateTime: formatDateTime, emptyRow: emptyRow,
    renderPager: renderPager, onPageClick: onPageClick, renderSortIndicators: renderSortIndicators,
    nextOrder: nextOrder, describeSearch: describeSearch, searchLink: searchLink
  };
})();
