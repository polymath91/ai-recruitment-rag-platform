import csv
import ipaddress
import json
import re
import time
from dataclasses import dataclass
from html import unescape
from html.parser import HTMLParser
from io import StringIO
from math import ceil
from typing import Protocol
from urllib.parse import urlsplit

import httpx
from pydantic import ValidationError

from ..matching import skill_key
from ..resume.tailoring import DEGREES, TECH, meaningful_lines, terms_in
from .platforms import NAMES, platform_for_host
from .schemas import ImportedJob


TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", re.ASCII)
ORIGINS = {
    "greenhouse": {"boards.greenhouse.io", "job-boards.greenhouse.io", "boards-api.greenhouse.io"},
    "lever": {"jobs.lever.co", "api.lever.co"},
    "ashby": {"jobs.ashbyhq.com", "api.ashbyhq.com"},
    "smartrecruiters": {"jobs.smartrecruiters.com", "api.smartrecruiters.com"},
}
HOSTS = {"greenhouse": "boards-api.greenhouse.io", "lever": "api.lever.co", "ashby": "api.ashbyhq.com",
         "smartrecruiters": "api.smartrecruiters.com"}
MAX_BYTES = 12 * 1024 * 1024
PAGE_SIZE = 100
MAX_LEVER_PAGES = 10


class DiscoveryError(ValueError):
    pass


def board_identifier(provider: str, value: str) -> str:
    if provider not in ORIGINS:
        raise DiscoveryError("Choose a supported board provider.")
    candidate = value.strip()
    if provider == "greenhouse":
        candidate = candidate.lower()
    if TOKEN.fullmatch(candidate):
        return candidate
    message = "Enter a board identifier or an HTTPS board URL for the selected provider."
    try:
        parsed = urlsplit(candidate)
        if (parsed.scheme != "https" or parsed.hostname not in ORIGINS[provider] or parsed.port is not None
                or parsed.username is not None or parsed.password is not None or parsed.fragment
                or "\\" in candidate or "%" in parsed.path):
            raise DiscoveryError(message)
    except ValueError as error:
        raise DiscoveryError(message) from error
    path = parsed.path.strip("/").split("/")
    if parsed.hostname == HOSTS[provider]:
        prefix, tail = {"greenhouse": (["v1", "boards"], ["jobs"]), "lever": (["v0", "postings"], []),
                        "ashby": (["posting-api", "job-board"], []),
                        "smartrecruiters": (["v1", "companies"], ["postings"])}[provider]
        if len(path) != len(prefix) + len(tail) + 1 or path[:len(prefix)] != prefix or path[len(prefix) + 1:] != tail:
            raise DiscoveryError(message)
        path = [path[len(prefix)]]
    if len(path) != 1 or not TOKEN.fullmatch(path[0]):
        raise DiscoveryError(message)
    return path[0]


def safe_application_url(value: str | None) -> str | None:
    if not value:
        return None
    value = str(value)
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or "").rstrip(".").lower()
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            address = None
        if (parsed.scheme not in {"https", "http"} or parsed.username is not None or parsed.password is not None
                or not re.fullmatch(r"[a-z0-9.-]+", host, re.ASCII) or "." not in host or address is not None
                or re.fullmatch(r"(?:\d+|0x[0-9a-f]+)(?:\.(?:\d+|0x[0-9a-f]+))*", host)
                or host.endswith((".local", ".localhost", ".internal", ".test.invalid")) or "\\" in value
                or any(ord(char) < 32 for char in value)):
            raise ValueError
        return value
    except (TypeError, ValueError) as error:
        raise DiscoveryError("Application URL must be a public HTTP or HTTPS address without credentials.") from error


class TextParser(HTMLParser):
    block = {"p", "br", "div", "section", "article", "hr", "ul", "ol", "li", "tr", "td", "blockquote",
             "h1", "h2", "h3", "h4", "h5", "h6", "pre"}
    hidden = {"script", "style", "template", "noscript", "svg", "iframe", "object", "head"}

    def __init__(self):
        super().__init__()
        self.parts = []
        self.skipped = []

    def handle_starttag(self, tag, attrs):
        if tag in self.hidden:
            self.skipped.append(tag)
        if not self.skipped and tag in self.block:
            self.parts.append("\n")

    def handle_startendtag(self, tag, attrs):
        if not self.skipped and tag in self.block:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if self.skipped and tag == self.skipped[-1]:
            self.skipped.pop()
        if not self.skipped and tag in self.block:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skipped:
            self.parts.append(data)


