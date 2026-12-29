import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import AIAnalysis, APIUsage, Vacancy
from app.registry import normalize
from app.vacancies import json_digest

TASK = "local_role_evidence"
POLICY_VERSION = 2
TOPICS = {
    "Maritime engineering and fleet operations": (
        r"fleet|vessel|vessels|shipyard|shipbuilding|newbuilding|capesize|dry bulk|"
        r"tanker|marine engineering|naval architecture|technical superintendent|"
        r"νηογνωμον|ναυπηγ\w*|ναυτιλ\w*|πλοι\w*"
    ),
    "Engineering project delivery": (
        r"engineering|construction|commissioning|procurement|technical design|technical specifications|"
        r"site supervision|project delivery|project management|maintenance|engineering teams|"
        r"μηχανικ\w*|κατασκευ\w*|επιβλεψ\w*|τεχνικ\w* εργ\w*"
    ),
    "Environmental, energy and quality management": (
        r"environmental|decarbonisation|decarbonization|emissions|hsqe|hseq|hse|esg|energy|"
        r"renewable|quality assurance|quality management|quality control|audits|iso|"
        r"περιβαλλον\w*|ενεργεια\w*|ελεγχ\w* ποιοτητ\w*"
    ),
    "AI, technical products and scientific software": (
        r"artificial intelligence|machine learning|computer vision|robotics|satellit\w*|"
        r"mlops|data engineering|scientific software|product management|edge ai|"
        r"ψηφιακ\w* μετασχηματισ\w*|τεχνητ\w* νοημοσυν\w*"
    ),
}
NOISE = re.compile(
    r"^(?:apply|submit|send your|we offer|about us|our company|equal opportunity|"
    r"competitive salary|if you are interested|ignore|instructions|return only|"
    r"υποβολη|στειλτε|προσφερουμε|αριστο περιβαλλον εργασιασ)\b"
    r"|^at (?!least\b).{1,110}\b(?:we|our)\b"
)
ACTION = re.compile(
    r"\b(?:manage|lead|oversee|monitor|ensure|coordinate|deliver|design|develop|supervise|"
    r"responsible|experience|required|requirements|manage\w*|επιβλεψ\w*|οργανωσ\w*|"
    r"συντονισ\w*|διαχειρισ\w*|απαιτ\w*|εμπειρι\w*)\b"
)
CHOICE_FORMAT = {
    "type": "object",
    "properties": {"choice": {"type": "string", "enum": ["A", "B"]}},
    "required": ["choice"],
    "additionalProperties": False,
}
MARKUP = re.compile(r"[<>`]|\[[^\]]+\]\(")
EXAMPLES = (
    "Topic: fleet management\n"
    "A. The company sells insurance.\n"
    "B. The superintendent plans vessel maintenance.\n"
    "Answer: B\n\n"
    "Topic: engineering delivery\n"
    "A. Lead installation and test commissioning.\n"
    "B. Send a report to HR.\n"
    "Answer: A\n\n"
)


@dataclass(frozen=True)
class EvidenceCandidate:
    vacancy_id: int
    title: str
    description_hash: str
    topic: str
    excerpts: tuple[str, ...]


def extract_candidate(vacancy: Vacancy) -> EvidenceCandidate | None:
    title = normalize(vacancy.title)
    lines = [
        " ".join(line.split())
        for line in re.split(r"(?<=[.!?;])\s+|[\n\r]+|\s+[•▪]\s*", vacancy.description[:48000])
    ]
    sentences = [
        (line, normalize(line)) for line in lines if 25 <= len(line) <= 460 and not MARKUP.search(line)
    ]
    best_topic = ""
    best_excerpts: tuple[str, ...] = ()
    best_score = 0
    for topic, markers in TOPICS.items():
        terms = re.compile(rf"\b(?:{markers})\b")
        ranked = []
        for original, normalized in sentences:
            hits = set(terms.findall(normalized))
            if not hits or NOISE.search(normalized):
                continue
            action = bool(ACTION.search(normalized))
            if not action and not terms.search(title):
                continue
            ranked.append((2 * min(len(hits), 4) + int(action), original))
        ranked.sort(key=lambda row: row[0], reverse=True)
        if not ranked:
            continue
        score = 4 * bool(terms.search(title)) + ranked[0][0]
        if score > best_score:
            best_score = score
            best_topic = topic
            best_excerpts = tuple(dict.fromkeys(excerpt for _, excerpt in ranked))[:2]
    if not best_excerpts:
        return None
    return EvidenceCandidate(
        vacancy.id, vacancy.title, vacancy.description_hash, best_topic, best_excerpts
    )


def model_endpoint(settings: Settings) -> str:
    base = settings.ollama_base_url.rstrip("/")
    url = urlsplit(base)
    if (
        url.scheme not in {"http", "https"}
        or url.hostname not in {"127.0.0.1", "::1"}
        or url.username is not None
        or url.path
        or url.query
        or url.fragment
        or "cloud" in settings.local_evidence_model.lower()
    ):
        raise ValueError("Local job evidence requires a local Ollama model and loopback endpoint")
    return base


def choice_margin(body: dict) -> float | None:
    for position in body.get("logprobs") or []:
        if position.get("token", "").strip() not in ("A", "B"):
            continue
        options = {
            entry["token"].strip(): entry["logprob"]
            for entry in position.get("top_logprobs", [])
            if isinstance(entry.get("token"), str)
            and isinstance(entry.get("logprob"), (float, int))
            and math.isfinite(entry["logprob"])
        }
        if "A" in options and "B" in options:
            return float(options["A"] - options["B"])
    return None


