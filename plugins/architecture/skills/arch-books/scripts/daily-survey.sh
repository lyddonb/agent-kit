#!/usr/bin/env bash
# Daily Mac job: survey this Mac's launchd jobs, project branch activity and which repos are due for
# a context audit into the architecture books, and hand the new rows to the week's brief pull request.
#
# launchd starts it every hour. It does work at most once per local day, from 05:00, until one run
# ends nothing-to-add or pushed. It clones the books repo fresh, runs arch.py survey and arch.py
# check, commits only observations.csv, risks.csv and questions.md (and, with the flags below, the
# staged summaries), and pushes one arch/brief-DATE branch as a plain fast-forward. It opens a pull request when the branch has commits and none is
# open. It never forces, merges, approves, closes or deletes anything and never pushes to main.
#
# One run ends in exactly one state: skipped, nothing-to-add, pushed, dry-run (exit 0), or rejected,
# failed (exit 1). Only nothing-to-add and pushed write today's stamp under --scheduled, so a
# rejected or failed run is retried at the next hour. Output holds only a state name, counts, dates,
# the branch name and, for a summary that was not staged, cfo or quality and the step; the reports of arch.py, git and gh are dropped, so no job label, project name
# or path reaches the log. To see why a run failed, run arch.py survey BOOKS --dry-run and arch.py
# check BOOKS --base origin/main by hand on a clone of the books.
#
# Usage:
#   daily-survey.sh --install | --uninstall | --status | --run-now   # manage the launchd agent
#   daily-survey.sh --repo OWNER/NAME --projects FILE --owner LOGIN [--dry-run]   # one run
#   daily-survey.sh --repo OWNER/NAME --projects FILE --owner LOGIN --scheduled   # what launchd runs
#   daily-survey.sh --repo OWNER/NAME --projects FILE --owner LOGIN --print-plist
#   add --sensors LIST, --cfo-repo OWNER/NAME, --quality-repo OWNER/NAME to --install or any of the three above
# --install takes the same --repo, --projects and --owner and stores them in the agent. --projects is
# the projects file arch.py reads and --owner the GitHub login whose clones the activity sensor may
# read. Optional: --sensors LIST (like schedule,activity,liveness; stored in the agent and passed to
# arch.py; a list arch.py would reject exits 2). With liveness in the list the job runs launchctl list
# once and gives arch.py the saved text, and the run fails unless that list shows this job's own
# agent; it never loads, unloads, starts, stops or signals a job outside --install, --uninstall,
# --run-now and --status. Optional, for tests: --launch-agents DIR, --tasks-dir DIR, --home DIR,
# passed to arch.py.
# --scheduled skips a brief dark wake, when the Mac woke with no display less than 15 minutes ago and
# may sleep again mid-run, and the next hour tries again. A dark wake that has lasted longer is being
# held awake, and the job runs. Outside its window or once done today it prints nothing, and --run-now
# then says so and starts nothing.
# End of usage.
#
# Optional, each on its own: --cfo-repo OWNER/NAME and --quality-repo OWNER/NAME. After the survey and
# its check, the run clones that repo, runs its role's summary --json from this kit and stages the
# result as inputs/cfo.json or inputs/quality.json. A summary that cannot be staged leaves the file as
# it was, logs one line and does not cost the run its rows.
#
# Needs git, gh (logged in) and uv. Test hooks: ARCH_CLONE_URL (clone from here instead of GitHub),
# ARCH_CFO_CLONE_URL and ARCH_QUALITY_CLONE_URL (the same for the two summary repos),
# ARCH_PYTHON (a Python 3.10+ instead of uv), ARCH_JOB_PATH (the agent's PATH), ARCH_TZ (default
# America/Denver), ARCH_NOW (the local date-time to use as now, like 2026-11-22T07:00),
# ARCH_STATE_DIR (where the stamp arch-survey.done lives; default ~/Library/Application
# Support/agent-kit), ARCH_PMSET (the pmset to ask; default /usr/bin/pmset), ARCH_SYSCTL (the sysctl
# to ask when the Mac last woke; default /usr/sbin/sysctl).
set -Eeuo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
SELF="$HERE/$(basename "${BASH_SOURCE[0]}")"
ARCH_PY="$HERE/arch.py"
CONTEXT_AUDIT="$HERE/../../../../bstack/skills/context-audit/scripts/context_audit.py"
CFO_BOOKS="$HERE/../../../../cfo/skills/cfo-books/scripts/books.py"
QUALITY_PY="$HERE/../../../../bstack/skills/qualitydirector/scripts/quality.py"
LABEL=dev.agent-kit.arch-survey
TZNAME=${ARCH_TZ:-America/Denver}
BRANCH_RE='^arch/brief-[0-9]{4}-[0-9]{2}-[0-9]{2}$'
REPO_RE='^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$'
OWNER_RE='^[A-Za-z0-9][A-Za-z0-9-]*$'
SENSORS_RE='^[a-z]+(,[a-z]+)*$'
DARK_WAKE_HELD_S=900
SAFE_PATH_RE='^[A-Za-z0-9_./~+@: -]+$'
GIT_NAME="agent-kit architecture survey"
GIT_EMAIL="agent-kit-survey@users.noreply.github.com"
NOT_LISTED="launchctl list does not show this job's agent"
CLOSED_REASON="this week's branch has a closed pull request; reopen it or delete the branch"

PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOGFILE="$HOME/Library/Logs/arch-survey.log"
JOB_PATH=${ARCH_JOB_PATH:-/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:/usr/bin:/bin}
DOMAIN="gui/$(id -u)"
STAMP="${ARCH_STATE_DIR:-$HOME/Library/Application Support/agent-kit}/arch-survey.done"

REPO=""; PROJECTS=""; OWNER=""; LAUNCH_AGENTS=""; TASKS_DIR=""; HOME_DIR=""; SENSORS=""; LIVENESS=0
DRY_RUN=0; PRINT_PLIST=0; SCHEDULED=0; ACTION=run
W=""; B=""; CHILD=""; PR_STATE=""; TODAY=""; HOUR=""; SUNDAY=""; BRANCH=""; NEED_PR=0
OBS=0; RISKS=0; QS=0; SURVEY_DATE=""
CFO_REPO=""; QUALITY_REPO=""; STAGED=""; STEP=""; CHECK_CODE=0

usage() { sed -n '/^# Usage:/,/^# End of usage\.$/p' "$SELF" | sed '$d' | sed 's/^# \{0,3\}//' >&2; exit 2; }

parse_args() {
  while [ $# -gt 0 ]; do
    case "$1" in
      --repo) [ $# -ge 2 ] || usage; REPO=$2; shift 2 ;;
      --projects) [ $# -ge 2 ] || usage; PROJECTS=$2; shift 2 ;;
      --owner) [ $# -ge 2 ] || usage; OWNER=$2; shift 2 ;;
      --launch-agents) [ $# -ge 2 ] || usage; LAUNCH_AGENTS=$2; shift 2 ;;
      --tasks-dir) [ $# -ge 2 ] || usage; TASKS_DIR=$2; shift 2 ;;
      --home) [ $# -ge 2 ] || usage; HOME_DIR=$2; shift 2 ;;
      --sensors) [ $# -ge 2 ] || usage; SENSORS=$2; shift 2
        [[ $SENSORS =~ $SENSORS_RE ]] || { echo "Pass --sensors as lowercase names separated by commas." >&2; usage; } ;;
      --cfo-repo) [ $# -ge 2 ] || usage; CFO_REPO=$2; shift 2
        [[ $CFO_REPO =~ $REPO_RE ]] || { echo "Pass --cfo-repo OWNER/NAME." >&2; usage; } ;;
      --quality-repo) [ $# -ge 2 ] || usage; QUALITY_REPO=$2; shift 2
        [[ $QUALITY_REPO =~ $REPO_RE ]] || { echo "Pass --quality-repo OWNER/NAME." >&2; usage; } ;;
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
  case "$ACTION" in uninstall|status|run-now) return ;; esac
  case ",$SENSORS," in *,liveness,*) LIVENESS=1 ;; esac
  [[ $REPO =~ $REPO_RE ]] || { echo "Pass --repo OWNER/NAME." >&2; usage; }
  [ -n "$PROJECTS" ] || { echo "Pass --projects FILE." >&2; usage; }
  [[ $OWNER =~ $OWNER_RE ]] || { echo "Pass --owner LOGIN." >&2; usage; }
  PROJECTS=$(absolute "$PROJECTS")
  [ -z "$LAUNCH_AGENTS" ] || LAUNCH_AGENTS=$(absolute "$LAUNCH_AGENTS")
  [ -z "$TASKS_DIR" ] || TASKS_DIR=$(absolute "$TASKS_DIR")
  [ -z "$HOME_DIR" ] || HOME_DIR=$(absolute "$HOME_DIR")
}

