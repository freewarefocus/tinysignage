"""Tests for launcher.py HTTPS kiosk flag logic."""
from unittest.mock import patch, MagicMock

import launcher
from launcher import _compute_https_kiosk_flags, _BACKGROUND_SUPPRESS_FLAGS


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

FAKE_SPKI = "dGVzdC1zcGtpLWhhc2g="  # base64("test-spki-hash")

HTTPS_URL = "https://cms.local:8080/player"
HTTP_URL = "http://cms.local:8080/player"


def _base_config(cert_file="./certs/cert.pem"):
    return {"server": {"https": {"cert_file": cert_file}}}


# ---------------------------------------------------------------------------
# All HTTPS tiers must always include --ignore-certificate-errors --test-type
# ---------------------------------------------------------------------------

class TestBaseFlags:
    """--ignore-certificate-errors + --test-type must ALWAYS be present
    for any HTTPS URL, regardless of whether SPKI is available."""

    @patch("launcher.Path.exists", return_value=True)
    def test_local_cert_has_base_flags(self, _exists):
        with patch.dict("sys.modules", {"app.tls": MagicMock(compute_spki_sha256=lambda p: FAKE_SPKI)}):
            flags = _compute_https_kiosk_flags(_base_config(), HTTPS_URL)
        assert "--ignore-certificate-errors" in flags
        assert "--test-type" in flags

    @patch("launcher._fetch_remote_spki_hash", return_value=FAKE_SPKI)
    @patch("launcher.Path.exists", return_value=False)
    def test_remote_spki_has_base_flags(self, _exists, _fetch):
        flags = _compute_https_kiosk_flags(_base_config(), HTTPS_URL)
        assert "--ignore-certificate-errors" in flags
        assert "--test-type" in flags

    @patch("launcher._fetch_remote_spki_hash", return_value=None)
    @patch("launcher.Path.exists", return_value=False)
    def test_no_spki_has_base_flags(self, _exists, _fetch):
        flags = _compute_https_kiosk_flags(_base_config(), HTTPS_URL)
        assert "--ignore-certificate-errors" in flags
        assert "--test-type" in flags

    @patch("launcher.Path.exists", return_value=True)
    def test_base_flags_include_background_suppress(self, _exists):
        with patch.dict("sys.modules", {"app.tls": MagicMock(compute_spki_sha256=lambda p: FAKE_SPKI)}):
            flags = _compute_https_kiosk_flags(_base_config(), HTTPS_URL)
        for flag in _BACKGROUND_SUPPRESS_FLAGS:
            assert flag in flags


# ---------------------------------------------------------------------------
# SPKI is added as bonus when available, absent when not
# ---------------------------------------------------------------------------

class TestSpkiBonus:
    @patch("launcher.Path.exists", return_value=True)
    def test_local_cert_includes_spki(self, _exists):
        with patch.dict("sys.modules", {"app.tls": MagicMock(compute_spki_sha256=lambda p: FAKE_SPKI)}):
            flags = _compute_https_kiosk_flags(_base_config(), HTTPS_URL)
        assert f"--ignore-certificate-errors-spki-list={FAKE_SPKI}" in flags

    @patch("launcher._fetch_remote_spki_hash", return_value=FAKE_SPKI)
    @patch("launcher.Path.exists", return_value=False)
    def test_remote_spki_includes_spki(self, _exists, _fetch):
        flags = _compute_https_kiosk_flags(_base_config(), HTTPS_URL)
        assert f"--ignore-certificate-errors-spki-list={FAKE_SPKI}" in flags

    @patch("launcher._fetch_remote_spki_hash", return_value=None)
    @patch("launcher.Path.exists", return_value=False)
    def test_no_spki_omits_spki_flag(self, _exists, _fetch):
        flags = _compute_https_kiosk_flags(_base_config(), HTTPS_URL)
        assert not any(f.startswith("--ignore-certificate-errors-spki-list") for f in flags)


# ---------------------------------------------------------------------------
# Non-HTTPS → empty list
# ---------------------------------------------------------------------------

class TestNonHttps:
    def test_http_url_returns_empty(self):
        assert _compute_https_kiosk_flags(_base_config(), HTTP_URL) == []

    def test_no_scheme_returns_empty(self):
        assert _compute_https_kiosk_flags(_base_config(), "http://localhost") == []


# ---------------------------------------------------------------------------
# Regression: --ignore-certificate-errors must ALWAYS be present for HTTPS
# (SPKI-only approach doesn't work on Pi Chromium)
# ---------------------------------------------------------------------------

class TestRegressionAlwaysIgnoreCertErrors:
    """Regression for the SPKI-only approach that broke player-only Pi
    installs.  --ignore-certificate-errors-spki-list alone does not work
    on Pi Chromium — --ignore-certificate-errors --test-type is required."""

    @patch("launcher.Path.exists", return_value=True)
    def test_local_cert_not_spki_only(self, _exists):
        with patch.dict("sys.modules", {"app.tls": MagicMock(compute_spki_sha256=lambda p: FAKE_SPKI)}):
            flags = _compute_https_kiosk_flags(_base_config(), HTTPS_URL)
        assert "--ignore-certificate-errors" in flags, \
            "SPKI-only doesn't work on Pi Chromium — must also have --ignore-certificate-errors"

    @patch("launcher._fetch_remote_spki_hash", return_value=FAKE_SPKI)
    @patch("launcher.Path.exists", return_value=False)
    def test_remote_spki_not_spki_only(self, _exists, _fetch):
        flags = _compute_https_kiosk_flags(_base_config(), HTTPS_URL)
        assert "--ignore-certificate-errors" in flags, \
            "SPKI-only doesn't work on Pi Chromium — must also have --ignore-certificate-errors"
