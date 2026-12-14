"""Cross-platform kiosk browser launcher for TinySignage."""
import argparse
import base64
import hashlib
import os
import subprocess
import platform
import shutil
import ssl
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path
import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
BROWSER_PROFILE_DIR = SCRIPT_DIR / "data" / "browser-profile"
# Real, writable tmpfs path for browser disk cache on Pi.
# /tmp is tmpfs on Pi OS, so this still avoids SD-card wear, but unlike
# /dev/null it is an actual directory the browser can mkdir into.
PI_DISK_CACHE_DIR = "/tmp/tinysignage-cache"


def _get_total_ram_mb() -> int | None:
    """Read total system RAM in MB. Linux only."""
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def find_browser() -> str | None:
    """Find an installed Chromium-based browser."""
    candidates = {
        # On Trixie only /usr/bin/chromium exists; put the canonical
        # Debian name first so shutil.which hits on the first try.
        "linux": ["chromium", "chromium-browser", "google-chrome", "google-chrome-stable"],
        "darwin": [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
        ],
        "win32": [
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        ],
    }

    system = platform.system().lower()
    if system == "windows":
        system = "win32"

    for candidate in candidates.get(system, []):
        if Path(candidate).exists() or shutil.which(candidate):
            return candidate
    return None



def get_kiosk_flags(is_pi: bool = False) -> list[str]:
    """Get Chromium flags for kiosk mode."""
    flags = [
        "--kiosk",
        "--noerrdialogs",
        "--disable-infobars",
        "--no-first-run",
        "--disable-translate",
        "--disable-features=TranslateUI",
        "--autoplay-policy=no-user-gesture-required",
        "--enable-precise-memory-info",
    ]

    if is_pi:
        # Pick the ozone backend from the actual session type.
        # Hard-coding wayland breaks Pi OS Desktop X11 sessions; missing it
        # entirely makes Chromium guess (often wrong on labwc/wayfire).
        # On Lite (xinit), XDG_SESSION_TYPE isn't set but DISPLAY is.
        session = os.environ.get("XDG_SESSION_TYPE", "").lower()
        if session == "wayland":
            flags.append("--ozone-platform=wayland")
        elif session == "x11" or os.environ.get("DISPLAY"):
            flags.append("--ozone-platform=x11")
        # else: leave it to Chromium's auto-detection

        ram_mb = _get_total_ram_mb()

        # js-flags: always clear the inherited Pi OS --js-flags that spam
        # stderr.  On low-RAM models, also cap V8's old-generation heap.
        if ram_mb is not None and ram_mb < 3072:      # 2 GB
            flags.append("--js-flags=--max-old-space-size=128")
        elif ram_mb is not None and ram_mb < 6144:    # 4 GB
            flags.append("--js-flags=--max-old-space-size=256")
        else:                                         # 8 GB+
            flags.append("--js-flags=")

        flags.extend([
            "--disable-background-timer-throttling",
            # Keep the audio service in-process so it inherits the
            # PipeWire/PulseAudio connection from the browser process.
            # Out-of-process audio often fails on headless Pi sessions.
            "--disable-features=AudioServiceOutOfProcess",
            # Real tmpfs path — /dev/null is a char device and Chromium's
            # mkdir of /dev/null/Default/Code Cache/* fails noisily and on
            # cold boots can delay/suppress the kiosk window.
            f"--disk-cache-dir={PI_DISK_CACHE_DIR}",
            "--disk-cache-size=1",
            # Skip libsecret/gnome-keyring. On a fresh Pi OS Desktop
            # session there's no unlocked keyring agent, so Chromium
            # blocks at startup with a "Unlock keyring" dialog and the
            # kiosk never appears. We don't store passwords in the
            # signage profile, so a plaintext local store is fine.
            "--password-store=basic",
            # Memory leak prevention flags (from Xibo/PiSignage research):
            # Discard cached resources more aggressively under memory pressure.
            "--aggressive-cache-discard",
            # Prevent background DNS prefetch, Safe Browsing, etc. from
            # allocating memory behind the scenes.
            "--disable-background-networking",
            # One renderer process per site instead of per-tab — caps the
            # number of renderer processes on a single-origin signage player.
            "--process-per-site",
            # Hard cap on renderer processes.  The signage player uses a
            # single tab, so one renderer is sufficient.
            "--renderer-process-limit=1",
        ])

        # Extra memory savings for ≤2 GB Pi models
        if ram_mb is not None and ram_mb < 3072:
            flags.extend([
                # BackForwardCache keeps old pages in memory — useless in
                # a single-page kiosk.  MediaRouter does Chromecast
                # discovery.  IdleDetection polls for user activity.
                "--disable-features=BackForwardCache,MediaRouter,IdleDetection",
                # Merge the GPU process into the browser process — saves
                # one process worth of base overhead (~80-120 MB).
                "--in-process-gpu",
            ])
            print(f"Low-RAM mode: {ram_mb} MB detected, applying memory constraints")

    return flags


