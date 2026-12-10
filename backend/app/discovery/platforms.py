import re
from typing import Literal
from urllib.parse import urlencode, urlsplit


Platform = Literal["linkedin", "naukri", "indeed", "internshala"]
DOMAINS = {"linkedin": "linkedin.com", "naukri": "naukri.com", "indeed": "indeed.com", "internshala": "internshala.com"}
NAMES = {"linkedin": "LinkedIn", "naukri": "Naukri", "indeed": "Indeed", "internshala": "Internshala"}


def platform_for_host(host):
    host = (host or "").rstrip(".").casefold()
    if host == "indeed.co.in" or host.endswith(".indeed.co.in"):
        return "indeed"
    return next((key for key, domain in DOMAINS.items() if host == domain or host.endswith("." + domain)), None)


def job_platforms(url, source):
    try:
        host = urlsplit(str(url or "")).hostname
    except ValueError:
        host = None
    named = (source or "").split(" · ", 1)[0].strip().casefold()
    return sorted({key for key in (platform_for_host(host), named if named in NAMES else None) if key})


def search_links(profile):
    preferences = profile.preferences if profile else []
    role = next((row.value for row in preferences if row.kind == "role"), "Software Engineer")[:100]
    place = next((row.value for row in preferences if row.kind == "location"), "Hyderabad")[:100]
    remote = bool(profile and profile.remote_preference == "remote")
    kind = next((row.value for row in preferences if row.kind == "job_type"), "any")
    internship = kind == "internship" or (kind == "any" and (not profile or profile.experience_level == "student"))
    if internship and not re.search(r"\bintern(?:ship)?\b", role, re.I):
        role += " internship"
    def slug(value, fallback):
        return re.sub(r"[^a-z0-9]+", "-", value.casefold()).strip("-") or fallback
    role_slug, location_slug = slug(role, "software-engineer"), slug(place, "hyderabad")
    site_role = re.sub(r"-internships?$", "", role_slug) or "software-engineer"
    return {
        "linkedin": "https://www.linkedin.com/jobs/search/?" + urlencode({"keywords": role, "location": place, **({"f_WT": "2"} if remote else {})}),
        "naukri": f"https://www.naukri.com/{role_slug}-jobs-in-{('remote' if remote else location_slug)}",
        "indeed": "https://in.indeed.com/jobs?" + urlencode({"q": role, "l": "Remote" if remote else place}),
        "internshala": (f"https://internshala.com/internships/{site_role}-internship-in-{location_slug}/" if internship and not remote
                        else f"https://internshala.com/internships/work-from-home-{site_role}-internships/" if internship
                        else f"https://internshala.com/jobs/{site_role}-jobs-in-{location_slug}/"),
    }