absolute() { case "$1" in /*) printf '%s' "$1" ;; *) printf '%s/%s' "$PWD" "$1" ;; esac; }

manage_agent() {
  case "$ACTION" in
    install)
      local tool
      for tool in git gh uv; do
        PATH=$JOB_PATH command -v "$tool" >/dev/null || { echo "$tool not found on the job's PATH ($JOB_PATH)" >&2; exit 1; }
      done
      gh auth status >/dev/null 2>&1 || { echo "gh is not logged in. Run: gh auth login" >&2; exit 1; }
      [ -f "$PROJECTS" ] && [ -r "$PROJECTS" ] || { echo "--projects is not a readable file." >&2; exit 2; }
      mkdir -p "$(dirname "$PLIST")" "$(dirname "$LOGFILE")"
      /bin/bash "$SELF" --repo "$REPO" --projects "$PROJECTS" --owner "$OWNER" \
        ${LAUNCH_AGENTS:+--launch-agents "$LAUNCH_AGENTS"} ${TASKS_DIR:+--tasks-dir "$TASKS_DIR"} ${HOME_DIR:+--home "$HOME_DIR"} \
        ${SENSORS:+--sensors "$SENSORS"} \
        ${CFO_REPO:+--cfo-repo "$CFO_REPO"} ${QUALITY_REPO:+--quality-repo "$QUALITY_REPO"} \
        --print-plist > "$PLIST.tmp" || { rm -f "$PLIST.tmp"; exit 2; }
      if command -v plutil >/dev/null; then plutil -lint -s "$PLIST.tmp"; fi
      mv "$PLIST.tmp" "$PLIST"
      launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
      launchctl bootstrap "$DOMAIN" "$PLIST"
      echo "Installed: the daily architecture survey goes to $REPO's brief pull request. The job runs every hour and works once a day from 05:00 local time, until one run ends nothing-to-add or pushed."
      echo "Log: $LOGFILE   Check it: --status   Run it now: --run-now   Remove it: --uninstall"
      exit 0 ;;
    uninstall)
      launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
      rm -f "$PLIST"
      echo "Removed the launch agent."
      exit 0 ;;
    status)
      if launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; then
        echo "Installed ($PLIST)."
        launchctl print "$DOMAIN/$LABEL" | grep -E '^\s*(state|last exit code|runs) =' | sed 's/^[[:space:]]*/  /' || true
      else
        echo "Not installed. Install it with --install."
      fi
      if [ -f "$LOGFILE" ]; then echo "Last log lines ($LOGFILE):"; tail -n 8 "$LOGFILE" | sed 's/^/  /'; fi
      exit 0 ;;
    run-now)
      read_now
      if [ "$HOUR" -lt 5 ]; then
        echo "Not started: the scheduled job does nothing before 05:00 local time ($TZNAME). It works at the first hour from 05:00."
        exit 0
      fi
      if done_today; then
        echo "Not started: the survey is already done for $TODAY, so the scheduled job does nothing until tomorrow. To run it again today, delete $STAMP and run --run-now again."
        exit 0
      fi
      launchctl kickstart "$DOMAIN/$LABEL" || { echo "Not installed. Install it with --install." >&2; exit 1; }
      echo "Started. Follow it with: tail -f $LOGFILE"
      exit 0 ;;
  esac
}

# Every value that goes into the plist passes this one check before anything is printed. The sensor
# list is only lowercase letters and commas, which parse_args has already checked.
print_plist() {
  local value extra=""
  [ -f "$CONTEXT_AUDIT" ] || { echo "context_audit.py is not beside this script in the kit (plugins/bstack/skills/context-audit/scripts/); install from an agent-kit checkout." >&2; exit 2; }
  [ -z "$CFO_REPO" ] || [ -f "$CFO_BOOKS" ] || { echo "books.py is not beside this script in the kit (plugins/cfo/skills/cfo-books/scripts/); install from an agent-kit checkout." >&2; exit 2; }
  [ -z "$QUALITY_REPO" ] || [ -f "$QUALITY_PY" ] || { echo "quality.py is not beside this script in the kit (plugins/bstack/skills/qualitydirector/scripts/); install from an agent-kit checkout." >&2; exit 2; }
  for value in "$SELF" "$REPO" "$OWNER" "$PROJECTS" "$LAUNCH_AGENTS" "$TASKS_DIR" "$HOME_DIR" "$JOB_PATH" "$LOGFILE" "$CFO_REPO" "$QUALITY_REPO"; do
    [ -z "$value" ] || [[ $value =~ $SAFE_PATH_RE ]] || { echo "A value for the launch agent has a character a plist cannot hold safely: use plain letters, digits, spaces and . _ / ~ + @ : -" >&2; exit 2; }
  done
  [ -z "$LAUNCH_AGENTS" ] || extra="$extra<string>--launch-agents</string><string>$LAUNCH_AGENTS</string>"
  [ -z "$TASKS_DIR" ] || extra="$extra<string>--tasks-dir</string><string>$TASKS_DIR</string>"
  [ -z "$HOME_DIR" ] || extra="$extra<string>--home</string><string>$HOME_DIR</string>"
  [ -z "$SENSORS" ] || extra="$extra<string>--sensors</string><string>$SENSORS</string>"
  [ -z "$CFO_REPO" ] || extra="$extra<string>--cfo-repo</string><string>$CFO_REPO</string>"
  [ -z "$QUALITY_REPO" ] || extra="$extra<string>--quality-repo</string><string>$QUALITY_REPO</string>"
  cat <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>/bin/bash</string><string>$SELF</string><string>--repo</string><string>$REPO</string><string>--projects</string><string>$PROJECTS</string><string>--owner</string><string>$OWNER</string>$extra<string>--scheduled</string></array>
  <!-- Every hour. The scheduled flag keeps the work to once a local day, from 05:00. -->
  <key>StartCalendarInterval</key>
  <dict><key>Minute</key><integer>0</integer></dict>
  <key>EnvironmentVariables</key>
  <dict><key>PATH</key><string>$JOB_PATH</string></dict>
  <key>StandardOutPath</key><string>$LOGFILE</string>
  <key>StandardErrorPath</key><string>$LOGFILE</string>
</dict>
</plist>
EOF
}

