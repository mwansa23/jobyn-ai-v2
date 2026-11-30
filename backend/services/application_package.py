"""Build downloadable PDF packages for job applications."""

from __future__ import annotations

import io
import logging
import re
from typing import Any, Literal

from pypdf import PdfReader, PdfWriter
from pypdf.errors import PdfReadError

from backend.services.document_export import (
    DocumentExportError,
    generate_cover_letter_pdf,
    generate_pdf,
)

logger = logging.getLogger(__name__)

MAX_SUPPORTING_DOCUMENT_BYTES = 10 * 1024 * 1024
PackageType = Literal[
    "cover_letter_only",
    "cv_only",
    "cover_letter_cv",
    "complete_application_package",
]

PACKAGE_FILENAMES = {
    "cover_letter_only": "cover-letter.pdf",
    "cv_only": "tailored-cv.pdf",
    "cover_letter_cv": "application-package.pdf",
    "complete_application_package": "complete-application-package.pdf",
}


class ApplicationPackageError(Exception):
    """Raised when an application package cannot be assembled."""


# ---------------------------------------------------------------------------
# Image → PDF conversion
# ---------------------------------------------------------------------------

def _image_bytes_to_pdf(filename: str, image_bytes: bytes) -> bytes:
    """Convert JPG/JPEG/PNG bytes to a single A4 PDF page.

    - Detects orientation: portrait if height >= width, landscape otherwise.
    - A4 portrait: 595 x 842 pts; A4 landscape: 842 x 595 pts.
    - Scales the image to fit within 20pt margins on each side, preserving
      aspect ratio, centred on the page.
    - White background.

    Returns PDF bytes.
    Raises ApplicationPackageError if the image cannot be read.
    """
    try:
        from PIL import Image  # type: ignore[import-untyped]
    except ImportError as exc:
        raise ApplicationPackageError("Pillow is not installed; cannot convert images.") from exc

    try:
        from reportlab.pdfgen import canvas as rl_canvas  # type: ignore[import-untyped]
        from reportlab.lib.utils import ImageReader  # type: ignore[import-untyped]
    except ImportError as exc:
        raise ApplicationPackageError("ReportLab is not installed; cannot convert images.") from exc

    try:
        img = Image.open(io.BytesIO(image_bytes))
        img = img.convert("RGB")
        img_w, img_h = img.size
    except Exception as exc:
        raise ApplicationPackageError(
            f"'{filename}' could not be read as an image."
        ) from exc

    # Choose A4 page orientation based on image dimensions.
    if img_h >= img_w:
        page_w, page_h = 595.0, 842.0   # portrait
    else:
        page_w, page_h = 842.0, 595.0   # landscape

    margin = 20.0
    available_w = page_w - 2 * margin
    available_h = page_h - 2 * margin

    scale = min(available_w / img_w, available_h / img_h)
    draw_w = img_w * scale
    draw_h = img_h * scale

    x = margin + (available_w - draw_w) / 2
    y = margin + (available_h - draw_h) / 2

    output = io.BytesIO()
    c = rl_canvas.Canvas(output, pagesize=(page_w, page_h))
    c.setFillColorRGB(1, 1, 1)
    c.rect(0, 0, page_w, page_h, fill=1, stroke=0)

    # Convert PIL Image to a format ReportLab can read.
    img_buf = io.BytesIO()
    img.save(img_buf, format="JPEG", quality=95)
    img_buf.seek(0)
    c.drawImage(ImageReader(img_buf), x, y, width=draw_w, height=draw_h)
    c.save()
    return output.getvalue()


# ---------------------------------------------------------------------------
# Document validation / conversion
# ---------------------------------------------------------------------------

