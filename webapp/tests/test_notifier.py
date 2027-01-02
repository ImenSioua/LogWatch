import smtplib
import zlib
from datetime import datetime, timezone

import pytest
from conftest import FakeCollection, FakeRedis, attach_fakes, login_as
from test_alert_engine import ScriptedES

from logwatch import alert_worker, create_app, notifier
from logwatch.alert_engine import histogram
from logwatch.chart import render_chart
from logwatch.mailer import MailError, build_email, fill, is_valid_address, parse_addresses, send_email

NOW = datetime(2026, 12, 31, 10, 0, tzinfo=timezone.utc)
CFG = {"SMTP_HOST": "smtp.test", "SMTP_PORT": 25, "SMTP_USER": "", "SMTP_PASSWORD": "", "SMTP_STARTTLS": False,
       "SMTP_FROM": "logwatch@test", "SMTP_TIMEOUT_S": 5, "ALERT_EMAIL_TO": "", "APP_BASE_URL": "http://app:8000"}
RESULT = {"triggered": True, "value": 7, "window": "5m", "message": "7 logs dans la fenetre",
          "samples": [{"@timestamp": "2026-12-31T09:58:00Z", "level": "ERROR", "service": "api", "message": "boom"}]}


def make_rule(**changes):
    rule = {"rule_id": "r1", "name": "Erreurs", "description": "", "severity": "High", "window": "15m",
            "es_query": "level:ERROR", "condition": {"type": "threshold", "agg": "count", "operator": ">",
                                                      "threshold": 5},
            "cooldown_minutes": 30, "enabled": True, "channels": ["email"], "email_recipients": ["ops@test.fr"]}
    rule.update(changes)
    return rule


class SmtpBox:
    """Faux serveur SMTP : garde les emails envoyes et peut simuler une panne (un objet par test)."""

    def __init__(self):
        self.sent = []
        self.fail = None
        self.started_tls = False
        self.logged_in = None

    def connect(self, host, port, timeout=None):
        return FakeConnection(self)


class FakeConnection:
    def __init__(self, box):
        self.box = box

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self, context=None):
        self.box.started_tls = True

    def login(self, user, password):
        self.box.logged_in = (user, password)

    def send_message(self, message):
        if self.box.fail:
            raise self.box.fail
        self.box.sent.append(message)


@pytest.fixture(autouse=True)
def smtp(monkeypatch):
    box = SmtpBox()
    monkeypatch.setattr(smtplib, "SMTP", box.connect)
    return box


# ---------- graphique ----------

def test_chart_is_a_valid_png():
    png = render_chart([1, 5, 0, 9], threshold=4, labels={0: "10:00", 3: "10:45"})
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert b"IHDR" in png
    assert b"IDAT" in png
    assert png.endswith(b"IEND\xaeB`\x82")
    idat = png[png.index(b"IDAT") + 4:png.index(b"IEND") - 8]
    assert len(zlib.decompress(idat)) == 300 * (1 + 640 * 3)


def test_chart_handles_empty_and_zero_data():
    assert render_chart([]).startswith(b"\x89PNG")
    assert render_chart([0, 0, 0]).startswith(b"\x89PNG")


# ---------- histogramme ----------

class HistES:
    def __init__(self, counts, metric=None):
        self.counts, self.metric, self.kwargs = counts, metric, None

    def search(self, **kwargs):
        self.kwargs = kwargs
        buckets = []
        for i, count in enumerate(self.counts):
            bucket = {"key": 1_000_000 + i * 60_000, "doc_count": count}
            if self.metric is not None:
                bucket["v"] = {"value": self.metric[i]}
            buckets.append(bucket)
        return {"aggregations": {"h": {"buckets": buckets}}}


def test_histogram_counts_logs_per_bucket():
    es = HistES([2, 0, 5])
    data = histogram(make_rule(), es)
    assert data["values"] == [2, 0, 5]
    assert data["threshold"] == 5
    assert data["unit"] == "nombre de logs"
    hist = es.kwargs["aggs"]["h"]["date_histogram"]
    assert hist["fixed_interval"] == "75s"  # 15 min / 12 tranches
    assert hist["min_doc_count"] == 0
    assert es.kwargs["query"]["bool"]["filter"][1]["query_string"]["query"] == "level:ERROR"


