"""Bounded document extraction for RFQ intake. Preview only; never creates a quote.

Supported: TXT, CSV, XLSX, PDF (text layer, or optional OCR for scanned pages), EML (body plus TXT/CSV/XLSX/PDF
attachments). Every format has size, page, row and expansion limits. Content must match the extension.
"""
from __future__ import annotations

import csv
import io
import shutil
import zipfile
from email import policy
from email.parser import BytesParser
from email.utils import parseaddr
from pathlib import Path
from typing import Any

MAX_BYTES = 2 * 1024 * 1024
MAX_TEXT = 20000
MAX_PDF_PAGES = 20
MAX_OCR_PAGES = 5
MAX_ATTACHMENTS = 5
ATTACHMENT_TYPES = (".txt", ".csv", ".xlsx", ".pdf")


def tabular(rows):
    rows = iter(rows)
    header = next(rows, ())
    names = [str(x or "").strip().lower() for x in header]
    required = ("description", "quantity", "unit")
    if any(names.count(x) != 1 for x in required):
        raise ValueError("Expected unique description, quantity, unit columns")
    indices = [names.index(x) for x in required]
    result = []
    for row in rows:
        if not any(x is not None and str(x).strip() for x in row):
            continue
        if len(result) >= 200 or len(row) <= max(indices):
            raise ValueError("Too many rows or incomplete row")
        desc, qty, unit = (str(row[i] or "").strip() for i in indices)
        if isinstance(row[indices[1]], float) and row[indices[1]].is_integer():
            qty = str(int(row[indices[1]]))
        if not desc or any(c in desc for c in "\n\r;") or not qty.isascii() or not qty.isdecimal() or not 0 < int(qty) <= 1000000 \
                or unit.lower() not in ("kg", "l", "liter", "liters", "m", "pcs", "pc", "ea", "each", "t", "km"):
            raise ValueError("Invalid product row: " + str(len(result) + 2))
        result.append(f"{qty} {unit} of {desc}")
    return "\n".join(result)


class OcrUnavailable(ValueError):
    pass


def ocr_available() -> bool:
    try:
        import pypdfium2  # noqa: F401
        import pytesseract  # noqa: F401
    except ImportError:
        return False
    return shutil.which("tesseract") is not None


def ocr_pdf(data: bytes, max_pages: int = MAX_OCR_PAGES) -> str:
    """Render the first pages with pypdfium2 and run Tesseract. Optional: see requirements-ocr.txt."""
    if not ocr_available():
        raise OcrUnavailable("Scanned PDF detected but OCR is not installed (install tesseract and requirements-ocr.txt), "
                             "or paste the request text")
    import pypdfium2
    import pytesseract

    pdf = pypdfium2.PdfDocument(data)
    try:
        parts = []
        for i in range(min(len(pdf), max_pages)):
            image = pdf[i].render(scale=2).to_pil()
            parts.append(pytesseract.image_to_string(image, timeout=30))
            if sum(map(len, parts)) > MAX_TEXT:
                raise ValueError("Extracted text exceeds limit")
        return "\n".join(parts)
    finally:
        pdf.close()


def _pdf_text(data: bytes) -> tuple[str, bool]:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted or len(reader.pages) > MAX_PDF_PAGES:
        raise ValueError(f"Encrypted PDFs or PDFs over {MAX_PDF_PAGES} pages are unsupported")
    parts = []
    for page in reader.pages:
        parts.append(page.extract_text() or "")
        if sum(map(len, parts)) > MAX_TEXT:
            raise ValueError("Extracted text exceeds limit")
    text = "\n".join(parts)
    if text.strip():
        return text, False
    return ocr_pdf(data), True


def _validate_signature(ext: str, data: bytes) -> None:
    if ext == ".pdf" and not data.startswith(b"%PDF-"):
        raise ValueError("File content is not a PDF")
    if ext == ".xlsx" and not data.startswith(b"PK\x03\x04"):
        raise ValueError("File content is not an XLSX workbook")
    if ext in (".txt", ".csv", ".eml") and b"\x00" in data:
        raise ValueError("Binary content is not allowed in text uploads")


def parse_document(filename: str, data: bytes, _depth: int = 0) -> dict[str, Any]:
    """Return {"text", "sender", "subject", "attachments", "ocr"}. Raises ValueError on invalid input."""
    if not data or len(data) > MAX_BYTES:
        raise ValueError("File must be between 1 byte and 2 MiB")
    ext = Path(filename.replace("\\", "/")).suffix.lower()
    _validate_signature(ext, data)
    result: dict[str, Any] = {"text": "", "sender": None, "subject": None, "attachments": [], "ocr": False}
    if ext == ".txt":
        result["text"] = data.decode("utf-8-sig")
    elif ext == ".csv":
        result["text"] = tabular(csv.reader(io.StringIO(data.decode("utf-8-sig"))))
    elif ext == ".xlsx":
        from openpyxl import load_workbook

        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if len(archive.infolist()) > 1000 or sum(i.file_size for i in archive.infolist()) > 16 * 1024 * 1024:
                raise ValueError("Workbook exceeds expanded size limit")
        book = load_workbook(io.BytesIO(data), read_only=True, data_only=False, keep_links=False)
        try:
            if len(book.worksheets) != 1:
                raise ValueError("Upload a single-sheet workbook")
            sheet = book.active
            if (sheet.max_row or 0) > 201 or (sheet.max_column or 0) > 30:
                raise ValueError("Workbook exceeds row or column limit")
            result["text"] = tabular(sheet.iter_rows(values_only=True))
        finally:
            book.close()
    elif ext == ".pdf":
        result["text"], result["ocr"] = _pdf_text(data)
    elif ext == ".eml" and _depth == 0:
        message = BytesParser(policy=policy.default).parsebytes(data)
        result["sender"] = parseaddr(str(message.get("From", "")))[1].lower() or None
        result["subject"] = str(message.get("Subject", ""))[:300] or None
        part = message.get_body(preferencelist=("plain",))
        sections = [part.get_content()] if part is not None else []
        attachments = list(message.iter_attachments())
        if len(attachments) > MAX_ATTACHMENTS:
            raise ValueError(f"At most {MAX_ATTACHMENTS} attachments are supported")
        for attachment in attachments:
            name = Path((attachment.get_filename() or "attachment").replace("\\", "/")).name[:120]
            payload = attachment.get_payload(decode=True) or b""
            info = {"filename": name, "bytes": len(payload), "status": "skipped"}
            if Path(name).suffix.lower() in ATTACHMENT_TYPES:
                try:
                    parsed = parse_document(name, payload, _depth + 1)
                    sections.append(f"--- Attachment: {name} ---\n{parsed['text']}")
                    info.update(status="extracted", ocr=parsed["ocr"])
                    result["ocr"] = result["ocr"] or parsed["ocr"]
                except ValueError as exc:
                    info.update(status="rejected", reason=str(exc)[:200])
            else:
                info["reason"] = "Unsupported attachment type"
            result["attachments"].append(info)
        if not sections:
            raise ValueError("Email has no plain-text body or supported attachments")
        result["text"] = "\n\n".join(sections)
    else:
        raise ValueError("Supported formats: TXT, CSV, XLSX, PDF, EML")
    text = result["text"]
    if not text.strip() or len(text) > MAX_TEXT:
        raise ValueError("No readable text or text exceeds 20,000 characters")
    result["text"] = text.strip()
    return result


def document_text(filename: str, data: bytes) -> str:
    return parse_document(filename, data)["text"]
