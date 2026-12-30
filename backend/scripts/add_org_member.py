"""Add a user to an organization by e-mail: membership if they already logged in, otherwise an invite.

Usage (from backend/):
    python -m scripts.add_org_member --email anna@firma.pl --org-name "Rutkowski Development"
    python -m scripts.add_org_member --email anna@firma.pl --org-id <uuid> --role viewer --apply

Dry run unless --apply (prints the plan, writes nothing). Exit code 1 = error.

    profile exists (user logged in before)  -> create organization_members row with --role
                                               (or change the role if already in this organization)
    no profile yet                          -> create organization_invites row (or refresh a pending
                                               one: role + expiry). The backend accepts it automatically
                                               on the user's next request (case-insensitive e-mail
                                               match from the verified login token); no link/token
                                               has to be sent, so the token is not printed.

A user can belong to one organization only; a membership elsewhere is reported as an error.
Requires the 0002 schema (`alembic upgrade 0002` before the initial backfill).
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import secrets
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.config import get_settings
from app.models import ARCHIVE_ORGANIZATION_ID, Organization, OrganizationInvite, OrganizationMember, OrgRole, Profile

# Import registers all tables on Base.metadata.
import app.models.models  # noqa: F401

SCRIPT_ACTOR = "script:add_org_member"


@dataclass
class AddMemberReport:
    applied: bool = False
    actions: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _normalize(value: str | None) -> str:
    return " ".join((value or "").split()).casefold()


async def _resolve_organization(
    db: AsyncSession, org_id: str | None, org_name: str | None, report: AddMemberReport
) -> Organization | None:
    if org_id:
        organization = await db.get(Organization, org_id)
        if organization is None:
            report.errors.append(f"organization {org_id!r} not found")
        return organization
    matches = [
        org for org in (await db.execute(select(Organization))).scalars() if _normalize(org.name) == _normalize(org_name)
    ]
    if len(matches) != 1:
        report.errors.append(f"--org-name {org_name!r} matches {len(matches)} organizations (need 1; use --org-id)")
        return None
    return matches[0]


async def _add_member(
    db: AsyncSession,
    *,
    email: str,
    org_id: str | None,
    org_name: str | None,
    role: OrgRole,
    expires_days: int,
    report: AddMemberReport,
) -> None:
    organization = await _resolve_organization(db, org_id, org_name, report)
    if organization is None:
        return
    if organization.id == ARCHIVE_ORGANIZATION_ID:
        report.errors.append("The archive cannot have members or invitations.")
        return
    email_key = email.strip().lower()
    profiles = list(
        (await db.execute(select(Profile).where(func.lower(Profile.email) == email_key))).scalars()
    )
    if len(profiles) > 1:
        report.errors.append(f"{email!r} matches {len(profiles)} profiles; fix profiles first")
        return

    if profiles:
        profile = profiles[0]
        member = (
            await db.execute(select(OrganizationMember).where(OrganizationMember.user_id == profile.user_id))
        ).scalar_one_or_none()
        if member is not None and member.organization_id != organization.id:
            report.errors.append(
                f"{profile.email} already belongs to another organization ({member.organization_id})"
            )
            return
        if member is None:
            db.add(OrganizationMember(organization_id=organization.id, user_id=profile.user_id, role=role))
            report.actions.append(f"add {profile.email} ({profile.user_id}) to {organization.name!r} as {role.value}")
        elif OrgRole(member.role) != role:
            report.actions.append(
                f"change role of {profile.email} in {organization.name!r}: {OrgRole(member.role).value} -> {role.value}"
            )
            member.role = role
        else:
            report.actions.append(f"no change: {profile.email} is already {role.value} in {organization.name!r}")
        return

    expires_at = datetime.now(UTC) + timedelta(days=expires_days)
    pending = (
        await db.execute(
            select(OrganizationInvite).where(
                OrganizationInvite.organization_id == organization.id,
                func.lower(OrganizationInvite.email) == email_key,
                OrganizationInvite.accepted_at.is_(None),
            )
        )
    ).scalars().first()
    if pending is not None:
        pending.role = role
        pending.expires_at = expires_at
        report.actions.append(
            f"refresh pending invite for {email_key} to {organization.name!r}: {role.value}, "
            f"expires {expires_at:%Y-%m-%d}"
        )
        return
    db.add(
        OrganizationInvite(
            organization_id=organization.id,
            email=email_key,
            role=role,
            token_hash=hashlib.sha256(secrets.token_urlsafe(32).encode()).hexdigest(),
            expires_at=expires_at,
            created_by_user_id=SCRIPT_ACTOR,
        )
    )
    report.actions.append(
        f"invite {email_key} to {organization.name!r} as {role.value}, expires {expires_at:%Y-%m-%d} "
        "(accepted automatically at first login with this e-mail)"
    )


async def run_add_member(
    database_url: str,
    *,
    email: str,
    org_id: str | None = None,
    org_name: str | None = None,
    role: OrgRole = OrgRole.member,
    expires_days: int = 14,
    apply: bool = False,
) -> AddMemberReport:
    report = AddMemberReport()
    if "@" not in email:
        report.errors.append(f"invalid e-mail {email!r}")
        return report
    if bool(org_id) == bool(org_name):
        report.errors.append("pass exactly one of --org-id / --org-name")
        return report
    engine = create_async_engine(database_url, future=True)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as db:
            await _add_member(
                db,
                email=email,
                org_id=org_id,
                org_name=org_name,
                role=role,
                expires_days=expires_days,
                report=report,
            )
            if apply and not report.errors:
                await db.commit()
                report.applied = True
            else:
                await db.rollback()
    finally:
        await engine.dispose()
    return report


def _print_report(report: AddMemberReport) -> None:
    print(f"== {'APPLIED' if report.applied else 'DRY RUN (nothing written; use --apply)'}")
    for line in report.actions:
        print(f"  {line}")
    for error in report.errors:
        print(f"ERROR: {error}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--email", required=True, help="user's login e-mail (case-insensitive)")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--org-id", help="organization id")
    target.add_argument("--org-name", help="organization name (must be unique)")
    parser.add_argument("--role", choices=[r.value for r in OrgRole], default=OrgRole.member.value)
    parser.add_argument("--expires-days", type=int, default=14, help="invite validity (default 14)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", default=True, help="report only (default)")
    mode.add_argument("--apply", action="store_true", help="write changes")
    args = parser.parse_args(argv)

    report = asyncio.run(
        run_add_member(
            get_settings().database_url,
            email=args.email,
            org_id=args.org_id,
            org_name=args.org_name,
            role=OrgRole(args.role),
            expires_days=max(1, args.expires_days),
            apply=args.apply,
        )
    )
    _print_report(report)
    return 1 if report.errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
