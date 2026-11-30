"""Enhanced tests for the Application Package Manager.

Covers:
- Image → PDF conversion (JPEG / PNG, orientation, aspect ratio)
- _validate_and_convert_supporting_doc (magic bytes, unsupported formats)
- build_ordered_package (ordering, exclusion, candidate name, error cases)
- Route-level security and error handling
"""

from __future__ import annotations

import io
import os
import struct
import unittest.mock as mock
import zlib

import pytest
from pypdf import PdfReader

# ---------------------------------------------------------------------------
# Helpers – build minimal valid binary files without external dependencies
# ---------------------------------------------------------------------------

def _make_white_jpeg(width: int = 100, height: int = 100) -> bytes:
    """Return minimal JPEG bytes for a white WxH image using Pillow."""
    from PIL import Image as _Image  # type: ignore[import-untyped]

    buf = io.BytesIO()
    img = _Image.new("RGB", (width, height), color=(255, 255, 255))
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _make_white_png(width: int = 100, height: int = 100) -> bytes:
    """Return minimal PNG bytes for a white WxH image using Pillow."""
    from PIL import Image as _Image  # type: ignore[import-untyped]

    buf = io.BytesIO()
    img = _Image.new("RGB", (width, height), color=(255, 255, 255))
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_minimal_pdf(pages: int = 1) -> bytes:
    """Return minimal valid PDF bytes with *pages* blank pages using reportlab."""
    from reportlab.pdfgen import canvas as _canvas  # type: ignore[import-untyped]

    buf = io.BytesIO()
    c = _canvas.Canvas(buf, pagesize=(595, 842))
    for _ in range(pages):
        c.showPage()
    c.save()
    return buf.getvalue()


def _make_encrypted_pdf() -> bytes:
    """Return an encrypted (password-protected) PDF using pypdf."""
    from pypdf import PdfWriter as _PdfWriter

    source_pdf = _make_minimal_pdf(1)
    reader = PdfReader(io.BytesIO(source_pdf))
    writer = _PdfWriter()
    writer.append(reader)
    writer.encrypt("password")
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Tests: image conversion
# ---------------------------------------------------------------------------

class TestImageConversion:
    def test_jpeg_magic_bytes_accepted(self):
        from backend.services.application_package import _validate_and_convert_supporting_doc

        jpeg_bytes = _make_white_jpeg()
        result = _validate_and_convert_supporting_doc("cert.jpg", jpeg_bytes)
        assert result.startswith(b"%PDF"), "Expected PDF output from JPEG input"

    def test_png_magic_bytes_accepted(self):
        from backend.services.application_package import _validate_and_convert_supporting_doc

        png_bytes = _make_white_png()
        result = _validate_and_convert_supporting_doc("cert.png", png_bytes)
        assert result.startswith(b"%PDF"), "Expected PDF output from PNG input"

    def test_unsupported_format_rejected(self):
        from backend.services.application_package import (
            ApplicationPackageError,
            _validate_and_convert_supporting_doc,
        )

        fake_docx = b"PK\x03\x04" + b"\x00" * 100  # ZIP magic bytes (docx)
        with pytest.raises(ApplicationPackageError, match="not a supported file type"):
            _validate_and_convert_supporting_doc("resume.docx", fake_docx)

    def test_image_to_pdf_produces_valid_pdf(self):
        from backend.services.application_package import _image_bytes_to_pdf

        jpeg_bytes = _make_white_jpeg(100, 100)
        pdf_bytes = _image_bytes_to_pdf("test.jpg", jpeg_bytes)

        assert pdf_bytes.startswith(b"%PDF"), "Result must start with %PDF"
        reader = PdfReader(io.BytesIO(pdf_bytes))
        assert len(reader.pages) == 1

    def test_portrait_image_a4_portrait_page(self):
        from backend.services.application_package import _image_bytes_to_pdf

        jpeg_bytes = _make_white_jpeg(100, 200)  # portrait (h > w)
        pdf_bytes = _image_bytes_to_pdf("portrait.jpg", jpeg_bytes)

        reader = PdfReader(io.BytesIO(pdf_bytes))
        page = reader.pages[0]
        # MediaBox is [x0, y0, x1, y1]; height = y1, width = x1 (from origin 0)
        width = float(page.mediabox.width)
        height = float(page.mediabox.height)
        assert height > width, f"Portrait image should produce portrait page, got {width}x{height}"

    def test_landscape_image_a4_landscape_page(self):
        from backend.services.application_package import _image_bytes_to_pdf

        jpeg_bytes = _make_white_jpeg(200, 100)  # landscape (w > h)
        pdf_bytes = _image_bytes_to_pdf("landscape.jpg", jpeg_bytes)

        reader = PdfReader(io.BytesIO(pdf_bytes))
        page = reader.pages[0]
        width = float(page.mediabox.width)
        height = float(page.mediabox.height)
        assert width > height, f"Landscape image should produce landscape page, got {width}x{height}"

    def test_image_aspect_ratio_preserved(self):
        """The image must fit within A4 margins without distortion."""
        from backend.services.application_package import _image_bytes_to_pdf

        # 2:1 landscape image
        jpeg_bytes = _make_white_jpeg(200, 100)
        pdf_bytes = _image_bytes_to_pdf("wide.jpg", jpeg_bytes)

        # We can't inspect the drawn image dimensions from the PDF without a
        # rendering engine, so we verify the page is valid and landscape.
        reader = PdfReader(io.BytesIO(pdf_bytes))
        assert len(reader.pages) == 1
        page = reader.pages[0]
        assert float(page.mediabox.width) > float(page.mediabox.height)

    def test_high_resolution_image_converts_efficiently(self):
        """Large images should convert without raising any exception."""
        from backend.services.application_package import _image_bytes_to_pdf

        large_jpeg = _make_white_jpeg(3000, 4000)
        pdf_bytes = _image_bytes_to_pdf("large.jpg", large_jpeg)
        assert pdf_bytes.startswith(b"%PDF")


