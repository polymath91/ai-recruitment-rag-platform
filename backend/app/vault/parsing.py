import re
import unicodedata
import zlib
from dataclasses import dataclass
from io import BytesIO
from pathlib import PurePosixPath
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

from defusedxml.ElementTree import fromstring
from defusedxml.common import DefusedXmlException
from pypdf import PdfReader, apply_configuration
from pypdf.errors import PyPdfError


MAX_UPLOAD_BYTES = 8 * 1024 * 1024
MAX_TEXT_CHARS = 300_000
MAX_TEXT_LINES = 12_000
FORMATS = {".pdf": "pdf", ".docx": "docx", ".txt": "txt", ".md": "md", ".markdown": "md"}
WORD_NAMESPACES = {
    "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "http://purl.oclc.org/ooxml/wordprocessingml/main",
}


class DocumentError(ValueError):
    """The parser rejected a source with a message safe to show in the UI."""


@dataclass(frozen=True)
class SourcePage:
    number: int | None
    text: str


def document_name(raw: str) -> str:
    name = PurePosixPath(raw.replace("\\", "/")).name.strip()
    if not name or name in {".", ".."} or len(name) > 200 or any(unicodedata.category(char) == "Cc" for char in name):
        raise DocumentError("Use a document name of at most 200 characters without control characters.")
    return name


def file_format(name: str) -> str | None:
    return FORMATS.get(PurePosixPath(name).suffix.lower())


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFC", text.replace("\r\n", "\n").replace("\r", "\n"))
    # Keep line positions, punctuation, accents, and case for citations.
    return "\n".join(re.sub(r"[^\S\n]+", " ", line).strip() for line in text.split("\n"))


def _read_pdf(content: bytes):
    if not content.startswith(b"%PDF-"):
        raise DocumentError("The file does not have a valid PDF header.")
    with apply_configuration(maximum_declared_stream_length=16 * 1024 * 1024):
        reader = PdfReader(BytesIO(content), root_object_recovery_limit=1000)
        if reader.is_encrypted:
            raise DocumentError("Open and save an unencrypted copy before uploading this PDF.")
        if len(reader.pages) > 150:
            raise DocumentError("PDF uploads may contain up to 150 pages.")
        for number, page in enumerate(reader.pages, 1):
            yield SourcePage(number, page.extract_text() or "")


def _read_docx(content: bytes) -> str:
    with ZipFile(BytesIO(content)) as archive:
        if len(archive.infolist()) > 1000:
            raise DocumentError("The DOCX archive contains too many parts.")
        part = archive.getinfo("word/document.xml")
        if part.file_size > 8 * 1024 * 1024:
            raise DocumentError("The DOCX main document is too large to parse.")
        root = fromstring(archive.read(part), forbid_dtd=True)
    namespace, _, tag = root.tag.removeprefix("{").partition("}")
    if namespace not in WORD_NAMESPACES or tag != "document":
        raise DocumentError("The file does not contain a supported Word document.")
    qualified = "{" + namespace + "}"
    body = root.find(qualified + "body")
    if body is None:
        raise DocumentError("The Word document is missing its main body.")
    fragments = {qualified + "tab": " ", qualified + "br": "\n", qualified + "cr": "\n"}
    return "\n".join(
        "".join(element.text or "" if element.tag == qualified + "t" else fragments.get(element.tag, "")
                for element in paragraph.iter())
        for paragraph in body.iter(qualified + "p")
    )


def _read_text(content: bytes) -> str:
    text = content.decode("utf-8-sig")
    if any(unicodedata.category(char) == "Cc" and char not in "\t\r\n" for char in text):
        raise DocumentError("Use a UTF-8 text or Markdown file without binary content.")
    return text


def parse_document(content: bytes, format_name: str) -> list[SourcePage]:
    pages = []
    total = 0
    lines = 0
    try:
        if format_name == "pdf":
            sources = _read_pdf(content)
        else:
            text = _read_docx(content) if format_name == "docx" else _read_text(content)
            sources = [SourcePage(None, text)]
        for source in sources:
            total += len(source.text)
            if total > MAX_TEXT_CHARS:
                raise DocumentError("The extracted text exceeds 300,000 characters.")
            normalized = normalize(source.text)
            lines += normalized.count("\n") + 1
            if lines > MAX_TEXT_LINES:
                raise DocumentError("The extracted text exceeds 12,000 lines.")
            pages.append(SourcePage(source.number, normalized))
    except DocumentError:
        raise
    except (BadZipFile, DefusedXmlException, KeyError, ParseError, PyPdfError, OSError,
            TypeError, ValueError, UnicodeError, OverflowError, RecursionError, NotImplementedError, zlib.error) as error:
        raise DocumentError(
            "The file could not be read as " + format_name.upper() + ". Check its format and try a fresh copy."
        ) from error
    return pages