py() { "${PY[@]}" -c "$@"; }

set_python() {
  if [ -n "${ARCH_PYTHON:-}" ]; then PY=("$ARCH_PYTHON" -I); else PY=(uv run --no-config --no-project --quiet --python 3.12 python -I); fi
}

# arch.py's own parse_sensors judges the list, so a name the survey would reject is refused here, before
# the agent stores it, and the shell holds no copy of the names.
check_sensors() {
  [ -z "$SENSORS" ] && return 0
  local why
  why=$(py '
import importlib.util, sys
spec = importlib.util.spec_from_file_location("arch_for_sensors", sys.argv[1])
arch = importlib.util.module_from_spec(spec)
sys.modules["arch_for_sensors"] = arch
spec.loader.exec_module(arch)
try:
    arch.parse_sensors(sys.argv[2])
except arch.Unusable as error:
    print(error)
    sys.exit(1)' "$ARCH_PY" "$SENSORS" 2>&1) || { echo "${why:-could not check --sensors with arch.py}" >&2; exit 2; }
}

# Runs a command so that a signal reaches the trap at once (bash holds a trap until a foreground
# command ends), and so that the trap can stop it.
bg() {
  local rc=0
  "$@" & CHILD=$!
  wait "$CHILD" || rc=$?
  CHILD=""
  return "$rc"
}

# The one place git is spelled out. The user's and the system's git configuration are off, and only
# what the job needs is passed here, so nothing in the books repo can name a program for git to run.
git_safe() {
  GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 GIT_ATTR_NOSYSTEM=1 bg git -c core.hooksPath=/dev/null -c core.fsmonitor=false \
    -c credential.helper= -c 'credential.helper=!gh auth git-credential' \
    -c "user.name=$GIT_NAME" -c "user.email=$GIT_EMAIL" "$@"
}

g() { git_safe -C "$B" "$@"; }

notify() {
  if command -v osascript >/dev/null; then
    osascript -e 'on run argv' -e 'display notification (item 1 of argv) with title "Architecture survey"' \
      -e 'end run' "$1" >/dev/null 2>&1 || true
  fi
}

write_stamp() {
  { mkdir -p "$(dirname "$STAMP")" && printf '%s\n' "$TODAY" >"$STAMP"; } 2>/dev/null
}

# Print the state, write the stamp for the two states that earn it, and exit. A stamp that cannot be
# written turns the state into failed. A subshell only exits; its caller's failure ends the run once.
finish() {
  local state=$1 detail=${2:-} code=0
  trap - ERR
  [ "$BASH_SUBSHELL" = 0 ] || exit 1
  case "$state" in
    nothing-to-add|pushed)
      if [ "$SCHEDULED" = 1 ] && ! write_stamp; then state=failed; detail="could not write the stamp"; fi ;;
  esac
  case "$state" in rejected|failed) code=1 ;; esac
  echo "arch-survey: $state${detail:+ ($detail)}"
  [ "$code" = 0 ] || notify "$state"
  exit "$code"
}

# Runs with the redirections of the command it interrupted, so it writes to the saved stdout.
interrupted() {
  trap - EXIT INT TERM HUP ERR
  [ -z "$CHILD" ] || kill "$CHILD" 2>/dev/null || true
  [ -z "$W" ] || rm -rf "$W"
  echo "arch-survey: failed (interrupted)" >&3
  exit 1
}

