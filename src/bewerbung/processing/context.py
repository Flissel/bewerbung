"""Fail-closed, read-only sources for verified candidate facts."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Protocol

import yaml

from bewerbung import profil
from bewerbung.processing.contracts import FactV1


_NOTE_CONTENT_LIMIT = 4_000
_FACT_CLAIM_LIMIT = 1_000


@dataclass(frozen=True)
class SecondBrainNote:
    """A versioned note returned by the read-only Second Brain boundary."""

    title: str
    status: str
    content: str
    source_version: str


class SecondBrainReader(Protocol):
    """The protocol a later MCP adapter must implement without writing."""

    def search_evergreen(self, query: str) -> tuple[SecondBrainNote, ...]: ...


class ContextUnavailable(RuntimeError):
    """Verified context could not be built; callers must block the run."""


def _hash_text(value: str) -> str:
    return sha256(value.encode("utf-8")).hexdigest()


def _profile_fact(
    *, kind: str, claim: str, coordinate: str, source_version: str
) -> FactV1:
    fingerprint = _hash_text(f"{coordinate}\0{claim}")[:20]
    return FactV1(
        claim_id=f"profile-{kind}-{fingerprint}",
        claim=claim,
        source_ref=f"profile:master.yaml#{coordinate}",
        source_version=source_version,
        confirmed=True,
    )


def _profile_facts(data: dict[str, object], source_version: str) -> list[FactV1]:
    facts: list[FactV1] = []

    skills = data.get("skills")
    if not isinstance(skills, list):
        raise TypeError("skills must be a list")
    for skill_index, raw_skill in enumerate(skills):
        if not isinstance(raw_skill, str):
            raise TypeError("each skill must be text")
        skill = raw_skill.strip()
        if skill:
            facts.append(
                _profile_fact(
                    kind="skill",
                    claim=f"Skill: {skill}",
                    coordinate=f"skills/{skill_index}",
                    source_version=source_version,
                )
            )

    projects = data.get("projekte")
    if not isinstance(projects, list):
        raise TypeError("projekte must be a list")
    for project_index, raw_project in enumerate(projects):
        if not isinstance(raw_project, dict):
            raise TypeError("each project must be a mapping")
        raw_name = raw_project.get("name")
        if not isinstance(raw_name, str):
            raise TypeError("each project name must be text")
        name = raw_name.strip()
        if not name:
            continue

        facts.append(
            _profile_fact(
                kind="project-name",
                claim=f"Projektname: {name}",
                coordinate=f"projekte/{project_index}/name",
                source_version=source_version,
            )
        )
        description = raw_project.get("beschreibung")
        if description is not None:
            if not isinstance(description, str):
                raise TypeError("project description must be text")
            if description.strip():
                facts.append(
                    _profile_fact(
                        kind="project-description",
                        claim=f"Projektbeschreibung: {description.strip()}",
                        coordinate=f"projekte/{project_index}/beschreibung",
                        source_version=source_version,
                    )
                )

        technologies = raw_project.get("technologien")
        if technologies is not None:
            if not isinstance(technologies, list) or not all(
                isinstance(item, str) for item in technologies
            ):
                raise TypeError("project technologies must be a list of text")
            named_technologies = [item.strip() for item in technologies if item.strip()]
            if named_technologies:
                facts.append(
                    _profile_fact(
                        kind="project-technologies",
                        claim=f"Projekttechnologien: {', '.join(named_technologies)}",
                        coordinate=f"projekte/{project_index}/technologien",
                        source_version=source_version,
                    )
                )
    return facts


def _load_profile_snapshot(profile_path: Path) -> tuple[dict[str, object], str]:
    snapshot = profile_path.read_bytes()
    source_version = f"sha256:{sha256(snapshot).hexdigest()}"
    data = yaml.safe_load(snapshot.decode("utf-8")) or {}
    profil.validate(data)
    if not isinstance(data, dict):
        raise TypeError("validated profile must be a mapping")
    return data, source_version


def _note_facts(note: SecondBrainNote) -> list[FactV1]:
    if not isinstance(note, SecondBrainNote):
        raise TypeError("reader returned an invalid note")
    if not isinstance(note.title, str) or not note.title.strip():
        raise ValueError("evergreen note title is empty")
    title = note.title.strip()
    if len(title) > 300:
        raise ValueError("evergreen note title is too long")
    if not isinstance(note.content, str):
        raise TypeError("evergreen note content must be text")

    content = note.content[:_NOTE_CONTENT_LIMIT].strip()
    if not content:
        return []

    prefix = f'Second Brain "{title}": '
    chunk_size = _FACT_CLAIM_LIMIT - len(prefix)
    if chunk_size < 1:
        raise ValueError("evergreen note title leaves no room for content")
    chunks = [
        content[start : start + chunk_size]
        for start in range(0, len(content), chunk_size)
    ]
    source_ref = f"second-brain:{title}"
    note_fingerprint = _hash_text(
        f"{source_ref}\0{note.source_version}\0{content}"
    )[:20]
    return [
        FactV1(
            claim_id=f"second-brain-{note_fingerprint}-{index:02d}",
            claim=f"{prefix}{chunk}",
            source_ref=f"{source_ref}#chunk/{index}",
            source_version=note.source_version,
            confirmed=True,
        )
        for index, chunk in enumerate(chunks, start=1)
    ]


def _deduplicate(facts: list[FactV1]) -> tuple[FactV1, ...]:
    unique: dict[tuple[str, str, str], FactV1] = {}
    for fact in facts:
        key = (fact.claim, fact.source_ref, fact.source_version)
        unique.setdefault(key, fact)
    return tuple(sorted(unique.values(), key=lambda fact: fact.claim_id))


def build_verified_context(
    profile_path: Path, query: str, reader: SecondBrainReader
) -> tuple[FactV1, ...]:
    """Build facts only from the validated profile and exact evergreen notes.

    The reader is intentionally injected: this module defines the protocol but
    performs no live MCP transport or other I/O beyond reading the profile.
    """

    try:
        notes = reader.search_evergreen(query)
        if not isinstance(notes, tuple):
            raise TypeError("search_evergreen must return a tuple")
    except Exception as exc:
        raise ContextUnavailable("Second Brain ist nicht verfügbar.") from exc

    try:
        profile_data, source_version = _load_profile_snapshot(profile_path)
        profile_facts = _profile_facts(profile_data, source_version)
    except Exception as exc:
        raise ContextUnavailable("Master-Profil ist nicht verfügbar.") from exc

    try:
        note_facts = [
            fact
            for note in notes
            if note.status == "evergreen"
            for fact in _note_facts(note)
        ]
    except Exception as exc:
        raise ContextUnavailable("Second Brain lieferte keinen gültigen Kontext.") from exc

    facts = _deduplicate([*profile_facts, *note_facts])
    if not facts:
        error = ValueError("verified context is empty")
        raise ContextUnavailable("Der geprüfte Kontext ist leer.") from error
    return facts
