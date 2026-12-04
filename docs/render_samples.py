"""Render sample emails from made-up data: no database, no LLM, nothing sent.

    python docs/render_samples.py

Writes docs/samples/: one user, one manager and one director (manager of managers) email,
plus the CSV a run produces. Every name and figure here is invented.
"""

from __future__ import annotations

import random
from pathlib import Path

import pandas as pd
from PIL import Image, ImageDraw, ImageFont

from weekly_reports.llm import Commentary
from weekly_reports.pipeline import run
from weekly_reports.selection import ALL_KPIS

OUT = Path(__file__).parent / "samples"
WEEK = {
    "ReportingWeekStart": "2026-11-23",
    "ReportingWeekEnd": "2026-11-29",
    "PreviousWeekStart": "2026-11-16",
    "PreviousWeekEnd": "2026-11-22",
}

# (id, manager id, full name, station, active, busy): 100 manages two managers (a director's report).
PEOPLE = [
    (100, None, "Anna Peters", None, True, 0),
    (101, 100, "Paul Grant", "AIR01", True, 1),
    (10, 100, "George Miller", "AIR01", True, 1),
    (11, 10, "Laura Chen", "AIR01", True, 3),
    (12, 10, "Mark Davies", "AIR01", True, 2),
    (13, 10, "Sofia Rossi", "AIR02", False, 1),
    (14, 10, "Tom Baker", "AIR02", True, 0),
    (20, 100, "Helen Wright", "PORT1", True, 0),
    (21, 20, "Daniel Moore", "PORT1", True, 2),
    (22, 20, "Emma Clark", "PORT1", True, 3),
    (23, 20, "Ivan Novak", "CITY1", True, 1),
]


class CannedLlm:
    """Stands in for the LLM: the real one writes these two sections from the KPIs."""

    TEXT = {
        "user": "Check-ins rose by 20% and walk-ins by 9% on last week, but check-outs fell by 10.5%. Upsell revenue"
        " held almost steady at 6.540 EUR.",
        "manager": "Check-ins rose by 15% and walk-ins by 9%, while check-outs dipped by 4%. Laura handled the most"
        " check-outs, and Mark cut his average check-out time by almost 10%. One team member had no recorded activity.",
        "director": "Activity grew across the board, with walk-ins up 9% and check-outs up 5%. George Miller's team"
        " leads on check-outs and upsell revenue; Helen Wright's team grew upsell revenue faster (+10.6%), but its"
        " average check-out time is longer (7.5 min).",
    }

    def commentary(self, payload: dict, role: str) -> Commentary:
        return Commentary(
            self.TEXT[role],
            ["Share what worked for the strongest performers in the next team briefing.",
             "Review staffing for the Monday morning peak."],
        )


def _row(uid, mgr, name, station, active, busy, rng) -> dict:
    first = name.split()[0]
    now = [rng.randint(20, 60) * busy, rng.randint(15, 50) * busy, rng.randint(80, 300) * 10.0 * busy,
           float(rng.randint(5, 30) * busy), rng.randint(2, 12) * busy, round(rng.uniform(4, 9), 1) if busy else None]
    before = [v * rng.uniform(0.75, 1.2) if v else v for v in now]
    row = {"EmployeeUserId": uid, "ManagerUserId": mgr, "EmployeeEmail": f"{first.lower()}@example.com",
           "EmployeeFirstName": first, "EmployeeFullName": name, "workingstation": station, "IsActive": active, **WEEK}
    for k, v, p in zip(ALL_KPIS, now, before):
        row[k], row[f"Previous{k}"] = v, p
        row[f"{k}ChangePercent"] = (v - p) * 100 / p if v is not None and p else None
    return row


def _demo_logo(file: Path) -> tuple[int, int]:
    """A made-up client logo, shown at 220x48 like a real one."""
    img = Image.new("RGB", (440, 96), "white")
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((4, 12, 76, 84), radius=14, fill="#1f4e79")
    try:
        font = ImageFont.truetype("arialbd.ttf", 44)
    except OSError:
        font = ImageFont.load_default()
    draw.text((92, 22), "Demo Rentals", fill="#1f4e79", font=font)
    img.save(file)
    return 220, 48


def main() -> None:
    OUT.mkdir(exist_ok=True)
    rng = random.Random(7)
    df = pd.DataFrame([_row(*p, rng) for p in PEOPLE])
    df["ManagerUserId"] = df["ManagerUserId"].astype("Int64")
    (OUT / "html").mkdir(exist_ok=True)
    logo_size = _demo_logo(OUT / "html" / "demo-logo.png")  # next to the emails, which link it
    outcomes = run(
        lambda: df,
        llm=CannedLlm(),
        mailer=None,  # a dry run sends nothing
        recorder=lambda *_: None,
        email_to=None,
        currency="EUR",
        out_dir=OUT,
        dry_run=True,
        logo_url="demo-logo.png",
        logo_size=logo_size,
        brand_name="Demo Rentals",
    )
    for o in outcomes:
        print(o.status, o.kind, o.employee_id, o.name)


if __name__ == "__main__":
    main()
