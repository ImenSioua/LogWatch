"""Creation d'un compte en ligne de commande (LW-60).

Exemple (le mot de passe est demande de facon interactive, jamais ecrit dans Git) :
    docker compose exec webapp python -m logwatch.create_user --username imen --role admin
Pour un script : definir la variable LOGWATCH_NEW_PASSWORD.
"""
import argparse
import getpass
import os
import sys

from . import create_app, storage
from .auth import ROLES, UserError, create_user


def read_password():
    password = os.environ.get("LOGWATCH_NEW_PASSWORD")
    if password:
        return password
    password = getpass.getpass("Mot de passe : ")
    if password != getpass.getpass("Confirmez le mot de passe : "):
        raise UserError("password_mismatch", "Les deux mots de passe sont differents.")
    return password


def main(argv=None):
    parser = argparse.ArgumentParser(description="Creer un compte LogWatch")
    parser.add_argument("--username", required=True)
    parser.add_argument("--role", required=True, choices=ROLES)
    parser.add_argument("--email")
    args = parser.parse_args(argv)

    app = create_app(run_startup_checks=False)
    try:
        password = read_password()
        with app.app_context():
            storage.ensure_users_indexes(storage.users_collection())
            user = create_user(args.username, password, args.role, args.email)
    except UserError as exc:
        print(f"Erreur : {exc.message}", file=sys.stderr)
        return 1
    print(f"Compte cree : {user['username']} (role {user['role']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
