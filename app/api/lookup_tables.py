"""CRUD API for lookup tables and entries."""

import json

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.audit import record as audit
from app.auth import require_editor, require_viewer
from app.database import get_session
from app.models import ApiToken, Asset, LookupEntry, LookupTable, Playlist

router = APIRouter()


def _table_to_dict(table: LookupTable, entry_count: int = 0) -> dict:
    return {
        "id": table.id,
        "name": table.name,
        "code_length": table.code_length,
        "tag_id": table.tag_id,
        "item_template": json.loads(table.item_template) if table.item_template else None,
        "entry_count": entry_count,
        "created_at": table.created_at.isoformat() if table.created_at else None,
        "updated_at": table.updated_at.isoformat() if table.updated_at else None,
    }


def _entry_to_dict(entry: LookupEntry) -> dict:
    return {
        "id": entry.id,
        "lookup_table_id": entry.lookup_table_id,
        "code": entry.code,
        "label": entry.label,
        "asset_id": entry.asset_id,
        "playlist_id": entry.playlist_id,
        "is_enabled": entry.is_enabled,
        "created_at": entry.created_at.isoformat() if entry.created_at else None,
    }


# ---------------------------------------------------------------------------
# Lookup Tables CRUD
# ---------------------------------------------------------------------------


@router.get("/lookup-tables")
async def list_lookup_tables(
    _token: ApiToken = Depends(require_viewer),
    session: AsyncSession = Depends(get_session),
):
    result = await session.execute(select(LookupTable).order_by(LookupTable.name))
    tables = result.scalars().all()

    count_q = (
        select(LookupEntry.lookup_table_id, func.count(LookupEntry.id).label("cnt"))
        .group_by(LookupEntry.lookup_table_id)
    )
    count_result = await session.execute(count_q)
    counts = {row.lookup_table_id: row.cnt for row in count_result}

    return [_table_to_dict(t, counts.get(t.id, 0)) for t in tables]


@router.post("/lookup-tables", status_code=201)
async def create_lookup_table(
    body: dict,
    request: Request,
    _token: ApiToken = Depends(require_editor),
    session: AsyncSession = Depends(get_session),
):
    name = body.get("name", "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Name is required")

    code_length = body.get("code_length", 3)
    if code_length not in (2, 3, 4):
        raise HTTPException(status_code=400, detail="code_length must be 2, 3, or 4")

    item_template = body.get("item_template")
    template_str = json.dumps(item_template) if item_template else None

    table = LookupTable(
        name=name,
        code_length=code_length,
        tag_id=body.get("tag_id"),
        item_template=template_str,
    )
    session.add(table)

    await audit(session, action="create", entity_type="lookup_table", entity_id=table.id,
                details={"name": name}, token=_token, request=request)
    await session.commit()
    await session.refresh(table)
    return _table_to_dict(table)


@router.get("/lookup-tables/{table_id}")
async def get_lookup_table(
    table_id: str,
    _token: ApiToken = Depends(require_viewer),
    session: AsyncSession = Depends(get_session),
):
    table = await session.get(LookupTable, table_id)
    if not table:
        raise HTTPException(status_code=404, detail="Lookup table not found")

    count_result = await session.execute(
        select(func.count(LookupEntry.id)).where(LookupEntry.lookup_table_id == table_id)
    )
    entry_count = count_result.scalar() or 0

    return _table_to_dict(table, entry_count)


@router.patch("/lookup-tables/{table_id}")
async def update_lookup_table(
    table_id: str,
    body: dict,
    request: Request,
    _token: ApiToken = Depends(require_editor),
    session: AsyncSession = Depends(get_session),
):
    table = await session.get(LookupTable, table_id)
    if not table:
        raise HTTPException(status_code=404, detail="Lookup table not found")

    changes = {}
    if "name" in body:
        name = body["name"].strip()
        if not name:
            raise HTTPException(status_code=400, detail="Name is required")
        table.name = name
        changes["name"] = name

    if "code_length" in body:
        if body["code_length"] not in (2, 3, 4):
            raise HTTPException(status_code=400, detail="code_length must be 2, 3, or 4")
        table.code_length = body["code_length"]
        changes["code_length"] = body["code_length"]

    if "tag_id" in body:
        table.tag_id = body["tag_id"]
        changes["tag_id"] = body["tag_id"]

    if "item_template" in body:
        table.item_template = json.dumps(body["item_template"]) if body["item_template"] else None
        changes["item_template"] = body["item_template"]

    await audit(session, action="update", entity_type="lookup_table", entity_id=table_id,
                details=changes, token=_token, request=request)
    await session.commit()
    await session.refresh(table)

    count_result = await session.execute(
        select(func.count(LookupEntry.id)).where(LookupEntry.lookup_table_id == table_id)
    )
    entry_count = count_result.scalar() or 0
    return _table_to_dict(table, entry_count)


@router.delete("/lookup-tables/{table_id}")
async def delete_lookup_table(
    table_id: str,
    request: Request,
    _token: ApiToken = Depends(require_editor),
    session: AsyncSession = Depends(get_session),
):
    table = await session.get(LookupTable, table_id)
    if not table:
        raise HTTPException(status_code=404, detail="Lookup table not found")

    await audit(session, action="delete", entity_type="lookup_table", entity_id=table_id,
                details={"name": table.name}, token=_token, request=request)
    await session.delete(table)
    await session.commit()
    return {"ok": True}


# ---------------------------------------------------------------------------
# Lookup Entries CRUD
# ---------------------------------------------------------------------------


