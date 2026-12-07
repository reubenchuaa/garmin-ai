#!/usr/bin/env python3
"""Generate dashboard.html from garmin/data.json and context.json."""

import json
import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

try:
    import plan_lib
except Exception:
    plan_lib = None

SCRIPT_DIR = Path(__file__).parent
DATA_FILE = SCRIPT_DIR / "garmin" / "data.json"
CONTEXT_FILE = SCRIPT_DIR / "context.json"
DOCS_DIR = SCRIPT_DIR / "docs"
OUTPUT_FILE = DOCS_DIR / "index.html"


def load_data():
    if not DATA_FILE.exists():
        return {"activities": [], "wellness": []}
    return json.loads(DATA_FILE.read_text())


def load_context():
    if not CONTEXT_FILE.exists():
        return {}
    return json.loads(CONTEXT_FILE.read_text())


def g(d, *keys):
    for k in keys:
        if isinstance(d, dict):
            d = d.get(k)
        elif isinstance(d, list) and isinstance(k, int) and k < len(d):
            d = d[k]
        else:
            return None
    return d if d is not None else None


def get_wellness_range(data, days=14):
    today = date.today()
    by_date = {w["date"]: w for w in data.get("wellness", [])}
    items = []
    for i in range(days - 1, -1, -1):
        d = (today - timedelta(days=i)).isoformat()
        items.append(by_date.get(d, {"date": d, "wellness": {}, "sleep": {}, "hrv": {}, "training_readiness": []}))
    return items


def get_recent_activities(data, n=8):
    # Exclude walks/indoor walks — tracked for a company project, not training.
    walk_types = {"walking", "indoor_walking", "casual_walking", "speed_walking"}
    acts = sorted(data.get("activities", []), key=lambda x: x.get("startTimeLocal", ""), reverse=True)
    acts = [a for a in acts
            if (a.get("activityType", {}).get("typeKey", "")) not in walk_types]
    return acts[:n]


def get_monthly_mileage(data):
    """Return last 6 months of total running mileage."""
    from collections import defaultdict
    monthly = defaultdict(float)
    for a in data.get("activities", []):
        start = a.get("startTimeLocal", "")[:7]  # "YYYY-MM"
        atype = a.get("activityType", {}).get("typeKey", "")
        dist = a.get("distance", 0) or 0
        if start and "run" in atype.lower():
            monthly[start] += dist / 1000  # meters to km
    today = date.today()
    labels = []
    values = []
    for i in range(5, -1, -1):
        # Go back i months from current month
        m = today.month - i
        y = today.year
        while m <= 0:
            m += 12
            y -= 1
        key = f"{y:04d}-{m:02d}"
        labels.append(date(y, m, 1).strftime("%b %y"))
        values.append(round(monthly.get(key, 0), 1))
    return labels, values


