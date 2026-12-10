from datetime import date
import re

from .repository import normalized


DEGREES = {"high_school": 1, "associate": 2, "bachelor": 3, "master": 4, "doctorate": 5}
WEIGHTS = {"skills": 35, "projects": 25, "experience": 20, "education": 10, "location": 10}
SKILL_ALIASES = {
    "retrieval augmented generation": "rag",
    "retrieval-augmented generation": "rag",
    "llms": "llm",
    "large language models": "llm",
    "large language model": "llm",
    "llm integration": "llm",
    "gen ai": "generative ai",
    "genai": "generative ai",
    "ai agents": "agentic ai",
    "ai agent": "agentic ai",
    "agentic workflows": "agentic ai",
    "ml": "machine learning",
    "nlp": "natural language processing",
    "postgres": "postgresql",
    "nextjs": "next.js",
    "nodejs": "node.js",
    "reactjs": "react",
    "react.js": "react",
    "rest api": "rest",
    "rest apis": "rest",
    "scikit learn": "scikit-learn",
    "golang": "go",
    "ci cd": "ci/cd",
}
INDIA_LOCATION_KEYS = {
    "india", "hyderabad", "bengaluru", "bangalore", "mumbai", "chennai", "pune", "delhi", "new delhi",
    "delhi ncr", "ncr", "gurugram", "gurgaon", "noida", "kolkata", "ahmedabad", "coimbatore", "kochi", "karnataka", "telangana",
}
LOCATION_SYNONYMS = {
    "bangalore": {"bangalore", "bengaluru"},
    "bengaluru": {"bangalore", "bengaluru"},
    "gurgaon": {"gurgaon", "gurugram", "delhi ncr"},
    "gurugram": {"gurgaon", "gurugram", "delhi ncr"},
    "delhi": {"delhi", "new delhi", "delhi ncr"},
    "new delhi": {"delhi", "new delhi", "delhi ncr"},
    "noida": {"noida", "delhi ncr"},
    "delhi ncr": {"delhi ncr", "delhi", "new delhi", "gurgaon", "gurugram", "noida", "ncr"},
}


def skill_key(value):
    name = normalized(value)
    if name.endswith((" (rag)", " (llm)", " (llms)", " (nlp)", " (ml)", " (genai)")):
        name = name.rsplit(" (", 1)[0]
    return SKILL_ALIASES.get(name, name)


def experience_days(records, today):
    """Merge overlapping employment and internship intervals."""
    intervals = sorted(
        (item.start_date, min(item.end_date or today, today))
        for item in records if item.start_date < today
    )
    total = 0
    last_end = date.min
    for start, end in intervals:
        total += max(0, (end - max(start, last_end)).days)
        last_end = max(last_end, end)
    return total


def match(job, profile, today: date) -> dict:
    required = {skill_key(value): value for value in job["required_skills"]}
    preferred = {skill_key(value): value for value in job["preferred_skills"] if skill_key(value) not in required}
    requested = required | preferred
    project_skills = {skill_key(tag.name) for project in (profile.projects if profile else []) for tag in project.skills}
    skills = {skill_key(entry.name) for entry in (profile.skills if profile else [])} | project_skills
    matched = skills & requested.keys()
    missing = requested.keys() - skills
    uncertain = []
    # Prose is preserved as an explicit manual review item.
    for label, key in (("Experience", "experience_requirements"), ("Education", "education_requirements")):
        if job[key]:
            uncertain.append(f"{label}: {job[key]}")
    eligibility = [
        {"requirement": f"Required skill: {label}", "status": "met" if key in skills else "unverified"}
        for key, label in required.items()
    ]
    for check in eligibility:
        if check["status"] == "unverified":
            uncertain.append(check["requirement"])

    skill_total = 2 * len(required) + len(preferred)
    skill_ratio = (2 * len(matched & required.keys()) + len(matched & preferred.keys())) / skill_total if skill_total else None
    project_ratio = len(project_skills & requested.keys()) / len(requested) if requested else None

    minimum_years = job["minimum_years"]
    years = experience_days(profile.experience if profile else [], today) / 365.2425
    experience_ratio = None
    if minimum_years is not None:
        experience_ratio = min(1, years / minimum_years) if minimum_years else 1
        status = "met" if experience_ratio == 1 else ("not_met" if profile and profile.experience else "unverified")
        eligibility.append({"requirement": f"{minimum_years:g} years of recorded experience", "status": status})
        if status == "unverified":
            uncertain.append("Minimum experience has no dated evidence in the profile.")

    minimum_degree = job["minimum_degree"]
    education_ratio = None
    if minimum_degree:
        education = profile.education if profile else []
        completed = [
            DEGREES.get(item.degree, 0)
            for item in education if item.graduation_year and item.graduation_year < today.year
        ]
        highest = max(completed, default=0)
        education_ratio = float(highest >= DEGREES[minimum_degree])
        status = "met" if education_ratio else ("not_met" if highest else "unverified")
        eligibility.append({"requirement": f"Minimum degree: {minimum_degree.replace('_', ' ')}", "status": status})
        if status == "unverified":
            uncertain.append("Degree completion needs verification. Only past graduation years count as completed.")

    location_ratio = None
    if profile:
        locations = {normalized(entry.value) for entry in profile.preferences if entry.kind == "location"}
        expanded_locations = set(locations)
        for place in locations:
            expanded_locations.update(LOCATION_SYNONYMS.get(place, ()))
        city = normalized(job["location"])
        location_parts = {normalized(part) for part in re.split(r"[,;/()|]", job["location"])} | {city}
        geographic_match = bool((location_parts & expanded_locations) - {"remote", ""}) or (
            "india" in locations and bool(location_parts & INDIA_LOCATION_KEYS)
        )
        preference = profile.remote_preference
        mode = job["work_mode"]
        if mode != "unspecified" and preference != "any" and preference != mode:
            location_ratio = 0
        elif city and locations and (mode != "remote" or preference != "remote"):
            location_ratio = float(geographic_match)
        elif mode == "remote" and preference == "remote":
            location_ratio = 1
        elif mode != "unspecified" and preference == mode:
            location_ratio = 1
        elif locations or preference != "any":
            uncertain.append("Location or work arrangement could not be verified.")
    if not requested:
        uncertain.append("No structured skills were entered for this job.")

    ratios = {"skills": skill_ratio, "projects": project_ratio, "experience": experience_ratio,
              "education": education_ratio, "location": location_ratio}
    breakdown = {
        key: {"points": round(ratios[key] * weight, 1) if ratios[key] is not None and profile else None, "weight": weight}
        for key, weight in WEIGHTS.items()
    }
    score = round(sum(item["points"] or 0 for item in breakdown.values()), 1) if profile else None
    strong = bool(score is not None and score >= 75 and all(check["status"] == "met" for check in eligibility)
                  and not job["experience_requirements"] and not job["education_requirements"])
    return {
        "score": score, "breakdown": breakdown, "strong": strong,
        "assessed_weight": sum(item["weight"] for item in breakdown.values() if item["points"] is not None),
        "matched_skills": [label for key, label in requested.items() if key in matched],
        "missing_skills": [label for key, label in requested.items() if key in missing],
        "uncertain": uncertain, "eligibility": eligibility,
    }