def test_histogram_uses_the_metric_of_a_numeric_threshold():
    rule = make_rule(condition={"type": "threshold", "agg": "avg", "field": "response_time_ms",
                                "operator": ">", "threshold": 3000})
    data = histogram(rule, HistES([3, 4], metric=[1200.0, None]))
    assert data["values"] == [1200.0, 0]
    assert data["unit"] == "moyenne de response_time_ms"


def test_histogram_anomaly_covers_seven_windows_and_has_no_threshold():
    es = HistES([1])
    data = histogram(make_rule(condition={"type": "anomaly", "factor": 3}, window="5m"), es)
    assert data["threshold"] is None
    assert es.kwargs["query"]["bool"]["filter"][0]["range"]["@timestamp"]["gte"] == "now-35m"


# ---------- template et email ----------

def test_fill_replaces_known_names_only():
    assert fill("{a} et {b} {__class__}", {"a": 1}) == "1 et {b} {__class__}"


def test_parse_addresses_ignores_invalid_ones():
    assert parse_addresses("a@x.fr, b@y.fr; pas-une-adresse ,c@z.org") == ["a@x.fr", "b@y.fr", "c@z.org"]
    assert parse_addresses("") == []


@pytest.mark.parametrize("address", ["a@x.fr", "prenom.nom@sous.domaine.example.com", "a+tag@x.io"])
def test_valid_addresses(address):
    assert is_valid_address(address)


@pytest.mark.parametrize("address", ["", "sans-arobase", "a@b", "a@@b.fr", "a b@x.fr", "a@x..fr", "a@.fr",
                                     "a@x.fr.", "a@" + "b" * 300 + ".fr"])
def test_invalid_addresses(address):
    assert not is_valid_address(address)


def test_address_check_stays_fast_on_hostile_input():
    assert not is_valid_address("a@" + "b." * 120 + " x")


def test_build_email_default_template_and_attachment():
    values = notifier.template_values(CFG, make_rule(), RESULT, NOW)
    message = build_email(CFG, ["ops@test.fr"], None, None, values, b"PNGDATA")
    assert message["Subject"] == "[LogWatch] [High] Erreurs"
    assert message["To"] == "ops@test.fr"
    body = message.get_body().get_content()
    assert "Erreurs" in body
    assert "7 logs dans la fenetre" in body
    assert "/resultats?" in body
    assert "boom" in body
    assert "31/12/2026 10:00:00 UTC" in body
    attachment = next(message.iter_attachments())
    assert attachment.get_content_type() == "image/png"
    assert attachment.get_filename() == "graphique-alerte.png"


def test_build_email_custom_template_and_subject_on_one_line():
    values = {"rule_name": "A\r\nBcc: x@evil.fr", "severity": "Low"}
    message = build_email(CFG, ["a@b.fr"], "{severity} - {rule_name}", "Regle {rule_name}", values)
    assert "\n" not in message["Subject"]
    assert "\r" not in message["Subject"]
    assert message.get_body().get_content().startswith("Regle A")
    assert list(message.iter_attachments()) == []


def test_search_link_points_to_the_results_page_with_the_rule_query():
    link = notifier.search_link(CFG, make_rule(), NOW)
    assert link.startswith("http://app:8000/resultats?")
    assert "q=level%3AERROR" in link
    assert "date_from=2026-12-31T09%3A45%3A00Z" in link
    assert "date_to=2026-12-31T10%3A00%3A00Z" in link
    assert "q=" not in notifier.search_link(CFG, make_rule(es_query=""), NOW)


# ---------- envoi SMTP ----------

def test_send_email_uses_starttls_and_login_when_configured(smtp):
    cfg = {**CFG, "SMTP_STARTTLS": True, "SMTP_USER": "u", "SMTP_PASSWORD": "p"}
    send_email(cfg, build_email(cfg, ["a@b.fr"], None, None, {}))
    assert smtp.started_tls
    assert smtp.logged_in == ("u", "p")
    assert len(smtp.sent) == 1


