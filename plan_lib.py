#!/usr/bin/env python3
"""Daily plan + check-in logic shared by the dashboard and the coach.

- plan.json            weekly template per training phase (0=Mon..6=Sun)
- garmin/checkins.json ticks saved from the dashboard (via GitHub Action)
- Garmin activities auto-tick 'run' and 'strength' tasks
"""
import json, os
from datetime import date, datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
RUN_TYPES = {"running", "trail_running", "treadmill_running", "track_running", "ultra_running"}
STRENGTH_TYPES = {"strength_training", "hiit", "indoor_cardio", "cardio", "functional_strength_training", "calisthenics"}
REPO = "reubenchuaa/garmin-ai"


def _load(path, default):
    try:
        return json.load(open(os.path.join(HERE, path)))
    except Exception:
        return default


def sg_today():
    return (datetime.now(timezone.utc) + timedelta(hours=8)).date()


def phase_for(d, ctx):
    for ph in ctx.get("training_phases", []):
        if ph["start"] <= d.isoformat() <= ph["end"]:
            return ph["name"]
    return None


def tasks_for(d, ctx, plan=None):
    plan = plan or _load("plan.json", {})
    ph = phase_for(d, ctx)
    if ph is None:
        return None, []          # outside any planned phase: no checklist
    days = plan.get("phases", {}).get(ph, None)
    if days is None:
        return ph, plan.get("default", [])   # e.g. trip / deadline phases
    return ph, days.get(str(d.weekday()), [])


def auto_done(d, tasks, activities):
    """Task ids that Garmin can confirm for date d."""
    ds = d.isoformat()
    day = [a for a in activities if (a.get("startTimeLocal") or "")[:10] == ds]
    run_km = sum(a.get("distance", 0) for a in day if a.get("activityType", {}).get("typeKey") in RUN_TYPES) / 1000
    strength_min = sum(a.get("duration", 0) for a in day if a.get("activityType", {}).get("typeKey") in STRENGTH_TYPES) / 60
    done = []
    for t in tasks:
        if t["kind"] == "run" and run_km >= t.get("min_km", 3.0):
            done.append(t["id"])
        elif t["kind"] == "strength" and strength_min >= 15:
            done.append(t["id"])
    return done


def _checkin_done(d, checkins):
    return list((checkins.get(d.isoformat()) or {}).get("done", []))


def _library(plan):
    lib = {}
    for days in plan.get("phases", {}).values():
        for ts in days.values():
            for t in ts:
                lib.setdefault(t["id"], t)
    return lib


def adaptive_days(plan, today):
    """Coach-written plan (garmin/adaptive_plan.json), validated. {} if missing, stale or malformed."""
    try:
        raw = _load("garmin/adaptive_plan.json", {})
        if not 0 <= (today - date.fromisoformat(raw["generated"])).days <= 1:
            return {}
        lib, out = _library(plan), {}
        for ds, items in raw["days"].items():
            tasks = []
            for it in items[:4]:
                base = lib.get(str(it.get("id")), {})
                label = str(it.get("label") or base.get("label") or "")[:70]
                if not label:
                    continue
                t = {"id": str(it.get("id", ""))[:40], "label": ("\u2705 " if it.get("done") is True else "") + label,
                     "detail": str(it.get("detail") or "")[:220], "kind": base.get("kind", "manual")}
                # library how-to only when the session is unchanged, so steps never contradict the new distance
                if label == base.get("label"):
                    t["steps"] = base.get("steps", [])
                    t["detail"] = t["detail"] or base.get("detail", "")
                tasks.append(t)
            if tasks:
                out[ds] = tasks
        return out
    except Exception:
        return {}


