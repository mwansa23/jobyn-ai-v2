"""Opt-in PostgreSQL integration tests for CSV preview-token consumption."""

from __future__ import annotations

import asyncio
import hashlib
import os
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import datetime

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from backend.database.base import Base
from backend.models.admin_csv_preview import AdminCsvPreviewToken
from backend.models.user import User
from backend.services.admin_csv_preview_tokens import (
    PreviewTokenError,
    consume_preview_token,
    issue_preview_token,
)

_CSV_SHA256 = "f" * 64
_COLUMN_MAPPING = {"title": "title"}
_TABLES = [User.__table__, AdminCsvPreviewToken.__table__]


@pytest.fixture
def local_postgres_url() -> URL:
    value = os.environ.get("JOBYN_LOCAL_POSTGRES_TEST_URL")
    if not value:
        pytest.skip(
            "Set JOBYN_LOCAL_POSTGRES_TEST_URL to a disposable loopback PostgreSQL "
            "database ending in '_test' to run these integration tests."
        )

    try:
        url = make_url(value)
    except (ArgumentError, ValueError):
        pytest.fail(
            "JOBYN_LOCAL_POSTGRES_TEST_URL must be a valid local PostgreSQL URL.",
            pytrace=False,
        )

    if url.drivername == "postgresql":
        url = url.set(drivername="postgresql+asyncpg")
    if url.drivername != "postgresql+asyncpg":
        pytest.fail(
            "The PostgreSQL integration URL must use the asyncpg driver.",
            pytrace=False,
        )
    if url.host not in {"localhost", "127.0.0.1", "::1"}:
        pytest.fail(
            "PostgreSQL integration tests are restricted to loopback hosts.",
            pytrace=False,
        )
    if not url.database or not url.database.lower().endswith("_test"):
        pytest.fail(
            "PostgreSQL integration tests require a database name ending in '_test'.",
            pytrace=False,
        )

    return url


@asynccontextmanager
async def isolated_postgres_schema(url: URL) -> AsyncIterator[
    tuple[async_sessionmaker[AsyncSession], str]
]:
    schema = f"csv_preview_test_{uuid.uuid4().hex}"
    engine = create_async_engine(
        url,
        poolclass=NullPool,
        connect_args={
            "server_settings": {
                "default_transaction_isolation": "read committed",
            },
            "statement_cache_size": 0,
        },
    )
    created = False
    try:
        async with engine.begin() as connection:
            await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
            await connection.execute(text(f'SET search_path TO "{schema}"'))
            await connection.run_sync(
                lambda sync_connection: Base.metadata.create_all(
                    sync_connection,
                    tables=_TABLES,
                )
            )
        created = True

        factory = async_sessionmaker(
            bind=engine,
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
            autocommit=False,
        )
        yield factory, schema
    finally:
        if created:
            async with engine.begin() as connection:
                await connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await engine.dispose()


@asynccontextmanager
async def postgres_session(
    factory: async_sessionmaker[AsyncSession],
    schema: str,
) -> AsyncIterator[AsyncSession]:
    async with factory() as session:
        await session.execute(text(f'SET search_path TO "{schema}"'))
        yield session


class FirstStatementBarrier:
    def __init__(
        self,
        session: AsyncSession,
        wait_for_both: Callable[[], Awaitable[None]],
    ) -> None:
        self._session = session
        self._wait_for_both = wait_for_both
        self._first_statement = True

    def get_bind(self):
        return self._session.get_bind()

    async def execute(self, statement, *args, **kwargs):
        result = await self._session.execute(statement, *args, **kwargs)
        if self._first_statement:
            self._first_statement = False
            await self._wait_for_both()
        return result

    async def commit(self) -> None:
        await self._session.commit()

    async def rollback(self) -> None:
        await self._session.rollback()


