"""The eleven roles and the job kinds each one owns."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

SEED = Path(__file__).parent / "seed"


@lru_cache(maxsize=1)
def load() -> dict:
    return json.loads((SEED / "roles.json").read_text(encoding="utf-8"))


def all_roles() -> list:
    return load()["roles"]


def system(role_id: str) -> str:
    for r in all_roles():
        if r["id"] == role_id:
            return "You are the %s. %s\n\n%s" % (
                r["name"], r["prompt"], load()["shared_rules"])
    raise KeyError(role_id)


def owner(kind: str) -> str:
    for r in all_roles():
        if kind in r["owns"]:
            return r["id"]
    return ""
