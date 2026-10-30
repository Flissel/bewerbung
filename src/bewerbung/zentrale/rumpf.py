"""Der Rumpf einer Anfrage, gelesen mit einer Grenze (ASGI, nur Starlette).

Zwei Dienste der Zentrale pruefen zuerst den Schluessel und lesen erst dann den Rumpf, damit
niemand ohne Schluessel Speicher belegt: der Agent-Dienst (`agent_dienst`, als Middleware
vor dem ganzen Dienst) und die Eingangs-API (`eingang_api`, in der Route). Beide brauchen
dieselben zwei Bausteine, und beide laufen ohne `mcp`; darum stehen sie hier und importieren
nichts ausser Starlette:

- `rumpf_lesen`: der Rumpf mit laufender Grenze, oder None, wenn er sie ueberschreitet.
- `rumpf_wiederholen`: ein `receive`, das den gelesenen Rumpf der Anwendung noch einmal
  vorlegt.

Der Versanddienst (`bewerbung.versanddienst`) hat eine eigene Lesefunktion und importiert
bewusst nichts aus `bewerbung.zentrale`.
"""

from contextlib import aclosing

from starlette.requests import Request
from starlette.types import Message, Receive, Scope


async def rumpf_lesen(scope: Scope, receive: Receive, *, hoechstens: int) -> bytes | None:
    """Der Rumpf, oder None, wenn er `hoechstens` Byte ueberschreitet (dann wird nicht
    weitergelesen). Eine zu grosse Content-Length genuegt fuer None, ohne zu lesen; sie
    fehlt bei chunked und koennte luegen, darum wird immer mitgezaehlt. Eine unlesbare
    Content-Length zaehlt nicht. `ClientDisconnect` (die Gegenseite ist weg) bleibt beim
    Aufrufer."""
    for name, wert in scope["headers"]:
        if name == b"content-length":
            try:
                if int(wert) > hoechstens:
                    return None
            except ValueError:
                pass
            break
    teile: list[bytes] = []
    gelesen = 0
    async with aclosing(Request(scope, receive).stream()) as strom:
        async for stueck in strom:
            gelesen += len(stueck)
            if gelesen > hoechstens:
                return None
            teile.append(stueck)
    return b"".join(teile)


def rumpf_wiederholen(rumpf: bytes, receive: Receive) -> Receive:
    """Ein `receive`, das den gelesenen Rumpf noch einmal liefert; danach gilt das echte
    (es meldet das Ende der Verbindung)."""
    geliefert = False

    async def wiederholt() -> Message:
        nonlocal geliefert
        if not geliefert:
            geliefert = True
            return {"type": "http.request", "body": rumpf, "more_body": False}
        return await receive()

    return wiederholt
