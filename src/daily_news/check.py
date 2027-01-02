"""Validate a private configuration directory without opening a database or contacting sources."""

import argparse
import json
from pathlib import Path

from daily_news.collection.config import load_config
from daily_news.curation.selection import validate
from daily_news.group import load_history, load_profile
from daily_news.region import read_region
from daily_news.retrieve import load_policy


def check_policy(path: Path):
    validate(json.loads(path.read_text(encoding="utf-8")))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    directory = parser.parse_args().directory
    loaders = {
        "collector.toml": load_config,
        "evidence.toml": load_policy,
        "profile.json": load_profile,
        "history.json": load_history,
        "region.json": read_region,
    }
    if (directory / "selection.json").exists():
        loaders["selection.json"] = check_policy
    failures = 0
    for name, load in loaders.items():
        try:
            path = directory / name
            if not path.is_file():
                raise ValueError("No such file")
            load(path)
        except (ValueError, OSError, LookupError, TypeError, AttributeError) as error:
            print(f"FAIL {name}: {error}")
            failures += 1
        else:
            print(f"ok   {name}")
    return int(bool(failures))
