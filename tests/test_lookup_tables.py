"""Tests for lookup table and entry CRUD endpoints."""

from tests.factories import (
    create_asset, create_lookup_entry, create_lookup_table,
    create_playlist, create_tag, create_token,
)
from tests.helpers import auth_header


# ---------------------------------------------------------------------------
# Lookup Tables
# ---------------------------------------------------------------------------


async def test_list_tables_empty(client, session):
    _, token = await create_token(session)
    await session.commit()
    resp = await client.get("/api/lookup-tables", headers=auth_header(token))
    assert resp.status_code == 200
    assert resp.json() == []


async def test_create_table(client, session):
    _, token = await create_token(session)
    await session.commit()
    resp = await client.post(
        "/api/lookup-tables",
        json={"name": "Aviation", "code_length": 3},
        headers=auth_header(token),
    )
    assert resp.status_code == 201
    data = resp.json()
    assert data["name"] == "Aviation"
    assert data["code_length"] == 3
    assert data["entry_count"] == 0


async def test_create_table_with_tag(client, session):
    _, token = await create_token(session)
    tag = await create_tag(session, name="gallery")
    await session.commit()
    resp = await client.post(
        "/api/lookup-tables",
        json={"name": "Gallery Items", "tag_id": tag.id},
        headers=auth_header(token),
    )
    assert resp.status_code == 201
    assert resp.json()["tag_id"] == tag.id


async def test_create_table_invalid_code_length(client, session):
    _, token = await create_token(session)
    await session.commit()
    resp = await client.post(
        "/api/lookup-tables",
        json={"name": "Bad", "code_length": 5},
        headers=auth_header(token),
    )
    assert resp.status_code == 400


async def test_create_table_with_item_template(client, session):
    _, token = await create_token(session)
    await session.commit()
    template = {"image_seconds": 30, "fit": "contain", "transition": "fade"}
    resp = await client.post(
        "/api/lookup-tables",
        json={"name": "Templated", "item_template": template},
        headers=auth_header(token),
    )
    assert resp.status_code == 201
    assert resp.json()["item_template"] == template


async def test_get_table(client, session):
    _, token = await create_token(session)
    table = await create_lookup_table(session, name="Exhibits")
    await session.commit()
    resp = await client.get(
        f"/api/lookup-tables/{table.id}", headers=auth_header(token),
    )
    assert resp.status_code == 200
    assert resp.json()["name"] == "Exhibits"


async def test_get_table_not_found(client, session):
    _, token = await create_token(session)
    await session.commit()
    resp = await client.get(
        "/api/lookup-tables/nonexistent", headers=auth_header(token),
    )
    assert resp.status_code == 404


async def test_update_table(client, session):
    _, token = await create_token(session)
    table = await create_lookup_table(session)
    await session.commit()
    resp = await client.patch(
        f"/api/lookup-tables/{table.id}",
        json={"name": "Renamed", "code_length": 4},
        headers=auth_header(token),
    )
    assert resp.status_code == 200
    assert resp.json()["name"] == "Renamed"
    assert resp.json()["code_length"] == 4


async def test_delete_table(client, session):
    _, token = await create_token(session)
    table = await create_lookup_table(session)
    await session.commit()
    resp = await client.delete(
        f"/api/lookup-tables/{table.id}", headers=auth_header(token),
    )
    assert resp.status_code == 200
    # Verify gone
    resp2 = await client.get(
        f"/api/lookup-tables/{table.id}", headers=auth_header(token),
    )
    assert resp2.status_code == 404


async def test_delete_table_cascades_entries(client, session):
    _, token = await create_token(session)
    table = await create_lookup_table(session)
    asset = await create_asset(session)
    await create_lookup_entry(session, table.id, code="001", asset_id=asset.id)
    await session.commit()

    resp = await client.delete(
        f"/api/lookup-tables/{table.id}", headers=auth_header(token),
    )
    assert resp.status_code == 200

    # Entries should be gone too
    resp2 = await client.get(
        f"/api/lookup-tables/{table.id}/entries", headers=auth_header(token),
    )
    assert resp2.status_code == 404


async def test_list_tables_with_entry_count(client, session):
    _, token = await create_token(session)
    table = await create_lookup_table(session)
    asset = await create_asset(session)
    await create_lookup_entry(session, table.id, code="001", asset_id=asset.id)
    await create_lookup_entry(session, table.id, code="002", asset_id=asset.id)
    await session.commit()
    resp = await client.get("/api/lookup-tables", headers=auth_header(token))
    assert resp.status_code == 200
    assert resp.json()[0]["entry_count"] == 2


# ---------------------------------------------------------------------------
# Lookup Entries
# ---------------------------------------------------------------------------


