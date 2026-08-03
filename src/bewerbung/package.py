from __future__ import annotations

import mimetypes
from email.message import EmailMessage
from pathlib import Path


def build_eml(
    to: str,
    subject: str,
    body: str,
    attachments: list[Path],
    eml_path: Path,
    sender: str,
) -> Path:
    """Schreibt eine vollständige Mail als .eml. Ein Doppelklick öffnet sie
    als Entwurf im Mailprogramm; abgeschickt wird von Hand."""
    message = EmailMessage()
    message["To"] = to
    message["From"] = sender
    message["Subject"] = subject
    message.set_content(body)

    for path in attachments:
        path = Path(path)
        if not path.exists():
            raise FileNotFoundError(f"Anhang fehlt: {path}")
        guessed, _ = mimetypes.guess_type(path.name)
        maintype, _, subtype = (guessed or "application/octet-stream").partition("/")
        message.add_attachment(
            path.read_bytes(),
            maintype=maintype,
            subtype=subtype or "octet-stream",
            filename=path.name,
        )

    eml_path = Path(eml_path)
    eml_path.parent.mkdir(parents=True, exist_ok=True)
    eml_path.write_bytes(bytes(message))
    return eml_path