async def create_admin(
    factory: async_sessionmaker[AsyncSession],
    schema: str,
) -> uuid.UUID:
    administrator_id = uuid.uuid4()
    async with postgres_session(factory, schema) as session:
        session.add(
            User(
                id=administrator_id,
                email=f"{administrator_id.hex}@example.invalid",
                role="admin",
                is_active=True,
            )
        )
        await session.commit()
    return administrator_id


async def issue_test_token(
    factory: async_sessionmaker[AsyncSession],
    schema: str,
    administrator_id: uuid.UUID,
) -> tuple[str, datetime]:
    async with postgres_session(factory, schema) as session:
        token, expires_at = await issue_preview_token(
            session,
            administrator_user_id=administrator_id,
            csv_sha256=_CSV_SHA256,
            column_mapping=_COLUMN_MAPPING,
        )
    return token, expires_at


def test_postgres_rejects_token_that_expires_after_transaction_start(
    local_postgres_url: URL,
) -> None:
    async def run() -> None:
        async with isolated_postgres_schema(local_postgres_url) as (factory, schema):
            administrator_id = await create_admin(factory, schema)
            token, issued_expires_at = await issue_test_token(
                factory,
                schema,
                administrator_id,
            )
            token_digest = hashlib.sha256(token.encode("utf-8")).hexdigest()

            async with postgres_session(factory, schema) as consuming_session:
                transaction_started = await consuming_session.scalar(
                    select(func.transaction_timestamp())
                )
                assert issued_expires_at > transaction_started

                async with postgres_session(factory, schema) as expiring_session:
                    expires_at = await expiring_session.scalar(
                        update(AdminCsvPreviewToken)
                        .where(AdminCsvPreviewToken.token_digest == token_digest)
                        .values(expires_at=func.clock_timestamp())
                        .returning(AdminCsvPreviewToken.expires_at)
                    )
                    await expiring_session.commit()

                assert expires_at > transaction_started
                current_statement_time = await consuming_session.scalar(
                    select(func.clock_timestamp())
                )
                assert expires_at <= current_statement_time
                with pytest.raises(PreviewTokenError):
                    await consume_preview_token(
                        consuming_session,
                        token=token,
                        administrator_user_id=administrator_id,
                        csv_sha256=_CSV_SHA256,
                        column_mapping=_COLUMN_MAPPING,
                    )

    asyncio.run(run())


def test_postgres_concurrent_token_consumption_is_single_use(
    local_postgres_url: URL,
) -> None:
    async def run() -> None:
        async with isolated_postgres_schema(local_postgres_url) as (factory, schema):
            administrator_id = await create_admin(factory, schema)
            token, _ = await issue_test_token(factory, schema, administrator_id)
            token_digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
            both_selected = asyncio.Event()
            selected_count = 0
            selected_lock = asyncio.Lock()

            async def wait_for_both_selects() -> None:
                nonlocal selected_count
                async with selected_lock:
                    selected_count += 1
                    if selected_count == 2:
                        both_selected.set()
                await both_selected.wait()

            async with (
                postgres_session(factory, schema) as first_session,
                postgres_session(factory, schema) as second_session,
            ):
                async def consume(session: AsyncSession) -> bool:
                    guarded_session = FirstStatementBarrier(
                        session,
                        wait_for_both_selects,
                    )
                    try:
                        await consume_preview_token(
                            guarded_session,
                            token=token,
                            administrator_user_id=administrator_id,
                            csv_sha256=_CSV_SHA256,
                            column_mapping=_COLUMN_MAPPING,
                        )
                        return True
                    except PreviewTokenError:
                        return False

                results = await asyncio.wait_for(
                    asyncio.gather(
                        consume(first_session),
                        consume(second_session),
                    ),
                    timeout=30,
                )

            assert sorted(results) == [False, True]
            async with postgres_session(factory, schema) as verify_session:
                consumed_at = await verify_session.scalar(
                    select(AdminCsvPreviewToken.consumed_at).where(
                        AdminCsvPreviewToken.token_digest == token_digest
                    )
                )
                assert consumed_at is not None

    asyncio.run(run())
