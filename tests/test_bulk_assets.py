"""Tests for bulk asset upload endpoint."""

import io

from tests.factories import create_asset, create_settings, create_tag, create_token
from tests.helpers import auth_header


async def test_bulk_upload_basic(client, session, media_dir):
    await create_settings(session)
    _, token = await create_token(session)
    await session.commit()

    from PIL import Image
    files = []
    for i in range(3):
        buf = io.BytesIO()
        Image.new("RGB", (10, 10), (i * 50, 0, 0)).save(buf, format="PNG")
        buf.seek(0)
        files.append(("files", (f"test{i}.png", buf, "image/png")))

    resp = await client.post("/api/assets/bulk", files=files, headers=auth_header(token))
    assert resp.status_code == 201
    data = resp.json()
    assert len(data["uploaded"]) == 3
    assert len(data["skipped"]) == 0
    assert len(data["errors"]) == 0


async def test_bulk_upload_with_tag(client, session, media_dir):
    await create_settings(session)
    _, token = await create_token(session)
    tag = await create_tag(session, name="aviation")
    await session.commit()

    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (10, 10)).save(buf, format="PNG")
    buf.seek(0)
    files = [("files", ("plane.png", buf, "image/png"))]

    resp = await client.post(
        "/api/assets/bulk",
        files=files,
        data={"tag_id": tag.id},
        headers=auth_header(token),
    )
    assert resp.status_code == 201
    assert len(resp.json()["uploaded"]) == 1

    # Verify tag was applied
    asset_id = resp.json()["uploaded"][0]["id"]
    resp2 = await client.get(f"/api/assets/{asset_id}/tags", headers=auth_header(token))
    assert resp2.status_code == 200
    assert any(t["id"] == tag.id for t in resp2.json())


async def test_bulk_upload_dedup_skip(client, session, media_dir):
    """Uploading the same file twice with on_duplicate=skip should skip the second."""
    await create_settings(session)
    _, token = await create_token(session)
    await session.commit()

    from PIL import Image
    # Create identical images
    buf1 = io.BytesIO()
    Image.new("RGB", (1, 1), (255, 0, 0)).save(buf1, format="PNG")
    buf1.seek(0)

    # Upload first
    resp1 = await client.post(
        "/api/assets/bulk",
        files=[("files", ("dup.png", buf1, "image/png"))],
        headers=auth_header(token),
    )
    assert resp1.status_code == 201
    assert len(resp1.json()["uploaded"]) == 1

    # Upload same content again
    buf2 = io.BytesIO()
    Image.new("RGB", (1, 1), (255, 0, 0)).save(buf2, format="PNG")
    buf2.seek(0)
    resp2 = await client.post(
        "/api/assets/bulk",
        files=[("files", ("dup2.png", buf2, "image/png"))],
        data={"on_duplicate": "skip"},
        headers=auth_header(token),
    )
    assert resp2.status_code == 201
    assert len(resp2.json()["skipped"]) == 1
    assert len(resp2.json()["uploaded"]) == 0


async def test_bulk_upload_dedup_allow(client, session, media_dir):
    """on_duplicate=allow should upload even if hash matches."""
    await create_settings(session)
    _, token = await create_token(session)
    await session.commit()

    from PIL import Image
    buf1 = io.BytesIO()
    Image.new("RGB", (1, 1), (0, 255, 0)).save(buf1, format="PNG")
    buf1.seek(0)

    resp1 = await client.post(
        "/api/assets/bulk",
        files=[("files", ("a.png", buf1, "image/png"))],
        headers=auth_header(token),
    )
    assert len(resp1.json()["uploaded"]) == 1

    buf2 = io.BytesIO()
    Image.new("RGB", (1, 1), (0, 255, 0)).save(buf2, format="PNG")
    buf2.seek(0)
    resp2 = await client.post(
        "/api/assets/bulk",
        files=[("files", ("b.png", buf2, "image/png"))],
        data={"on_duplicate": "allow"},
        headers=auth_header(token),
    )
    assert len(resp2.json()["uploaded"]) == 1


async def test_bulk_upload_unsupported_file_type(client, session, media_dir):
    await create_settings(session)
    _, token = await create_token(session)
    await session.commit()

    files = [("files", ("bad.txt", io.BytesIO(b"hello"), "text/plain"))]
    resp = await client.post("/api/assets/bulk", files=files, headers=auth_header(token))
    assert resp.status_code == 201
    assert len(resp.json()["errors"]) == 1
    assert len(resp.json()["uploaded"]) == 0


async def test_bulk_upload_no_files(client, session):
    _, token = await create_token(session)
    await session.commit()
    # httpx won't send empty files array — just test the validation
    resp = await client.post(
        "/api/assets/bulk",
        files=[],
        headers=auth_header(token),
    )
    assert resp.status_code == 422 or resp.status_code == 400


async def test_bulk_upload_invalid_tag(client, session, media_dir):
    await create_settings(session)
    _, token = await create_token(session)
    await session.commit()

    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (1, 1)).save(buf, format="PNG")
    buf.seek(0)
    resp = await client.post(
        "/api/assets/bulk",
        files=[("files", ("x.png", buf, "image/png"))],
        data={"tag_id": "nonexistent"},
        headers=auth_header(token),
    )
    assert resp.status_code == 404


async def test_bulk_upload_no_auto_add_to_playlist(client, session, media_dir):
    """Bulk uploads should NOT add assets to default playlist."""
    await create_settings(session, auto_add_to_playlist=True)
    from tests.factories import create_playlist
    playlist = await create_playlist(session, is_default=True)
    _, token = await create_token(session)
    await session.commit()

    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (10, 10)).save(buf, format="PNG")
    buf.seek(0)
    resp = await client.post(
        "/api/assets/bulk",
        files=[("files", ("noadd.png", buf, "image/png"))],
        headers=auth_header(token),
    )
    assert resp.status_code == 201

    # Check playlist has no items
    resp2 = await client.get(f"/api/playlists/{playlist.id}", headers=auth_header(token))
    assert len(resp2.json()["items"]) == 0


async def test_bulk_upload_invalid_on_duplicate(client, session, media_dir):
    await create_settings(session)
    _, token = await create_token(session)
    await session.commit()

    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (1, 1)).save(buf, format="PNG")
    buf.seek(0)
    resp = await client.post(
        "/api/assets/bulk",
        files=[("files", ("x.png", buf, "image/png"))],
        data={"on_duplicate": "invalid"},
        headers=auth_header(token),
    )
    assert resp.status_code == 400