def _validate_and_convert_supporting_doc(filename: str, content_bytes: bytes) -> bytes:
    """Validate a supporting document and return PDF bytes.

    Accepts PDF, JPG/JPEG, and PNG files.  Images are converted to PDF via
    Pillow + ReportLab.  Raises ApplicationPackageError on any problem.
    """
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""

    if len(content_bytes) > MAX_SUPPORTING_DOCUMENT_BYTES:
        raise ApplicationPackageError(
            f"'{filename}' exceeds the 10 MB per-file limit."
        )

    if ext == "pdf":
        # Magic bytes check.
        if not content_bytes.startswith(b"%PDF-"):
            raise ApplicationPackageError(f"'{filename}' is not a valid PDF file.")
        # Reader check for encryption / corruption.
        try:
            reader = PdfReader(io.BytesIO(content_bytes), strict=True)
        except (PdfReadError, Exception) as exc:
            raise ApplicationPackageError(
                f"'{filename}' could not be read: {exc}"
            ) from exc
        if reader.is_encrypted:
            raise ApplicationPackageError(
                f"'{filename}' is password-protected and cannot be added."
            )
        if not reader.pages:
            raise ApplicationPackageError(f"'{filename}' contains no PDF pages.")
        return content_bytes

    elif ext in ("jpg", "jpeg"):
        if content_bytes[:3] != b"\xff\xd8\xff":
            raise ApplicationPackageError(
                f"'{filename}' does not appear to be a valid JPEG image."
            )
        return _image_bytes_to_pdf(filename, content_bytes)

    elif ext == "png":
        if content_bytes[:8] != b"\x89PNG\r\n\x1a\n":
            raise ApplicationPackageError(
                f"'{filename}' does not appear to be a valid PNG image."
            )
        return _image_bytes_to_pdf(filename, content_bytes)

    else:
        raise ApplicationPackageError(
            f"'{filename}' is not a supported file type (PDF, JPG, JPEG, PNG)."
        )


# ---------------------------------------------------------------------------
# Flexible ordered package builder
# ---------------------------------------------------------------------------

def _safe_candidate_name(candidate_name: str) -> str:
    """Convert a candidate name to a safe filename component."""
    cleaned = re.sub(r"[^\w ]", "", candidate_name, flags=re.ASCII).strip()
    cleaned = re.sub(r"\s+", "_", cleaned)
    return cleaned[:40]


def build_ordered_package(
    *,
    documents: list[dict],
    candidate_name: str = "",
) -> tuple[bytes, str]:
    """Assemble a merged PDF from an ordered list of document descriptors.

    Each entry in *documents* is a dict with:
      - ``name`` (str): display name
      - ``type`` (str): "cv" | "cover_letter" | "upload"
      - ``included`` (bool): whether to include in the final PDF
      - ``content_bytes`` (bytes | None): raw bytes for uploads
      - ``cv_content`` (dict | None): structured CV dict (for type "cv")
      - ``cover_letter_text`` (str | None): plain text (for type "cover_letter")

    Returns (pdf_bytes, filename).
    """
    safe_name = _safe_candidate_name(candidate_name)
    filename = f"{safe_name}_Application_Package.pdf" if safe_name else "Application_Package.pdf"

    pdf_parts: list[tuple[str, bytes]] = []

    try:
        for entry in documents:
            if not entry.get("included", True):
                continue

            doc_type = entry.get("type", "upload")
            name = entry.get("name", "document")

            if doc_type == "cover_letter":
                text = entry.get("cover_letter_text") or ""
                if not text.strip():
                    raise ApplicationPackageError(
                        "Cover letter is empty; cannot include it in the package."
                    )
                pdf_bytes = generate_cover_letter_pdf(text)
                pdf_parts.append((name, pdf_bytes))

            elif doc_type == "cv":
                cv_content = entry.get("cv_content")
                if not cv_content:
                    raise ApplicationPackageError(
                        "CV content is missing; cannot include it in the package."
                    )
                pdf_bytes = generate_pdf(cv_content)
                pdf_parts.append((name, pdf_bytes))

            elif doc_type == "upload":
                raw_bytes = entry.get("content_bytes")
                if raw_bytes is None:
                    logger.warning("Upload entry '%s' has no content_bytes; skipping.", name)
                    continue
                converted = _validate_and_convert_supporting_doc(name, raw_bytes)
                pdf_parts.append((name, converted))

            else:
                logger.warning("Unknown document type '%s'; skipping entry '%s'.", doc_type, name)

    except (DocumentExportError, PdfReadError, ValueError, OSError) as exc:
        logger.exception("Application package generation failed")
        raise ApplicationPackageError(
            f"Could not generate the application package: {exc}"
        ) from exc

    if not pdf_parts:
        raise ApplicationPackageError(
            "No documents were included in the package. "
            "Select at least one document and try again."
        )

    if len(pdf_parts) == 1:
        return pdf_parts[0][1], filename

    return _merge_pdfs(pdf_parts), filename


