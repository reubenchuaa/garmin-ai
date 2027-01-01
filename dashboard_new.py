"""New dashboard (docs/index.html when context.json "dashboard" is "new").

Builds a data blob and drops it into dashboard_new.html. The original page lives in
generate_dashboard.generate_html() and is always written to docs/classic.html.
"""
import html, json, re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import plan_lib

HERE = Path(__file__).parent
SGT = timezone(timedelta(hours=8))
MARATHON_KM = 42.195


def _mins(t):
    try:
        h, m, s = [int(x) for x in t.split(":")]
        return h * 60 + m + s / 60
    except Exception:
        return None


def _is_run(a):
    return "running" in a.get("activityType", {}).get("typeKey", "")


def _inline(s):
    s = html.escape(s, quote=False)
    s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
    return re.sub(r"(?<!\*)\*([^*\s][^*]*)\*(?!\*)", r"<em>\1</em>", s)


def parse_note(text):
    """Coach note markdown -> {updated, headline, sections:[{title, html}]}."""
    updated, headline, sections, cur = None, "", [], None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line == "---":
            continue
        m = re.match(r"_Updated: \w+, (.+?) SGT_", line)
        if m:
            try:
                updated = datetime.strptime(m.group(1), "%d %b %Y at %I:%M %p").replace(tzinfo=SGT).isoformat()
            except ValueError:
                pass
            continue
        m = re.fullmatch(r"(?:#+\s*)?\*\*(.+?)\*\*:?", line) or re.fullmatch(r"#+\s*(.+)", line)
        if m:
            if not headline:
                headline = _inline(m.group(1))
            else:
                cur = {"title": m.group(1).rstrip(":"), "items": []}
                sections.append(cur)
            continue
        if cur is None:
            cur = {"title": "", "items": []}
            sections.append(cur)
        bullet = re.match(r"[-*•]\s+(.*)", line)
        cur["items"].append(("li", _inline(bullet.group(1))) if bullet else ("p", _inline(line)))
    out = []
    for s in sections:
        h, in_ul = "", False
        for kind, body in s["items"]:
            if kind == "li" and not in_ul:
                h += "<ul>"; in_ul = True
            if kind == "p" and in_ul:
                h += "</ul>"; in_ul = False
            h += f"<{kind}>{body}</{kind}>"
        out.append({"title": html.escape(s["title"]), "html": h + ("</ul>" if in_ul else "")})
    return {"updated": updated, "headline": headline, "sections": out}


