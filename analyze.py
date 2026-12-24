#!/usr/bin/env python3
"""Turn data/snapshots.jsonl into docs/data/stock.json for the dashboard."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).parent
CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
SNAP = ROOT / "data" / "snapshots.jsonl"
OUT = ROOT / "docs" / "data" / "stock.json"
WINDOWS = {"d1":1,"d3":3,"d7":7,"d15":15,"d30":30,"d90":90,"d180":180,"d365":365}


def load():
    snaps = []
    if SNAP.exists():
        for ln in SNAP.read_text(encoding="utf-8").splitlines():
            if ln.strip():
                d = json.loads(ln)
                d["dt"] = datetime.fromisoformat(d["t"])
                snaps.append(d)
    snaps.sort(key=lambda x: x["dt"])
    return snaps


def prune(snaps):
    cut = datetime.now(timezone.utc) - timedelta(days=CFG.get("keep_days", 400))
    keep = [s for s in snaps if s["dt"] >= cut] or snaps[-1:]
    if len(keep) != len(snaps):
        with open(SNAP, "w", encoding="utf-8") as f:
            for s in keep:
                f.write(json.dumps({"t": s["t"], "items": s["items"]}, ensure_ascii=False, separators=(",", ":")) + "\n")
    return keep


def at_or_before(snaps, when):
    best = None
    for s in snaps:
        if s["dt"] <= when:
            best = s
        else:
            break
    return best


def main():
    snaps = prune(load())
    if not snaps:
        raise SystemExit("No snapshots yet. Run collect.py first.")
    now = dict(snaps[-1])
    lc = ROOT / "data" / "last_check.json"
    if lc.exists():  # snapshots are only written on change; unchanged stock still counts as time passed
        t = datetime.fromisoformat(json.loads(lc.read_text())["t"])
        if t > now["dt"]:
            now["dt"], now["t"] = t, t.isoformat(timespec="seconds")
    low_days = CFG.get("low_stock_days", 3)
    products = []

    for pid, cur in now["items"].items():
        p = {"id": pid, "name": cur["n"], "price": cur.get("p"), "image": cur.get("i"),
             "category": cur.get("c"), "stock": cur["s"]}
        for key, days in WINDOWS.items():
            want = now["dt"] - timedelta(days=days)
            base = at_or_before(snaps, want)
            partial = False
            if base is None:  # not enough history yet, use oldest available
                base, partial = snaps[0], True
            span = (now["dt"] - base["dt"]).total_seconds() / 86400
            old = base["items"].get(pid)
            window = [s for s in snaps if base["dt"] <= s["dt"] <= now["dt"]] + [now]
            stock_in = stock_out = return_in = 0
            prev = None
            for s in window:
                it = s["items"].get(pid)
                if it is None:
                    continue
                if prev is not None:
                    d = it["s"] - prev
                    if d > 0:
                        if d >= 100:
                            stock_in += d
                        else:
                            return_in += d
                    else:
                        stock_out += -d
                prev = it["s"]
            p[key] = {
                "before": old["s"] if old else None,
                "change": (cur["s"] - old["s"]) if old else None,
                "in": stock_in, "out": stock_out, "return_in": return_in, "return_ratio": round(return_in/stock_out*100,1) if stock_out else None,
                "per_day": round(stock_out / span, 2) if span >= 0.04 else None,
                "span_days": round(span, 2),
                "partial": partial,
            }
        # best velocity estimate: longest window that has real data
        vel = None
        for key in ("d7", "d30", "d1"):
            if p[key]["per_day"] is not None and p[key]["span_days"] >= 0.5:
                vel = p[key]["per_day"]
                break
        if vel is None:
            vel = p["d1"]["per_day"] or 0
        p["velocity"] = vel
        if cur["s"] <= 0:
            p["days_left"], p["status"] = 0, "out"
        elif vel > 0:
            p["days_left"] = round(cur["s"] / vel, 1)
            p["status"] = "critical" if p["days_left"] <= low_days else "ok"
        else:
            p["days_left"], p["status"] = None, "ok"
        hist={}
        for s in snaps:
            it=s["items"].get(pid)
            if it: hist[s["dt"].date().isoformat()]=it["s"]
        p["history"]=[[k,v] for k,v in sorted(hist.items())]
        products.append(p)

    for rank, p in enumerate(sorted(products, key=lambda x: -x["velocity"]), 1):
        p["rank"] = rank

    tot = lambda k, f: sum((p[k][f] or 0) for p in products)
    out = {
        "source": CFG.get("source_name", ""),
        "updated": now["t"],
        "snapshots": len(snaps),
        "first_snapshot": snaps[0]["t"],
        "summary": {
            "products": len(products),
            "total_stock": sum(p["stock"] for p in products),
            "out_of_stock": sum(1 for p in products if p["status"] == "out"),
            "critical": sum(1 for p in products if p["status"] == "critical"),
            **{f"{k}_in": tot(k, "in") for k in WINDOWS},
            **{f"{k}_out": tot(k, "out") for k in WINDOWS},
        },
        "products": products,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    print(f"Wrote {OUT} ({len(products)} products, {len(snaps)} snapshots)")


if __name__ == "__main__":
    main()
