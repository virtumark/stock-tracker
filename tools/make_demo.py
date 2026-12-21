#!/usr/bin/env python3
"""Create fake 35-day history so you can test the dashboard. Writes to data/snapshots.jsonl."""
import json, random
from datetime import datetime, timedelta, timezone
from pathlib import Path

random.seed(7)
names = ["Wireless Earbuds", "Smart Watch", "LED Desk Lamp", "Phone Stand", "Power Bank 10000mAh",
         "Mini Blender", "Car Charger", "Bluetooth Speaker", "Hair Trimmer", "Kitchen Scale",
         "Back Massager", "Yoga Mat", "Water Bottle", "Ring Light", "USB Hub"]
items = [{"id": f"P{100+i}", "n": n, "s": random.randint(60, 400), "p": random.randint(300, 2500),
          "rate": random.choice([0.5, 1, 2, 4, 8, 15]), "i": None, "c": None} for i, n in enumerate(names)]
now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
lines = []
for h in range(35 * 24, -1, -12):
    t = now - timedelta(hours=h)
    snap = {}
    for it in items:
        it["s"] = max(0, it["s"] - int(random.expovariate(1 / it["rate"]) / 2))
        if it["s"] < 15 and random.random() < 0.3:
            it["s"] += random.randint(100, 300)
        snap[it["id"]] = {"n": it["n"], "s": it["s"], "p": it["p"], "i": None, "c": None}
    lines.append(json.dumps({"t": t.isoformat(timespec="seconds"), "items": snap}, separators=(",", ":")))
p = Path(__file__).parent.parent / "data" / "snapshots.jsonl"
p.parent.mkdir(exist_ok=True)
p.write_text("\n".join(lines) + "\n")
print("demo history written:", len(lines), "snapshots")
