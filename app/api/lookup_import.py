"""Auto-derive and CSV import/export for lookup table entries."""

import csv
import io
import re

from fastapi import APIRouter, Depends, Form, HTTPException, Request, UploadFile, File
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import record as audit
from app.auth import require_editor, require_viewer
from app.database import get_session
from app.models import ApiToken, Asset, AssetTag, LookupEntry, LookupTable

router = APIRouter()

# Preset regex patterns for code extraction from filenames
PATTERN_PRESETS = {
    "prefix": None,  # built dynamically from user-supplied prefix
    "leading_digits": r"^(\d{%d})\b",
    "trailing_digits": r"\b(\d{%d})\.\w+$",
}


# ---------------------------------------------------------------------------
# Pure functions (unit-testable)
# ---------------------------------------------------------------------------


def _derive_entries_from_assets(
    assets: list[dict],
    pattern: str,
    code_length: int,
) -> list[dict]:
    """Extract codes from asset filenames using a regex pattern.

    Each asset dict must have 'id', 'name'.
    Returns list of {'code', 'label', 'asset_id', 'asset_name'}.
    """
    try:
        compiled = re.compile(pattern)
    except re.error:
        raise ValueError(f"Invalid regex pattern: {pattern}")

    results = []
    for asset in assets:
        name = asset["name"]
        stem = name.rsplit(".", 1)[0] if "." in name else name
        match = compiled.search(stem)
        if not match:
            continue

        raw_code = match.group(1)
        # Validate code is digits only and within length
        if not raw_code.isdigit():
            continue
        code = raw_code.zfill(code_length)
        if len(code) > code_length:
            continue

        # Derive label from remainder of stem after removing the matched portion
        label = stem[:match.start()] + stem[match.end():]
        # Clean up label: strip separators, whitespace
        label = re.sub(r"^[\s_\-]+|[\s_\-]+$", "", label)
        label = label.replace("_", " ").strip() or None

        results.append({
            "code": code,
            "label": label,
            "asset_id": asset["id"],
            "asset_name": name,
        })
    return results


def _build_match_report(
    derived: list[dict],
    existing_entries: dict[str, dict],
    mode: str = "merge",
) -> dict:
    """Classify derived entries into create/update/skip/warning buckets.

    existing_entries: {code: {"id", "code", "asset_id", ...}}
    mode: "merge" (skip existing codes) or "replace" (update existing codes)
    """
    entries_to_create = []
    entries_to_update = []
    seen_codes: dict[str, list[dict]] = {}
    warnings: dict[str, list] = {
        "duplicate_codes": [],
        "unused_media": [],
    }

    # Group derived by code to detect duplicates
    for entry in derived:
        seen_codes.setdefault(entry["code"], []).append(entry)

    for code, candidates in seen_codes.items():
        if len(candidates) > 1:
            warnings["duplicate_codes"].append({
                "code": code,
                "count": len(candidates),
                "asset_names": [c["asset_name"] for c in candidates],
            })
            continue  # Skip ambiguous codes

        entry = candidates[0]
        if code in existing_entries:
            if mode == "replace":
                entries_to_update.append({
                    "code": code,
                    "label": entry["label"],
                    "asset_id": entry["asset_id"],
                    "asset_name": entry["asset_name"],
                    "existing_entry_id": existing_entries[code]["id"],
                })
            # In merge mode, existing codes are left alone
        else:
            entries_to_create.append(entry)

    will_create = len(entries_to_create)
    will_update = len(entries_to_update)
    duplicate_count = sum(len(c) for c in seen_codes.values() if len(c) > 1)

    return {
        "entries_to_create": entries_to_create,
        "entries_to_update": entries_to_update,
        "warnings": warnings,
        "summary": {
            "total_assets_scanned": len(derived) + duplicate_count,
            "matched": len(derived),
            "will_create": will_create,
            "will_update": will_update,
            "duplicates": len(warnings["duplicate_codes"]),
        },
    }


def _build_pattern(preset: str, prefix: str | None, code_length: int) -> str:
    """Build a regex pattern from a preset name and optional prefix."""
    if preset == "prefix":
        if not prefix:
            raise ValueError("prefix is required for the 'prefix' preset")
        # Escape the prefix for regex safety
        escaped = re.escape(prefix)
        return rf"{escaped}(\d{{{code_length}}})"
    elif preset == "leading_digits":
        return rf"^(\d{{{code_length}}})\b"
    elif preset == "trailing_digits":
        return rf"\b(\d{{{code_length}}})\.\w+$"
    else:
        raise ValueError(f"Unknown preset: {preset}")


# ---------------------------------------------------------------------------
# Auto-derive endpoints
# ---------------------------------------------------------------------------


async def _get_table_or_404(table_id: str, session: AsyncSession) -> LookupTable:
    table = await session.get(LookupTable, table_id)
    if not table:
        raise HTTPException(status_code=404, detail="Lookup table not found")
    return table