async def test_list_entries_empty(client, session):
    _, token = await create_token(session)
    table = await create_lookup_table(session)
    await session.commit()
    resp = await client.get(
        f"/api/lookup-tables/{table.id}/entries", headers=auth_header(token),
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["items"] == []
    assert data["total"] == 0


async def test_create_entry_with_asset(client, session):
    _, token = await create_token(session)
    table = await create_lookup_table(session)
    asset = await create_asset(session)
    await session.commit()
    resp = await client.post(
        f"/api/lookup-tables/{table.id}/entries",
        json={"code": "042", "label": "Wright Flyer", "asset_id": asset.id},
        headers=auth_header(token),
    )
    assert resp.status_code == 201
    data = resp.json()
    assert data["code"] == "042"
    assert data["label"] == "Wright Flyer"
    assert data["asset_id"] == asset.id
    assert data["playlist_id"] is None


async def test_create_entry_with_playlist(client, session):
    _, token = await create_token(session)
    table = await create_lookup_table(session)
    playlist = await create_playlist(session)
    await session.commit()
    resp = await client.post(
        f"/api/lookup-tables/{table.id}/entries",
        json={"code": "001", "playlist_id": playlist.id},
        headers=auth_header(token),
    )
    assert resp.status_code == 201
    assert resp.json()["playlist_id"] == playlist.id


async def test_create_entry_both_asset_and_playlist_rejected(client, session):
    _, token = await create_token(session)
    table = await create_lookup_table(session)
    asset = await create_asset(session)
    playlist = await create_playlist(session)
    await session.commit()
    resp = await client.post(
        f"/api/lookup-tables/{table.id}/entries",
        json={"code": "001", "asset_id": asset.id, "playlist_id": playlist.id},
        headers=auth_header(token),
    )
    assert resp.status_code == 400


async def test_create_entry_code_left_padded(client, session):
    _, token = await create_token(session)
    table = await create_lookup_table(session, code_length=3)
    await session.commit()
    resp = await client.post(
        f"/api/lookup-tables/{table.id}/entries",
        json={"code": "7"},
        headers=auth_header(token),
    )
    assert resp.status_code == 201
    assert resp.json()["code"] == "007"


async def test_create_entry_code_too_long(client, session):
    _, token = await create_token(session)
    table = await create_lookup_table(session, code_length=3)
    await session.commit()
    resp = await client.post(
        f"/api/lookup-tables/{table.id}/entries",
        json={"code": "1234"},
        headers=auth_header(token),
    )
    assert resp.status_code == 400


async def test_create_entry_duplicate_code_rejected(client, session):
    _, token = await create_token(session)
    table = await create_lookup_table(session)
    await session.commit()
    await client.post(
        f"/api/lookup-tables/{table.id}/entries",
        json={"code": "001"},
        headers=auth_header(token),
    )
    resp = await client.post(
        f"/api/lookup-tables/{table.id}/entries",
        json={"code": "001"},
        headers=auth_header(token),
    )
    assert resp.status_code == 409


async def test_update_entry(client, session):
    _, token = await create_token(session)
    table = await create_lookup_table(session)
    entry = await create_lookup_entry(session, table.id, code="001", label="Old")
    await session.commit()
    resp = await client.patch(
        f"/api/lookup-tables/{table.id}/entries/{entry.id}",
        json={"label": "New Label", "is_enabled": False},
        headers=auth_header(token),
    )
    assert resp.status_code == 200
    assert resp.json()["label"] == "New Label"
    assert resp.json()["is_enabled"] is False


async def test_update_entry_code_uniqueness(client, session):
    _, token = await create_token(session)
    table = await create_lookup_table(session)
    await create_lookup_entry(session, table.id, code="001")
    entry2 = await create_lookup_entry(session, table.id, code="002")
    await session.commit()
    resp = await client.patch(
        f"/api/lookup-tables/{table.id}/entries/{entry2.id}",
        json={"code": "001"},
        headers=auth_header(token),
    )
    assert resp.status_code == 409


async def test_delete_entry(client, session):
    _, token = await create_token(session)
    table = await create_lookup_table(session)
    entry = await create_lookup_entry(session, table.id, code="001")
    await session.commit()
    resp = await client.delete(
        f"/api/lookup-tables/{table.id}/entries/{entry.id}",
        headers=auth_header(token),
    )
    assert resp.status_code == 200


async def test_entry_pagination(client, session):
    _, token = await create_token(session)
    table = await create_lookup_table(session, code_length=3)
    for i in range(10):
        await create_lookup_entry(session, table.id, code=str(i).zfill(3))
    await session.commit()

    # First page
    resp = await client.get(
        f"/api/lookup-tables/{table.id}/entries?offset=0&limit=3",
        headers=auth_header(token),
    )
    assert resp.status_code == 200
    data = resp.json()
    assert len(data["items"]) == 3
    assert data["total"] == 10
    assert data["offset"] == 0
    assert data["limit"] == 3

    # Second page
    resp2 = await client.get(
        f"/api/lookup-tables/{table.id}/entries?offset=3&limit=3",
        headers=auth_header(token),
    )
    data2 = resp2.json()
    assert len(data2["items"]) == 3
    assert data2["offset"] == 3
    # Codes should not overlap
    codes1 = {e["code"] for e in data["items"]}
    codes2 = {e["code"] for e in data2["items"]}
    assert codes1.isdisjoint(codes2)
