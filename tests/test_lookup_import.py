"""Tests for auto-derive and CSV import/export of lookup table entries."""

import io

from app.api.lookup_import import (
    _build_match_report,
    _build_pattern,
    _derive_entries_from_assets,
)
from tests.factories import (
    create_asset, create_lookup_entry, create_lookup_table,
    create_tag, create_token,
)
from tests.helpers import auth_header

from app.models import AssetTag


# ---------------------------------------------------------------------------
# Pure function unit tests
# ---------------------------------------------------------------------------


def test_build_pattern_prefix():
    pat = _build_pattern("prefix", "MODEL", 3)
    assert pat == r"MODEL(\d{3})"


def test_build_pattern_leading_digits():
    pat = _build_pattern("leading_digits", None, 3)
    assert pat == r"^(\d{3})\b"


def test_build_pattern_trailing_digits():
    pat = _build_pattern("trailing_digits", None, 3)
    assert r"(\d{3})" in pat


def test_build_pattern_prefix_requires_prefix():
    try:
        _build_pattern("prefix", None, 3)
        assert False, "Should have raised"
    except ValueError:
        pass


def test_derive_entries_prefix():
    assets = [
        {"id": "a1", "name": "MODEL001_Airplane.png"},
        {"id": "a2", "name": "MODEL002_Helicopter.png"},
        {"id": "a3", "name": "unrelated.png"},
    ]
    pattern = _build_pattern("prefix", "MODEL", 3)
    results = _derive_entries_from_assets(assets, pattern, 3)
    assert len(results) == 2
    assert results[0]["code"] == "001"
    assert results[0]["label"] == "Airplane"
    assert results[0]["asset_id"] == "a1"
    assert results[1]["code"] == "002"
    assert results[1]["label"] == "Helicopter"


def test_derive_entries_leading_digits():
    assets = [
        {"id": "a1", "name": "042 Airplane.png"},
        {"id": "a2", "name": "099 Helicopter.png"},
    ]
    pattern = _build_pattern("leading_digits", None, 3)
    results = _derive_entries_from_assets(assets, pattern, 3)
    assert len(results) == 2
    assert results[0]["code"] == "042"
    assert results[0]["label"] == "Airplane"


def test_derive_entries_prefix_matches_exact_digit_count():
    """The prefix pattern matches exactly code_length digits, so MODEL9999 matches 999."""
    assets = [{"id": "a1", "name": "MODEL9999.png"}]
    pattern = _build_pattern("prefix", "MODEL", 3)
    results = _derive_entries_from_assets(assets, pattern, 3)
    assert len(results) == 1
    assert results[0]["code"] == "999"


def test_derive_entries_zero_padded():
    assets = [{"id": "a1", "name": "MODEL7.png"}]
    # This won't match because the pattern expects exactly 3 digits
    pattern = _build_pattern("prefix", "MODEL", 3)
    results = _derive_entries_from_assets(assets, pattern, 3)
    assert len(results) == 0


def test_build_match_report_create():
    derived = [
        {"code": "001", "label": "A", "asset_id": "a1", "asset_name": "001.png"},
        {"code": "002", "label": "B", "asset_id": "a2", "asset_name": "002.png"},
    ]
    report = _build_match_report(derived, {}, "merge")
    assert report["summary"]["will_create"] == 2
    assert report["summary"]["will_update"] == 0


def test_build_match_report_merge_skips_existing():
    derived = [
        {"code": "001", "label": "A", "asset_id": "a1", "asset_name": "001.png"},
    ]
    existing = {"001": {"id": "e1", "code": "001", "asset_id": "old", "label": "Old"}}
    report = _build_match_report(derived, existing, "merge")
    assert report["summary"]["will_create"] == 0
    assert report["summary"]["will_update"] == 0


def test_build_match_report_replace_updates_existing():
    derived = [
        {"code": "001", "label": "A", "asset_id": "a1", "asset_name": "001.png"},
    ]
    existing = {"001": {"id": "e1", "code": "001", "asset_id": "old", "label": "Old"}}
    report = _build_match_report(derived, existing, "replace")
    assert report["summary"]["will_update"] == 1


def test_build_match_report_duplicate_codes():
    derived = [
        {"code": "001", "label": "A", "asset_id": "a1", "asset_name": "file1.png"},
        {"code": "001", "label": "B", "asset_id": "a2", "asset_name": "file2.png"},
    ]
    report = _build_match_report(derived, {}, "merge")
    assert report["summary"]["duplicates"] == 1
    assert report["summary"]["will_create"] == 0