async def _get_tagged_assets(tag_id: str, session: AsyncSession) -> list[dict]:
    """Fetch all assets that have the given tag."""
    result = await session.execute(
        select(Asset.id, Asset.name, Asset.thumbnail_path)
        .join(AssetTag)
        .where(AssetTag.tag_id == tag_id)
        .order_by(Asset.name)
    )
    return [{"id": row.id, "name": row.name, "thumbnail_path": row.thumbnail_path} for row in result]


async def _get_existing_entries(table_id: str, session: AsyncSession) -> dict[str, dict]:
    """Fetch existing entries for a table, keyed by code."""
    result = await session.execute(
        select(LookupEntry).where(LookupEntry.lookup_table_id == table_id)
    )
    entries = result.scalars().all()
    return {
        e.code: {"id": e.id, "code": e.code, "asset_id": e.asset_id, "label": e.label}
        for e in entries
    }


@router.post("/lookup-tables/{table_id}/auto-derive-preview")
async def auto_derive_preview(
    table_id: str,
    body: dict,
    _token: ApiToken = Depends(require_editor),
    session: AsyncSession = Depends(get_session),
):
    """Preview auto-derived entries from asset filenames.

    Body: {preset: "prefix"|"leading_digits"|"trailing_digits", prefix: "MODEL"}
    """
    table = await _get_table_or_404(table_id, session)
    if not table.tag_id:
        raise HTTPException(status_code=400, detail="Table must have a tag_id for auto-derive")

    preset = body.get("preset", "prefix")
    prefix = body.get("prefix")
    mode = body.get("mode", "merge")
    if mode not in ("merge", "replace"):
        raise HTTPException(status_code=400, detail="mode must be 'merge' or 'replace'")

    try:
        pattern = _build_pattern(preset, prefix, table.code_length)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    assets = await _get_tagged_assets(table.tag_id, session)
    existing = await _get_existing_entries(table_id, session)

    derived = _derive_entries_from_assets(
        assets, pattern, table.code_length,
    )
    report = _build_match_report(derived, existing, mode)
    return report


@router.post("/lookup-tables/{table_id}/auto-derive-commit")
async def auto_derive_commit(
    table_id: str,
    body: dict,
    request: Request,
    _token: ApiToken = Depends(require_editor),
    session: AsyncSession = Depends(get_session),
):
    """Re-validate and apply auto-derived entries."""
    table = await _get_table_or_404(table_id, session)
    if not table.tag_id:
        raise HTTPException(status_code=400, detail="Table must have a tag_id for auto-derive")

    preset = body.get("preset", "prefix")
    prefix = body.get("prefix")
    mode = body.get("mode", "merge")
    if mode not in ("merge", "replace"):
        raise HTTPException(status_code=400, detail="mode must be 'merge' or 'replace'")

    try:
        pattern = _build_pattern(preset, prefix, table.code_length)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    assets = await _get_tagged_assets(table.tag_id, session)
    existing = await _get_existing_entries(table_id, session)

    derived = _derive_entries_from_assets(assets, pattern, table.code_length)
    report = _build_match_report(derived, existing, mode)

    created = 0
    updated = 0

    for entry_data in report["entries_to_create"]:
        entry = LookupEntry(
            lookup_table_id=table_id,
            code=entry_data["code"],
            label=entry_data["label"],
            asset_id=entry_data["asset_id"],
            is_enabled=True,
        )
        session.add(entry)
        created += 1

    for entry_data in report["entries_to_update"]:
        existing_entry = await session.get(LookupEntry, entry_data["existing_entry_id"])
        if existing_entry:
            existing_entry.label = entry_data["label"]
            existing_entry.asset_id = entry_data["asset_id"]
            updated += 1

    await audit(session, action="auto_derive", entity_type="lookup_table", entity_id=table_id,
                details={"created": created, "updated": updated, "mode": mode},
                token=_token, request=request)
    await session.commit()
    return {"created": created, "updated": updated}


# ---------------------------------------------------------------------------
# CSV import/export
# ---------------------------------------------------------------------------


