"""Organization membership dependencies (read-only; queries are still scoped by owner_user_id).

Usage in a route:
    membership: MembershipContext = Depends(get_current_membership)
    _: MembershipContext = Depends(require_role(OrgRole.admin))
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from fastapi import Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import UserContext, get_current_user
from app.core.database import get_db
from app.models import Organization, OrganizationMember, OrgRole


@dataclass
class MembershipContext:
    user: UserContext
    organization: Organization
    role: OrgRole

    @property
    def organization_id(self) -> str:
        return self.organization.id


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


async def get_optional_membership(
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> MembershipContext | None:
    return await load_membership(db, user)


async def get_current_membership(
    membership: MembershipContext | None = Depends(get_optional_membership),
) -> MembershipContext:
    if membership is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="User is not a member of any organization."
        )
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
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient organization role for this action.",
            )
        return membership

    return _require_role
