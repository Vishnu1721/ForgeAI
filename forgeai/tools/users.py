"""User administration CLI (use this to create the first admin in production).

  python -m forgeai.tools.users create --tenant demo --email admin@company.example --role admin --name "Ada Admin"
  (prompts for the password; or set FORGE_NEW_USER_PASSWORD for automation)
"""
import argparse
import getpass
import os

from sqlalchemy import select

from forgeai import models as m
from forgeai.bootstrap import migrate
from forgeai.db import session_scope
from forgeai.security import ROLES, hash_password, validate_password_strength


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    create = sub.add_parser("create")
    create.add_argument("--tenant", required=True)
    create.add_argument("--email", required=True)
    create.add_argument("--name", required=True)
    create.add_argument("--role", choices=ROLES, required=True)
    args = parser.parse_args()
    password = os.getenv("FORGE_NEW_USER_PASSWORD") or getpass.getpass("Password: ")
    validate_password_strength(password)
    migrate()
    with session_scope() as session:
        tenant = session.scalar(select(m.Tenant).where(m.Tenant.slug == args.tenant))
        if tenant is None:
            raise SystemExit(f"Unknown tenant {args.tenant}")
        session.add(m.User(tenant_id=tenant.id, email=args.email.lower(), name=args.name, role=args.role, password_hash=hash_password(password)))
    print(f"Created {args.role} {args.email.lower()} in tenant {args.tenant}")


if __name__ == "__main__":
    main()
