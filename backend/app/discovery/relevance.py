from dataclasses import dataclass
from datetime import date
import re

from sqlalchemy import select

from ..repository import normalized
from ..vault.embeddings import EmbeddingUnavailable
from ..vault.models import VaultChunk
from ..vault.retrieval import EvidenceRetriever
from .models import JobDiscovery, JobObservation
from .providers import level_for
from .service import timestamp


def discovery_records(db, job_ids):
    return {
        row.job_id: row for row in db.scalars(select(JobDiscovery).where(JobDiscovery.job_id.in_(job_ids)))
    } if job_ids else {}


def observation_records(db, job_id):
    return [
        {"provider": row.provider, "board": row.board, "external_id": row.external_id,
         "last_seen": timestamp(row.last_seen), "misses": row.misses}
        for row in db.scalars(select(JobObservation).where(JobObservation.job_id == job_id).order_by(JobObservation.id))
    ]


def source_job_ids(db, provider):
    return set(db.scalars(select(JobObservation.job_id).where(JobObservation.provider == provider))) if provider else set()


def graduation_check(meta, profile):
    low, high = meta.get("graduation_min"), meta.get("graduation_max")
    if low is None and high is None:
        return None
    years = [item.graduation_year for item in profile.education] if profile else []
    eligible = any(year is not None and (low is None or low <= year) and (high is None or year <= high) for year in years)
    requirement = f"Graduation year {low} to {high}" if low and high and low != high else (
        f"Graduation year {low}" if low == high else f"Graduation year {'from ' + str(low) if low else 'through ' + str(high)}"
    )
    return {"requirement": requirement, "status": "met" if eligible else "unverified" if not years or None in years else "not_met"}


def enrollment_check(description, profile):
    if not re.search(r"\b(?:must be (?:a |currently )?(?:enrolled|student)|currently (?:enrolled|pursuing)|"
                     r"current enrollment required)\b", description, re.I):
        return None
    years = [row.graduation_year for row in profile.education] if profile else []
    current_year = date.today().year
    if profile and profile.experience_level == "student" and any(year and year >= current_year for year in years):
        status = "met"
    elif years and all(year and year < current_year for year in years) and profile.experience_level != "student":
        status = "not_met"
    else:
        status = "unverified"
    return {"requirement": "Current enrollment", "status": status}


def too_experienced(level, profile):
    return bool(profile and profile.experience_level in {"entry", "student"} and level in {"mid", "senior"})


@dataclass
class Ranking:
    db: object
    embedder: object
    available: bool = False

    def __post_init__(self):
        self.available = self.db.scalar(select(VaultChunk.id).where(
            VaultChunk.embedding_model == self.embedder.model_id, VaultChunk.embedding.is_not(None),
        ).limit(1)) is not None

    def evaluate(self, item, record, profile, *, detail=False):
        meta = record.details if record else {}
        level = meta.get("level") or level_for(item["title"])
        if record:
            item["discovery"] = {
                **meta, "provider": record.provider, "last_seen": timestamp(record.last_seen),
                "unavailable": record.unavailable, "dismissed": record.dismissed,
                "observations": observation_records(self.db, item["id"]) if detail else [],
            }
        else:
            item["discovery"] = None
        item["experience_level"] = level
        item["profile_level"] = profile.experience_level if profile and profile.experience_level != "unspecified" else None
        if too_experienced(level, profile):
            item["match"]["strong"] = False
            item["match"]["uncertain"].append("The role is above the profile's stated experience level.")
        checks = [graduation_check(meta, profile), enrollment_check(item["description"], profile)]
        for check in filter(None, checks):
            item["match"]["eligibility"].append(check)
            if check["status"] != "met":
                item["match"]["strong"] = False
                if check["status"] == "unverified":
                    item["match"]["uncertain"].append(check["requirement"] + " could not be verified from the candidate profile.")
        hits, score = [], None
        if self.available and (record or detail):
            query = " ".join([item["title"], *item["required_skills"][:12], *item["preferred_skills"][:6],
                              item["experience_requirements"][:140], item["description"][:180]]).strip()[:500]
            try:
                retriever = EvidenceRetriever(self.db, self.embedder)
                if detail:
                    hits = retriever.retrieve_evidence(query, top_k=3)
                    score = hits[0].score if hits else None
                else:
                    score = retriever.top_score(query)
            except EmbeddingUnavailable:
                self.available = False
        semantic = round(score * 100, 1) if score is not None else None
        exact = item["match"]["score"]
        combined = round(exact * .8 + semantic * .2, 1) if exact is not None and semantic is not None else (
            exact if exact is not None else semantic
        )
        item["relevance"] = {"score": combined, "profile_score": exact, "evidence_score": semantic,
                             "evidence": [hit.model_dump() for hit in hits] if detail else []}
        return item


def has_skills(item, terms):
    offered = {normalized(skill) for skill in item["required_skills"] + item["preferred_skills"]}
    return all(normalized(term) in offered for term in terms)
