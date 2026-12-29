"""Backfill organizations from today's per-user data. Idempotent; dry run unless --apply.

Usage (from backend/):
    python -m scripts.backfill_organizations                       # dry run: print the plan only
    python -m scripts.backfill_organizations --apply
    python -m scripts.backfill_organizations --org-name "Rutkowski Development" \
        --admin-email szef@firma.pl --apply                         # everyone into one organization

Grouping:
    default     users are grouped by profiles.company_name (trimmed, case/whitespace-insensitive);
                users without company_name get a personal organization named after their e-mail
                (same isolation as today's owner_user_id scoping).
    --org-name  all profiles go into one organization with that name.

Roles: a user who already has a membership keeps it. In an organization without an admin the oldest
new member (profiles.created_at) becomes admin, the rest `member`. --admin-email makes that user admin
(promoting an existing membership if needed).

Rows: every table with owner_user_id gets organization_id = the owner's organization where it is
still NULL. Rows of owners without a profile/membership are left NULL and reported.
Everything runs in one transaction; a dry run (or any error) rolls it back. Exit code 1 = error.
Requires the 0002 schema (app startup or `alembic upgrade head`).
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from dataclasses import dataclass, field

from sqlalchemy import func, inspect, select, update
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.config import get_settings
from app.core.database import ORGANIZATION_SCOPED_TABLES
from app.models import Base, Organization, OrganizationMember, OrgRole, Profile

# Import registers all tables on Base.metadata.
import app.models.models  # noqa: F401


def normalize_name(value: str | None) -> str:
    return " ".join((value or "").split()).casefold()


@dataclass
class BackfillReport:
    applied: bool = False
    actions: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    organizations_created: int = 0
    members_added: int = 0
    members_promoted: int = 0
    rows_updated: dict[str, int] = field(default_factory=dict)
    rows_without_org: dict[str, int] = field(default_factory=dict)


@dataclass
class _Group:
    label: str
    profiles: list[Profile]
    match_existing_by_name: bool


def _group_profiles(profiles: list[Profile], org_name: str | None) -> list[_Group]:
    if org_name:
        return [_Group(org_name.strip(), profiles, True)]
    groups: dict[str, _Group] = {}
    for profile in profiles:
        key = normalize_name(profile.company_name)
        if key:
            group = groups.setdefault(key, _Group(profile.company_name.strip(), [], True))
        else:
            group = groups.setdefault(f"user:{profile.user_id}", _Group(profile.email, [], False))
        group.profiles.append(profile)
    return list(groups.values())


async def _schema_ready(conn) -> bool:
    def check(sync_conn) -> bool:
        insp = inspect(sync_conn)
        if not insp.has_table("organizations") or not insp.has_table("organization_members"):
            return False
        return all(
            "organization_id" in {c["name"] for c in insp.get_columns(t)}
            for t in ORGANIZATION_SCOPED_TABLES
            if insp.has_table(t)
        )

    return await conn.run_sync(check)


async def _resolve_organization(
    db: AsyncSession,
    group: _Group,
    memberships: dict[str, OrganizationMember],
    organizations: list[Organization],
    report: BackfillReport,
) -> Organization | None:
    existing_ids = {memberships[p.user_id].organization_id for p in group.profiles if p.user_id in memberships}
    if len(existing_ids) > 1:
        report.errors.append(
            f"group {group.label!r}: users already belong to different organizations {sorted(existing_ids)}"
        )
        return None
    if existing_ids:
        [org_id] = existing_ids
        organization = next((o for o in organizations if o.id == org_id), None)
        if organization is None:
            report.errors.append(f"group {group.label!r}: membership points to missing organization {org_id}")
        return organization

    if group.match_existing_by_name:
        same_name = [o for o in organizations if normalize_name(o.name) == normalize_name(group.label)]
        if len(same_name) > 1:
            report.errors.append(f"group {group.label!r}: several organizations share this name")
            return None
        if same_name:
            return same_name[0]

    organization = Organization(name=group.label[:200])
    db.add(organization)
    await db.flush()
    organizations.append(organization)
    report.organizations_created += 1
    report.actions.append(f"create organization {organization.name!r} ({organization.id})")
    return organization


async def _backfill(db: AsyncSession, org_name: str | None, admin_email: str | None) -> BackfillReport:
    report = BackfillReport()
    profiles = list(
        (await db.execute(select(Profile).order_by(Profile.created_at, Profile.user_id))).scalars()
    )
    memberships = {m.user_id: m for m in (await db.execute(select(OrganizationMember))).scalars()}
    organizations = list((await db.execute(select(Organization))).scalars())

    admin_user_id: str | None = None
    if admin_email:
        matches = [p for p in profiles if normalize_name(p.email) == normalize_name(admin_email)]
        if len(matches) != 1:
            report.errors.append(f"--admin-email {admin_email!r} matches {len(matches)} profiles (need 1)")
            return report
        admin_user_id = matches[0].user_id

    for group in _group_profiles(profiles, org_name):
        organization = await _resolve_organization(db, group, memberships, organizations, report)
        if organization is None:
            continue
        has_admin = any(
            m.organization_id == organization.id and m.role == OrgRole.admin for m in memberships.values()
        )
        designated_in_group = any(p.user_id == admin_user_id for p in group.profiles)
        for profile in group.profiles:
            member = memberships.get(profile.user_id)
            if designated_in_group:
                wants_admin = profile.user_id == admin_user_id
            else:
                wants_admin = not has_admin
            if member is None:
                role = OrgRole.admin if wants_admin else OrgRole.member
                member = OrganizationMember(organization_id=organization.id, user_id=profile.user_id, role=role)
                db.add(member)
                memberships[profile.user_id] = member
                report.members_added += 1
                report.actions.append(f"add {profile.email} to {organization.name!r} as {role.value}")
            elif profile.user_id == admin_user_id and member.role != OrgRole.admin:
                report.actions.append(f"promote {profile.email} in {organization.name!r} to admin")
                member.role = OrgRole.admin
                report.members_promoted += 1
            if member.role == OrgRole.admin:
                has_admin = True
    await db.flush()

    users_by_org: dict[str, list[str]] = {}
    for member in memberships.values():
        users_by_org.setdefault(member.organization_id, []).append(member.user_id)

    for table_name in ORGANIZATION_SCOPED_TABLES:
        table = Base.metadata.tables[table_name]
        updated = 0
        for org_id, user_ids in users_by_org.items():
            result = await db.execute(
                update(table)
                .where(table.c.owner_user_id.in_(user_ids), table.c.organization_id.is_(None))
                .values(organization_id=org_id)
            )
            updated += result.rowcount or 0
        report.rows_updated[table_name] = updated
        report.rows_without_org[table_name] = (
            await db.execute(select(func.count()).select_from(table).where(table.c.organization_id.is_(None)))
        ).scalar_one()
    return report


async def run_backfill(
    database_url: str, *, org_name: str | None = None, admin_email: str | None = None, apply: bool = False
) -> BackfillReport:
    engine = create_async_engine(database_url, future=True)
    try:
        async with engine.connect() as conn:
            ready = await _schema_ready(conn)
        if not ready:
            return BackfillReport(
                errors=["organizations schema missing: start the app once or run `alembic upgrade head`"]
            )
        async with AsyncSession(engine, expire_on_commit=False) as db:
            report = await _backfill(db, org_name, admin_email)
            if apply and not report.errors:
                await db.commit()
                report.applied = True
            else:
                await db.rollback()
    finally:
        await engine.dispose()
    return report


def _print_report(report: BackfillReport) -> None:
    mode = "APPLIED" if report.applied else "DRY RUN (nothing written; use --apply)"
    print(f"== {mode}")
    for line in report.actions:
        print(f"  {line}")
    print(
        f"organizations created: {report.organizations_created}, members added: {report.members_added}, "
        f"promoted: {report.members_promoted}"
    )
    for table_name, count in report.rows_updated.items():
        left = report.rows_without_org.get(table_name, 0)
        print(f"  {table_name}: {count} rows -> organization_id, {left} rows still without organization")
    for error in report.errors:
        print(f"ERROR: {error}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", default=True, help="report only (default)")
    mode.add_argument("--apply", action="store_true", help="write changes")
    parser.add_argument("--org-name", help="put every profile into one organization with this name")
    parser.add_argument("--admin-email", help="make this user the organization admin")
    args = parser.parse_args(argv)

    report = asyncio.run(
        run_backfill(
            get_settings().database_url,
            org_name=args.org_name,
            admin_email=args.admin_email,
            apply=args.apply,
        )
    )
    _print_report(report)
    return 1 if report.errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