def _ensure_pi_cache_dir() -> None:
    """Make sure the Chromium disk cache dir exists and is writable.

    /tmp is tmpfs on Pi OS so this directory disappears on every reboot;
    create it on each launch rather than relying on install.py.
    """
    try:
        os.makedirs(PI_DISK_CACHE_DIR, exist_ok=True)
    except OSError as e:
        print(f"WARN: could not create {PI_DISK_CACHE_DIR}: {e}")


def _insecure_ssl_context() -> ssl.SSLContext:
    """Build an SSLContext that accepts self-signed certs.

    Only used for local health checks — never for auth-bearing calls.
    """
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _wait_for_url(url: str, timeout: int = 60) -> None:
    """Block until `url` responds, or `timeout` seconds elapse.

    On cold boot signage-app.service may not be listening on :8080 yet
    when the desktop autostart fires. Without this poll Chromium hits
    its connection-error page and (depending on cache state) may fail
    to recover before the wrapper's restart loop tears it down.

    Tolerates self-signed certs on https:// URLs.
    """
    is_https = url.lower().startswith("https://")
    ctx = _insecure_ssl_context() if is_https else None
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if ctx is not None:
                with urllib.request.urlopen(url, timeout=1, context=ctx):
                    return
            else:
                with urllib.request.urlopen(url, timeout=1):
                    return
        except Exception:
            time.sleep(1)
    print(f"WARN: {url} did not become ready within {timeout}s; launching anyway")


def _fetch_remote_spki_hash(server_url: str) -> str | None:
    """Fetch a remote server's TLS cert and compute its SPKI hash.

    Player-only Pis lack the ``cryptography`` library, so we use the
    ``openssl`` CLI (standard on Pi OS) to extract the public key and
    compute base64(SHA-256(SubjectPublicKeyInfo)) — the format Chromium
    expects for ``--ignore-certificate-errors-spki-list``.
    """
    parsed = urllib.parse.urlparse(server_url)
    host = parsed.hostname
    port = parsed.port or 443
    if not host:
        return None

    try:
        # Step 1: fetch the server's PEM certificate
        p1 = subprocess.run(
            ["openssl", "s_client", "-connect", f"{host}:{port}",
             "-servername", host],
            input=b"",
            capture_output=True,
            timeout=10,
        )
        if not p1.stdout:
            stderr = (p1.stderr or b"").decode("utf-8", errors="replace")[:200]
            if stderr:
                print(f"WARN: openssl s_client stderr: {stderr}")
            return None

        # Step 2: extract the public key in PEM format
        p2 = subprocess.run(
            ["openssl", "x509", "-pubkey", "-noout"],
            input=p1.stdout,
            capture_output=True,
            timeout=5,
        )
        if p2.returncode != 0 or not p2.stdout:
            stderr = (p2.stderr or b"").decode("utf-8", errors="replace")[:200]
            if stderr:
                print(f"WARN: openssl x509 stderr: {stderr}")
            return None

        # Step 3: convert PEM public key to DER
        p3 = subprocess.run(
            ["openssl", "pkey", "-pubin", "-outform", "DER"],
            input=p2.stdout,
            capture_output=True,
            timeout=5,
        )
        if p3.returncode != 0 or not p3.stdout:
            stderr = (p3.stderr or b"").decode("utf-8", errors="replace")[:200]
            if stderr:
                print(f"WARN: openssl pkey stderr: {stderr}")
            return None

        # Step 4: SHA-256 + base64
        digest = hashlib.sha256(p3.stdout).digest()
        return base64.b64encode(digest).decode("ascii")
    except FileNotFoundError:
        print("WARN: openssl CLI not found — cannot compute remote SPKI hash")
    except subprocess.TimeoutExpired:
        print(f"WARN: timeout connecting to {host}:{port} for SPKI hash")
    except Exception as e:
        print(f"WARN: could not fetch SPKI hash from {host}:{port}: {e}")
    return None


