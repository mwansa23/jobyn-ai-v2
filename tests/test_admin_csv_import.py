"""Administrator CSV job import API tests."""

from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql
from backend.database.session import async_session_factory
from backend.ingestion.dedup import make_canonical_key
from backend.models.enums import JobSource, PermissionStatus, SourceType
from backend.models.ingestion import IngestionSource, JobIngestionSource
from backend.models.admin_csv_preview import AdminCsvPreviewToken
from backend.models.job import Job
from backend.models.user import User
from backend.services import admin_csv_preview_tokens

REGISTER = "/api/v1/auth/register"
LOGIN = "/api/v1/auth/login"
PREVIEW = "/api/v1/admin/jobs/import/preview"
IMPORT = "/api/v1/admin/jobs/import"
TEMPLATE = "/api/v1/admin/jobs/import/template"
HISTORY = "/api/v1/admin/jobs/import/history"


def auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def register_and_login(client, email: str) -> str:
    registration = client.post(
        REGISTER,
        json={"email": email, "password": "supersecret1", "full_name": "CSV Admin"},
    )
    assert registration.status_code in {201, 409}
    response = client.post(LOGIN, json={"email": email, "password": "supersecret1"})
    assert response.status_code == 200
    return response.json()["access_token"]


def csv_bytes(rows, headers=None) -> bytes:
    headers = headers or [
        "title", "company", "description", "location", "province", "country",
        "employment_type", "experience_level", "category", "remote_eligibility",
        "date_posted", "deadline", "external_url", "source", "external_id",
    ]
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=headers)
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue().encode("utf-8")


def post_preview(client, body, filename, headers, column_mapping=None):
    form = {}
    if column_mapping is not None:
        form["column_mapping"] = json.dumps(column_mapping)
    return client.post(
        PREVIEW,
        data=form,
        files={"file": (filename, body, "text/csv")},
        headers=headers,
    )


def post_import(
    client,
    body,
    filename,
    headers,
    preview_token=None,
    column_mapping=None,
):
    form = {}
    if column_mapping is not None:
        form["column_mapping"] = json.dumps(column_mapping)
    if preview_token is not None:
        form["preview_token"] = preview_token
    return client.post(
        IMPORT,
        data=form,
        files={"file": (filename, body, "text/csv")},
        headers=headers,
    )


def import_with_preview(client, body, filename, headers, column_mapping=None):
    preview = post_preview(
        client, body, filename, headers, column_mapping=column_mapping
    )
    assert preview.status_code == 200, preview.text
    return post_import(
        client,
        body,
        filename,
        headers,
        preview_token=preview.json()["preview_token"],
        column_mapping=column_mapping,
    )


def job_exists(external_url):
    async def lookup():
        async with async_session_factory() as session:
            result = await session.execute(
                select(Job.id).where(Job.external_url == external_url)
            )
            return result.scalar_one_or_none() is not None

    return asyncio.run(lookup())


def job_row(external_id="csv-001", external_url="https://example.com/jobs/csv-001"):
    return {
        "title": "CSV Software Engineer",
        "company": "CSV Company",
        "description": "<p>Python and SQL.</p><script>blocked</script>",
        "location": "Lusaka, Zambia",
        "province": "Lusaka Province",
        "country": "Zambia",
        "employment_type": "full_time",
        "experience_level": "mid",
        "category": "ict_technology",
        "remote_eligibility": "not_remote",
        "date_posted": "2026-09-20",
        "deadline": "2026-10-20",
        "external_url": external_url,
        "source": "external",
        "external_id": external_id,
    }


@pytest.fixture
def admin_token(create_persisted_admin_token):
    return create_persisted_admin_token("admin-csv@example.com")


def test_admin_endpoints_require_authentication(client):
    body = csv_bytes([job_row()])
    assert client.post(PREVIEW, files={"file": ("jobs.csv", body, "text/csv")}).status_code == 401
    assert client.post(IMPORT, files={"file": ("jobs.csv", body, "text/csv")}).status_code == 401
    assert client.get(TEMPLATE).status_code == 401
    assert client.get(HISTORY).status_code == 401


