import os
import re
from datetime import date
from functools import cache
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import quote, urlsplit
from xml.sax.saxutils import escape

from docx import Document
from docx.opc.constants import RELATIONSHIP_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm, Pt, RGBColor
from pypdf import PdfReader
from reportlab import rl_config
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import HRFlowable, Paragraph, SimpleDocTemplate

from .schemas import HEADINGS


# (accent hex, name pt, heading pt, body pt, margin mm)
THEMES = {
    "classic": ("#1C3654", 20.5, 11.5, 10.5, 16),
    "modern": ("#1C3654", 21.5, 11.5, 10.5, 16),
    "compact": ("#1C3654", 20.0, 11.0, 10.0, 15),
}
BODY_TEXT_COLOR = "#000000"
RULE_COLOR = "#B8C4D4"
EXPORT_DIR = Path(__file__).resolve().parents[2] / "data" / "generated" / "resumes"

SKILL_CATEGORIES = (
    ("Languages", {
        "python", "dart", "javascript", "typescript", "java", "kotlin", "swift", "go", "rust", "c++", "c#",
        ".net", "sql", "html", "css",
    }),
    ("Frameworks & Frontend", {
        "flutter", "react", "react.js", "next.js", "vue", "angular", "fastapi", "django", "spring boot",
        "node.js", "tailwind css", "riverpod", "gorouter", "graphql", "rest", "rest apis",
    }),
    ("Databases & Storage", {
        "postgresql", "sqlite", "sqlalchemy", "mysql", "mongodb", "redis", "firestore", "supabase",
        "cloudflare r2", "aws dynamodb", "aws s3", "dynamodb", "s3",
    }),
    ("AI & Automation", {
        "rag", "retrieval-augmented generation", "retrieval augmented generation", "llm", "llms",
        "llm integration", "generative ai", "gen ai", "genai", "agentic ai", "ai agents",
        "agentic workflows", "prompt engineering", "embeddings", "semantic search", "vector search",
        "vector database", "vector databases", "tool calling", "ollama", "whisper", "faster whisper",
        "langchain", "langgraph", "llamaindex", "hugging face", "transformers", "openai", "pytorch",
        "tensorflow", "scikit-learn", "machine learning", "deep learning", "nlp",
        "natural language processing", "computer vision", "opencv", "speech recognition",
        "text to speech", "fine-tuning", "mlops", "ai-assisted development", "windows automation",
        "windows ui automation", "desktop automation", "powershell",
    }),
    ("Cloud & DevOps", {
        "aws", "aws amplify", "aws cognito", "aws appsync", "cognito", "appsync", "azure", "gcp",
        "firebase", "fcm", "cloudflare workers", "docker", "kubernetes", "terraform", "linux",
        "git", "github", "ci/cd", "oauth 2.0",
    }),
    ("Testing & Tools", {
        "pytest", "playwright", "jest", "software testing", "application debugging", "figma",
        "power bi", "excel", "tableau", "beautifulsoup", "httpx", "csv processing", "smtp",
        "data extraction", "rich text editing", "google drive api", "biometric authentication",
        "local notifications",
    }),
)

ISO_DATE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
DATE_RANGE = re.compile(r"^\d{4}-\d{2}-\d{2}\s+to\s+(?:\d{4}-\d{2}-\d{2}|present)$", re.I)


def export_directory():
    override = os.getenv("HIREPILOT_RESUME_EXPORT_DIR")
    return Path(override).resolve() if override else EXPORT_DIR


def format_date_range(value: str) -> str:
    def _month(match):
        try:
            parsed = date(int(match[1]), int(match[2]), int(match[3]))
            return parsed.strftime("%b %Y")
        except ValueError:
            return match[0]

    formatted = ISO_DATE.sub(_month, value.strip())
    return re.sub(r"\s+to\s+", " – ", formatted, flags=re.I)


def split_bullets(text: str) -> list[str]:
    cleaned = re.sub(r"^[•\-*]\s+", "", text.strip())
    if not cleaned:
        return []
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9])", cleaned)
    return [part.strip() for part in parts if part.strip()]