def test_tls_context_verifies_the_server_certificate():
    from logwatch.mailer import _tls_context
    context = _tls_context()
    assert context.verify_mode.name == "CERT_REQUIRED"
    assert context.check_hostname is True


def test_send_email_without_smtp_host_fails_clearly():
    with pytest.raises(MailError, match="SMTP_HOST"):
        send_email({**CFG, "SMTP_HOST": ""}, build_email(CFG, ["a@b.fr"], None, None, {}))


@pytest.mark.parametrize("error", [smtplib.SMTPRecipientsRefused({}), ConnectionRefusedError()])
def test_send_email_smtp_and_network_errors_become_mailerror(smtp, error):
    smtp.fail = error
    with pytest.raises(MailError):
        send_email(CFG, build_email(CFG, ["a@b.fr"], None, None, {}))


# ---------- notification d'une alerte ----------

def test_notify_sends_the_email_with_the_chart(smtp):
    records = notifier.notify(CFG, make_rule(), RESULT, HistES([1, 2, 3]), NOW)
    assert records[0]["status"] == "sent"
    assert records[0]["recipients"] == ["ops@test.fr"]
    assert len(list(smtp.sent[0].iter_attachments())) == 1


def test_notify_still_sends_when_the_chart_cannot_be_built(smtp):
    es = ScriptedES()
    es.fail = RuntimeError("es down")
    records = notifier.notify(CFG, make_rule(), RESULT, es, NOW)
    assert records[0]["status"] == "sent"
    assert list(smtp.sent[0].iter_attachments()) == []


def test_notify_uses_the_default_recipient_when_the_rule_has_none():
    rule = make_rule(email_recipients=[])
    records = notifier.notify({**CFG, "ALERT_EMAIL_TO": "astreinte@test.fr"}, rule, RESULT, HistES([1]), NOW)
    assert records[0]["recipients"] == ["astreinte@test.fr"]


def test_notify_without_any_recipient_is_skipped(smtp):
    records = notifier.notify(CFG, make_rule(email_recipients=[]), RESULT, HistES([1]), NOW)
    assert records[0]["status"] == "skipped"
    assert smtp.sent == []


def test_notify_records_a_smtp_failure(smtp):
    smtp.fail = ConnectionRefusedError()
    records = notifier.notify(CFG, make_rule(), RESULT, HistES([1]), NOW)
    assert records[0]["status"] == "failed"
    assert "ConnectionRefusedError" in records[0]["detail"]


def test_notify_ignores_rules_without_email_channel(smtp):
    assert notifier.notify(CFG, make_rule(channels=[]), RESULT, HistES([1]), NOW) == []
    assert notifier.notify(CFG, make_rule(channels=["webhook"]), RESULT, HistES([1]), NOW) == []
    assert smtp.sent == []


def test_test_notification_prefixes_the_subject(smtp):
    notifier.notify(CFG, make_rule(), RESULT, HistES([1]), NOW, test=True)
    assert smtp.sent[0]["Subject"] == "[TEST] [LogWatch] [High] Erreurs"


# ---------- worker ----------

def test_worker_notifies_once_and_stores_the_result_in_the_alert(smtp):
    alerts, redis = FakeCollection(), FakeRedis()
    es = ScriptedES([9])
    assert alert_worker.check_rule(make_rule(), alerts, redis, es, NOW, CFG) == "triggered"
    assert len(smtp.sent) == 1
    assert alerts.docs[0]["notifications"][0]["status"] == "sent"
    # incident encore ouvert : silencing, aucun nouvel email
    redis.values.clear()
    assert alert_worker.check_rule(make_rule(), alerts, redis, es, NOW, CFG) == "silenced"
    assert len(smtp.sent) == 1


