#!/usr/bin/env bash
# Daily Mac job: survey this Mac's launchd jobs and project branch activity into the architecture
# books, and hand the new rows to the week's brief pull request.
#
# launchd starts it every hour. It does work at most once per local day, from 05:00, until one run
# ends nothing-to-add or pushed. It clones the books repo fresh, runs arch.py survey and arch.py
# check, commits only observations.csv, risks.csv and questions.md, and pushes one arch/brief-DATE
# branch as a plain fast-forward. It opens a pull request when the branch has commits and none is
# open. It never forces, merges, approves, closes or deletes anything and never pushes to main.
#
# One run ends in exactly one state: skipped, nothing-to-add, pushed (exit 0), or rejected, failed
# (exit 1). Only nothing-to-add and pushed write today's stamp under --scheduled, so a rejected or
# failed run is retried at the next hour. Output holds only a state name, counts, dates and the
# branch name; the reports of arch.py, git and gh are dropped, so no job label, project name or path
# reaches the log. To see why a run failed, run it again by hand with --dry-run, or run arch.py.
#
# Usage:
#   daily-survey.sh --install | --uninstall | --status | --run-now   # manage the launchd agent
#   daily-survey.sh --repo OWNER/NAME --projects FILE --owner LOGIN [--dry-run]   # one run
#   daily-survey.sh --repo OWNER/NAME --projects FILE --owner LOGIN --scheduled   # what launchd runs
#   daily-survey.sh --repo OWNER/NAME --projects FILE --owner LOGIN --print-plist
# --install takes the same --repo, --projects and --owner and stores them in the agent. --projects is
# the projects file arch.py reads and --owner the GitHub login whose clones the activity sensor may
# read. Optional, for tests: --launch-agents DIR, --tasks-dir DIR, --home DIR, passed to arch.py.
# --scheduled skips a dark wake, when the Mac is briefly awake with no display and the network may
# drop, and the next hour tries again. Outside its window or once done today it prints nothing.
#
# Needs git, gh (logged in) and uv. Test hooks: ARCH_CLONE_URL (clone from here instead of GitHub),
# ARCH_PYTHON (a Python 3.10+ instead of uv), ARCH_JOB_PATH (the agent's PATH), ARCH_TZ (default
# America/Denver), ARCH_NOW (the local date-time to use as now, like 2026-11-22T07:00),
# ARCH_STATE_DIR (where the stamp arch-survey.done lives; default ~/Library/Application
# Support/agent-kit), ARCH_PMSET (the pmset to ask; default /usr/bin/pmset).
set -Eeuo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
SELF="$HERE/$(basename "${BASH_SOURCE[0]}")"
ARCH_PY="$HERE/arch.py"
LABEL=dev.agent-kit.arch-survey
TZNAME=${ARCH_TZ:-America/Denver}
BRANCH_RE='^arch/brief-[0-9]{4}-[0-9]{2}-[0-9]{2}$'
REPO_RE='^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$'
OWNER_RE='^[A-Za-z0-9][A-Za-z0-9-]*$'
SAFE_PATH_RE='^[A-Za-z0-9_./~+@: -]+$'

PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOGFILE="$HOME/Library/Logs/arch-survey.log"
JOB_PATH=${ARCH_JOB_PATH:-/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:/usr/bin:/bin}
DOMAIN="gui/$(id -u)"
STAMP="${ARCH_STATE_DIR:-$HOME/Library/Application Support/agent-kit}/arch-survey.done"

REPO=""; PROJECTS=""; OWNER=""; LAUNCH_AGENTS=""; TASKS_DIR=""; HOME_DIR=""
DRY_RUN=0; PRINT_PLIST=0; SCHEDULED=0; ACTION=run
W=""; TODAY=""; HOUR=""; SUNDAY=""; BRANCH=""; NEED_PR=0
OBS=0; RISKS=0; QS=0

usage() { sed -n '/^# Usage:/,/^# drop, and the next hour/p' "$SELF" | sed 's/^# \{0,3\}//' >&2; exit 2; }