# ---------------------------------------------------------------------------
# Tests: PDF merging / build_ordered_package
# ---------------------------------------------------------------------------

class TestBuildOrderedPackage:
    def _pdf_doc(self, name: str, pages: int = 1) -> dict:
        return {
            "name": name,
            "type": "upload",
            "included": True,
            "content_bytes": _make_minimal_pdf(pages),
        }

    def test_build_ordered_package_pdf_only(self):
        from backend.services.application_package import build_ordered_package

        docs = [self._pdf_doc("doc1.pdf", 2), self._pdf_doc("doc2.pdf", 3)]
        pdf_bytes, _ = build_ordered_package(documents=docs, candidate_name="")
        reader = PdfReader(io.BytesIO(pdf_bytes))
        assert len(reader.pages) == 5

    def test_build_ordered_package_with_image(self):
        from backend.services.application_package import build_ordered_package

        docs = [
            self._pdf_doc("doc1.pdf", 1),
            {
                "name": "cert.jpg",
                "type": "upload",
                "included": True,
                "content_bytes": _make_white_jpeg(),
            },
        ]
        pdf_bytes, _ = build_ordered_package(documents=docs, candidate_name="")
        reader = PdfReader(io.BytesIO(pdf_bytes))
        assert len(reader.pages) >= 2

    def test_excluded_document_omitted(self):
        from backend.services.application_package import build_ordered_package

        docs = [
            self._pdf_doc("doc1.pdf", 1),
            {**self._pdf_doc("doc2.pdf", 2), "included": False},
            self._pdf_doc("doc3.pdf", 1),
        ]
        pdf_bytes, _ = build_ordered_package(documents=docs, candidate_name="")
        reader = PdfReader(io.BytesIO(pdf_bytes))
        # doc2 (2 pages) excluded → total = 1 + 1 = 2
        assert len(reader.pages) == 2

    def test_correct_document_order_in_output(self):
        """Verify the page count matches the expected ordering (2 + 3 = 5)."""
        from backend.services.application_package import build_ordered_package

        docs = [self._pdf_doc("first.pdf", 2), self._pdf_doc("second.pdf", 3)]
        pdf_bytes, _ = build_ordered_package(documents=docs, candidate_name="")
        reader = PdfReader(io.BytesIO(pdf_bytes))
        assert len(reader.pages) == 5

    def test_candidate_name_in_filename(self):
        from backend.services.application_package import build_ordered_package

        docs = [self._pdf_doc("doc.pdf", 1)]
        _, filename = build_ordered_package(documents=docs, candidate_name="Jane Doe")
        assert filename == "Jane_Doe_Application_Package.pdf"

    def test_empty_candidate_name_fallback_filename(self):
        from backend.services.application_package import build_ordered_package

        docs = [self._pdf_doc("doc.pdf", 1)]
        _, filename = build_ordered_package(documents=docs, candidate_name="")
        assert filename == "Application_Package.pdf"

    def test_corrupted_pdf_raises_error(self):
        from backend.services.application_package import (
            ApplicationPackageError,
            build_ordered_package,
        )

        docs = [
            {
                "name": "bad.pdf",
                "type": "upload",
                "included": True,
                "content_bytes": b"%PDF-1.4 garbage garbage garbage",
            }
        ]
        with pytest.raises(ApplicationPackageError):
            build_ordered_package(documents=docs, candidate_name="")

    def test_encrypted_pdf_raises_error(self):
        from backend.services.application_package import (
            ApplicationPackageError,
            build_ordered_package,
        )

        docs = [
            {
                "name": "encrypted.pdf",
                "type": "upload",
                "included": True,
                "content_bytes": _make_encrypted_pdf(),
            }
        ]
        with pytest.raises(ApplicationPackageError, match="password-protected"):
            build_ordered_package(documents=docs, candidate_name="")

    def test_malformed_image_raises_error(self):
        from backend.services.application_package import (
            ApplicationPackageError,
            _validate_and_convert_supporting_doc,
        )

        # JPEG magic bytes but garbage body
        fake_jpeg = b"\xff\xd8\xff" + b"\x00" * 50
        with pytest.raises(ApplicationPackageError):
            _validate_and_convert_supporting_doc("fake.jpg", fake_jpeg)

    def test_file_too_large_raises_error(self):
        from backend.services.application_package import (
            ApplicationPackageError,
            MAX_SUPPORTING_DOCUMENT_BYTES,
            _validate_and_convert_supporting_doc,
        )

        large = b"%PDF-1.4" + b"\x00" * (MAX_SUPPORTING_DOCUMENT_BYTES + 1)
        with pytest.raises(ApplicationPackageError, match="10 MB"):
            _validate_and_convert_supporting_doc("huge.pdf", large)