def test_worker_keeps_the_alert_when_the_email_fails(smtp):
    smtp.fail = ConnectionRefusedError()
    alerts, redis = FakeCollection(), FakeRedis()
    assert alert_worker.check_rule(make_rule(), alerts, redis, ScriptedES([9]), NOW, CFG) == "triggered"
    assert alerts.docs[0]["status"] == "open"
    assert alerts.docs[0]["notifications"][0]["status"] == "failed"


def test_worker_without_cfg_does_not_notify(smtp):
    alerts, redis = FakeCollection(), FakeRedis()
    alert_worker.check_rule(make_rule(), alerts, redis, ScriptedES([9]), NOW)
    assert smtp.sent == []


# ---------- API ----------

@pytest.fixture
def app(tmp_path):
    app = create_app({"TESTING": True, "SECRET_KEY": "t", "WTF_CSRF_ENABLED": False,
                      "UPLOAD_DIR": str(tmp_path / "up"), **CFG}, run_startup_checks=False)
    attach_fakes(app)
    return app


def test_rule_accepts_and_cleans_the_email_settings(app):
    client = app.test_client()
    login_as(client, app)
    res = client.post("/api/v1/alert-rules", json={
        "name": "Regle email", "condition": {"type": "absence"}, "window": "5m", "severity": "Low",
        "channels": ["email"], "email_recipients": "a@x.fr, b@y.fr, a@x.fr", "email_subject": "Objet {rule_name}",
        "email_body": "Bonjour {message}"})
    body = res.get_json()
    assert res.status_code == 201
    assert body["email_recipients"] == ["a@x.fr", "b@y.fr"]
    assert body["email_subject"] == "Objet {rule_name}"
    assert body["email_body"] == "Bonjour {message}"


@pytest.mark.parametrize("changes", [{"email_recipients": ["pas-une-adresse"]}, {"email_recipients": [1]},
                                     {"email_recipients": [f"u{i}@x.fr" for i in range(11)]},
                                     {"email_subject": "x" * 201}, {"email_body": "x" * 2001}])
def test_rule_rejects_invalid_email_settings(app, changes):
    client = app.test_client()
    login_as(client, app)
    res = client.post("/api/v1/alert-rules", json={
        "name": "Regle email", "condition": {"type": "absence"}, "window": "5m", "severity": "Low", **changes})
    assert res.status_code == 400
    assert res.get_json()["error"] == "invalid_rule"


def test_test_notification_sends_an_email_without_creating_an_alert(app, monkeypatch, smtp):
    rule = make_rule(condition={"type": "absence"}, es_query="")
    app.extensions["alert_rules_collection"].insert_one(rule)
    monkeypatch.setattr("logwatch.alert_rules.es_client", lambda: ScriptedES([0]))
    client = app.test_client()
    login_as(client, app)
    res = client.post("/api/v1/alert-rules/r1/test-notification")
    assert res.status_code == 200
    assert res.get_json()["notifications"][0]["status"] == "sent"
    assert smtp.sent[0]["Subject"].startswith("[TEST]")
    assert app.extensions["alerts_collection"].docs == []


def test_test_notification_errors(app, monkeypatch):
    monkeypatch.setattr("logwatch.alert_rules.es_client", lambda: ScriptedES([0]))
    client = app.test_client()
    login_as(client, app)
    assert client.post("/api/v1/alert-rules/inconnue/test-notification").status_code == 404
    app.extensions["alert_rules_collection"].insert_one(make_rule(channels=[]))
    res = client.post("/api/v1/alert-rules/r1/test-notification")
    assert res.status_code == 400
    assert res.get_json()["error"] == "no_channel"


def test_test_notification_is_forbidden_for_analyste(app):
    app.extensions["alert_rules_collection"].insert_one(make_rule())
    client = app.test_client()
    login_as(client, app, role="analyste")
    assert client.post("/api/v1/alert-rules/r1/test-notification").status_code == 403


def test_rules_page_has_the_email_options(app):
    client = app.test_client()
    login_as(client, app)
    page = client.get("/alertes/regles").data.decode()
    for element in ("rule-recipients", "rule-subject", "rule-body", "email-options"):
        assert f'id="{element}"' in page
