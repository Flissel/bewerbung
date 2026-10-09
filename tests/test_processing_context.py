from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

import pytest
import yaml

from bewerbung.processing import context as context_module
from bewerbung.processing.context import (
    ContextUnavailable,
    SecondBrainNote,
    build_verified_context,
)
from bewerbung.profil import ProfileError


def _write_profile(tmp_path: Path, **changes: object) -> Path:
    profile: dict[str, object] = {
        "kontakt": {
            "name": "Test Person",
            "email": "test@example.invalid",
            "telefon": "0000",
            "adresse": "Musterweg 1",
            "geburtsdatum": "1990-01-01",
        },
        "ausbildung": [{"titel": "Testabschluss"}],
        "stationen": [
            {"rolle": "Testrolle", "firma": "Testfirma", "von": "2020"}
        ],
        "projekte": [
            {
                "name": "Aurora",
                "beschreibung": "Offline-Automatisierung",
                "technologien": ["Python"],
            }
        ],
        "skills": ["Python", "Docker"],
        "sprachen": [{"sprache": "Deutsch"}],
        "zeugnisse": [{"titel": "Testzeugnis"}],
        "stimme": {"stil": "konkret"},
    }
    profile.update(changes)
    path = tmp_path / "master.yaml"
    path.write_text(
        yaml.safe_dump(profile, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    return path


@dataclass
class Reader:
    notes: tuple[SecondBrainNote, ...] = ()

    def search_evergreen(self, query: str) -> tuple[SecondBrainNote, ...]:
        return self.notes


def test_context_uses_only_explicit_profile_facts_and_exact_evergreen_notes(
    tmp_path: Path,
) -> None:
    path = _write_profile(tmp_path)
    notes = (
        SecondBrainNote(
            "Automation", "evergreen", "Bestätigter Workflow.", "sha256:aaa"
        ),
        SecondBrainNote(
            "Entwurf", "draft", "Unbestätigte Zahl 9000.", "sha256:bbb"
        ),
        SecondBrainNote(
            "Falscher Status", "Evergreen", "Nicht bestätigt.", "sha256:ccc"
        ),
    )

    facts = build_verified_context(path, "Automation", Reader(notes))
    claims = {fact.claim for fact in facts}
    project_facts = tuple(
        fact
        for fact in facts
        if fact.source_ref.startswith("profile:master.yaml#projekte/")
    )

    assert "Skill: Python" in claims
    assert "Skill: Docker" in claims
    assert [(fact.claim, fact.source_ref) for fact in project_facts] == [
        (
            "Projekt: Aurora | Beschreibung: Offline-Automatisierung | "
            "Technologien: Python",
            "profile:master.yaml#projekte/0",
        )
    ]
    assert "Second Brain Fakt: Bestätigter Workflow." in claims
    assert "Automation" not in " ".join(
        fact.claim for fact in facts if fact.source_ref.startswith("second-brain:")
    )
    assert all(fact.confirmed for fact in facts)
    assert "9000" not in " ".join(claims)
    assert "Nicht bestätigt" not in " ".join(claims)


def test_profile_facts_have_file_hash_and_exclude_contact_fields(tmp_path: Path) -> None:
    path = _write_profile(tmp_path)
    expected_version = f"sha256:{sha256(path.read_bytes()).hexdigest()}"

    facts = build_verified_context(path, "nichts", Reader())
    profile_facts = tuple(
        fact for fact in facts if fact.source_ref.startswith("profile:")
    )
    rendered = " ".join(fact.claim for fact in profile_facts)

    assert profile_facts
    assert {fact.source_version for fact in profile_facts} == {expected_version}
    assert "Test Person" not in rendered
    assert "test@example.invalid" not in rendered
    assert "0000" not in rendered
    assert "Musterweg" not in rendered
    assert "1990-01-01" not in rendered


def test_profile_snapshot_is_read_once_for_both_facts_and_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write_profile(tmp_path)
    snapshot = path.read_bytes()
    expected_version = f"sha256:{sha256(snapshot).hexdigest()}"
    original_open = Path.open
    reads = 0

    def guarded_open(
        self: Path,
        mode: str = "r",
        buffering: int = -1,
        encoding: str | None = None,
        errors: str | None = None,
        newline: str | None = None,
    ):
        nonlocal reads
        if self == path:
            reads += 1
            if reads > 1:
                raise AssertionError("Master Profile was read more than once")
        return original_open(self, mode, buffering, encoding, errors, newline)

    monkeypatch.setattr(Path, "open", guarded_open)

    facts = build_verified_context(path, "Profil", Reader())
    profile_facts = tuple(
        fact for fact in facts if fact.source_ref.startswith("profile:")
    )

    assert reads == 1
    assert "Skill: Python" in {fact.claim for fact in profile_facts}
    assert {fact.source_version for fact in profile_facts} == {expected_version}


def test_identical_profile_values_keep_stable_distinct_source_coordinates(
    tmp_path: Path,
) -> None:
    repeated_project = {
        "name": "Aurora",
        "beschreibung": "Offline-Automatisierung",
        "technologien": ["Python"],
    }
    path = _write_profile(
        tmp_path,
        skills=["Python", "Python"],
        projekte=[repeated_project, dict(repeated_project)],
    )

    facts = build_verified_context(path, "Profil", Reader())
    skill_facts = tuple(fact for fact in facts if fact.claim == "Skill: Python")
    project_claim = (
        "Projekt: Aurora | Beschreibung: Offline-Automatisierung | "
        "Technologien: Python"
    )
    project_facts = tuple(fact for fact in facts if fact.claim == project_claim)
    all_project_facts = tuple(
        fact
        for fact in facts
        if fact.source_ref.startswith("profile:master.yaml#projekte/")
    )

    assert len(skill_facts) == 2
    assert {fact.source_ref for fact in skill_facts} == {
        "profile:master.yaml#skills/0",
        "profile:master.yaml#skills/1",
    }
    assert len({fact.claim_id for fact in skill_facts}) == 2
    assert all_project_facts == project_facts
    assert len(project_facts) == 2
    assert {fact.source_ref for fact in project_facts} == {
        "profile:master.yaml#projekte/0",
        "profile:master.yaml#projekte/1",
    }
    assert len({fact.claim_id for fact in project_facts}) == 2


def test_context_consumes_the_canonical_profile_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write_profile(tmp_path)
    snapshot = path.read_bytes()
    data = yaml.safe_load(snapshot.decode("utf-8"))
    path.unlink()

    def load_snapshot(received_path: Path) -> tuple[dict[str, object], bytes]:
        assert received_path == path
        return data, snapshot

    monkeypatch.setattr(
        context_module.profil, "load_snapshot", load_snapshot, raising=False
    )

    facts = build_verified_context(path, "Profil", Reader())
    profile_facts = tuple(
        fact for fact in facts if fact.source_ref.startswith("profile:")
    )

    assert profile_facts
    assert {fact.source_version for fact in profile_facts} == {
        f"sha256:{sha256(snapshot).hexdigest()}"
    }


def test_search_query_is_used_to_obtain_evergreen_context(tmp_path: Path) -> None:
    class QueryReader:
        def search_evergreen(self, query: str) -> tuple[SecondBrainNote, ...]:
            if query != "Python Automation":
                return ()
            return (
                SecondBrainNote(
                    "Query match", "evergreen", "Passender Beleg.", "sha256:abc"
                ),
            )

    claims = {
        fact.claim
        for fact in build_verified_context(
            _write_profile(tmp_path), "Python Automation", QueryReader()
        )
    }

    assert "Second Brain Fakt: Passender Beleg." in claims


def test_note_content_is_bounded_to_4000_characters(tmp_path: Path) -> None:
    note = SecondBrainNote(
        "Lang", "evergreen", "A" * 4_000 + "DO_NOT_COPY", "sha256:def"
    )

    facts = build_verified_context(_write_profile(tmp_path), "Lang", Reader((note,)))
    note_claims = [
        fact.claim for fact in facts if fact.source_ref.startswith("second-brain:")
    ]

    assert "DO_NOT_COPY" not in "".join(note_claims)
    assert sum(claim.count("A") for claim in note_claims) == 4_000
    assert all(len(claim) <= 1_000 for claim in note_claims)


@pytest.mark.parametrize(
    "sensitive",
    [
        "kontakt@example.invalid",
        "API_KEY=super-secret-value",
        "-----BEGIN PRIVATE KEY-----",
        "+49 170 1234567",
    ],
)
def test_sensitive_evergreen_content_blocks_without_echoing_it(
    tmp_path: Path, sensitive: str
) -> None:
    note = SecondBrainNote(
        "Sicherheitsnotiz", "evergreen", sensitive, "sha256:abc"
    )

    with pytest.raises(ContextUnavailable) as exc_info:
        build_verified_context(_write_profile(tmp_path), "Sicherheit", Reader((note,)))

    assert sensitive not in str(exc_info.value)
    assert sensitive not in repr(exc_info.value.__cause__)


def test_evergreen_note_count_and_total_size_are_bounded(tmp_path: Path) -> None:
    too_many = tuple(
        SecondBrainNote(f"Notiz {index}", "evergreen", "Beleg.", "sha256:abc")
        for index in range(9)
    )
    oversized = tuple(
        SecondBrainNote(f"Lang {index}", "evergreen", "A" * 3_000, "sha256:abc")
        for index in range(3)
    )

    for notes in (too_many, oversized):
        with pytest.raises(ContextUnavailable, match="Second Brain"):
            build_verified_context(_write_profile(tmp_path), "Beleg", Reader(notes))


def test_evergreen_title_is_replaced_by_an_opaque_source_reference(tmp_path: Path) -> None:
    title = "Vertraulicher interner Titel"
    note = SecondBrainNote(title, "evergreen", "Belegbarer Fakt.", "sha256:abc")

    facts = build_verified_context(_write_profile(tmp_path), "Beleg", Reader((note,)))
    note_facts = tuple(
        fact for fact in facts if fact.source_ref.startswith("second-brain:")
    )

    assert note_facts
    assert all(title not in fact.claim and title not in fact.source_ref for fact in note_facts)


def test_duplicates_collapse_without_losing_distinct_source_references(
    tmp_path: Path,
) -> None:
    duplicate = SecondBrainNote(
        "Quelle A", "evergreen", "Gemeinsamer Beleg.", "sha256:aaa"
    )
    notes = (
        duplicate,
        duplicate,
        SecondBrainNote(
            "Quelle B", "evergreen", "Gemeinsamer Beleg.", "sha256:bbb"
        ),
    )

    facts = build_verified_context(_write_profile(tmp_path), "Beleg", Reader(notes))
    note_facts = tuple(
        fact for fact in facts if fact.source_ref.startswith("second-brain:")
    )

    assert len(note_facts) == 2
    assert len({fact.source_ref for fact in note_facts}) == 2
    assert tuple(fact.claim_id for fact in facts) == tuple(
        sorted(fact.claim_id for fact in facts)
    )


@pytest.mark.parametrize(
    ("source_version", "match"),
    [("", "Second Brain"), ("v1:abc", "Second Brain"), ("sha256:XYZ", "Second Brain")],
)
def test_malformed_note_source_version_blocks_with_chained_error(
    tmp_path: Path, source_version: str, match: str
) -> None:
    note = SecondBrainNote("Quelle", "evergreen", "Beleg.", source_version)

    with pytest.raises(ContextUnavailable, match=match) as exc_info:
        build_verified_context(_write_profile(tmp_path), "Beleg", Reader((note,)))

    assert exc_info.value.__cause__ is not None


def test_reader_failure_blocks_without_profile_or_model_fallback(tmp_path: Path) -> None:
    class Broken:
        def search_evergreen(self, query: str) -> tuple[SecondBrainNote, ...]:
            raise OSError("offline")

    with pytest.raises(ContextUnavailable, match="Second Brain") as exc_info:
        build_verified_context(tmp_path / "missing.yaml", "AI", Broken())

    assert isinstance(exc_info.value.__cause__, OSError)


@pytest.mark.parametrize("profile_text", ["kontakt: {}\n", "not: [valid"])
def test_missing_or_invalid_profile_blocks_with_chained_error(
    tmp_path: Path, profile_text: str
) -> None:
    path = tmp_path / "master.yaml"
    path.write_text(profile_text, encoding="utf-8")

    with pytest.raises(ContextUnavailable, match="Master-Profil") as exc_info:
        build_verified_context(path, "AI", Reader())

    assert exc_info.value.__cause__ is not None


def test_missing_profile_blocks_with_chained_error(tmp_path: Path) -> None:
    with pytest.raises(ContextUnavailable, match="Master-Profil") as exc_info:
        build_verified_context(tmp_path / "missing.yaml", "AI", Reader())

    assert isinstance(exc_info.value.__cause__, ProfileError)
    assert isinstance(exc_info.value.__cause__.__cause__, FileNotFoundError)


def test_empty_verified_context_blocks_with_chained_error(tmp_path: Path) -> None:
    path = _write_profile(tmp_path, skills=[""], projekte=[{"name": "   "}])

    with pytest.raises(ContextUnavailable, match="leer") as exc_info:
        build_verified_context(path, "AI", Reader())

    assert isinstance(exc_info.value.__cause__, ValueError)