def test_normal_user_is_rejected(client, monkeypatch):
    monkeypatch.setenv("ADMIN_EMAILS", "other@example.com")
    token = register_and_login(client, "normal-csv@example.com")
    body = csv_bytes([job_row()])
    assert client.post(
        PREVIEW, files={"file": ("jobs.csv", body, "text/csv")}, headers=auth_header(token)
    ).status_code == 403


def test_admin_preview_and_import(client, admin_token):
    body = csv_bytes([job_row()])
    headers = auth_header(admin_token)

    preview = client.post(
        PREVIEW, files={"file": ("vacancies.csv", body, "text/csv")}, headers=headers
    )
    assert preview.status_code == 200
    assert preview.json()["total_rows"] == 1
    assert preview.json()["valid_rows"] == 1
    assert preview.json()["invalid_rows"] == 0
    assert preview.json()["ready_to_import"] == 1

    imported = client.post(
        IMPORT,
        data={"preview_token": preview.json()["preview_token"]},
        files={"file": ("vacancies.csv", body, "text/csv")},
        headers=headers,
    )
    assert imported.status_code == 200
    assert imported.json()["rows_imported"] == 1

    jobs = client.get(
        "/api/v1/jobs", params={"source": "admin_csv", "limit": 100}, headers=headers
    )
    assert jobs.status_code == 200
    job = next(item for item in jobs.json()["items"] if item["title"] == "CSV Software Engineer")
    assert job["source_name"] == "admin_csv"
    assert job["date_posted"].startswith("2026-09-20")
    assert "<script>" not in (job["description"] or "")


def test_column_mapping_is_applied_to_preview_and_import(client, admin_token):
    headers = ["Position", "Employer", "Apply Link", "City"]
    external_url = f"https://example.com/jobs/mapped-column-{uuid.uuid4().hex}"
    row = {
        "Position": "Mapped Data Engineer",
        "Employer": "Mapped Company",
        "Apply Link": external_url,
        "City": "Lusaka",
    }
    mapping = {
        "Position": "title",
        "Employer": "company_name",
        "Apply Link": "external_url",
        "City": "location",
    }
    body = csv_bytes([row], headers)
    form = {"column_mapping": json.dumps(mapping)}
    files = {"file": ("mapped.csv", body, "text/csv")}
    headers_auth = auth_header(admin_token)

    preview = client.post(PREVIEW, data=form, files=files, headers=headers_auth)
    assert preview.status_code == 200
    assert preview.json()["valid_rows"] == 1
    assert preview.json()["ready_to_import"] == 1

    form["preview_token"] = preview.json()["preview_token"]
    imported = client.post(IMPORT, data=form, files=files, headers=headers_auth)
    assert imported.status_code == 200
    assert imported.json()["rows_imported"] == 1

    async def get_imported_job():
        async with async_session_factory() as session:
            result = await session.execute(
                select(Job).where(Job.external_url == external_url)
            )
            return result.scalar_one()

    job = asyncio.run(get_imported_job())
    assert job.title == row["Position"]
    assert job.company_name == row["Employer"]
    assert job.location == row["City"]


@pytest.mark.parametrize(
    ("csv_headers", "mapping", "message"),
    [
        (["Position", "Employer", "Link"], {"Missing": "title"}, "unknown CSV header"),
        (["Position", "Employer", "Link"], {"Position": "salary_min"}, "Unsupported"),
        (
            ["Position", "Role", "Employer", "Link"],
            {"Position": "title", "Role": "title"},
            "Multiple CSV headers",
        ),
        (
            ["title", "company", "external_url"],
            {"title": "company"},
            "conflicts with its recognized field",
        ),
    ],
)
def test_invalid_column_mapping_is_rejected(
    client, admin_token, csv_headers, mapping, message
):
    row = {header: "value" for header in csv_headers}
    response = client.post(
        PREVIEW,
        data={"column_mapping": json.dumps(mapping)},
        files={"file": ("mapped.csv", csv_bytes([row], csv_headers), "text/csv")},
        headers=auth_header(admin_token),
    )

    assert response.status_code == 400
    assert message in response.json()["detail"]


