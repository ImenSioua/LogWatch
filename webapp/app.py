"""Point d'entree : gunicorn app:app"""
from logwatch import create_app

app = create_app()
