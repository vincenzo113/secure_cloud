"""Reusable FastAPI dependencies: request context, authenticated principal, role checks.

- `principal_allow_pending`: any valid token, also while a password change is pending (only for /auth/me,
  /auth/change-password and /auth/logout);
- `current_principal`: a valid token of an account without pending password change;
- `require_role("doctor")` / `require_role("admin")`: role check on top of `current_principal`.
Object-level authorization (ownership of a patient) is checked by the services on every access.
"""

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.services.auth import AuthService, Principal
from app.services.context import RequestContext
from app.services.errors import InvalidTokenError, PasswordChangeRequiredError, PermissionDeniedError

_bearer = HTTPBearer(auto_error=False, description="Access token from POST /api/v1/auth/login")


def request_context(request: Request) -> RequestContext:
    state = request.scope.get("state", {})
    return RequestContext(request_id=state.get("request_id"),
                          client_ip=request.client.host if request.client else None,
                          started_at=state.get("request_start"))


def auth_service(request: Request) -> AuthService:
    return request.app.state.auth_service


async def principal_allow_pending(request: Request,
                                  credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
                                  service: AuthService = Depends(auth_service)) -> Principal:
    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        raise InvalidTokenError("Not authenticated")
    principal = await service.authenticate(credentials.credentials)
    request.state.principal = principal
    return principal


async def current_principal(principal: Principal = Depends(principal_allow_pending)) -> Principal:
    if principal.must_change_password:
        raise PasswordChangeRequiredError()
    return principal


def require_role(role: str):
    async def check(principal: Principal = Depends(current_principal)) -> Principal:
        if principal.role != role:
            raise PermissionDeniedError()
        return principal
    check.__name__ = f"require_{role}"
    return check
