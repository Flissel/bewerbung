"""Der Versanddienst: eigener Container, einziger Ort mit dem Gmail-Versandpasswort.

Er nimmt fertige Mails von der Zentrale (Tick) an und reicht jede hoechstens
einmal an Gmail weiter (`dienst.py`, Speicher der Schluessel in `speicher.py`).
Er kennt weder Profil noch Artefakte noch die Datenbank der Zentrale.
"""
