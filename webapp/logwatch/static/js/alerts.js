/* Dashboard des alertes (LW-108, LW-115) : alertes actives en temps reel, historique, statistiques, actions. */
(function () {
  "use strict";

  var REFRESH_MS = 10000;
  var HISTORY_PAGE_SIZE = 10;
  var root = document.getElementById("alerts-root");
  var csrf = root.dataset.csrf;
  var canEdit = root.dataset.canEdit === "yes";
  var STATUS_LABELS = { open: "Ouverte", acknowledged: "Acquitt\u00e9e", snoozed: "Suspendue", resolved: "R\u00e9solue" };
  var STATUS_CLASS = { open: "text-bg-danger", acknowledged: "text-bg-primary", snoozed: "text-bg-secondary",
    resolved: "text-bg-success" };
  var SEVERITY_CLASS = { Low: "text-bg-secondary", Medium: "text-bg-info", High: "text-bg-warning", Critical: "text-bg-danger" };
  var SNOOZE_CHOICES = [[15, "15 min"], [60, "1 h"], [240, "4 h"], [1440, "24 h"]];
  var activeBody = document.getElementById("active-body");
  var historyBody = document.getElementById("history-body");
  var pager = document.getElementById("pager");
  var statusFilter = document.getElementById("history-status");
  var historyPage = 1;
  var openComments = {};  // alertes dont le panneau de commentaires est ouvert (conserve entre deux rafraichissements)
  var perDayChart = null;

  function byId(id) { return document.getElementById(id); }

  function showError(message) {
    var box = byId("alerts-error");
    box.textContent = message;
    box.classList.toggle("d-none", !message);
  }

  function badge(text, className) {
    var span = document.createElement("span");
    span.className = "badge " + className;
    span.textContent = text;
    return span;
  }

  function badgeCell(text, className) {
    var td = document.createElement("td");
    td.appendChild(badge(text, className));
    return td;
  }

  function formatDuration(minutes) {
    if (minutes === null || minutes === undefined) { return "-"; }
    var rounded = Math.round(minutes);
    if (rounded < 60) { return rounded + " min"; }
    var hours = Math.floor(rounded / 60);
    var rest = rounded % 60;
    return hours + " h" + (rest ? " " + String(rest).padStart(2, "0") : "");
  }

  function durationOf(alert) {
    if (!alert.resolved_at) { return null; }
    return (new Date(alert.resolved_at) - new Date(alert.triggered_at)) / 60000;
  }

  // ---------- actions ----------
  function act(alertId, action, payload) {
    return LW.sendJson("POST", "/api/v1/alerts/" + alertId + "/" + action, payload, csrf)
      .then(function () { showError(""); return refreshAll(); })
      .catch(function (err) { showError(err.message); return refreshAll(); });
  }

  function button(label, className, handler) {
    var b = document.createElement("button");
    b.type = "button";
    b.className = "btn btn-sm " + className;
    b.textContent = label;
    b.addEventListener("click", handler);
    return b;
  }

  function snoozeControl(alert) {
    var group = document.createElement("span");
    group.className = "d-inline-flex gap-1 me-1";
    var select = document.createElement("select");
    select.className = "form-select form-select-sm w-auto";
    select.setAttribute("aria-label", "Dur\u00e9e de la pause pour " + alert.rule_name);
    SNOOZE_CHOICES.forEach(function (choice) {
      var option = document.createElement("option");
      option.value = String(choice[0]);
      option.textContent = choice[1];
      select.appendChild(option);
    });
    group.appendChild(select);
    group.appendChild(button("Snooze", "btn-outline-secondary", function () {
      act(alert.alert_id, "snooze", { minutes: Number.parseInt(select.value, 10) });
    }));
    return group;
  }

  function actionsCell(alert) {
    var td = document.createElement("td");
    td.className = "text-nowrap";
    if (canEdit) {
      if (alert.status !== "acknowledged") {
        td.appendChild(button("Acknowledge", "btn-outline-primary me-1", function () { act(alert.alert_id, "acknowledge"); }));
      }
      td.appendChild(snoozeControl(alert));
      td.appendChild(button("Resolve", "btn-outline-success me-1", function () { act(alert.alert_id, "resolve"); }));
    }
    var count = alert.comments.length;
    td.appendChild(button("Commentaires (" + count + ")", "btn-outline-dark", function () {
      openComments[alert.alert_id] = !openComments[alert.alert_id];
      loadActive();
    }));
    return td;
  }

  function commentsRow(alert) {
    var tr = document.createElement("tr");
    var td = document.createElement("td");
    td.colSpan = 7;
    td.className = "bg-light";
    if (alert.comments.length === 0) {
      var none = document.createElement("p");
      none.className = "small text-muted mb-2";
      none.textContent = "Aucun commentaire pour cet incident.";
      td.appendChild(none);
    }
    alert.comments.forEach(function (c) {
      var p = document.createElement("p");
      p.className = "small mb-1";
      var who = document.createElement("strong");
      who.textContent = c.username + " (" + LW.formatDateTime(c.at) + ") : ";
      p.appendChild(who);
      p.appendChild(document.createTextNode(c.text));
      td.appendChild(p);
    });
    if (canEdit) {
      var group = document.createElement("div");
      group.className = "input-group input-group-sm mt-2";
      var input = document.createElement("input");
      input.type = "text";
      input.maxLength = 1000;
      input.className = "form-control";
      input.placeholder = "Ajouter un commentaire sur l'incident\u2026";
      input.setAttribute("aria-label", "Commentaire sur " + alert.rule_name);
      var send = function () {
        if (input.value.trim()) { act(alert.alert_id, "comments", { text: input.value }); }
      };
      input.addEventListener("keydown", function (e) { if (e.key === "Enter") { send(); } });
      group.appendChild(input);
      group.appendChild(button("Ajouter", "btn-primary", send));
      td.appendChild(group);
    }
    tr.appendChild(td);
    return tr;
  }

  // ---------- alertes actives ----------
  function renderActive(alerts) {
    activeBody.textContent = "";
    if (!alerts.length) { LW.emptyRow(activeBody, 7, "Aucune alerte active."); return; }
    alerts.forEach(function (alert) {
      var tr = document.createElement("tr");
      tr.appendChild(badgeCell(alert.severity, SEVERITY_CLASS[alert.severity] || "text-bg-secondary"));
      tr.appendChild(LW.cell(alert.rule_name));
      var status = STATUS_LABELS[alert.status];
      if (alert.status === "snoozed" && alert.snoozed_until) {
        status += " jusqu'\u00e0 " + new Date(alert.snoozed_until).toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" });
      }
      tr.appendChild(badgeCell(status, STATUS_CLASS[alert.status]));
      tr.appendChild(LW.cell(alert.message));
      tr.appendChild(LW.cell(String(alert.occurrences)));
      tr.appendChild(LW.cell(LW.formatDateTime(alert.triggered_at)));
      tr.appendChild(actionsCell(alert));
      activeBody.appendChild(tr);
      if (openComments[alert.alert_id]) { activeBody.appendChild(commentsRow(alert)); }
    });
  }

  function loadActive() {
    return LW.getJson("/api/v1/alerts?status=active&page_size=50").then(function (data) { renderActive(data.alerts); });
  }

  // ---------- historique ----------
  function renderHistory(data) {
    historyBody.textContent = "";
    if (!data.alerts.length) { LW.emptyRow(historyBody, 6, "Aucune alerte."); }
    data.alerts.forEach(function (alert) {
      var tr = document.createElement("tr");
      tr.appendChild(LW.cell(LW.formatDateTime(alert.triggered_at)));
      tr.appendChild(LW.cell(alert.rule_name));
      tr.appendChild(badgeCell(alert.severity, SEVERITY_CLASS[alert.severity] || "text-bg-secondary"));
      tr.appendChild(badgeCell(STATUS_LABELS[alert.status], STATUS_CLASS[alert.status]));
      tr.appendChild(LW.cell(alert.acknowledged_by || "-"));
      tr.appendChild(LW.cell(formatDuration(durationOf(alert))));
      historyBody.appendChild(tr);
    });
    LW.renderPager(pager, data.page, Math.max(1, Math.ceil(data.total / data.page_size)));
  }

  function loadHistory() {
    var url = "/api/v1/alerts?status=" + statusFilter.value + "&page=" + historyPage + "&page_size=" + HISTORY_PAGE_SIZE;
    return LW.getJson(url).then(renderHistory);
  }

  // ---------- statistiques ----------
  function renderStats(stats) {
    byId("kpi-active").textContent = String(stats.active);
    byId("kpi-total").textContent = String(stats.total);
    byId("kpi-resolved").textContent = String(stats.resolved);
    byId("kpi-mttr").textContent = formatDuration(stats.mttr_minutes);
    var labels = stats.per_day.map(function (d) { return d.date.slice(8, 10) + "/" + d.date.slice(5, 7); });
    var values = stats.per_day.map(function (d) { return d.count; });
    if (perDayChart) {
      perDayChart.data.labels = labels;
      perDayChart.data.datasets[0].data = values;
      perDayChart.update();
    } else {
      perDayChart = new Chart(byId("chart-per-day"), {
        type: "bar",
        data: { labels: labels, datasets: [{ label: "Alertes", data: values, backgroundColor: "#e8833a" }] },
        options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false } },
          scales: { y: { beginAtZero: true, ticks: { precision: 0 } } } }
      });
    }
    var top = byId("top-body");
    top.textContent = "";
    if (!stats.top_rules.length) { LW.emptyRow(top, 2, "Aucune alerte."); }
    stats.top_rules.forEach(function (row) {
      var tr = document.createElement("tr");
      tr.appendChild(LW.cell(row.rule_name));
      tr.appendChild(LW.cell(String(row.count), "text-end"));
      top.appendChild(tr);
    });
  }

  function refreshAll() {
    return Promise.all([loadActive(), loadHistory(), LW.getJson("/api/v1/alerts/stats").then(renderStats)])
      .then(function () { showError(""); })
      .catch(function (err) { showError(err.message); });
  }

  statusFilter.addEventListener("change", function () { historyPage = 1; loadHistory().catch(function (e) { showError(e.message); }); });
  LW.onPageClick(pager, function (page) { historyPage = page; loadHistory().catch(function (e) { showError(e.message); }); });

  refreshAll();
  window.setInterval(function () {
    // on ne rafraichit pas pendant qu'une personne choisit une duree ou tape un commentaire
    var focused = document.activeElement;
    if (focused && activeBody.contains(focused) && focused.tagName !== "BUTTON") { return; }
    refreshAll();
  }, REFRESH_MS);
})();