# ---------------------------------------------------------------------------
# Legacy entry point (kept for backward compatibility)
# ---------------------------------------------------------------------------

def create_application_package(
    *,
    package_type: PackageType,
    cover_letter: str | None,
    cv_content: dict[str, Any] | None,
    supporting_documents: list[tuple[str, bytes]],
) -> tuple[bytes, str]:
    """Generate and merge package PDFs in the required document order."""
    include_cover_letter = package_type != "cv_only"
    include_cv = package_type != "cover_letter_only"
    include_supporting = package_type == "complete_application_package"

    if include_cover_letter and not (cover_letter and cover_letter.strip()):
        raise ApplicationPackageError(
            "Generate a cover letter before including it in the package."
        )
    if include_cv and cv_content is None:
        raise ApplicationPackageError(
            "Generate a tailored CV before including it in the package."
        )
    if include_supporting and not supporting_documents:
        raise ApplicationPackageError(
            "Upload at least one supporting PDF for the complete package."
        )
    if not include_supporting and supporting_documents:
        raise ApplicationPackageError(
            "Supporting PDFs can only be included in the complete package."
        )

    documents: list[tuple[str, bytes]] = []
    try:
        if include_cover_letter:
            documents.append(
                ("cover letter", generate_cover_letter_pdf(cover_letter or ""))
            )
        if include_cv:
            documents.append(("tailored CV", generate_pdf(cv_content or {})))
        for filename, pdf_bytes in supporting_documents:
            _validate_supporting_pdf(filename, pdf_bytes)
            documents.append((filename, pdf_bytes))

        if len(documents) == 1:
            return documents[0][1], PACKAGE_FILENAMES[package_type]
        return _merge_pdfs(documents), PACKAGE_FILENAMES[package_type]
    except (DocumentExportError, PdfReadError, ValueError, OSError) as exc:
        logger.exception("Application package generation failed")
        raise ApplicationPackageError(
            f"Could not generate the application package: {exc}"
        ) from exc


def _validate_supporting_pdf(filename: str, pdf_bytes: bytes) -> None:
    if not filename.lower().endswith(".pdf") or not pdf_bytes.startswith(b"%PDF-"):
        raise ApplicationPackageError(
            f"'{filename}' is not a valid PDF file."
        )
    if len(pdf_bytes) > MAX_SUPPORTING_DOCUMENT_BYTES:
        raise ApplicationPackageError(
            f"'{filename}' exceeds the 10 MB per-file limit."
        )


def _merge_pdfs(documents: list[tuple[str, bytes]]) -> bytes:
    writer = PdfWriter()
    for filename, pdf_bytes in documents:
        reader = PdfReader(io.BytesIO(pdf_bytes), strict=True)
        if reader.is_encrypted:
            raise ApplicationPackageError(
                f"'{filename}' is password-protected and cannot be added."
            )
        if not reader.pages:
            raise ApplicationPackageError(f"'{filename}' contains no PDF pages.")
        writer.append(reader, import_outline=False)

    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()
