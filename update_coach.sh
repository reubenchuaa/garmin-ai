#!/bin/bash
# Runs on Mac wake/login — pulls latest Garmin data and updates coach note via Claude
# Uses git_safe_push.sh for reliable git operations with locking and retries.

REPO="/Users/amandakoh/garmin-ai"
PYTHON="/Users/amandakoh/opt/anaconda3/bin/python3"
CLAUDE="/opt/homebrew/bin/claude"

cd "$REPO"

# --- Pull latest ---
/bin/bash "$REPO/git_safe_push.sh" "__pull_only__" 2>/dev/null || true

# --- Sync latest Garmin data (last 3 days, 10-min timeout) ---
perl -e 'alarm 600; exec @ARGV' $PYTHON sync.py 3 2>&1 || echo "  [sync] Sync timed out or failed"

# --- Trim data.json for coach (last 60 days) ---
$PYTHON -c "
import json, sys
from datetime import date, timedelta
try:
    d = json.load(open('garmin/data.json'))
except (json.JSONDecodeError, FileNotFoundError) as e:
    print(f'Error reading data.json: {e}', file=sys.stderr)
    sys.exit(1)
cutoff = (date.today() - timedelta(days=60)).isoformat()
d['activities'] = [a for a in d.get('activities', []) if (a.get('startTimeLocal') or '')[:10] >= cutoff]
for a in d['activities']:
    a.pop('_details', None)
d['wellness'] = [w for w in d.get('wellness', []) if w.get('date', '') >= cutoff]
for w in d['wellness']:
    s = w.get('sleep', {})
    if s:
        dto = s.get('dailySleepDTO', {})
        w['sleep'] = {'dailySleepDTO': {k: dto[k] for k in ('calendarDate','sleepTimeSeconds','deepSleepSeconds','lightSleepSeconds','remSleepSeconds','awakeSleepSeconds','avgHeartRate','avgSleepStress','sleepScoreFeedback') if k in dto}, 'avgOvernightHrv': s.get('avgOvernightHrv')}
    h = w.get('hrv', {})
    if h:
        w['hrv'] = {'hrvSummary': h.get('hrvSummary', {})}
perf = d.get('performance', {})
if perf:
    latest_key = max(perf.keys())
    d['performance'] = {latest_key: perf[latest_key]}
d.pop('latest_route', None)
open('garmin/coach_data.json', 'w').write(json.dumps(d, indent=1))
" || { echo "Coach data trim failed"; exit 1; }

