from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.membership import MembershipContext, get_current_membership
from app.schemas.hubert import HubertRequest, HubertResponse
from app.services.hubert import ConversationNotFoundError, hubert_service

router = APIRouter(prefix="/hubert", tags=["hubert"])


@router.post("/ask", response_model=HubertResponse)
async def ask_hubert_endpoint(
    payload: HubertRequest,
    # Any member incl. viewer: Hubert only reads contracts; conversations are per user.
    membership: MembershipContext = Depends(get_current_membership),
    db: AsyncSession = Depends(get_db),
) -> HubertResponse:
    try:
        return await hubert_service.chat(
            db=db,
            request=payload,
            user_id=membership.user_id,
            organization_id=membership.organization_id,
        )
    except ConversationNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found.") from exc
