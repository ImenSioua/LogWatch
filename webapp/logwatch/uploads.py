"""Route POST /upload (LW-49) : validation puis depot dans le dossier surveille par Logstash."""
import contextlib
import logging
import os
import uuid

from flask import Blueprint, current_app, g, jsonify, request
from pymongo.errors import PyMongoError
from redis.exceptions import RedisError
from werkzeug.utils import secure_filename

from . import storage
from .auth import UPLOAD_ROLES, role_required
from .validation import ValidationError, check_extension, disk_extension, normalize_file

bp = Blueprint("uploads", __name__)
log = logging.getLogger("logwatch.uploads")


def _error(code, message, status=400):
    return jsonify({"error": code, "message": message}), status


@bp.post("/upload")
@role_required(*UPLOAD_ROLES)
def upload():
    file = request.files.get("file")
    if file is None or not file.filename:
        return _error("no_file", "Aucun fichier recu : envoyez un champ multipart nomme 'file'.")

    original_name = secure_filename(file.filename) or "fichier"
    try:
        file_type = check_extension(original_name)
    except ValidationError as exc:
        return _error(exc.code, exc.message)

    # Le nom sur disque ne vient jamais de l'utilisateur : uuid + extension autorisee.
    # Les fichiers .part ne sont pas lus par Logstash (il ne surveille que *.csv, *.json, *.log).
    upload_dir = current_app.config["UPLOAD_DIR"]
    file_id = uuid.uuid4().hex
    raw_path = os.path.join(upload_dir, f"{file_id}.upload.part")
    disk_ext = disk_extension(file_type)  # un TXT est converti en CSV avant Logstash
    tmp_path = os.path.join(upload_dir, f"{file_id}.{disk_ext}.part")
    final_path = os.path.join(upload_dir, f"{file_id}.{disk_ext}")

    metadata_saved = False
    try:
        os.makedirs(upload_dir, exist_ok=True)
        file.save(raw_path)
        size_bytes = os.path.getsize(raw_path)
        if size_bytes == 0:
            raise ValidationError("empty_file", "Le fichier est vide.")
        info = normalize_file(raw_path, tmp_path, file_type)

        # 1) metadonnees (status pending)  2) job Redis  3) depot visible par Logstash.
        # Logstash ne voit le fichier qu'apres les deux premieres etapes : en cas d'echec,
        # rien n'est ingere et le client recoit une erreur claire.
        storage.save_file_metadata(storage.new_file_document(
            file_id, original_name, file_type, size_bytes, info.rows, uploaded_by=g.user["user_id"]))
        metadata_saved = True
        storage.enqueue_ingestion(file_id, file_type, info.rows)
        os.replace(tmp_path, final_path)  # atomique : Logstash ne voit jamais un fichier a moitie ecrit
    except ValidationError as exc:
        log.warning("Fichier refuse", extra={"context": {"file_id": file_id, "code": exc.code}})
        return _error(exc.code, exc.message)
    except OSError:
        log.error("Ecriture du fichier impossible", exc_info=True)
        if metadata_saved:
            storage.mark_failed(file_id, "Ecriture du fichier impossible")
        return _error("storage_error", "Impossible d'enregistrer le fichier.", 500)
    except (PyMongoError, RedisError):
        log.error("Service indisponible pendant l'upload", exc_info=True,
                  extra={"context": {"file_id": file_id}})
        if metadata_saved:
            storage.mark_failed(file_id, "File d'attente indisponible")
        return _error("service_unavailable",
                      "Service temporairement indisponible, reessayez dans un instant.", 503)
    finally:
        for path in (raw_path, tmp_path):
            with contextlib.suppress(FileNotFoundError):
                os.remove(path)

    log.info("Fichier accepte", extra={"context": {
        "file_id": file_id, "file_type": file_type, "size_bytes": size_bytes, "rows": info.rows}})
    return jsonify({
        "file_id": file_id,
        "original_name": original_name,
        "file_type": file_type,
        "size_bytes": size_bytes,
        "rows": info.rows,
        "status": storage.STATUS_PENDING,
        "message": "Fichier accepte : ingestion en cours.",
    }), 202