def get_coaching(data, context):
    """Rule-based daily coaching — no API needed."""
    today = date.today()
    race_date = date.fromisoformat(context.get("race_date", "2027-02-19"))
    days_to_race = (race_date - today).days
    easy_hr_cap = context.get("hr_zones", {}).get("easy_max", 135)

    # Current training phase
    current_phase = None
    for phase in context.get("training_phases", []):
        if phase["start"] <= today.isoformat() <= phase["end"]:
            current_phase = phase
            break

    # Today's wellness (fall back to most recent with data)
    today_w = next((w for w in data.get("wellness", []) if w["date"] == today.isoformat()), None)
    def _coach_has_data(w):
        return w and g(w, "wellness", "restingHeartRate") is not None
    if not _coach_has_data(today_w):
        sorted_well = sorted(data.get("wellness", []), key=lambda x: x["date"], reverse=True)
        today_w = next((w for w in sorted_well if _coach_has_data(w)), today_w)
    tr_score = None
    bb_peak = None
    rhr = None
    hrv = None
    hrv_status = None
    stress = None
    if today_w:
        tr_list = today_w.get("training_readiness", [])
        tr_score = tr_list[0].get("score") if tr_list else None
        bb_peak = g(today_w, "wellness", "bodyBatteryHighestValue")
        rhr = g(today_w, "wellness", "restingHeartRate")
        hrv = g(today_w, "hrv", "hrvSummary", "lastNightAvg")
        hrv_status = (g(today_w, "hrv", "hrvSummary", "status") or "").upper()
        stress = g(today_w, "wellness", "averageStressLevel")

    # Most recent run
    recent_acts = get_recent_activities(data, 5)
    last_run = next((a for a in recent_acts if "run" in (a.get("activityType", {}).get("typeKey", "")).lower()), None)
    days_since_run = None
    last_run_z2_pct = None
    last_run_cadence = None
    last_run_recovery_hours = None
    if last_run:
        last_run_date = date.fromisoformat((last_run.get("startTimeLocal") or "")[:10])
        days_since_run = (today - last_run_date).days
        details = last_run.get("_details", {})
        summary = details.get("summaryDTO", {}) if details else {}
        last_run_cadence = summary.get("averageRunningCadenceInStepsPerMinute") or last_run.get("averageRunningCadenceInStepsPerMinute")
        last_run_recovery_hours = summary.get("recoveryTime")
        hr_zones = details.get("heartRateDTOs", []) if details else []
        if hr_zones and len(hr_zones) >= 2:
            total = sum(z.get("secsInZone", 0) for z in hr_zones)
            z1z2 = sum(z.get("secsInZone", 0) for z in hr_zones[:2])
            last_run_z2_pct = round(z1z2 / total * 100) if total else None

    # --- Recovery score (composite) ---
    # Use TR if available, else estimate from BB + HRV
    recovery_score = tr_score
    if recovery_score is None and bb_peak is not None:
        recovery_score = bb_peak  # rough proxy

    # --- Decision logic ---
    phase_name = current_phase["name"] if current_phase else "Training"
    phase_focus = current_phase["focus"] if current_phase else ""

    # Headline
    if recovery_score is not None:
        if recovery_score >= 75:
            headline = "Recovery looks strong — green light to run today."
        elif recovery_score >= 50:
            headline = "Moderate recovery — keep it easy today."
        else:
            headline = "Low readiness — prioritise rest or a very short walk."
    else:
        headline = "Check your Garmin for today's readiness before heading out."

    # Today's recommendation
    lines = [f"**{headline}**", ""]

    # Body paragraph 1 — what the numbers say
    metrics_parts = []
    if tr_score is not None:
        metrics_parts.append(f"Training Readiness is {tr_score}")
    if bb_peak is not None:
        metrics_parts.append(f"Body Battery peaked at {bb_peak}")
    if rhr is not None:
        metrics_parts.append(f"resting HR is {rhr} bpm")
    if hrv is not None:
        status_note = f" ({hrv_status.lower()})" if hrv_status else ""
        metrics_parts.append(f"HRV last night was {hrv} ms{status_note}")
    if stress is not None:
        stress_label = "low" if stress < 26 else ("moderate" if stress < 51 else "elevated")
        metrics_parts.append(f"average stress was {stress} ({stress_label})")

    if metrics_parts:
        lines.append("Your numbers today: " + ", ".join(metrics_parts) + ".")
        lines.append("")

    # Last run insights
    run_notes = []
    if last_run_z2_pct is not None:
        if last_run_z2_pct >= 80:
            run_notes.append(f"Last run was well-controlled — {last_run_z2_pct}% in Z1-Z2. Good aerobic work.")
        elif last_run_z2_pct >= 60:
            run_notes.append(f"Last run had {last_run_z2_pct}% in Z1-Z2 — a bit of Z3 creep. Watch the HR cap in the heat.")
        else:
            run_notes.append(f"Last run only {last_run_z2_pct}% in Z1-Z2 — too much time in higher zones. Slow down on easy days.")
    if last_run_cadence:
        if last_run_cadence < 160:
            run_notes.append(f"Cadence was {last_run_cadence:.0f} spm — try to push toward 170+ for better efficiency.")
        elif last_run_cadence < 170:
            run_notes.append(f"Cadence was {last_run_cadence:.0f} spm — getting close to the 170+ target.")
        else:
            run_notes.append(f"Cadence was {last_run_cadence:.0f} spm — solid running economy.")
    if last_run_recovery_hours:
        lines.append(f"Garmin estimates {last_run_recovery_hours}h recovery from your last run.")
        lines.append("")
    if run_notes:
        lines.append(" ".join(run_notes))
        lines.append("")

    # Body paragraph 2 — what to do
    if recovery_score is not None and recovery_score >= 75:
        if phase_name == "Baseline Test":
            lines.append(
                "Baseline week: today is a good day to test. Do max strict push-ups in 1 minute, rest 10 min, "
                "then max sit-ups in 1 minute (or the all-out 2.4km on a separate day). Tell Claude your numbers to log them."
            )
        elif phase_name == "Base Build":
            lines.append(
                f"Build the engine and the volume: 5 sets of push-ups at ~50% of your max, 4 sets of sit-ups, "
                f"then an easy 4-5 km run, HR under {easy_hr_cap} bpm. Submaximal sets - never to failure."
            )
        elif phase_name in ("Strength-Endurance", "IPPT Peak"):
            lines.append(
                "Readiness supports a quality session: rep ladders (push-ups/sit-ups) or 6 x 400m at goal 2.4km pace "
                "with equal-time jog recovery. Warm up and cool down easy."
            )
        elif phase_name == "Taper + Trip Prep":
            lines.append(
                "Taper: cut volume ~40-50%, keep it short and sharp. Light mobility + balance work. "
                "No heavy legs - arrive at the attempt and the trip fresh."
            )
        elif phase_name == "Snowboarding Trip":
            lines.append("You're on the slopes - riding is your training. Stretch, hydrate, and fall smart.")
        else:
            lines.append(
                f"Good recovery - an easy 4-5 km run or a push-up/sit-up session is well within range. "
                f"Keep run HR under {easy_hr_cap} bpm."
            )
    elif recovery_score is not None and recovery_score >= 50:
        lines.append(
            f"Keep today easy: light mobility or a relaxed 3-4 km, HR strictly under {easy_hr_cap} bpm. "
            f"No max-rep tests or hard intervals today."
        )
    else:
        lines.append(
            "Skip training today. Rest, hydrate, and get to bed early. "
            "One rest day now protects the whole training block."
        )

    lines.append("")

    # --- 3-day plan ---
    def day_plan(offset):
        """Return a one-line plan for today+offset days."""
        target_date = today + timedelta(days=offset)
        label = ["Today", "Tomorrow", "Day after"][offset]
        dow = target_date.strftime("%a")

        # Which phase are we in on that day?
        p = None
        for phase in context.get("training_phases", []):
            if phase["start"] <= target_date.isoformat() <= phase["end"]:
                p = phase
                break
        pname = p["name"] if p else phase_name

        # Simple weekly pattern logic: run Mon/Wed/Fri-ish during base phases
        # Use recovery_score only for today; assume moderate recovery for future days
        is_run_day = offset == 0  # we already decided today above
        # For future days, plan alternating run/rest
        if offset > 0:
            # Count runs in last 7 days to decide cadence
            recent_run_dates = set()
            for a in data.get("activities", []):
                d = (a.get("startTimeLocal") or "")[:10]
                if d >= (today - timedelta(days=7)).isoformat():
                    if "run" in (a.get("activityType", {}).get("typeKey", "")).lower():
                        recent_run_dates.add(d)
            runs_this_week = sum(1 for d in recent_run_dates if d >= (today - timedelta(days=today.weekday())).isoformat())
            # Alternate run/rest for future days
            is_run_day = (offset % 2 == 1)  # tomorrow rest, day after run (simple pattern)

        if pname == "Snowboarding Trip":
            return f"**{label} ({dow}):** Snowboarding - active recovery. Stretch, hydrate, fall smart."
        elif pname == "IPPT Deadline":
            return f"**{label} ({dow}):** IPPT deadline day - Gold should already be banked. If not, last chance: warm up well, pace the run."
        elif pname == "Taper + Trip Prep":
            return f"**{label} ({dow}):** Light mobility + short sharp work. No heavy legs. Sleep well."
        elif not is_run_day:
            return f"**{label} ({dow}):** Rest, mobility or easy walk. Let your body absorb the training."
        elif pname == "Baseline Test":
            return f"**{label} ({dow}):** Baseline test - max 1-min push-ups/sit-ups, or all-out 2.4km (separate days)."
        elif pname == "Base Build":
            return f"**{label} ({dow}):** Push-up/sit-up volume sets + easy 4-5 km run, HR under {easy_hr_cap} bpm."
        elif pname in ("Strength-Endurance", "IPPT Peak"):
            if offset == 2:
                return f"**{label} ({dow}):** 400m repeats at goal 2.4km pace + core."
            return f"**{label} ({dow}):** Rep ladders (push-ups/sit-ups) + snowboard legs (squats/split squats)."
        else:
            return f"**{label} ({dow}):** Easy run - 4-5 km, HR under {easy_hr_cap} bpm."

    lines.append("**3-Day Plan:**")
    lines.append("")
    for i in range(3):
        lines.append(day_plan(i))
    lines.append("")
    lines.append(f"*{days_to_race} days to IPPT deadline · Phase: {phase_name}*")

    return "\n".join(lines)


