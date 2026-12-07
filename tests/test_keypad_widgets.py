"""Tests for keypad widget CRUD endpoints."""

from tests.factories import (
    create_device, create_keypad_widget, create_lookup_table, create_token,
)
from tests.helpers import auth_header


async def test_list_widgets_empty(client, session):
    _, token = await create_token(session)
    await session.commit()
    resp = await client.get("/api/keypad-widgets", headers=auth_header(token))
    assert resp.status_code == 200
    assert resp.json() == []


async def test_create_widget(client, session):
    _, token = await create_token(session)
    device = await create_device(session)
    table = await create_lookup_table(session)
    await session.commit()
    resp = await client.post(
        "/api/keypad-widgets",
        json={
            "name": "Museum Keypad",
            "device_id": device.id,
            "lookup_table_id": table.id,
            "config": {"layout": {"x": 0.6, "y": 0.2, "w": 0.3, "h": 0.6}},
        },
        headers=auth_header(token),
    )
    assert resp.status_code == 201
    data = resp.json()
    assert data["name"] == "Museum Keypad"
    assert data["device_id"] == device.id
    assert data["lookup_table_id"] == table.id
    assert data["config"]["layout"]["x"] == 0.6
    assert data["is_active"] is True


async def test_create_widget_missing_device(client, session):
    _, token = await create_token(session)
    await session.commit()
    resp = await client.post(
        "/api/keypad-widgets",
        json={"name": "Bad"},
        headers=auth_header(token),
    )
    assert resp.status_code == 400


async def test_create_widget_missing_name(client, session):
    _, token = await create_token(session)
    device = await create_device(session)
    await session.commit()
    resp = await client.post(
        "/api/keypad-widgets",
        json={"device_id": device.id},
        headers=auth_header(token),
    )
    assert resp.status_code == 400


async def test_one_widget_per_device(client, session):
    _, token = await create_token(session)
    device = await create_device(session)
    await create_keypad_widget(session, device.id)
    await session.commit()
    resp = await client.post(
        "/api/keypad-widgets",
        json={"name": "Second", "device_id": device.id},
        headers=auth_header(token),
    )
    assert resp.status_code == 409


async def test_get_widget(client, session):
    _, token = await create_token(session)
    device = await create_device(session)
    widget = await create_keypad_widget(session, device.id)
    await session.commit()
    resp = await client.get(
        f"/api/keypad-widgets/{widget.id}", headers=auth_header(token),
    )
    assert resp.status_code == 200
    assert resp.json()["id"] == widget.id


async def test_get_widget_not_found(client, session):
    _, token = await create_token(session)
    await session.commit()
    resp = await client.get(
        "/api/keypad-widgets/nonexistent", headers=auth_header(token),
    )
    assert resp.status_code == 404


async def test_get_widget_by_device(client, session):
    _, token = await create_token(session)
    device = await create_device(session)
    widget = await create_keypad_widget(session, device.id, name="Device Keypad")
    await session.commit()
    resp = await client.get(
        f"/api/keypad-widgets/by-device/{device.id}", headers=auth_header(token),
    )
    assert resp.status_code == 200
    assert resp.json()["name"] == "Device Keypad"


async def test_get_widget_by_device_not_found(client, session):
    _, token = await create_token(session)
    device = await create_device(session)
    await session.commit()
    resp = await client.get(
        f"/api/keypad-widgets/by-device/{device.id}", headers=auth_header(token),
    )
    assert resp.status_code == 404


async def test_update_widget(client, session):
    _, token = await create_token(session)
    device = await create_device(session)
    widget = await create_keypad_widget(session, device.id)
    await session.commit()
    resp = await client.patch(
        f"/api/keypad-widgets/{widget.id}",
        json={"name": "Updated", "is_active": False},
        headers=auth_header(token),
    )
    assert resp.status_code == 200
    assert resp.json()["name"] == "Updated"
    assert resp.json()["is_active"] is False


async def test_update_widget_config(client, session):
    _, token = await create_token(session)
    device = await create_device(session)
    widget = await create_keypad_widget(session, device.id)
    await session.commit()
    new_config = {"theme": {"preset": "museum-dark"}}
    resp = await client.patch(
        f"/api/keypad-widgets/{widget.id}",
        json={"config": new_config},
        headers=auth_header(token),
    )
    assert resp.status_code == 200
    assert resp.json()["config"] == new_config


async def test_delete_widget(client, session):
    _, token = await create_token(session)
    device = await create_device(session)
    widget = await create_keypad_widget(session, device.id)
    await session.commit()
    resp = await client.delete(
        f"/api/keypad-widgets/{widget.id}", headers=auth_header(token),
    )
    assert resp.status_code == 200
    # Verify gone
    resp2 = await client.get(
        f"/api/keypad-widgets/{widget.id}", headers=auth_header(token),
    )
    assert resp2.status_code == 404
