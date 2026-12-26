"""Paused-chain display hold: mark chains whose automated checks are paused.

Apply in run_sync.py right before output_payload is built:

    from core.paused import apply_paused_store_status   # new file, see this module
    store_health = apply_paused_store_status(store_health)
"""
import json
from pathlib import Path
from typing import Any

HOLD_PATH = Path(__file__).resolve().parent.parent / "overrides" / "eligibility-hold.json"


def paused_stores(hold_path: Path = HOLD_PATH) -> set[str]:
    try:
        data = json.loads(Path(hold_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    names = {str(x).strip().lower() for x in (data.get("paused_stores") or [])}
    for rule in data.get("rules") or []:
        store = str(rule.get("store") or "").strip().lower()
        if store and not rule.get("importer_status") and not rule.get("unless_url_in"):
            names.add(store)
    return names


def apply_paused_store_status(store_health: list[dict[str, Any]], hold_path: Path = HOLD_PATH) -> list[dict[str, Any]]:
    paused = paused_stores(hold_path)
    if not paused:
        return store_health
    out = []
    for entry in store_health:
        sid = str(entry.get("store_id") or "").strip().lower()
        sid = sid[len("sheet_"):] if sid.startswith("sheet_") else sid
        if sid in paused:
            entry = dict(entry)
            # "stale" is the status the site already renders as an amber "not fresh" pill,
            # so the hold needs no frontend change; the label states the reason.
            entry["status"] = "stale"
            entry["status_label"] = "מושהה — לא נבדק לאחרונה"
            entry["message"] = "הרשת מושהית: ההשוואה האחרונה אינה עדכנית"
            # A paused chain was not checked now; drop the timestamp so the pill cannot
            # read as a fresh check.
            entry["last_ok_at"] = ""
        out.append(entry)
    return out
