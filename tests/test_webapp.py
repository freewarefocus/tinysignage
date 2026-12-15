"""Tests for web app device mode: ZIP upload, extraction, device mode, polling."""

import io
import json
import zipfile

from tests.factories import (
    create_asset, create_device, create_override, create_playlist,
    create_settings, create_token,
)
from tests.helpers import auth_header


# ---------------------------------------------------------------------------
# ZIP helpers
# ---------------------------------------------------------------------------

def make_zip(files: dict[str, str | bytes], *, as_bytes=True) -> io.BytesIO:
    """Create an in-memory ZIP. `files` maps archive paths to content strings."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            data = content.encode() if isinstance(content, str) else content
            zf.writestr(name, data)
    buf.seek(0)
    return buf


def make_valid_zip():
    return make_zip({"index.html": "<h1>Hello</h1>", "app.js": "console.log('ok')"})


def make_nested_zip():
    return make_zip({"dist/index.html": "<h1>Nested</h1>", "dist/app.js": "ok"})


# ---------------------------------------------------------------------------
# Upload tests
# ---------------------------------------------------------------------------

async def test_upload_webapp_valid(client, session, media_dir):
    await create_settings(session)
    _, token = await create_token(session)
    await session.commit()

    buf = make_valid_zip()
    resp = await client.post(
        "/api/assets",
        files={"file": ("myapp.zip", buf, "application/zip")},
        data={"asset_type": "webapp", "name": "My App"},
        headers=auth_header(token),
    )
    assert resp.status_code == 201
    data = resp.json()
    assert data["asset_type"] == "webapp"
    assert data["name"] == "My App"
    assert "index.html" in data["uri"]
    assert data["webapp_manifest"] is not None
    assert "index.html" in data["webapp_manifest"]
    assert data["content_hash"] is not None


async def test_upload_webapp_nested_index(client, session, media_dir):
    await create_settings(session)
    _, token = await create_token(session)
    await session.commit()

    buf = make_nested_zip()
    resp = await client.post(
        "/api/assets",
        files={"file": ("app.zip", buf, "application/zip")},
        data={"asset_type": "webapp"},
        headers=auth_header(token),
    )
    assert resp.status_code == 201
    data = resp.json()
    assert "index.html" in data["webapp_manifest"]


async def test_upload_webapp_missing_index(client, session, media_dir):
    await create_settings(session)
    _, token = await create_token(session)
    await session.commit()

    buf = make_zip({"app.js": "console.log('no index')"})
    resp = await client.post(
        "/api/assets",
        files={"file": ("noindex.zip", buf, "application/zip")},
        data={"asset_type": "webapp"},
        headers=auth_header(token),
    )
    assert resp.status_code == 400
    assert "index.html" in resp.json()["detail"]


async def test_upload_webapp_path_traversal(client, session, media_dir):
    await create_settings(session)
    _, token = await create_token(session)
    await session.commit()

    buf = make_zip({"index.html": "<h1>ok</h1>", "../../../etc/passwd": "evil"})
    resp = await client.post(
        "/api/assets",
        files={"file": ("evil.zip", buf, "application/zip")},
        data={"asset_type": "webapp"},
        headers=auth_header(token),
    )
    assert resp.status_code == 400
    assert "traversal" in resp.json()["detail"].lower() or "Invalid path" in resp.json()["detail"]


async def test_upload_webapp_not_zip(client, session, media_dir):
    await create_settings(session)
    _, token = await create_token(session)
    await session.commit()

    buf = io.BytesIO(b"not a zip file")
    resp = await client.post(
        "/api/assets",
        files={"file": ("fake.zip", buf, "application/zip")},
        data={"asset_type": "webapp"},
        headers=auth_header(token),
    )
    assert resp.status_code == 400
    assert "ZIP" in resp.json()["detail"]


async def test_upload_webapp_wrong_extension(client, session, media_dir):
    await create_settings(session)
    _, token = await create_token(session)
    await session.commit()

    buf = make_valid_zip()
    resp = await client.post(
        "/api/assets",
        files={"file": ("myapp.txt", buf, "application/zip")},
        data={"asset_type": "webapp"},
        headers=auth_header(token),
    )
    assert resp.status_code == 400
    assert "ZIP" in resp.json()["detail"]


async def test_upload_webapp_disallowed_ext_skipped(client, session, media_dir):
    """Files with disallowed extensions are silently skipped, not rejected."""
    await create_settings(session)
    _, token = await create_token(session)
    await session.commit()

    buf = make_zip({
        "index.html": "<h1>ok</h1>",
        "malware.exe": b"\x00\x01\x02",
        "style.css": "body{}",
    })
    resp = await client.post(
        "/api/assets",
        files={"file": ("app.zip", buf, "application/zip")},
        data={"asset_type": "webapp"},
        headers=auth_header(token),
    )
    assert resp.status_code == 201
    manifest = resp.json()["webapp_manifest"]
    assert "index.html" in manifest
    assert "style.css" in manifest
    assert "malware.exe" not in manifest


async def test_upload_webapp_not_added_to_playlist(client, session, media_dir):
    """Webapp assets should not be auto-added to default playlist."""
    await create_settings(session, auto_add_to_playlist=True)
    pl = await create_playlist(session, is_default=True)
    _, token = await create_token(session)
    await session.commit()

    buf = make_valid_zip()
    resp = await client.post(
        "/api/assets",
        files={"file": ("app.zip", buf, "application/zip")},
        data={"asset_type": "webapp"},
        headers=auth_header(token),
    )
    assert resp.status_code == 201

    # Check playlist is empty
    pl_resp = await client.get(f"/api/playlists/{pl.id}", headers=auth_header(token))
    assert pl_resp.status_code == 200
    assert len(pl_resp.json()["items"]) == 0


async def test_upload_webapp_manifest_in_response(client, session, media_dir):
    await create_settings(session)
    _, token = await create_token(session)
    await session.commit()

    buf = make_zip({
        "index.html": "<h1>ok</h1>",
        "app.js": "ok",
        "style.css": "body{}",
        "img/logo.png": b"\x89PNG",
    })
    resp = await client.post(
        "/api/assets",
        files={"file": ("app.zip", buf, "application/zip")},
        data={"asset_type": "webapp"},
        headers=auth_header(token),
    )
    assert resp.status_code == 201
    manifest = resp.json()["webapp_manifest"]
    assert isinstance(manifest, list)
    assert len(manifest) == 4


# ---------------------------------------------------------------------------
# CRUD tests
# ---------------------------------------------------------------------------

async def test_delete_webapp_cleans_files(client, session, media_dir):
    await create_settings(session)
    _, token = await create_token(session)
    await session.commit()

    buf = make_valid_zip()
    resp = await client.post(
        "/api/assets",
        files={"file": ("app.zip", buf, "application/zip")},
        data={"asset_type": "webapp"},
        headers=auth_header(token),
    )
    asset_id = resp.json()["id"]

    # Verify files exist
    webapp_dir = media_dir / "webapps" / asset_id
    assert webapp_dir.exists()
    zip_path = media_dir / f"{asset_id}.zip"
    assert zip_path.exists()

    # Delete
    resp = await client.delete(f"/api/assets/{asset_id}", headers=auth_header(token))
    assert resp.status_code == 200

    # Files should be cleaned up
    assert not webapp_dir.exists()
    assert not zip_path.exists()


async def test_replace_webapp(client, session, media_dir):
    await create_settings(session)
    _, token = await create_token(session)
    await session.commit()

    # Create
    buf1 = make_valid_zip()
    resp = await client.post(
        "/api/assets",
        files={"file": ("v1.zip", buf1, "application/zip")},
        data={"asset_type": "webapp"},
        headers=auth_header(token),
    )
    asset_id = resp.json()["id"]
    hash1 = resp.json()["content_hash"]

    # Replace with different content
    buf2 = make_zip({"index.html": "<h1>V2</h1>", "new.js": "v2()"})
    resp = await client.put(
        f"/api/assets/{asset_id}/replace",
        files={"file": ("v2.zip", buf2, "application/zip")},
        headers=auth_header(token),
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["content_hash"] != hash1
    assert "new.js" in data["webapp_manifest"]


async def test_duplicate_webapp(client, session, media_dir):
    await create_settings(session)
    _, token = await create_token(session)
    await session.commit()

    buf = make_valid_zip()
    resp = await client.post(
        "/api/assets",
        files={"file": ("app.zip", buf, "application/zip")},
        data={"asset_type": "webapp"},
        headers=auth_header(token),
    )
    asset_id = resp.json()["id"]

    resp = await client.post(
        f"/api/assets/{asset_id}/duplicate",
        headers=auth_header(token),
    )
    assert resp.status_code == 201
    data = resp.json()
    assert data["id"] != asset_id
    assert data["asset_type"] == "webapp"
    assert data["webapp_manifest"] is not None

    # Both webapp dirs should exist
    assert (media_dir / "webapps" / asset_id).exists()
    assert (media_dir / "webapps" / data["id"]).exists()


async def test_list_includes_webapps(client, session, media_dir):
    await create_settings(session)
    _, token = await create_token(session)
    await create_asset(session, name="image.png", asset_type="image")
    await session.commit()

    buf = make_valid_zip()
    await client.post(
        "/api/assets",
        files={"file": ("app.zip", buf, "application/zip")},
        data={"asset_type": "webapp"},
        headers=auth_header(token),
    )

    resp = await client.get("/api/assets", headers=auth_header(token))
    assert resp.status_code == 200
    types = [a["asset_type"] for a in resp.json()]
    assert "webapp" in types
    assert "image" in types


# ---------------------------------------------------------------------------
# Device mode tests
# ---------------------------------------------------------------------------

async def test_patch_device_mode_webapp(client, session, media_dir):
    await create_settings(session)
    _, admin_token = await create_token(session)
    await session.commit()

    # Upload webapp
    buf = make_valid_zip()
    resp = await client.post(
        "/api/assets",
        files={"file": ("app.zip", buf, "application/zip")},
        data={"asset_type": "webapp"},
        headers=auth_header(admin_token),
    )
    webapp_id = resp.json()["id"]

    # Create device
    device = await create_device(session)
    await session.commit()

    # Set to webapp mode
    resp = await client.patch(
        f"/api/devices/{device.id}",
        json={"mode": "webapp", "webapp_asset_id": webapp_id},
        headers=auth_header(admin_token),
    )
    assert resp.status_code == 200
    assert resp.json()["mode"] == "webapp"
    assert resp.json()["webapp_asset_id"] == webapp_id


async def test_patch_device_invalid_mode(client, session):
    _, admin_token = await create_token(session)
    device = await create_device(session)
    await session.commit()

    resp = await client.patch(
        f"/api/devices/{device.id}",
        json={"mode": "invalid"},
        headers=auth_header(admin_token),
    )
    assert resp.status_code == 400


async def test_patch_device_webapp_without_asset(client, session):
    _, admin_token = await create_token(session)
    device = await create_device(session)
    await session.commit()

    resp = await client.patch(
        f"/api/devices/{device.id}",
        json={"mode": "webapp"},
        headers=auth_header(admin_token),
    )
    assert resp.status_code == 400
    assert "webapp_asset_id" in resp.json()["detail"]


async def test_patch_device_webapp_wrong_asset_type(client, session):
    _, admin_token = await create_token(session)
    device = await create_device(session)
    image = await create_asset(session, name="pic.png", asset_type="image")
    await session.commit()

    resp = await client.patch(
        f"/api/devices/{device.id}",
        json={"mode": "webapp", "webapp_asset_id": image.id},
        headers=auth_header(admin_token),
    )
    assert resp.status_code == 400
    assert "not a web app" in resp.json()["detail"]


async def test_patch_device_switch_back_to_playlist(client, session, media_dir):
    await create_settings(session)
    _, admin_token = await create_token(session)
    await session.commit()

    buf = make_valid_zip()
    resp = await client.post(
        "/api/assets",
        files={"file": ("app.zip", buf, "application/zip")},
        data={"asset_type": "webapp"},
        headers=auth_header(admin_token),
    )
    webapp_id = resp.json()["id"]

    device = await create_device(session)
    await session.commit()

    # Set webapp
    await client.patch(
        f"/api/devices/{device.id}",
        json={"mode": "webapp", "webapp_asset_id": webapp_id},
        headers=auth_header(admin_token),
    )

    # Switch back to playlist
    resp = await client.patch(
        f"/api/devices/{device.id}",
        json={"mode": "playlist"},
        headers=auth_header(admin_token),
    )
    assert resp.status_code == 200
    assert resp.json()["mode"] == "playlist"


async def test_device_to_dict_includes_mode(client, session):
    _, admin_token = await create_token(session)
    device = await create_device(session)
    await session.commit()

    resp = await client.get("/api/devices", headers=auth_header(admin_token))
    assert resp.status_code == 200
    d = resp.json()[0]
    assert "mode" in d
    assert d["mode"] == "playlist"
    assert "webapp_asset_id" in d


# ---------------------------------------------------------------------------
# Polling tests
# ---------------------------------------------------------------------------

async def test_poll_webapp_mode(client, session, media_dir):
    await create_settings(session)
    _, admin_token = await create_token(session)
    await session.commit()

    # Upload webapp
    buf = make_valid_zip()
    resp = await client.post(
        "/api/assets",
        files={"file": ("app.zip", buf, "application/zip")},
        data={"asset_type": "webapp"},
        headers=auth_header(admin_token),
    )
    webapp_id = resp.json()["id"]

    # Create device + device token
    device = await create_device(session, status="online")
    _, device_token = await create_token(session, role="device", device_id=device.id)
    await session.commit()

    # Set device to webapp mode
    await client.patch(
        f"/api/devices/{device.id}",
        json={"mode": "webapp", "webapp_asset_id": webapp_id},
        headers=auth_header(admin_token),
    )

    # Poll
    resp = await client.get(
        f"/api/devices/{device.id}/playlist",
        headers=auth_header(device_token),
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["mode"] == "webapp"
    assert "webapp" in data
    assert data["webapp"]["asset_id"] == webapp_id
    assert data["webapp"]["entry_url"].endswith("/index.html")
    assert isinstance(data["webapp"]["files"], list)
    assert len(data["webapp"]["files"]) > 0
    assert data["hash"].startswith("webapp-")


async def test_poll_webapp_hash_changes_on_replace(client, session, media_dir):
    await create_settings(session)
    _, admin_token = await create_token(session)
    await session.commit()

    buf1 = make_valid_zip()
    resp = await client.post(
        "/api/assets",
        files={"file": ("v1.zip", buf1, "application/zip")},
        data={"asset_type": "webapp"},
        headers=auth_header(admin_token),
    )
    webapp_id = resp.json()["id"]

    device = await create_device(session, status="online")
    _, device_token = await create_token(session, role="device", device_id=device.id)
    await session.commit()

    await client.patch(
        f"/api/devices/{device.id}",
        json={"mode": "webapp", "webapp_asset_id": webapp_id},
        headers=auth_header(admin_token),
    )

    # First poll
    resp1 = await client.get(
        f"/api/devices/{device.id}/playlist",
        headers=auth_header(device_token),
    )
    hash1 = resp1.json()["hash"]

    # Replace webapp
    buf2 = make_zip({"index.html": "<h1>V2</h1>", "v2.js": "v2()"})
    await client.put(
        f"/api/assets/{webapp_id}/replace",
        files={"file": ("v2.zip", buf2, "application/zip")},
        headers=auth_header(admin_token),
    )

    # Second poll
    resp2 = await client.get(
        f"/api/devices/{device.id}/playlist",
        headers=auth_header(device_token),
    )
    hash2 = resp2.json()["hash"]
    assert hash1 != hash2


async def test_poll_webapp_missing_asset_falls_through(client, session, media_dir):
    """If webapp asset is deleted, device should fall through to playlist mode."""
    await create_settings(session)
    _, admin_token = await create_token(session)
    await session.commit()

    buf = make_valid_zip()
    resp = await client.post(
        "/api/assets",
        files={"file": ("app.zip", buf, "application/zip")},
        data={"asset_type": "webapp"},
        headers=auth_header(admin_token),
    )
    webapp_id = resp.json()["id"]

    pl = await create_playlist(session)
    asset = await create_asset(session, name="slide.png")
    from tests.factories import create_playlist_item
    await create_playlist_item(session, pl.id, asset.id)
    device = await create_device(session, status="online", playlist_id=pl.id,
                                  mode="webapp", webapp_asset_id=webapp_id)
    _, device_token = await create_token(session, role="device", device_id=device.id)
    await session.commit()

    # Delete the webapp asset
    await client.delete(f"/api/assets/{webapp_id}", headers=auth_header(admin_token))

    # Poll — should fall through to playlist
    resp = await client.get(
        f"/api/devices/{device.id}/playlist",
        headers=auth_header(device_token),
    )
    assert resp.status_code == 200
    data = resp.json()
    # Should NOT be webapp mode — asset is gone
    assert data.get("mode") != "webapp"
    assert "items" in data


async def test_poll_playlist_mode_unchanged(client, session):
    """Regular playlist mode polling should still work normally."""
    await create_settings(session)
    _, admin_token = await create_token(session)
    pl = await create_playlist(session)
    asset = await create_asset(session, name="slide.png")
    from tests.factories import create_playlist_item
    await create_playlist_item(session, pl.id, asset.id)
    device = await create_device(session, status="online", playlist_id=pl.id)
    _, device_token = await create_token(session, role="device", device_id=device.id)
    await session.commit()

    resp = await client.get(
        f"/api/devices/{device.id}/playlist",
        headers=auth_header(device_token),
    )
    assert resp.status_code == 200
    data = resp.json()
    assert "mode" not in data or data.get("mode") != "webapp"
    assert "items" in data
    assert len(data["items"]) == 1


async def test_poll_override_takes_priority_in_webapp_mode(client, session, media_dir):
    """Emergency override should take priority over webapp mode."""
    await create_settings(session)
    _, admin_token = await create_token(session)
    await session.commit()

    buf = make_valid_zip()
    resp = await client.post(
        "/api/assets",
        files={"file": ("app.zip", buf, "application/zip")},
        data={"asset_type": "webapp"},
        headers=auth_header(admin_token),
    )
    webapp_id = resp.json()["id"]

    device = await create_device(session, status="online",
                                  mode="webapp", webapp_asset_id=webapp_id)
    _, device_token = await create_token(session, role="device", device_id=device.id)
    override = await create_override(session, content_type="message",
                                       content="FIRE DRILL", is_active=True)
    await session.commit()

    resp = await client.get(
        f"/api/devices/{device.id}/playlist",
        headers=auth_header(device_token),
    )
    assert resp.status_code == 200
    data = resp.json()
    assert "override" in data
    assert data["override"]["type"] == "message"
    assert data["override"]["message"] == "FIRE DRILL"


async def test_poll_pending_device_still_returns_pending(client, session, media_dir):
    """Pending device should return pending status even in webapp mode."""
    await create_settings(session)
    _, admin_token = await create_token(session)
    await session.commit()

    buf = make_valid_zip()
    resp = await client.post(
        "/api/assets",
        files={"file": ("app.zip", buf, "application/zip")},
        data={"asset_type": "webapp"},
        headers=auth_header(admin_token),
    )
    webapp_id = resp.json()["id"]

    device = await create_device(session, status="pending",
                                  mode="webapp", webapp_asset_id=webapp_id)
    _, device_token = await create_token(session, role="device", device_id=device.id)
    await session.commit()

    resp = await client.get(
        f"/api/devices/{device.id}/playlist",
        headers=auth_header(device_token),
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "pending"


async def test_poll_webapp_files_have_correct_urls(client, session, media_dir):
    await create_settings(session)
    _, admin_token = await create_token(session)
    await session.commit()

    buf = make_zip({
        "index.html": "<h1>ok</h1>",
        "css/style.css": "body{}",
        "js/app.js": "ok()",
    })
    resp = await client.post(
        "/api/assets",
        files={"file": ("app.zip", buf, "application/zip")},
        data={"asset_type": "webapp"},
        headers=auth_header(admin_token),
    )
    webapp_id = resp.json()["id"]

    device = await create_device(session, status="online",
                                  mode="webapp", webapp_asset_id=webapp_id)
    _, device_token = await create_token(session, role="device", device_id=device.id)
    await session.commit()

    resp = await client.get(
        f"/api/devices/{device.id}/playlist",
        headers=auth_header(device_token),
    )
    files = resp.json()["webapp"]["files"]
    assert all(f.startswith(f"/media/webapps/{webapp_id}/") for f in files)
    assert any("index.html" in f for f in files)
    assert any("css/style.css" in f for f in files)