# --- Detect today's completed activities ---
ACTIVITY_HINT=""
NEW_ACTIVITIES=$($PYTHON -c "
import json
from datetime import date
d = json.load(open('garmin/data.json'))
today = date.today().isoformat()
# Walking activities are EXCLUDED — Reuben tracks walks on Garmin for a company
# project; they are NOT training and must never appear in the coach note.
walk_types = {'walking', 'indoor_walking', 'casual_walking', 'speed_walking'}
acts = sorted([a for a in d.get('activities', []) if (a.get('startTimeLocal') or '')[:10] == today
               and a.get('activityType', {}).get('typeKey', '') not in walk_types],
              key=lambda a: a.get('startTimeLocal',''))
run_types = {'running', 'trail_running', 'treadmill_running', 'track_running', 'ultra_running'}
for a in acts:
    dist = round(a.get('distance', 0) / 1000, 2)
    dur = round(a.get('duration', 0) / 60, 1)
    hr = a.get('averageHR', '?')
    atype = a.get('activityType', {}).get('typeKey', 'unknown')
    label = 'RUN' if atype in run_types else atype.upper()
    print(f'  [{label}] {a.get(\"startTimeLocal\",\"?\")[:16]}: {dist}km, {dur}min, avg HR {hr}')
" 2>/dev/null)

HAS_RUN=$($PYTHON -c "
import json
from datetime import date
d = json.load(open('garmin/data.json'))
today = date.today().isoformat()
run_types = {'running', 'trail_running', 'treadmill_running', 'track_running', 'ultra_running'}
acts = [a for a in d.get('activities', []) if (a.get('startTimeLocal') or '')[:10] == today
        and a.get('activityType', {}).get('typeKey', '') in run_types]
print('yes' if acts else 'no')
" 2>/dev/null)

if [ -n "$NEW_ACTIVITIES" ]; then
  if [ "$HAS_RUN" = "yes" ]; then
    ACTIVITY_HINT="
IMPORTANT: Reuben has completed activities today. ALL of these must be acknowledged — do not mention only one:
$NEW_ACTIVITIES
Mark the running session(s) as DONE ✅. Do NOT suggest another run for today.
"
  else
    ACTIVITY_HINT="
NOTE: Reuben has completed non-running activity today:
$NEW_ACTIVITIES
These are NOT running sessions. His scheduled run for today may still need to happen. Check the plan.
"
  fi
fi

# --- Pre-compute training-volume summary ---
RUN_INFO=$($PYTHON -c "
import json
from datetime import date, timedelta
d = json.load(open('garmin/data.json'))
def stats(days):
    lo = (date.today() - timedelta(days)).isoformat()
    r = [a for a in d.get('activities', []) if (a.get('startTimeLocal') or '')[:10] > lo and 'running' in a.get('activityType', {}).get('typeKey','')]
    return sum(a.get('distance',0) for a in r)/1000, len(r), max([a.get('distance',0)/1000 for a in r], default=0)
k7, n7, l7 = stats(7); k28, n28, l28 = stats(28)
print(f'Days to BYD marathon (est. 5 Dec 2027): {(date(2027,12,5)-date.today()).days}. Last 7 days: {k7:.1f}km over {n7} run(s). Last 28 days: {k28:.1f}km over {n28} run(s), longest {l28:.1f}km.')
" 2>/dev/null || echo "Run summary unavailable.")

# --- Pre-compute daily checklist + yesterday's completion (plan.json + dashboard check-ins + Garmin auto-ticks) ---
CHECKIN_INFO=$($PYTHON plan_lib.py coach 2>/dev/null || echo "Checklist data unavailable.")

# --- Pre-compute fuel/calorie data ---
FUEL_INFO=$($PYTHON -c "
import json
from datetime import date, timedelta
d = json.load(open('garmin/data.json'))
today = date.today().isoformat()
yesterday = (date.today() - timedelta(1)).isoformat()

def day_cals(dstr):
    for w in d.get('wellness', []):
        if w.get('date') == dstr:
            wl = w.get('wellness', {})
            return wl.get('totalKilocalories'), wl.get('activeKilocalories'), wl.get('bmrKilocalories')
    return None, None, None

y_total, y_active, y_bmr = day_cals(yesterday)
t_total, t_active, t_bmr = day_cals(today)

run_types = {'running','trail_running','treadmill_running','track_running','ultra_running'}
# Today's run calories
today_run_cal = sum(a.get('calories',0) for a in d.get('activities',[])
    if (a.get('startTimeLocal') or '')[:10] == today
    and a.get('activityType',{}).get('typeKey','') in run_types)

# Is today a run day (planned or done)? Use yesterday's active as proxy baseline
bmr = y_bmr or t_bmr or 1788
# Maintenance target: eat back total burn. Run day ~+400-600 over rest.
lines = []
if y_total: lines.append(f'Yesterday burned {int(y_total)} kcal total (active {int(y_active or 0)}, BMR {int(y_bmr or bmr)}).')
if today_run_cal: lines.append(f'Today run so far: {int(today_run_cal)} kcal.')
lines.append(f'BMR ~{int(bmr)} kcal. Maintenance intake target: eat back total daily burn — do NOT run a deficit (athlete wants to maintain weight and fuel training fully). Run days ~2300-2500 kcal, rest days ~2000-2100 kcal. On hard/long-run days lean slightly OVER maintenance to protect recovery and HRV.')
print(' '.join(lines))
" 2>/dev/null || echo "Calorie data unavailable.")

# --- Get today's date info for the prompt ---
TODAY_INFO=$(date '+%A, %d %B %Y')

# --- Check Claude token expiry and warn if refresh token is expiring soon ---
$PYTHON -c "
import json, subprocess, sys
from datetime import datetime, timezone
try:
    result = subprocess.run(
        ['security', 'find-generic-password', '-s', 'Claude Code-credentials', '-a', 'amandakoh', '-w'],
        capture_output=True, text=True, timeout=5
    )
    if result.returncode != 0:
        sys.exit(0)
    cred = json.loads(result.stdout.strip())
    oauth = cred.get('claudeAiOauth', {})
    ref_exp_ms = oauth.get('refreshTokenExpiresAt')
    if not ref_exp_ms:
        sys.exit(0)
    expires = datetime.fromtimestamp(int(ref_exp_ms)/1000, tz=timezone.utc)
    now = datetime.now(tz=timezone.utc)
    days_left = (expires - now).days
    if days_left <= 3:
        import subprocess as sp
        msg = f'Claude login expires in {days_left} day(s)! Open Terminal and run: claude /login'
        sp.run(['osascript', '-e', f'display notification \"{msg}\" with title \"Garmin AI Coach\" sound name \"Ping\"'], check=False)
        print(f'  [auth] WARNING: Claude refresh token expires in {days_left} days — please run: claude /login')
    else:
        print(f'  [auth] Token OK — refresh token valid for {days_left} more days')
except Exception as e:
    pass
" 2>/dev/null || true

# --- Run Claude to generate coach note (5-min timeout) ---
# Write to a temp file first so we never corrupt the real note
TMPNOTE=$(mktemp /tmp/coach_note.XXXXXX)

# --- Build the coach prompt (shared between first attempt and retry) ---
COACH_PROMPT="
You are Reuben's running coach. The only goal is the BYD Singapore International Marathon 2027, full 42.2km, sub 4:00 (5:41/km), date estimated 5 Dec 2027. Prescribe for TODAY's phase in context.json and never schedule training that conflicts with its away dates. Do not mention IPPT or snowboard preparation.
$ACTIVITY_HINT

COACHING RULES (evidence-based):
- About 80% easy running (HR <= 135, Singapore heat). Weekly volume up no more than ~10% with a lighter 4th week. One long run a week. Add marathon-pace and quality work only once the base supports it.
- 2 gym sessions a week for running strength; keep light step-downs/glute work for the medial knee.
- He is lean (13.2% body fat, BMI 18.9) and wants muscle: never prescribe a calorie deficit; ~90-110g protein a day.
- ACWR 0.8-1.3 is the safe zone. Never two hard days in a row. Training Readiness < 40 or resting HR > 5 bpm above ~47 means easy or rest.
- Treat sub 4:00 as provisional until a half-marathon tune-up supports it.
- Walking activities are a company project, not training: ignore them.
- Be firm, encouraging, data-driven and honest about gaps.

TODAY IS $TODAY_INFO. The previous note was written for a different day; never copy its dates.

RUNNING DATA (use these exact numbers): $RUN_INFO

PLANNED SESSIONS (weekly template shown on his dashboard): $CHECKIN_INFO
- The template is a GUIDE. Judge what was actually done from Garmin: if he swapped days or did a session early, do not repeat it; move the displaced session sensibly. Never call a gym item missed just because Garmin does not show it.

Read garmin/coach_data.json and context.json. Read garmin/coach_note.md only for session consistency.
Use the latest performance data (ACWR, training status, VO2max, race_pred_marathon) and the last 7 days of wellness.

ADAPTIVE PLAN FILE: also write garmin/adaptive_plan.json (valid JSON only) with today and the next 7 days, adapted to what he ACTUALLY did and his recovery. Format: {\"generated\":\"YYYY-MM-DD\",\"days\":{\"YYYY-MM-DD\":[{\"id\":\"easy_run\",\"label\":\"Easy run 4-5 km\",\"detail\":\"one line\",\"done\":false}]}}. generated is today. Use ids from the template; keep the template label exactly when the session is unchanged. 1-3 items per day. Mark done:true only for sessions Garmin shows were done. If he did a session early, remove it from the later day and move the displaced one; never stack missed work; keep running volume rules and at least 1 rest day a week. It must agree with the 3-Day Plan.


Write the note to garmin/coach_note.md with EXACTLY this structure:

**[Bold headline: where he stands today vs sub 4:00]**

**What your data says**
2-3 sentences: days to race, run km last 7/28 days, longest run, ACWR, notable wellness signals.

**Today's session**
Distance or exercises, HR cap or RPE, one line on purpose.

**3-Day Plan**
- Today ($TODAY_INFO): session
- Tomorrow: session
- Day after: session

**Running Build**
2 bullets: this week's km against target, and the next long run distance.

**Fuel**
First line: calories burned (from FUEL DATA) and today's intake target to MAINTAIN weight and fuel training (never a deficit; maintenance or small surplus, ~90-110g protein, protein-forward on lifting days). Then a full-day Singaporean meal breakdown as bullets \"- Meal: dish — ~kcal\" (Breakfast, Lunch, Snack, Dinner, Evening), ending \"Total ≈ X kcal\". Scale to training load. Close with ONE relatable single-dish equivalent for the training burn. Hawker reference kcal: chicken rice 600, char kway teow 740, nasi lemak 490, laksa 700, wanton mee 410, bak chor mee 500, economy rice 1-meat-2-veg 600, kaya toast set 450, roti prata 2pc+curry 400, Milo dinosaur 350, kopi 115, banana 105, yogurt 150, soy milk 100.

**Coach's take**
One motivating sentence grounded in what the data shows is possible.

FUEL DATA (use for the Fuel section): $FUEL_INFO

Under 380 words. The note itself goes to garmin/coach_note.md as markdown only (the JSON goes in its own file). No commentary, no explanation — just the note content.
"

# --- Helper: validate a coach note file ---
# Returns 0 if valid (has content + references today's date), 1 otherwise
validate_coach_note() {
  local file="$1"
  local today_day today_month today_full
  today_day=$(date '+%-d')         # e.g. "12"
  today_month=$(date '+%b')        # e.g. "Jul"
  today_full=$(date '+%A')         # e.g. "Sunday"
  local note_size
  note_size=$(wc -c < "$file" 2>/dev/null || echo 0)

  # Must be non-trivial and contain bold markers
  if [ "$note_size" -lt 100 ] || ! grep -q '\*\*' "$file" 2>/dev/null; then
    echo "  [coach] Validation FAIL: too short or no bold markers (${note_size} bytes)"
    return 1
  fi
  # Must contain today's full date (e.g. "12 July 2026" or "Jul 12") in the Today line of the 3-Day Plan
  today_year=$(date '+%Y')
  today_long=$(date '+%-d %B %Y')    # e.g. "12 July 2026"
  today_short2=$(date '+%b %-d')     # e.g. "Jul 12"
  # Look for the Today bullet in the 3-Day Plan containing today's actual date
  if grep -i "Today" "$file" 2>/dev/null | grep -q "$today_long\|$today_short2"; then
    return 0
  fi
  echo "  [coach] Validation FAIL: 3-Day Plan 'Today' line does not contain $today_long"
  return 1
}

# --- Preflight: check Claude is logged in before attempting anything ---
# Real test: Claude must answer a trivial prompt (exit 0 and reply contains "pong").
# The old check grepped for the words "login"/"auth" anywhere in the output, which gave false "not logged in".
PING_OUT=$(perl -e 'alarm 90; exec @ARGV' "$CLAUDE" -p "Reply with the single word: pong" 2>&1)
PING_RC=$?
if [ $PING_RC -ne 0 ] || ! echo "$PING_OUT" | grep -qi "pong"; then
  echo "  [coach] ERROR: Claude check failed (exit $PING_RC): $(echo "$PING_OUT" | head -2 | tr '\n' ' ' | cut -c1-200)"
  osascript -e 'display notification "Coach note not updated: Claude check failed. Run: claude /login" with title "Garmin AI Coach"' 2>/dev/null || true
  # Do NOT re-stamp the existing note; leave it unchanged so the stale timestamp is obvious
  $PYTHON generate_dashboard.py 2>/dev/null
  /bin/bash "$REPO/git_safe_push.sh" "coach-skip: not logged in $(date '+%Y-%m-%d %H:%M')" docs/index.html 2>/dev/null
  exit 0
fi

# --- Run Claude (attempt 1) ---
TMPNOTE=$(mktemp /tmp/coach_note.XXXXXX)
perl -e 'alarm 300; exec @ARGV' "$CLAUDE" --dangerously-skip-permissions -p "$COACH_PROMPT" > "$TMPNOTE" 2>/dev/null
CLAUDE_EXIT=$?
[ $CLAUDE_EXIT -ne 0 ] && echo "  [coach] Claude attempt 1 exited with code $CLAUDE_EXIT"

# --- Validate attempt 1 ---
NOTE_OK=false
if [ -f garmin/coach_note.md ] && validate_coach_note garmin/coach_note.md; then
  NOTE_OK=true
  echo "  [coach] Attempt 1 passed validation"
else
  echo "  [coach] Attempt 1 failed validation — retrying with stricter prompt..."
  # Back up the bad note so retry can overwrite it
  cp garmin/coach_note.md garmin/coach_note.md.bad 2>/dev/null || true

  RETRY_PROMPT="RETRY — your previous output was REJECTED because it contained stale dates from the previous note.

TODAY IS: $TODAY_INFO. You MUST use this exact date for 'Today' in the 3-Day Plan. Do not write any other date for today.

$COACH_PROMPT"

  perl -e 'alarm 300; exec @ARGV' "$CLAUDE" --dangerously-skip-permissions -p "$RETRY_PROMPT" > "$TMPNOTE" 2>/dev/null
  CLAUDE_EXIT=$?
  [ $CLAUDE_EXIT -ne 0 ] && echo "  [coach] Claude attempt 2 exited with code $CLAUDE_EXIT"

  if [ -f garmin/coach_note.md ] && validate_coach_note garmin/coach_note.md; then
    NOTE_OK=true
    echo "  [coach] Attempt 2 passed validation"
  else
    echo "  [coach] WARNING: Both attempts failed validation — keeping previous note"
    # Restore the better of the two bad attempts (attempt 1 may have more content)
    cp garmin/coach_note.md.bad garmin/coach_note.md 2>/dev/null || true
  fi
  rm -f garmin/coach_note.md.bad
fi

# --- Stamp and finalise if valid ---
if [ "$NOTE_OK" = true ]; then
  note_size=$(wc -c < garmin/coach_note.md)
  TIMESTAMP="_Updated: $(date '+%A, %d %b %Y at %I:%M %p SGT')_"
  sed -i '' '/^_Updated:/d' garmin/coach_note.md
  sed -i '' '/./,$!d' garmin/coach_note.md
  printf '%s\n\n%s\n' "$TIMESTAMP" "$(cat garmin/coach_note.md)" > garmin/coach_note.md
  echo "  [coach] Note finalised (${note_size} bytes)"
fi

rm -f "$TMPNOTE"

# --- Push next workout to Garmin watch ---
$PYTHON push_workout.py 2>/dev/null || echo "  [workout] Push skipped or failed"

# --- Regenerate dashboard ---
$PYTHON generate_dashboard.py 2>/dev/null

# --- Commit and push (with locking, conflict resolution, retries) ---
/bin/bash "$REPO/git_safe_push.sh" "coach: $(date '+%Y-%m-%d %H:%M')" garmin/coach_note.md docs/index.html garmin/data.json context.json garmin/adaptive_plan.json
