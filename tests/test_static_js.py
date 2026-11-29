"""Die Oberfläche teilt sich einen globalen Namensraum über alle app-*.js – doppelte Funktionsnamen überschreiben
sich still (die zuletzt geladene Datei gewinnt). Das soll gar nicht erst passieren."""

import re
from collections import Counter
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "immich_pflege" / "web" / "static"


def test_no_duplicate_global_functions():
    names = Counter()
    where: dict[str, list[str]] = {}
    for js in sorted(STATIC.glob("app-*.js")):
        for name in re.findall(r"^(?:async\s+)?function\s+([A-Za-z0-9_$]+)", js.read_text(encoding="utf-8"), re.M):
            names[name] += 1
            where.setdefault(name, []).append(js.name)
    dupes = {n: where[n] for n, c in names.items() if c > 1}
    assert not dupes, f"doppelte Funktionen: {dupes}"