read_now() {
  local when
  when=$(py '
import datetime, os, sys
from zoneinfo import ZoneInfo
now = os.environ.get("ARCH_NOW")
now = datetime.datetime.fromisoformat(now) if now else datetime.datetime.now(ZoneInfo(sys.argv[1]))
day = now.date()
print(day, now.hour, day + datetime.timedelta(days=(6 - day.weekday()) % 7))' "$TZNAME")
  read -r TODAY HOUR SUNDAY <<<"$when"
  [[ $TODAY =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] || { echo "arch-survey: failed (no date)"; exit 1; }
}

done_today() { [ "$(cat "$STAMP" 2>/dev/null || true)" = "$TODAY" ]; }

# macOS calls any wake without Graphics a dark wake, whether it lasts seconds or days. A brief one goes
# back to sleep on its own; one that has lasted DARK_WAKE_HELD_S is being held awake. An answer that
# cannot be read counts as not brief, so a Mac without pmset or a wake time still runs.
brief_dark_wake() {
  local caps woke
  caps=$("${ARCH_PMSET:-/usr/bin/pmset}" -g systemstate 2>/dev/null | sed -n 's/^.*Current System Capabilities are: *//p' | head -n 1) || caps=""
  case " $caps " in "  "|*" Graphics "*) return 1 ;; esac
  woke=$("${ARCH_SYSCTL:-/usr/sbin/sysctl}" -n kern.waketime 2>/dev/null | sed -n 's/^{ sec = \([0-9][0-9]*\),.*$/\1/p' | head -n 1) || woke=""
  [ -n "$woke" ] || return 1
  [ $(($(date +%s) - woke)) -lt "$DARK_WAKE_HELD_S" ]
}

gate() {
  read_now
  if [ "$SCHEDULED" = 1 ]; then
    [ "$HOUR" -ge 5 ] || exit 0
    ! done_today || exit 0
    ! brief_dark_wake || finish skipped "brief dark wake; trying again next hour"
  fi
}

# Sets PR_STATE to none, open, closed or merged: the state of the most recent pull request from this
# repo whose head is the branch, in any state.
pr_state() {
  bg gh api "repos/$REPO/pulls?state=all&head=${REPO%%/*}:$1&per_page=100" >"$W/pr-state.json" 2>/dev/null || finish failed "could not list pull requests"
  PR_STATE=$(py '
import json, sys
repo = sys.argv[1].lower()
best = None
try:
    for pull in json.load(sys.stdin):
        full = ((pull.get("head") or {}).get("repo") or {}).get("full_name")
        if isinstance(full, str) and full.lower() == repo:
            key = str(pull.get("created_at", ""))
            if best is None or key >= best[0]:
                best = (key, pull)
    if best is None:
        print("none")
    elif best[1].get("state") == "open":
        print("open")
    elif best[1].get("state") == "closed":
        print("merged" if best[1].get("merged_at") else "closed")
    else:
        sys.exit(1)
except (ValueError, AttributeError, TypeError):
    sys.exit(1)' "$REPO" <"$W/pr-state.json") || finish failed "unreadable pull request list"
}

# Which branch gets the rows, by the first row that matches (a table in references/daily-job.md):
#   an open pull request from this repo on a valid arch/brief-DATE branch: that branch.
#   a remote arch/brief-DATE branch ahead of origin/main with no pull request in any state: the newest.
#   this week's branch with a closed, unmerged most recent pull request: failed.
#   else a new arch/brief-<coming Sunday> from origin/main.
# Sets BRANCH and NEED_PR.
pick_branch() {
  local open name rc candidate=""
  bg gh api "repos/$REPO/pulls?state=open&per_page=100" >"$W/pulls.json" 2>/dev/null || finish failed "could not list pull requests"
  open=$(py '
import json, re, sys
repo = sys.argv[1].lower()
try:
    data = json.load(sys.stdin)
    found = []
    for pull in data:
        head = pull.get("head") or {}
        ref = head.get("ref")
        full = (head.get("repo") or {}).get("full_name")
        if isinstance(ref, str) and re.fullmatch(r"arch/brief-[0-9]{4}-[0-9]{2}-[0-9]{2}", ref) \
                and isinstance(full, str) and full.lower() == repo:
            found.append((str(pull.get("created_at", "")), ref))
except (ValueError, AttributeError, TypeError):
    sys.exit(1)
found.sort()
print(found[0][1] if found else "")' "$REPO" <"$W/pulls.json") || finish failed "unreadable pull request list"
  if [ -n "$open" ]; then
    [[ $open =~ $BRANCH_RE ]] || finish failed "pull request branch name"
    g rev-parse -q --verify "refs/remotes/origin/$open" >/dev/null || finish failed "the open pull request's branch is not in the clone"
    BRANCH=$open; NEED_PR=0
    g checkout -q -B "$BRANCH" "origin/$BRANCH" 2>/dev/null || finish failed "checkout"
    return
  fi

  NEED_PR=1
  g for-each-ref --format='%(refname:strip=3)' refs/remotes/origin/arch/ >"$W/refs.out" 2>/dev/null || finish failed "could not list branches"
  while IFS= read -r name; do
    [[ $name =~ $BRANCH_RE ]] || continue
    rc=0
    g merge-base --is-ancestor "origin/$name" origin/main 2>/dev/null || rc=$?
    [ "$rc" -le 1 ] || finish failed "branch check"
    [ "$rc" = 1 ] || continue
    pr_state "$name"
    [ "$PR_STATE" = none ] || continue
    candidate=$name
  done <"$W/refs.out"
  if [ -n "$candidate" ]; then
    BRANCH=$candidate
    g checkout -q -B "$BRANCH" "origin/$BRANCH" 2>/dev/null || finish failed "checkout"
    return
  fi

  BRANCH="arch/brief-$SUNDAY"
  [[ $BRANCH =~ $BRANCH_RE ]] || finish failed "branch name"
  if g rev-parse -q --verify "refs/remotes/origin/$BRANCH" >/dev/null; then
    pr_state "$BRANCH"
    [ "$PR_STATE" != closed ] || finish failed "$CLOSED_REASON"
  fi
  g checkout -q -B "$BRANCH" origin/main 2>/dev/null || finish failed "checkout"
}

# The only place that pushes. A plain fast-forward to arch/brief-DATE, with the gh credential helper.
push_brief() {
  local branch=$1
  [[ $branch =~ $BRANCH_RE ]] || return 3
  git_safe -C "$B" push -q origin "HEAD:refs/heads/$branch" >"$W/push.out" 2>&1
}

allowed_name() {
  case "$1" in
    observations.csv|risks.csv|questions.md) return 0 ;;
    inputs/cfo.json) [ -n "$CFO_REPO" ] ;;
    inputs/quality.json) [ -n "$QUALITY_REPO" ] ;;
    *) return 1 ;;
  esac
}