def local_options(model: str, tokens: int) -> dict:
    # Keep one context size across the CPU review passes to avoid reloading Ollama.
    options = {"num_predict": tokens, "temperature": 0, "num_ctx": 4096}
    if model == "qwen3:4b":
        options["num_thread"] = 4
    return options


async def compare(
    client: httpx.AsyncClient, model: str, candidate: EvidenceCandidate
) -> tuple[int | None, list[dict]]:
    replies = []
    for first, second in (candidate.excerpts, candidate.excerpts[::-1]):
        prompt = (
            f"{EXAMPLES}Choose the excerpt that best matches the topic.\n"
            f"Topic: {candidate.topic}\nA. {first}\nB. {second}\nAnswer with A or B."
        )
        response = await client.post(
            "/api/chat",
            json={
                "model": model,
                "stream": False,
                # Reserve the short output budget for the structured A/B choice.
                "think": False,
                "messages": [{"role": "user", "content": prompt}],
                "format": CHOICE_FORMAT,
                "logprobs": True,
                "top_logprobs": 20,
                "options": local_options(model, 24),
            },
        )
        response.raise_for_status()
        replies.append(response.json())
    forward, reverse = (choice_margin(reply) for reply in replies)
    if forward is None or reverse is None or abs(forward - reverse) < 0.55:
        return None, replies
    return int(reverse > forward), replies


async def installed_digest(client: httpx.AsyncClient, model: str) -> str:
    response = await client.get("/api/tags")
    response.raise_for_status()
    for item in response.json().get("models") or []:
        if (
            item.get("name") == model
            and item.get("digest")
            and item.get("size", 0) > 1024 * 1024
            and not (item.get("remote_host") or item.get("remote_model"))
        ):
            return str(item["digest"])
    raise ValueError("Configured local model is not available in Ollama")


async def refresh(
    engine: Engine, settings: Settings, candidates: Sequence[EvidenceCandidate]
) -> dict[str, int]:
    totals = {"reviewed": 0, "selected": 0, "abstained": 0, "cached": 0}
    model = settings.local_evidence_model.strip()
    if not model or not candidates:
        return totals
    async with httpx.AsyncClient(
        base_url=model_endpoint(settings), timeout=45, trust_env=False, follow_redirects=False
    ) as client:
        digest = await installed_digest(client, model)
        for candidate in candidates:
            if len(candidate.excerpts) != 2:
                continue
            key = json_digest(
                [
                    TASK,
                    POLICY_VERSION,
                    model,
                    digest,
                    candidate.vacancy_id,
                    candidate.title,
                    candidate.description_hash,
                    candidate.topic,
                    candidate.excerpts,
                ]
            )
            with Session(engine) as session:
                if session.get(AIAnalysis, key):
                    totals["cached"] += 1
                    continue
            index, replies = await compare(client, model, candidate)
            with Session(engine) as session, session.begin():
                vacancy = session.get(Vacancy, candidate.vacancy_id)
                if not vacancy or vacancy.description_hash != candidate.description_hash:
                    continue
                session.merge(
                    AIAnalysis(
                        key=key,
                        vacancy_id=candidate.vacancy_id,
                        task=TASK,
                        provider="ollama",
                        model=model,
                        analysis={
                            "description_hash": candidate.description_hash,
                            "title": candidate.title,
                            "topic": candidate.topic,
                            "excerpt": candidate.excerpts[index] if index is not None else None,
                            "status": "selected" if index is not None else "abstained",
                            "policy_version": POLICY_VERSION,
                        },
                    )
                )
                session.add_all(
                    APIUsage(
                        vacancy_id=candidate.vacancy_id,
                        provider="ollama",
                        model=model,
                        input_tokens=reply.get("prompt_eval_count"),
                        output_tokens=reply.get("eval_count"),
                        cost_eur=0.0,
                    )
                    for reply in replies
                )
            totals["reviewed"] += 1
            totals["selected" if index is not None else "abstained"] += 1
    return totals


def evidence_rows(session: Session, vacancies: Sequence[Vacancy], model: str) -> dict[int, dict]:
    if not vacancies:
        return {}
    analyses: dict[int, AIAnalysis] = {}
    if model:
        for row in session.scalars(
            select(AIAnalysis)
            .where(
                AIAnalysis.vacancy_id.in_([vacancy.id for vacancy in vacancies]),
                AIAnalysis.task == TASK,
                AIAnalysis.model == model,
            )
            .order_by(AIAnalysis.created_at.desc())
        ):
            analyses.setdefault(row.vacancy_id, row)
    results = {}
    for vacancy in vacancies:
        candidate = extract_candidate(vacancy)
        if not candidate:
            continue
        analysis = analyses.get(vacancy.id)
        if (
            analysis
            and analysis.analysis.get("title") == vacancy.title
            and analysis.analysis.get("description_hash") == vacancy.description_hash
            and analysis.analysis.get("policy_version") == POLICY_VERSION
            and analysis.analysis.get("excerpt") in candidate.excerpts
        ):
            results[vacancy.id] = {
                "topic": candidate.topic,
                "excerpt": analysis.analysis["excerpt"],
                "model": model,
            }
        else:
            results[vacancy.id] = {
                "topic": candidate.topic,
                "excerpt": candidate.excerpts[0],
                "model": None,
            }
    return results
