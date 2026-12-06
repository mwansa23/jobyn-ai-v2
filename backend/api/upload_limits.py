"""Helpers for enforcing bounded request-file reads."""

from fastapi import HTTPException, UploadFile, status

from backend.services.resume_parser import FileTooLargeError, MAX_FILE_SIZE_BYTES


async def read_upload_limited(upload: UploadFile) -> bytes:
    """Read at most the configured upload limit plus one detection byte."""
    try:
        content = await upload.read(MAX_FILE_SIZE_BYTES + 1)
        if len(content) > MAX_FILE_SIZE_BYTES:
            error = FileTooLargeError(len(content))
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail=str(error),
            ) from error
        return content
    finally:
        await upload.close()
