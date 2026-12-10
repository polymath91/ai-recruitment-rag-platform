![HirePilot AI project banner](assets/banner.svg)

# HirePilot AI

Job requirements, candidate evidence and resume drafts are often stored in separate places. HirePilot brings them together in a local career workspace with source references and human review.

## Implemented functionality

- The Knowledge Vault parses selected documents, chunks the text and stores local embeddings with source references.
- Job discovery imports supported public feeds and manual descriptions. Matching evaluates profile skills and experience against a role.
- Resume Studio suggests evidence, tracks revisions and exports an approved version as PDF or DOCX.
- Application Center tracks preparation and review. Selected browser adapters retain a review boundary for supported forms.

## Technology stack

Python, FastAPI, Pydantic, SQLAlchemy, SQLite, sentence-transformers, Next.js, React, TypeScript and Playwright.

## Architecture

```mermaid
flowchart LR
    D[Selected documents] --> P[Parse and chunk] --> E[Local embeddings] --> V[(SQLite vault)]
    J[Job description] --> M[Candidate matching]
    J --> Q[Cited retrieval]
    V --> Q --> R[Resume Studio] --> A[Human approval] --> X[PDF or DOCX]
    M --> R
```

## Data and execution flow

FastAPI receives requests from the Next.js workspace. Ingestion stores indexed passages. Retrieval ranks evidence for a target role, while a distinct matching path scores candidate profile data. Resume Studio uses selected evidence and gates exports on approval.

## Engineering decisions

Pydantic and SQLAlchemy separate the typed API and storage boundaries. Cited passages, deterministic match logic and explicit approval keep important decisions reviewable.

## Repository structure

| Path | Responsibility |
| --- | --- |
| [`backend/app/vault/`](backend/app/vault/) | Parsing, embeddings and retrieval |
| [`backend/app/discovery/`](backend/app/discovery/) | Feed discovery |
| [`backend/app/resume/`](backend/app/resume/) | Tailoring, providers and exports |
| [`backend/app/application_center/`](backend/app/application_center/) | Workflow and queue |
| [`frontend/app/`](frontend/app/) | Next.js workspace |
| [`backend/tests/`](backend/tests/) | Selected regression tests |

## Setup and limitations

Model weights, candidate data and runtime configuration are outside the curated snapshot. Full standalone installation was unverified.

## Security and privacy

Treat imports as untrusted and keep user documents and exports private. Review data sharing before configuring external providers.

## Developer

Nihar Thatikonda · Applied AI and Software Developer

[GitHub profile](https://github.com/polymath91) · [Developer portfolio](https://nihar-thatikonda.pages.dev)
