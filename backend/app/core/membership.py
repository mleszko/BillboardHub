"""Organization membership dependencies. All tenant data is scoped by `organization_id`.

Usage in a route:
    membership: MembershipContext = Depends(get_current_membership)   # any role (read)
    membership: MembershipContext = Depends(require_writer)           # admin/member (write)
    _: MembershipContext = Depends(require_role(OrgRole.admin))
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi import Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import UserContext, ensure_profile
from app.core.database import get_db
from app.models import Organization, OrganizationInvite, OrganizationMember, OrgRole

logger = logging.getLogger("uvicorn.error")

# Stable prefix: the frontend detects this 403 to show a friendly "no access" message.
NOT_A_MEMBER_DETAIL = (
    "not_a_member: Your account is not a member of any organization. "
    "Ask your organization admin for an invite."
)
READ_ONLY_DETAIL = "read_only: Your organization role (viewer) is read-only."
INSUFFICIENT_ROLE_DETAIL = "insufficient_role: Insufficient organization role for this action."


@dataclass
class MembershipContext:
    user: UserContext
    organization: Organization
    role: OrgRole

    @property
    def organization_id(self) -> str:
        return self.organization.id

    @property
    def user_id(self) -> str:
        return self.user.user_id


async def load_membership(db: AsyncSession, user: UserContext) -> MembershipContext | None:
    row = (
        await db.execute(
            select(OrganizationMember, Organization)
            .join(Organization, Organization.id == OrganizationMember.organization_id)
            .where(OrganizationMember.user_id == user.user_id)
        )
    ).first()
    if row is None:
        return None
    member, organization = row
    return MembershipContext(user=user, organization=organization, role=OrgRole(member.role))


def _as_utc(value: datetime) -> datetime:
    # SQLite returns naive datetimes; treat them as UTC.
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


async def accept_pending_invite(db: AsyncSession, user: UserContext) -> bool:
    """Turn the newest valid invite for the user's e-mail into a membership. True if accepted.

    Valid = not accepted yet and not expired; the e-mail match is case-insensitive.
    The e-mail comes from the verified token (or dev headers in local development only).
    """
    email = (user.email or "").strip().lower()
    if not email:
        return False
    now = datetime.now(UTC)
    invites = (
        await db.execute(
            select(OrganizationInvite)
            .where(
                func.lower(OrganizationInvite.email) == email,
                OrganizationInvite.accepted_at.is_(None),
            )
            .order_by(OrganizationInvite.created_at.desc())
        )
    ).scalars().all()
    invite = next((item for item in invites if _as_utc(item.expires_at) > now), None)
    if invite is None:
        return False

    db.add(OrganizationMember(organization_id=invite.organization_id, user_id=user.user_id, role=invite.role))
    invite.accepted_at = now
    try:
        await db.commit()
    except IntegrityError:
        # A concurrent request created the membership first (unique user_id); use that one.
        await db.rollback()
        return False
    logger.info(
        "org_invite_accepted invite_id=%s organization_id=%s user_id=%s role=%s",
        invite.id,
        invite.organization_id,
        user.user_id,
        OrgRole(invite.role).value,
    )
    return True


async def get_optional_membership(
    user: UserContext = Depends(ensure_profile),
    db: AsyncSession = Depends(get_db),
) -> MembershipContext | None:
    membership = await load_membership(db, user)
    if membership is None:
        # Reload even when nothing was accepted: a concurrent request may have won the race.
        await accept_pending_invite(db, user)
        membership = await load_membership(db, user)
    return membership


async def get_current_membership(
    membership: MembershipContext | None = Depends(get_optional_membership),
) -> MembershipContext:
    if membership is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=NOT_A_MEMBER_DETAIL)
    return membership


def require_role(*roles: OrgRole | str) -> Callable[..., Awaitable[MembershipContext]]:
    """Dependency factory: 403 unless the caller's organization role is one of `roles`."""
    if not roles:
        raise ValueError("require_role() needs at least one role.")
    allowed = frozenset(OrgRole(role) for role in roles)  # ValueError on unknown role names

    async def _require_role(
        membership: MembershipContext = Depends(get_current_membership),
    ) -> MembershipContext:
        if membership.role not in allowed:
            detail = READ_ONLY_DETAIL if membership.role == OrgRole.viewer else INSUFFICIENT_ROLE_DETAIL
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=detail)
        return membership

    return _require_role


# Read/write access to shared organization data (contracts, imports, custom columns).
require_writer = require_role(OrgRole.admin, OrgRole.member)
require_admin = require_role(OrgRole.admin)
