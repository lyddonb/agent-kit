#!/usr/bin/env bash
# Weekly Mac job: price this Mac's Claude Code logs, import last week's Vercel billing and the closed
# weeks of GitHub Actions usage into the books, and hand the rows to the weekly brief PR.
#
# The scheduled cloud run that writes the brief can't read ~/.claude/projects, the Vercel CLI is
# logged in only here, and only this Mac's gh login reads every repo's Actions runs, so this job runs
# on the Mac (launchd, hourly from Sunday 06:00 until it succeeds once, before the cloud run). It pushes
# its ledger rows to the open brief PR's branch, or opens a brief PR on a new cfo/brief-YYYY-MM-DD
# branch. The cloud run already adds its commit to an open brief PR, so each week still ends in one
# PR. It never pushes to main, merges or force-pushes.
#
# With a quality books repo (--quality-repo), a second pass books one row per skill invocation in
# this Mac's Claude Code and Cursor transcripts (quality.py book-skills) onto a quality/brief-* branch
# of that repo, the same way. It runs after the cfo rows are pushed; a failure in it never holds back
# the cfo rows and fails the job at the end.
#
# Usage:
#   weekly-claude-code.sh --install | --uninstall | --status | --run-now   # manage the launchd agent
#   weekly-claude-code.sh [--repo OWNER/NAME] [--quality-repo OWNER/NAME] [--agentfiles-lock FILE] [--dry-run]   # one run
#   weekly-claude-code.sh --scheduled [same options]   # what the agent runs every hour
#   weekly-claude-code.sh [--repo OWNER/NAME] [--quality-repo OWNER/NAME] [--agentfiles-lock FILE] --print-plist
# --repo defaults to the GitHub remote of the books checkout in $CFO_BOOKS.
# --quality-repo defaults to the GitHub remote of the checkout in $QUALITY_BOOKS; with neither, the
# skill-use pass is skipped. --agentfiles-lock is the agentfiles.lock skill versions come from; it
# defaults to $AGENTFILES_LOCK, else $AGENTFILES_HOME/agentfiles.lock when that exists, and --install
# writes the path into the agent, whose environment has neither variable. Without a lock, versions
# are empty.
# The quality books need books/skill-uses.csv (header only is fine).
# --scheduled runs only from Sunday 06:00 to Monday 23:59 in $CFO_TZ, and only until one run of that
# window has finished without a failure (its Sunday's date is kept in a stamp file). It skips a brief
# dark wake, when the Mac woke with no display less than 15 minutes ago and may sleep again mid-run,
# and the next hour tries again. A dark wake that has lasted longer is being held awake, and the job
# runs. A failed run leaves no stamp, so the next hour retries it. Outside those cases it prints nothing.
# --run-now starts the agent's --scheduled command, so outside the window or once the week is done it
# says so and starts nothing.
#
# Every git command runs with the user's and the system's git configuration off, and uv with
# --no-config from a folder outside the clones, so a file committed to a books repo cannot configure
# either. The clones and pushes use gh's login over https. The commits are authored by
# "agent-kit cfo weekly job", and a commit that holds any file but the ones the pass writes
# (ledger/charges.csv and ledger/actions.csv; books/skill-uses.csv in the skill-use pass) is not pushed.
#
# Needs git, gh (logged in) and uv; Vercel billing also needs the vercel CLI, logged in (without it,
# that part is skipped). Test hooks: CFO_CLONE_URL (clone from here instead of GitHub),
# CFO_LOGS (Claude Code logs dir), CFO_CLAUDE_SETTINGS (settings file --install edits), CFO_JOB_PATH (the agent's PATH), CFO_PYTHON (a Python 3.10+ instead of uv), CFO_TZ (default America/Denver),
# CFO_UTC_TODAY (the UTC date that picks the Vercel week and closes the Actions and skill-use weeks),
# CFO_GH (the gh that reads Actions runs; default: gh on PATH). --scheduled:
# CFO_NOW (the local date-time to use as now, like 2026-11-22T07:00), CFO_STATE_DIR (where the stamp
# cfo-claude-code.done lives; default ~/Library/Application Support/agent-kit), CFO_PMSET (the pmset
# to ask; default /usr/bin/pmset), CFO_SYSCTL (the sysctl to ask when the Mac last woke; default
# /usr/sbin/sysctl). Skill-use
# pass: QUALITY_BOOKS (checkout whose remote --quality-repo defaults to), QUALITY_CLONE_URL (clone
# the quality books from here), QUALITY_PY (quality.py; default: bstack's, next to this plugin),
# CFO_CURSOR_LOGS (Cursor logs dir).
set -Eeuo pipefail

# The user's and the system's git configuration are off for this job and for the git that books.py
# and quality.py start, so nothing a books repo holds can pick a program for git to run.
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 GIT_ATTR_NOSYSTEM=1
GIT_NAME="agent-kit cfo weekly job"
GIT_EMAIL="agent-kit-cfo@users.noreply.github.com"
# The one place git is spelled out: no hooks, no fsmonitor, gh's login as the only credential helper,
# and the job's own name on its commits.
git_safe() {
  git -c core.hooksPath=/dev/null -c core.fsmonitor=false -c credential.helper= -c 'credential.helper=!gh auth git-credential' \
    -c "user.name=$GIT_NAME" -c "user.email=$GIT_EMAIL" "$@"
}
# Git in the clone the job is working on: CLONE is the cfo books, or the quality books in the skill-use pass.
CLONE=""
g() { git_safe -C "$CLONE" "$@"; }
# Fails unless the commit just made changes exactly the files named.
commit_holds_only() {
  [ "$(g diff --name-only HEAD~1 HEAD | sort)" = "$(printf '%s\n' "$@" | sort)" ] \
    || fail "the commit holds a file other than $*; nothing pushed"
}

