"""Administration d'OpsSentinel en ligne de commande : secrets, comptes et remise à zéro de la démo.

    uv run opssentinel-admin init                    # crée .env si besoin, génère les jetons, fixe le mot de passe admin
    uv run opssentinel-admin token                   # affiche un jeton aléatoire
    uv run opssentinel-admin create-user alice --role operator
    uv run opssentinel-admin set-password alice
    uv run opssentinel-admin list-users
    uv run opssentinel-admin reset-demo-data --yes   # vide incidents, propositions et journal ; garde les comptes

Les commandes de comptes travaillent sur la base OPSSENTINEL_DB (fichier .env), la même que l'API.
"""

from __future__ import annotations

import argparse
import getpass
import os
import secrets
import shutil
import sys
from pathlib import Path

from dotenv import find_dotenv, load_dotenv

from opssentinel.api.auth import ROLES, UserStore
from opssentinel.api.db import Database

ENV_FILE = Path(".env")
EXAMPLE = Path(".env.example")
GENERATED = ("OPSSENTINEL_AGENT_TOKEN", "OPSSENTINEL_ACTUATOR_TOKEN")


def new_token() -> str:
    return secrets.token_urlsafe(32)  # 256 bits, 43 caractères


def read_env(path: Path) -> dict[str, str]:
    values = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, _, value = line.partition("=")
                values[key.strip()] = value.strip()
    return values


def set_env(path: Path, updates: dict[str, str]) -> None:
    """Écrit les valeurs dans .env : remplit les clés vides, ajoute les absentes, ne touche pas au reste."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    done = set()
    for i, line in enumerate(lines):
        key = line.partition("=")[0].strip()
        if key in updates and not line.lstrip().startswith("#"):
            lines[i] = f"{key}={updates[key]}"
            done.add(key)
    lines += [f"{key}={value}" for key, value in updates.items() if key not in done]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    if os.name == "posix":
        path.chmod(0o600)  # secrets : lisibles par leur seul propriétaire


def ask_password(stdin: bool, label: str = "Mot de passe") -> str:
    if stdin:
        return sys.stdin.readline().rstrip("\n")
    first = getpass.getpass(f"{label} : ")
    if first != getpass.getpass("Encore une fois : "):
        raise SystemExit("Les deux saisies sont différentes.")
    return first


def users() -> UserStore:
    path = os.environ.get("OPSSENTINEL_DB", "")
    if not path or path == ":memory:":
        raise SystemExit("OPSSENTINEL_DB n'est pas défini : ajoute OPSSENTINEL_DB=data/opssentinel.db dans .env")
    return UserStore(Database(path), int(os.environ.get("OPSSENTINEL_MIN_PASSWORD_LENGTH") or 12))


def cmd_init(args: argparse.Namespace) -> None:
    if not ENV_FILE.exists():
        if not EXAMPLE.exists():
            raise SystemExit("Ni .env ni .env.example ici : lance la commande à la racine du dépôt.")
        shutil.copyfile(EXAMPLE, ENV_FILE)
        print("Fichier .env créé à partir de .env.example")
    current = read_env(ENV_FILE)
    updates = {key: new_token() for key in GENERATED if not current.get(key)}
    if not current.get("OPSSENTINEL_DB"):
        updates["OPSSENTINEL_DB"] = "data/opssentinel.db"
    if not current.get("OPSSENTINEL_ADMIN_USER"):
        updates["OPSSENTINEL_ADMIN_USER"] = "admin"
    if not current.get("OPSSENTINEL_ADMIN_PASSWORD"):
        if args.generate_password:
            password = secrets.token_urlsafe(12)
            print(f"Mot de passe administrateur généré (à noter) : {password}")
        else:
            print("Choisis le mot de passe de l'administrateur (12 caractères minimum).")
            password = ask_password(args.password_stdin)
        UserStore(Database(":memory:")).check_password(password)
        updates["OPSSENTINEL_ADMIN_PASSWORD"] = password
    if updates:
        set_env(ENV_FILE, updates)
    shown = ", ".join(k for k in updates if k != "OPSSENTINEL_ADMIN_PASSWORD") or "rien"
    print(f".env à jour (ajouté : {shown}). Le compte administrateur est créé au premier démarrage de l'API "
          "(s'il n'existe encore aucun administrateur).")


def cmd_token(args: argparse.Namespace) -> None:
    print(new_token())


def cmd_create_user(args: argparse.Namespace) -> None:
    store = users()
    try:
        user = store.create(args.username, ask_password(args.password_stdin), args.role)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    print(f"Compte créé : {user.username} ({user.role})")


def cmd_set_password(args: argparse.Namespace) -> None:
    store = users()
    if store.get(args.username) is None:
        raise SystemExit(f"Compte inconnu : {args.username}")
    try:
        store.set_password(args.username.strip().lower(), ask_password(args.password_stdin, "Nouveau mot de passe"))
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    Database(os.environ["OPSSENTINEL_DB"]).execute("DELETE FROM sessions WHERE username = ?",
                                                   (args.username.strip().lower(),))
    print("Mot de passe changé ; les sessions ouvertes de ce compte sont fermées.")


def cmd_list_users(args: argparse.Namespace) -> None:
    rows = users().list()
    if not any(u.role == "admin" for u in rows):
        print("Aucun administrateur pour l'instant : il sera créé au prochain démarrage de l'API (compte du .env),"
              " ou : opssentinel-admin create-user <nom> --role admin")
    for u in rows:
        state = "désactivé" if u.disabled else "actif"
        last = u.last_login.strftime("%Y-%m-%d %H:%M") if u.last_login else "jamais"
        print(f"{u.username:20s} {u.role:9s} {state:10s} dernière connexion : {last}")


def cmd_reset_demo_data(args: argparse.Namespace) -> None:
    if not args.yes:
        raise SystemExit("Efface incidents, alertes, preuves, diagnostics, propositions et journal. "
                         "Ajoute --yes pour confirmer (les comptes sont conservés).")
    users()  # vérifie OPSSENTINEL_DB
    db = Database(os.environ["OPSSENTINEL_DB"])
    db.execute("DELETE FROM documents")
    db.execute("DELETE FROM audit")
    print("Données de démonstration effacées ; comptes et sessions conservés.")


def main(argv: list[str] | None = None) -> None:
    load_dotenv(find_dotenv(usecwd=True), override=False)
    parser = argparse.ArgumentParser(prog="opssentinel-admin", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("init", help="prépare .env : jetons de service et mot de passe administrateur")
    p.add_argument("--generate-password", action="store_true", help="génère le mot de passe admin")
    p.add_argument("--password-stdin", action="store_true")
    p.set_defaults(run=cmd_init)
    sub.add_parser("token", help="affiche un nouveau jeton aléatoire").set_defaults(run=cmd_token)
    p = sub.add_parser("create-user", help="crée un compte")
    p.add_argument("username")
    p.add_argument("--role", choices=ROLES, required=True)
    p.add_argument("--password-stdin", action="store_true")
    p.set_defaults(run=cmd_create_user)
    p = sub.add_parser("set-password", help="change le mot de passe d'un compte")
    p.add_argument("username")
    p.add_argument("--password-stdin", action="store_true")
    p.set_defaults(run=cmd_set_password)
    sub.add_parser("list-users", help="liste les comptes").set_defaults(run=cmd_list_users)
    p = sub.add_parser("reset-demo-data", help="vide les données de démonstration (garde les comptes)")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(run=cmd_reset_demo_data)
    args = parser.parse_args(argv)
    args.run(args)


if __name__ == "__main__":
    main()
