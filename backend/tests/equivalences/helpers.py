"""Outils des tests d'équivalence : PDF fabriqués, doublure du LLM, scénario complet.

`ScriptedLlm` remplace le serveur du LLM au niveau HTTP (le client `app/agents/llm.py` réel est
donc exercé). Elle n'existe que dans les tests : `app/` et `scripts/` n'importent jamais ce module.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

import httpx
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from app.core.storage import LocalFileStorage
from app.jobs.worker import PassReport, WorkerConfig, run_once
from app.models import (
    CandidateProfile,
    Curriculum,
    CurriculumSubject,
    EquivalenceRequest,
    Job,
    Programme,
    Speciality,
    StatusHistory,
    Subject,
)
from tests.api.conftest import World, _session
from tests.conftest import make_settings
from tests.rag.doubles import double_components

ALGO = "Structures de données, tri, récursivité et complexité des algorithmes"
ALGO_SKILLS = "Concevoir un algorithme et analyser sa complexité"
NETWORK = "Modèle OSI, adressage IP, routage et protocoles de transport"
NETWORK_SKILLS = "Configurer un réseau local"


def app_of(api: httpx.AsyncClient) -> FastAPI:
    """Application derrière le client de test (`shared_app()` effacerait ses surcharges)."""
    return api._transport.app  # type: ignore[attr-defined]


def make_pdf(*pages: list[str]) -> bytes:
    """PDF minimal valide, une page par liste de lignes (page sans ligne = page sans texte)."""
    objects: list[bytes] = []
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(len(pages)))
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode())
    objects.append(
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
    )
    for i, lines in enumerate(pages):
        content = b"BT /F1 11 Tf 14 TL 50 780 Td "
        for line in lines:
            safe = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            content += b"(" + safe.encode("cp1252") + b") Tj T* "
        content += b"ET"
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents {5 + 2 * i} 0 R "
            "/Resources << /Font << /F1 3 0 R >> >> >>".encode()
        )
        objects.append(
            f"<< /Length {len(content)} >>\nstream\n".encode() + content + b"\nendstream"
        )
    out = b"%PDF-1.4\n"
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += (
        f"trailer << /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return out


TRANSCRIPT = make_pdf(["Faculté de test", "Algorithmique 1 42h 5 crédits 13,50/20", "Réseaux 30h"])


@dataclass
class ScriptedLlm:
    """Serveur Chat Completions de test : matières à « lire » et justification à renvoyer."""

    subjects: list[dict[str, Any]] = field(default_factory=list)
    rationale: str = "Les contenus se recoupent largement."
    #: Réponse brute imposée (contenu invalide) ou exception réseau.
    raw: str | None = None
    error: Exception | None = None
    status: int = 200
    #: Matières renvoyées appel par appel (descriptif sur plusieurs pages), sinon `subjects`.
    by_page: list[list[dict[str, Any]]] = field(default_factory=list)
    requests: list[dict[str, Any]] = field(default_factory=list)
    timeouts: list[float] = field(default_factory=list)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.timeouts.append(request.extensions["timeout"]["read"])
        if self.error is not None:
            raise self.error
        body = json.loads(request.content)
        self.requests.append(body)
        if body["response_format"]["json_schema"]["name"] == "equivalence_extraction":
            content = {"subjects": self.by_page.pop(0) if self.by_page else self.subjects}
        else:
            content = {"rationale": self.rationale}
        text = self.raw if self.raw is not None else json.dumps(content, ensure_ascii=False)
        return httpx.Response(
            self.status,
            json={"choices": [{"message": {"content": text}, "finish_reason": "stop"}]},
        )


def subject(name: str, excerpt: str, **values: Any) -> dict[str, Any]:
    empty = dict.fromkeys(("hours", "credits", "grade", "content", "competencies"))
    return {"name": name, "source_excerpt": excerpt, **empty, **values}


@dataclass
class Scene:
    """Formation avec un cursus publié (2 matières en 1re année, 1 en 2e) et un candidat."""

    world: World
    api: httpx.AsyncClient
    conn: AsyncConnection
    storage: LocalFileStorage
    algo: uuid.UUID
    network: uuid.UUID
    later: uuid.UUID

    @property
    def h(self) -> dict[str, str]:
        return self.world.h_candidate()

    @property
    def lead(self) -> dict[str, str]:
        return self.world.h_lead_a()

    async def worker(
        self, llm: ScriptedLlm | None, *, embedder: bool = True, components: Any = None
    ) -> PassReport:
        """Une passe du worker. `llm=None` : aucun LLM configuré ; `embedder=False` : pas livré."""
        settings = (
            make_settings()
            if llm is None
            else make_settings(llm_base_url="http://llm.test/v1", llm_model="doublure-llm")
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(llm or _no_call)) as http:
            return await run_once(
                session_factory=lambda: _session(self.conn),
                store=None,  # type: ignore[arg-type]  (aucune écriture vectorielle ici)
                storage=self.storage,
                components=(components or double_components()) if embedder else None,
                config=WorkerConfig(worker_id="worker-test"),
                settings=settings,
                http=http,
            )

    async def request(self, **over: Any) -> dict[str, Any]:
        body = {
            "target_programme_id": str(self.world.programme),
            "target_level": 2,
            "origin": {
                "institution_name": "Faculté de test",
                "programme_name": "Licence de test",
                "completed_years": 1,
            },
            **over,
        }
        r = await self.api.post("/equivalence-requests", json=body, headers=self.h)
        assert r.status_code == 201, r.text
        return r.json()

    async def upload(
        self, rid: str, data: bytes = TRANSCRIPT, doc_type: str = "transcript", **kw: Any
    ) -> httpx.Response:
        return await self.api.post(
            f"/equivalence-requests/{rid}/documents",
            files={"file": ("releve.pdf", data, "application/pdf")},
            data={"metadata": json.dumps({"doc_type": doc_type})},
            headers=kw.get("headers", self.h),
        )

    async def put_subjects(self, rid: str, *subjects: dict[str, Any]) -> httpx.Response:
        return await self.api.put(
            f"/equivalence-requests/{rid}/subjects",
            json={"confirmed": True, "subjects": list(subjects)},
            headers=self.h,
        )

    async def move(
        self, rid: str, target: str, headers: dict[str, str], reason: str | None = None
    ) -> httpx.Response:
        return await self.api.post(
            f"/equivalence-requests/{rid}/transitions",
            json={"target_status": target, "reason": reason},
            headers=headers,
        )

    async def get(self, rid: str, suffix: str = "", headers: dict | None = None) -> httpx.Response:
        return await self.api.get(f"/equivalence-requests/{rid}{suffix}", headers=headers or self.h)

    async def submitted(self, *subjects: dict[str, Any]) -> str:
        """Demande envoyée, en attente de la comparaison."""
        rid = (await self.request())["id"]
        assert (await self.upload(rid)).status_code == 201
        assert (await self.put_subjects(rid, *(subjects or (ALGO_LINE,)))).status_code == 200
        r = await self.move(rid, "submitted", self.h)
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "analysis_in_progress"
        return rid

    async def speciality_curriculum(self, *lines: tuple[uuid.UUID, int, str]) -> Curriculum:
        """Cursus publié de la spécialité : (matière, semestre, crédits) ; 0 = non renseigné."""
        return await add_curriculum(
            self.world, [(s, n, c, 30) for s, n, c in lines], speciality_id=self.world.speciality
        )

    async def job(self, dedup_key: str) -> Job:
        async with _session(self.conn) as session:
            job = await session.scalar(select(Job).where(Job.dedup_key == dedup_key))
        assert job is not None
        return job

    async def history(self, entity_id: str) -> list[tuple[str, str, bool]]:
        async with _session(self.conn) as session:
            rows = await session.scalars(
                select(StatusHistory)
                .where(StatusHistory.entity_id == uuid.UUID(entity_id))
                .order_by(StatusHistory.changed_at)
            )
            return [(r.to_status, r.actor_type, r.requires_human) for r in rows]

    async def db_status(self, rid: str) -> str:
        async with _session(self.conn) as session:
            return await session.scalar(
                select(EquivalenceRequest.status).where(EquivalenceRequest.id == uuid.UUID(rid))
            )


def _no_call(request: httpx.Request) -> httpx.Response:
    raise AssertionError("Aucun appel au LLM n'est attendu sans configuration.")


#: Matière complète du candidat, alignée sur la matière officielle « Algorithmique ».
ALGO_LINE: dict[str, Any] = {
    "name": "Algorithmique 1",
    "hours": 42,
    "credits": "5",
    "grade": "13.50",
    "content": ALGO,
    "competencies": ALGO_SKILLS,
}


async def add_curriculum(
    world: World,
    lines: list[tuple[uuid.UUID, int, Any, int]],
    speciality_id: uuid.UUID | None = None,
) -> Curriculum:
    """Cursus publié : (matière, semestre, crédits, heures)."""
    s = world.session
    curriculum = Curriculum(
        programme_id=world.programme,
        speciality_id=speciality_id,
        version_label="v-test",
        academic_year="2026-2027",
        **{**world._published(), "publication_status": "draft"},
    )
    s.add(curriculum)
    await s.flush()
    for subject_id, semester, credits, hours in lines:
        s.add(
            CurriculumSubject(
                curriculum_id=curriculum.id,
                subject_id=subject_id,
                semester=semester,
                coefficient=Decimal(1),
                ects_credits=Decimal(credits),
                hours_lecture=Decimal(hours),
            )
        )
    await s.flush()
    curriculum.publication_status = "published"
    await s.commit()
    return curriculum


async def _use_engineering_programme(world: World) -> None:
    """Remplace la licence du jeu commun : seules les formations d'ingénieur sont comparées."""
    s = world.session
    programme = Programme(
        institution_id=world.iit,
        code=f"ING-{world.tag}",
        name_fr="Ingénieur informatique (test)",
        programme_type="engineering",
        duration_years=3,
        **world._published(),
    )
    s.add(programme)
    await s.flush()
    speciality = Speciality(
        programme_id=programme.id,
        code="GL",
        name_fr="Génie logiciel (test)",
        **world._published(),
    )
    s.add(speciality)
    await s.flush()
    world.programme, world.programme_code = programme.id, programme.code
    world.speciality = speciality.id


async def build_scene(
    world: World, api: httpx.AsyncClient, conn: AsyncConnection, storage: LocalFileStorage
) -> Scene:
    s = world.session
    await _use_engineering_programme(world)
    rows = [
        Subject(
            institution_id=world.iit,
            code=f"{code}{world.tag}",
            name_fr=name,
            description_fr=content,
            learning_outcomes_fr=skills,
        )
        for code, name, content, skills in (
            ("ALG", "Algorithmique", ALGO, ALGO_SKILLS),
            ("NET", "Réseaux informatiques", NETWORK, NETWORK_SKILLS),
            ("IA", "Apprentissage automatique", None, None),
        )
    ]
    s.add_all(rows)
    s.add(CandidateProfile(user_id=world.candidate, candidate_type="transfer"))
    await s.flush()
    plan = zip(rows, (1, 2, 3), (5, 4, 6), (42, 30, 45), strict=True)
    await add_curriculum(world, [(row.id, n, c, h) for row, n, c, h in plan])
    return Scene(world, api, conn, storage, *(row.id for row in rows))
