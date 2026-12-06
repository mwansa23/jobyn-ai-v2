"""Tests for bounded upload reads and Content-Length-independent enforcement."""

import asyncio

import pytest
from fastapi import HTTPException

from backend.api.upload_limits import read_upload_limited
from backend.services.resume_parser import MAX_FILE_SIZE_BYTES


class UploadProbe:
    def __init__(self, content: bytes, content_length: str | None = None) -> None:
        self.content = content
        self.headers = (
            {} if content_length is None else {"content-length": content_length}
        )
        self.read_size: int | None = None
        self.closed = False

    async def read(self, size: int = -1) -> bytes:
        self.read_size = size
        return self.content if size < 0 else self.content[:size]

    async def close(self) -> None:
        self.closed = True


def test_upload_at_limit_is_accepted_and_closed() -> None:
    upload = UploadProbe(b"x" * MAX_FILE_SIZE_BYTES)
    content = asyncio.run(read_upload_limited(upload))

    assert len(content) == MAX_FILE_SIZE_BYTES
    assert upload.read_size == MAX_FILE_SIZE_BYTES + 1
    assert upload.closed


@pytest.mark.parametrize("content_length", [None, "1", str(MAX_FILE_SIZE_BYTES)])
def test_oversized_upload_is_rejected_independent_of_content_length(
    content_length: str | None,
) -> None:
    upload = UploadProbe(b"x" * (MAX_FILE_SIZE_BYTES + 2), content_length)

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(read_upload_limited(upload))

    assert exc_info.value.status_code == 413
    assert upload.read_size == MAX_FILE_SIZE_BYTES + 1
    assert upload.closed