parse_args() {
  while [ $# -gt 0 ]; do
    case "$1" in
      --repo) [ $# -ge 2 ] || usage; REPO=$2; shift 2 ;;
      --projects) [ $# -ge 2 ] || usage; PROJECTS=$2; shift 2 ;;
      --owner) [ $# -ge 2 ] || usage; OWNER=$2; shift 2 ;;
      --launch-agents) [ $# -ge 2 ] || usage; LAUNCH_AGENTS=$2; shift 2 ;;
      --tasks-dir) [ $# -ge 2 ] || usage; TASKS_DIR=$2; shift 2 ;;
      --home) [ $# -ge 2 ] || usage; HOME_DIR=$2; shift 2 ;;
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
  [[ $REPO =~ $REPO_RE ]] || { echo "Pass --repo OWNER/NAME." >&2; usage; }
  [ -n "$PROJECTS" ] || { echo "Pass --projects FILE." >&2; usage; }
  [[ $OWNER =~ $OWNER_RE ]] || { echo "Pass --owner LOGIN." >&2; usage; }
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
      bash "$SELF" --repo "$REPO" --projects "$PROJECTS" --owner "$OWNER" \
        ${LAUNCH_AGENTS:+--launch-agents "$LAUNCH_AGENTS"} ${TASKS_DIR:+--tasks-dir "$TASKS_DIR"} ${HOME_DIR:+--home "$HOME_DIR"} \
        --print-plist > "$PLIST.tmp"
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
      launchctl kickstart "$DOMAIN/$LABEL" || { echo "Not installed. Install it with --install." >&2; exit 1; }
      echo "Started. Follow it with: tail -f $LOGFILE"
      exit 0 ;;
  esac
}

print_plist() {
  local path extra=""
  for path in "$PROJECTS" "$LAUNCH_AGENTS" "$TASKS_DIR" "$HOME_DIR" "$SELF"; do
    [ -z "$path" ] || [[ $path =~ $SAFE_PATH_RE ]] || { echo "A path has a character a plist cannot hold safely: use plain letters, digits and . _ / ~ + @ : -" >&2; exit 2; }
  done
  [ -z "$LAUNCH_AGENTS" ] || extra="$extra<string>--launch-agents</string><string>$(absolute "$LAUNCH_AGENTS")</string>"
  [ -z "$TASKS_DIR" ] || extra="$extra<string>--tasks-dir</string><string>$(absolute "$TASKS_DIR")</string>"
  [ -z "$HOME_DIR" ] || extra="$extra<string>--home</string><string>$(absolute "$HOME_DIR")</string>"
  cat <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>/bin/bash</string><string>$SELF</string><string>--repo</string><string>$REPO</string><string>--projects</string><string>$(absolute "$PROJECTS")</string><string>--owner</string><string>$OWNER</string>$extra<string>--scheduled</string></array>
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

notify() {
  if command -v osascript >/dev/null; then
    osascript -e 'on run argv' -e 'display notification (item 1 of argv) with title "Architecture survey"' \
      -e 'end run' "$1" >/dev/null 2>&1 || true
  fi
}

# Print the state, write the stamp for the two states that earn it, and exit. A subshell only exits;
# its caller's failure ends the run once.
finish() {
  local state=$1 detail=${2:-} code=0
  trap - ERR
  [ "$BASH_SUBSHELL" = 0 ] || exit 1
  case "$state" in rejected|failed) code=1 ;; esac
  echo "arch-survey: $state${detail:+ ($detail)}"
  case "$state" in
    nothing-to-add|pushed)
      if [ "$SCHEDULED" = 1 ]; then
        mkdir -p "$(dirname "$STAMP")"
        printf '%s\n' "$TODAY" >"$STAMP"
      fi ;;
  esac
  [ "$code" = 0 ] || notify "$state"
  exit "$code"
}

