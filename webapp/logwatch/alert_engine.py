"""Evaluation d'une regle d'alerte contre Elasticsearch (LW-104, reutilisee par le worker LW-105).

Module sans Flask : il recoit un client Elasticsearch, ce qui permet au bouton "Tester" de l'API
et au worker separe d'utiliser exactement le meme calcul.
"""
import operator

LOGS_INDEX = "logs-saas-*"
WINDOWS = {"5m": 5, "15m": 15, "1h": 60, "24h": 1440}  # fenetre -> minutes
SAMPLE_SIZE = 5
ANOMALY_BASELINE_WINDOWS = 6  # l'anomalie se mesure par rapport aux 6 fenetres precedentes
_OPERATORS = {">": operator.gt, ">=": operator.ge, "<": operator.lt, "<=": operator.le, "==": operator.eq}
_AGG_LABELS = {"count": "nombre de logs", "avg": "moyenne", "max": "maximum", "min": "minimum", "sum": "somme"}


class InvalidQuery(Exception):
    """La requete Elasticsearch ou le motif (regex) de la regle n'est pas valide."""


def _check_query(es, filters):
    """Valide la requete meme si aucun index n'a de log dans la fenetre (Elasticsearch ignore alors la requete)."""
    check = es.indices.validate_query(index=LOGS_INDEX, query={"bool": {"filter": filters}},
                                      allow_no_indices=True)
    if not check.get("valid", True):
        raise InvalidQuery("requete ou motif invalide")


def _filters(rule, minutes, older=False):
    """Fenetre courante [now-w, now] ou, pour l'anomalie, les 6 fenetres d'avant [now-7w, now-w[."""
    if older:
        span = {"gte": f"now-{minutes * (ANOMALY_BASELINE_WINDOWS + 1)}m", "lt": f"now-{minutes}m"}
    else:
        span = {"gte": f"now-{minutes}m"}
    filters = [{"range": {"@timestamp": span}}]
    if rule.get("es_query"):
        filters.append({"query_string": {"query": rule["es_query"], "default_field": "message",
                                         "lenient": True}})
    return filters


def _pattern_filter(pattern):
    # regexp Lucene sur message.raw (messages de 512 caracteres au plus) : motif cherche n'importe ou
    return {"regexp": {"message.raw": {"value": f".*({pattern}).*", "case_insensitive": True}}}


def _search(es, filters, aggs=None, size=0):
    body = {"index": LOGS_INDEX, "query": {"bool": {"filter": filters}}, "size": size,
            "track_total_hits": True}
    if size:
        body.update(sort=[{"@timestamp": "desc"}], _source=["@timestamp", "level", "service", "message"])
    if aggs:
        body["aggs"] = aggs
    return es.search(**body)


def _total(resp):
    return resp["hits"]["total"]["value"]


def _samples(resp):
    return [h["_source"] for h in resp["hits"]["hits"]]