HERE=$(cd "$(dirname "$0")" && pwd)
SELF="$HERE/$(basename "$0")"
BOOKS_PY="$HERE/books.py"
LABEL=dev.agent-kit.cfo-claude-code
TZNAME=${CFO_TZ:-America/Denver}
REPO=""
QUALITY_REPO=""
LOCK=""
DRY_RUN=0
PRINT_PLIST=0
SCHEDULED=0

PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOGFILE="$HOME/Library/Logs/cfo-claude-code.log"
JOB_PATH=${CFO_JOB_PATH:-/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:/usr/bin:/bin}
DOMAIN="gui/$(id -u)"
ACTION=run

usage() { sed -n '/^# Usage:/,/^# The quality books need/p' "$SELF" | sed 's/^# \{0,3\}//' >&2; exit 2; }
while [ $# -gt 0 ]; do
  case "$1" in
    --repo) REPO=${2:-}; shift 2 ;;
    --quality-repo) QUALITY_REPO=${2:-}; shift 2 ;;
    --agentfiles-lock) LOCK=${2:-}; [ -n "$LOCK" ] || usage; shift 2 ;;
    --dry-run) DRY_RUN=1; shift ;;
    --print-plist) PRINT_PLIST=1; shift ;;
    --scheduled) SCHEDULED=1; shift ;;
    --install) ACTION=install; shift ;;
    --uninstall) ACTION=uninstall; shift ;;
    --status) ACTION=status; shift ;;
    --run-now) ACTION=run-now; shift ;;
    *) usage ;;
  esac
done
if [ -z "$REPO" ] && [ "$ACTION" != uninstall ] && [ "$ACTION" != status ] && [ "$ACTION" != run-now ]; then
  [ -n "${CFO_BOOKS:-}" ] || { echo "No --repo given and CFO_BOOKS isn't set. Pass --repo OWNER/NAME, or set CFO_BOOKS to the books checkout." >&2; exit 2; }
  BOOKS_DIR=$CFO_BOOKS
  url=$(git_safe -C "$BOOKS_DIR" remote get-url origin 2>/dev/null) \
    || { echo "No --repo given and no git remote in $BOOKS_DIR. Pass --repo OWNER/NAME." >&2; exit 2; }
  REPO=$(printf '%s' "$url" | sed -E 's#^(https://github\.com/|git@github\.com:|ssh://git@github\.com/)##; s#\.git$##')
fi
if [ -z "$QUALITY_REPO" ] && [ -n "${QUALITY_BOOKS:-}" ] && [ "$ACTION" != uninstall ] && [ "$ACTION" != status ] && [ "$ACTION" != run-now ]; then
  url=$(git_safe -C "$QUALITY_BOOKS" remote get-url origin 2>/dev/null) \
    || { echo "QUALITY_BOOKS is set but $QUALITY_BOOKS has no git remote. Pass --quality-repo OWNER/NAME." >&2; exit 2; }
  QUALITY_REPO=$(printf '%s' "$url" | sed -E 's#^(https://github\.com/|git@github\.com:|ssh://git@github\.com/)##; s#\.git$##')
