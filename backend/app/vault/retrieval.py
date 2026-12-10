from heapq import nlargest
from itertools import chain

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from .embeddings import Embedder, unit_vectors
from .models import EvidenceRecord, EvidenceRejection, VaultChunk, VaultDocument
from .schemas import EvidenceFilters, SearchHit, SearchInput
from .service import source_for


MIN_SIMILARITY = 0.15


class EvidenceRetriever:
    def __init__(self, session: Session, embedder: Embedder):
        self.session = session
        self.embedder = embedder

    def _rank(self, request: SearchInput):
        filters = request.filters
        vectors = select(VaultChunk.id, VaultChunk.embedding).join(VaultDocument).where(
            VaultDocument.status == "ready",
            VaultChunk.embedding_model == self.embedder.model_id,
            VaultChunk.embedding.is_not(None),
        )
        if filters.document_id is not None:
            vectors = vectors.where(VaultChunk.document_id == filters.document_id)
        if filters.document_type:
            vectors = vectors.where(VaultDocument.document_type == filters.document_type)
        rejected_ids = select(EvidenceRejection.evidence_id)
        if filters.evidence_type:
            vectors = vectors.where(VaultChunk.evidence.any(
                (EvidenceRecord.evidence_type == filters.evidence_type) & EvidenceRecord.id.not_in(rejected_ids)
            ))
        else:
            vectors = vectors.where(~VaultChunk.evidence.any() | VaultChunk.evidence.any(EvidenceRecord.id.not_in(rejected_ids)))

        def rank(rows, query_vector):
            for chunk_id, payload in rows:
                if len(payload) != query_vector.nbytes:
                    continue
                vector = np.frombuffer(payload, dtype="<f4")
                score = min(1.0, float(np.dot(query_vector, vector)))
                if score >= MIN_SIMILARITY:
                    yield score, -chunk_id

        with self.session.execute(vectors.execution_options(yield_per=128)) as result:
            first = next(result, None)
            if first is None:
                return []
            query_vector = unit_vectors(self.embedder, [request.query])[0]
            return nlargest(request.top_k, rank(chain([first], result), query_vector))

    def top_score(self, query: str) -> float | None:
        ranks = self._rank(SearchInput(query=query, top_k=1))
        return round(ranks[0][0], 4) if ranks else None

    def retrieve_evidence(self, query: str, filters: EvidenceFilters | None = None, top_k: int = 8) -> list[SearchHit]:
        request = SearchInput(query=query, filters=filters or EvidenceFilters(), top_k=top_k)
        filters = request.filters
        best = self._rank(request)
        if not best:
            return []

        ids = [-chunk_id for _, chunk_id in best]
        chunks = select(VaultChunk, VaultDocument).join(VaultDocument).options(
            selectinload(VaultChunk.evidence),
        ).where(VaultChunk.id.in_(ids))
        by_id = {chunk.id: (chunk, document) for chunk, document in self.session.execute(chunks)}
        rejected = set(self.session.scalars(select(EvidenceRejection.evidence_id).join(EvidenceRecord)
                                            .where(EvidenceRecord.chunk_id.in_(ids))))
        hits = []
        for score, negative_id in best:
            pair = by_id.get(-negative_id)
            if pair is None:
                continue
            chunk, document = pair
            accepted = [item for item in chunk.evidence if item.id not in rejected]
            excerpt = chunk.excerpt
            if len(accepted) != len(chunk.evidence):
                excerpt = "\n".join(dict.fromkeys(item.value if item.evidence_type in {"skill", "technology"}
                                                   else item.excerpt for item in accepted))
            hits.append(SearchHit(
                chunk_id=chunk.id, score=round(score, 4), source=source_for(document, chunk), excerpt=excerpt,
                evidence_ids=[item.id for item in accepted
                              if not filters.evidence_type or item.evidence_type == filters.evidence_type],
            ))
        return hits