@router.post("/lookup-tables/{table_id}/csv-import-preview")
async def csv_import_preview(
    table_id: str,
    file: UploadFile = File(...),
    mode: str = Form("merge"),
    _token: ApiToken = Depends(require_editor),
    session: AsyncSession = Depends(get_session),
):
    """Parse a CSV and preview what would be imported.

    CSV columns: code, label, filename (optional)
    filename is matched against Asset.name within the table's tag scope.
    """
    table = await _get_table_or_404(table_id, session)
    if mode not in ("merge", "replace"):
        raise HTTPException(status_code=400, detail="mode must be 'merge' or 'replace'")

    raw = await file.read()
    # Handle BOM
    text = raw.decode("utf-8-sig")

    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames or "code" not in reader.fieldnames:
        raise HTTPException(status_code=400, detail="CSV must have a 'code' column")

    # Build asset name lookup within tag scope
    asset_by_name: dict[str, str] = {}  # filename -> asset_id
    if table.tag_id:
        assets = await _get_tagged_assets(table.tag_id, session)
        for a in assets:
            asset_by_name[a["name"]] = a["id"]

    existing = await _get_existing_entries(table_id, session)

    entries_to_create = []
    entries_to_update = []
    warnings: dict[str, list] = {
        "missing_media": [],
        "duplicate_codes": [],
    }
    seen_codes: dict[str, int] = {}
    row_count = 0

    for row in reader:
        row_count += 1
        if row_count > 10000:
            raise HTTPException(status_code=400, detail="CSV exceeds 10,000 row limit")

        code_raw = (row.get("code") or "").strip()
        if not code_raw:
            continue
        code = code_raw.zfill(table.code_length)
        if len(code) > table.code_length:
            continue

        label = (row.get("label") or "").strip() or None
        filename = (row.get("filename") or "").strip()

        asset_id = None
        if filename:
            asset_id = asset_by_name.get(filename)
            if not asset_id:
                warnings["missing_media"].append({
                    "code": code,
                    "filename": filename,
                })

        # Track duplicate codes in CSV
        if code in seen_codes:
            seen_codes[code] += 1
            continue
        seen_codes[code] = 1

        entry_data = {
            "code": code,
            "label": label,
            "asset_id": asset_id,
            "filename": filename,
        }

        if code in existing:
            if mode == "replace":
                entry_data["existing_entry_id"] = existing[code]["id"]
                entries_to_update.append(entry_data)
        else:
            entries_to_create.append(entry_data)

    # Collect duplicate code warnings
    for code, count in seen_codes.items():
        if count > 1:
            warnings["duplicate_codes"].append({"code": code, "count": count})

    return {
        "entries_to_create": entries_to_create,
        "entries_to_update": entries_to_update,
        "warnings": warnings,
        "summary": {
            "total_rows": row_count,
            "will_create": len(entries_to_create),
            "will_update": len(entries_to_update),
            "missing_media": len(warnings["missing_media"]),
            "duplicates": len(warnings["duplicate_codes"]),
        },
    }


@router.post("/lookup-tables/{table_id}/csv-import-commit")
async def csv_import_commit(
    table_id: str,
    request: Request,
    file: UploadFile = File(...),
    mode: str = Form("merge"),
    _token: ApiToken = Depends(require_editor),
    session: AsyncSession = Depends(get_session),
):
    """Re-validate CSV and apply import."""
    table = await _get_table_or_404(table_id, session)
    if mode not in ("merge", "replace"):
        raise HTTPException(status_code=400, detail="mode must be 'merge' or 'replace'")

    raw = await file.read()
    text = raw.decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text))

    if not reader.fieldnames or "code" not in reader.fieldnames:
        raise HTTPException(status_code=400, detail="CSV must have a 'code' column")

    asset_by_name: dict[str, str] = {}
    if table.tag_id:
        assets = await _get_tagged_assets(table.tag_id, session)
        for a in assets:
            asset_by_name[a["name"]] = a["id"]

    existing = await _get_existing_entries(table_id, session)
    seen_codes: set[str] = set()
    created = 0
    updated = 0
    row_count = 0

    for row in reader:
        row_count += 1
        if row_count > 10000:
            break

        code_raw = (row.get("code") or "").strip()
        if not code_raw:
            continue
        code = code_raw.zfill(table.code_length)
        if len(code) > table.code_length:
            continue
        if code in seen_codes:
            continue
        seen_codes.add(code)

        label = (row.get("label") or "").strip() or None
        filename = (row.get("filename") or "").strip()
        asset_id = asset_by_name.get(filename) if filename else None

        if code in existing:
            if mode == "replace":
                entry = await session.get(LookupEntry, existing[code]["id"])
                if entry:
                    entry.label = label
                    entry.asset_id = asset_id
                    updated += 1
        else:
            entry = LookupEntry(
                lookup_table_id=table_id,
                code=code,
                label=label,
                asset_id=asset_id,
                is_enabled=True,
            )
            session.add(entry)
            created += 1

    await audit(session, action="csv_import", entity_type="lookup_table", entity_id=table_id,
                details={"created": created, "updated": updated, "mode": mode},
                token=_token, request=request)
    await session.commit()
    return {"created": created, "updated": updated}


@router.get("/lookup-tables/{table_id}/csv-export")
async def csv_export(
    table_id: str,
    _token: ApiToken = Depends(require_viewer),
    session: AsyncSession = Depends(get_session),
):
    """Export lookup table entries as CSV."""
    table = await _get_table_or_404(table_id, session)

    result = await session.execute(
        select(
            LookupEntry.code,
            LookupEntry.label,
            Asset.name.label("filename"),
        )
        .outerjoin(Asset, LookupEntry.asset_id == Asset.id)
        .where(LookupEntry.lookup_table_id == table_id)
        .order_by(LookupEntry.code)
    )
    rows = result.all()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["code", "label", "filename"])
    for row in rows:
        writer.writerow([row.code, row.label or "", row.filename or ""])

    csv_bytes = output.getvalue().encode("utf-8")
    safe_name = re.sub(r"[^\w\-]", "_", table.name)
    return StreamingResponse(
        io.BytesIO(csv_bytes),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{safe_name}_entries.csv"'},
    )