# ---------------------------------------------------------------------------
# Auto-derive API tests
# ---------------------------------------------------------------------------


async def _setup_table_with_tagged_assets(session, code_length=3, num_assets=5, prefix="MODEL"):
    """Helper to create a tag, table, and tagged assets."""
    tag = await create_tag(session, name="aviation")
    table = await create_lookup_table(session, name="Exhibits", code_length=code_length, tag_id=tag.id)
    assets = []
    for i in range(1, num_assets + 1):
        code = str(i).zfill(code_length)
        asset = await create_asset(
            session,
            name=f"{prefix}{code}_Item{i}.png",
            asset_type="image",
            uri=f"{prefix.lower()}{code}.png",
        )
        # Tag the asset
        at = AssetTag(asset_id=asset.id, tag_id=tag.id)
        session.add(at)
        assets.append(asset)
    return tag, table, assets


async def test_auto_derive_preview(client, session):
    _, token = await create_token(session)
    _, table, assets = await _setup_table_with_tagged_assets(session)
    await session.commit()

    resp = await client.post(
        f"/api/lookup-tables/{table.id}/auto-derive-preview",
        json={"preset": "prefix", "prefix": "MODEL"},
        headers=auth_header(token),
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["summary"]["will_create"] == 5
    assert len(data["entries_to_create"]) == 5


async def test_auto_derive_commit(client, session):
    _, token = await create_token(session)
    _, table, assets = await _setup_table_with_tagged_assets(session)
    await session.commit()

    resp = await client.post(
        f"/api/lookup-tables/{table.id}/auto-derive-commit",
        json={"preset": "prefix", "prefix": "MODEL"},
        headers=auth_header(token),
    )
    assert resp.status_code == 200
    assert resp.json()["created"] == 5

    # Verify entries exist
    resp2 = await client.get(
        f"/api/lookup-tables/{table.id}/entries",
        headers=auth_header(token),
    )
    assert resp2.json()["total"] == 5


async def test_auto_derive_merge_skips_existing(client, session):
    _, token = await create_token(session)
    _, table, assets = await _setup_table_with_tagged_assets(session)
    # Pre-create entry for code 001
    await create_lookup_entry(session, table.id, code="001", label="Existing")
    await session.commit()

    resp = await client.post(
        f"/api/lookup-tables/{table.id}/auto-derive-commit",
        json={"preset": "prefix", "prefix": "MODEL", "mode": "merge"},
        headers=auth_header(token),
    )
    assert resp.json()["created"] == 4  # 5 total - 1 existing


async def test_auto_derive_replace_updates_existing(client, session):
    _, token = await create_token(session)
    _, table, assets = await _setup_table_with_tagged_assets(session)
    await create_lookup_entry(session, table.id, code="001", label="Old")
    await session.commit()

    resp = await client.post(
        f"/api/lookup-tables/{table.id}/auto-derive-commit",
        json={"preset": "prefix", "prefix": "MODEL", "mode": "replace"},
        headers=auth_header(token),
    )
    assert resp.json()["created"] == 4
    assert resp.json()["updated"] == 1


async def test_auto_derive_no_tag_error(client, session):
    _, token = await create_token(session)
    table = await create_lookup_table(session, name="No Tag")  # no tag_id
    await session.commit()

    resp = await client.post(
        f"/api/lookup-tables/{table.id}/auto-derive-preview",
        json={"preset": "prefix", "prefix": "X"},
        headers=auth_header(token),
    )
    assert resp.status_code == 400


async def test_auto_derive_missing_prefix(client, session):
    _, token = await create_token(session)
    tag = await create_tag(session)
    table = await create_lookup_table(session, tag_id=tag.id)
    await session.commit()

    resp = await client.post(
        f"/api/lookup-tables/{table.id}/auto-derive-preview",
        json={"preset": "prefix"},  # no prefix provided
        headers=auth_header(token),
    )
    assert resp.status_code == 400


# ---------------------------------------------------------------------------
# CSV import/export API tests
# ---------------------------------------------------------------------------


async def test_csv_export(client, session):
    _, token = await create_token(session)
    table = await create_lookup_table(session)
    asset = await create_asset(session, name="plane.png")
    await create_lookup_entry(session, table.id, code="001", label="Airplane", asset_id=asset.id)
    await create_lookup_entry(session, table.id, code="002", label="Helicopter")
    await session.commit()

    resp = await client.get(
        f"/api/lookup-tables/{table.id}/csv-export",
        headers=auth_header(token),
    )
    assert resp.status_code == 200
    assert "text/csv" in resp.headers["content-type"]
    text = resp.text
    assert "001" in text
    assert "Airplane" in text
    assert "plane.png" in text
    assert "002" in text


async def test_csv_import_preview(client, session):
    _, token = await create_token(session)
    tag = await create_tag(session, name="gallery")
    table = await create_lookup_table(session, tag_id=tag.id)
    asset = await create_asset(session, name="001_Airplane.png")
    at = AssetTag(asset_id=asset.id, tag_id=tag.id)
    session.add(at)
    await session.commit()

    csv_content = "code,label,filename\n001,Airplane,001_Airplane.png\n002,Helicopter,missing.png\n"
    file = io.BytesIO(csv_content.encode("utf-8"))

    resp = await client.post(
        f"/api/lookup-tables/{table.id}/csv-import-preview",
        files={"file": ("entries.csv", file, "text/csv")},
        data={"mode": "merge"},
        headers=auth_header(token),
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["summary"]["will_create"] == 2
    assert len(data["warnings"]["missing_media"]) == 1


async def test_csv_import_commit(client, session):
    _, token = await create_token(session)
    tag = await create_tag(session, name="gallery")
    table = await create_lookup_table(session, tag_id=tag.id)
    asset = await create_asset(session, name="001_Airplane.png")
    at = AssetTag(asset_id=asset.id, tag_id=tag.id)
    session.add(at)
    await session.commit()

    csv_content = "code,label,filename\n001,Airplane,001_Airplane.png\n002,Helicopter,\n"
    file = io.BytesIO(csv_content.encode("utf-8"))

    resp = await client.post(
        f"/api/lookup-tables/{table.id}/csv-import-commit",
        files={"file": ("entries.csv", file, "text/csv")},
        data={"mode": "merge"},
        headers=auth_header(token),
    )
    assert resp.status_code == 200
    assert resp.json()["created"] == 2

    # Verify entries
    resp2 = await client.get(
        f"/api/lookup-tables/{table.id}/entries",
        headers=auth_header(token),
    )
    assert resp2.json()["total"] == 2


async def test_csv_import_replace_mode(client, session):
    _, token = await create_token(session)
    table = await create_lookup_table(session)
    await create_lookup_entry(session, table.id, code="001", label="Old Label")
    await session.commit()

    csv_content = "code,label\n001,New Label\n002,Brand New\n"
    file = io.BytesIO(csv_content.encode("utf-8"))

    resp = await client.post(
        f"/api/lookup-tables/{table.id}/csv-import-commit",
        files={"file": ("entries.csv", file, "text/csv")},
        data={"mode": "replace"},
        headers=auth_header(token),
    )
    assert resp.status_code == 200
    assert resp.json()["updated"] == 1
    assert resp.json()["created"] == 1


async def test_csv_import_no_code_column(client, session):
    _, token = await create_token(session)
    table = await create_lookup_table(session)
    await session.commit()

    csv_content = "label,filename\nAirplane,file.png\n"
    file = io.BytesIO(csv_content.encode("utf-8"))

    resp = await client.post(
        f"/api/lookup-tables/{table.id}/csv-import-preview",
        files={"file": ("bad.csv", file, "text/csv")},
        headers=auth_header(token),
    )
    assert resp.status_code == 400


async def test_csv_import_bom_handling(client, session):
    _, token = await create_token(session)
    table = await create_lookup_table(session)
    await session.commit()

    # UTF-8 BOM prefix
    csv_content = b"\xef\xbb\xbfcode,label\n001,Airplane\n"
    file = io.BytesIO(csv_content)

    resp = await client.post(
        f"/api/lookup-tables/{table.id}/csv-import-commit",
        files={"file": ("bom.csv", file, "text/csv")},
        headers=auth_header(token),
    )
    assert resp.status_code == 200
    assert resp.json()["created"] == 1


async def test_csv_import_duplicate_codes_in_csv(client, session):
    _, token = await create_token(session)
    table = await create_lookup_table(session)
    await session.commit()

    csv_content = "code,label\n001,First\n001,Duplicate\n002,Second\n"
    file = io.BytesIO(csv_content.encode("utf-8"))

    resp = await client.post(
        f"/api/lookup-tables/{table.id}/csv-import-preview",
        files={"file": ("dup.csv", file, "text/csv")},
        headers=auth_header(token),
    )
    assert resp.status_code == 200
    data = resp.json()
    assert len(data["warnings"]["duplicate_codes"]) == 1
    # Only the first occurrence should be counted for create
    assert data["summary"]["will_create"] == 2  # 001 (first) + 002


# ---------------------------------------------------------------------------
# Entry management polish tests
# ---------------------------------------------------------------------------


async def test_entry_search_by_label(client, session):
    _, token = await create_token(session)
    table = await create_lookup_table(session)
    await create_lookup_entry(session, table.id, code="001", label="Airplane")
    await create_lookup_entry(session, table.id, code="002", label="Helicopter")
    await session.commit()

    resp = await client.get(
        f"/api/lookup-tables/{table.id}/entries?search=air",
        headers=auth_header(token),
    )
    assert resp.status_code == 200
    assert resp.json()["total"] == 1
    assert resp.json()["items"][0]["label"] == "Airplane"


async def test_entry_search_by_code(client, session):
    _, token = await create_token(session)
    table = await create_lookup_table(session)
    await create_lookup_entry(session, table.id, code="042", label="Test")
    await create_lookup_entry(session, table.id, code="099", label="Other")
    await session.commit()

    resp = await client.get(
        f"/api/lookup-tables/{table.id}/entries?search=042",
        headers=auth_header(token),
    )
    assert resp.json()["total"] == 1


async def test_entry_filter_has_media(client, session):
    _, token = await create_token(session)
    table = await create_lookup_table(session)
    asset = await create_asset(session)
    await create_lookup_entry(session, table.id, code="001", asset_id=asset.id)
    await create_lookup_entry(session, table.id, code="002")  # no media
    await session.commit()

    resp_true = await client.get(
        f"/api/lookup-tables/{table.id}/entries?has_media=true",
        headers=auth_header(token),
    )
    assert resp_true.json()["total"] == 1

    resp_false = await client.get(
        f"/api/lookup-tables/{table.id}/entries?has_media=false",
        headers=auth_header(token),
    )
    assert resp_false.json()["total"] == 1


async def test_entry_enrichment(client, session):
    _, token = await create_token(session)
    table = await create_lookup_table(session)
    asset = await create_asset(session, name="plane.png")
    await create_lookup_entry(session, table.id, code="001", asset_id=asset.id)
    await session.commit()

    resp = await client.get(
        f"/api/lookup-tables/{table.id}/entries",
        headers=auth_header(token),
    )
    item = resp.json()["items"][0]
    assert item["asset_name"] == "plane.png"


async def test_bulk_delete_entries(client, session):
    _, token = await create_token(session)
    table = await create_lookup_table(session)
    e1 = await create_lookup_entry(session, table.id, code="001")
    e2 = await create_lookup_entry(session, table.id, code="002")
    await create_lookup_entry(session, table.id, code="003")
    await session.commit()

    resp = await client.request(
        "DELETE",
        f"/api/lookup-tables/{table.id}/entries/bulk",
        json={"ids": [e1.id, e2.id]},
        headers=auth_header(token),
    )
    assert resp.status_code == 200
    assert resp.json()["deleted"] == 2

    # Verify one remains
    resp2 = await client.get(
        f"/api/lookup-tables/{table.id}/entries",
        headers=auth_header(token),
    )
    assert resp2.json()["total"] == 1


async def test_bulk_update_entries(client, session):
    _, token = await create_token(session)
    table = await create_lookup_table(session)
    e1 = await create_lookup_entry(session, table.id, code="001")
    e2 = await create_lookup_entry(session, table.id, code="002")
    await session.commit()

    resp = await client.patch(
        f"/api/lookup-tables/{table.id}/entries/bulk",
        json={"ids": [e1.id, e2.id], "is_enabled": False},
        headers=auth_header(token),
    )
    assert resp.status_code == 200
    assert resp.json()["updated"] == 2


async def test_create_entry_fk_validation(client, session):
    _, token = await create_token(session)
    table = await create_lookup_table(session)
    await session.commit()

    resp = await client.post(
        f"/api/lookup-tables/{table.id}/entries",
        json={"code": "001", "asset_id": "nonexistent"},
        headers=auth_header(token),
    )
    assert resp.status_code == 400
    assert "Asset not found" in resp.json()["detail"]


async def test_update_entry_fk_validation(client, session):
    _, token = await create_token(session)
    table = await create_lookup_table(session)
    entry = await create_lookup_entry(session, table.id, code="001")
    await session.commit()

    resp = await client.patch(
        f"/api/lookup-tables/{table.id}/entries/{entry.id}",
        json={"playlist_id": "nonexistent"},
        headers=auth_header(token),
    )
    assert resp.status_code == 400
    assert "Playlist not found" in resp.json()["detail"]