def js_arr(lst):
    return "[" + ",".join("null" if v is None else str(v) for v in lst) + "]"


def marathon_estimate_html(data, context):
    """Garmin marathon prediction plus buffered estimates. Buffers are judgement calls and shrink with longer runs."""
    def mins(t):
        try:
            h, m, sec = [int(x) for x in t.split(":")]
            return h * 60 + m + sec / 60
        except Exception:
            return None
    def hms(m):
        v = int(round(m))
        return f"{v//60}:{v%60:02d}"
    pts = [(d, mins(p.get("race_pred_marathon"))) for d, p in sorted(data.get("performance", {}).items())]
    pts = [(d, v) for d, v in pts if v][-90:]
    if not pts:
        return ""
    today = datetime.now(timezone(timedelta(hours=8))).date()
    cutoff = (today - timedelta(days=56)).isoformat()
    longest = max([a.get("distance", 0) / 1000 for a in data.get("activities", [])
                   if "running" in a.get("activityType", {}).get("typeKey", "") and (a.get("startTimeLocal") or "")[:10] >= cutoff], default=0)
    real, cons = (1.03, 1.06) if longest >= 29 else (1.05, 1.10) if longest >= 21 else (1.08, 1.15)
    now = pts[-1][1]
    gap = now * real - 240
    verdict = f"Realistic is {int(round(gap))} min slower than sub 4:00." if gap > 0 else "Realistic is inside sub 4:00."
    card = lambda lbl, val, sub, col: f'<div class="card"><div class="lbl">{lbl}</div><div class="val" style="font-size:1.3rem;color:{col}">{val}</div><div class="sub2">{sub}</div></div>'
    lab = json.dumps([d[5:] for d, _ in pts])
    series = lambda label, k, col: json.dumps({"label": label, "data": [round(v * k, 1) for _, v in pts], "borderColor": col, "pointRadius": 0, "tension": 0.3})
    goal = json.dumps({"label": "Goal 4:00", "data": [240] * len(pts), "borderColor": "#10b981", "borderDash": [5, 4], "pointRadius": 0})
    sets = ",".join([series("Garmin (optimistic)", 1, "#f59e0b"), series("Realistic", real, "#3b82f6"), series("Conservative", cons, "#ef4444"), goal])
    return ('<div class="sec">Full Marathon Estimate</div><div class="cards">'
            + card("Garmin", hms(now), "optimistic", "#f59e0b")
            + card("Realistic", hms(now * real), f"+{round((real-1)*100)}% buffer", "#3b82f6")
            + card("Conservative", hms(now * cons), f"+{round((cons-1)*100)}% buffer", "#ef4444")
            + card("Goal", "4:00", "5:41/km", "#10b981")
            + f'</div><div class="box" style="margin-top:8px"><div style="font-size:.75rem;color:#94a3b8;margin-bottom:8px">{verdict} Longest run in the last 8 weeks: {longest:.1f} km. Buffers shrink at 21 km and 29 km; they are estimates, not measured.</div><canvas id="fmpred" height="90"></canvas></div>'
            + "<script>new Chart(document.getElementById('fmpred'),{type:'line',data:{labels:" + lab + ",datasets:[" + sets + "]},options:{plugins:{legend:{labels:{color:'#94a3b8'}},tooltip:{callbacks:{label:function(c){var v=Math.round(c.parsed.y);return c.dataset.label+': '+Math.floor(v/60)+':'+('0'+v%60).slice(-2);}}}},scales:{x:{ticks:{color:'#64748b',maxTicksLimit:8}},y:{ticks:{color:'#64748b',callback:function(v){v=Math.round(v);return Math.floor(v/60)+':'+('0'+v%60).slice(-2);}}}}}});</script>")