def plain(value, limit=40000):
    text = str(value or "")[:limit * 4]
    text = unescape(unescape(text))
    parser = TextParser()
    parser.feed(text)
    parser.close()
    text = "".join(parser.parts)
    clean = "\n".join(" ".join(line.split()) for line in text.splitlines() if line.strip())
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", clean)[:limit].strip()


def mode_for(value):
    name = plain(value, 40).lower().replace("-", "").replace(" ", "")
    return {"remote": "remote", "hybrid": "hybrid", "onsite": "onsite"}.get(name, "unspecified")


def level_for(title):
    if re.search(r"\b(?:intern|internship|interns)\b", title, re.I):
        return "internship"
    if re.search(r"\b(senior|staff|principal|director|manager|lead)\b", title, re.I):
        return "senior"
    if re.search(r"\b(entry[- ]level|new grad(?:uate)?|graduate program|junior|trainee|apprentice|freshers?)\b", title, re.I):
        return "entry"
    if re.search(r"\b(mid[- ]level|intermediate)\b|\b(?:engineer|developer|sde)[ -]+(?:ii|2)\b", title, re.I):
        return "mid"
    return None


AMBIGUOUS_TECH = {"go", "rest", "excel", "swift"}
GO_FALSE_POSITIVE = re.compile(r"\bGo\s+(?:to|above|beyond|through|deep|into|fast|further|ahead|back|on|up|down)\b")


def _tech_terms(line):
    found = terms_in(line, TECH)
    result = []
    for term in found:
        if term.casefold() in AMBIGUOUS_TECH:
            if not re.search(r"(?<![\w.+#])" + re.escape(term) + r"(?![\w+#]|\.[\w])", line):
                continue
            if term == "Go" and GO_FALSE_POSITIVE.search(line) and "Golang" not in line:
                continue
        result.append(term)
    return result