def group_skills(skills: list[str]) -> list[tuple[str, list[str]]]:
    cleaned = [item.strip() for item in skills if item and item.strip()]
    if not cleaned:
        return []
    if len(cleaned) <= 4:
        return [("", cleaned)]
    buckets: dict[str, list[str]] = {name: [] for name, _ in SKILL_CATEGORIES}
    other: list[str] = []
    for skill in cleaned:
        key = " ".join(skill.casefold().split())
        placed = False
        for category, members in SKILL_CATEGORIES:
            if key in members:
                buckets[category].append(skill)
                placed = True
                break
        if not placed:
            other.append(skill)
    grouped = [(category, items) for category, items in buckets.items() if items]
    if other:
        grouped.append(("Additional", other))
    return grouped


def _looks_like_stack(value: str) -> bool:
    if not value or "." in value and not any(tok in value for tok in (".js", ".NET")):
        return False
    parts = [part.strip() for part in value.split(",") if part.strip()]
    return len(parts) >= 2 and all(len(part) <= 36 for part in parts)


def render_blocks(content, template):
    contacts = [claim["text"].strip() for claim in content.get("contact", []) if claim.get("text", "").strip()]
    if contacts:
        yield ("name", contacts[0])
        rest = contacts[1:]
        if rest:
            basic = [item for item in rest if not item.lower().startswith(("http://", "https://"))]
            links = [item for item in rest if item.lower().startswith(("http://", "https://"))]
            if basic and links:
                yield ("contact_row", basic)
                yield ("contact_row", links)
            else:
                for idx in range(0, len(rest), 3):
                    yield ("contact_row", rest[idx:idx + 3])

    order = list(HEADINGS)
    if template == "compact":
        order.remove("projects")
        order.insert(order.index("experience"), "projects")

    for section in order:
        claims = content.get(section) or []
        if not claims:
            continue
        yield ("heading", HEADINGS[section])
        if section == "skills":
            for category, items in group_skills([claim["text"] for claim in claims]):
                yield ("skill_group", (category, ", ".join(items)))
        elif section == "summary":
            for claim in claims:
                yield ("body", claim["text"].strip())
        elif section == "experience":
            for claim in claims:
                parts = [part.strip() for part in claim["text"].split(" | ") if part.strip()]
                if len(parts) >= 3 and DATE_RANGE.match(parts[2]):
                    yield ("entry_header", (parts[0], f"{parts[1]} · {format_date_range(parts[2])}"))
                    for detail in parts[3:]:
                        for bullet in split_bullets(detail):
                            yield ("bullet", bullet)
                else:
                    for bullet in split_bullets(claim["text"]):
                        yield ("bullet", bullet)
        elif section == "projects":
            for claim in claims:
                parts = [part.strip() for part in claim["text"].split(" | ") if part.strip()]
                if len(parts) >= 2:
                    yield ("project_header", parts[0])
                    body_start = 1
                    if _looks_like_stack(parts[1]):
                        yield ("tech_stack", parts[1])
                        body_start = 2
                    for detail in parts[body_start:]:
                        for bullet in split_bullets(detail):
                            yield ("bullet", bullet)
                else:
                    for bullet in split_bullets(claim["text"]):
                        yield ("bullet", bullet)
        elif section == "education":
            for claim in claims:
                parts = [part.strip() for part in claim["text"].split(" | ") if part.strip()]
                if len(parts) >= 3:
                    title = f"{parts[0]} in {parts[1]}" if len(parts) >= 4 else parts[0]
                    meta = " · ".join(parts[2:] if len(parts) >= 4 else parts[1:])
                    yield ("entry_header", (title, meta))
                elif len(parts) == 2:
                    yield ("entry_header", (parts[0], parts[1]))
                else:
                    yield ("body", claim["text"].strip())
        else:
            for claim in claims:
                for bullet in split_bullets(claim["text"]):
                    yield ("bullet", bullet)


def render_lines(content, template):
    for kind, value in render_blocks(content, template):
        if kind == "name":
            yield ("name", value)
        elif kind == "contact_row":
            for item in value:
                yield ("contact", item)
        elif kind == "heading":
            yield ("heading", value)
        elif kind == "skill_group":
            label, text = value
            yield ("body", f"{label}: {text}" if label else text)
        elif kind == "entry_header":
            yield ("body", f"{value[0]} · {value[1]}")
        elif kind == "project_header":
            yield ("body", value)
        elif kind == "tech_stack":
            yield ("body", f"Tech Stack: {value}")
        elif kind == "bullet":
            yield ("body", f"• {value}")
        else:
            yield ("body", value)


