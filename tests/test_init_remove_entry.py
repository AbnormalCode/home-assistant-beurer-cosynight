"""Removing a config entry deletes its stored login state."""

from __future__ import annotations

from unittest.mock import MagicMock

from custom_components.beurer_cosynight import async_remove_entry


async def test_remove_entry_deletes_login_state(mock_hass, tmp_path):
    state = tmp_path / ".storage" / "beurer_token"
    state.parent.mkdir()
    state.write_text("{}")
    entry = MagicMock()
    entry.entry_id = "abc"

    await async_remove_entry(mock_hass, entry)

    assert not state.exists()
