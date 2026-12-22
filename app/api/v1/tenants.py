import uuid
from typing import List
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.dependencies import get_current_active_admin, get_current_user
from app.core.exceptions import EntityAlreadyExistsError, EntityNotFoundError
from app.db.models.user import User
from app.db.session import get_db
from app.schemas.tenant import TenantCreate, TenantResponse
from app.services.tenant_service import TenantService

router = APIRouter(prefix="/tenants", tags=["Tenants"])


@router.post("/", response_model=TenantResponse, status_code=status.HTTP_201_CREATED)
def create_tenant(
    data: TenantCreate,
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db)
) -> TenantResponse:
    tenant_service = TenantService(db)
    try:
        tenant = tenant_service.create_tenant(data)
        return tenant
    except EntityAlreadyExistsError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))


@router.get("/", response_model=List[TenantResponse])
def list_tenants(
    skip: int = 0,
    limit: int = 100,
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db)
) -> List[TenantResponse]:
    tenant_service = TenantService(db)
    return tenant_service.list_tenants(skip=skip, limit=limit)


@router.get("/current", response_model=TenantResponse)
def get_current_tenant(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
) -> TenantResponse:
    """Returns the authenticated user's active tenant."""
    tenant_service = TenantService(db)
    try:
        return tenant_service.get_tenant_by_id(current_user.tenant_id)
    except EntityNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))


@router.get("/{tenant_id}", response_model=TenantResponse)
def get_tenant(
    tenant_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
) -> TenantResponse:
    if current_user.tenant_id != tenant_id and "ADMIN" not in current_user.role_names:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access forbidden: cannot inspect another tenant.",
        )
    tenant_service = TenantService(db)
    try:
        return tenant_service.get_tenant_by_id(tenant_id)
    except EntityNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
