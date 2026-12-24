"""Menus the kitchen makes for itself: a name in the sidebar and the checklist behind it.

A menu's records are kept in `health_records` under the module `menu-<id>`. A menu is never deleted,
only archived (hidden), because its records are food-safety history and need its name.
"""
from __future__ import annotations

import json
import math
import time

from ..database.db import Database

PREFIX = "menu-"
KINDS = ("check", "number", "text", "date", "datetime-local")   # check: yes / no / not applicable
MAX_MENUS, MAX_ITEMS = 30, 40


class RecordError(ValueError):
    """Bad input. `status` is the HTTP status the API answers with."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def _text(value: str, what: str, longest: int, needed: bool = True) -> str:
    text = " ".join(value.split()).replace("|", "/")   # the UI uses | between its two languages
    if needed and not text:
        raise RecordError(f"{what} is missing")
    if len(text) > longest:
        raise RecordError(f"{what} is longer than {longest} characters")
    return text


def _items(items: list[dict]) -> list[dict]:
    if not 1 <= len(items) <= MAX_ITEMS:
        raise RecordError(f"a checklist needs 1 to {MAX_ITEMS} items")
    out, seen = [], set()
    for i in items:
        label, kind = _text(i["label"], "a checklist item's name", 120), i["kind"]
        if kind not in KINDS:
            raise RecordError(f"item type must be one of {', '.join(KINDS)}")
        if label.casefold() in seen:   # answers are stored under the label
            raise RecordError(f"'{label}' is in the checklist twice")
        seen.add(label.casefold())
        low, high = (i.get("min"), i.get("max")) if kind == "number" else (None, None)
        if any(v is not None and not math.isfinite(v) for v in (low, high)):
            raise RecordError(f"the limits of '{label}' must be numbers")
        if low is not None and high is not None and low > high:
            raise RecordError(f"the lowest value of '{label}' is above its highest")
        out.append({"label": label, "kind": kind, "min": low, "max": high})
    return out


def _dict(r) -> dict:
    return {"id": r["id"], "module": f"{PREFIX}{r['id']}", "name": r["name"], "description": r["description"],
            "icon": r["icon"], "items": json.loads(r["items"]), "archived": bool(r["archived"]),
            "updated_at": r["updated_at"]}


class MenuStore:
    def __init__(self, db: Database) -> None:
        self.db = db

    def list(self) -> list[dict]:
        """Every menu in the order made, archived ones too."""
        return [_dict(r) for r in self.db.query("SELECT * FROM check_menus ORDER BY id")]

    def get(self, menu_id: int) -> dict:
        rows = self.db.query("SELECT * FROM check_menus WHERE id = ?", (menu_id,))
        if not rows:
            raise RecordError("no such menu", 404)
        return _dict(rows[0])

    def takes_records(self, module: str) -> bool:
        return any(m["module"] == module and not m["archived"] for m in self.list())

    def _room_for(self, name: str, menu_id: int | None = None) -> None:
        others = [m for m in self.list() if not m["archived"] and m["id"] != menu_id]
        if any(m["name"].casefold() == name.casefold() for m in others):
            raise RecordError(f"there is already a menu called '{name}'")
        if len(others) >= MAX_MENUS:
            raise RecordError(f"there can be at most {MAX_MENUS} menus")

    def add(self, name: str, description: str, icon: str, items: list[dict]) -> dict:
        name = _text(name, "the menu's name", 60)
        description, icon, clean = _text(description, "the description", 200, False), _text(icon, "the icon", 20), _items(items)
        self._room_for(name)
        now = time.time()
        cur = self.db.execute(
            "INSERT INTO check_menus (name, description, icon, items, archived, created_at, updated_at) VALUES (?, ?, ?, ?, 0, ?, ?)",
            (name, description, icon, json.dumps(clean, ensure_ascii=False), now, now))
        return self.get(int(cur.lastrowid))

    def update(self, menu_id: int, *, name: str, description: str, icon: str, items: list[dict], archived: bool,
               seen: float) -> dict:
        """`seen` is the `updated_at` the caller last read, as for records."""
        name = _text(name, "the menu's name", 60)
        description, icon, clean = _text(description, "the description", 200, False), _text(icon, "the icon", 20), _items(items)
        if not archived:
            self._room_for(name, menu_id)
        cur = self.db.execute(
            "UPDATE check_menus SET name = ?, description = ?, icon = ?, items = ?, archived = ?, updated_at = ? "
            "WHERE id = ? AND updated_at = ?",
            (name, description, icon, json.dumps(clean, ensure_ascii=False), int(archived),
             max(time.time(), seen + 1e-3), menu_id, seen))
        if cur.rowcount == 0:
            self.get(menu_id)
            raise RecordError("someone else changed this menu - close it and open it again", 409)
        return self.get(menu_id)
