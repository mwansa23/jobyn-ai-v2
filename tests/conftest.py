"""Test configuration."""

import os
import tempfile
from collections.abc import AsyncIterator

_TEST_DIR = tempfile.mkdtemp(prefix="jobyn_test_")

# ---------------------------------------------------------------------------
# Force tests to use an isolated SQLite database.
# ---------------------------------------------------------------------------

os.environ["ENVIRONMENT"] = "test"

# Neutralize Supabase Auth so tests use the legacy email/password flow by
# default.  Tests that exercise the Supabase login proxy monkeypatch the
# settings instance directly (see tests/test_auth_proxy.py).
os.environ["SUPABASE_URL"] = ""
os.environ["SUPABASE_PUBLISHABLE_KEY"] = ""

os.environ["DATABASE_URL"] = (
    f"sqlite+aiosqlite:///{_TEST_DIR}/test.db"
)

os.environ["SECRET_KEY"] = (
    "test-secret-key-0123456789abcdef0123456789abcdef"
)

import asyncio  # noqa: E402

import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402
from sqlalchemy import select  # noqa: E402
from backend.database.base import Base  # noqa: E402
from backend.database.session import async_session_factory, engine  # noqa: E402
from backend.main import create_app  # noqa: E402
from backend.models.user import User  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402


def _create_schema() -> None:
    """Create all registered tables on the test engine."""

    async def _run() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(_run())


@pytest.fixture(scope="session")
def client() -> TestClient:
    """A TestClient backed by the shared test database."""
    _create_schema()
    with TestClient(create_app()) as test_client:
        yield test_client


@pytest.fixture
def create_persisted_admin_token(client: TestClient):
    """Create an authenticated test user and explicitly seed its database role."""

    def create(email: str, *, is_active: bool = True) -> str:
        password = "persisted-admin-test1"
        registration = client.post(
            "/api/v1/auth/register",
            json={"email": email, "password": password, "full_name": "Test Admin"},
        )
        assert registration.status_code in {201, 409}, registration.text
        login = client.post(
            "/api/v1/auth/login",
            json={"email": email, "password": password},
        )
        assert login.status_code == 200, login.text
        token = login.json()["access_token"]

        async def seed_role() -> None:
            async with async_session_factory() as session:
                result = await session.execute(select(User).where(User.email == email))
                user = result.scalar_one()
                user.role = "admin"
                user.is_active = is_active
                await session.commit()

        asyncio.run(seed_role())
        return token

    return create


@pytest_asyncio.fixture
async def db_session() -> AsyncIterator[AsyncSession]:
    """Yield a session over a freshly migrated test schema."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    async with async_session_factory() as session:
        yield session
