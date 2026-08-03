from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass
from datetime import date, datetime


def job_id(company: str, title: str, url: str) -> str:
    """Stabile Kennung einer Stelle. Firma und Titel werden normalisiert,
    die URL bleibt exakt — zwei Anzeigen derselben Rolle unter verschiedenen
    URLs sind bewusst zwei Datensätze."""
    raw = f"{company.strip().casefold()}|{title.strip().casefold()}|{url.strip()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True)
class Job:
    source: str
    company: str
    title: str
    location: str
    remote: bool
    url: str
    description: str
    posted_at: date | None = None
    fetched_at: datetime | None = None

    @property
    def id(self) -> str:
        return job_id(self.company, self.title, self.url)

    def to_dict(self) -> dict:
        data = asdict(self)
        data["id"] = self.id
        data["posted_at"] = self.posted_at.isoformat() if self.posted_at else None
        data["fetched_at"] = self.fetched_at.isoformat() if self.fetched_at else None
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "Job":
        posted = data.get("posted_at")
        fetched = data.get("fetched_at")
        return cls(
            source=data["source"],
            company=data["company"],
            title=data["title"],
            location=data["location"],
            remote=data["remote"],
            url=data["url"],
            description=data["description"],
            posted_at=date.fromisoformat(posted) if posted else None,
            fetched_at=datetime.fromisoformat(fetched) if fetched else None,
        )