# Granular flags that suppress Chromium background services (component
# updates, domain reliability, phishing detection, crash reporting).
# Belt-and-suspenders alongside --test-type which does the same broadly.
_BACKGROUND_SUPPRESS_FLAGS = [
    "--disable-component-update",
    "--disable-domain-reliability",
    "--disable-client-side-phishing-detection",
    "--disable-breakpad",
    "--metrics-recording-only",
]


def _compute_https_kiosk_flags(config: dict, server_url: str) -> list[str]:
    """Return Chromium flags needed to accept a self-signed cert.

    Always uses ``--ignore-certificate-errors --test-type`` — the proven
    reliable combination on Pi Chromium.  SPKI pinning is attempted as a
    diagnostic bonus (logged for troubleshooting) but is not relied upon;
    ``--ignore-certificate-errors-spki-list`` alone does not work on all
    Chromium builds.
    """
    parsed = urllib.parse.urlparse(server_url)
    if parsed.scheme.lower() != "https":
        return []

    base_flags = ["--ignore-certificate-errors", "--test-type"] + _BACKGROUND_SUPPRESS_FLAGS

    # Try to also compute SPKI for diagnostic logging and belt-and-suspenders.
    spki = None

    # Tier 1: local cert file (co-located player+CMS)
    https_cfg = (config.get("server", {}) or {}).get("https", {}) or {}
    cert_file = https_cfg.get("cert_file", "./certs/cert.pem")
    cert_path = Path(cert_file)
    if not cert_path.is_absolute():
        cert_path = SCRIPT_DIR / cert_path

    if cert_path.exists():
        try:
            # Import lazily — launcher.py may run outside the venv on
            # player-only installs where cryptography isn't available.
            from app.tls import compute_spki_sha256
            spki = compute_spki_sha256(cert_path)
            print(f"HTTPS: local cert SPKI: {spki}", flush=True)
        except Exception as e:
            print(f"HTTPS: local cert skipped — {e}", flush=True)

    # Tier 2: fetch cert from remote server using openssl CLI
    if not spki:
        host = parsed.hostname
        port = parsed.port or 443
        spki = _fetch_remote_spki_hash(server_url)
        if spki:
            print(f"HTTPS: remote SPKI: {spki} (from {host}:{port})", flush=True)
        else:
            print(f"HTTPS: could not fetch SPKI from {host}:{port}", flush=True)

    if spki:
        base_flags.append(f"--ignore-certificate-errors-spki-list={spki}")

    return base_flags