fi
case "$ACTION" in uninstall|status|run-now) ;; *)
  [[ "$REPO" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || { echo "Not a GitHub OWNER/NAME: $REPO" >&2; usage; }
  [ -z "$QUALITY_REPO" ] || [[ "$QUALITY_REPO" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] \
    || { echo "Not a GitHub OWNER/NAME: $QUALITY_REPO" >&2; usage; } ;;
esac
# The lock for skill versions: the flag, else the environment. An installed agent has only the flag.
if [ -z "$LOCK" ]; then
  if [ -n "${AGENTFILES_LOCK:-}" ]; then LOCK=$AGENTFILES_LOCK
  elif [ -n "${AGENTFILES_HOME:-}" ] && [ -f "$AGENTFILES_HOME/agentfiles.lock" ]; then LOCK=$AGENTFILES_HOME/agentfiles.lock
  fi
fi
QUALITY_ARGS=()
if [ -n "$QUALITY_REPO" ]; then
  QUALITY_ARGS=(--quality-repo "$QUALITY_REPO")
  if [ -n "$LOCK" ]; then
    [ -f "$LOCK" ] || { echo "Not a file: $LOCK (--agentfiles-lock, AGENTFILES_LOCK or AGENTFILES_HOME)" >&2; exit 2; }
    LOCK=$(cd "$(dirname "$LOCK")" && pwd)/$(basename "$LOCK")
    QUALITY_ARGS+=(--agentfiles-lock "$LOCK")
  fi
fi

if [ -n "${CFO_PYTHON:-}" ]; then PY=("$CFO_PYTHON" -I); else PY=(uv run --no-config --no-project -q --python 3.12 python -I); fi
py() { "${PY[@]}" -c "$@"; }
STAMP="${CFO_STATE_DIR:-$HOME/Library/Application Support/agent-kit}/cfo-claude-code.done"
WINDOW=""
# Prints the Sunday of the window that is open now (Sunday 06:00 to Monday 23:59), or nothing.
open_window() {
  py '
import datetime, os, sys
from zoneinfo import ZoneInfo
now = os.environ.get("CFO_NOW")
now = datetime.datetime.fromisoformat(now) if now else datetime.datetime.now(ZoneInfo(sys.argv[1]))
day = now.date()
if day.weekday() == 6 and now.hour >= 6:
    print(day)
elif day.weekday() == 0:
    print(day - datetime.timedelta(days=1))' "$TZNAME"
}
window_done() { [ "$(cat "$STAMP" 2>/dev/null || true)" = "$WINDOW" ]; }

case "$ACTION" in
  install)
    for tool in git gh uv; do
      PATH=$JOB_PATH command -v "$tool" >/dev/null || { echo "$tool not found on the job's PATH ($JOB_PATH)" >&2; exit 1; }
    done
    gh auth status >/dev/null 2>&1 || { echo "gh is not logged in. Run: gh auth login" >&2; exit 1; }
    mkdir -p "$(dirname "$PLIST")" "$(dirname "$LOGFILE")"
    bash "$SELF" --repo "$REPO" ${QUALITY_ARGS[@]+"${QUALITY_ARGS[@]}"} --print-plist > "$PLIST.tmp"
    plutil -lint -s "$PLIST.tmp" && mv "$PLIST.tmp" "$PLIST"
    launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
    launchctl bootstrap "$DOMAIN" "$PLIST"
    # Weeks older than Claude Code's log retention can't be priced, so keep logs four months.
    if [ -n "${CFO_PYTHON:-}" ]; then IPY=("$CFO_PYTHON"); else IPY=(uv run --no-config --no-project -q --python 3.12 python); fi
    "${IPY[@]}" -I - "${CFO_CLAUDE_SETTINGS:-$HOME/.claude/settings.json}" <<'PYEOF'
import json, os, shutil, sys
path = sys.argv[1]
settings = json.load(open(path)) if os.path.exists(path) else {}
current = settings.get("cleanupPeriodDays", 30)
if isinstance(current, int) and current >= 120:
    print(f"Claude Code keeps logs {current} days; left as is.")
else:
    if os.path.exists(path):
        shutil.copy2(path, path + ".bak")
    settings["cleanupPeriodDays"] = 120
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(settings, f, indent=2)
        f.write("\n")
    print(f"Claude Code now keeps logs 120 days (was {current}); backup at {path}.bak" if os.path.exists(path + ".bak")
          else "Claude Code now keeps logs 120 days.")
PYEOF
    echo "Installed: Claude Code usage goes to $REPO's brief PR. The job runs every hour from Sunday 06:00 to Monday 23:59 local time, until one run finishes without a failure."
    [ -z "$QUALITY_REPO" ] || echo "Skill uses go to $QUALITY_REPO's brief PR; skill versions come from ${LOCK:-nowhere: no agentfiles.lock was given, so they stay empty}."
    echo "Log: $LOGFILE   Check it: --status   Run it now: --run-now   Remove it: --uninstall"
    exit 0 ;;
  uninstall)
    launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
    rm -f "$PLIST"
    echo "Removed the launch agent. Claude Code log retention is left as it is."
    exit 0 ;;
  status)
    if launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; then
      echo "Installed ($PLIST)."
      launchctl print "$DOMAIN/$LABEL" | grep -E '^\s*(state|last exit code|runs) =' | sed 's/^[[:space:]]*/  /'
    else
      echo "Not installed. Install it with --install (or make install in the books)."
    fi
    if [ -f "$LOGFILE" ]; then echo "Last log lines ($LOGFILE):"; tail -n 8 "$LOGFILE" | sed 's/^/  /'; fi
    exit 0 ;;
  run-now)
    WINDOW=$(open_window)
    if [ -z "$WINDOW" ]; then
      echo "Not started: the scheduled job runs only from Sunday 06:00 to Monday 23:59 ($TZNAME) and does nothing now. For a run outside that window, run this script with no --scheduled."
      exit 0
    fi
    if window_done; then
      echo "Not started: the job is already done for the week of $WINDOW, so the scheduled job does nothing until next Sunday. To run it again, delete $STAMP and run --run-now again."
      exit 0
    fi
    launchctl kickstart "$DOMAIN/$LABEL" || { echo "Not installed. Install it with --install (or make install in the books)." >&2; exit 1; }
    echo "Started. Follow it with: tail -f $LOGFILE"
    exit 0 ;;
esac

