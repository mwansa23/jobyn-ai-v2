"""Reusable FastAPI dependency injection module.

Centralized request-scoped dependencies for database sessions,
repositories, authentication services, and authenticated users.
"""

from __future__ import annotations  # noqa: I001

import hmac
import uuid
from collections.abc import AsyncGenerator

from fastapi import Depends, Header, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.jwt import InvalidTokenError, verify_token
from backend.auth.supabase import has_issuer_claim, verify_supabase_access_token
from backend.core.config import get_settings
from backend.database.session import async_session_maker
from backend.models.user import User
from backend.repositories.user import UserRepository
from backend.services.auth import AuthService


__all__ = [
    "get_auth_service",
    "get_current_user",
    "get_session",
    "get_user_repository",
    "oauth2_scheme",
    "require_admin",
    "require_collector",
]


# IMPORTANT:
# This must match the actual API route exposed by FastAPI.
oauth2_scheme = OAuth2PasswordBearer(
    tokenUrl="/api/v1/auth/login"
)


async def get_session() -> AsyncGenerator[AsyncSession, None]:
    """Yield a request-scoped async database session."""

    async with async_session_maker() as session:
        yield session


async def get_user_repository(
    session: AsyncSession = Depends(get_session),
) -> UserRepository:
    """Provide a request-scoped UserRepository."""

    return UserRepository(
        session=session,
        model=User,
    )


async def get_auth_service(
    repository: UserRepository = Depends(get_user_repository),
) -> AuthService:
    """Provide a request-scoped AuthService."""

    return AuthService(repository)


async def get_current_user(
    token: str = Depends(oauth2_scheme),
    auth_service: AuthService = Depends(get_auth_service),
) -> User:
    """Resolve a Supabase or legacy token to the canonical Jobyn user.

    In ``production`` and ``staging`` environments Supabase is the sole
    active authentication provider.  Tokens without an ``iss`` claim
    (legacy HS256 tokens issued by ``POST /auth/login``) are rejected with
    ``401 Unauthorized`` so that the HS256 fallback cannot be exploited
    against the production ``SECRET_KEY``.

    In ``development`` and ``test`` environments the legacy path is preserved
    so that the test suite (which registers accounts via ``POST /auth/register``
    and obtains HS256 tokens from ``POST /auth/login``) continues to function
    without requiring a live Supabase project.
    """
    user: User | None
    if has_issuer_claim(token):
        claims = await verify_supabase_access_token(token)
        user = await auth_service.resolve_supabase_user(claims, token)
    else:
        environment = get_settings().ENVIRONMENT
        if environment not in {"development", "test"}:
            raise InvalidTokenError(
                detail=(
                    "Legacy authentication tokens are no longer accepted. "
                    "Please authenticate through Supabase."
                )
            )
        payload = verify_token(token)
        if payload.get("type") != "access":
            raise InvalidTokenError(detail="An access token is required.")

        try:
            subject = uuid.UUID(payload["sub"])
        except (KeyError, TypeError, ValueError) as exc:
            raise InvalidTokenError() from exc

        user = await auth_service.user_repository.get(subject)

    if user is None:
        raise InvalidTokenError()
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This account is inactive.",
        )

    return user


async def require_admin(
    current_user: User = Depends(get_current_user),
) -> User:
    """Require an active user with a persisted administrator role."""
    if not current_user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Administrator account is inactive.",
        )
    if current_user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Administrator access required.",
        )
    return current_user


async def require_collector(
    x_collector_key: str | None = Header(default=None, alias="X-Collector-Key"),
) -> None:
    """Authenticate the machine-to-machine collector via ``X-Collector-Key``.

    The expected key is read from ``Settings.COLLECTOR_API_KEY``.  When the
    setting is unset the endpoint is considered misconfigured and returns
    ``503 Service Unavailable`` rather than falling back to any default
    credential.  Supplied keys are compared to the expected key in constant
    time; the key value is never logged, echoed, or included in responses.
    """

    settings = get_settings()
    expected = settings.COLLECTOR_API_KEY
    if expected is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Collector ingestion is not configured.",
        )

    expected_value = expected.get_secret_value().encode("utf-8")
    supplied = (x_collector_key or "").encode("utf-8")
    if not supplied or not hmac.compare_digest(supplied, expected_value):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing collector key.",
        )
    return None