def generate_html(data, context, coaching_text):
    today = date.today()
    race_date = date.fromisoformat(context.get("race_date", "2027-02-19"))
    days_to_race = (race_date - today).days

    try:
        plan_html = plan_lib.render(data, context) if plan_lib else ""
    except Exception as _e:
        print(f"  [plan] skipped: {_e}")
        plan_html = ""

    wellness_14 = get_wellness_range(data, 14)
    # Try today first, fall back to most recent day with actual data
    today_w = next((w for w in wellness_14 if w["date"] == today.isoformat()), None)
    def _has_data(w):
        return w and g(w, "wellness", "restingHeartRate") is not None
    if not _has_data(today_w):
        sorted_w = sorted(wellness_14, key=lambda x: x["date"], reverse=True)
        today_w = next((w for w in sorted_w if _has_data(w)), today_w)

    # Today's metrics
    rhr = g(today_w, "wellness", "restingHeartRate") or "—" if today_w else "—"
    bb_hi = g(today_w, "wellness", "bodyBatteryHighestValue") or "—" if today_w else "—"
    bb_lo = g(today_w, "wellness", "bodyBatteryLowestValue") or "—" if today_w else "—"
    stress = g(today_w, "wellness", "averageStressLevel") or "—" if today_w else "—"
    steps_raw = g(today_w, "wellness", "totalSteps") if today_w else None
    steps = f"{steps_raw:,}" if isinstance(steps_raw, int) else "—"
    # Extra wellness metrics
    ww = (today_w or {}).get("wellness", {})
    intensity_mod = ww.get("moderateIntensityMinutes") or 0
    intensity_vig = ww.get("vigorousIntensityMinutes") or 0
    intensity_total = intensity_mod + intensity_vig
    intensity_str = f"{intensity_total}" if intensity_total else "—"
    active_cal = ww.get("activeKilocalories")
    active_cal_str = f"{int(active_cal)}" if active_cal else "—"
    # Distance card = today's RUNS from activities (Garmin's wellness daily total lags/under-reports)
    _run_types = {"running", "trail_running", "treadmill_running", "track_running", "ultra_running"}
    _today_run_m = sum(
        a.get("distance", 0) for a in data.get("activities", [])
        if (a.get("startTimeLocal") or "")[:10] == today.isoformat()
        and a.get("activityType", {}).get("typeKey", "") in _run_types
    )
    distance_str = f"{_today_run_m/1000:.1f}" if _today_run_m else "—"
    floors_raw = ww.get("floorsAscended")
    floors_str = f"{int(floors_raw)}" if floors_raw else "—"
    tr_list = (today_w or {}).get("training_readiness", [])
    tr_score = tr_list[0].get("score") if tr_list else None
    tr_level = tr_list[0].get("level", "—") if tr_list else "—"
    wellness_date_label = today_w["date"] if today_w and today_w["date"] != today.isoformat() else None

    # Performance metrics — fall back to most recent date with actual data
    perf_all = data.get("performance", {})
    perf = {}
    for pdate in sorted(perf_all.keys(), reverse=True):
        p = perf_all[pdate]
        if p.get("acwr") is not None or p.get("vo2max_precise") is not None:
            perf = p
            break
    acwr = perf.get("acwr")
    acwr_status = (perf.get("acwr_status") or "").replace("_", " ").title()
    acwr_s = f"{acwr:.2f}" if acwr else "—"
    acwr_color = "#6b7280" if acwr is None else ("#10b981" if acwr < 1.0 else ("#f59e0b" if acwr < 1.3 else "#ef4444"))
    race_pred_hm = perf.get("race_pred_hm") or "—"
    training_status = (perf.get("training_status") or "—").replace("_", " ").replace("2", "").title().strip()
    heat_pct = perf.get("heat_acclimation_pct")
    heat_s = f"{heat_pct}%" if heat_pct is not None else "—"
    vo2_precise = perf.get("vo2max_precise")
    vo2_s = f"{vo2_precise:.1f}" if vo2_precise else "—"

    tr_color = "#6b7280"
    if tr_score is not None:
        if tr_score >= 75: tr_color = "#10b981"
        elif tr_score >= 50: tr_color = "#f59e0b"
        else: tr_color = "#ef4444"

    # Chart data
    labels = json.dumps([w["date"][5:] for w in wellness_14])
    chart_bb_high = js_arr([g(w, "wellness", "bodyBatteryHighestValue") for w in wellness_14])
    chart_bb_low  = js_arr([g(w, "wellness", "bodyBatteryLowestValue") for w in wellness_14])
    chart_tr      = js_arr([g(w, "training_readiness", 0, "score") if w.get("training_readiness") else None for w in wellness_14])
    chart_rhr     = js_arr([g(w, "wellness", "restingHeartRate") for w in wellness_14])
    chart_stress  = js_arr([g(w, "wellness", "averageStressLevel") for w in wellness_14])

    # Sleep chart data (hours)
    def sleep_hrs(w, field):
        v = g(w, "sleep", "dailySleepDTO", field)
        if v is None or not isinstance(v, (int, float)):
            return None
        return round(v / 3600, 1)
    chart_sleep_deep  = js_arr([sleep_hrs(w, "deepSleepSeconds") for w in wellness_14])
    chart_sleep_light = js_arr([sleep_hrs(w, "lightSleepSeconds") for w in wellness_14])
    chart_sleep_rem   = js_arr([sleep_hrs(w, "remSleepSeconds") for w in wellness_14])
    chart_sleep_awake = js_arr([sleep_hrs(w, "awakeSleepSeconds") for w in wellness_14])

    # HRV chart data
    chart_hrv = js_arr([g(w, "hrv", "hrvSummary", "lastNightAvg") for w in wellness_14])

    # IPPT progress from ippt_log.json (manual test entries)
    try:
        _ippt = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "ippt_log.json"))).get("tests", [])
    except Exception:
        _ippt = []
    chart_ippt_labels = json.dumps([t["date"][-5:] for t in _ippt])
    chart_ippt_pu = json.dumps([t.get("pushups") for t in _ippt])
    chart_ippt_su = json.dumps([t.get("situps") for t in _ippt])
    chart_ippt_run = json.dumps([round(t["run_2400_sec"] / 60, 2) if t.get("run_2400_sec") else None for t in _ippt])
    if _ippt:
        _t = _ippt[-1]
        _rs = _t.get("run_2400_sec")
        _rtxt = f"{int(_rs)//60}:{int(_rs)%60:02d}" if _rs else "run TBD"
        ippt_card_val = f"{_t.get('pushups','?')}/{_t.get('situps','?')}/{_rtxt}"
        ippt_card_sub = f"push-ups / sit-ups / 2.4km · {_t.get('type','test')} {_t['date'][-5:]}"
    else:
        ippt_card_val = "Not tested yet"
        ippt_card_sub = "baseline test due 16–22 Nov"

    # Monthly mileage chart data
    mile_labels, mile_values = get_monthly_mileage(data)
    chart_mile_labels = json.dumps(mile_labels)
    chart_mile_values = json.dumps(mile_values)

    # Latest activity route map
    route_data = data.get("latest_route", {})
    route_points = json.dumps(route_data.get("points", []))
    route_name = route_data.get("name", "")
    route_date = route_data.get("date", "")

    # Latest run review
    latest_run = next((a for a in get_recent_activities(data, 1) if "run" in (a.get("activityType", {}).get("typeKey", "")).lower()), None)
    run_review_html = ""
    if latest_run:
        lr = latest_run
        lr_date = (lr.get("startTimeLocal") or "")[:10]
        lr_name = lr.get("activityName", "Run")
        lr_dist = lr.get("distance", 0)
        lr_dist_s = f"{lr_dist/1000:.2f} km" if lr_dist else "—"
        lr_dur = int(lr.get("duration") or 0)
        lr_dur_s = f"{lr_dur//60}m" if lr_dur < 3600 else f"{lr_dur//3600}h {(lr_dur%3600)//60}m"
        lr_spd = lr.get("averageSpeed", 0)
        lr_pace = f"{int((1/lr_spd)*1000//60)}:{int((1/lr_spd)*1000%60):02d}/km" if lr_spd else "—"
        lr_hr_avg = lr.get("averageHR") or "—"
        lr_hr_max = lr.get("maxHR") or "—"
        lr_cad = None
        lr_te = lr.get("aerobicTrainingEffect")
        lr_te_s = f"{lr_te:.1f}" if lr_te else "—"
        lr_load = None
        lr_z2_pct = None
        lr_zones_html = ""
        lr_cad = lr.get("averageRunningCadenceInStepsPerMinute")
        lr_load = lr.get("activityTrainingLoad")
        details = lr.get("_details", {})
        if details:
            summary = details.get("summaryDTO", {})
            lr_cad = summary.get("averageRunningCadenceInStepsPerMinute") or lr_cad
            lr_load = summary.get("trainingLoad") or lr_load
            hr_zones = details.get("heartRateDTOs", [])
            if hr_zones:
                total_secs = sum(z.get("secsInZone", 0) for z in hr_zones)
                z_names = ["Z1 Warm-up", "Z2 Easy", "Z3 Aerobic", "Z4 Threshold", "Z5 Max"]
                z_colors = ["#64748b", "#10b981", "#f59e0b", "#f97316", "#ef4444"]
                z1z2 = sum(z.get("secsInZone", 0) for z in hr_zones[:2])
                lr_z2_pct = round(z1z2 / total_secs * 100) if total_secs else None
                for i, z in enumerate(hr_zones[:5]):
                    secs = z.get("secsInZone", 0)
                    pct = round(secs / total_secs * 100) if total_secs else 0
                    m, s = divmod(int(secs), 60)
                    zn = z_names[i] if i < len(z_names) else f"Z{i+1}"
                    zc = z_colors[i]
                    lr_zones_html += f"""<div style="margin-bottom:6px">
                      <div style="display:flex;justify-content:space-between;font-size:0.75rem;margin-bottom:2px">
                        <span style="color:{zc};font-weight:600">{zn}</span>
                        <span style="color:#94a3b8">{m}m {s}s &nbsp;{pct}%</span>
                      </div>
                      <div style="background:#0f172a;border-radius:4px;height:6px">
                        <div style="background:{zc};width:{pct}%;height:6px;border-radius:4px"></div>
                      </div>
                    </div>\n"""

        # Coaching verdict on the run
        verdict_parts = []
        if lr_hr_avg != "—" and isinstance(lr_hr_avg, (int, float)):
            easy_cap = context.get("hr_zones", {}).get("easy_max", 135)
            if lr_hr_avg <= easy_cap:
                verdict_parts.append(f"HR well controlled at {lr_hr_avg} bpm avg — good discipline.")
            elif lr_hr_avg <= easy_cap + 5:
                verdict_parts.append(f"HR slightly above cap ({lr_hr_avg} bpm avg vs {easy_cap} target) — acceptable in the heat.")
            else:
                verdict_parts.append(f"HR ran high at {lr_hr_avg} bpm avg — aim to slow down earlier next time.")
        if lr_cad:
            if lr_cad < 160:
                verdict_parts.append(f"Cadence {lr_cad:.0f} spm — work on quicker turnover, aim for 170+.")
            elif lr_cad < 170:
                verdict_parts.append(f"Cadence {lr_cad:.0f} spm — improving, keep nudging toward 170.")
            else:
                verdict_parts.append(f"Cadence {lr_cad:.0f} spm — excellent turnover.")
        if lr_z2_pct is not None:
            if lr_z2_pct >= 80:
                verdict_parts.append(f"{lr_z2_pct}% in Z1-Z2 — truly easy. Perfect for this phase.")
            elif lr_z2_pct >= 60:
                verdict_parts.append(f"{lr_z2_pct}% in Z1-Z2 — some Z3 drift, common in the heat.")
            else:
                verdict_parts.append(f"Only {lr_z2_pct}% in Z1-Z2 — this ran harder than easy. Slow it down next time.")
        verdict = " ".join(verdict_parts) if verdict_parts else "Good effort — keep the consistency going."

        cad_s = f"{lr_cad:.0f} spm" if lr_cad else "—"
        load_s = f"{lr_load:.0f}" if lr_load else "—"

        run_review_html = f"""<div class="run-review">
  <div class="run-header">
    <div>
      <div class="run-title">{lr_name}</div>
      <div class="run-date">{lr_date}</div>
    </div>
    <div class="run-stat-row">
      <div class="run-stat"><span class="rs-val">{lr_dist_s}</span><span class="rs-lbl">Distance</span></div>
      <div class="run-stat"><span class="rs-val">{lr_pace}</span><span class="rs-lbl">Avg Pace</span></div>
      <div class="run-stat"><span class="rs-val">{lr_dur_s}</span><span class="rs-lbl">Time</span></div>
      <div class="run-stat"><span class="rs-val">{lr_hr_avg}</span><span class="rs-lbl">Avg HR</span></div>
      <div class="run-stat"><span class="rs-val">{lr_hr_max}</span><span class="rs-lbl">Max HR</span></div>
      <div class="run-stat"><span class="rs-val">{cad_s}</span><span class="rs-lbl">Cadence</span></div>
      <div class="run-stat"><span class="rs-val">{lr_te_s}</span><span class="rs-lbl">Training Effect</span></div>
      <div class="run-stat"><span class="rs-val">{load_s}</span><span class="rs-lbl">Training Load</span></div>
    </div>
  </div>
  {"<div class='run-zones'><div class='run-zones-title'>HR Zones</div>" + lr_zones_html + "</div>" if lr_zones_html else ""}
  <div class="run-verdict">💬 {verdict}</div>
</div>"""

    # Activities table
    acts_rows = ""
    for act in get_recent_activities(data, 8):
        d = (act.get("startTimeLocal") or "")[:10]
        name = act.get("activityName", "Workout")
        dist = act.get("distance", 0)
        dist_s = f"{dist/1000:.2f} km" if dist else "—"
        dur = int(act.get("duration") or 0)
        dur_s = f"{dur//3600}h {(dur%3600)//60}m" if dur >= 3600 else f"{dur//60}m"
        hr = act.get("averageHR") or "—"
        spd = act.get("averageSpeed", 0)
        if spd and spd > 0:
            spm = (1 / spd) * 1000
            pace_s = f"{int(spm)//60}:{int(spm)%60:02d}/km"
        else:
            pace_s = "—"
        te = act.get("aerobicTrainingEffect")
        te_s = f"{te:.1f}" if te else "—"
        acts_rows += f"<tr><td>{d[5:]}</td><td>{name}</td><td>{dist_s}</td><td>{pace_s}</td><td>{hr}</td><td>{dur_s}</td><td>{te_s}</td></tr>\n"

    # Training phase timeline
    phase_html = ""
    for phase in context.get("training_phases", []):
        ps, pe = phase["start"], phase["end"]
        is_current = ps <= today.isoformat() <= pe
        is_past = pe < today.isoformat()
        cls = "phase-current" if is_current else ("phase-past" if is_past else "phase-future")
        tag = '<span class="now-tag">NOW</span>' if is_current else ""
        phase_html += f"""<div class="phase {cls}">
          <div class="phase-left">{tag}<span class="phase-name">{phase['name']}</span></div>
          <div class="phase-right"><span class="phase-dates">{ps[5:]} – {pe[5:]}</span><span class="phase-focus">{phase['focus']}</span></div>
        </div>\n"""

    # Coach HTML — convert markdown bold to <strong>
    import re
    coach_html = ""
    for para in coaching_text.strip().split("\n"):
        para = para.strip()
        if not para:
            continue
        para = re.sub(r'\*\*(.+?)\*\*', r'<strong>\1</strong>', para)
        coach_html += f"<p>{para}</p>\n"

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{context.get('athlete_name', 'Garmin')} · Training Dashboard</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4/dist/chart.umd.min.js"></script>
<script src="https://unpkg.com/deck.gl@9.1.8/dist.min.js"></script>
<script src="https://unpkg.com/maplibre-gl@4.7.1/dist/maplibre-gl.js"></script>
<link rel="stylesheet" href="https://unpkg.com/maplibre-gl@4.7.1/dist/maplibre-gl.css"/>
<style>
*{{box-sizing:border-box;margin:0;padding:0}}
body{{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;background:#0f172a;color:#e2e8f0;min-height:100vh}}
a{{color:inherit;text-decoration:none}}
.header{{background:linear-gradient(135deg,#1e3a5f,#0f172a);padding:20px 16px 16px;border-bottom:1px solid #1e293b}}
.header h1{{font-size:1.25rem;font-weight:700;color:#f1f5f9}}
.header .sub{{font-size:0.8rem;color:#94a3b8;margin-top:3px}}
.pills{{display:flex;gap:8px;flex-wrap:wrap;margin-top:10px}}
.pill{{display:inline-block;padding:4px 12px;border-radius:20px;font-size:0.75rem;font-weight:600}}
.pill-blue{{background:#1e3a5f;border:1px solid #3b82f6;color:#93c5fd}}
.pill-green{{background:#052e16;border:1px solid #22c55e;color:#86efac}}
.wrap{{max-width:900px;margin:0 auto;padding:14px}}
.sec{{font-size:0.68rem;font-weight:700;text-transform:uppercase;letter-spacing:.08em;color:#475569;margin:22px 0 8px}}
.cards{{display:grid;grid-template-columns:repeat(auto-fit,minmax(120px,1fr));gap:8px}}
.card{{background:#1e293b;border-radius:10px;padding:12px;border:1px solid #334155}}
.card .lbl{{font-size:0.65rem;color:#64748b;text-transform:uppercase;letter-spacing:.05em;margin-bottom:5px}}
.card .val{{font-size:1.5rem;font-weight:700;color:#f1f5f9;line-height:1}}
.card .sub2{{font-size:0.7rem;color:#94a3b8;margin-top:2px}}
.tr-wrap{{display:grid;grid-template-columns:auto 1fr;gap:8px;align-items:start}}
.tr-card{{background:#1e293b;border-radius:10px;padding:14px 16px;border:2px solid {tr_color};min-width:110px;text-align:center}}
.tr-card .lbl{{font-size:0.65rem;color:#64748b;text-transform:uppercase;letter-spacing:.05em;margin-bottom:6px}}
.tr-card .score{{font-size:2.8rem;font-weight:800;color:{tr_color};line-height:1}}
.tr-card .level{{font-size:0.8rem;color:{tr_color};font-weight:700;margin-top:3px;text-transform:uppercase}}
.coach-card{{background:#1e293b;border-radius:10px;padding:16px;border-left:3px solid #3b82f6}}
.coach-card p{{font-size:0.88rem;line-height:1.65;color:#cbd5e1}}
.coach-card p+p{{margin-top:8px}}
.coach-card strong{{color:#f1f5f9}}
.box{{background:#1e293b;border-radius:10px;padding:14px;border:1px solid #334155;margin-bottom:8px}}
.box h3{{font-size:0.68rem;font-weight:700;text-transform:uppercase;letter-spacing:.05em;color:#475569;margin-bottom:10px}}
table{{width:100%;border-collapse:collapse;font-size:0.78rem}}
th{{text-align:left;color:#475569;font-weight:600;font-size:0.65rem;text-transform:uppercase;letter-spacing:.04em;padding:5px 6px;border-bottom:1px solid #334155}}
td{{padding:7px 6px;border-bottom:1px solid #1e293b;color:#cbd5e1}}
tr:last-child td{{border-bottom:none}}
.phase{{display:flex;justify-content:space-between;align-items:center;padding:8px 12px;border-radius:8px;margin-bottom:5px;gap:12px}}
.phase-past{{background:#0f172a;opacity:.5}}
.phase-current{{background:#1e3a5f;border:1px solid #3b82f6}}
.phase-future{{background:#1e293b}}
.phase-left{{display:flex;align-items:center;gap:8px;min-width:130px}}
.phase-name{{font-size:0.82rem;font-weight:600;color:#e2e8f0}}
.phase-past .phase-name{{color:#475569}}
.phase-right{{display:flex;flex-direction:column;align-items:flex-end;gap:2px}}
.phase-dates{{font-size:0.68rem;color:#64748b}}
.phase-focus{{font-size:0.73rem;color:#94a3b8;text-align:right}}
.phase-current .phase-focus{{color:#93c5fd}}
.now-tag{{background:#3b82f6;color:#fff;font-size:0.6rem;font-weight:700;padding:2px 6px;border-radius:4px;text-transform:uppercase}}
.run-review{{background:#1e293b;border-radius:10px;padding:14px;border:1px solid #334155;margin-bottom:8px}}
.run-header{{margin-bottom:12px}}
.run-title{{font-size:1rem;font-weight:700;color:#f1f5f9}}
.run-date{{font-size:0.72rem;color:#64748b;margin-top:2px}}
.run-stat-row{{display:flex;flex-wrap:wrap;gap:10px;margin-top:10px}}
.run-stat{{display:flex;flex-direction:column;min-width:60px}}
.rs-val{{font-size:0.95rem;font-weight:700;color:#f1f5f9}}
.rs-lbl{{font-size:0.62rem;color:#64748b;text-transform:uppercase;letter-spacing:.04em;margin-top:1px}}
.run-zones{{margin:10px 0}}
.run-zones-title{{font-size:0.65rem;font-weight:700;text-transform:uppercase;letter-spacing:.05em;color:#475569;margin-bottom:8px}}
.run-verdict{{background:#0f172a;border-radius:8px;padding:10px 12px;font-size:0.82rem;color:#94a3b8;margin-top:10px;line-height:1.5}}
.footer{{font-size:0.65rem;color:#334155;text-align:center;padding:20px 0 12px}}
@media(max-width:520px){{
  .tr-wrap{{grid-template-columns:1fr}}
  .cards{{grid-template-columns:repeat(2,1fr)}}
  .phase-right{{display:none}}
}}
</style>
</head>
<body>
<div class="header">
<div style="max-width:900px;margin:0 auto">
  <h1>🏃 {context.get('athlete_name','Reuben')} · Training Dashboard</h1>
  <div class="sub">{context.get('race_name','Race')} · {context.get('target_time','')}</div>
  <div class="pills">
    <span class="pill pill-blue">🏃 {days_to_race} days to BYD Marathon (est. 5 Dec 2027)</span>
    <span class="pill pill-green">{('🥇 ' + str((today.fromisoformat(context['ippt_deadline']) - today).days) + ' days to IPPT cutoff (18 Feb)') if today.isoformat() <= context.get('ippt_deadline', '') else '🥇 IPPT window closed'}</span>
    <span class="pill pill-green">Synced {datetime.now(timezone(timedelta(hours=8))).strftime('%d %b %Y %I:%M %p')} SGT</span>
  </div>
</div>
</div>

<div class="wrap">

<div class="sec">Today's Recovery</div>
<div class="tr-wrap">
  <div class="tr-card">
    <div class="lbl">Readiness</div>
    <div class="score">{tr_score if tr_score is not None else '—'}</div>
    <div class="level">{tr_level.replace('_',' ')}</div>
  </div>
  <div class="cards" style="margin:0">
    <div class="card"><div class="lbl">Resting HR</div><div class="val">{rhr}</div><div class="sub2">bpm</div></div>
    <div class="card"><div class="lbl">Body Battery</div><div class="val">{bb_hi}</div><div class="sub2">peak · {bb_lo} low</div></div>
    <div class="card"><div class="lbl">Stress</div><div class="val">{stress}</div><div class="sub2">avg</div></div>
    <div class="card"><div class="lbl">Steps</div><div class="val" style="font-size:1.1rem">{steps}</div><div class="sub2">today</div></div>
    <div class="card"><div class="lbl">Intensity</div><div class="val">{intensity_str}</div><div class="sub2">min (mod+vig)</div></div>
    <div class="card"><div class="lbl">Active Cal</div><div class="val">{active_cal_str}</div><div class="sub2">kcal</div></div>
    <div class="card"><div class="lbl">Distance</div><div class="val">{distance_str}</div><div class="sub2">km run today</div></div>
    <div class="card"><div class="lbl">Floors</div><div class="val">{floors_str}</div><div class="sub2">ascended</div></div>
    <div class="card"><div class="lbl">Training Load</div><div class="val" style="font-size:1.1rem;color:{acwr_color}">{acwr_s}</div><div class="sub2">ACWR · {acwr_status}</div></div>
    <div class="card"><div class="lbl">IPPT Latest</div><div class="val" style="font-size:1.1rem;color:#f59e0b">{ippt_card_val}</div><div class="sub2">{ippt_card_sub}</div></div>
    <div class="card"><div class="lbl">VO2 Max</div><div class="val">{vo2_s}</div><div class="sub2">ml/kg/min</div></div>
    <div class="card"><div class="lbl">Heat Adapt</div><div class="val">{heat_s}</div><div class="sub2">acclimatised</div></div>
    <div class="card"><div class="lbl">Status</div><div class="val" style="font-size:0.85rem;padding-top:4px">{training_status}</div><div class="sub2">Garmin</div></div>
  </div>
</div>

{plan_html}
{marathon_estimate_html(data, context)}
<div class="sec">Daily Coach</div>
<div class="coach-card">
  {coach_html}
</div>

<div class="sec">Latest Run Review</div>
{run_review_html if run_review_html else '<div class="box" style="color:#475569;font-size:0.85rem">No recent run data yet.</div>'}

<div class="sec">Latest Route — {route_name} ({route_date})</div>
<div class="box"><div id="routemap" style="height:300px;border-radius:8px"></div></div>

<div class="sec">14-Day Trends</div>
<div class="box"><h3>Body Battery</h3><canvas id="bb" height="75"></canvas></div>
<div class="box"><h3>Training Readiness</h3><canvas id="tr" height="75"></canvas></div>
<div class="box"><h3>Resting Heart Rate</h3><canvas id="rhr" height="75"></canvas></div>
<div class="box"><h3>Stress (avg)</h3><canvas id="stress" height="75"></canvas></div>
<div class="box"><h3>Sleep (hours)</h3><canvas id="sleep" height="75"></canvas></div>
<div class="box"><h3>HRV (overnight avg)</h3><canvas id="hrv" height="75"></canvas></div>
<div class="box"><h3>IPPT Progress (push-ups &amp; sit-ups: left · 2.4km min: right)</h3><canvas id="hmpred" height="75"></canvas></div>
<div class="box"><h3>Monthly Running Mileage (km)</h3><canvas id="mileage" height="75"></canvas></div>

<div class="sec">Recent Activities</div>
<div class="box" style="overflow-x:auto">
  <table>
    <thead><tr><th>Date</th><th>Name</th><th>Dist</th><th>Pace</th><th>Avg HR</th><th>Time</th><th>TE</th></tr></thead>
    <tbody>{acts_rows}</tbody>
  </table>
</div>

<div class="sec">Training Plan</div>
<div class="box">
  {phase_html}
</div>

<div class="footer">Garmin Connect · auto-synced hourly 7 AM – 12 AM SGT</div>
</div>

<script>
CHART_JS_PLACEHOLDER
</script>
</body>
</html>"""

    js = (
        "const LB=" + labels + ";\n"
        "const opt=(ymin,ymax)=>({"
        '"responsive":true,'
        '"plugins":{"legend":{"labels":{"color":"#64748b","font":{"size":10}}}},'
        '"scales":{"x":{"ticks":{"color":"#475569","font":{"size":10}},"grid":{"color":"#1e293b"}},'
        '"y":{"ticks":{"color":"#475569","font":{"size":10}},"grid":{"color":"#334155"},"min":ymin,"max":ymax}}'
        "});\n"
        "new Chart(document.getElementById('bb'),{"
        '"type":"line","data":{"labels":LB,"datasets":['
        '{"label":"Peak","data":' + chart_bb_high + ',"borderColor":"#10b981","backgroundColor":"rgba(16,185,129,.1)","fill":true,"tension":.35,"pointRadius":3},'
        '{"label":"Low","data":' + chart_bb_low + ',"borderColor":"#f59e0b","backgroundColor":"rgba(245,158,11,.05)","fill":true,"tension":.35,"pointRadius":3}'
        ']},"options":opt(0,100)});\n'
        "new Chart(document.getElementById('tr'),{"
        '"type":"line","data":{"labels":LB,"datasets":['
        '{"label":"Readiness","data":' + chart_tr + ',"borderColor":"#3b82f6","backgroundColor":"rgba(59,130,246,.1)","fill":true,"tension":.35,"pointRadius":3}'
        ']},"options":opt(0,100)});\n'
        "new Chart(document.getElementById('rhr'),{"
        '"type":"line","data":{"labels":LB,"datasets":['
        '{"label":"RHR","data":' + chart_rhr + ',"borderColor":"#ef4444","backgroundColor":"rgba(239,68,68,.1)","fill":true,"tension":.35,"pointRadius":3}'
        ']},"options":opt()});\n'
        "new Chart(document.getElementById('stress'),{"
        '"type":"line","data":{"labels":LB,"datasets":['
        '{"label":"Stress","data":' + chart_stress + ',"borderColor":"#a855f7","backgroundColor":"rgba(168,85,247,.1)","fill":true,"tension":.35,"pointRadius":3}'
        ']},"options":opt(0,100)});\n'
        "new Chart(document.getElementById('sleep'),{"
        '"type":"bar","data":{"labels":LB,"datasets":['
        '{"label":"Deep","data":' + chart_sleep_deep + ',"backgroundColor":"#1e40af"},'
        '{"label":"Light","data":' + chart_sleep_light + ',"backgroundColor":"#60a5fa"},'
        '{"label":"REM","data":' + chart_sleep_rem + ',"backgroundColor":"#a78bfa"},'
        '{"label":"Awake","data":' + chart_sleep_awake + ',"backgroundColor":"#f87171"}'
        ']},"options":{"responsive":true,"plugins":{"legend":{"labels":{"color":"#64748b","font":{"size":10}}}},'
        '"scales":{"x":{"stacked":true,"ticks":{"color":"#475569","font":{"size":10}},"grid":{"color":"#1e293b"}},'
        '"y":{"stacked":true,"ticks":{"color":"#475569","font":{"size":10}},"grid":{"color":"#334155"},"beginAtZero":true}}}});\n'
        "new Chart(document.getElementById('hrv'),{"
        '"type":"line","data":{"labels":LB,"datasets":['
        '{"label":"HRV","data":' + chart_hrv + ',"borderColor":"#14b8a6","backgroundColor":"rgba(20,184,166,.1)","fill":true,"tension":.35,"pointRadius":3}'
        ']},"options":opt()});\n'
        "new Chart(document.getElementById('hmpred'),{"
        '"type":"line","data":{"labels":' + chart_ippt_labels + ',"datasets":['
        '{"label":"Push-ups","data":' + chart_ippt_pu + ',"borderColor":"#3b82f6","backgroundColor":"rgba(59,130,246,.1)","tension":.3,"pointRadius":4,"yAxisID":"y"},'
        '{"label":"Sit-ups","data":' + chart_ippt_su + ',"borderColor":"#10b981","backgroundColor":"rgba(16,185,129,.1)","tension":.3,"pointRadius":4,"yAxisID":"y"},'
        '{"label":"2.4km (min)","data":' + chart_ippt_run + ',"borderColor":"#f59e0b","borderDash":[5,3],"tension":.3,"pointRadius":4,"yAxisID":"y1"}'
        ']},"options":{"responsive":true,"plugins":{"legend":{"labels":{"color":"#64748b","font":{"size":10}}}},'
        '"scales":{"x":{"ticks":{"color":"#475569","font":{"size":10}},"grid":{"color":"#1e293b"}},'
        '"y":{"position":"left","ticks":{"color":"#475569","font":{"size":10}},"grid":{"color":"#334155"},"beginAtZero":true},'
        '"y1":{"position":"right","reverse":true,"ticks":{"color":"#f59e0b","font":{"size":10}},"grid":{"drawOnChartArea":false}}}}});\n'
        "new Chart(document.getElementById('mileage'),{"
        '"type":"bar","data":{"labels":' + chart_mile_labels + ',"datasets":['
        '{"label":"km","data":' + chart_mile_values + ',"backgroundColor":"rgba(59,130,246,.6)","borderColor":"#3b82f6","borderWidth":1,"borderRadius":4}'
        ']},"options":{"responsive":true,"plugins":{"legend":{"display":false}},"scales":{"x":{"ticks":{"color":"#475569","font":{"size":10}},"grid":{"color":"#1e293b"}},"y":{"ticks":{"color":"#475569","font":{"size":10}},"grid":{"color":"#334155"},"beginAtZero":true}}}});\n'
        # deck.gl 3D route map
        "var pts=" + route_points + ";\n"
        "if(pts.length>0){"
        "var lats=pts.map(function(p){return p[0]}),lons=pts.map(function(p){return p[1]});"
        "var cLat=(Math.min.apply(null,lats)+Math.max.apply(null,lats))/2;"
        "var cLon=(Math.min.apply(null,lons)+Math.max.apply(null,lons))/2;"
        "var path=pts.map(function(p){return[p[1],p[0]]});"  # deck.gl uses [lon,lat]
        "new deck.DeckGL({"
        "container:'routemap',"
        "mapStyle:'https://basemaps.cartocdn.com/gl/dark-matter-gl-style/style.json',"
        "initialViewState:{longitude:cLon,latitude:cLat,zoom:14,pitch:45,bearing:-20},"
        "controller:true,"
        "layers:["
        "new deck.PathLayer({id:'route',data:[{path:path}],getPath:function(d){return d.path},"
        "getColor:[59,130,246],getWidth:4,widthMinPixels:3,widthScale:1,capRounded:true,jointRounded:true}),"
        "new deck.ScatterplotLayer({id:'markers',data:["
        "{position:path[0],color:[16,185,129]},{position:path[path.length-1],color:[239,68,68]}"
        "],getPosition:function(d){return d.position},getFillColor:function(d){return d.color},"
        "getRadius:30,radiusMinPixels:6})"
        "],"
        "parameters:{depthTest:false}"
        "});"
        "}else{document.getElementById('routemap').innerHTML='<p style=\"color:#64748b;text-align:center;padding:2em\">No route data</p>';}\n"
    )
    return html.replace("CHART_JS_PLACEHOLDER", js)


if __name__ == "__main__":
    DOCS_DIR.mkdir(exist_ok=True)
    data = load_data()
    context = load_context()
    coach_note_file = SCRIPT_DIR / "garmin" / "coach_note.md"
    if coach_note_file.exists():
        print("Using Claude coach note...")
        coaching = coach_note_file.read_text().strip()
    else:
        print("Generating rule-based coaching text...")
        coaching = get_coaching(data, context)
    print("Generating dashboard...")
    html = generate_html(data, context, coaching)
    OUTPUT_FILE.write_text(html)
    print(f"Dashboard written → {OUTPUT_FILE}")