if [ "$PRINT_PLIST" = 1 ]; then
  cat <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>/bin/bash</string><string>$SELF</string><string>--repo</string><string>$REPO</string>$([ ${#QUALITY_ARGS[@]} = 0 ] || printf '<string>%s</string>' "${QUALITY_ARGS[@]}")<string>--scheduled</string></array>
  <!-- Every hour. The scheduled flag keeps the run to Sunday 06:00 to Monday 23:59 and to once a week. -->
  <key>StartCalendarInterval</key>
  <dict><key>Minute</key><integer>0</integer></dict>
  <key>EnvironmentVariables</key>
  <dict><key>PATH</key><string>$JOB_PATH</string></dict>
  <key>StandardOutPath</key><string>$LOGFILE</string>
  <key>StandardErrorPath</key><string>$LOGFILE</string>
</dict>
</plist>
EOF
  exit 0
fi

# Dates are Denver dates throughout, so the branch name and the cloud run agree.
export TZ=$TZNAME

# The job works from an empty folder of its own and reaches each clone by path, so uv and the scripts
# never start inside a books repo.
W=$(mktemp -d)
B="$W/books"
mkdir "$W/run"
cd "$W/run"
trap 'rm -rf "$W"' EXIT
FAILED=0
# With -E the ERR trap also runs in functions and $(...) subshells. A subshell only reports and exits;
# its caller's failure then notifies once.
fail() {
  echo "cfo-claude-code: FAILED: $*" >&2
  [ "$BASH_SUBSHELL" = 0 ] && [ "$FAILED" = 0 ] || exit 1
  FAILED=1
  if command -v osascript >/dev/null; then
    osascript -e 'on run argv' -e 'display notification (item 1 of argv) with title "CFO Claude Code job failed"' \
      -e 'end run' "$*" >/dev/null 2>&1 || true
  fi
  exit 1
}
trap 'fail "line $LINENO exited $?"' ERR

# macOS calls any wake without Graphics a dark wake, whether it lasts seconds or days. A brief one goes
# back to sleep on its own; one that has lasted DARK_WAKE_HELD_S is being held awake. An answer that
# cannot be read counts as not brief, so a Mac without pmset or a wake time still runs. Sets CAPS.
DARK_WAKE_HELD_S=900
CAPS=""
brief_dark_wake() {
  local woke
  CAPS=$("${CFO_PMSET:-/usr/bin/pmset}" -g systemstate 2>/dev/null | sed -n 's/^.*Current System Capabilities are: *//p' | head -n 1) || CAPS=""
  case " $CAPS " in "  "|*" Graphics "*) return 1 ;; esac
  woke=$("${CFO_SYSCTL:-/usr/sbin/sysctl}" -n kern.waketime 2>/dev/null | sed -n 's/^{ sec = \([0-9][0-9]*\),.*$/\1/p' | head -n 1) || woke=""
  [ -n "$woke" ] || return 1
  [ $(($(date +%s) - woke)) -lt "$DARK_WAKE_HELD_S" ]
}

if [ "$SCHEDULED" = 1 ]; then
  WINDOW=$(open_window)
  [ -n "$WINDOW" ] || exit 0
  ! window_done || exit 0
  if brief_dark_wake; then echo "cfo-claude-code: brief dark wake ($CAPS); trying again next hour"; exit 0; fi
fi
echo "cfo-claude-code: $(date -u +%FT%TZ) repo $REPO dry_run $DRY_RUN"

# Older logs may already be partly deleted by Claude Code's cleanup, and a partial week would be
# written as a verified total. Start at the first Monday two days inside the retention window.
KEEP_DAYS=$(py '
import json, os
try:
    s = json.load(open(os.path.expanduser("~/.claude/settings.json")))
    print(int(s.get("cleanupPeriodDays", 30)) if isinstance(s, dict) else 30)
except (OSError, ValueError, TypeError):
    print(30)')
[ "$KEEP_DAYS" -ge 9 ] || fail "cleanupPeriodDays is $KEEP_DAYS; a whole week can't fit inside it"
SINCE=$(py '
import datetime, sys
d = datetime.datetime.now(datetime.timezone.utc).date() - datetime.timedelta(days=int(sys.argv[1]) - 2)
print(d + datetime.timedelta(days=(7 - d.weekday()) % 7))' "$KEEP_DAYS")
LOG_ARGS=(); [ -n "${CFO_LOGS:-}" ] && LOG_ARGS=(--logs "$CFO_LOGS")
echo "cfo-claude-code: cleanupPeriodDays $KEEP_DAYS, pricing whole weeks from $SINCE"

# Vercel billing for the last closed Pacific week (finances AGENTS.md weekly-run step 2). Sets
# VERCEL_FILE ("" means nothing to import) and VERCEL_WEEK. A missing or logged-out CLI is a skip;
# anything else sets VERCEL_PROBLEM, which fails the job after the Claude Code rows are pushed.
# Team and project ids stay in $W: never echoed, logged or committed.
VERCEL_FILE=""; VERCEL_WEEK=""; VERCEL_PROBLEM=""
redact() { sed -E 's/(team|prj|acct|user)_[A-Za-z0-9]+/\1_<redacted>/g' "$1" | tail -n 5 >&2; }
fetch_vercel() {
  if ! command -v vercel >/dev/null; then
    echo "cfo-claude-code: vercel CLI not on PATH; skipping Vercel billing"; return
  fi
  if ! (cd "$W" && vercel whoami) >/dev/null 2>&1; then
    echo "cfo-claude-code: vercel CLI not logged in (run: vercel login); skipping Vercel billing"; return
  fi
  local code=0 from to
  (cd "$W" && vercel teams ls --json) >"$W/teams.json" 2>"$W/vercel.err" || code=$?
  if [ "$code" != 0 ]; then
    redact "$W/vercel.err"; VERCEL_PROBLEM="vercel teams ls exited $code"; return
  fi
  # One team, or the current one of several. The id goes only into the request.
  "${PY[@]}" -c '
import json, sys
teams = json.load(open(sys.argv[1])).get("teams") or []
pick = teams if len(teams) == 1 else [t for t in teams if t.get("current")]
if len(pick) != 1:
    sys.exit(f"{len(teams)} Vercel teams and {len(pick)} marked current; switch to one with: vercel switch")
print(pick[0]["id"])' "$W/teams.json" >"$W/team" 2>"$W/vercel.err" || code=$?
  if [ "$code" != 0 ]; then
    cat "$W/vercel.err" >&2; VERCEL_PROBLEM="couldn't pick the Vercel team"; return
  fi
  # The latest Monday-to-Monday week whose Sunday ended over a day ago in UTC (books.py vercel books
  # only closed weeks), with each Monday at midnight Pacific: 07:00Z in summer time, 08:00Z in winter.
  read -r from to VERCEL_WEEK < <(py '
import datetime, os
from zoneinfo import ZoneInfo
utc = datetime.timezone.utc
today = os.environ.get("CFO_UTC_TODAY")
today = datetime.date.fromisoformat(today) if today else datetime.datetime.now(utc).date()
end = today - datetime.timedelta(days=1)
end -= datetime.timedelta(days=end.weekday())
start = end - datetime.timedelta(days=7)
def midnight(d):
    t = datetime.datetime(d.year, d.month, d.day, tzinfo=ZoneInfo("America/Los_Angeles"))
    return t.astimezone(utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
iso = start.isocalendar()
print(midnight(start), midnight(end), f"{iso[0]}-W{iso[1]:02d}")')
  [ -n "$VERCEL_WEEK" ] || fail "couldn't compute the Vercel week"
  echo "cfo-claude-code: fetching Vercel billing for $VERCEL_WEEK ($from to $to)"
  (cd "$W" && vercel api "/v1/billing/charges?from=$from&to=$to&teamId=$(cat "$W/team")" --method GET) \
    >"$W/focus.jsonl" 2>"$W/vercel.err" || code=$?
  if [ "$code" != 0 ]; then
    redact "$W/vercel.err"; VERCEL_PROBLEM="vercel api exited $code for $VERCEL_WEEK; nothing imported"; return
  fi
  VERCEL_FILE="$W/focus.jsonl"
}

# Import the fetched week onto the current branch (extra args go to books.py, e.g. --dry-run). Sets
# VC_WEEKS. A non-zero exit (1: an incomplete week or failing books, 2: unreadable input) books
# nothing and sets VERCEL_PROBLEM; a cut-off fetch is never booked or refetched silently.
import_vercel() {
  VC_WEEKS=""
  [ -n "$VERCEL_FILE" ] || return 0
  local code=0
  "${PY[@]}" "$BOOKS_PY" vercel "$B" "$VERCEL_FILE" --json "$@" >"$W/vercel.out" 2>"$W/vercel.err" || code=$?
  if [ "$code" != 0 ]; then
    g checkout -q -- ledger/charges.csv
    "${PY[@]}" -c '
import json, sys
try:
    print("incomplete weeks: " + ", ".join(json.load(open(sys.argv[1]))["incomplete_weeks"]))
except (ValueError, KeyError):
    print(open(sys.argv[1]).read().strip())' "$W/vercel.out" >&2 || true
    redact "$W/vercel.err"
    VERCEL_PROBLEM="books.py vercel exited $code for $VERCEL_WEEK; nothing booked. Refetch; never book the week by hand"
    return 0
  fi
  read -r VC_WEEKS < <(py '
import json, sys
s = json.load(open(sys.argv[1]))
print(", ".join(sorted({r["evidence"].split(":")[1] for r in s["rows"]})))' "$W/vercel.out")
  echo "cfo-claude-code: Vercel $VERCEL_WEEK: $(py 'import json, sys; s = json.load(open(sys.argv[1])); print(("would add " if s["dry_run"] else "added ") + str(s["rows_added"]) + " rows, skipped " + str(s["rows_skipped"]))' "$W/vercel.out")"
}

# GitHub Actions usage for every closed week the books lack (finances AGENTS.md weekly-run step 2).
# fetch_actions runs once the branch is picked, because the first week to read is the one after the
# latest week that branch's book holds (the last closed week when the book is empty). Sets ACTIONS_FILE
# ("" means nothing to import) and ACTIONS_UNTIL, the Monday that closes the weeks. A failure sets
# ACTIONS_PROBLEM, which fails the job after the other rows are pushed. The fetch file holds run ids
# and repo names and stays in $W; the log gets counts, dates and week names.
ACTIONS_FILE=""; ACTIONS_UNTIL=""; ACTIONS_PROBLEM=""
no_paths() { sed -E "s#[^[:space:]\`'\"]*/[^[:space:]\`'\"]*#<redacted>#g" "$1" | tail -n 3 >&2; }
fetch_actions() {
  local code=0 month since
  read -r ACTIONS_UNTIL month < <(py '
import datetime, os
today = os.environ.get("CFO_UTC_TODAY")
today = datetime.date.fromisoformat(today) if today else datetime.datetime.now(datetime.timezone.utc).date()
print(today - datetime.timedelta(days=today.weekday()), today.strftime("%Y-%m"))')
  "${PY[@]}" "$BOOKS_PY" summary "$B" --month "$month" --json >"$W/summary.json" 2>/dev/null || code=$?
  if [ "$code" != 0 ]; then
    ACTIONS_PROBLEM="books.py summary exited $code, so the latest booked week is unknown; nothing fetched"; return
  fi
  since=$(py '
import datetime, json, sys
actions = json.load(open(sys.argv[1]))["actions"]
if actions is None:
    print(datetime.date.fromisoformat(sys.argv[2]) - datetime.timedelta(days=7))
else:
    year, week = actions["latest_week"].split("-W")
    print(datetime.date.fromisocalendar(int(year), int(week), 1) + datetime.timedelta(days=7))' "$W/summary.json" "$ACTIONS_UNTIL")
  if [[ ! "$since" < "$ACTIONS_UNTIL" ]]; then
    echo "cfo-claude-code: GitHub Actions usage is booked through the last closed week; nothing to fetch"; return
  fi
  echo "cfo-claude-code: fetching GitHub Actions jobs for the weeks from Monday $since up to Monday $ACTIONS_UNTIL"
  "${PY[@]}" "$BOOKS_PY" actions-fetch --since "$since" --until "$ACTIONS_UNTIL" --out "$W/actions.jsonl" \
    --gh "${CFO_GH:-gh}" >"$W/actions.out" 2>"$W/actions.err" || code=$?
  if [ "$code" != 0 ]; then
    no_paths "$W/actions.err"; ACTIONS_PROBLEM="books.py actions-fetch exited $code; nothing imported"; return
  fi
  echo "cfo-claude-code: GitHub Actions: $(cat "$W/actions.out")"
  ACTIONS_FILE="$W/actions.jsonl"
}

# Book the fetched weeks onto the current branch (extra args go to books.py, e.g. --dry-run). Sets
# AC_WEEKS. A non-zero exit (1: a job still running in a closed week, or failing books; 2: an unreadable
# fetch) sets ACTIONS_PROBLEM and books nothing: books.py writes the complete weeks before it exits 1,
# and the job takes them back out, so the next fetch still starts at the first week the book lacks.
import_actions() {
  AC_WEEKS=""
  [ -n "$ACTIONS_FILE" ] || return 0
  local code=0
  "${PY[@]}" "$BOOKS_PY" actions "$B" "$ACTIONS_FILE" --through "$ACTIONS_UNTIL" --json "$@" \
    >"$W/actions.out" 2>"$W/actions.err" || code=$?
  if [ "$code" != 0 ]; then
    if g cat-file -e HEAD:ledger/actions.csv 2>/dev/null; then g checkout -q -- ledger/actions.csv; else rm -f "$B/ledger/actions.csv"; fi
    "${PY[@]}" -c '
import json, sys
try:
    print("incomplete weeks: " + ", ".join(json.load(open(sys.argv[1]))["incomplete_weeks"]))
except (ValueError, KeyError):
    print((open(sys.argv[1]).read().strip().splitlines() or [""])[-1])' "$W/actions.out" >&2 || true
    no_paths "$W/actions.err"
    ACTIONS_PROBLEM="books.py actions exited $code; nothing booked. Refetch; never book the weeks by hand"
    return 0
  fi
  read -r AC_WEEKS < <(py '
import json, sys
s = json.load(open(sys.argv[1]))
print(", ".join(sorted({r["evidence"].split(":")[1] for r in s["rows"]})))' "$W/actions.out")
  echo "cfo-claude-code: GitHub Actions: $(py '
import json, sys
s = json.load(open(sys.argv[1]))
print("%s %d rows for %s; skipped %d; %d jobs counted; %d unpriced runners" % (
    "would add" if s["dry_run"] else "added", s["rows_added"], ", ".join(s["weeks"]) or "no new week",
    s["rows_skipped"], s["jobs_counted"], len(s["unpriced_minutes"])))' "$W/actions.out")"
}

fetch_vercel

git_safe clone -q "${CFO_CLONE_URL:-https://github.com/$REPO.git}" "$B"
CLONE=$B

# Pick the branch in CLONE, a clone of REPO, whose brief branches start with PREFIX (and,
# for an open PR only, any extra prefix after it). Rule shared with the cloud run (finances
# AGENTS.md step 8): the oldest open brief PR takes every unmerged week, so the appends never
# conflict. Sets BRANCH and NEED_PR.
pick_branch() {
  local repo=$1 prefix=$2
  shift 2
  g fetch -q origin
  local pulls open sunday n
  pulls=$(gh api "repos/$repo/pulls?state=open&per_page=100")
  open=$(printf '%s' "$pulls" | py '
import json, sys
pulls = [p for p in json.load(sys.stdin)
         if p["head"]["ref"].startswith(tuple(sys.argv[2:]))
         and (p["head"].get("repo") or {}).get("full_name") == sys.argv[1]]
pulls.sort(key=lambda p: p["created_at"])
print(pulls[0]["head"]["ref"] if pulls else "")' "$repo" "$prefix" "$@")
  if [ -n "$open" ]; then
    BRANCH=$open; NEED_PR=0
    g checkout -q -B "$BRANCH" "origin/$BRANCH"
    echo "cfo-claude-code: adding to the open brief PR on $BRANCH"
    return
  fi
  NEED_PR=1
  sunday=$(py '
import datetime
today = datetime.date.today()
print(today + datetime.timedelta(days=(6 - today.weekday()) % 7))')
  # Run late on a Sunday whose brief already merged, the rows wait for next Sunday's brief.
  if g cat-file -e "origin/main:briefs/$sunday.md" 2>/dev/null; then
    sunday=$(py 'import datetime, sys; print(datetime.date.fromisoformat(sys.argv[1]) + datetime.timedelta(days=7))' "$sunday")
  fi
  # A branch of that name not yet merged is this week's (the cloud run before it opens its PR, or
  # an earlier run of this job whose PR call failed): build on it. A merged one gets a suffix.
  BRANCH="$prefix$sunday"; n=1
  while g rev-parse -q --verify "origin/$BRANCH" >/dev/null; do
    if ! g merge-base --is-ancestor "origin/$BRANCH" origin/main; then
      g checkout -q -B "$BRANCH" "origin/$BRANCH"
      echo "cfo-claude-code: no open brief PR; building on unmerged $BRANCH"
      return
    fi
    n=$((n + 1)); BRANCH="$prefix$sunday-$n"
  done
  g checkout -q -B "$BRANCH" origin/main
  echo "cfo-claude-code: no open brief PR; new branch $BRANCH"
}

# Import Vercel and Actions and price new Claude Code weeks onto the picked branch, and commit. Sets
# WEEKS, a description of what was added ("" when nothing is new).
price_and_commit() {
  local out
  import_vercel
  import_actions
  out=$("${PY[@]}" "$BOOKS_PY" claude-code "$B" --since "$SINCE" "${LOG_ARGS[@]+"${LOG_ARGS[@]}"}" --json) \
    || fail "books.py claude-code failed on $BRANCH: $out"
  local cc_weeks
  cc_weeks=$(printf '%s' "$out" | py '
import json, sys
print(", ".join(sorted({r["evidence"].split(":")[1] for r in json.load(sys.stdin)["rows"]})))')
  WEEKS=""
  [ -z "$cc_weeks" ] || WEEKS="Claude Code API-equivalent for $cc_weeks"
  [ -z "$VC_WEEKS" ] || WEEKS="${WEEKS:+$WEEKS; }Vercel usage for $VC_WEEKS"
  [ -z "$AC_WEEKS" ] || WEEKS="${WEEKS:+$WEEKS; }GitHub Actions usage for $AC_WEEKS"
  if [ -z "$WEEKS" ]; then return; fi
  local changed file
  changed=$(g status --porcelain | awk '{print $2}')
  for file in $changed; do
    case "$file" in
      ledger/charges.csv|ledger/actions.csv) ;;
      *) fail "expected only ledger/charges.csv and ledger/actions.csv to change, got: $(echo $changed)" ;;
    esac
  done
  "${PY[@]}" "$BOOKS_PY" check "$B" --base origin/main || fail "books check failed; nothing pushed"
  g add $changed
  g commit -q -m "$WEEKS" -m "Added by the Mac job (agent-kit plugins/cfo weekly-claude-code.sh)."
  commit_holds_only $changed
}

# Book one row per skill invocation into the quality books (quality.py book-skills), on a
# quality/brief-* branch picked with the same rule as the cfo one. Takes --dry-run. Runs in a
# background subshell: errexit and the ERR trap stay live there (a `|| ...` context would switch them
# off), and a failure ends only the pass. Any non-zero exit sets SKILLS_PROBLEM, reported at the end.
# Logs hold counts and week names only, never a skill name, a project name or transcript text.
SKILLS_PROBLEM=""
skills_pass() {
  local qpy=${QUALITY_PY:-$HERE/../../../../bstack/skills/qualitydirector/scripts/quality.py}
  if [ ! -f "$qpy" ]; then
    echo "cfo-claude-code: quality.py not found (cfo can be installed without bstack); skipping skill uses"; return 0
  fi
  local Q="$W/quality" dry=0 attempt
  [ "${1:-}" != --dry-run ] || dry=1
  git_safe clone -q "${QUALITY_CLONE_URL:-https://github.com/$QUALITY_REPO.git}" "$Q"
  CLONE=$Q
  pick_branch "$QUALITY_REPO" quality/brief-
  if [ ! -f "$Q/books/skill-uses.csv" ]; then
    echo "cfo-claude-code: skill-uses.csv is not in the quality books yet; skipping"; return 0
  fi
  local args=("$Q" --since "$SINCE" --json)
  [ -z "${CFO_LOGS:-}" ] || args+=(--claude-logs "$CFO_LOGS")
  [ -z "${CFO_CURSOR_LOGS:-}" ] || args+=(--cursor-logs "$CFO_CURSOR_LOGS")
  [ -z "${CFO_UTC_TODAY:-}" ] || args+=(--today "$CFO_UTC_TODAY")
  if [ -n "$LOCK" ]; then
    args+=(--lock "$LOCK")
  else
    echo "cfo-claude-code: no agentfiles.lock given; skill versions will be empty"
  fi
  [ "$dry" = 0 ] || args+=(--dry-run)
  local out="$W/skills.out" err="$W/skills.err" code summary booked weeks
  for attempt in 1 2; do
    code=0
    "${PY[@]}" "$qpy" book-skills "${args[@]}" >"$out" 2>"$err" || code=$?
    if [ "$code" != 0 ]; then
      tail -n 1 "$out" >&2; tail -n 3 "$err" >&2
      fail "quality.py book-skills exited $code on $BRANCH; nothing pushed"
    fi
    summary=$(py '
import json, sys
s = json.load(open(sys.argv[1]))
t = s["totals"]
weeks = ", ".join(sorted(s["weeks"]))
print("%s|%s|%s %d skill uses%s; %d already booked, %d in the open week, %d not in the lock file" % (
    t["booked"], weeks, "would book" if s["dry_run"] else "booked", t["booked"], " for " + weeks if weeks else "",
    t["already_booked"], t["open_week"], t["not_in_lock"]))' "$out")
    booked=${summary%%|*}; weeks=${summary#*|}; weeks=${weeks%%|*}
    echo "cfo-claude-code: ${summary##*|}"
    if [ "$booked" = 0 ]; then echo "cfo-claude-code: no new skill uses"; return 0; fi
    if [ "$dry" = 1 ]; then
      echo "cfo-claude-code: dry run; would push skill uses to $BRANCH$([ "$NEED_PR" = 1 ] && echo ' and open a PR')"; return 0
    fi
    local changed
    changed=$(g status --porcelain | awk '{print $2}')
    [ "$changed" = "books/skill-uses.csv" ] || fail "expected only books/skill-uses.csv to change, got: $changed"
    "${PY[@]}" "$qpy" check "$Q" --base origin/main >/dev/null || fail "quality books check failed; nothing pushed"
    g add books/skill-uses.csv
    g commit -q -m "Skill uses for $weeks" -m "Added by the Mac job (agent-kit plugins/cfo weekly-claude-code.sh)."
    commit_holds_only books/skill-uses.csv
    if g push -q origin "HEAD:refs/heads/$BRANCH"; then
      echo "cfo-claude-code: pushed $(g rev-parse --short HEAD) to $BRANCH (skill uses for $weeks)"
      break
    fi
    [ "$attempt" = 1 ] || fail "push to $BRANCH was rejected twice"
    echo "cfo-claude-code: push rejected; refetching and retrying once"
    pick_branch "$QUALITY_REPO" quality/brief-
  done
  if [ "$NEED_PR" = 1 ]; then
    g fetch -q origin
    if g rev-parse -q --verify "origin/$BRANCH" >/dev/null && [ "$(g rev-list --count "origin/main..origin/$BRANCH")" -gt 0 ]; then
      local url
      url=$(gh api "repos/$QUALITY_REPO/pulls" -f title="Quality brief ${BRANCH#quality/brief-}: skill uses (brief pending)" \
        -f head="$BRANCH" -f base=main \
        -f body="Skill-use rows from the Mac job. The weekly quality brief run adds its commit here and retitles this PR. Merge only after the brief lands, or merge now to record the skill uses alone." \
        --jq .html_url)
      echo "cfo-claude-code: opened $url"
    fi
  fi
}
run_skills_pass() {
  if [ -z "$QUALITY_REPO" ]; then
    echo "cfo-claude-code: no --quality-repo or QUALITY_BOOKS; skipping skill uses"; return 0
  fi
  local code=0
  skills_pass "$@" &
  wait $! || code=$?
  [ "$code" = 0 ] || SKILLS_PROBLEM="skill uses: the pass exited $code (output above); the cfo rows are unaffected"
  return 0
}
# Reported last, so a Vercel, Actions or skill-use problem never holds back the rows that did book.
report_problems() {
  local all="" problem
  for problem in "${VERCEL_PROBLEM:+Vercel: $VERCEL_PROBLEM}" "${ACTIONS_PROBLEM:+GitHub Actions: $ACTIONS_PROBLEM}" "$SKILLS_PROBLEM"; do
    [ -z "$problem" ] || all="${all:+$all; }$problem"
  done
  [ -z "$all" ] || fail "$all"
}

pick_branch "$REPO" cfo/brief- claude/cfo-brief-
fetch_actions
if [ "$DRY_RUN" = 1 ]; then
  import_vercel --dry-run
  [ -z "$VERCEL_FILE" ] || [ -n "$VERCEL_PROBLEM" ] || py '
import json, sys
s = json.load(open(sys.argv[1]))
print("Vercel weeks:", ", ".join(s["weeks"]) or "none", "| incomplete:", ", ".join(s["incomplete_weeks"]) or "none")
for r in s["rows"]:
    print(" ", r["evidence"].split(":")[1], r["project"], r["service"], r["billed_cost"])' "$W/vercel.out" < /dev/null
  import_actions --dry-run
  [ -z "$ACTIONS_FILE" ] || [ -n "$ACTIONS_PROBLEM" ] || py '
import json, sys
s = json.load(open(sys.argv[1]))
print("GitHub Actions weeks:", ", ".join(s["weeks"]) or "none", "| already booked:", ", ".join(s["recorded_weeks"]) or "none")
for r in s["rows"]:
    print(" ", r["period_start"], r["repo"], r["workflow"], r["runner"], r["minutes"], "min", r["gross_usd"] or "unpriced")' "$W/actions.out" < /dev/null
  "${PY[@]}" "$BOOKS_PY" claude-code "$B" --since "$SINCE" "${LOG_ARGS[@]+"${LOG_ARGS[@]}"}" --dry-run \
    || fail "books.py claude-code failed"
  echo "cfo-claude-code: dry run; would push to $BRANCH$([ "$NEED_PR" = 1 ] && echo ' and open a PR')"
  run_skills_pass --dry-run
  report_problems
  exit 0
fi

# The push is a plain fast-forward. If the cloud run pushed to the same branch meanwhile, start over
# from the new tip once; claude-code skips recorded weeks, so the rerun adds only what's missing.
for attempt in 1 2; do
  price_and_commit
  if [ -z "$WEEKS" ]; then
    echo "cfo-claude-code: no new weeks; nothing to push"
    break
  fi
  if g push -q origin "HEAD:refs/heads/$BRANCH"; then
    echo "cfo-claude-code: pushed $(g rev-parse --short HEAD) to $BRANCH ($WEEKS)"
    break
  fi
  [ "$attempt" = 1 ] || fail "push to $BRANCH was rejected twice"
  echo "cfo-claude-code: push rejected; refetching and retrying once"
  pick_branch "$REPO" cfo/brief- claude/cfo-brief-
done

# Open the PR when this job's branch has commits but no PR, including a branch left by an earlier
# run whose PR call failed. NEED_PR=1 means no brief PR was open when the branch was picked.
if [ "$NEED_PR" = 1 ] && [ "$DRY_RUN" = 0 ]; then
  g fetch -q origin
  if g rev-parse -q --verify "origin/$BRANCH" >/dev/null && [ "$(g rev-list --count "origin/main..origin/$BRANCH")" -gt 0 ]; then
    URL=$(gh api "repos/$REPO/pulls" -f title="CFO brief ${BRANCH#cfo/brief-}: Claude Code, Vercel and GitHub Actions usage (brief pending)" \
      -f head="$BRANCH" -f base=main \
      -f body="Claude Code API-equivalent, Vercel and GitHub Actions usage rows from the Mac job. The Sunday brief run adds its commit here and retitles this PR. Merge only after the brief lands, or merge now to record the usage alone." \
      --jq .html_url)
    echo "cfo-claude-code: opened $URL"
  fi
fi

run_skills_pass
report_problems
if [ "$SCHEDULED" = 1 ]; then
  mkdir -p "$(dirname "$STAMP")"
  printf '%s\n' "$WINDOW" >"$STAMP"
fi