def test_column_mapping_duplicate_json_keys_are_rejected(client, admin_token):
    headers = ["Position", "Employer", "Link"]
    response = client.post(
        PREVIEW,
        data={"column_mapping": '{"Position":"title","Position":"company"}'},
        files={"file": ("mapped.csv", csv_bytes([{}], headers), "text/csv")},
        headers=auth_header(admin_token),
    )

    assert response.status_code == 400
    assert "duplicate keys" in response.json()["detail"]


def test_preview_issues_persisted_token_bound_to_admin_csv_and_mapping(
    client, admin_token
):
    headers = ["Position", "Employer", "Link"]
    external_url = f"https://example.com/jobs/token-binding-{uuid.uuid4().hex}"
    row = {
        "Position": "Token-bound Engineer",
        "Employer": "Token-bound Company",
        "Link": external_url,
    }
    mapping = {
        "Position": "title",
        "Employer": "company_name",
        "Link": "external_url",
    }
    body = csv_bytes([row], headers)
    response = post_preview(
        client,
        body,
        "token-bound.csv",
        auth_header(admin_token),
        column_mapping=mapping,
    )

    assert response.status_code == 200
    preview = response.json()
    token = preview["preview_token"]
    assert token
    assert datetime.fromisoformat(
        preview["preview_token_expires_at"]
    ).utcoffset() == timedelta(0)

    async def get_record_and_admin():
        async with async_session_factory() as session:
            record_result = await session.execute(
                select(AdminCsvPreviewToken).where(
                    AdminCsvPreviewToken.token_digest
                    == hashlib.sha256(token.encode("ascii")).hexdigest()
                )
            )
            admin_result = await session.execute(
                select(User).where(User.email == "admin-csv@example.com")
            )
            return record_result.scalar_one(), admin_result.scalar_one()

    record, admin = asyncio.run(get_record_and_admin())
    assert record.token_digest != token
    assert record.administrator_user_id == admin.id
    assert record.csv_sha256 == hashlib.sha256(body).hexdigest()
    assert record.canonical_mapping == (
        '{"Employer":"company","Link":"external_url","Position":"title"}'
    )
    assert record.expires_at - record.created_at == timedelta(minutes=15)
    assert record.consumed_at is None


def test_preview_token_issuance_uses_database_clock(client, admin_token, monkeypatch):
    database_now = datetime(2026, 1, 2, 3, 4, 5, 123456, tzinfo=UTC)

    async def fixed_database_now(session):
        return database_now

    monkeypatch.setattr(admin_csv_preview_tokens, "_database_now", fixed_database_now)
    external_url = f"https://example.com/jobs/db-clock-{uuid.uuid4().hex}"
    body = csv_bytes([job_row("db-clock", external_url)])
    response = post_preview(
        client,
        body,
        "db-clock.csv",
        auth_header(admin_token),
    )

    assert response.status_code == 200
    preview = response.json()
    assert datetime.fromisoformat(preview["preview_token_expires_at"]) == (
        database_now + admin_csv_preview_tokens.PREVIEW_TOKEN_TTL
    )

    async def get_record():
        async with async_session_factory() as session:
            result = await session.execute(
                select(AdminCsvPreviewToken).where(
                    AdminCsvPreviewToken.token_digest
                    == hashlib.sha256(
                        preview["preview_token"].encode("ascii")
                    ).hexdigest()
                )
            )
            return result.scalar_one()

    record = asyncio.run(get_record())
    record_created_at = (
        record.created_at.replace(tzinfo=UTC)
        if record.created_at.tzinfo is None
        else record.created_at.astimezone(UTC)
    )
    record_expires_at = (
        record.expires_at.replace(tzinfo=UTC)
        if record.expires_at.tzinfo is None
        else record.expires_at.astimezone(UTC)
    )
    assert record_created_at == database_now
    assert record_expires_at == database_now + admin_csv_preview_tokens.PREVIEW_TOKEN_TTL


