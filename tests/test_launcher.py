"""Tests for launcher.py HTTPS kiosk flag logic."""
from unittest.mock import patch, MagicMock
from pathlib import Path

import pytest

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
# Tier 1: local cert + cryptography available
# ---------------------------------------------------------------------------

class TestTier1:
    @patch("launcher.Path.exists", return_value=True)
    def test_tier1_returns_spki_flag(self, _exists):
        with patch.dict("sys.modules", {"app.tls": MagicMock(compute_spki_sha256=lambda p: FAKE_SPKI)}):
            # Clear any cached import of app.tls
            flags = _compute_https_kiosk_flags(_base_config(), HTTPS_URL)
        assert f"--ignore-certificate-errors-spki-list={FAKE_SPKI}" in flags

    @patch("launcher.Path.exists", return_value=True)
    def test_tier1_no_test_type(self, _exists):
        with patch.dict("sys.modules", {"app.tls": MagicMock(compute_spki_sha256=lambda p: FAKE_SPKI)}):
            flags = _compute_https_kiosk_flags(_base_config(), HTTPS_URL)
        assert "--test-type" not in flags

    @patch("launcher.Path.exists", return_value=True)
    def test_tier1_has_background_suppress_flags(self, _exists):
        with patch.dict("sys.modules", {"app.tls": MagicMock(compute_spki_sha256=lambda p: FAKE_SPKI)}):
            flags = _compute_https_kiosk_flags(_base_config(), HTTPS_URL)
        for flag in _BACKGROUND_SUPPRESS_FLAGS:
            assert flag in flags


# ---------------------------------------------------------------------------
# Tier 2: no local cert, remote SPKI succeeds
# ---------------------------------------------------------------------------

class TestTier2:
    @patch("launcher._fetch_remote_spki_hash", return_value=FAKE_SPKI)
    @patch("launcher.Path.exists", return_value=False)
    def test_tier2_returns_spki_flag(self, _exists, _fetch):
        flags = _compute_https_kiosk_flags(_base_config(), HTTPS_URL)
        assert f"--ignore-certificate-errors-spki-list={FAKE_SPKI}" in flags

    @patch("launcher._fetch_remote_spki_hash", return_value=FAKE_SPKI)
    @patch("launcher.Path.exists", return_value=False)
    def test_tier2_no_test_type(self, _exists, _fetch):
        flags = _compute_https_kiosk_flags(_base_config(), HTTPS_URL)
        assert "--test-type" not in flags

    @patch("launcher._fetch_remote_spki_hash", return_value=FAKE_SPKI)
    @patch("launcher.Path.exists", return_value=False)
    def test_tier2_has_background_suppress_flags(self, _exists, _fetch):
        flags = _compute_https_kiosk_flags(_base_config(), HTTPS_URL)
        for flag in _BACKGROUND_SUPPRESS_FLAGS:
            assert flag in flags


# ---------------------------------------------------------------------------
# Tier 3: both fail → blanket ignore
# ---------------------------------------------------------------------------

class TestTier3:
    @patch("launcher._fetch_remote_spki_hash", return_value=None)
    @patch("launcher.Path.exists", return_value=False)
    def test_tier3_ignore_cert_errors(self, _exists, _fetch):
        flags = _compute_https_kiosk_flags(_base_config(), HTTPS_URL)
        assert "--ignore-certificate-errors" in flags
        assert "--test-type" in flags

    @patch("launcher._fetch_remote_spki_hash", return_value=None)
    @patch("launcher.Path.exists", return_value=False)
    def test_tier3_no_spki_flag(self, _exists, _fetch):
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
# Regression: --test-type must NEVER appear alongside SPKI flags
# ---------------------------------------------------------------------------

class TestRegressionNoTestTypeWithSpki:
    """Regression for c5ad527 / dcf3e89: --test-type breaks SPKI pinning
    on Chromium 128+. Ensure it never appears in Tier 1 or Tier 2."""

    @patch("launcher.Path.exists", return_value=True)
    def test_tier1_regression(self, _exists):
        with patch.dict("sys.modules", {"app.tls": MagicMock(compute_spki_sha256=lambda p: FAKE_SPKI)}):
            flags = _compute_https_kiosk_flags(_base_config(), HTTPS_URL)
        spki_present = any(f.startswith("--ignore-certificate-errors-spki-list") for f in flags)
        assert spki_present, "SPKI flag should be present in Tier 1"
        assert "--test-type" not in flags, "--test-type breaks SPKI on Chromium 128+"

    @patch("launcher._fetch_remote_spki_hash", return_value=FAKE_SPKI)
    @patch("launcher.Path.exists", return_value=False)
    def test_tier2_regression(self, _exists, _fetch):
        flags = _compute_https_kiosk_flags(_base_config(), HTTPS_URL)
        spki_present = any(f.startswith("--ignore-certificate-errors-spki-list") for f in flags)
        assert spki_present, "SPKI flag should be present in Tier 2"
        assert "--test-type" not in flags, "--test-type breaks SPKI on Chromium 128+"