def contact_link(text):
    if re.fullmatch(r"[\w.!#$%&'*+/=?^_`{|}~-]+@[\w.-]+\.[\w-]+", text):
        return "mailto:" + quote(text, safe="@.+-_")
    if re.fullmatch(r"\+?[\d .()-]{7,32}", text) and sum(ch.isdigit() for ch in text) >= 7:
        return "tel:" + "".join(ch for ch in text if ch == "+" or ch.isdigit())
    try:
        url = urlsplit(text)
        if url.scheme in {"http", "https"} and url.hostname and not (url.username or url.password):
            return text
    except ValueError:
        pass
    return None


@cache
def pdf_fonts():
    win_fonts = Path(os.getenv("WINDIR", "C:/Windows")) / "Fonts"
    pairs = [
        (win_fonts / "arial.ttf", win_fonts / "arialbd.ttf"),
        (Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"), Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")),
        (Path(rl_config.TTFSearchPath[-1]) / "Vera.ttf", Path(rl_config.TTFSearchPath[-1]) / "VeraBd.ttf"),
    ]
    for regular, bold in pairs:
        if regular.is_file() and bold.is_file():
            pdfmetrics.registerFont(TTFont("ResumeText", str(regular)))
            pdfmetrics.registerFont(TTFont("ResumeBold", str(bold)))
            pdfmetrics.registerFontFamily(
                "ResumeText", normal="ResumeText", bold="ResumeBold", italic="ResumeText", boldItalic="ResumeBold",
            )
            return "ResumeText", "ResumeBold"
    return "Helvetica", "Helvetica-Bold"


def theme(template, one_page):
    color, name_size, heading_size, size, margin = THEMES[template]
    body_size = max(10.0, size - (0.5 if one_page and template != "compact" else 0))
    page_margin = 15 if one_page else margin
    return color, name_size, heading_size, body_size, page_margin


def make_pdf(content, template, one_page):
    stream = BytesIO()
    color, name_size, heading_size, size, margin = theme(template, one_page)
    regular, bold = pdf_fonts()
    leading = round(size * 1.15, 2)
    styles = {
        "name": ParagraphStyle(
            "name", fontName=bold, fontSize=name_size, leading=round(name_size * 1.15, 2),
            textColor=HexColor(color), spaceAfter=4, keepWithNext=True,
        ),
        "contact": ParagraphStyle(
            "contact", fontName=regular, fontSize=size, leading=leading,
            textColor=HexColor(BODY_TEXT_COLOR), spaceAfter=1.5, splitLongWords=False,
        ),
        "heading": ParagraphStyle(
            "heading", fontName=bold, fontSize=heading_size, leading=round(heading_size * 1.15, 2),
            textColor=HexColor(color), spaceBefore=7.5, spaceAfter=1.5, keepWithNext=True,
        ),
        "entry": ParagraphStyle(
            "entry", fontName=regular, fontSize=size, leading=leading,
            textColor=HexColor(BODY_TEXT_COLOR), spaceBefore=4, spaceAfter=1.5, keepWithNext=True,
        ),
        "stack": ParagraphStyle(
            "stack", fontName=regular, fontSize=size, leading=leading,
            textColor=HexColor(BODY_TEXT_COLOR), spaceAfter=1.5, keepWithNext=True,
        ),
        "bullet": ParagraphStyle(
            "bullet", fontName=regular, fontSize=size, leading=leading,
            textColor=HexColor(BODY_TEXT_COLOR), leftIndent=11, firstLineIndent=-7,
            spaceAfter=1.5, splitLongWords=True,
        ),
        "body": ParagraphStyle(
            "body", fontName=regular, fontSize=size, leading=leading,
            textColor=HexColor(BODY_TEXT_COLOR), spaceAfter=2, splitLongWords=True,
        ),
    }
    story = []
    for kind, value in render_blocks(content, template):
        if kind == "name":
            story.append(Paragraph(escape(value), styles["name"]))
        elif kind == "contact_row":
            parts = []
            for item in value:
                safe = escape(item)
                link = contact_link(item)
                if link:
                    safe = f'<link href="{escape(link, {"\"": "&quot;"})}">{safe}</link>'
                parts.append(safe)
            story.append(Paragraph(" · ".join(parts), styles["contact"]))
        elif kind == "heading":
            story.append(Paragraph(escape(value), styles["heading"]))
            story.append(HRFlowable(width="100%", thickness=0.6, color=HexColor(RULE_COLOR), spaceBefore=0, spaceAfter=3))
        elif kind == "skill_group":
            label, text = value
            markup = f"<b>{escape(label)}:</b> {escape(text)}" if label else escape(text)
            story.append(Paragraph(markup, styles["body"]))
        elif kind == "entry_header":
            story.append(Paragraph(f"<b>{escape(value[0])}</b> · {escape(value[1])}", styles["entry"]))
        elif kind == "project_header":
            story.append(Paragraph(f"<b>{escape(value)}</b>", styles["entry"]))
        elif kind == "tech_stack":
            story.append(Paragraph(f"<b>Tech Stack:</b> {escape(value)}", styles["stack"]))
        elif kind == "bullet":
            story.append(Paragraph(f"• {escape(value)}", styles["bullet"]))
        else:
            story.append(Paragraph(escape(value), styles["body"]))
    document = SimpleDocTemplate(
        stream, pagesize=A4, leftMargin=margin * mm, rightMargin=margin * mm,
        topMargin=margin * mm, bottomMargin=margin * mm, title="Tailored resume",
    )
    document.build(story)
    return stream.getvalue()