def launch(config_path: str | None = None):
    # Resolve config.yaml relative to this script so the launcher works
    # regardless of the caller's cwd. XDG autostart fires with cwd=$HOME,
    # which used to crash the launcher with FileNotFoundError: 'config.yaml'.
    cfg = Path(config_path) if config_path else SCRIPT_DIR / "config.yaml"
    config = yaml.safe_load(cfg.read_text())
    browser_config = config.get("player", {}).get("browser", "auto")
    kiosk = config.get("player", {}).get("kiosk", True)

    if browser_config not in ("auto", "chromium"):
        # Explicit path — use as-is
        browser = browser_config
    else:
        browser = find_browser()

    if not browser:
        print("ERROR: No Chromium-based browser found.")
        return

    # Use server_url if set, otherwise fall back to localhost
    port = config.get("server", {}).get("port", 8080)
    server_url = config.get("server_url", "").rstrip("/")
    if not server_url:
        https_enabled = bool(
            ((config.get("server", {}) or {}).get("https", {}) or {}).get("enabled", False)
        )
        scheme = "https" if https_enabled else "http"
        server_url = f"{scheme}://localhost:{port}"
    url = f"{server_url}/player"

    # Player-only installs: pass ?name= so the player auto-registers with the
    # display name from config.yaml. "Both" mode always has a seeded device_id,
    # so the guard prevents double-registration on co-located installs.
    display_name = config.get("display_name", "")
    device_id = config.get("device_id", "")
    if display_name and not device_id:
        url += f"?name={urllib.parse.quote(display_name, safe='')}"
    elif display_name and device_id:
        print(f"WARNING: display_name '{display_name}' set but device_id already "
              f"present — skipping ?name= auto-registration. If this is a "
              f"player-only install, remove device_id from config.yaml.")

    is_pi = Path("/proc/device-tree/model").exists()  # Rough Pi detection

    # Wait for the backend to be reachable before launching the kiosk.
    # Three-tier timeout based on profile existence and CMS location:
    #  - Remote CMS + existing profile: SW cache has content, don't block long
    #  - Local CMS + existing profile: server starts fast on same machine
    #  - First boot (no profile): must reach CMS to load player page initially
    is_remote = bool(server_url) and not any(
        h in server_url for h in ('localhost', '127.0.0.1', '://[::1]')
    )
    if BROWSER_PROFILE_DIR.exists() and is_remote:
        wait_timeout = 3
    elif BROWSER_PROFILE_DIR.exists():
        wait_timeout = 10
    else:
        wait_timeout = 30
    print(f"Waiting for {url} to become ready (timeout {wait_timeout}s)...")
    _wait_for_url(url, timeout=wait_timeout)

    if is_pi:
        _ensure_pi_cache_dir()

    args = [browser]
    if kiosk:
        args.extend(get_kiosk_flags(is_pi))
    args.extend(_compute_https_kiosk_flags(config, server_url))
    args.append(f"--user-data-dir={BROWSER_PROFILE_DIR}")
    args.append(url)

    print(f"Launching: {' '.join(args)}", flush=True)
    # Flush all buffered output before execvp replaces the process —
    # otherwise Python's stdout buffer is discarded and journal logs vanish.
    sys.stdout.flush()
    sys.stderr.flush()

    if platform.system() == "Linux":
        # Replace this process with the browser — lets systemd
        # track the browser directly for restart/lifecycle management
        os.execvp(args[0], args)
    else:
        subprocess.Popen(args)


def reset_browser_profile():
    """Delete browser profile to force re-registration."""
    if BROWSER_PROFILE_DIR.exists():
        try:
            shutil.rmtree(BROWSER_PROFILE_DIR)
        except PermissionError:
            print(f"ERROR: Could not delete {BROWSER_PROFILE_DIR}")
            print("Close the browser first, then try again.")
            sys.exit(1)
        print(f"Cleared: {BROWSER_PROFILE_DIR}")
        print("Player registration cleared.")
        print("The player will show the registration screen on next launch.")
    else:
        print("No browser profile found. Nothing to reset.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="TinySignage kiosk browser launcher")
    parser.add_argument("--reset", action="store_true",
                        help="Delete browser profile and exit (forces re-registration)")
    args = parser.parse_args()
    if args.reset:
        reset_browser_profile()
    else:
        launch()