def render(data, ctx, today=None):
    """HTML + JS block for the dashboard. Day is chosen client-side (SGT) so it never shows a stale 'today'."""
    today = today or sg_today()
    plan = _load("plan.json", {})
    checkins = _load("garmin/checkins.json", {})
    acts = data.get("activities", [])
    P, D = {}, {}
    adapted = adaptive_days(plan, today)
    for off in range(-1, 9):
        d = today + timedelta(days=off)
        ph, ts = tasks_for(d, ctx, plan)
        ts = adapted.get(d.isoformat(), ts)
        P[d.isoformat()] = {"phase": ph or "", "dow": d.strftime("%a %d %b"), "tasks": ts}
        if off <= 0:
            D[d.isoformat()] = {"auto": auto_done(d, ts, acts), "server": _checkin_done(d, checkins)}
    blob = lambda o: json.dumps(o, ensure_ascii=False).replace("</", "<\\/")
    return """
<div class="sec">Today's Plan</div>
<div class="box" id="planbox">
  <div id="plan-head" style="display:flex;justify-content:space-between;align-items:baseline;gap:8px;flex-wrap:wrap"></div>
  <div id="plan-today" style="margin-top:10px"></div>
</div>
<div class="sec">Next 7 Days</div>
<div class="box" id="plan-week" style="font-size:.82rem;line-height:1.5"></div>
<script>
(function(){
var PLAN=""" + blob(P) + """, DONE=""" + blob(D) + """, REPO='""" + REPO + """';
function sg(off){return new Date(Date.now()+8*3600*1000+off*86400000).toISOString().slice(0,10);}
var today=sg(0);
var info=PLAN[today];
var head=document.getElementById('plan-head'), box=document.getElementById('plan-today');
function esc(s){return String(s).replace(/[&<>"]/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c];});}
function stepsHtml(t){if(!t.steps||!t.steps.length)return '';
  return '<details data-sid="'+esc(t.id)+'" style="margin:6px 0 0 30px"><summary style="cursor:pointer;font-size:.78rem;color:#60a5fa">How to do it</summary><ol style="margin:6px 0 0 18px;padding:0;font-size:.78rem;color:#cbd5e1;line-height:1.55">'
   +t.steps.map(function(x){return '<li style="margin-bottom:4px">'+esc(x)+'</li>';}).join('')+'</ol></details>';}
function draw(){
  if(!info||!info.tasks.length){head.innerHTML='<b>'+(info?esc(info.dow):'Today')+'</b><span style="font-size:.75rem;color:#94a3b8">Nothing planned</span>';box.innerHTML='';return;}
  head.innerHTML='<span style="font-weight:700;font-size:1rem">'+esc(info.dow)+'</span><span style="font-size:.75rem;color:#94a3b8">'+esc(info.phase)+'</span>';
  box.innerHTML=info.tasks.map(function(t){
    return '<div style="padding:9px 0;border-top:1px solid #1e293b"><span style="font-weight:600;color:#e2e8f0">'+esc(t.label)+'</span>'
      +'<span style="display:block;font-size:.76rem;color:#94a3b8">'+esc(t.detail)+'</span>'+stepsHtml(t).replace('margin:6px 0 0 30px','margin:6px 0 0 0')+'</div>';
  }).join('');
}
draw();
var wk=document.getElementById('plan-week'),h='';
for(var o=1;o<=7;o++){var d=sg(o),p=PLAN[d];if(!p)continue;
  h+='<div style="padding:7px 0;border-top:1px solid #1e293b"><b>'+esc(p.dow)+'</b> <span style="color:#64748b;font-size:.72rem">'+esc(p.phase)+'</span><br><span style="color:#cbd5e1">'
   +p.tasks.map(function(t){return esc(t.label);}).join(' &middot; ')+'</span></div>';}
wk.innerHTML=h;
})();
</script>
"""


def coach_block(data, ctx, today=None):
    """Plain-text summary for the coach prompt: yesterday's completion + the planned checklist ahead."""
    today = today or sg_today()
    plan = _load("plan.json", {})
    checkins = _load("garmin/checkins.json", {})
    acts = data.get("activities", [])
    out = []
    for off in range(0, 8):
        d = today + timedelta(days=off)
        ph, ts = tasks_for(d, ctx, plan)
        out.append(f"{d.isoformat()} {d.strftime('%a')} ({ph}): " + "; ".join(f"{t['id']}={t['label']}" for t in ts))
    return " | ".join(out)


if __name__ == "__main__":
    import sys
    data = _load("garmin/data.json", {"activities": []})
    ctx = _load("context.json", {})
    if len(sys.argv) > 1 and sys.argv[1] == "coach":
        print(coach_block(data, ctx))
    else:
        t = sg_today(); print(phase_for(t, ctx), [x["label"] for x in tasks_for(t, ctx)[1]])
