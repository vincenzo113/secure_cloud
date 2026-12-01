"""Domain errors raised by the services and turned into HTTP responses by app.main.

Messages are deliberately generic: they never reveal whether an account or a resource exists.
"""


class ServiceError(Exception):
    status_code = 500
    detail = "Internal server error"

    def __init__(self, detail: str | None = None):
        super().__init__(detail or self.detail)
        if detail:
            self.detail = detail


class AuthenticationError(ServiceError):
    """Wrong credentials, unknown / locked / inactive account: always the same message."""
    status_code = 401
    detail = "Invalid credentials"


class InvalidTokenError(ServiceError):
    status_code = 401
    detail = "Invalid or expired token"


class PermissionDeniedError(ServiceError):
    status_code = 403
    detail = "Not allowed"


class PasswordChangeRequiredError(PermissionDeniedError):
    detail = "Password change required"


class NotFoundError(ServiceError):
    """Also used for objects that exist but belong to someone else (no information leak)."""
    status_code = 404
    detail = "Not found"


class ConflictError(ServiceError):
    status_code = 409
    detail = "Conflict"


class InvalidInputError(ServiceError):
    status_code = 422
    detail = "Invalid input"


class RateLimitedError(ServiceError):
    status_code = 429
    detail = "Too many attempts, retry later"

    def __init__(self, retry_after_s: int):
        super().__init__()
        self.retry_after_s = retry_after_s
