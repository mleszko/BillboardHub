from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.membership import MembershipContext, get_current_membership, require_writer
from app.schemas.imports import (
    ContractCustomColumnCreateRequest,
    ContractCustomColumnCreateResponse,
    ContractCustomColumnsListResponse,
)
from app.services.custom_columns import (
    create_custom_column,
    list_custom_columns,
    recompute_custom_values_for_column,
)

router = APIRouter(prefix="/contracts/custom-columns", tags=["custom-columns"])


@router.get("", response_model=ContractCustomColumnsListResponse)
async def get_custom_columns(
    membership: MembershipContext = Depends(get_current_membership),
    db: AsyncSession = Depends(get_db),
) -> ContractCustomColumnsListResponse:
    columns = await list_custom_columns(db=db, organization_id=membership.organization_id)
    return ContractCustomColumnsListResponse(items=columns)


@router.post("", response_model=ContractCustomColumnCreateResponse)
async def post_custom_column(
    payload: ContractCustomColumnCreateRequest,
    membership: MembershipContext = Depends(require_writer),
    db: AsyncSession = Depends(get_db),
) -> ContractCustomColumnCreateResponse:
    column = await create_custom_column(
        db=db,
        user_id=membership.user_id,
        organization_id=membership.organization_id,
        name=payload.name,
        prompt_template=payload.prompt_template,
        output_type=payload.output_type,
    )
    await recompute_custom_values_for_column(
        db=db,
        user_id=membership.user_id,
        organization_id=membership.organization_id,
        column=column,
    )
    await db.commit()
    return ContractCustomColumnCreateResponse(column=column)
