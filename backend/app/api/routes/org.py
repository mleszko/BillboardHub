from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel

from app.core.membership import MembershipContext, get_optional_membership

router = APIRouter(prefix="/org", tags=["organizations"])


class OrganizationOut(BaseModel):
    id: str
    name: str
    created_at: datetime


class OrgMeResponse(BaseModel):
    user_id: str
    role: str
    organization: OrganizationOut


@router.get("/me", response_model=OrgMeResponse)
async def read_my_organization(
    membership: MembershipContext | None = Depends(get_optional_membership),
) -> OrgMeResponse:
    if membership is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No organization membership.")
    org = membership.organization
    return OrgMeResponse(
        user_id=membership.user.user_id,
        role=membership.role.value,
        organization=OrganizationOut(id=org.id, name=org.name, created_at=org.created_at),
    )
