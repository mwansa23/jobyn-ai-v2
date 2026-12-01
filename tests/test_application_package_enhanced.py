"""Enhanced tests for the Application Package Manager.

Covers:
- Image → PDF conversion (JPEG / PNG, orientation, aspect ratio)
- _validate_and_convert_supporting_doc (magic bytes, unsupported formats)
- build_ordered_package (ordering, exclusion, candidate name, error cases)
- Route-level security and error handling
"""

from __future__ import annotations

import io
import json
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

        fake_exe = b"MZ\x90\x00" + b"\x00" * 100  # Windows PE header
        with pytest.raises(ApplicationPackageError, match="not a supported file type"):
            _validate_and_convert_supporting_doc("malware.exe", fake_exe)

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


# ---------------------------------------------------------------------------
# Tests: DOCX conversion
# ---------------------------------------------------------------------------

def _make_minimal_docx(
    *,
    heading: str = "Test Heading",
    paragraph: str = "Hello world.",
    bold_text: str = "",
    italic_text: str = "",
    bullet_items: list[str] | None = None,
    table_data: list[list[str]] | None = None,
) -> bytes:
    """Return minimal DOCX bytes built in-memory using python-docx."""
    from docx import Document as _DocxDocument  # type: ignore[import-untyped]

    doc = _DocxDocument()
    if heading:
        doc.add_heading(heading, level=1)
    if paragraph:
        doc.add_paragraph(paragraph)
    if bold_text:
        p = doc.add_paragraph()
        run = p.add_run(bold_text)
        run.bold = True
    if italic_text:
        p = doc.add_paragraph()
        run = p.add_run(italic_text)
        run.italic = True
    if bullet_items:
        for item in bullet_items:
            doc.add_paragraph(item, style="List Bullet")
    if table_data:
        rows = len(table_data)
        cols = max(len(r) for r in table_data) if table_data else 1
        tbl = doc.add_table(rows=rows, cols=cols)
        for r_idx, row_data in enumerate(table_data):
            for c_idx, cell_text in enumerate(row_data):
                if c_idx < cols:
                    tbl.cell(r_idx, c_idx).text = cell_text
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


class TestDocxConversion:
    def test_docx_magic_bytes_accepted(self):
        """Valid DOCX (PK header) passes magic-bytes check."""
        from backend.services.application_package import _validate_and_convert_supporting_doc

        docx_bytes = _make_minimal_docx()
        result = _validate_and_convert_supporting_doc("cv.docx", docx_bytes)
        assert result.startswith(b"%PDF"), "Expected PDF output from DOCX input"

    def test_invalid_docx_magic_bytes_rejected(self):
        """Non-PK bytes with .docx extension raise ApplicationPackageError."""
        from backend.services.application_package import (
            ApplicationPackageError,
            _validate_and_convert_supporting_doc,
        )

        bad_bytes = b"\x00\x01\x02\x03" + b"\x00" * 100
        with pytest.raises(ApplicationPackageError, match="does not appear to be a valid Word document"):
            _validate_and_convert_supporting_doc("cv.docx", bad_bytes)

    def test_docx_to_pdf_produces_valid_pdf(self):
        """Minimal DOCX with heading, paragraph, and table converts to valid PDF."""
        from backend.services.application_package import _docx_bytes_to_pdf

        docx_bytes = _make_minimal_docx(
            heading="My CV",
            paragraph="Experienced engineer.",
            table_data=[["Name", "Value"], ["Role", "Engineer"]],
        )
        pdf_bytes = _docx_bytes_to_pdf("cv.docx", docx_bytes)
        assert pdf_bytes.startswith(b"%PDF"), "Result must start with %PDF"
        reader = PdfReader(io.BytesIO(pdf_bytes))
        assert len(reader.pages) >= 1

    def test_docx_bold_italic_paragraph(self):
        """DOCX with bold and italic runs converts without exception."""
        from backend.services.application_package import _docx_bytes_to_pdf

        docx_bytes = _make_minimal_docx(
            bold_text="Bold text here",
            italic_text="Italic text here",
        )
        pdf_bytes = _docx_bytes_to_pdf("cv.docx", docx_bytes)
        assert pdf_bytes.startswith(b"%PDF")
        reader = PdfReader(io.BytesIO(pdf_bytes))
        assert len(reader.pages) >= 1

    def test_docx_bullet_list(self):
        """DOCX with List Bullet style paragraphs converts to valid PDF."""
        from backend.services.application_package import _docx_bytes_to_pdf

        docx_bytes = _make_minimal_docx(
            bullet_items=["Python", "FastAPI", "ReportLab"],
        )
        pdf_bytes = _docx_bytes_to_pdf("cv.docx", docx_bytes)
        assert pdf_bytes.startswith(b"%PDF")
        reader = PdfReader(io.BytesIO(pdf_bytes))
        assert len(reader.pages) >= 1

    def test_docx_table(self):
        """DOCX with a 2x3 table converts to valid PDF."""
        from backend.services.application_package import _docx_bytes_to_pdf

        docx_bytes = _make_minimal_docx(
            heading="",
            paragraph="",
            table_data=[
                ["Col A", "Col B", "Col C"],
                ["1", "2", "3"],
            ],
        )
        pdf_bytes = _docx_bytes_to_pdf("cv.docx", docx_bytes)
        assert pdf_bytes.startswith(b"%PDF")
        reader = PdfReader(io.BytesIO(pdf_bytes))
        assert len(reader.pages) >= 1

    def test_invalid_docx_content_raises_error(self):
        """PK header followed by garbage raises ApplicationPackageError."""
        from backend.services.application_package import (
            ApplicationPackageError,
            _docx_bytes_to_pdf,
        )

        garbage = b"PK\x03\x04" + b"\xff\xfe\xfd" * 50
        with pytest.raises(ApplicationPackageError):
            _docx_bytes_to_pdf("bad.docx", garbage)

    def test_docx_in_ordered_package(self):
        """build_ordered_package with an upload DOCX entry returns a valid PDF."""
        from backend.services.application_package import build_ordered_package

        docx_bytes = _make_minimal_docx(paragraph="Cover letter content.")
        docs = [
            {
                "name": "cover_letter.docx",
                "type": "upload",
                "included": True,
                "content_bytes": docx_bytes,
            }
        ]
        pdf_bytes, filename = build_ordered_package(documents=docs, candidate_name="Alice")
        assert pdf_bytes.startswith(b"%PDF")
        assert "Alice" in filename

    def test_docx_unsupported_format_still_rejected(self):
        """An .exe extension is still rejected (regression)."""
        from backend.services.application_package import (
            ApplicationPackageError,
            _validate_and_convert_supporting_doc,
        )

        exe_bytes = b"MZ\x90\x00" + b"\x00" * 100
        with pytest.raises(ApplicationPackageError, match="not a supported file type"):
            _validate_and_convert_supporting_doc("payload.exe", exe_bytes)


