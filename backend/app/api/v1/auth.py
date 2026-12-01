"""Authentication endpoints: login, refresh, logout, me, change-password."""

import uuid

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field

from app.security.dependencies import auth_service, principal_allow_pending, request_context
from app.services.auth import AuthService, Principal, TokenPair
from app.services.context import RequestContext

router = APIRouter(prefix="/auth", tags=["auth"])


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LoginIn(_In):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class RefreshIn(_In):
    refresh_token: str = Field(min_length=1, max_length=128)


class LogoutIn(_In):
    refresh_token: str | None = Field(default=None, max_length=128)


class ChangePasswordIn(_In):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=1, max_length=128)


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    refresh_token: str
    refresh_expires_in: int
    must_change_password: bool

    @classmethod
    def of(cls, pair: TokenPair) -> "TokenOut":
        return cls(access_token=pair.access_token, expires_in=pair.access_expires_in,
                   refresh_token=pair.refresh_token, refresh_expires_in=pair.refresh_expires_in,
                   must_change_password=pair.must_change_password)


class MeOut(BaseModel):
    id: uuid.UUID
    username: str
    display_name: str
    role: str
    must_change_password: bool


_AUTH_ERRORS = {401: {"description": "Invalid credentials or token"}}


@router.post("/login", response_model=TokenOut,
             responses={**_AUTH_ERRORS, 429: {"description": "Too many attempts"}})
async def login(body: LoginIn, ctx: RequestContext = Depends(request_context),
                service: AuthService = Depends(auth_service)) -> TokenOut:
    """Same 401 for unknown user, wrong password, locked or deactivated account."""
    return TokenOut.of(await service.login(ctx, body.username, body.password))


@router.post("/refresh", response_model=TokenOut, responses=_AUTH_ERRORS)
async def refresh(body: RefreshIn, ctx: RequestContext = Depends(request_context),
                  service: AuthService = Depends(auth_service)) -> TokenOut:
    """Rotates the refresh token: the presented one stops working."""
    return TokenOut.of(await service.refresh(ctx, body.refresh_token))


@router.post("/logout", status_code=204, response_class=Response, responses=_AUTH_ERRORS)
async def logout(body: LogoutIn | None = None, ctx: RequestContext = Depends(request_context),
                 principal: Principal = Depends(principal_allow_pending),
                 service: AuthService = Depends(auth_service)) -> Response:
    """Revokes the access token and, if given, the refresh token (with its whole rotation family)."""
    await service.logout(ctx, principal, body.refresh_token if body else None)
    return Response(status_code=204)


@router.get("/me", response_model=MeOut, responses=_AUTH_ERRORS)
async def me(principal: Principal = Depends(principal_allow_pending)) -> MeOut:
    return MeOut(id=principal.account_id, username=principal.username, display_name=principal.display_name,
                 role=principal.role, must_change_password=principal.must_change_password)


@router.post("/change-password", response_model=TokenOut,
             responses={**_AUTH_ERRORS, 403: {"description": "Current password is incorrect"}})
async def change_password(body: ChangePasswordIn, ctx: RequestContext = Depends(request_context),
                          principal: Principal = Depends(principal_allow_pending),
                          service: AuthService = Depends(auth_service)) -> TokenOut:
    """Every other session of the account is closed; a new token pair is returned."""
    return TokenOut.of(await service.change_password(ctx, principal, body.current_password, body.new_password))
