"""One way to load the card per run: a resource, or the extra module hook as the fallback."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

pytest.importorskip("homeassistant")

from custom_components.amazfit_helio_ble import frontend as fe  # noqa: E402


def _hass(entries: list[str] | None = None) -> SimpleNamespace:
    async def executor(func, *args):
        return func(*args)

    return SimpleNamespace(
        data={},
        http=SimpleNamespace(async_register_static_paths=AsyncMock()),
        async_add_executor_job=executor,
        config_entries=SimpleNamespace(
            async_entries=lambda domain, **kwargs: [SimpleNamespace(entry_id=e) for e in (entries or [])]
        ),
    )


@pytest.fixture
def hooks(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    extra = MagicMock()
    monkeypatch.setattr(fe, "add_extra_js_url", extra)
    monkeypatch.setattr(fe, "async_get_integration", AsyncMock(return_value=SimpleNamespace(version="9.9.9")))
    removed = AsyncMock()
    monkeypatch.setattr(fe, "async_remove_resource", removed)
    return SimpleNamespace(extra=extra, removed=removed, set=lambda f: monkeypatch.setattr(fe, "async_use_resource", f))


def test_resource_mode_never_uses_the_hook(hooks: SimpleNamespace) -> None:
    hooks.set(AsyncMock(return_value=True))
    hass = _hass()
    asyncio.run(fe.async_register_card(hass))
    asyncio.run(fe.async_register_card(hass))
    hooks.extra.assert_not_called()
    assert hass.data[fe.DATA_CARD_REGISTERED] == "resource"
    assert hass.data[fe.DATA_CARD_URL].startswith(fe.CARD_URL + "?v=9.9.9-")


def test_yaml_mode_falls_back_once(hooks: SimpleNamespace) -> None:
    use = AsyncMock(return_value=False)
    hooks.set(use)
    hass = _hass()
    asyncio.run(fe.async_register_card(hass))
    asyncio.run(fe.async_register_card(hass))
    hooks.extra.assert_called_once()
    assert use.await_count == 1


def test_a_failing_resource_store_falls_back(hooks: SimpleNamespace) -> None:
    hooks.set(AsyncMock(side_effect=RuntimeError("store locked")))
    asyncio.run(fe.async_register_card(_hass()))
    hooks.extra.assert_called_once()


def test_resource_then_failure_does_not_load_twice(hooks: SimpleNamespace) -> None:
    use = AsyncMock(side_effect=[True, RuntimeError("store locked")])
    hooks.set(use)
    hass = _hass()
    asyncio.run(fe.async_register_card(hass))
    asyncio.run(fe.async_register_card(hass))
    hooks.extra.assert_not_called()


def test_unregister_only_with_the_last_strap(hooks: SimpleNamespace) -> None:
    hass = _hass(["a", "b"])
    asyncio.run(fe.async_unregister_card(hass, "a"))
    hooks.removed.assert_not_awaited()
    hass = _hass(["a"])
    asyncio.run(fe.async_unregister_card(hass, "a"))
    hooks.removed.assert_awaited_once()
