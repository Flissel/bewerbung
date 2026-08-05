import pytest

from bewerbung.portal.browser import (
    AnmeldungNoetig,
    BrowserError,
    CaptchaGefunden,
    pruefe_hindernisse,
    sende_ab,
)
from bewerbung.portal.lauf import neuer_lauf


def test_captcha_wird_erkannt():
    """Wird nie geloest. Ein CAPTCHA ist die ausdrueckliche Aussage der Seite,
    dass hier ein Mensch handeln soll."""
    with pytest.raises(CaptchaGefunden):
        pruefe_hindernisse('<div class="g-recaptcha" data-sitekey="abc"></div>')


def test_hcaptcha_wird_erkannt():
    with pytest.raises(CaptchaGefunden):
        pruefe_hindernisse('<script src="https://hcaptcha.com/1/api.js"></script>')


def test_anmeldewand_wird_erkannt():
    with pytest.raises(AnmeldungNoetig):
        pruefe_hindernisse('<form><input type="password" name="pass"></form>')


def test_normale_seite_geht_durch():
    pruefe_hindernisse('<form><input type="text" name="first_name"></form>')


def test_absenden_ohne_gueltigen_token_wirft():
    lauf = neuer_lauf("job-1")
    with pytest.raises(BrowserError):
        sende_ab(None, lauf, lauf["lauf_id"], "falscher-token")


def test_absenden_mit_token_eines_anderen_laufs_wirft():
    a, b = neuer_lauf("job-1"), neuer_lauf("job-2")
    with pytest.raises(BrowserError):
        sende_ab(None, a, a["lauf_id"], b["token"])


def test_absenden_eines_schon_abgeschickten_laufs_wirft():
    """Kein zweiter Versuch. Eine doppelt eingereichte Bewerbung ist schlimmer
    als eine ungewisse."""
    lauf = {**neuer_lauf("job-1"), "status": "abgeschickt"}
    with pytest.raises(BrowserError):
        sende_ab(None, lauf, lauf["lauf_id"], lauf["token"])