def build(data, ctx, note, now=None):
    now = now or datetime.now(SGT)
    today = now.date()
    runs = sorted((a for a in data.get("activities", []) if _is_run(a) and a.get("distance")),
                  key=lambda a: a.get("startTimeLocal") or "")
    rday = lambda a: (a.get("startTimeLocal") or "")[:10]

    # plan: chosen client-side so "today" is right even if the page was built yesterday
    plan = plan_lib._load("plan.json", {})
    adapted = plan_lib.adaptive_days(plan, today)
    days = {}
    for off in range(-1, 9):
        d = today + timedelta(days=off)
        ph, ts = plan_lib.tasks_for(d, ctx, plan)
        ts = adapted.get(d.isoformat(), ts)
        days[d.isoformat()] = {"phase": ph or "", "tasks": [
            {"label": t["label"].replace("\u2705 ", ""), "done": t["label"].startswith("\u2705"),
             "detail": t.get("detail", ""), "steps": t.get("steps", []), "id": t["id"]} for t in ts]}

    # recovery, last 30 days
    well = {w["date"]: w for w in data.get("wellness", []) if w.get("date")}
    rec = []
    for off in range(29, -1, -1):
        ds = (today - timedelta(days=off)).isoformat()
        w = well.get(ds, {})
        g = w.get("wellness") or {}
        tr = w.get("training_readiness") or [{}]
        sleep = ((w.get("sleep") or {}).get("dailySleepDTO") or {}).get("sleepTimeSeconds")
        rec.append({"d": ds, "rhr": g.get("restingHeartRate"), "bb": g.get("bodyBatteryHighestValue"),
                    "stress": g.get("averageStressLevel"), "ready": tr[0].get("score"),
                    "sleep": round(sleep / 3600, 1) if sleep else None,
                    "hrv": ((w.get("hrv") or {}).get("hrvSummary") or {}).get("lastNightAvg")})
    latest = next((r for r in reversed(rec) if r["rhr"] is not None or r["ready"] is not None), rec[-1])

    # marathon estimate (same buffers as the original page: judgement calls that shrink with longer runs)
    cut = (today - timedelta(days=56)).isoformat()
    longest = max((a["distance"] / 1000 for a in runs if rday(a) >= cut), default=0)
    real, cons = (1.03, 1.06) if longest >= 29 else (1.05, 1.10) if longest >= 21 else (1.08, 1.15)
    perf_all = data.get("performance", {})
    est = [(d, _mins(p.get("race_pred_marathon"))) for d, p in sorted(perf_all.items())]
    est = [[d, round(v, 2)] for d, v in est if v][-120:]
    perf = next((perf_all[d] for d in sorted(perf_all, reverse=True)
                 if perf_all[d].get("acwr") is not None or perf_all[d].get("vo2max_precise") is not None), {})

    # weekly volume, Monday weeks
    mon = today - timedelta(days=today.weekday())
    weeks = []
    for i in range(15, -1, -1):
        a0 = mon - timedelta(weeks=i)
        sel = [a["distance"] / 1000 for a in runs if a0.isoformat() <= rday(a) < (a0 + timedelta(days=7)).isoformat()]
        weeks.append({"d": a0.isoformat(), "km": round(sum(sel), 1), "n": len(sel), "long": round(max(sel, default=0), 1)})

    recent = [{"d": rday(a), "km": round(a["distance"] / 1000, 2), "min": round((a.get("duration") or 0) / 60, 1),
               "pace": round((a.get("duration") or 0) / (a["distance"] / 1000)),
               "hr": a.get("averageHR"), "max": a.get("maxHR"), "load": a.get("activityTrainingLoad"),
               "z": [round(a.get(f"hrTimeInZone_{i}") or 0) for i in range(1, 6)]}
              for a in reversed(runs[-10:])]

    route = data.get("latest_route") or {}
    pts = route.get("points") or []
    pts = [[round(p[0], 5), round(p[1], 5)] for p in pts[::max(1, len(pts) // 300)]]
    mar = ctx.get("marathon", {})
    return {
        "built": now.isoformat(timespec="minutes"), "name": ctx.get("athlete_name", ""),
        "race": {"name": mar.get("event", ctx.get("race_name", "Race")), "date": ctx.get("race_date"), "km": MARATHON_KM},
        "goal": 240, "hrCap": ctx.get("hr_zones", {}).get("easy_max", 135),
        "days": days, "note": parse_note(note), "rec": rec, "latest": latest,
        "perf": {k: perf.get(k) for k in ("acwr", "vo2max_precise", "heat_acclimation_pct")},
        "est": est, "real": real, "cons": cons, "longest": round(longest, 1),
        "targets": mar.get("long_run_targets", []), "weeks": weeks, "runs": recent,
        "route": {"d": route.get("date", ""), "pts": pts},
        "phases": ctx.get("training_phases", []), "away": ctx.get("away", []),
    }


def generate(data, ctx, note):
    blob = json.dumps(build(data, ctx, note), ensure_ascii=False).replace("</", "<\\/")
    return (HERE / "dashboard_new.html").read_text().replace("__DATA__", blob)


def _short(detail, most=30):
    """First whole phrase that fits the widget; '' if none does."""
    first = re.split(r"[.;:(](?:\s|$)|\s\(", detail)[0].strip()
    while len(first) > most and "," in first:
        first = first.rsplit(",", 1)[0].strip()
    return first if len(first) <= most else ""


def widget_feed(data, ctx, note):
    """Small JSON for the iPhone widget (docs/widget.json). Only facts that are already on the public page."""
    b = build(data, ctx, note)
    days = []
    for d, v in sorted(b["days"].items()):
        ts = []
        for t in v["tasks"]:
            label, detail = t["label"], t["detail"].replace("<=", "\u2264").replace(">=", "\u2265")
            # "Long run 7-12 km" + "8 km HR..." -> "Long run 8 km" + "HR..."
            m = re.match(r"(\d+(?:\.\d+)?) km\b[,;:\s]*", detail)
            if m and re.search(r"\d+-\d+ km", label):
                label, detail = re.sub(r"\d+-\d+ km", m.group(1) + " km", label), detail[m.end():]
            ts.append({"label": label[:40], "detail": _short(detail), "done": t["done"], "id": t["id"]})
        days.append({"d": d, "tasks": ts[:3]})
    now = b["est"][-1][1] if b["est"] else None
    return {"built": b["built"], "race": b["race"]["date"], "longest": b["longest"], "targets": b["targets"],
            "days": days, "weeks": [{"d": w["d"], "km": w["km"]} for w in b["weeks"][-8:]],
            "est": {"garmin": round(now), "realistic": round(now * b["real"])} if now else None}