def add_link(paragraph, target, run):
    link = OxmlElement("w:hyperlink")
    link.set(qn("r:id"), paragraph.part.relate_to(target, RELATIONSHIP_TYPE.HYPERLINK, is_external=True))
    link.append(run._element)
    paragraph._p.append(link)


def _heading_rule(paragraph, hex_color):
    ppr = paragraph._p.get_or_add_pPr()
    pbdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), "4")
    bottom.set(qn("w:space"), "1")
    bottom.set(qn("w:color"), hex_color.lstrip("#"))
    pbdr.append(bottom)
    ppr.append(pbdr)


def _add_run(paragraph, text, *, size, bold=False, color=BODY_TEXT_COLOR, link=None):
    run = paragraph.add_run(text)
    run.font.name = "Arial"
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.color.rgb = RGBColor.from_string(color.lstrip("#"))
    if link:
        add_link(paragraph, link, run)
    return run


def make_docx(content, template, one_page):
    document = Document()
    color, name_size, heading_size, size, margin = theme(template, one_page)
    page = document.sections[0]
    page.page_width, page.page_height = Mm(210), Mm(297)
    page.top_margin = page.bottom_margin = page.left_margin = page.right_margin = Mm(margin)
    normal = document.styles["Normal"]
    normal.font.name, normal.font.size = "Arial", Pt(size)
    normal.paragraph_format.space_after = Pt(2)
    normal.paragraph_format.line_spacing = 1.15
    heading = document.styles["Heading 1"]
    heading.font.name, heading.font.size = "Arial", Pt(heading_size)
    heading.font.bold, heading.font.color.rgb = True, RGBColor.from_string(color.lstrip("#"))
    heading.paragraph_format.space_before, heading.paragraph_format.space_after = Pt(7), Pt(3)
    heading.paragraph_format.line_spacing = 1.15
    heading.paragraph_format.keep_with_next = True

    for kind, value in render_blocks(content, template):
        if kind == "name":
            p = document.add_paragraph(style="Normal")
            p.paragraph_format.space_after = Pt(2)
            p.paragraph_format.keep_with_next = True
            _add_run(p, value, size=name_size, bold=True, color=color)
        elif kind == "contact_row":
            p = document.add_paragraph(style="Normal")
            p.paragraph_format.space_after = Pt(1.5)
            for idx, item in enumerate(value):
                if idx > 0:
                    _add_run(p, " · ", size=size)
                _add_run(p, item, size=size, link=contact_link(item))
        elif kind == "heading":
            p = document.add_paragraph(style="Heading 1")
            _add_run(p, value, size=heading_size, bold=True, color=color)
            _heading_rule(p, RULE_COLOR)
        elif kind == "skill_group":
            label, text = value
            p = document.add_paragraph(style="Normal")
            if label:
                _add_run(p, label + ": ", size=size, bold=True)
            _add_run(p, text, size=size)
        elif kind == "entry_header":
            p = document.add_paragraph(style="Normal")
            p.paragraph_format.space_before = Pt(2.5)
            p.paragraph_format.space_after = Pt(1.5)
            p.paragraph_format.keep_with_next = True
            _add_run(p, value[0], size=size, bold=True)
            _add_run(p, " · " + value[1], size=size)
        elif kind == "project_header":
            p = document.add_paragraph(style="Normal")
            p.paragraph_format.space_before = Pt(2.5)
            p.paragraph_format.space_after = Pt(1.5)
            p.paragraph_format.keep_with_next = True
            _add_run(p, value, size=size, bold=True)
        elif kind == "tech_stack":
            p = document.add_paragraph(style="Normal")
            p.paragraph_format.space_after = Pt(1.5)
            p.paragraph_format.keep_with_next = True
            _add_run(p, "Tech Stack: ", size=size, bold=True)
            _add_run(p, value, size=size)
        elif kind == "bullet":
            p = document.add_paragraph(style="Normal")
            p.paragraph_format.left_indent = Pt(11)
            p.paragraph_format.first_line_indent = Pt(-7)
            p.paragraph_format.space_after = Pt(1.5)
            _add_run(p, "• " + value, size=size)
        else:
            p = document.add_paragraph(style="Normal")
            _add_run(p, value, size=size)

    stream = BytesIO()
    document.save(stream)
    return stream.getvalue()


