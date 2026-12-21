"""Date reminders from config.yaml: things that expire or should be renewed (tokens, keys, licences).

reminders:
  - { name: GitHub token, date: 2027-12-01, days: 30, note: "fine-grained, read-only" }

Pure functions. A date that can't be read is reported instead of ignored, so a typo doesn't go unnoticed."""

from __future__ import annotations

import datetime as dt

LEAD_DAYS = 30


def _date(v: object) -> dt.date | None:
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    try:
        return dt.date.fromisoformat(str(v).strip())
    except ValueError:
        return None


def load(raw: object, today: dt.date) -> list[dict]:
    """[{name, date, days_left, lead, note}], soonest first; date and days_left are None when unreadable."""
    out = []
    for r in raw if isinstance(raw, list) else []:
        if not isinstance(r, dict) or not r.get("name"):
            continue
        day, lead = _date(r.get("date")), r.get("days")
        out.append({"name": str(r["name"])[:80], "date": day.isoformat() if day else None,
                    "days_left": (day - today).days if day else None,
                    "lead": lead if isinstance(lead, int) and not isinstance(lead, bool) and lead >= 0 else LEAD_DAYS,
                    "note": str(r.get("note") or "")[:200]})
    return sorted(out, key=lambda x: (x["days_left"] is not None, x["days_left"] or 0, x["name"]))


def alerts(items: list[dict]) -> list[tuple[str, str]]:
    """(text, stable key) for everything that is due within its lead time, overdue or unreadable."""
    out = []
    for r in items:
        left, key = r["days_left"], f"{r['name']}:{r['date']}"
        if left is None:
            out.append((f"{r['name']}: can't read its date in config.yaml (use YYYY-MM-DD)", key))
        elif left <= r["lead"]:
            days = f"{abs(left)} day{'' if abs(left) == 1 else 's'}"
            when = "is due today" if left == 0 else f"is due in {days}" if left > 0 else f"was due {days} ago"
            out.append((f"{r['name']} {when} ({r['date']})", key))
    return out