def test_sqlite_database_clock_returns_utc_aware_timestamp():
    async def read_database_clock():
        async with async_session_factory() as session:
            return await admin_csv_preview_tokens._database_now(session)

    now = asyncio.run(read_database_clock())

    assert now.tzinfo is not None
    assert now.utcoffset() == timedelta(0)


def test_postgresql_token_consumption_uses_statement_time_clock():
    token = "postgres-clock-test-token"
    administrator_user_id = uuid.uuid4()
    csv_sha256 = "a" * 64
    column_mapping = {"Title": "title"}
    preview = SimpleNamespace(
        csv_sha256=csv_sha256,
        canonical_mapping=admin_csv_preview_tokens.canonicalize_mapping(
            column_mapping
        ),
    )
    statements = []

    class FakeResult:
        def __init__(self, value):
            self.value = value

        def scalar_one_or_none(self):
            return self.value

    class FakeSession:
        def get_bind(self):
            return SimpleNamespace(dialect=postgresql.dialect())

        async def execute(self, statement):
            statements.append(statement)
            value = preview if len(statements) == 1 else uuid.uuid4()
            return FakeResult(value)

        async def commit(self):
            pass

        async def rollback(self):
            pass

    asyncio.run(
        admin_csv_preview_tokens.consume_preview_token(
            FakeSession(),
            token=token,
            administrator_user_id=administrator_user_id,
            csv_sha256=csv_sha256,
            column_mapping=column_mapping,
        )
    )

    compiled = [
        str(statement.compile(dialect=postgresql.dialect()))
        for statement in statements
    ]
    assert len(compiled) == 2
    assert all("clock_timestamp()" in statement for statement in compiled)
    assert all("now()" not in statement for statement in compiled)
    assert "expires_at > clock_timestamp()" in compiled[0]
    assert "expires_at > clock_timestamp()" in compiled[1]
    assert "consumed_at IS NULL" in compiled[1]


def test_import_without_preview_token_is_rejected(client, admin_token):
    external_url = f"https://example.com/jobs/no-preview-{uuid.uuid4().hex}"
    body = csv_bytes([job_row("no-preview", external_url)])
    headers = auth_header(admin_token)
    missing = post_import(
        client,
        body,
        "no-preview.csv",
        headers,
    )
    assert missing.status_code == 428

    invalid = post_import(
        client,
        body,
        "no-preview.csv",
        headers,
        preview_token="unknown-preview-\u2603",
    )
    assert invalid.status_code == 409
    assert not job_exists(external_url)


def test_preview_token_accepts_matching_import_and_rejects_reuse(client, admin_token):
    external_url = f"https://example.com/jobs/token-reuse-{uuid.uuid4().hex}"
    body = csv_bytes([job_row("token-reuse", external_url)])
    headers = auth_header(admin_token)
    preview = post_preview(client, body, "reuse.csv", headers)
    assert preview.status_code == 200
    token = preview.json()["preview_token"]

    imported = post_import(client, body, "reuse.csv", headers, preview_token=token)
    assert imported.status_code == 200
    assert imported.json()["rows_imported"] == 1

    reused = post_import(client, body, "reuse.csv", headers, preview_token=token)
    assert reused.status_code == 409


