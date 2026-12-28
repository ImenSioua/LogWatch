"""Validation et normalisation des fichiers de logs avant ingestion (LW-47).

Un fichier invalide n'est jamais copie dans le dossier surveille par Logstash.
Le fichier accepte est reecrit en UTF-8, fins de ligne LF, sans BOM, car Logstash
lit le fichier ligne par ligne et un "\\r" final fausserait la derniere colonne.
"""
import csv
import json
from dataclasses import dataclass

# En-tete exact attendu pour les CSV (doit rester identique a logstash/pipeline/csv.conf)
CSV_COLUMNS = ["timestamp", "level", "service", "message", "ip", "user", "response_time_ms"]
ALLOWED_EXTENSIONS = {"csv", "json", "txt"}
TXT_LINE_FORMAT = "AAAA-MM-JJThh:mm:ssZ NIVEAU service message"


class ValidationError(Exception):
    """Erreur de validation avec un code stable et un message clair pour l'utilisateur."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class FileInfo:
    file_type: str
    rows: int


def check_extension(filename):
    """Retourne l'extension autorisee (csv, json ou txt) ou leve ValidationError."""
    ext = filename.rsplit(".", 1)[1].lower() if "." in filename else ""
    if ext not in ALLOWED_EXTENSIONS:
        raise ValidationError(
            "unsupported_format",
            "Extension non autorisee : formats acceptes .csv, .json et .txt.",
        )
    return ext


def _normalize_csv(fin, fout):
    header_seen = False
    rows = 0
    expected = ",".join(CSV_COLUMNS)
    for number, raw in enumerate(fin, start=1):
        line = raw.rstrip("\n")
        if not line.strip():
            continue
        try:
            values = next(csv.reader([line], strict=True))
        except csv.Error as exc:
            raise ValidationError("invalid_csv_row", f"Ligne {number} : CSV mal forme ({exc}).") from exc
        if not header_seen:
            header = [v.strip() for v in values]
            if header != CSV_COLUMNS:
                raise ValidationError(
                    "invalid_csv_header",
                    f"En-tete invalide : attendu {expected} ; recu {','.join(header)}.",
                )
            header_seen = True
            fout.write(expected + "\n")
            continue
        if len(values) != len(CSV_COLUMNS):
            raise ValidationError(
                "invalid_csv_row",
                f"Ligne {number} : {len(values)} colonne(s) au lieu de {len(CSV_COLUMNS)}.",
            )
        fout.write(line + "\n")
        rows += 1
    if not header_seen:
        raise ValidationError("empty_file", "Le fichier est vide.")
    if rows == 0:
        raise ValidationError("no_data", "Le fichier ne contient aucune ligne de donnees.")
    return rows


def _normalize_json(fin, fout):
    rows = 0
    for number, raw in enumerate(fin, start=1):
        line = raw.strip()
        if not line:
            continue
        if rows == 0 and line.startswith("["):
            raise ValidationError(
                "json_array_not_supported",
                "Tableau JSON non supporte : fournissez un objet JSON par ligne (format NDJSON).",
            )
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValidationError(
                "invalid_json",
                f"Ligne {number} : JSON invalide ({exc.msg}, colonne {exc.colno}).",
            ) from exc
        if not isinstance(obj, dict):
            raise ValidationError("invalid_json", f"Ligne {number} : un objet JSON est attendu.")
        fout.write(line + "\n")
        rows += 1
    if rows == 0:
        raise ValidationError("empty_file", "Le fichier est vide.")
    return rows


def _normalize_txt(fin, fout):
    """Un log par ligne : "date NIVEAU service message". Converti en CSV (meme pipeline que les CSV)."""
    writer = csv.writer(fout, lineterminator="\n")
    writer.writerow(CSV_COLUMNS)
    rows = 0
    for number, raw in enumerate(fin, start=1):
        line = raw.strip()
        if not line:
            continue
        parts = line.split(None, 3)
        if len(parts) < 4:
            raise ValidationError(
                "invalid_txt_row",
                f"Ligne {number} : format attendu \"{TXT_LINE_FORMAT}\" (4 elements separes par des espaces).",
            )
        timestamp, level, service, message = parts
        writer.writerow([timestamp, level, service, message, "", "", ""])
        rows += 1
    if rows == 0:
        raise ValidationError("empty_file", "Le fichier est vide.")
    return rows


def disk_extension(file_type):
    """Extension du fichier depose pour Logstash : un TXT est converti en CSV."""
    return "csv" if file_type == "txt" else file_type


def normalize_file(src, dst, file_type):
    """Valide src et ecrit sa version normalisee dans dst. Retourne un FileInfo."""
    try:
        with open(src, "r", encoding="utf-8-sig", newline=None) as fin, \
                open(dst, "w", encoding="utf-8", newline="\n") as fout:
            if file_type == "csv":
                rows = _normalize_csv(fin, fout)
            elif file_type == "txt":
                rows = _normalize_txt(fin, fout)
            else:
                rows = _normalize_json(fin, fout)
    except UnicodeDecodeError as exc:
        raise ValidationError("invalid_encoding", "Le fichier doit etre encode en UTF-8.") from exc
    return FileInfo(file_type=file_type, rows=rows)
