"""Keeps the bot's menu in sync with the website's menu API.

On start and every few minutes the bot downloads the website menu. The last good copy is saved
to menu_snapshot.json, so the bot still has a menu if the website is unreachable.
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
from pathlib import Path

import httpx

from menu import Menu, Restaurant, build_menu, load_menu_file

log = logging.getLogger(__name__)


class MenuSource:
    def __init__(self, restaurant: Restaurant, snapshot_path: Path) -> None:
        self.restaurant = restaurant
        self.snapshot_path = snapshot_path
        self.menu: Menu = load_menu_file(restaurant, snapshot_path)
        self._last_raw: str | None = None

    async def refresh(self) -> bool:
        """Fetch the live menu. Returns True if the menu changed."""
        if not self.restaurant.menu_api:
            return False
        try:
            async with httpx.AsyncClient(timeout=15, follow_redirects=True) as client:
                r = await client.get(self.restaurant.menu_api, headers={"Accept": "application/json"})
                r.raise_for_status()
                data = r.json()
            if not isinstance(data, dict):
                raise ValueError("the menu API did not return a JSON object")
            menu = build_menu(self.restaurant, data)
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as e:
            log.warning("Menu refresh failed (%s); keeping the current menu", e)
            return False
        if not menu.items:
            log.warning("Website returned an empty menu; keeping the current menu")
            return False
        raw = json.dumps(data, sort_keys=True, ensure_ascii=False)
        if raw == self._last_raw:
            return False
        self._last_raw = raw
        self.menu = menu
        self._save_snapshot(data)
        log.info("Menu updated from website: %d categories, %d items", len(menu.categories), len(menu.items))
        return True

    def _save_snapshot(self, data: dict) -> None:
        """Write to a temp file, then swap it in, so a crash mid-write never leaves a broken snapshot."""
        folder = self.snapshot_path.parent
        try:
            fd, tmp = tempfile.mkstemp(prefix=".menu-", suffix=".json", dir=folder)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=1)
                os.replace(tmp, self.snapshot_path)
            except BaseException:
                os.unlink(tmp)
                raise
        except OSError as e:
            log.warning("Could not save menu snapshot: %s", e)