def extract_requirements(description):
    required, preferred, experience, education = [], [], [], []
    group = ""
    years = degree = grad_min = grad_max = None
    mode = "unspecified"
    salary = ""
    required_headings = {
        "required skills", "required technical skills", "required qualifications", "minimum qualifications",
        "key qualifications", "qualifications", "requirements", "core skills & eligibility", "core skills and eligibility",
        "what you bring", "what you'll bring", "what you'll bring to the table",
        "what we're looking for", "what we are looking for", "who you are", "basic qualifications", "must have",
    }
    preferred_headings = {
        "preferred", "preferred skills", "preferred qualifications", "preferred experience",
        "desired skills", "desired qualifications", "nice to have", "nice to haves",
        "good to have", "added advantage", "bonus", "bonus skills", "bonus points", "plus",
        "skills", "technical skills", "tech stack", "core skills",
    }
    role_headings = {
        "responsibilities", "key responsibilities", "what you'll do", "what you will do",
        "what you'll own", "what you will own", "about the role", "the role", "role overview",
        "role summary", "job profile", "job description", "what we are building", "what we're building",
        "candidate persona",
    }
    ignore_headings = {
        "benefits", "perks", "what we offer", "what you'll get", "what you will get",
        "about us", "about the company", "company overview", "company profile",
        "who are we?", "who are we", "key milestones", "awards & recognition", "equal opportunity",
    }
    for line in meaningful_lines(description):
        name, separator, rest = line.partition(":")
        label = name.lower().replace("’", "'").replace("-", " ").strip()
        matched_group = (
            "preferred" if label in preferred_headings else
            "required" if label in required_headings else
            "role" if label in role_headings or label.startswith(("what you'll own", "what you will own")) else
            "ignore" if label in ignore_headings or label.startswith(("why ", "working at ", "benefits of ")) or label.endswith("product suite") else
            None
        )
        if matched_group is not None and (separator or len(line) < 60):
            group = matched_group
            if not rest.strip():
                continue
            line = rest.strip()
        low = line.lower()
        optional = group == "preferred" or bool(re.search(
            r"\b(preferred|optional|bonus|nice[- ]to[- ]have|good to have|desired|a plus|is a plus|would be a plus|"
            r"advantageous|familiarity with|exposure to)\b", low,
        ))
        mandatory = not optional and (group == "required" or bool(re.search(r"\b(required|must|minimum|at least)\b", low)))
        if not optional:
            grad = re.search(r"\b(?:graduation year|graduating in|class of|graduation batch|batch of)\s*[: ]\s*"
                             r"(20\d{2})(?:\s*(?:to|[–-])\s*(20\d{2}))?\b", low) or re.search(
                r"\b(20\d{2})(?:\s*(?:or|/|to|[–-])\s*(20\d{2}))?\s+graduates?\b", low
            )
            if grad:
                grad_min, grad_max = sorted((int(grad[1]), int(grad[2] or grad[1])))
        if mandatory and not re.search(
            r"\b(?:either|at least one|any of|such as|e\.g\.|for example|or similar|or equivalent|one of)\b|\bor\b|/|\band/or\b", low
        ):
            required.extend(_tech_terms(line))
        elif optional or mandatory:
            preferred.extend(_tech_terms(line))
        elif group != "ignore":
            preferred.extend(_tech_terms(line))
        length = re.search(r"\b(\d{1,2})(?:\+|\s*[–-]\s*\d{1,2})?\s+(years?|months?)\b", low)
        if length:
            experience.append(line)
            explicit = mandatory or (not optional and bool(re.search(r"\bwith\s+\d", low)))
            if explicit and re.search(r"\b(experience|working|hands.on|professional)\b", low) and not re.search(r"\b(or|up to|less than)\b", low):
                months = length[2].startswith("month")
                floor = ceil(int(length[1]) * 10 / 12) / 10 if months else int(length[1])
                years = max(years or 0, min(floor, 80))
        if re.search(r"\b(degree (?:in|required|preferred)|bachelor|master|doctorate|phd|graduat(?:e|ion))\b", low):
            education.append(line)
            if mandatory and not re.search(r"\b(or|equivalent|either)\b", low):
                if re.search(r"\bbachelor", low):
                    degree = "bachelor"
                elif re.search(r"\bmaster", low):
                    degree = "master"
                elif re.search(r"\b(phd|doctorate)\b", low):
                    degree = "doctorate"
                grad = re.search(r"\bgraduation year\s+(20\d{2})(?:\s*(?:to|[–-])\s*(20\d{2}))?\b", low)
                if grad:
                    grad_min, grad_max = sorted((int(grad[1]), int(grad[2] or grad[1])))
        if label in {"workplace type", "work arrangement", "work model"} and separator:
            mode = mode_for(rest)
        if not salary and re.search(r"\b(salary|compensation|pay range|base pay)\b", low) and re.search(r"[$€£]|\b(?:USD|EUR|GBP|CAD|INR)\b", line):
            salary = line[:320]
    required_list = []
    seen_required = set()
    for term in required:
        key = skill_key(term)
        if key not in seen_required:
            seen_required.add(key)
            required_list.append(term)
    preferred_list = []
    seen_preferred = set(seen_required)
    for term in preferred:
        key = skill_key(term)
        if key not in seen_preferred:
            seen_preferred.add(key)
            preferred_list.append(term)
    return {
        "required_skills": required_list[:60],
        "preferred_skills": preferred_list[:60],
        "experience_requirements": "\n".join(experience)[:12000], "education_requirements": "\n".join(education)[:12000],
        "minimum_years": years, "minimum_degree": degree if degree in DEGREES else None, "graduation_min": grad_min,
        "graduation_max": grad_max, "work_mode": mode, "salary": salary,
    }


def normalize(data):
    payload = dict(data)
    title = plain(payload.get("title"), 160)
    description = plain(payload.get("description"))
    suggestions = extract_requirements(description)
    for field, value in suggestions.items():
        if payload.get(field) in (None, "", [], "unspecified"):
            payload[field] = value
    for field, limit in (("company", 200), ("department", 240), ("employment_type", 120),
                         ("location", 160), ("salary", 320), ("source", 120),
                         ("experience_requirements", 12000), ("education_requirements", 12000)):
        if field in payload:
            payload[field] = plain(payload[field], limit)
    internship = bool(re.search(r"\binternship\b", payload.get("employment_type") or "", re.I))
    payload.update(title=title, description=description, level="internship" if internship else payload.get("level") or level_for(title),
                   application_url=safe_application_url(payload.get("application_url")))
    if not payload.get("source") and payload["application_url"]:
        hostname = urlsplit(payload["application_url"]).hostname or ""
        label = NAMES.get(platform_for_host(hostname))
        if not label and any(hostname == domain or hostname.endswith("." + domain) for domain in ("indeed.com", "indeed.co.in")):
            label = "Indeed"
        if label:
            payload["source"] = label + " · manual import"
    return ImportedJob.model_validate(payload)


