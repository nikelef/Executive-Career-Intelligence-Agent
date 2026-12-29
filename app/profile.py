import io
import zipfile
from pathlib import PureWindowsPath
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import delete, update
from sqlalchemy.orm import Session

from app.config import CONFIG, load_yaml
from app.db import utcnow
from app.models import (
    AIAnalysis,
    Application,
    BriefCheckpoint,
    Candidate,
    CandidateDocument,
    CompanyWatch,
    ExecutiveReport,
    Match,
    Qualification,
    RoleFeedback,
    Vacancy,
)
from app.vacancies import json_digest

MAX_DOCUMENT = 10 * 1024 * 1024


class Profile(BaseModel):
    version: str = "1"
    headline: str = Field(max_length=400)
    location: str = Field(max_length=200)
    target_base_eur: float = Field(160000, gt=0, allow_inf_nan=False)
    experience: list[dict[str, Any]] = []
    education: list[str] = []
    independent_projects: list[dict[str, Any]] = []
    confirmed_qualifications: list[str] = []
    preferences: dict[str, Any] = {}
    references: dict[str, str] = {}
    years_experience_minimum: int | None = None
    current_gross_eur_approx: float | None = None
    verification: str | None = None
    fx_rates: dict[str, Any] = {}


def get_profile(session: Session) -> dict:
    candidate = session.get(Candidate, 1)
    if candidate:
        return candidate.profile
    return {"experience": [], "independent_projects": [], "confirmed_qualifications": []}


def save_profile(session: Session, profile: Profile) -> Candidate:
    fields = profile.model_dump(mode="json")
    candidate = session.get(Candidate, 1)
    if not candidate:
        candidate = Candidate(id=1)
        session.add(candidate)
    candidate.profile = fields
    candidate.version = json_digest(fields)
    candidate.updated_at = utcnow()
    session.flush()
    session.execute(delete(Qualification).where(Qualification.candidate_id == 1))
    session.add_all(
        Qualification(
            candidate_id=1, name=name[:300], evidence="Explicitly confirmed by candidate", verified=True
        )
        for name in profile.confirmed_qualifications
    )
    return candidate


def import_profile(session: Session) -> bool:
    path = CONFIG / "candidate_profile.yaml"
    if not path.is_file() or session.get(Candidate, 1) is not None:
        return False
    save_profile(session, Profile.model_validate(load_yaml(path)))
    return True


def store_document(session: Session, filename: str, content: bytes, kind: str) -> CandidateDocument:
    if kind not in {"cv", "portfolio"} or not content or len(content) > MAX_DOCUMENT:
        raise ValueError("Document type or size is invalid")
    path = PureWindowsPath(filename)
    if (
        path.name != filename
        or ":" in filename
        or len(filename) > 255
        or any(ord(char) < 32 or ord(char) == 127 for char in filename)
    ):
        raise ValueError("Invalid filename")
    extension = path.suffix.lower()
    if extension == ".pdf":
        if not content.startswith(b"%PDF-"):
            raise ValueError("Invalid PDF signature")
    elif extension == ".docx":
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                files = archive.infolist()
                names = {item.filename for item in files}
                if (
                    sum(item.file_size for item in files) > 50 * 1024 * 1024
                    or len(files) > 2000
                    or not {"[Content_Types].xml", "word/document.xml"} <= names
                ):
                    raise ValueError("Invalid or oversized DOCX")
        except zipfile.BadZipFile as exc:
            raise ValueError("Invalid DOCX archive") from exc
    elif extension == ".txt":
        if b"\x00" in content:
            raise ValueError("TXT input must contain UTF-8 text")
        content.decode("utf-8-sig")
    else:
        raise ValueError("Supported document formats are PDF, DOCX and TXT")
    if session.get(Candidate, 1) is None:
        raise ValueError("Create a profile before uploading a document")
    document = CandidateDocument(candidate_id=1, filename=filename, kind=kind, content=content)
    session.add(document)
    session.flush()
    return document


def delete_candidate(session: Session) -> None:
    session.execute(delete(Candidate).where(Candidate.id == 1))
    for model in (
        AIAnalysis,
        Match,
        Application,
        ExecutiveReport,
        CompanyWatch,
        BriefCheckpoint,
        RoleFeedback,
    ):
        session.execute(delete(model))
    session.execute(
        update(Vacancy).values(
            match_score=None, qualification_gaps=[], application_status=None, previously_reported=False
        )
    )
