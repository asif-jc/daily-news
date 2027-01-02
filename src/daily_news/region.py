"""One region per runtime directory, shared by scheduling, curation and rendering."""

import json
import os
import re
from pathlib import Path
from zoneinfo import ZoneInfo


def read_region(path: Path) -> tuple[str, str, ZoneInfo]:
    settings = {"name": "New Zealand", "code": "NZ", "timezone": "Pacific/Auckland"}
    if path.exists():
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or raw.keys() != settings.keys():
            raise ValueError("region.json needs name, code and timezone")
        settings = raw
    name, code = settings["name"], settings["code"]
    if not isinstance(name, str) or not name.strip() or not isinstance(code, str) or not re.fullmatch("[A-Z]{2}", code):
        raise ValueError("Use a place name and a two-letter uppercase country code")
    return name.strip(), code, ZoneInfo(os.getenv("NEWS_TIMEZONE") or settings["timezone"])


REGION, CODE, HOME_ZONE = read_region(Path(".local/region.json"))


def is_local(places):
    return any(place.casefold() in {CODE.casefold(), REGION.casefold()} for place in places)