gate() {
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
  if [ "$SCHEDULED" = 1 ]; then
    [ "$HOUR" -ge 5 ] || exit 0
    [ "$(cat "$STAMP" 2>/dev/null || true)" != "$TODAY" ] || exit 0
    local caps
    caps=$("${ARCH_PMSET:-/usr/bin/pmset}" -g systemstate 2>/dev/null | sed -n 's/^.*Current System Capabilities are: *//p' | head -n 1) || caps=""
    case " $caps " in
      "  "|*" Graphics "*) ;;
      *) finish skipped "dark wake; trying again next hour" ;;
    esac
  fi
}

# The head branch of the oldest open pull request from this repo named arch/brief-DATE; else an
# unmerged remote branch arch/brief-SUNDAY; else a new one from origin/main. Sets BRANCH and NEED_PR.
pick_branch() {
  local pulls open
  pulls=$(gh api "repos/$REPO/pulls?state=open&per_page=100" 2>/dev/null) || finish failed "could not list pull requests"
  open=$(printf '%s' "$pulls" | py '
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
print(found[0][1] if found else "")' "$REPO") || finish failed "unreadable pull request list"
  if [ -n "$open" ]; then
    [[ $open =~ $BRANCH_RE ]] || finish failed "pull request branch name"
    git rev-parse -q --verify "refs/remotes/origin/$open" >/dev/null || finish failed "the open pull request's branch is not in the clone"
    BRANCH=$open; NEED_PR=0
    git checkout -q -B "$BRANCH" "origin/$BRANCH" 2>/dev/null || finish failed "checkout"
    return
  fi
  NEED_PR=1
  BRANCH="arch/brief-$SUNDAY"
  [[ $BRANCH =~ $BRANCH_RE ]] || finish failed "branch name"
  if git rev-parse -q --verify "refs/remotes/origin/$BRANCH" >/dev/null && ! git merge-base --is-ancestor "origin/$BRANCH" origin/main; then
    git checkout -q -B "$BRANCH" "origin/$BRANCH" 2>/dev/null || finish failed "checkout"
  else
    git checkout -q -B "$BRANCH" origin/main 2>/dev/null || finish failed "checkout"
  fi
}

# The only place that pushes. A plain fast-forward to arch/brief-DATE, with the gh credential helper.
push_brief() {
  local branch=$1
  [[ $branch =~ $BRANCH_RE ]] || return 3
  git -c credential.helper= -c 'credential.helper=!gh auth git-credential' push -q origin "HEAD:refs/heads/$branch" >"$W/push.out" 2>&1
}

# Sets OBS, RISKS and QS from the survey's own counts line, and nothing else of its report.
read_counts() {
  local line
  line=$(grep -E '^(added|would add) [0-9]+ observations, [0-9]+ risks, [0-9]+ questions$' "$W/survey.out" | head -n 1) || true
  [[ $line =~ ([0-9]+)\ observations,\ ([0-9]+)\ risks,\ ([0-9]+)\ questions$ ]] || return 1
  OBS=${BASH_REMATCH[1]}; RISKS=${BASH_REMATCH[2]}; QS=${BASH_REMATCH[3]}
}

survey_args() {
  SURVEY=(survey "$B" --projects "$PROJECTS" --owner "$OWNER")
  [ -z "$LAUNCH_AGENTS" ] || SURVEY+=(--launch-agents "$LAUNCH_AGENTS")
  [ -z "$TASKS_DIR" ] || SURVEY+=(--tasks-dir "$TASKS_DIR")
  [ -z "$HOME_DIR" ] || SURVEY+=(--home "$HOME_DIR")
}

ensure_pr() {
  [ "$NEED_PR" = 1 ] || return 0
  if git rev-parse -q --verify "refs/remotes/origin/$BRANCH" >/dev/null \
      && [ "$(git rev-list --count "origin/main..origin/$BRANCH")" -gt 0 ]; then
    gh api "repos/$REPO/pulls" -f title="Architecture brief ${BRANCH#arch/brief-}: survey rows (brief pending)" \
      -f head="$BRANCH" -f base=main \
      -f body="The daily survey job wrote these rows. The weekly run adds the brief to this pull request." \
      --jq .html_url >"$W/pr.out" 2>"$W/pr.err" || finish failed "pull request not opened"
    echo "arch-survey: opened a pull request for $BRANCH"
  fi
}

run_job() {
  if [ -n "${ARCH_PYTHON:-}" ]; then PY=("$ARCH_PYTHON" -I); else PY=(uv run --no-project --quiet --python 3.12 python -I); fi
  W=$(mktemp -d)
  B="$W/books"
  trap 'rm -rf "$W"' EXIT
  trap 'finish failed "unexpected error at line $LINENO"' ERR
  export TZ=$TZNAME

  gate
  [ -f "$PROJECTS" ] && [ -r "$PROJECTS" ] || finish failed "the --projects file is missing or unreadable"
  [ -f "$ARCH_PY" ] || finish failed "arch.py not found"

  if [ -n "${ARCH_CLONE_URL:-}" ]; then
    git clone -q "$ARCH_CLONE_URL" "$B" >/dev/null 2>&1 || finish failed "clone"
  else
    gh repo clone "$REPO" "$B" -- -q >/dev/null 2>&1 || finish failed "clone"
  fi
  cd "$B"
  git config user.name >/dev/null 2>&1 || git config user.name "agent-kit architecture survey"
  git config user.email >/dev/null 2>&1 || git config user.email "agent-kit-survey@users.noreply.github.com"
  pick_branch
  echo "arch-survey: $TODAY branch $BRANCH dry_run $DRY_RUN"

  survey_args
  local code=0
  if [ "$DRY_RUN" = 1 ]; then
    "${PY[@]}" "$ARCH_PY" "${SURVEY[@]}" --dry-run >"$W/survey.out" 2>"$W/survey.err" || code=$?
    [ "$code" = 0 ] || finish failed "survey exited $code"
    read_counts || finish failed "no counts line in the survey report"
    echo "arch-survey: dry run; would add $OBS observations, $RISKS risks, $QS questions to $BRANCH; nothing pushed, no pull request opened"
    exit 0
  fi

  "${PY[@]}" "$ARCH_PY" "${SURVEY[@]}" >"$W/survey.out" 2>"$W/survey.err" || code=$?
  [ "$code" = 0 ] || finish failed "survey exited $code"
  read_counts || finish failed "no counts line in the survey report"
  "${PY[@]}" "$ARCH_PY" check "$B" --base origin/main >"$W/check.out" 2>"$W/check.err" || code=$?
  [ "$code" = 0 ] || finish failed "check exited $code; nothing committed or pushed"

  local rec path stray=0 add=()
  while IFS= read -r -d '' rec; do
    path=${rec:3}
    case "$path" in
      observations.csv|risks.csv|questions.md) add+=("$path") ;;
      *) stray=1 ;;
    esac
  done < <(git status --porcelain=v1 -z --untracked-files=all)
  [ "$stray" = 0 ] || finish failed "a file other than observations.csv, risks.csv and questions.md changed; nothing committed or pushed"

  if [ ${#add[@]} = 0 ]; then
    ensure_pr
    finish nothing-to-add "survey added nothing"
  fi

  git add -- "${add[@]}"
  git commit -q -m "Survey $TODAY: $OBS observations, $RISKS risks, $QS questions" \
    -m "Added by the Mac job (agent-kit plugins/architecture daily-survey.sh)." >/dev/null 2>&1 || finish failed "commit"
  code=0
  push_brief "$BRANCH" || code=$?
  [ "$code" != 3 ] || finish failed "refused a branch that is not arch/brief-DATE"
  [ "$code" = 0 ] || finish rejected "the push to $BRANCH was refused; nothing changed on the remote"
  echo "arch-survey: sent $(git rev-parse --short HEAD) to $BRANCH"
  ensure_pr
  finish pushed "$OBS observations, $RISKS risks, $QS questions on $BRANCH"
}

main() {
  parse_args "$@"
  manage_agent
  if [ "$PRINT_PLIST" = 1 ]; then print_plist; exit 0; fi
  run_job
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then main "$@"; fi
