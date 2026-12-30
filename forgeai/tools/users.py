"""Tenant and user administration CLI (bootstraps a production database that has no demo data).

  python -m forgeai.tools.users tenant create --slug acme --name "Acme Industrial"
  python -m forgeai.tools.users create --tenant acme --email admin@acme.example --role admin --name "Ada Admin"
  (prompts for the password; or set FORGE_NEW_USER_PASSWORD for automation)
"""
import argparse
import getpass
import os
import re

from sqlalchemy import select

from forgeai import models as m
from forgeai.bootstrap import migrate
from forgeai.db import session_scope
from forgeai.security import ROLES, hash_password, validate_password_strength

SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{1,38}[a-z0-9]$")


def create_tenant(slug: str, name: str) -> bool:
    """Create a tenant with the default pricing policy and discount tiers. Returns False if it already exists."""
    from forgeai import services as s
    from forgeai.pricing import PricingPolicy
    from forgeai.seed import TIERS

    if not SLUG.fullmatch(slug):
        raise SystemExit("Tenant slug must be 3-40 characters: lowercase letters, digits and hyphens")
    with session_scope() as session:
        if session.scalar(select(m.Tenant).where(m.Tenant.slug == slug)) is not None:
            return False
        tenant = m.Tenant(slug=slug, name=name.strip()[:200] or slug)
        session.add(tenant)
        session.flush()
        s.save_pricing_policy(session, tenant.id, PricingPolicy(), "cli", "initial policy")
        for tier, pct in TIERS:
            session.add(m.DiscountTier(tenant_id=tenant.id, name=tier, percent=pct))
        s.audit(session, tenant.id, "tenant_create", slug, "cli", "admin", "tenant", {"name": tenant.name})
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    create = sub.add_parser("create", help="create a user")
    create.add_argument("--tenant", required=True)
    create.add_argument("--email", required=True)
    create.add_argument("--name", required=True)
    create.add_argument("--role", choices=ROLES, required=True)
    tenant = sub.add_parser("tenant", help="tenant administration")
    tenant_sub = tenant.add_subparsers(dest="tenant_cmd", required=True)
    tenant_create = tenant_sub.add_parser("create")
    tenant_create.add_argument("--slug", required=True)
    tenant_create.add_argument("--name", required=True)
    args = parser.parse_args()
    migrate()
    if args.cmd == "tenant":
        created = create_tenant(args.slug, args.name)
        print(f"Created tenant {args.slug}" if created else f"Tenant {args.slug} already exists")
        return
    password = os.getenv("FORGE_NEW_USER_PASSWORD") or getpass.getpass("Password: ")
    validate_password_strength(password)
    email = args.email.strip().lower()
    with session_scope() as session:
        t = session.scalar(select(m.Tenant).where(m.Tenant.slug == args.tenant))
        if t is None:
            raise SystemExit(f"Unknown tenant {args.tenant} (create it with: python -m forgeai.tools.users tenant create)")
        if session.scalar(select(m.User).where(m.User.email == email)) is not None:
            raise SystemExit(f"User {email} already exists")
        session.add(m.User(tenant_id=t.id, email=email, name=args.name, role=args.role, password_hash=hash_password(password)))
    print(f"Created {args.role} {email} in tenant {args.tenant}")


if __name__ == "__main__":
    main()