@dataclass
class BoardResult:
    jobs: list[ImportedJob]
    skipped: int = 0
    complete: bool = True
    limited: bool = False


class JobSourceProvider(Protocol):
    def fetch(self, api: "PublicHTTP", board: str, company: str) -> BoardResult: ...


def object_field(row, name):
    value = row.get(name)
    return value if isinstance(value, dict) else {}


def names(values, field="name"):
    return ", ".join(dict.fromkeys(str(row.get(field)) for row in (values or []) if isinstance(row, dict) and row.get(field)))


def greenhouse_job(row, company):
    attributes = {str(item.get("name", "")).lower(): item.get("value")
                  for item in (row.get("metadata") or []) if isinstance(item, dict)}
    return {
        "external_id": str(row["id"]), "company": company, "title": row["title"], "description": row.get("content"),
        "department": names(row.get("departments")), "location": object_field(row, "location").get("name"),
        "work_mode": mode_for(attributes.get("workplace type") or attributes.get("work arrangement")),
        "employment_type": attributes.get("employment type"), "salary": attributes.get("salary range") or attributes.get("salary"),
        "application_url": row.get("absolute_url"), "published_at": row.get("first_published"),
        "source_updated_at": row.get("updated_at"), "source": "Greenhouse",
    }


def lever_job(row, company):
    categories = object_field(row, "categories")
    parts = [row.get("descriptionPlain") or row.get("description") or row.get("descriptionBodyPlain") or ""]
    for entry in row.get("lists") or []:
        if isinstance(entry, dict):
            parts.extend([str(entry.get("text") or "") + ":", str(entry.get("content") or "")])
    parts.append(row.get("additionalPlain") or row.get("additional") or "")
    salary = object_field(row, "salaryRange")
    salary_text = row.get("salaryDescriptionPlain") or row.get("salaryDescription") or ""
    if salary.get("currency") and isinstance(salary.get("min"), (int, float)) and isinstance(salary.get("max"), (int, float)):
        interval = str(salary.get("interval") or "").removeprefix("per-")
        suffix = " per " + interval if interval else ""
        salary_text = f'{salary["currency"]} {salary["min"]:,}–{salary["max"]:,}{suffix}'
    locations = categories.get("allLocations")
    return {
        "external_id": str(row["id"]), "company": company, "title": row["text"],
        "description": "\n".join(str(part) for part in parts),
        "department": categories.get("department") or categories.get("team"),
        "location": ", ".join(str(value) for value in locations) if isinstance(locations, list) and locations else categories.get("location"),
        "employment_type": categories.get("commitment"), "work_mode": mode_for(row.get("workplaceType")),
        "application_url": row.get("applyUrl") or row.get("hostedUrl"), "salary": salary_text,
        "published_at": row.get("createdAt"), "source_updated_at": row.get("updatedAt"), "source": "Lever",
    }


def parsed_rows(rows, mapper, company, complete=True):
    jobs, skipped, ids = [], 0, set()
    for row in rows:
        try:
            if not isinstance(row, dict) or type(row.get("id")) not in {str, int} or not str(row["id"]).strip():
                raise DiscoveryError("Missing provider ID.")
            job = normalize(mapper(row, company))
            if job.external_id in ids:
                raise DiscoveryError("Repeated provider ID.")
            ids.add(job.external_id)
            jobs.append(job)
        except (DiscoveryError, ValidationError, TypeError, ValueError, KeyError):
            skipped += 1
    return BoardResult(jobs, skipped, complete and not skipped)


class Greenhouse:
    def fetch(self, api, board, company):
        board = board_identifier("greenhouse", board)
        body = api.get(f"https://{HOSTS['greenhouse']}/v1/boards/{board}/jobs", {"content": "true"})
        if not isinstance(body, dict) or not isinstance(body.get("jobs"), list):
            raise DiscoveryError("Greenhouse returned an unexpected response.")
        rows = body["jobs"]
        complete = object_field(body, "meta").get("total", len(rows)) == len(rows)
        return parsed_rows(rows, greenhouse_job, company, complete)