def _validate_entry_body(body: dict, code_length: int):
    """Validate entry body fields. Returns (code, label, asset_id, playlist_id, is_enabled)."""
    code = body.get("code", "").strip()
    if not code:
        raise HTTPException(status_code=400, detail="Code is required")
    if len(code) > code_length:
        raise HTTPException(status_code=400, detail=f"Code must be at most {code_length} characters")
    # Left-pad to code_length
    code = code.zfill(code_length)

    asset_id = body.get("asset_id")
    playlist_id = body.get("playlist_id")
    if asset_id and playlist_id:
        raise HTTPException(status_code=400, detail="Entry must have asset_id or playlist_id, not both")

    label = body.get("label")
    is_enabled = body.get("is_enabled", True)
    return code, label, asset_id, playlist_id, is_enabled


@router.get("/lookup-tables/{table_id}/entries")
async def list_entries(
    table_id: str,
    offset: int = 0,
    limit: int = 50,
    _token: ApiToken = Depends(require_viewer),
    session: AsyncSession = Depends(get_session),
):
    table = await session.get(LookupTable, table_id)
    if not table:
        raise HTTPException(status_code=404, detail="Lookup table not found")

    total_result = await session.execute(
        select(func.count(LookupEntry.id)).where(LookupEntry.lookup_table_id == table_id)
    )
    total = total_result.scalar() or 0

    result = await session.execute(
        select(LookupEntry)
        .where(LookupEntry.lookup_table_id == table_id)
        .order_by(LookupEntry.code)
        .offset(offset)
        .limit(limit)
    )
    entries = result.scalars().all()

    return {
        "items": [_entry_to_dict(e) for e in entries],
        "total": total,
        "offset": offset,
        "limit": limit,
    }


@router.post("/lookup-tables/{table_id}/entries", status_code=201)
async def create_entry(
    table_id: str,
    body: dict,
    request: Request,
    _token: ApiToken = Depends(require_editor),
    session: AsyncSession = Depends(get_session),
):
    table = await session.get(LookupTable, table_id)
    if not table:
        raise HTTPException(status_code=404, detail="Lookup table not found")

    code, label, asset_id, playlist_id, is_enabled = _validate_entry_body(body, table.code_length)

    # Check uniqueness
    existing = await session.execute(
        select(LookupEntry).where(
            LookupEntry.lookup_table_id == table_id,
            LookupEntry.code == code,
        )
    )
    if existing.scalars().first():
        raise HTTPException(status_code=409, detail=f"Code '{code}' already exists in this table")

    entry = LookupEntry(
        lookup_table_id=table_id,
        code=code,
        label=label,
        asset_id=asset_id,
        playlist_id=playlist_id,
        is_enabled=is_enabled,
    )
    session.add(entry)

    await audit(session, action="create", entity_type="lookup_entry", entity_id=entry.id,
                details={"table_id": table_id, "code": code}, token=_token, request=request)
    await session.commit()
    await session.refresh(entry)
    return _entry_to_dict(entry)


@router.patch("/lookup-tables/{table_id}/entries/{entry_id}")
async def update_entry(
    table_id: str,
    entry_id: str,
    body: dict,
    request: Request,
    _token: ApiToken = Depends(require_editor),
    session: AsyncSession = Depends(get_session),
):
    entry = await session.get(LookupEntry, entry_id)
    if not entry or entry.lookup_table_id != table_id:
        raise HTTPException(status_code=404, detail="Entry not found")

    table = await session.get(LookupTable, table_id)
    changes = {}

    if "code" in body:
        code = body["code"].strip()
        if not code:
            raise HTTPException(status_code=400, detail="Code is required")
        if len(code) > table.code_length:
            raise HTTPException(status_code=400, detail=f"Code must be at most {table.code_length} characters")
        code = code.zfill(table.code_length)
        # Check uniqueness against other entries
        existing = await session.execute(
            select(LookupEntry).where(
                LookupEntry.lookup_table_id == table_id,
                LookupEntry.code == code,
                LookupEntry.id != entry_id,
            )
        )
        if existing.scalars().first():
            raise HTTPException(status_code=409, detail=f"Code '{code}' already exists in this table")
        entry.code = code
        changes["code"] = code

    if "label" in body:
        entry.label = body["label"]
        changes["label"] = body["label"]

    if "asset_id" in body or "playlist_id" in body:
        new_asset = body.get("asset_id", entry.asset_id)
        new_playlist = body.get("playlist_id", entry.playlist_id)
        if "asset_id" in body:
            new_asset = body["asset_id"]
        if "playlist_id" in body:
            new_playlist = body["playlist_id"]
        if new_asset and new_playlist:
            raise HTTPException(status_code=400, detail="Entry must have asset_id or playlist_id, not both")
        entry.asset_id = new_asset
        entry.playlist_id = new_playlist
        changes["asset_id"] = new_asset
        changes["playlist_id"] = new_playlist

    if "is_enabled" in body:
        entry.is_enabled = body["is_enabled"]
        changes["is_enabled"] = body["is_enabled"]

    await audit(session, action="update", entity_type="lookup_entry", entity_id=entry_id,
                details=changes, token=_token, request=request)
    await session.commit()
    await session.refresh(entry)
    return _entry_to_dict(entry)


@router.delete("/lookup-tables/{table_id}/entries/{entry_id}")
async def delete_entry(
    table_id: str,
    entry_id: str,
    request: Request,
    _token: ApiToken = Depends(require_editor),
    session: AsyncSession = Depends(get_session),
):
    entry = await session.get(LookupEntry, entry_id)
    if not entry or entry.lookup_table_id != table_id:
        raise HTTPException(status_code=404, detail="Entry not found")

    await audit(session, action="delete", entity_type="lookup_entry", entity_id=entry_id,
                details={"table_id": table_id, "code": entry.code}, token=_token, request=request)
    await session.delete(entry)
    await session.commit()
    return {"ok": True}
