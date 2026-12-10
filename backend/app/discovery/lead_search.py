
"""Opt-in job lead lookup. Returned snippets are never passed to job matching."""
import json
import logging
import os
from datetime import datetime, timezone
from time import monotonic
from typing import Literal
from urllib.parse import quote, urlsplit

import httpx
from pydantic import Field

from ..repository import url_key
from ..schemas import Input
from .providers import DiscoveryError, HOSTS, ORIGINS, plain, safe_application_url


SearchProvider = Literal["brave", "jooble", "adzuna"]
PROVIDERS = {
    "brave": ("Brave Search", ("HIREPILOT_BRAVE_SEARCH_KEY",), "https://api-dashboard.search.brave.com/"),
    "jooble": ("Jooble India", ("HIREPILOT_JOOBLE_IN_KEY",), "https://in.jooble.org/api/about"),
    "adzuna": ("Adzuna", ("HIREPILOT_ADZUNA_APP_ID", "HIREPILOT_ADZUNA_APP_KEY"), "https://developer.adzuna.com/"),
}
ADZUNA_COUNTRIES = {"gb", "us", "au", "ca", "de", "fr", "nl"}
SEARCH_HOSTS = {"api.search.brave.com", "in.jooble.org", "api.adzuna.com"}
ATS_HOSTS = set().union(*ORIGINS.values()) - set(HOSTS.values())


class LeadSearchInput(Input):
    provider: SearchProvider
    query: str = Field(min_length=3, max_length=180)
    location: str = Field(default="", max_length=100)
    authorize_external: Literal[True]


class GmailAlertsInput(Input):
    authorize_read: Literal[True]


class SearchLogFilter(logging.Filter):
    """Strip credentials in Jooble paths and Adzuna query strings from HTTPX logs."""

    def filter(self, record):
        if isinstance(record.args, tuple):
            record.args = tuple(
                "https://" + value.host + "/[redacted]" if isinstance(value, httpx.URL) and value.host in SEARCH_HOSTS else value
                for value in record.args
            )
        return True


def credentials(provider):
    return [value if value and value not in {".", ".."} else "" for value in
            (os.getenv(key, "").strip() for key in PROVIDERS[provider][1])]


def country():
    return os.getenv("HIREPILOT_ADZUNA_COUNTRY", "gb").strip().casefold()


def status():
    return [{"provider": provider, "name": name, "env": keys, "setup": setup,
             "configured": all(credentials(provider)) and (provider != "adzuna" or country() in ADZUNA_COUNTRIES),
             "coverage": "India" if provider != "adzuna" else country().upper()}
            for provider, (name, keys, setup) in PROVIDERS.items()]


def suggestions(profile):
    if not profile:
        return []
    roles = [row.value for row in profile.preferences if row.kind == "role"][:4]
    places = [row.value for row in profile.preferences if row.kind == "location"][:3]
    skills = [row.name for row in profile.skills][:3]
    years = sorted({item.graduation_year for item in profile.education if item.graduation_year})
    early = "internship" if profile.experience_level == "student" else "entry level" if profile.experience_level == "entry" else "jobs"
    qualifiers = " ".join(filter(None, (early, str(years[-1]) if years and profile.experience_level == "student" else "",
                                        *skills[:1], "remote" if profile.remote_preference == "remote" else "")))
    return [{"query": (role + " " + qualifiers)[:180], "location": place}
            for role in roles for place in (places[:2] or ["India"])][:8]


def fetch(data):
    keys = credentials(data.provider)
    if not all(keys) or data.provider == "adzuna" and country() not in ADZUNA_COUNTRIES:
        raise DiscoveryError("Configure credentials for this provider before searching.")
    logger = logging.getLogger("httpx")
    if not any(isinstance(item, SearchLogFilter) for item in logger.filters):
        logger.addFilter(SearchLogFilter())
    args = {}
    if data.provider == "brave":
        url = "https://api.search.brave.com/res/v1/web/search"
        args = {"params": {"q": " ".join(filter(None, (data.query, data.location, "jobs"))),
                           "country": "IN", "freshness": "pm", "count": 15},
                "headers": {"X-Subscription-Token": keys[0]}}
        result_key = "results"
        link_key = "url"
    elif data.provider == "jooble":
        url = "https://in.jooble.org/api/" + quote(keys[0], safe="")
        args = {"json": {"keywords": data.query, "location": data.location or "India", "page": 1}}
        result_key, link_key = "jobs", "link"
    else:
        url = f"https://api.adzuna.com/v1/api/jobs/{country()}/search/1"
        args = {"params": {"app_id": keys[0], "app_key": keys[1], "what": data.query,
                           "where": data.location, "results_per_page": 15, "max_days_old": 30}}
        result_key, link_key = "results", "redirect_url"
    try:
        with httpx.Client(timeout=httpx.Timeout(15, connect=5), follow_redirects=False, trust_env=False) as client:
            with client.stream("POST" if data.provider == "jooble" else "GET", url, **args) as response:
                response.raise_for_status()
                payload = bytearray()
                deadline = monotonic() + 20
                for block in response.iter_bytes():
                    if monotonic() >= deadline:
                        raise DiscoveryError("The provider response exceeded the read deadline.")
                    payload.extend(block)
                    if len(payload) > 2_000_000:
                        raise DiscoveryError("The provider response exceeded the size limit.")
        body = json.loads(payload)
        if data.provider == "brave":
            body = body.get("web", {})
        rows = body.get(result_key, [])
        if not isinstance(rows, list):
            raise ValueError
    except httpx.HTTPStatusError as error:
        raise DiscoveryError(f"The search provider returned HTTP {error.response.status_code}.") from None
    except (httpx.HTTPError, ValueError, AttributeError, TypeError, RecursionError):
        raise DiscoveryError("The search provider was unavailable or returned an invalid response.") from None

    results, seen = [], set()
    found = datetime.now(timezone.utc).isoformat()
    for row in rows[:50]:
        if not isinstance(row, dict) or not plain(row.get("title"), 160):
            continue
        try:
            link = safe_application_url(row.get(link_key))
            if not link or urlsplit(link).scheme != "https":
                continue
        except DiscoveryError:
            continue
        identity = url_key(link)
        if identity in seen:
            continue
        seen.add(identity)
        company = row.get("company")
        if isinstance(company, dict):
            company = company.get("display_name")
        results.append({"title": plain(row["title"], 160), "company": plain(company, 200),
                        "url": link, "snippet": plain(row.get("description") or row.get("snippet"), 450),
                        "official_board": urlsplit(link).hostname in ATS_HOSTS,
                        "provider": data.provider, "found_at": found})
    return sorted(results, key=lambda row: not row["official_board"])[:15]