def test_preview_token_rejects_unknown_file_without_consuming_token(client, admin_token):
    headers = auth_header(admin_token)
    original_url = f"https://example.com/jobs/original-{uuid.uuid4().hex}"
    changed_url = f"https://example.com/jobs/changed-{uuid.uuid4().hex}"
    original_body = csv_bytes([job_row("original", original_url)])
    changed_body = csv_bytes([job_row("changed", changed_url)])
    preview = post_preview(client, original_body, "file.csv", headers)
    token = preview.json()["preview_token"]

    mismatch = post_import(
        client,
        changed_body,
        "file.csv",
        headers,
        preview_token=token,
    )
    assert mismatch.status_code == 409

    retry = post_import(
        client,
        original_body,
        "file.csv",
        headers,
        preview_token=token,
    )
    assert retry.status_code == 200
    assert retry.json()["rows_imported"] == 1

    assert not job_exists(changed_url)


def test_preview_token_rejects_changed_mapping_without_consuming_token(
    client, admin_token
):
    headers = auth_header(admin_token)
    external_url = f"https://example.com/jobs/mapping-token-{uuid.uuid4().hex}"
    csv_headers = ["Position", "Employer", "Link", "City"]
    body = csv_bytes(
        [{
            "Position": "Mapping-bound Engineer",
            "Employer": "Mapping-bound Company",
            "Link": external_url,
            "City": "Lusaka",
        }],
        csv_headers,
    )
    mapping = {
        "Position": "title",
        "Employer": "company",
        "Link": "external_url",
        "City": "location",
    }
    changed_mapping = {**mapping, "City": "province"}
    preview = post_preview(
        client,
        body,
        "mapping-bound.csv",
        headers,
        column_mapping=mapping,
    )
    token = preview.json()["preview_token"]

    mismatch = post_import(
        client,
        body,
        "mapping-bound.csv",
        headers,
        preview_token=token,
        column_mapping=changed_mapping,
    )
    assert mismatch.status_code == 409

    retry = post_import(
        client,
        body,
        "mapping-bound.csv",
        headers,
        preview_token=token,
        column_mapping=mapping,
    )
    assert retry.status_code == 200
    assert retry.json()["rows_imported"] == 1


def test_preview_token_is_bound_to_administrator(client, create_persisted_admin_token):
    owner_token = create_persisted_admin_token(
        f"preview-owner-{uuid.uuid4().hex}@example.com"
    )
    other_admin_token = create_persisted_admin_token(
        f"preview-other-{uuid.uuid4().hex}@example.com"
    )
    external_url = f"https://example.com/jobs/token-owner-{uuid.uuid4().hex}"
    body = csv_bytes([job_row("token-owner", external_url)])
    preview = post_preview(
        client,
        body,
        "owner.csv",
        auth_header(owner_token),
    )
    token = preview.json()["preview_token"]

    mismatch = post_import(
        client,
        body,
        "owner.csv",
        auth_header(other_admin_token),
        preview_token=token,
    )
    assert mismatch.status_code == 409

    retry = post_import(
        client,
        body,
        "owner.csv",
        auth_header(owner_token),
        preview_token=token,
    )
    assert retry.status_code == 200


def test_expired_preview_token_is_rejected(client, admin_token):
    external_url = f"https://example.com/jobs/token-expired-{uuid.uuid4().hex}"
    body = csv_bytes([job_row("token-expired", external_url)])
    headers = auth_header(admin_token)
    preview = post_preview(client, body, "expired.csv", headers)
    token = preview.json()["preview_token"]
    token_digest = hashlib.sha256(token.encode("ascii")).hexdigest()

    async def expire_token():
        async with async_session_factory() as session:
            result = await session.execute(
                select(AdminCsvPreviewToken).where(
                    AdminCsvPreviewToken.token_digest == token_digest
                )
            )
            record = result.scalar_one()
            record.expires_at = datetime.now(UTC) - timedelta(seconds=1)
            await session.commit()

    asyncio.run(expire_token())
    response = post_import(
        client,
        body,
        "expired.csv",
        headers,
        preview_token=token,
    )
    assert response.status_code == 409