def inspect_exports(content, template="classic", one_page=False) -> dict:
    """Verify PDF/DOCX layout metrics, text extraction, and cross-format parity."""
    pdf_bytes = make_pdf(content, template, one_page)
    docx_bytes = make_docx(content, template, one_page)
    reader = PdfReader(BytesIO(pdf_bytes))
    page_texts = [page.extract_text() or "" for page in reader.pages]
    pdf_text = " ".join(" ".join(page_texts).split())
    word = Document(BytesIO(docx_bytes))
    docx_text = " ".join(" ".join(p.text.split()) for p in word.paragraphs)
    last_page_lines = [line for line in (page_texts[-1] if page_texts else "").splitlines() if line.strip()]
    long_tokens = [
        token for section in content.values() for claim in section
        for token in claim.get("text", "").split()
        if not token.startswith(("http://", "https://")) and len(token) > 65
    ]
    unbalanced_second_page = len(reader.pages) == 2 and len(last_page_lines) < 4
    overflow = bool(long_tokens) or len(reader.pages) > 2 or (one_page and len(reader.pages) > 1) or unbalanced_second_page
    dense_blocks = [
        bullet for kind, value in render_blocks(content, template)
        if kind in {"body", "bullet"}
        for bullet in [value if isinstance(value, str) else ""]
        if len(bullet) > 360
    ]
    return {
        "page_count": len(reader.pages),
        "one_page_fit": len(reader.pages) == 1,
        "text_overflow": overflow,
        "unbalanced_second_page": unbalanced_second_page,
        "section_spacing_ok": not dense_blocks and bool(content.get("contact")),
        "pdf_text_ok": bool(pdf_text) and len(pdf_text) >= 20,
        "pdf_docx_consistent": pdf_text == docx_text,
    }


def filename_for(content, target, extension):
    name = next((claim["text"] for claim in content.get("contact", [])), "Candidate")
    def clean(value):
        result = re.sub(r"[^\w-]+", "_", value, flags=re.UNICODE).strip("_-")
        return (result or "Resume")[:42]
    return "_".join(clean(value) for value in (name, target["company"], target["role"])) + "_Resume." + extension


def store_export(version_id, filename, content):
    directory = export_directory()
    directory.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=directory, delete=False) as stream:
        stream.write(content)
        temp_name = stream.name
    try:
        os.replace(temp_name, directory / f"{version_id}_{filename}")
    finally:
        Path(temp_name).unlink(missing_ok=True)


def clear_exports(version_id):
    for path in export_directory().glob(f"{version_id}_*_Resume.*"):
        if path.suffix in {".pdf", ".docx"}:
            path.unlink(missing_ok=True)
