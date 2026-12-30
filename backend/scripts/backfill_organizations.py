"""Backfill organizations from today's per-user data. Idempotent; dry run unless --apply.

Usage (from backend/):
    python -m scripts.backfill_organizations                       # dry run: print the plan only
    python -m scripts.backfill_organizations --org-name "Company" --keep-user-id <uuid>

Grouping:
    default     users are grouped by profiles.company_name (trimmed, case/whitespace-insensitive);
                users without company_name get a personal organization named after their e-mail
                (same isolation as today's owner_user_id scoping).
    --org-name  all profiles go into one organization with that name.
    --keep-user-id with --org-name: migrate only this profile as admin and archive all other
                owners' data without granting them membership. For the initial cutover only.

Roles: a user who already has a membership keeps it. In an organization without an admin the oldest
new member (profiles.created_at) becomes admin, the rest `member`. --admin-email makes that user admin
(promoting an existing membership if needed).

Rows: every table with owner_user_id gets organization_id = the owner's organization where it is
still NULL. Outside --keep-user-id mode, rows without an owner profile/membership stay NULL.
Everything runs in one transaction; a dry run (or any error) rolls it back. Exit code 1 = error.
Requires the 0002 schema (`alembic upgrade 0002`).
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from dataclasses import dataclass, field

from sqlalchemy import case, func, inspect, select, update
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.config import get_settings
from app.core.database import ORGANIZATION_SCOPED_TABLES
from app.models import (
    ARCHIVE_ORGANIZATION_ID,
    Base,
    Organization,
    OrganizationInvite,
    OrganizationMember,
    OrgRole,
    Profile,
)

# Import registers all tables on Base.metadata.
import app.models.models  # noqa: F401

_ARCHIVE_NAME = "Legacy archive (no access)"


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
    rows_archived: dict[str, int] = field(default_factory=dict)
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


async def _backfill(
    db: AsyncSession, org_name: str | None, admin_email: str | None, keep_user_id: str | None
) -> BackfillReport:
    report = BackfillReport()
    profiles = list(
        (await db.execute(select(Profile).order_by(Profile.created_at, Profile.user_id))).scalars()
    )
    memberships = {m.user_id: m for m in (await db.execute(select(OrganizationMember))).scalars()}
    organizations = list((await db.execute(select(Organization))).scalars())
    archive = next((org for org in organizations if org.id == ARCHIVE_ORGANIZATION_ID), None)

    admin_user_id: str | None = None
    if keep_user_id is not None:
        if not normalize_name(org_name) or normalize_name(org_name) == normalize_name(_ARCHIVE_NAME) or admin_email:
            report.errors.append("--keep-user-id requires a customer --org-name and cannot use --admin-email")
            return report
        profiles = [p for p in profiles if p.user_id == keep_user_id]
        if not keep_user_id.strip() or not profiles:
            report.errors.append("--keep-user-id does not match a profile")
            return report
        invite = await db.scalar(select(OrganizationInvite.id).limit(1))
        if set(memberships) - {keep_user_id} or invite is not None:
            report.errors.append("Initial cutover refused: other memberships or invitations exist")
            return report
        if archive is not None and archive.name != _ARCHIVE_NAME:
            report.errors.append("Initial cutover refused: reserved archive ID already in use")
            return report
        if any(normalize_name(o.name) != normalize_name(org_name) for o in organizations if o is not archive):
            report.errors.append("Initial cutover refused: a different organization exists")
            return report
        if archive is None:
            archive = Organization(id=ARCHIVE_ORGANIZATION_ID, name=_ARCHIVE_NAME)
            db.add(archive)
            report.organizations_created += 1
            report.actions.append("create sealed archive without members")
        admin_user_id = keep_user_id
    elif archive is not None:
        report.errors.append("Archive exists: do not group all profiles; repeat with --keep-user-id")
        return report

    if admin_email:
        matches = [p for p in profiles if normalize_name(p.email) == normalize_name(admin_email)]
        if len(matches) != 1:
            report.errors.append(f"--admin-email {admin_email!r} matches {len(matches)} profiles (need 1)")
            return report
        admin_user_id = matches[0].user_id

    for group in _group_profiles(profiles, org_name):
        organization = await _resolve_organization(db, group, memberships, organizations, report)
        if organization is None:
            return report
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
                report.actions.append(f"add member to {organization.name!r} as {role.value}")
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
        # Assigning a tenant must not mark a contract as edited since the last Excel import.
        assign = update(table).where(table.c.organization_id.is_(None))
        if "updated_at" in table.c:
            assign = assign.values(updated_at=table.c.updated_at)
        if keep_user_id is not None:
            target = case(
                (table.c.owner_user_id == keep_user_id, memberships[keep_user_id].organization_id),
                else_=ARCHIVE_ORGANIZATION_ID,
            )
            if await db.scalar(select(table.c.id).where(table.c.organization_id != target).limit(1)) is not None:
                report.errors.append(f"{table_name}: existing assignments conflict with --keep-user-id")
                return report
            archived = await db.execute(
                assign.where(table.c.owner_user_id != keep_user_id).values(organization_id=ARCHIVE_ORGANIZATION_ID)
            )
            report.rows_archived[table_name] = archived.rowcount or 0
        updated = 0
        for org_id, user_ids in users_by_org.items():
            result = await db.execute(
                assign.where(table.c.owner_user_id.in_(user_ids)).values(organization_id=org_id)
            )
            updated += result.rowcount or 0
        report.rows_updated[table_name] = updated
        report.rows_without_org[table_name] = (
            await db.execute(select(func.count()).select_from(table).where(table.c.organization_id.is_(None)))
        ).scalar_one()
    return report


async def run_backfill(
    database_url: str,
    *,
    org_name: str | None = None,
    admin_email: str | None = None,
    keep_user_id: str | None = None,
    apply: bool = False,
) -> BackfillReport:
    engine = create_async_engine(database_url, future=True)
    try:
        async with engine.connect() as conn:
            ready = await _schema_ready(conn)
        if not ready:
            return BackfillReport(
                errors=["organizations schema missing: run `alembic upgrade 0002`"]
            )
        async with AsyncSession(engine, expire_on_commit=False) as db:
            report = await _backfill(db, org_name, admin_email, keep_user_id)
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
        archived = f"{report.rows_archived[table_name]} archived, " if table_name in report.rows_archived else ""
        print(f"  {table_name}: {count} rows -> organization_id, {archived}{left} rows still without organization")
    for error in report.errors:
        print(f"ERROR: {error}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", default=True, help="report only (default)")
    mode.add_argument("--apply", action="store_true", help="write changes")
    parser.add_argument("--org-name", help="target organization (all profiles unless --keep-user-id is set)")
    parser.add_argument("--keep-user-id", help="only this user becomes admin; archive every other owner's data")
    parser.add_argument("--admin-email", help="make this user the organization admin")
    args = parser.parse_args(argv)

    report = asyncio.run(
        run_backfill(
            get_settings().database_url,
            org_name=args.org_name,
            admin_email=args.admin_email,
            keep_user_id=args.keep_user_id,
            apply=args.apply,
        )
    )
    _print_report(report)
    return 1 if report.errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
