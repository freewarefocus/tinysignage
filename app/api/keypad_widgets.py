"""CRUD API for keypad widgets."""

import json

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import record as audit
from app.auth import require_editor, require_viewer
from app.database import get_session
from app.models import ApiToken, KeypadWidget

router = APIRouter()


def _widget_to_dict(widget: KeypadWidget) -> dict:
    return {
        "id": widget.id,
        "device_id": widget.device_id,
        "name": widget.name,
        "lookup_table_id": widget.lookup_table_id,
        "config": json.loads(widget.config) if widget.config else None,
        "is_active": widget.is_active,
        "created_at": widget.created_at.isoformat() if widget.created_at else None,
        "updated_at": widget.updated_at.isoformat() if widget.updated_at else None,
    }


@router.get("/keypad-widgets")
async def list_keypad_widgets(
    _token: ApiToken = Depends(require_viewer),
    session: AsyncSession = Depends(get_session),
):
    result = await session.execute(select(KeypadWidget).order_by(KeypadWidget.name))
    return [_widget_to_dict(w) for w in result.scalars().all()]


@router.post("/keypad-widgets", status_code=201)
async def create_keypad_widget(
    body: dict,
    request: Request,
    _token: ApiToken = Depends(require_editor),
    session: AsyncSession = Depends(get_session),
):
    device_id = body.get("device_id")
    if not device_id:
        raise HTTPException(status_code=400, detail="device_id is required")

    name = body.get("name", "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Name is required")

    # One widget per device
    existing = await session.execute(
        select(KeypadWidget).where(KeypadWidget.device_id == device_id)
    )
    if existing.scalars().first():
        raise HTTPException(status_code=409, detail="Device already has a keypad widget")

    config = body.get("config")
    config_str = json.dumps(config) if config else None

    widget = KeypadWidget(
        device_id=device_id,
        name=name,
        lookup_table_id=body.get("lookup_table_id"),
        config=config_str,
        is_active=body.get("is_active", True),
    )
    session.add(widget)

    await audit(session, action="create", entity_type="keypad_widget", entity_id=widget.id,
                details={"name": name, "device_id": device_id}, token=_token, request=request)
    await session.commit()
    await session.refresh(widget)
    return _widget_to_dict(widget)


@router.get("/keypad-widgets/{widget_id}")
async def get_keypad_widget(
    widget_id: str,
    _token: ApiToken = Depends(require_viewer),
    session: AsyncSession = Depends(get_session),
):
    widget = await session.get(KeypadWidget, widget_id)
    if not widget:
        raise HTTPException(status_code=404, detail="Keypad widget not found")
    return _widget_to_dict(widget)


@router.get("/keypad-widgets/by-device/{device_id}")
async def get_keypad_widget_by_device(
    device_id: str,
    _token: ApiToken = Depends(require_viewer),
    session: AsyncSession = Depends(get_session),
):
    result = await session.execute(
        select(KeypadWidget).where(KeypadWidget.device_id == device_id)
    )
    widget = result.scalars().first()
    if not widget:
        raise HTTPException(status_code=404, detail="No keypad widget for this device")
    return _widget_to_dict(widget)


@router.patch("/keypad-widgets/{widget_id}")
async def update_keypad_widget(
    widget_id: str,
    body: dict,
    request: Request,
    _token: ApiToken = Depends(require_editor),
    session: AsyncSession = Depends(get_session),
):
    widget = await session.get(KeypadWidget, widget_id)
    if not widget:
        raise HTTPException(status_code=404, detail="Keypad widget not found")

    changes = {}
    if "name" in body:
        name = body["name"].strip()
        if not name:
            raise HTTPException(status_code=400, detail="Name is required")
        widget.name = name
        changes["name"] = name

    if "lookup_table_id" in body:
        widget.lookup_table_id = body["lookup_table_id"]
        changes["lookup_table_id"] = body["lookup_table_id"]

    if "config" in body:
        widget.config = json.dumps(body["config"]) if body["config"] else None
        changes["config"] = body["config"]

    if "is_active" in body:
        widget.is_active = body["is_active"]
        changes["is_active"] = body["is_active"]

    await audit(session, action="update", entity_type="keypad_widget", entity_id=widget_id,
                details=changes, token=_token, request=request)
    await session.commit()
    await session.refresh(widget)
    return _widget_to_dict(widget)


@router.delete("/keypad-widgets/{widget_id}")
async def delete_keypad_widget(
    widget_id: str,
    request: Request,
    _token: ApiToken = Depends(require_editor),
    session: AsyncSession = Depends(get_session),
):
    widget = await session.get(KeypadWidget, widget_id)
    if not widget:
        raise HTTPException(status_code=404, detail="Keypad widget not found")

    await audit(session, action="delete", entity_type="keypad_widget", entity_id=widget_id,
                details={"name": widget.name, "device_id": widget.device_id},
                token=_token, request=request)
    await session.delete(widget)
    await session.commit()
    return {"ok": True}