def test_import_preview_token_requires_admin(client, admin_token):
    owner_headers = auth_header(admin_token)
    external_url = f"https://example.com/jobs/token-admin-{uuid.uuid4().hex}"
    body = csv_bytes([job_row("token-admin", external_url)])
    preview = post_preview(client, body, "admin.csv", owner_headers)
    token = preview.json()["preview_token"]

    email = f"regular-import-{uuid.uuid4().hex}@example.com"
    registration = client.post(
        REGISTER,
        json={"email": email, "password": "supersecret1", "full_name": "Regular User"},
    )
    assert registration.status_code == 201
    login = client.post(LOGIN, json={"email": email, "password": "supersecret1"})
    assert login.status_code == 200

    response = post_import(
        client,
        body,
        "admin.csv",
        auth_header(login.json()["access_token"]),
        preview_token=token,
    )
    assert response.status_code == 403


def test_failed_import_does_not_make_preview_token_reusable(
    client, admin_token, monkeypatch
):
    headers = auth_header(admin_token)
    external_url = f"https://example.com/jobs/token-failure-{uuid.uuid4().hex}"
    body = csv_bytes([job_row("token-failure", external_url)])
    preview = post_preview(client, body, "failure.csv", headers)
    token = preview.json()["preview_token"]

    async def fail_import(*args, **kwargs):
        raise RuntimeError("forced import failure")

    with monkeypatch.context() as patcher:
        patcher.setattr("backend.api.routes.admin_jobs._service.import_rows", fail_import)
        failed = post_import(
            client,
            body,
            "failure.csv",
            headers,
            preview_token=token,
        )
    assert failed.status_code == 500

    retry = post_import(
        client,
        body,
        "failure.csv",
        headers,
        preview_token=token,
    )
    assert retry.status_code == 409