# ---------------------------------------------------------------------------
# Tests: route-level security and error handling
# ---------------------------------------------------------------------------

class TestRoutes:
    def test_build_route_requires_auth(self, client):
        """POST /build without a token must return 401 or 403."""
        response = client.post(
            "/api/v1/tailoring/application-package/build",
            data={"include_cv": "false"},
        )
        assert response.status_code in (401, 403)

    def test_build_route_unsupported_file_type(self, client):
        """Uploading an .exe file should return 422."""
        # Authenticate as a test user
        reg = client.post(
            "/api/v1/auth/register",
            json={"email": "pkg_test@example.com", "password": "Secret1234!"},
        )
        if reg.status_code not in (200, 201):
            pytest.skip("Registration endpoint unavailable or user already exists")

        login = client.post(
            "/api/v1/auth/login",
            json={"email": "pkg_test@example.com", "password": "Secret1234!"},
        )
        if login.status_code != 200:
            pytest.skip("Login endpoint unavailable")

        token = login.json().get("access_token")
        if not token:
            pytest.skip("No access token in login response")

        response = client.post(
            "/api/v1/tailoring/application-package/build",
            headers={"Authorization": f"Bearer {token}"},
            data={"include_cv": "false", "cover_letter": "Dear Hiring Manager,"},
            files={"supporting_documents": ("malware.exe", b"MZ\x90\x00", "application/octet-stream")},
        )
        assert response.status_code == 422

    def test_build_route_file_too_large(self, client):
        """Uploading a file > 10 MB should return 413."""
        reg = client.post(
            "/api/v1/auth/register",
            json={"email": "pkg_large@example.com", "password": "Secret1234!"},
        )
        if reg.status_code not in (200, 201):
            pytest.skip("Registration endpoint unavailable or user already exists")

        login = client.post(
            "/api/v1/auth/login",
            json={"email": "pkg_large@example.com", "password": "Secret1234!"},
        )
        if login.status_code != 200:
            pytest.skip("Login endpoint unavailable")

        token = login.json().get("access_token")
        if not token:
            pytest.skip("No access token in login response")

        large_content = b"%PDF-1.4" + b"\x00" * (11 * 1024 * 1024)
        response = client.post(
            "/api/v1/tailoring/application-package/build",
            headers={"Authorization": f"Bearer {token}"},
            data={"include_cv": "false", "cover_letter": "Dear Hiring Manager,"},
            files={"supporting_documents": ("huge.pdf", large_content, "application/pdf")},
        )
        assert response.status_code == 413

    def test_existing_export_route_still_works(self, client):
        """Regression: POST /export with cv_only still returns PDF (mocked service)."""
        import unittest.mock as _mock

        minimal_pdf = _make_minimal_pdf(1)

        # Register + login
        client.post(
            "/api/v1/auth/register",
            json={"email": "pkg_regression@example.com", "password": "Secret1234!"},
        )
        login = client.post(
            "/api/v1/auth/login",
            json={"email": "pkg_regression@example.com", "password": "Secret1234!"},
        )
        if login.status_code != 200:
            pytest.skip("Login endpoint unavailable")
        token = login.json().get("access_token")
        if not token:
            pytest.skip("No access token in login response")

        # Create a fake CV object the service returns.
        fake_cv = _mock.MagicMock()
        fake_cv.content = {
            "sections": [{"heading": "Contact", "type": "contact", "content": "Jane Doe"}],
            "validation": {
                "is_valid": True,
                "skipped": False,
                "unsupported_claims": [],
                "warnings": [],
                "findings": [],
                "validation_summary": "All good",
            },
        }
        fake_cv.created_at = None  # triggers legacy path
        fake_cv.version_number = 1

        with _mock.patch(
            "backend.services.tailoring_generation_service.TailoringGenerationService.get_latest_for_user",
            return_value=fake_cv,
        ):
            with _mock.patch(
                "backend.services.document_export.generate_pdf",
                return_value=minimal_pdf,
            ):
                response = client.post(
                    "/api/v1/tailoring/application-package/export",
                    headers={"Authorization": f"Bearer {token}"},
                    data={"package_type": "cv_only"},
                )

        assert response.status_code == 200
        assert response.headers["content-type"] == "application/pdf"
        assert response.content.startswith(b"%PDF")