def evaluate_rule(rule, es):
    """Mesure la regle sur sa fenetre. Renvoie {triggered, value, message, samples}."""
    cond = rule["condition"]
    minutes = WINDOWS[rule["window"]]
    filters = _filters(rule, minutes)
    ctype = cond["type"]
    samples = []
    if rule.get("es_query"):
        _check_query(es, filters)
    if ctype == "pattern":
        _check_query(es, [_pattern_filter(cond["pattern"])])

    if ctype == "threshold" and cond["agg"] != "count":
        resp = _search(es, filters, aggs={"v": {cond["agg"]: {"field": cond["field"]}}}, size=SAMPLE_SIZE)
        value = resp.get("aggregations", {}).get("v", {}).get("value")
        samples = _samples(resp)
        triggered = value is not None and _OPERATORS[cond["operator"]](value, cond["threshold"])
        label = f"{_AGG_LABELS[cond['agg']]} de {cond['field']}"
        shown = "aucune donnee" if value is None else _fmt(value)
        text = f"{label} = {shown} (seuil : {cond['operator']} {_fmt(cond['threshold'])})"
    elif ctype == "threshold":
        resp = _search(es, filters, size=SAMPLE_SIZE)
        value = _total(resp)
        samples = _samples(resp)
        triggered = _OPERATORS[cond["operator"]](value, cond["threshold"])
        text = f"{value} logs dans la fenetre (seuil : {cond['operator']} {_fmt(cond['threshold'])})"
    elif ctype == "pattern":
        resp = _search(es, filters + [_pattern_filter(cond["pattern"])], size=SAMPLE_SIZE)
        value = _total(resp)
        samples = _samples(resp)
        triggered = value >= cond["min_matches"]
        text = f"{value} logs correspondent au motif (minimum : {cond['min_matches']})"
    elif ctype == "absence":
        value = _total(_search(es, filters))
        triggered = value == 0
        text = f"{value} logs recus dans la fenetre (alerte s'il n'y en a aucun)"
    else:  # anomaly
        value = _total(_search(es, filters))
        baseline = _total(_search(es, _filters(rule, minutes, older=True))) / ANOMALY_BASELINE_WINDOWS
        triggered = baseline > 0 and value >= cond["factor"] * baseline
        text = (f"{value} logs dans la fenetre contre {_fmt(baseline)} en moyenne "
                f"sur les fenetres precedentes (alerte a partir de x{_fmt(cond['factor'])})")

    verdict = "la regle se declencherait" if triggered else "la regle ne se declencherait pas"
    return {"triggered": bool(triggered), "value": value, "window": rule["window"],
            "message": f"{text} : {verdict}.", "samples": samples}


def _fmt(number):
    return str(int(number)) if float(number).is_integer() else f"{number:.2f}"


HISTOGRAM_BUCKETS = 12


def histogram(rule, es, now_ms=None):
    """Valeurs de la regle par tranche de temps, pour le graphique de l'email (LW-106).

    Renvoie {"values": [...], "starts_ms": [...], "threshold": nombre ou None, "unit": texte}.
    Fenetre de la regle, ou 7 fenetres pour l'anomalie (fenetre courante + 6 precedentes).
    """
    cond = rule["condition"]
    minutes = WINDOWS[rule["window"]]
    span = minutes * (ANOMALY_BASELINE_WINDOWS + 1) if cond["type"] == "anomaly" else minutes
    filters = [{"range": {"@timestamp": {"gte": f"now-{span}m"}}}]
    if rule.get("es_query"):
        filters.append({"query_string": {"query": rule["es_query"], "default_field": "message",
                                         "lenient": True}})
    if cond["type"] == "pattern":
        filters.append(_pattern_filter(cond["pattern"]))
    interval_s = max(1, span * 60 // HISTOGRAM_BUCKETS)
    hist = {"field": "@timestamp", "fixed_interval": f"{interval_s}s", "min_doc_count": 0,
            "extended_bounds": {"min": f"now-{span}m", "max": "now"}}
    metric = cond["type"] == "threshold" and cond["agg"] != "count"
    aggs = {"h": {"date_histogram": hist}}
    if metric:
        aggs["h"]["aggs"] = {"v": {cond["agg"]: {"field": cond["field"]}}}
    resp = es.search(index=LOGS_INDEX, query={"bool": {"filter": filters}}, size=0, aggs=aggs)
    values, starts = [], []
    for bucket in resp.get("aggregations", {}).get("h", {}).get("buckets", []):
        values.append((bucket["v"]["value"] or 0) if metric else bucket["doc_count"])
        starts.append(bucket["key"])
    unit = f"{_AGG_LABELS[cond['agg']]} de {cond['field']}" if metric else "nombre de logs"
    threshold = cond["threshold"] if cond["type"] == "threshold" else None
    return {"values": values, "starts_ms": starts, "threshold": threshold, "unit": unit,
            "interval_s": interval_s}