allowed_words() {
  local names=(observations.csv risks.csv questions.md) words last
  [ -z "$CFO_REPO" ] || names+=(inputs/cfo.json)
  [ -z "$QUALITY_REPO" ] || names+=(inputs/quality.json)
  last=$((${#names[@]} - 1))
  words=$(printf '%s, ' "${names[@]:0:$last}")
  printf '%s and %s' "${words%, }" "${names[$last]}"
}

# Sets OBS, RISKS and QS from the survey's own counts line, and nothing else of its report.
read_counts() {
  local line
  line=$(grep -E '^(added|would add) [0-9]+ observations, [0-9]+ risks, [0-9]+ questions$' "$W/survey.out" | head -n 1) || true
  [[ $line =~ ([0-9]+)\ observations,\ ([0-9]+)\ risks,\ ([0-9]+)\ questions$ ]] || return 1
  OBS=${BASH_REMATCH[1]}; RISKS=${BASH_REMATCH[2]}; QS=${BASH_REMATCH[3]}
}

# Sets SURVEY_DATE from the survey's own first line: the one UTC date every row of this run carries.
read_survey_date() {
  local line
  line=$(sed -n '1p' "$W/survey.out")
  [[ $line =~ ^survey\ ([0-9]{4}-[0-9]{2}-[0-9]{2}),\ window\  ]] || return 1
  SURVEY_DATE=${BASH_REMATCH[1]}
}

report_survey() {
  read_counts || finish failed "no counts line in the survey report"
  read_survey_date || finish failed "no date line in the survey report"
  echo "arch-survey: $SURVEY_DATE branch $BRANCH dry_run $DRY_RUN"
}

survey_args() {
  SURVEY=(survey "$B" --projects "$PROJECTS" --owner "$OWNER" --context-audit "$CONTEXT_AUDIT")
  [ -z "$LAUNCH_AGENTS" ] || SURVEY+=(--launch-agents "$LAUNCH_AGENTS")
  [ -z "$TASKS_DIR" ] || SURVEY+=(--tasks-dir "$TASKS_DIR")
  [ -z "$HOME_DIR" ] || SURVEY+=(--home "$HOME_DIR")
  [ -z "$SENSORS" ] || SURVEY+=(--sensors "$SENSORS")
  [ "$LIVENESS" = 0 ] || SURVEY+=(--launchd-list "$W/launchd.list" --heartbeat)
}

# The one place the job asks launchd anything. It only reads the list into a file in the temp folder,
# with stderr beside it, and nothing from either file is printed or logged.
# The installed job runs under launchd, so a true list always holds its own agent. A list without it
# (a header only, a cut-off file, another launchd domain) would read every job as not loaded.
read_launchd_list() {
  [ "$LIVENESS" = 1 ] || return 0
  bg launchctl list >"$W/launchd.list" 2>"$W/launchd.err" || finish failed "launchctl list"
  LC_ALL=C awk -F '\t' -v own="$LABEL" '$3 == own { found = 1 } END { exit !found }' "$W/launchd.list" || finish failed "$NOT_LISTED"
}

check_books() {
  CHECK_CODE=0
  bg "${PY[@]}" "$ARCH_PY" check "$B" --base origin/main >"$W/check.out" 2>"$W/check.err" || CHECK_CODE=$?
  [ "$CHECK_CODE" = 0 ]
}

run_check() {
  check_books || finish failed "check exited $CHECK_CODE; nothing committed or pushed"
}

# A symlink is checked out as a small text file, so no summary reads outside its clone or from a device,
# and a download that stalls for a minute gives up.
clone_input() {
  git_safe clone -q -c core.symlinks=false -c http.lowSpeedLimit=1000 -c http.lowSpeedTime=60 "$1" "$2" >/dev/null 2>&1
}

# True when git lists exactly this path as changed: not ignored, and not tracked under another case.
listed_as_changed() {
  local rec
  g status --porcelain=v1 -z --untracked-files=all >"$W/listed.out" 2>/dev/null || return 1
  while IFS= read -r -d '' rec; do
    [ "${rec:3}" != "$1" ] || return 0
  done <"$W/listed.out"
  return 1
}

summarize_input() {
  case "$1" in
    cfo) bg "${PY[@]}" "$CFO_BOOKS" summary "$W/cfo-books" --month "${TODAY%-*}" --as-of "$TODAY" --json ;;
    quality) bg "${PY[@]}" "$QUALITY_PY" summary "$W/quality-books" --json ;;
  esac
}

# Puts one role's summary at inputs/NAME.json, or leaves the clone as it was, sets STEP to what failed
# and returns 1. The caller tests the result, so set -e and the ERR trap are off in here: every command
# that can fail says what happens then. Adds NAME to STAGED only when the file changed.
stage_input() {
  local name=$1 url=$2 folder="$B/inputs" dest new had=0 made=0
  dest="$folder/$name.json"; new="$W/$name.json"
  STEP=clone
  clone_input "$url" "$W/$name-books" || return 1
  STEP=summary
  summarize_input "$name" >"$new" 2>"$W/$name.err" || return 1
  STEP=json
  py 'import json, sys
with open(sys.argv[1], "rb") as handle:
    value = json.load(handle)
sys.exit(0 if isinstance(value, dict) and value else 1)' "$new" >/dev/null 2>&1 || return 1
  STEP=symlink
  [ ! -L "$folder" ] && [ ! -L "$dest" ] || return 1
  STEP=write
  [ ! -e "$dest" ] || [ -f "$dest" ] || return 1
  ! cmp -s "$new" "$dest" || return 0
  if [ ! -d "$folder" ]; then mkdir "$folder" 2>/dev/null || return 1; made=1; fi
  if [ -f "$dest" ]; then mv "$dest" "$W/$name.previous" 2>/dev/null || return 1; had=1; fi
  if cp "$new" "$dest" 2>/dev/null; then
    STEP=path
    if listed_as_changed "inputs/$name.json"; then
      STEP=check
      if check_books; then STAGED="${STAGED:+$STAGED, }$name"; return 0; fi
    fi
  fi
  if [ "$had" = 1 ]; then
    mv -f "$W/$name.previous" "$dest" 2>/dev/null || finish failed "could not restore inputs/$name.json; nothing committed or pushed"
  else
    rm -f "$dest" 2>/dev/null || finish failed "could not restore inputs/$name.json; nothing committed or pushed"
    [ "$made" = 0 ] || rmdir "$folder" 2>/dev/null || true
  fi
  return 1
}

not_staged() { echo "arch-survey: $1 summary not staged ($STEP)"; }

# One input at a time, so one bad summary does not cost the other or the day's rows.
stage_inputs() {
  [ -z "$CFO_REPO" ] || stage_input cfo "${ARCH_CFO_CLONE_URL:-https://github.com/$CFO_REPO.git}" || not_staged cfo
  [ -z "$QUALITY_REPO" ] || stage_input quality "${ARCH_QUALITY_CLONE_URL:-https://github.com/$QUALITY_REPO.git}" || not_staged quality
}

ensure_pr() {
  [ "$NEED_PR" = 1 ] || return 0
  if g rev-parse -q --verify "refs/remotes/origin/$BRANCH" >/dev/null \
      && [ "$(g rev-list --count "origin/main..origin/$BRANCH")" -gt 0 ]; then
    bg gh api "repos/$REPO/pulls" -f title="Architecture brief ${BRANCH#arch/brief-}: survey rows (brief pending)" \
      -f head="$BRANCH" -f base=main \
      -f body="The daily survey job wrote these rows. The weekly run adds the brief to this pull request." \
      --jq .html_url >"$W/pr.out" 2>"$W/pr.err" || finish failed "pull request not opened"
    echo "arch-survey: opened a pull request for $BRANCH"
  fi
}

run_job() {
  exec 3>&1
  trap 'if [ -n "$W" ]; then rm -rf "$W"; fi' EXIT
  trap interrupted INT TERM HUP
  W=$(mktemp -d)
  B="$W/books"
  mkdir "$W/run"
  cd "$W/run"
  trap 'finish failed "unexpected error at line $LINENO"' ERR
  export TZ=$TZNAME GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 GIT_ATTR_NOSYSTEM=1

  gate
  [ -f "$PROJECTS" ] && [ -r "$PROJECTS" ] || finish failed "the --projects file is missing or unreadable"
  [ -f "$ARCH_PY" ] || finish failed "arch.py not found"
  [ -f "$CONTEXT_AUDIT" ] || finish failed "context_audit.py not found"

  read_launchd_list

  git_safe clone -q "${ARCH_CLONE_URL:-https://github.com/$REPO.git}" "$B" >/dev/null 2>&1 || finish failed "clone"
  pick_branch

  survey_args
  local code=0
  if [ "$DRY_RUN" = 1 ]; then
    bg "${PY[@]}" "$ARCH_PY" "${SURVEY[@]}" --dry-run >"$W/survey.out" 2>"$W/survey.err" || code=$?
    [ "$code" = 0 ] || finish failed "survey exited $code on $BRANCH"
    report_survey
    run_check
    stage_inputs
    finish dry-run "would add $OBS observations, $RISKS risks, $QS questions to $BRANCH${STAGED:+; would stage $STAGED}; nothing pushed, no pull request opened"
  fi

  bg "${PY[@]}" "$ARCH_PY" "${SURVEY[@]}" >"$W/survey.out" 2>"$W/survey.err" || code=$?
  [ "$code" = 0 ] || finish failed "survey exited $code on $BRANCH"
  report_survey
  run_check
  stage_inputs

  local rec path stray=0 add=()
  g status --porcelain=v1 -z --untracked-files=all >"$W/status.out" 2>/dev/null || finish failed "could not read the clone's changes"
  while IFS= read -r -d '' rec; do
    path=${rec:3}
    if allowed_name "$path"; then add+=("$path"); else stray=1; fi
  done <"$W/status.out"
  [ "$stray" = 0 ] || finish failed "a file other than $(allowed_words) changed; nothing committed or pushed"

  if [ ${#add[@]} = 0 ]; then
    ensure_pr
    finish nothing-to-add "survey added nothing"
  fi

  g add -- "${add[@]}" >/dev/null 2>&1 || finish failed "could not add the changed files"
  g commit -q -m "Survey $SURVEY_DATE: $OBS observations, $RISKS risks, $QS questions${STAGED:+; staged $STAGED}" \
    -m "Added by the Mac job (agent-kit plugins/architecture daily-survey.sh)." >/dev/null 2>&1 || finish failed "commit"
  local committed=0 other=0
  g diff --name-only -z HEAD~1 HEAD >"$W/commit-files.out" 2>/dev/null || finish failed "could not read the commit"
  while IFS= read -r -d '' path; do
    committed=$((committed + 1))
    allowed_name "$path" || other=1
  done <"$W/commit-files.out"
  { [ "$committed" -gt 0 ] && [ "$other" = 0 ]; } || finish failed "the commit holds a file other than $(allowed_words); nothing pushed"
  code=0
  push_brief "$BRANCH" || code=$?
  [ "$code" != 3 ] || finish failed "refused a branch that is not arch/brief-DATE"
  [ "$code" = 0 ] || finish rejected "the push to $BRANCH was refused; nothing changed on the remote"
  local sent
  sent=$(g rev-parse --short HEAD)
  echo "arch-survey: sent $sent to $BRANCH"
  ensure_pr
  finish pushed "$OBS observations, $RISKS risks, $QS questions${STAGED:+, staged $STAGED} on $BRANCH"
}

main() {
  parse_args "$@"
  set_python
  case "$ACTION" in install) check_sensors ;; run) [ "$PRINT_PLIST" = 0 ] || check_sensors ;; esac
  manage_agent
  if [ "$PRINT_PLIST" = 1 ]; then print_plist; exit 0; fi
  run_job
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then main "$@"; fi