def test_concurrent_imports_cannot_reuse_preview_token(client, admin_token):
    headers = auth_header(admin_token)
    external_url = f"https://example.com/jobs/token-concurrent-{uuid.uuid4().hex}"
    body = csv_bytes([job_row("token-concurrent", external_url)])
    preview = post_preview(client, body, "concurrent.csv", headers)
    token = preview.json()["preview_token"]

    def attempt_import():
        return post_import(
            client,
            body,
            "concurrent.csv",
            headers,
            preview_token=token,
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = list(executor.map(lambda _: attempt_import(), range(2)))

    assert sorted(response.status_code for response in responses) == [200, 409]


def test_imported_job_flows_through_search_filters_and_detail(client, admin_token):
    headers = auth_header(admin_token)
    body = csv_bytes([job_row("csv-api-001", "https://example.com/jobs/csv-api-001")])
    assert import_with_preview(client, body, "jobs.csv", headers).status_code == 200

    search = client.get(
        "/api/v1/jobs/search",
        params={"q": "CSV Software Engineer", "province": "Lusaka Province", "limit": 100},
        headers=headers,
    )
    assert search.status_code == 200
    item = search.json()["items"][0]

    filters = client.get("/api/v1/jobs/filters", headers=headers)
    assert filters.status_code == 200
    assert "admin_csv" in filters.json()["sources"]

    detail = client.get(f"/api/v1/jobs/{item['id']}", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["id"] == item["id"]


def test_reupload_is_idempotent(client, admin_token):
    headers = auth_header(admin_token)
    body = csv_bytes([job_row("csv-idempotent", "https://example.com/jobs/idempotent")])
    first = import_with_preview(client, body, "jobs.csv", headers)
    second = import_with_preview(client, body, "jobs.csv", headers)
    assert first.json()["rows_imported"] == 1
    assert second.json()["rows_imported"] == 0
    assert second.json()["rows_skipped_duplicates"] == 1


def test_same_application_url_is_deduplicated(client, admin_token):
    headers = auth_header(admin_token)
    first = csv_bytes([job_row("url-a", "https://example.com/jobs/same?utm_source=test")])
    second = csv_bytes([job_row("url-b", "https://example.com/jobs/same")])
    first_result = import_with_preview(client, first, "a.csv", headers)
    assert first_result.json()["rows_imported"] == 1
    result = import_with_preview(client, second, "b.csv", headers)
    assert result.json()["rows_imported"] == 0
    assert result.json()["rows_skipped_duplicates"] == 1


@pytest.mark.parametrize(
    "field,value",
    [
        ("employment_type", "invalid"),
        ("experience_level", "invalid"),
        ("category", "invalid"),
        ("remote_eligibility", "invalid"),
        ("source", "invalid"),
        ("date_posted", "not-a-date"),
        ("deadline", "not-a-date"),
        ("external_url", "javascript:blocked"),
    ],
)
def test_invalid_values_are_reported(client, admin_token, field, value):
    row = job_row(f"bad-{field}", f"https://example.com/jobs/bad-{field}")
    row[field] = value
    response = client.post(
        PREVIEW, files={"file": ("bad.csv", csv_bytes([row]), "text/csv")},
        headers=auth_header(admin_token),
    )
    assert response.status_code == 200
    assert response.json()["invalid_rows"] == 1
    assert response.json()["ready_to_import"] == 0


def test_missing_required_column_is_rejected(client, admin_token):
    body = csv_bytes([{"title": "Missing URL", "company": "Company"}], ["title", "company"])
    response = client.post(
        PREVIEW, files={"file": ("missing.csv", body, "text/csv")},
        headers=auth_header(admin_token),
    )
    assert response.status_code == 400
    assert "external_url" in response.json()["detail"]


def test_mixed_valid_and_invalid_rows(client, admin_token):
    good = job_row("mixed-good", "https://example.com/jobs/mixed-good")
    bad = job_row("mixed-bad", "javascript:blocked")
    body = csv_bytes([good, bad])
    headers = auth_header(admin_token)

    preview = client.post(
        PREVIEW, files={"file": ("mixed.csv", body, "text/csv")}, headers=headers
    )
    assert preview.json()["valid_rows"] == 1
    assert preview.json()["invalid_rows"] == 1

    imported = client.post(
        IMPORT,
        data={"preview_token": preview.json()["preview_token"]},
        files={"file": ("mixed.csv", body, "text/csv")},
        headers=headers,
    )
    assert imported.json()["rows_imported"] == 1
    assert imported.json()["rows_rejected"] == 1


def test_utf8_extra_columns_and_blank_rows(client, admin_token):
    row = job_row("utf8", "https://example.com/jobs/utf8")
    row["title"] = "Developer role - Lusaka"
    headers = [*row, "extra_column"]
    body = csv_bytes([row], headers)
    response = import_with_preview(
        client, body, "utf8.csv", auth_header(admin_token)
    )
    assert response.status_code == 200
    assert response.json()["rows_imported"] == 1


def test_malformed_csv_is_rejected(client, admin_token):
    body = b'title,company,external_url\n"Unclosed,Company,https://example.com/job\n'
    response = client.post(
        PREVIEW, files={"file": ("broken.csv", body, "text/csv")}, headers=auth_header(admin_token)
    )
    assert response.status_code == 400


def test_empty_and_non_csv_uploads_are_rejected(client, admin_token):
    headers = auth_header(admin_token)
    empty = client.post(PREVIEW, files={"file": ("empty.csv", b"", "text/csv")}, headers=headers)
    assert empty.status_code == 400
    wrong = client.post(
        PREVIEW,
        files={
            "file": (
                "jobs.txt",
                b"title,company,external_url\\nA,B,https://example.com/a\\n",
                "text/plain",
            )
        },
        headers=headers,
    )
    assert wrong.status_code == 400


def test_template_and_history(client, admin_token):
    headers = auth_header(admin_token)
    template = client.get(TEMPLATE, headers=headers)
    assert template.status_code == 200
    assert b"title,company" in template.content

    body = csv_bytes([job_row("history-001", "https://example.com/jobs/history-001")])
    assert import_with_preview(client, body, "history.csv", headers).status_code == 200
    history = client.get(HISTORY, headers=headers)
    assert history.status_code == 200
    item = next(row for row in history.json() if row["filename"] == "history.csv")
    assert item["administrator"] == "admin-csv@example.com"
    assert item["imported_rows"] == 1


def test_admin_page_and_date_posted_alias(client, admin_token):
    page = client.get("/admin")
    assert page.status_code == 200
    assert b"Confirm import" in page.content

    body = csv_bytes([job_row("alias-001", "https://example.com/jobs/alias-001")])
    assert import_with_preview(
        client, body, "alias.csv", auth_header(admin_token)
    ).status_code == 200
    jobs = client.get(
        "/api/v1/jobs",
        params={"source": "admin_csv", "limit": 100},
        headers=auth_header(admin_token),
    )
    item = next(
        job for job in jobs.json()["items"]
        if job["external_url"] == "https://example.com/jobs/alias-001"
    )
    assert "date_posted" in item
    assert "posted_at" not in item


def test_upload_size_limit(client, admin_token):
    body = b"title,company,external_url\nA,B,https://example.com/a\n" + b"x" * (5 * 1024 * 1024)
    response = client.post(
        PREVIEW, files={"file": ("large.csv", body, "text/csv")}, headers=auth_header(admin_token)
    )
    assert response.status_code == 400


def test_row_limit(client, admin_token):
    rows = [job_row(f"bulk-{i}", f"https://example.com/jobs/bulk-{i}") for i in range(1001)]
    response = client.post(
        PREVIEW, files={"file": ("too-many.csv", csv_bytes(rows), "text/csv")},
        headers=auth_header(admin_token),
    )
    assert response.status_code == 400


def test_same_external_id_from_other_source_does_not_merge(client, admin_token):

    external_id = "shared-source-id"
    canonical = make_canonical_key(
        "greenhouse", external_id, "https://greenhouse.example/jobs/shared"
    )

    async def seed():
        async with async_session_factory() as session:
            source = IngestionSource(
                id=uuid.uuid4(), name="greenhouse-isolation", organization_name="Greenhouse",
                source_type=SourceType.API,
                permission_status=PermissionStatus.OFFICIAL_API,
                active=True,
            )
            job = Job(
                id=uuid.uuid4(), title="Greenhouse Job", company_name="Greenhouse Co",
                external_id=external_id,
                source_name="greenhouse-isolation",
                canonical_key=canonical,
                external_url="https://greenhouse.example/jobs/shared", source=JobSource.EXTERNAL,
                is_active=True,
            )
            session.add_all([source, job])
            await session.flush()
            session.add(JobIngestionSource(
                id=uuid.uuid4(), job_id=job.id, source_id=source.id, external_id=external_id,
                application_url=job.external_url, status="active",
            ))
            await session.commit()

    asyncio.run(seed())
    body = csv_bytes([job_row(external_id, "https://example.com/jobs/shared-admin")])
    response = import_with_preview(
        client, body, "jobs.csv", auth_header(admin_token)
    )
    assert response.status_code == 200
    assert response.json()["rows_imported"] == 1


def test_fatal_import_error_rolls_back_batch(client, admin_token, monkeypatch):
    from backend.database.session import async_session_factory
    from backend.models.job import Job
    from sqlalchemy import select

    async def fail(*args, **kwargs):
        raise RuntimeError("forced database failure")

    monkeypatch.setattr("backend.services.admin_csv_import._process_job", fail)
    external_id = "rollback-001"
    body = csv_bytes([job_row(external_id, "https://example.com/jobs/rollback-001")])
    response = import_with_preview(
        client, body, "rollback.csv", auth_header(admin_token)
    )
    assert response.status_code == 500

    async def check():
        async with async_session_factory() as session:
            result = await session.execute(select(Job).where(Job.external_id == external_id))
            return result.scalar_one_or_none()

    assert asyncio.run(check()) is None