class Lever:
    def fetch(self, api, board, company):
        board = board_identifier("lever", board)
        rows = []
        for page in range(MAX_LEVER_PAGES):
            part = api.get(f"https://{HOSTS['lever']}/v0/postings/{board}", {
                "mode": "json", "limit": PAGE_SIZE, "skip": page * PAGE_SIZE,
            })
            if not isinstance(part, list) or len(part) > PAGE_SIZE:
                raise DiscoveryError("Lever returned an unexpected page.")
            rows.extend(part)
            if len(part) < PAGE_SIZE:
                return parsed_rows(rows, lever_job, company)
        return parsed_rows(rows, lever_job, company, complete=False)


class Ashby:
    def fetch(self, api, board, company):
        board = board_identifier("ashby", board)
        body = api.get(f"https://{HOSTS['ashby']}/posting-api/job-board/{board}", {})
        if not isinstance(body, dict) or not isinstance(body.get("jobs"), list):
            raise DiscoveryError("Ashby returned an unexpected response.")
        rows = [row for row in body["jobs"] if not isinstance(row, dict) or row.get("isListed") is not False]
        return parsed_rows(rows, self.posting, company)

    @staticmethod
    def posting(row, company):
        return {
            "external_id": str(row["id"]), "company": company, "title": row["title"],
            "description": row.get("descriptionPlain") or row.get("descriptionHtml"),
            "location": row.get("location"), "department": row.get("department"),
            "work_mode": mode_for(row.get("workplaceType")) if row.get("workplaceType") else
                         "remote" if row.get("isRemote") is True else "unspecified",
            "employment_type": re.sub(r"(?<=[a-z])(?=[A-Z])", " ", str(row.get("employmentType") or "")),
            "application_url": row.get("applyUrl") or row.get("jobUrl"),
            "published_at": row.get("publishedAt"), "source": "Ashby",
        }


class SmartRecruiters:
    """Approach the public India listings without fetching an employer's complete global inventory."""

    def fetch(self, api, board, company):
        board = board_identifier("smartrecruiters", board)
        url = f"https://{HOSTS['smartrecruiters']}/v1/companies/{board}/postings"
        body = api.get(url, {"country": "in", "limit": 100})
        if not isinstance(body, dict) or not isinstance(body.get("content"), list):
            raise DiscoveryError("SmartRecruiters returned an unexpected response.")
        rows = body["content"]
        candidates = [row for row in rows if isinstance(row, dict) and re.search(
            r"\b(?:software|developer|python|flutter|backend|frontend|full.stack|intern|internship|apprentice|automation|ai|cloud|service desk|support)\b",
            str(row.get("name", "")), re.I,
        )]
        candidates.sort(key=lambda row: not bool(re.search(
            r"\b(?:intern|internship|apprentice|trainee|graduate|fresher|junior|entry\s*level)\b", str(row.get("name", "")), re.I)))
        details, failures = [], 0
        for row in candidates[:16]:
            key = row.get("id")
            if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9-]{1,100}", key):
                failures += 1
                continue
            try:
                detail = api.get(url + "/" + key, {})
                if not isinstance(detail, dict) or detail.get("active") is False or detail.get("visibility", "PUBLIC") != "PUBLIC":
                    failures += 1
                    continue
                details.append({**detail, "id": key})
            except DiscoveryError:
                failures += 1
        normalized = parsed_rows(details, self.posting, company, complete=False)
        # This endpoint intentionally samples postings. Absence cannot close jobs.
        return BoardResult(normalized.jobs, normalized.skipped + failures, complete=False, limited=True)

    @staticmethod
    def posting(row, company):
        sections = object_field(object_field(row, "jobAd"), "sections")
        description = "\n".join(
            ("Minimum qualifications:\n" if key == "qualifications" else "") + plain(value.get("text"))
            for key, value in sections.items() if isinstance(value, dict) and value.get("text")
        )
        location = object_field(row, "location")
        place = ", ".join(str(location[key]) for key in ("city", "region") if location.get(key))
        employment = object_field(row, "typeOfEmployment").get("label")
        level = str(object_field(row, "experienceLevel").get("label") or "")
        return {
            "external_id": row["id"], "company": company, "title": row["name"], "description": description,
            "location": (place + ", India") if place else "India",
            "work_mode": "remote" if location.get("remote") is True else "unspecified",
            "level": "entry" if level.casefold() == "entry level" else None, "employment_type": employment,
            "application_url": row.get("applyUrl") or row.get("postingUrl"),
            "published_at": row.get("releasedDate"), "source": "SmartRecruiters",
        }


