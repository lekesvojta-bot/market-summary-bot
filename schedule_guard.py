"""Rozhodne, jestli má záložní běh z rozvrhu GitHubu něco dělat.

Bota spouští na čas externí časovač (viz CASOVAC.md). Rozvrh GitHubu je jen
záloha: chodí i o hodiny později a bez kontroly by poslal přehled podruhé.
Běh má smysl, jen když od posledního plánovaného času žádný přehled nevznikl.
"""

import json
import os
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

PRAGUE = ZoneInfo("Europe/Prague")
# Stejné časy musí být v externím časovači a v market-summary.yml.
SLOTS = (time(15, 0), time(22, 30))
# Přehled spuštěný ručně těsně před plánovaným časem se počítá za něj.
EARLY = timedelta(minutes=15)

LATEST_FILE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "docs", "data", "latest.json"
)


def last_slot(now):
    """Poslední plánovaný čas před `now` (jen pondělí až pátek)."""
    today = now.astimezone(PRAGUE).date()
    slots = [
        datetime.combine(today - timedelta(days=days), slot, tzinfo=PRAGUE)
        for days in range(4)
        for slot in SLOTS
        if (today - timedelta(days=days)).weekday() < 5
    ]
    # Porovnává se v UTC, aby výsledek nezkreslil přechod na letní čas.
    return max(slot.astimezone(timezone.utc) for slot in slots if slot <= now)


def is_run_needed(now, last_run):
    return last_run is None or last_run < last_slot(now) - EARLY


def main():
    last_run = None
    if os.path.exists(LATEST_FILE):
        with open(LATEST_FILE, encoding="utf-8") as f:
            last_run = datetime.fromisoformat(json.load(f)["timestamp"])
    needed = is_run_needed(datetime.now(timezone.utc), last_run)
    print(f"Poslední přehled: {last_run}, běh je potřeba: {needed}")
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as f:
            f.write(f"run={'true' if needed else 'false'}\n")


if __name__ == "__main__":
    main()
