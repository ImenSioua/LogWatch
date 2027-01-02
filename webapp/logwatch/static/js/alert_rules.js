/* Page des regles d'alerte (LW-111) : formulaire de creation, test avant activation, liste. */
(function () {
  "use strict";

  var root = document.getElementById("rules-root");
  var csrf = root.dataset.csrf;
  var canEdit = root.dataset.canEdit === "yes";
  var body = document.getElementById("rules-body");
  var columns = canEdit ? 7 : 6;
  var CONDITION_LABELS = { threshold: "Seuil", pattern: "Pattern", absence: "Absence de logs", anomaly: "Anomalie" };
  var CHANNEL_LABELS = { email: "Email", webhook: "Webhook" };
  var WINDOW_LABELS = { "5m": "5 min", "15m": "15 min", "1h": "1 h", "24h": "24 h" };
  var AGG_LABELS = { count: "nombre de logs", avg: "moyenne", max: "maximum", min: "minimum", sum: "somme" };
  var SEVERITY_CLASS = { Low: "text-bg-secondary", Medium: "text-bg-info", High: "text-bg-warning", Critical: "text-bg-danger" };

  function el(id) { return document.getElementById(id); }

  function send(method, url, payload) {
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

  function show(box, message) {
    box.textContent = message;
    box.classList.toggle("d-none", !message);
  }

  function describe(rule) {
    var c = rule.condition;
    if (c.type === "threshold") {
      var what = c.agg === "count" ? AGG_LABELS.count : AGG_LABELS[c.agg] + " de " + c.field;
      return "Seuil : " + what + " " + c.operator + " " + c.threshold;
    }
    if (c.type === "pattern") { return "Pattern : " + c.pattern + " (min. " + c.min_matches + ")"; }
    if (c.type === "anomaly") { return "Anomalie : x" + c.factor + " la moyenne"; }
    return CONDITION_LABELS[c.type];
  }

  // ---------- liste ----------
  function actionButton(label, handler, className) {
    var b = document.createElement("button");
    b.type = "button";
    b.className = "btn btn-sm " + className;
    b.textContent = label;
    b.addEventListener("click", handler);
    return b;
  }

  function renderRow(rule) {
    var tr = document.createElement("tr");
    var name = LW.cell(rule.name);
    if (rule.description) { name.title = rule.description; }
    tr.appendChild(name);
    var sev = document.createElement("td");
    var badge = document.createElement("span");
    badge.className = "badge " + (SEVERITY_CLASS[rule.severity] || "text-bg-secondary");
    badge.textContent = rule.severity;
    sev.appendChild(badge);
    tr.appendChild(sev);
    var cond = describe(rule) + (rule.es_query ? " [" + rule.es_query + "]" : "");
    tr.appendChild(LW.cell(cond));
    tr.appendChild(LW.cell(WINDOW_LABELS[rule.window] || rule.window));
    tr.appendChild(LW.cell(rule.channels.map(function (c) { return CHANNEL_LABELS[c]; }).join(", ") || "-"));
    tr.appendChild(LW.cell(rule.enabled ? "Active" : "D\u00e9sactiv\u00e9e", rule.enabled ? "text-success" : "text-muted"));
    if (canEdit) {
      var actions = document.createElement("td");
      actions.className = "text-nowrap";
      actions.appendChild(actionButton("Tester", function () { testSaved(rule); }, "btn-outline-secondary me-1"));
      if (rule.channels.indexOf("email") >= 0) {
        actions.appendChild(actionButton("Email test", function () { testEmail(rule); }, "btn-outline-secondary me-1"));
      }
      actions.appendChild(actionButton(rule.enabled ? "D\u00e9sactiver" : "Activer", function () { toggle(rule); },
        "btn-outline-primary me-1"));
      actions.appendChild(actionButton("Supprimer", function () { remove(rule); }, "btn-outline-danger"));
      tr.appendChild(actions);
    }
    return tr;
  }

  function load() {
    LW.getJson("/api/v1/alert-rules").then(function (data) {
      show(el("list-error"), "");
      if (!data.rules.length) { LW.emptyRow(body, columns, "Aucune r\u00e8gle pour le moment."); return; }
      body.textContent = "";
      data.rules.forEach(function (rule) { body.appendChild(renderRow(rule)); });
    }).catch(function (err) {
      show(el("list-error"), err.message);
      LW.emptyRow(body, columns, "Liste indisponible.");
    });
  }

  function toggle(rule) {
    send("PATCH", "/api/v1/alert-rules/" + rule.rule_id, { enabled: !rule.enabled })
      .then(load).catch(function (err) { show(el("list-error"), err.message); });
  }

  function remove(rule) {
    if (!window.confirm("Supprimer la r\u00e8gle \u00ab " + rule.name + " \u00bb ?")) { return; }
    send("DELETE", "/api/v1/alert-rules/" + rule.rule_id)
      .then(load).catch(function (err) { show(el("list-error"), err.message); });
  }

  function testSaved(rule) {
    send("POST", "/api/v1/alert-rules/" + rule.rule_id + "/test")
      .then(function (res) { show(el("list-error"), ""); window.alert(rule.name + "\n\n" + res.message); })
      .catch(function (err) { show(el("list-error"), err.message); });
  }

  function testEmail(rule) {
    send("POST", "/api/v1/alert-rules/" + rule.rule_id + "/test-notification")
      .then(function (res) {
        show(el("list-error"), "");
        var lines = res.notifications.map(function (n) { return n.channel + " : " + n.status + " (" + n.detail + ")"; });
        window.alert(rule.name + "\n\n" + lines.join("\n"));
      })
      .catch(function (err) { show(el("list-error"), err.message); });
  }

  if (!canEdit) { load(); return; }

  // ---------- formulaire ----------
  var form = el("rule-form");
  var condType = el("cond-type");

  function syncGroups() {
    ["threshold", "pattern", "absence", "anomaly"].forEach(function (t) {
      el("group-" + t).classList.toggle("d-none", t !== condType.value);
    });
    el("th-field-box").classList.toggle("d-none", el("th-agg").value === "count");
    el("email-options").classList.toggle("d-none", !el("ch-email").checked);
  }
  condType.addEventListener("change", syncGroups);
  el("th-agg").addEventListener("change", syncGroups);
  el("ch-email").addEventListener("change", syncGroups);
  form.addEventListener("reset", function () {
    window.setTimeout(function () { syncGroups(); show(el("rule-error"), ""); show(el("test-result"), ""); }, 0);
  });

  function buildCondition() {
    var type = condType.value;
    if (type === "threshold") {
      var agg = el("th-agg").value;
      return { type: type, agg: agg, field: agg === "count" ? null : el("th-field").value,
        operator: el("th-operator").value, threshold: Number.parseFloat(el("th-value").value) };
    }
    if (type === "pattern") {
      return { type: type, pattern: el("pat-regex").value, min_matches: Number.parseInt(el("pat-min").value, 10) };
    }
    if (type === "anomaly") { return { type: type, factor: Number.parseFloat(el("an-factor").value) }; }
    return { type: type };
  }

  function buildRule() {
    var channels = ["email", "webhook"].filter(function (c) { return el("ch-" + c).checked; });
    return {
      name: el("rule-name").value, description: el("rule-description").value,
      condition: buildCondition(), window: el("rule-window").value, severity: el("rule-severity").value,
      es_query: el("rule-query").value, cooldown_minutes: Number.parseInt(el("rule-cooldown").value, 10),
      channels: channels, enabled: el("rule-enabled").checked,
      email_recipients: el("rule-recipients").value.split(",").map(function (a) { return a.trim(); }).filter(Boolean),
      email_subject: el("rule-subject").value, email_body: el("rule-body").value
    };
  }

  function busy(isBusy) {
    el("btn-test").disabled = isBusy;
    el("btn-save").disabled = isBusy;
  }

  el("btn-test").addEventListener("click", function () {
    show(el("rule-error"), "");
    show(el("test-result"), "");
    busy(true);
    send("POST", "/api/v1/alert-rules/test", buildRule()).then(function (res) {
      var box = el("test-result");
      box.className = "alert " + (res.triggered ? "alert-warning" : "alert-success");
      show(box, "Test : " + res.message);
    }).catch(function (err) { show(el("rule-error"), err.message); }).finally(function () { busy(false); });
  });

  form.addEventListener("submit", function (event) {
    event.preventDefault();
    show(el("rule-error"), "");
    show(el("test-result"), "");
    busy(true);
    send("POST", "/api/v1/alert-rules", buildRule()).then(function () {
      form.reset();
      var box = el("test-result");
      box.className = "alert alert-success";
      show(box, "R\u00e8gle enregistr\u00e9e.");
      load();
    }).catch(function (err) { show(el("rule-error"), err.message); }).finally(function () { busy(false); });
  });

  syncGroups();
  load();
})();