PROVIDERS: dict[str, JobSourceProvider] = {"greenhouse": Greenhouse(), "lever": Lever(), "ashby": Ashby(),
                                          "smartrecruiters": SmartRecruiters()}


class PublicHTTP:
    def __init__(self, client: httpx.Client, sleeper=time.sleep):
        self.client = client
        self.sleep = sleeper
        self.last_request = 0.0
        self.checkpoint = None

    def get(self, url, params):
        parsed = urlsplit(url)
        if (parsed.scheme != "https" or parsed.netloc not in HOSTS.values() or parsed.query or parsed.fragment
                or parsed.username or parsed.password):
            raise DiscoveryError("Destination is outside the supported public API hosts.")
        for attempt in range(2):
            if self.checkpoint:
                self.checkpoint()
            try:
                delay = max(0, 0.5 - (time.monotonic() - self.last_request))
                if delay:
                    self.sleep(delay)
                self.last_request = time.monotonic()
                with self.client.stream("GET", url, params=params, follow_redirects=False) as response:
                    if response.status_code in {429, 502, 503, 504} and attempt == 0:
                        requested = response.headers.get("Retry-After")
                        if requested and (not requested.isdecimal() or int(requested) > 5):
                            raise DiscoveryError("Provider requested a longer delay. Try again later.")
                        self.sleep(max(1, int(requested or "1")))
                        continue
                    if response.status_code != 200:
                        raise DiscoveryError(f"Provider returned HTTP {response.status_code}.")
                    body = bytearray()
                    for block in response.iter_bytes():
                        if self.checkpoint:
                            self.checkpoint()
                        if len(body) + len(block) > MAX_BYTES:
                            raise DiscoveryError("Provider response exceeds the import size limit.")
                        body.extend(block)
                        if time.monotonic() - self.last_request > 25:
                            raise DiscoveryError("Provider response exceeded the total read deadline.")
                return json.loads(body)
            except (httpx.TimeoutException, httpx.NetworkError) as error:
                if attempt == 0:
                    self.sleep(1)
                    continue
                raise DiscoveryError("Provider could not be reached before the deadline.") from error
            except httpx.HTTPError as error:
                raise DiscoveryError("Provider connection failed.") from error
            except (json.JSONDecodeError, UnicodeError, RecursionError) as error:
                raise DiscoveryError("Provider did not return valid JSON.") from error
        raise DiscoveryError("Provider requested a retry.")


def bulk_rows(format_name, content):
    try:
        if format_name == "json":
            rows = json.loads(content)
        else:
            reader = csv.DictReader(StringIO(content.lstrip("\ufeff")), strict=True)
            if not reader.fieldnames or not {"title", "company", "description"}.issubset(reader.fieldnames):
                raise DiscoveryError("CSV requires title, company and description headers.")
            if len(set(reader.fieldnames)) != len(reader.fieldnames):
                raise DiscoveryError("CSV headers must be unique.")
            rows = list(reader)
    except (json.JSONDecodeError, csv.Error, RecursionError) as error:
        raise DiscoveryError("The import is not valid " + format_name.upper() + ".") from error
    if not isinstance(rows, list) or not 1 <= len(rows) <= 500:
        raise DiscoveryError("Upload a list of 1 to 500 job records.")
    jobs, errors = [], []
    for index, row in enumerate(rows, 1):
        try:
            if not isinstance(row, dict) or None in row:
                raise DiscoveryError("Expected a record with the same number of values as its headers.")
            if format_name == "csv":
                row = {key: value for key, value in row.items() if value not in ("", None)}
                for field in ("required_skills", "preferred_skills"):
                    if field in row:
                        row[field] = [piece.strip() for piece in re.split(r"[,;]", row[field]) if piece.strip()]
            jobs.append((index, normalize(row)))
        except (DiscoveryError, ValidationError, TypeError, ValueError) as error:
            reason = error.errors(include_input=False)[0]["msg"] if isinstance(error, ValidationError) else str(error)
            errors.append(f"Record {index}: {reason}")
    return jobs, errors
