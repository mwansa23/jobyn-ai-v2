"""Administrator-only job CSV import endpoints."""

from __future__ import annotations  # noqa: I001

import hashlib
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.deps import get_session, require_admin
from backend.models.user import User
from backend.schemas.admin_jobs import (
    JobImportHistoryItem,
    JobImportPreviewResponse,
    JobImportResult,
)
from backend.services.admin_csv_import import csv_template, CSVImportError, CSVImportService
from backend.services.admin_csv_preview_tokens import (
    PreviewTokenError,
    consume_preview_token,
    issue_preview_token,
)

router = APIRouter(prefix="/admin/jobs/import", tags=["Admin Jobs"])
_service = CSVImportService()


async def _parse_upload(upload: UploadFile, column_mapping: str | None = None):
    try:
        data = await _service.read_upload(upload)
        parsed = _service.parse(
            data,
            upload.filename or "jobs.csv",
            column_mapping=column_mapping,
        )
        return parsed, hashlib.sha256(data).hexdigest()
    except CSVImportError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


@router.post(
    "/preview",
    response_model=JobImportPreviewResponse,
    summary="Validate and preview an administrator job CSV",
)
async def preview_job_csv(
    file: Annotated[UploadFile, File(...)],
    column_mapping: Annotated[str | None, Form()] = None,
    current_admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> JobImportPreviewResponse:
    parsed, csv_sha256 = await _parse_upload(file, column_mapping)
    preview = await _service.preview(session, parsed)
    token, expires_at = await issue_preview_token(
        session,
        administrator_user_id=current_admin.id,
        csv_sha256=csv_sha256,
        column_mapping=parsed.column_mapping,
    )
    return JobImportPreviewResponse(
        **preview.model_dump(),
        preview_token=token,
        preview_token_expires_at=expires_at,
    )


@router.post(
    "",
    response_model=JobImportResult,
    summary="Import valid rows from an administrator job CSV",
)
async def import_job_csv(
    file: Annotated[UploadFile, File(...)],
    column_mapping: Annotated[str | None, Form()] = None,
    preview_token: Annotated[str | None, Form()] = None,
    current_user: User = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> JobImportResult:
    if not preview_token or not preview_token.strip():
        raise HTTPException(
            status_code=status.HTTP_428_PRECONDITION_REQUIRED,
            detail="Preview the CSV before importing it.",
        )

    parsed, csv_sha256 = await _parse_upload(file, column_mapping)
    try:
        await consume_preview_token(
            session,
            token=preview_token,
            administrator_user_id=current_user.id,
            csv_sha256=csv_sha256,
            column_mapping=parsed.column_mapping,
        )
    except PreviewTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "The preview token is invalid, expired, already used, or does not "
                "match this CSV and mapping. Preview the CSV again."
            ),
        ) from exc

    try:
        return await _service.import_rows(session, parsed, current_user)
    except Exception as exc:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="The import failed and the database transaction was rolled back.",
        ) from exc


@router.get(
    "/template",
    response_class=Response,
    summary="Download the administrator CSV template",
)
async def download_job_csv_template(
    _: User = Depends(require_admin),
) -> Response:
    return Response(
        content=csv_template(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="jobyn-job-import-template.csv"'},
    )


@router.get(
    "/history",
    response_model=list[JobImportHistoryItem],
    summary="List recent administrator CSV imports",
)
async def list_job_csv_history(
    _: User = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
) -> list[JobImportHistoryItem]:
    return await _service.history(session)