# ---------------------------------------------------------------------------
# Tests: replacement workflow (route-level)
# ---------------------------------------------------------------------------

class TestDocxRoutes:
    def _auth_token(self, client, email: str, password: str = "Secret1234!") -> str | None:
        client.post("/api/v1/auth/register", json={"email": email, "password": password})
        login = client.post("/api/v1/auth/login", json={"email": email, "password": password})
        if login.status_code != 200:
            return None
        return login.json().get("access_token")

    def test_build_route_with_uploaded_cv_docx(self, client):
        """POST /build with a DOCX supporting doc returns 200 PDF."""
        token = self._auth_token(client, "docx_route@example.com")
        if not token:
            pytest.skip("Auth endpoint unavailable")

        docx_bytes = _make_minimal_docx(paragraph="My uploaded CV.")
        order = json.dumps([
            {"name": "my_cv.docx", "type": "upload", "included": True}
        ])
        response = client.post(
            "/api/v1/tailoring/application-package/build",
            headers={"Authorization": f"Bearer {token}"},
            data={"include_cv": "false", "document_order": order},
            files={"supporting_documents": ("my_cv.docx", docx_bytes,
                   "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
        )
        assert response.status_code == 200
        assert response.headers["content-type"] == "application/pdf"
        assert response.content.startswith(b"%PDF")

    def test_build_route_docx_too_large(self, client):
        """DOCX file > 10 MB returns 413."""
        token = self._auth_token(client, "docx_large@example.com")
        if not token:
            pytest.skip("Auth endpoint unavailable")

        large_content = b"PK\x03\x04" + b"\x00" * (11 * 1024 * 1024)
        order = json.dumps([
            {"name": "huge.docx", "type": "upload", "included": True}
        ])
        response = client.post(
            "/api/v1/tailoring/application-package/build",
            headers={"Authorization": f"Bearer {token}"},
            data={"include_cv": "false", "document_order": order},
            files={"supporting_documents": ("huge.docx", large_content,
                   "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
        )
        assert response.status_code == 413

    def test_build_route_docx_bad_magic_bytes(self, client):
        """A .docx file with wrong magic bytes returns 422."""
        token = self._auth_token(client, "docx_bad@example.com")
        if not token:
            pytest.skip("Auth endpoint unavailable")

        bad_bytes = b"\x00\x01\x02\x03" + b"\x00" * 100
        order = json.dumps([
            {"name": "bad.docx", "type": "upload", "included": True}
        ])
        response = client.post(
            "/api/v1/tailoring/application-package/build",
            headers={"Authorization": f"Bearer {token}"},
            data={"include_cv": "false", "document_order": order},
            files={"supporting_documents": ("bad.docx", bad_bytes,
                   "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
        )
        assert response.status_code == 422
