#!/usr/bin/env python3
"""Check, summarize and survey the Head of Architecture's books.

    uv run --python 3.12 arch.py check BOOKS [--base REF] [--projects FILE]
    uv run --python 3.12 arch.py summary BOOKS [--json | --proposals] [--base REF]
    uv run --python 3.12 arch.py survey BOOKS --projects FILE --owner LOGIN [--launch-agents DIR]
        [--tasks-dir DIR] [--home DIR] [--window-days N] [--sensors LIST] [--launchd-list FILE] [--heartbeat] [--dry-run]
    uv run --python 3.12 arch.py risk EVENT BOOKS [--id A12] [--component NAME] [--failure-mode NAME]
        [--evidence TEXT] [--question Q7] [--note TEXT] [--consequence N --likelihood N --detection N]
        [--option KIND] [--base REF] [--dry-run]
    uv run --python 3.12 arch.py roadmap-entry BOOKS --id A12 --roadmap PATH [--section TITLE] [--base REF] [--dry-run]

Exit 0 when clean, 1 when the books have problems, 2 when an input is missing or unusable,
3 when another writer holds the books lock (retry later).
Python 3.10 or later, standard library only, no network.
"""
from __future__ import annotations

import argparse
import contextlib
import csv
import errno
import hashlib
import io
import itertools
import json
import os
import plistlib
import re
import stat
import subprocess
import sys
import tempfile
import unicodedata
from collections import deque
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta, timezone
from decimal import ROUND_FLOOR, Decimal, InvalidOperation
from functools import cached_property
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterator, NamedTuple

RISKS = "risks.csv"
RUBRIC = "rubric.csv"
OBSERVATIONS = "observations.csv"
SYSTEMS = "systems.yaml"
QUESTIONS = "questions.md"
LOCK = ".arch.lock"
PROPOSALS = "proposals"
PROPOSALS_README = "README.md"
INPUTS = "inputs"
CFO_INPUT = "cfo.json"
QUALITY_INPUT = "quality.json"
DECISIONS = "decisions"
MAX_PROPOSALS = 500
MAX_PROPOSED_PER_WEEK = 3
OPTION_KINDS = ("conservative", "recommended", "bold")
LABELS = ("measured", "inferred", "guess")
CASH_FIGURES = ("cash_once_usd", "cash_monthly_usd")
ENTRY_KEYS = ("title", "what", "where", "depends_on", "playbook", "done_when", "prioritize_when")
FITS_LINE = "- Fits the CFO's headroom:"
FITS_WORDS = {"yes": "yes", "no": "no", "unjudged": "not judged"}
OBS_COLUMNS = ("date", "sensor", "subject", "fact", "detail")
SCHEDULE_FACTS = ("listed", "ignored", "unlisted", "missing", "gone")
ACTIVITY_FACTS = ("consistent", "active-quiet", "dormant-busy", "unread", "gone")
LIVENESS_FACTS = ("ok", "failing", "not-loaded", "quiet", "unread", "gone")
PINS_ACTIONS_FACTS = ("sha", "floating", "none", "unread", "gone")
PINS_DEPS_FACTS = ("locked", "unlocked", "none", "unread", "gone")
PINS_FACTS = ("sha", "floating", "locked", "unlocked", "none", "unread", "gone")
PINS_HALVES = {"actions": PINS_ACTIONS_FACTS, "deps": PINS_DEPS_FACTS}
PINS_MODES = {"floating": "floating-action", "unlocked": "unlocked-deps"}
FIRST_PARTY_OWNERS = ("actions", "github")
SKIPPED_FOLDERS = ("node_modules", ".venv", ".git")
NODE_LOCKS = ("package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml", "yarn.lock", "bun.lock", "bun.lockb")
PYTHON_LOCKS = ("uv.lock", "poetry.lock", "pdm.lock", "pylock.toml")
LOCK_NAMES = frozenset(NODE_LOCKS + PYTHON_LOCKS)
NODE_DEPENDENCY_KEYS = ("dependencies", "devDependencies", "optionalDependencies")
MAX_PIN_DEPTH = 3
MAX_PIN_FILES = 200
MAX_PIN_ENTRIES = 5000
MAX_PIN_FILE_BYTES = 1_000_000
MAX_PIN_FLOW_CHARS = 4096
MAX_BRANCH_NAME = 200
HEARTBEAT = ("liveness", "survey")
HEARTBEAT_FACT = "ran"
GONE = "gone"
RISK_KINDS = ("launchd", "runner")
DEFAULT_SENSORS = ("schedule", "activity")
CONTEXT_AUDIT = "context-audit"
CONTEXT_AUDIT_FACTS = ("ok", "due", "unread", "gone")
AUDIT_TIMEOUT = 300
AUDIT_REASONS = {
    "no-record": "no audit record",
    "unreadable-record": "an audit record it could not read",
    "old": "a last audit more than 90 days old",
    "always-grew": "always-loaded text grown more than 20% since the last audit",
    "index-grew": "skill index text grown more than 20% since the last audit",
    "invoke-grew": "invoked text grown more than 20% since the last audit",
    "unknown": "a reason it did not recognize",
}
KINDS = ("launchd", "runner", "task")
RUNNER_PREFIX = "actions.runner."
SCHEDULE_KEYS = ("KeepAlive", "RunAtLoad", "StartCalendarInterval", "StartInterval", "WatchPaths")
COMPONENT_STATES = ("proposed", "confirmed")
COMPONENT_KEYS = ("project", "what", "runs_on", "state", "jobs", "quiet_after_days")
SYSTEMS_KEYS = ("version", "components", "ignore")
PROJECT_STATES = ("active", "dormant", "proposed")
UNLISTED = "unlisted-job"
LIVENESS_MODES = {"failing": "job-failing", "not-loaded": "job-stopped", "quiet": "job-stopped"}
MAX_LABEL = 200
MAX_PLIST_BYTES = 1_000_000
MAX_CONFIG_BYTES = 1_000_000
MAX_LOG_TAIL = 65_536
MAX_LOG_ENTRIES = 2000
MAX_LOG_DEPTH = 16
MAX_WINDOW_DAYS = 60
MAX_QUIET_DAYS = 60
MAX_LIST_BYTES = 1_000_000
LIST_HEADER = "PID\tStatus\tLabel"
UNCOUNTED_MOVES = ("clone:", "branch:", "reset:")
RISK_COLUMNS = ("risk_id", "date", "event", "component", "failure_mode", "consequence",
                "likelihood", "detection", "evidence", "question", "note")
RUBRIC_COLUMNS = ("failure_mode", "consequence", "likelihood", "detection", "why")
SCORE_COLUMNS = ("consequence", "likelihood", "detection")
MAX_CELL = 1000
MAX_FILE_BYTES = 5_000_000
MAX_NAME = 64
RECEIPT = "receipt:"

UNSEEN = "unseen"
STATES = (UNSEEN, "observed", "open", "proposed", "accepted", "declined", "mitigating", "closed")
EVENTS = ("observe", "open", "rescore", "propose", "accept", "decline", "mitigate", "close", "reopen")

TRANSITIONS = {
    (UNSEEN, "observe"): "observed",
    ("observed", "open"): "open",
    ("open", "rescore"): "open",
    ("open", "propose"): "proposed",
    ("proposed", "rescore"): "proposed",
    ("proposed", "accept"): "accepted",
    ("proposed", "decline"): "declined",
    ("accepted", "rescore"): "accepted",
    ("accepted", "mitigate"): "mitigating",
    ("declined", "rescore"): "declined",
    ("declined", "reopen"): "open",
    ("mitigating", "rescore"): "mitigating",
    ("mitigating", "close"): "closed",
    ("closed", "reopen"): "open",
}

SCORED_EVENTS = ("open", "rescore")
EVIDENCE_EVENTS = ("observe", "rescore", "accept", "decline", "mitigate", "close", "reopen")
QUESTION_EVENTS = ("propose", "rescore", "accept", "decline")
ANSWER_EVENTS = ("accept", "decline")
LIVE_STATES = ("open", "proposed", "accepted", "mitigating")
BAD_CATEGORIES = ("Cc", "Cf", "Co", "Cs", "Zl", "Zp")
TIERS = ("P0", "P1", "P2", "P3")

_ID = re.compile(r"A[1-9][0-9]*")
_DATE = re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})")
_QUESTION = re.compile(r"Q[1-9][0-9]*")
_SCORE = re.compile(r"[1-4]")
_NAME = re.compile(r"[a-z0-9][a-z0-9-]*")
_PROGRAM = re.compile(r"[A-Za-z0-9._+-]{1,64}")
_REFLOG_HEAD = re.compile(r"[0-9a-f]{40,64} [0-9a-f]{40,64} .* ([0-9]{1,11}) [+-][0-9]{4}")
_SECTION = re.compile(r'\[\s*([A-Za-z][A-Za-z0-9.-]*)(?:\s+"([^"\\]*)")?\s*\]')
_KEYLINE = re.compile(r"([A-Za-z][A-Za-z0-9-]*)\s*=(.*)")
_PROJECT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_OWNER = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")
_INDICATOR = re.compile(r"[|>](?:[1-9][+-]?|[+-][1-9]?)?")
_USE_SHA = re.compile(r"[0-9a-fA-F]{40}")
_USE_DIGEST = re.compile(r"@(?:sha256:[0-9a-f]{64}|sha384:[0-9a-f]{96}|sha512:[0-9a-f]{128})\Z")
_USE_TAG = re.compile(r"v?[0-9][0-9A-Za-z._+-]*")
_HEAD_REF = re.compile(r"ref:\s*(refs/\S+)")
_REQUIREMENT_HEAD = re.compile(r"[A-Za-z0-9]")
_PROPOSAL_FILE = re.compile(r"Q[1-9][0-9]*\.json")
_DECISION_FILE = re.compile(r"Q[1-9][0-9]*\.md")
_READS_AS_DONE = re.compile(r"\s+[—–-]+\s*done\.?$", re.IGNORECASE)
_READS_AS_ID = re.compile(r"[a-z]+ \d+\.\s")
DECISION_RISK = "- Risk: "
DECISION_OPTION = "- Option: "
ENTRY_LABELS = (("What", "what"), ("Where", "where"), ("Depends on", "depends_on"), ("Playbook", "playbook"),
                ("Done when", "done_when"), ("Prioritize when", "prioritize_when"))
RISK_FIELD = "**Risk:**"
_HEADING = re.compile(r"(#{1,6})\s+(.*?)\s*$")
_FENCE = re.compile(r"\s*(`{3,}(?=[^`]*$)|~{3,})(.*)$")
_TIER_HEADING = re.compile(r"(P[0-3])\b")
_ENTRY_ID = re.compile(r"(?P<id>(?P<prefix>[A-Za-z]+)[0-9]+[a-z]?(?:\.[0-9]+)*)\.\s")
_MONEY = re.compile(r"[0-9]{1,7}\.[0-9]{2}")
_FIGURE = re.compile(r"-?[0-9]{1,12}(\.[0-9]{1,6})?")
_POINTER = re.compile(r"(/([^~/`]|~0|~1)*)+")
_MONTH = re.compile(r"[0-9]{4}-[0-9]{2}")
_WEEK = re.compile(r"[0-9]{4}-W[0-9]{2}")
_FORMULA_FIRST = "=+-@＝＋－＠"


class Unusable(Exception):
    pass


class Refused(Exception):
    pass


class Problem(NamedTuple):
    file: str
    line: int
    message: str

    def __str__(self) -> str:
        return f"{self.file}:{self.line}: {self.message}"


class Row(NamedTuple):
    line: int
    cells: dict


@dataclass
class BaseView:
    old_lines: int = 0
    rubric: dict | None = None
    proposals: dict | None = None
    decisions: dict = field(default_factory=dict)
    decisions_folder: Path | None = None


@dataclass
class Risk:
    risk_id: str
    state: str
    component: str
    failure_mode: str
    scores: tuple | None
    question: str | None
    first_date: str
    last_date: str
    events: int


def score(consequence: int, likelihood: int, detection: int) -> int:
    return consequence * likelihood * detection


def tier(consequence: int, likelihood: int, total: int) -> str:
    if (consequence == 4 and likelihood >= 2) or total >= 36:
        return "P0"
    if total >= 18:
        return "P1"
    if total >= 8:
        return "P2"
    return "P3"


def text_problem(value: str) -> str | None:
    if any(unicodedata.category(char) in BAD_CATEGORIES for char in value):
        return "contains a control or invisible character (a spreadsheet or a terminal would act on it, or it hides what the text says)"
    if value != value.strip():
        return "has leading or trailing whitespace"
    if value and value[0] in _FORMULA_FIRST:
        return "starts with = + - or @ (a spreadsheet would run it as a formula)"
    if len(value) > MAX_CELL:
        return f"is longer than {MAX_CELL} characters"
    return None


def name_problem(value: str) -> bool:
    return not (_NAME.fullmatch(value) and len(value) <= MAX_NAME)


def receipt(evidence: str) -> bool:
    return evidence.startswith(RECEIPT) and bool(evidence[len(RECEIPT):].strip())


def utc_today() -> date:
    return datetime.now(timezone.utc).date()


def valid_date(text: str) -> bool:
    match = _DATE.fullmatch(text)
    if not match:
        return False
    try:
        date(int(match[1]), int(match[2]), int(match[3]))
    except ValueError:
        return False
    return True


def read_table(name: str, data: bytes, columns: tuple) -> tuple[list[Row], list[Problem]]:
    problems: list[Problem] = []
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        return [], [Problem(name, 1, f"is not valid UTF-8 ({error.reason} at byte {error.start})")]
    if text and not text.endswith("\n"):
        problems.append(Problem(name, text.count("\n") + 1, "the file must end with a newline"))
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    rows: list[Row] = []
    previous_end = 0
    while True:
        try:
            record = next(reader)
        except StopIteration:
            break
        except csv.Error as error:
            problems.append(Problem(name, previous_end + 1, f"is not valid CSV ({error})"))
            return [], problems
        start, previous_end = previous_end + 1, reader.line_num
        if start == 1:
            if tuple(record) != columns:
                problems.append(Problem(name, 1, "header must be exactly " + ",".join(columns)))
                return [], problems
            continue
        if not record:
            problems.append(Problem(name, start, "empty line"))
            continue
        if len(record) != len(columns):
            problems.append(Problem(name, start, f"has {len(record)} cells, expected {len(columns)}"))
            continue
        cells = dict(zip(columns, record))
        bad = False
        for column, value in cells.items():
            why = text_problem(value)
            if why:
                problems.append(Problem(name, start, f"{column} {why}"))
                bad = True
        if not bad:
            rows.append(Row(start, cells))
    if not text:
        problems.append(Problem(name, 1, "header must be exactly " + ",".join(columns)))
    return rows, problems


def read_rubric(data: bytes) -> tuple[dict, list[Problem]]:
    rows, problems = read_table(RUBRIC, data, RUBRIC_COLUMNS)
    rubric: dict = {}
    for row in rows:
        cells = row.cells
        mode = cells["failure_mode"]
        if not mode:
            problems.append(Problem(RUBRIC, row.line, "failure_mode is empty"))
            continue
        if name_problem(mode):
            problems.append(Problem(RUBRIC, row.line, f"failure_mode must be lowercase letters, digits and hyphens, starting with a letter or digit, at most {MAX_NAME} characters"))
            continue
        if mode in rubric:
            problems.append(Problem(RUBRIC, row.line, f"failure_mode {mode} is listed twice"))
            continue
        scores = []
        for column in SCORE_COLUMNS:
            if not _SCORE.fullmatch(cells[column]):
                problems.append(Problem(RUBRIC, row.line, f"{column} must be an integer from 1 to 4"))
            else:
                scores.append(int(cells[column]))
        if len(scores) == len(SCORE_COLUMNS):
            rubric[mode] = tuple(scores)
    return rubric, problems


def parse_scores(cells: dict) -> tuple[tuple | None, list[str]]:
    given = [cells[column] for column in SCORE_COLUMNS]
    if not any(given):
        return None, []
    issues = []
    for column in SCORE_COLUMNS:
        if cells[column] and not _SCORE.fullmatch(cells[column]):
            issues.append(f"{column} must be an integer from 1 to 4")
    if issues:
        return None, issues
    if not all(given):
        return None, ["the three scores come together: consequence, likelihood and detection"]
    return tuple(int(value) for value in given), []


def expected_scores(rubric: dict, view: BaseView | None, failure_mode: str) -> tuple | None:
    return ((view.rubric if view else None) or {}).get(failure_mode, rubric.get(failure_mode))


def fold(rows: list[Row], rubric: dict, view: BaseView | None = None) -> tuple[dict, list[Problem]]:
    view = view or BaseView()
    problems: list[Problem] = []
    risks: dict = {}
    states: dict = {}
    proposed_in_week: dict = {}
    for row in rows:
        cells = row.cells

        def report(message: str) -> None:
            problems.append(Problem(RISKS, row.line, message))

        risk_id, event = cells["risk_id"], cells["event"]
        if not _ID.fullmatch(risk_id):
            report("risk_id must be A followed by digits with no leading zero, like A12")
            continue
        if event not in EVENTS:
            report(f"event must be one of {', '.join(EVENTS)}")
            continue
        when = cells["date"]
        dated = valid_date(when)
        if not dated:
            report("date must be a real date like 2026-11-27")
        elif when > (utc_today() + timedelta(days=1)).isoformat():
            report(f"date {when} is in the future")
        for column in ("component", "failure_mode"):
            if cells[column] and name_problem(cells[column]):
                report(f"{column} must be lowercase letters, digits and hyphens, starting with a letter or digit, at most {MAX_NAME} characters")
        scores, score_issues = parse_scores(cells)
        for issue in score_issues:
            report(issue)
        if cells["question"] and not _QUESTION.fullmatch(cells["question"]):
            report("question must look like Q3")
        known = risks.get(risk_id)
        current = states.get(risk_id, UNSEEN)
        moved = TRANSITIONS.get((current, event))
        if moved is None:
            legal = ", ".join(e for e in EVENTS if (current, e) in TRANSITIONS)
            report(f"illegal move: {event} from {current}; from {current} the legal events are {legal}")
        if event == "propose" and dated and moved is not None:
            week = date.fromisoformat(when).isocalendar()[:2]
            proposed = proposed_in_week.setdefault(week, [])
            if risk_id not in proposed:
                proposed.append(risk_id)
            if view.proposals is not None and row.line > view.old_lines and risk_id not in proposed[:MAX_PROPOSED_PER_WEEK]:
                report(f"at most {MAX_PROPOSED_PER_WEEK} risks may be proposed in one ISO week; {risk_id} is one more in {week[0]}-W{week[1]:02d}")
        if known is None and event == "observe":
            component, failure_mode = cells["component"], cells["failure_mode"]
        elif known is not None:
            component, failure_mode = known.component, known.failure_mode
            for column in ("component", "failure_mode"):
                if cells[column] and cells[column] != getattr(known, column):
                    report(f"{column} is fixed by the observe row; leave it empty or repeat it")
        else:
            component = failure_mode = ""
        if event == "observe":
            for column in ("component", "failure_mode"):
                if not cells[column]:
                    report(f"observe needs {column}")
            if failure_mode and row.line > view.old_lines and failure_mode not in (view.rubric or {}) and failure_mode not in rubric:
                report(f"failure_mode {failure_mode} is not in {RUBRIC}")
        if event in SCORED_EVENTS:
            if scores is None and not score_issues:
                report(f"{event} needs consequence, likelihood and detection")
            expected = expected_scores(rubric, view, failure_mode)
            if event == "open" and row.line > view.old_lines and scores is not None and expected is not None and scores != expected:
                report(f"open scores must equal the {RUBRIC} row for {failure_mode}")
        elif scores is not None or any(cells[column] for column in SCORE_COLUMNS):
            report(f"{event} does not carry scores")
        if event in EVIDENCE_EVENTS and not cells["evidence"]:
            report(f"{event} needs evidence")
        if event == "close" and cells["evidence"] and not receipt(cells["evidence"]):
            report(f"close evidence must start with {RECEIPT} and say what the receipt is")
        if event in QUESTION_EVENTS and not cells["question"]:
            report(f"{event} needs question")
        if event not in QUESTION_EVENTS and cells["question"]:
            report(f"{event} does not carry a question")
        if event in ANSWER_EVENTS and cells["question"] and known is not None and known.question and cells["question"] != known.question:
            report(f"{event} question must equal the propose question ({known.question})")
        if known is not None and dated and valid_date(known.last_date) and when < known.last_date:
            report(f"date {when} is earlier than this risk's previous row ({known.last_date})")
        if known is None and event == "observe" and moved is not None:
            risks[risk_id] = Risk(risk_id, moved, component, failure_mode, None, None,
                                  when, when, 1)
            states[risk_id] = moved
            continue
        if known is None:
            continue
        known.events += 1
        if dated and when > known.last_date:
            known.last_date = when
        if moved is not None:
            known.state = states[risk_id] = moved
            if scores is not None and event in SCORED_EVENTS:
                known.scores = scores
            if cells["question"] and event == "propose":
                known.question = cells["question"]
    return risks, problems


class YamlError(Exception):
    def __init__(self, line: int, message: str):
        super().__init__(message)
        self.line = line
        self.message = message


def _strip_comment(text: str) -> str:
    quote = None
    expect = True
    i = 0
    while i < len(text):
        char = text[i]
        prev = text[i - 1] if i else " "
        after = text[i + 1:i + 2]
        if quote:
            if char == "\\" and quote == '"':
                i += 2
                continue
            if char == quote:
                if quote == "'" and after == "'":
                    i += 2
                    continue
                quote = None
        elif char in "\"'" and expect:
            quote = char
            expect = False
        elif char == "#" and prev in " \t":
            return text[:i]
        elif char in " \t":
            pass
        elif char in "[{,":
            expect = True
        elif char == ":":
            expect = after in ("", " ", "\t")
        elif char == "-" and not text[:i].strip():
            expect = after in ("", " ", "\t")
        else:
            expect = False
        i += 1
    return text


_INT = re.compile(r"[-+]?(0|[1-9]\d*)\Z")
_FLOAT = re.compile(r"[-+]?((0|[1-9]\d*)\.\d*|\.\d+|(0|[1-9]\d*))([eE][-+]?\d+)?\Z")


def _plain(text: str, n: int) -> Any:
    if text.startswith("- ") or text == "-" or text[:1] in "]},":
        raise YamlError(n, "unsupported YAML: plain value starts with '" + text[:1] + "'")
    if ": " in text or text.endswith(":"):
        raise YamlError(n, "unsupported YAML: ': ' inside a plain value (quote it)")
    if text in ("", "~", "null", "Null", "NULL"):
        return None
    if text in ("true", "True", "TRUE"):
        return True
    if text in ("false", "False", "FALSE"):
        return False
    if _INT.match(text):
        return int(text)
    if _FLOAT.match(text):
        return float(text)
    return text


def _quoted(text: str, start: int, n: int) -> tuple[str, int]:
    quote = text[start]
    out: list[str] = []
    i = start + 1
    while i < len(text):
        char = text[i]
        if quote == '"' and char == "\\" and i + 1 < len(text):
            escaped = {"n": "\n", "t": "\t", '"': '"', "\\": "\\"}.get(text[i + 1])
            if escaped is None:
                raise YamlError(n, "unsupported YAML: escape \\" + text[i + 1] + " (only \\n \\t \\\" \\\\ are supported)")
            out.append(escaped)
            i += 2
            continue
        if quote == "'" and char == "'" and text[i + 1:i + 2] == "'":
            out.append("'")
            i += 2
            continue
        if char == quote:
            return "".join(out), i + 1
        out.append(char)
        i += 1
    raise YamlError(n, "unterminated quoted string")


class _Flow:
    def __init__(self, text: str, n: int):
        self.s, self.i, self.n = text, 0, n

    def ws(self) -> None:
        while self.i < len(self.s) and self.s[self.i] in " \t":
            self.i += 1

    def value(self) -> Any:
        self.ws()
        if self.i >= len(self.s):
            raise YamlError(self.n, "unterminated flow collection")
        char = self.s[self.i]
        if char == "{":
            return self.mapping()
        if char == "[":
            return self.sequence()
        if char in "\"'":
            value, self.i = _quoted(self.s, self.i, self.n)
            return value
        if char in "&*!|>":
            raise YamlError(self.n, "unsupported YAML: anchors, tags and block markers inside flow collections")
        start = self.i
        while self.i < len(self.s) and self.s[self.i] not in ",]}":
            self.i += 1
        return _plain(self.s[start:self.i].strip(), self.n)

    def sequence(self) -> list:
        self.i += 1
        out: list = []
        while True:
            self.ws()
            if self.i >= len(self.s):
                raise YamlError(self.n, "unterminated flow list")
            if self.s[self.i] == "]":
                self.i += 1
                return out
            if self.s[self.i] == ",":
                raise YamlError(self.n, "unsupported YAML: empty element in a flow list")
            quoted = self.s[self.i] in "\"'"
            item = self.value()
            if not quoted and isinstance(item, str) and re.search(r"\s", item):
                raise YamlError(self.n, "unsupported YAML: quote flow list items that contain spaces")
            out.append(item)
            self.separator("]")

    def separator(self, closer: str) -> None:
        self.ws()
        if self.i >= len(self.s):
            raise YamlError(self.n, "unterminated flow collection")
        if self.s[self.i] == ",":
            self.i += 1
        elif self.s[self.i] != closer:
            raise YamlError(self.n, f"unsupported YAML: expected ',' or '{closer}' in a flow collection")

    def mapping(self) -> dict:
        self.i += 1
        out: dict = {}
        while True:
            self.ws()
            if self.i >= len(self.s):
                raise YamlError(self.n, "unterminated flow mapping")
            if self.s[self.i] == "}":
                self.i += 1
                return out
            if self.s[self.i] in "\"'":
                key, self.i = _quoted(self.s, self.i, self.n)
            else:
                start = self.i
                while self.i < len(self.s) and self.s[self.i] not in ":,}":
                    self.i += 1
                key = self.s[start:self.i].strip()
            self.ws()
            if self.i >= len(self.s) or self.s[self.i] != ":" or not key:
                raise YamlError(self.n, "unsupported YAML: flow mapping entry without 'key: value'")
            if self.s[self.i + 1:self.i + 2] not in ("", " ", "\t"):
                raise YamlError(self.n, "unsupported YAML: write a space after the colon in an inline map")
            if key in out:
                raise YamlError(self.n, f"unsupported YAML: duplicate key '{key}'")
            self.i += 1
            self.ws()
            if self.i < len(self.s) and self.s[self.i] in ",}":
                out[key] = None
            else:
                out[key] = self.value()
            self.separator("}")


def _inline(text: str, n: int) -> Any:
    text = text.strip()
    if text[:1] in ("{", "["):
        flow = _Flow(text, n)
        value = flow.value()
        flow.ws()
        if flow.i != len(text):
            raise YamlError(n, "unsupported YAML: text after a flow collection")
        return value
    if text[:1] in ("\"", "'"):
        value, end = _quoted(text, 0, n)
        if text[end:].strip():
            raise YamlError(n, "unsupported YAML: text after a quoted string")
        return value
    if text[:1] in ("&", "*", "!", "|", ">", "@", "`", "%"):
        raise YamlError(n, "unsupported YAML: anchors, aliases, tags or block scalars here")
    return _plain(text, n)


def _split_key(text: str) -> tuple[str, str] | None:
    if text[:1] in ("\"", "'"):
        try:
            key, end = _quoted(text, 0, 0)
        except YamlError:
            return None
        after = text[end:]
        if after.startswith(":") and (len(after) == 1 or after[1] == " "):
            return key, after[1:].strip()
        return None
    found = re.search(r":(?: |\Z)", text)
    if not found or found.start() == 0:
        return None
    return text[:found.start()].strip(), text[found.end():].strip()


def _is_seq(text: str) -> bool:
    return text == "-" or text.startswith("- ")


class _Yaml:
    def __init__(self, text: str):
        self.entries: list[tuple[int, int, str]] = []
        for n, line in enumerate(text.splitlines(), 1):
            content = _strip_comment(line).rstrip()
            if not content.strip():
                continue
            lead = content[:len(content) - len(content.lstrip())]
            if "\t" in lead:
                raise YamlError(n, "unsupported YAML: tab indentation")
            self.entries.append((n, len(lead), content.strip()))
        self.pos = 0

    def parse(self) -> Any:
        if not self.entries:
            return None
        n, indent, text = self.entries[0]
        if text.startswith("---") or text.startswith("..."):
            raise YamlError(n, "unsupported YAML: document markers")
        value = self.node(indent)
        if self.pos < len(self.entries):
            raise YamlError(self.entries[self.pos][0], "unsupported YAML: unexpected indentation")
        return value

    def node(self, indent: int) -> Any:
        return self.seq(indent) if _is_seq(self.entries[self.pos][2]) else self.map(indent)

    def peek_deeper(self, indent: int) -> bool:
        return self.pos < len(self.entries) and self.entries[self.pos][1] > indent

    def map(self, indent: int) -> dict:
        out: dict = {}
        while self.pos < len(self.entries):
            n, ind, text = self.entries[self.pos]
            if ind != indent or _is_seq(text):
                break
            pair = _split_key(text)
            if pair is None:
                raise YamlError(n, "unsupported YAML: expected 'key: value'")
            key, rest = pair
            if key in out:
                raise YamlError(n, f"unsupported YAML: duplicate key '{key}'")
            self.pos += 1
            if rest == "":
                if self.peek_deeper(indent):
                    out[key] = self.node(self.entries[self.pos][1])
                elif (self.pos < len(self.entries) and self.entries[self.pos][1] == indent
                      and _is_seq(self.entries[self.pos][2])):
                    out[key] = self.seq(indent)
                else:
                    out[key] = None
            else:
                out[key] = _inline(rest, n)
        self.reject_leftover(indent)
        return out

    def seq(self, indent: int) -> list:
        out: list = []
        while self.pos < len(self.entries):
            n, ind, text = self.entries[self.pos]
            if ind != indent or not _is_seq(text):
                break
            item = text[1:].strip()
            self.pos += 1
            if item == "":
                out.append(self.node(self.entries[self.pos][1]) if self.peek_deeper(indent) else None)
                continue
            pair = None if item[:1] in ("{", "[", "\"", "'") else _split_key(item)
            if pair is not None:
                key, rest = pair
                if rest == "" or self.peek_deeper(indent):
                    raise YamlError(n, "unsupported YAML: multi-line mapping inside a list item")
                out.append({key: _inline(rest, n)})
            else:
                out.append(_inline(item, n))
        self.reject_leftover(indent)
        return out

    def reject_leftover(self, indent: int) -> None:
        if self.pos < len(self.entries):
            n, ind, _ = self.entries[self.pos]
            if ind > indent:
                raise YamlError(n, "unsupported YAML: unexpected indentation")
            if ind == indent:
                raise YamlError(n, "unsupported YAML: list item and mapping key at the same level")


def parse_yaml(text: str) -> Any:
    try:
        return _Yaml(text).parse()
    except RecursionError:
        raise YamlError(1, "unsupported YAML: nested too deeply") from None


def sanitize(text: str, limit: int = 80) -> str:
    shown = "".join(char if " " <= char <= "~" else char.encode("unicode_escape").decode("ascii") for char in text)
    return shown if len(shown) <= limit else shown[:limit - 3] + "..."


def label_problem(label: str) -> str | None:
    if not label:
        return "is empty"
    if not label.isascii():
        return "has a non-ASCII character (a look-alike letter could pass for another label)"
    if len(label) > MAX_LABEL:
        return f"is longer than {MAX_LABEL} characters"
    return text_problem(label)


def job_key_problem(key: str) -> str | None:
    kind, colon, label = key.partition(":")
    if not colon or kind not in KINDS:
        return "must look like launchd:LABEL, runner:LABEL or task:NAME"
    why = label_problem(label)
    if why:
        return f"label {why}"
    if (kind == "runner") != label.startswith(RUNNER_PREFIX) and kind != "task":
        return f"a runner label starts with {RUNNER_PREFIX} and a launchd label does not"
    return None


def job_ignored(key: str, ignore: tuple) -> bool:
    return any(key.startswith(entry[:-1]) if entry.endswith("*") else key == entry for entry in ignore)


@dataclass
class Systems:
    components: dict
    claims: dict
    ignore: tuple

    def quiet_after(self, key: str) -> int | None:
        return self.components[self.claims[key]].get("quiet_after_days")


def _line_of(text: str, name: str) -> int:
    for number, line in enumerate(text.splitlines(), 1):
        if line.strip().startswith(name + ":") or line.strip().startswith(f'"{name}":'):
            return number
    return 1


def read_systems(data: bytes, project_ids: set | None = None) -> tuple["Systems | None", list[Problem]]:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        return None, [Problem(SYSTEMS, 1, f"is not valid UTF-8 ({error.reason} at byte {error.start})")]
    try:
        tree = parse_yaml(text)
    except YamlError as error:
        raise Unusable(f"{SYSTEMS}:{error.line}: {sanitize(error.message, 300)}") from error
    problems: list[Problem] = []

    def report(name: str, message: str) -> None:
        problems.append(Problem(SYSTEMS, _line_of(text, name) if name else 1, sanitize(message, 300)))

    def plain_text(name: str, field_name: str, value: Any) -> None:
        if not isinstance(value, str) or not value:
            report(name, f"{field_name} must be non-empty text")
            return
        why = text_problem(value)
        if why:
            report(name, f"{field_name} {why}")

    if not isinstance(tree, dict):
        return None, [Problem(SYSTEMS, 1, "must be a mapping with version, components and ignore")]
    for key in tree:
        if key not in SYSTEMS_KEYS:
            report(key, f"unknown top-level key {key} (expected {', '.join(SYSTEMS_KEYS)})")
    if type(tree.get("version")) is not int or tree.get("version") != 1:
        report("version", "version must be 1")
    components = tree.get("components")
    if not isinstance(components, dict):
        report("components", "components must be a mapping (write components: {} for none)")
        components = {}
    claims: dict = {}
    for cid, body in components.items():
        if name_problem(str(cid)):
            report(str(cid), f"component id {cid} must be lowercase letters, digits and hyphens, starting with a letter or digit, at most {MAX_NAME} characters")
        if not isinstance(body, dict):
            report(str(cid), f"component {cid} must be a mapping with {', '.join(COMPONENT_KEYS)}")
            continue
        for key in body:
            if key not in COMPONENT_KEYS:
                report(str(cid), f"component {cid} has unknown key {key} (expected {', '.join(COMPONENT_KEYS)})")
        for field_name in ("project", "what", "runs_on"):
            plain_text(str(cid), f"component {cid} {field_name}", body.get(field_name))
        if body.get("state") not in COMPONENT_STATES:
            report(str(cid), f"component {cid} state must be one of {', '.join(COMPONENT_STATES)}")
        if "quiet_after_days" in body:
            days = body["quiet_after_days"]
            if type(days) is not int or not 1 <= days <= MAX_QUIET_DAYS:
                report(str(cid), f"component {cid} quiet_after_days must be a whole number from 1 to {MAX_QUIET_DAYS}")
        project = body.get("project")
        if project_ids is not None and isinstance(project, str) and project and project not in project_ids:
            report(str(cid), f"component {cid} project {sanitize(project)} is not in the projects file")
        jobs = body.get("jobs", [])
        if not isinstance(jobs, list):
            report(str(cid), f"component {cid} jobs must be a list of job keys")
            continue
        for job in jobs:
            why = job_key_problem(job) if isinstance(job, str) else "must be text like launchd:LABEL"
            if why:
                report(str(cid), f"component {cid} job {sanitize(str(job))} {why}")
            elif job in claims:
                report(str(cid), f"job {job} is claimed by {claims[job]} and by {cid}")
            else:
                claims[job] = str(cid)
    ignore = tree.get("ignore", [])
    entries: list[str] = []
    if not isinstance(ignore, list):
        report("ignore", "ignore must be a list of job keys, each optionally ending in *")
        ignore = []
    for entry in ignore:
        shown = sanitize(str(entry))
        if not isinstance(entry, str):
            report("ignore", f"ignore entry {shown} must be text like launchd:LABEL or launchd:PREFIX*")
            continue
        body = entry[:-1] if entry.endswith("*") else entry
        kind, colon, label = body.partition(":")
        if not colon or kind not in KINDS or (label and text_problem(label)) or len(label) > MAX_LABEL or (entry == body and not label):
            report("ignore", f"ignore entry {shown} must look like launchd:LABEL or launchd:PREFIX*")
            continue
        if kind == "launchd" and label.startswith(RUNNER_PREFIX):
            report("ignore", f"ignore entry {shown}: a label starting with {RUNNER_PREFIX} must be runner:LABEL, not launchd:")
            continue
        if kind == "runner" and label and not label.startswith(RUNNER_PREFIX):
            report("ignore", f"ignore entry {shown}: a runner label starts with {RUNNER_PREFIX}")
            continue
        entries.append(entry)
    if problems:
        return None, problems
    return Systems({str(cid): body for cid, body in components.items()}, claims, tuple(entries)), []


def fold_observations(rows: list[Row]) -> tuple[dict, list[Problem]]:
    problems: list[Problem] = []
    latest: dict = {}
    limit = (utc_today() + timedelta(days=1)).isoformat()
    for row in rows:
        cells = row.cells

        def report(message: str) -> None:
            problems.append(Problem(OBSERVATIONS, row.line, message))

        sensor, fact, subject, when = cells["sensor"], cells["fact"], cells["subject"], cells["date"]
        if sensor not in SENSORS:
            report(f"sensor must be one of {', '.join(SENSORS)}")
            continue
        allowed = SENSORS[sensor].facts_for(subject)
        if fact not in allowed:
            report(f"{sensor} fact must be one of {', '.join(allowed)}")
        why = SENSORS[sensor].subject_problem(subject)
        if why:
            report(f"subject {why}")
        dated = valid_date(when)
        if not dated:
            report("date must be a real date like 2026-11-27")
        elif when > limit:
            report(f"date {when} is in the future")
        known = latest.get((sensor, subject))
        if known is not None and dated and valid_date(known["date"]) and when < known["date"]:
            report(f"date {when} is earlier than this subject's previous row ({known['date']})")
        latest[(sensor, subject)] = cells
    return latest, problems


@dataclass
class BookFiles:
    risks: bytes
    rubric: bytes
    observations: bytes | None = None
    systems: bytes | None = None
    proposals: dict = field(default_factory=dict)
    strays: tuple = ()
    cfo: bytes | None = None
    quality: bytes | None = None
    decisions: dict = field(default_factory=dict)


@dataclass
class Inspection:
    risks: dict
    rubric: dict
    count: int
    problems: list[Problem]
    observations: dict
    systems: "Systems | None"
    proposals: dict = field(default_factory=dict)
    cfo: dict = field(default_factory=dict)
    quality: dict = field(default_factory=dict)


def open_regular(path: Path | str, flags: int = 0, dir_fd: int | None = None) -> int:
    return os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | flags, dir_fd=dir_fd)


def read_file(root: Path, name: str, required: bool) -> bytes | None:
    path = root / name
    if path.is_symlink():
        raise Unusable(f"{path} is a symlink, not followed")
    try:
        descriptor = open_regular(path)
    except FileNotFoundError as error:
        if required:
            raise Unusable(f"cannot read {path}: {error.strerror or error}") from error
        return None
    except OSError as error:
        if error.errno == errno.ELOOP:
            raise Unusable(f"{path} is a symlink, not followed") from error
        raise Unusable(f"cannot read {path}: {error.strerror or error}") from error
    info = os.fstat(descriptor)
    if not stat.S_ISREG(info.st_mode):
        os.close(descriptor)
        raise Unusable(f"{path} is not a regular file")
    with os.fdopen(descriptor, "rb") as handle:
        if info.st_size > MAX_FILE_BYTES:
            raise Unusable(f"{path} is {info.st_size} bytes, over the {MAX_FILE_BYTES} byte limit")
        try:
            return handle.read()
        except OSError as error:
            raise Unusable(f"cannot read {path}: {error.strerror or error}") from error


def read_books(books_dir: str) -> BookFiles:
    root = Path(books_dir)
    if root.is_symlink():
        raise Unusable(f"{books_dir} is a symlink, not followed")
    if not root.is_dir():
        raise Unusable(f"not a directory: {books_dir}")
    if (root / QUESTIONS).is_symlink():
        raise Unusable(f"{root / QUESTIONS} is a symlink, not followed")
    return BookFiles(read_file(root, RISKS, True), read_file(root, RUBRIC, True),
                     read_file(root, OBSERVATIONS, False), read_file(root, SYSTEMS, False))


def read_books_with_proposals(books_dir: str) -> BookFiles:
    register, root = read_books(books_dir), Path(books_dir)
    proposals, strays = read_proposals(root)
    refuse_symlink(root / INPUTS)
    return replace(register, proposals=proposals, strays=strays,
                   cfo=read_file(root / INPUTS, CFO_INPUT, False),
                   quality=read_file(root / INPUTS, QUALITY_INPUT, False),
                   decisions=read_decisions(root / DECISIONS))


def refuse_symlink(path: Path) -> None:
    if path.is_symlink():
        raise Unusable(f"{path} is a symlink, not followed")


def read_proposals(root: Path) -> tuple[dict, tuple]:
    folder = root / PROPOSALS
    refuse_symlink(folder)
    try:
        names = sorted(os.listdir(folder))
    except FileNotFoundError:
        return {}, ()
    except OSError as error:
        raise Unusable(f"cannot read {folder}: {error.strerror or error}") from error
    wanted = [name for name in names if _PROPOSAL_FILE.fullmatch(name)]
    if len(wanted) > MAX_PROPOSALS:
        raise Unusable(f"{folder} holds {len(wanted)} proposal files, over the limit of {MAX_PROPOSALS}")
    strays = tuple(name for name in names if name != PROPOSALS_README and name not in wanted and not name.startswith("."))
    return {name: read_file(folder, name, True) for name in wanted}, strays


def read_decisions(folder: Path) -> dict:
    if folder.is_symlink():
        return {}
    try:
        with os.scandir(folder) as entries:
            return {entry.name: None for entry in entries
                    if _DECISION_FILE.fullmatch(entry.name) and entry.is_file(follow_symlinks=False)}
    except (FileNotFoundError, NotADirectoryError):
        return {}
    except OSError as error:
        raise Unusable(f"cannot read {folder}: {error.strerror or error}") from error


def write_atomic(root: Path, name: str, data: bytes, expected: bytes | None) -> None:
    path = root / name
    if read_file(root, name, False) != expected:
        raise Unusable(f"{path} changed since it was read; nothing more was written")
    if len(data) > MAX_FILE_BYTES:
        raise Unusable(f"arch.py would write {path} at {len(data)} bytes, over the {MAX_FILE_BYTES} byte limit")
    try:
        mode = stat.S_IMODE(os.lstat(path).st_mode)
    except FileNotFoundError:
        mode = 0o644
    handle, temporary = tempfile.mkstemp(dir=root, prefix=f".{name}.", suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)
        raise


def _git(books_dir: str, *args: str) -> subprocess.CompletedProcess:
    env = {key: value for key, value in os.environ.items()
           if key not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")}
    return subprocess.run(["git", "-C", books_dir, *args], capture_output=True, env=env)


def _lines(data: bytes) -> list[bytes]:
    parts = data.split(b"\n")
    if parts and parts[-1] == b"":
        parts.pop()
    return parts


def read_base(books_dir: str, ref: str) -> tuple[list[Problem], dict]:
    def cannot(why: str) -> list[Problem]:
        return [Problem(RISKS, 1, f"cannot check against {ref}: {why}")]

    if ref.startswith("-"):
        return cannot("a ref cannot start with a dash"), {}
    shown: dict = {}
    try:
        if _git(books_dir, "rev-parse", "--verify", "--quiet", ref + "^{commit}").returncode != 0:
            return cannot("not a commit here (is this a git repo, and is the ref fetched?)"), {}
        top = _git(books_dir, "rev-parse", "--show-toplevel")
        top_dir = os.fsdecode(top.stdout).rstrip("\n")
        if top.returncode != 0 or os.path.realpath(top_dir) != os.path.realpath(books_dir):
            return cannot("the books folder must be the top level of its git work tree"), {}
        for name in (RISKS, RUBRIC, OBSERVATIONS):
            listed = _git(books_dir, "ls-tree", "--name-only", ref, "--", name)
            if listed.returncode != 0:
                return cannot("git ls-tree failed"), {}
            if not listed.stdout.strip():
                continue
            content = _git(books_dir, "show", f"{ref}:./{name}")
            if content.returncode != 0:
                return cannot("git show failed"), {}
            shown[name] = content.stdout
        for folder, pattern in ((PROPOSALS, _PROPOSAL_FILE), (DECISIONS, _DECISION_FILE)):
            tree = _git(books_dir, "ls-tree", "-z", ref, "--", folder + "/")
            if tree.returncode != 0:
                return cannot("git ls-tree failed"), {}
            shown[folder] = base_blobs(tree.stdout, pattern)
    except OSError as error:
        return cannot(f"git could not run ({error.strerror or error})"), {}
    return [], shown


def base_blobs(tree: bytes, pattern: "re.Pattern[str]") -> dict:
    blobs = {}
    for entry in tree.split(b"\0"):
        details, _, path = entry.partition(b"\t")
        name = os.fsdecode(path).rpartition("/")[2]
        if pattern.fullmatch(name):
            blobs[name] = details.split()[2].decode("ascii")
    return blobs


def blob_id(data: bytes, expected: str) -> str:
    algorithm = hashlib.sha256 if len(expected) == 64 else hashlib.sha1
    return algorithm(b"blob %d\0" % len(data) + data).hexdigest()


Shape = Callable[[Any, str], Iterator[str]]


def exact(**fields: Shape) -> Shape:
    def check(value: Any, where: str) -> Iterator[str]:
        if not isinstance(value, dict):
            yield f"{where} must be an object"
            return
        for key in sorted(value.keys() - fields.keys()):
            yield f"{where} has an unknown key {sanitize(key)}"
        for key, shape in fields.items():
            if key not in value:
                yield f"{where} lacks the key {key}"
            else:
                yield from shape(value[key], f"{where}.{key}")
    return check


def each(item: Shape, at_least: int = 0) -> Shape:
    def check(value: Any, where: str) -> Iterator[str]:
        if not isinstance(value, list) or len(value) < at_least:
            yield f"{where} must be a list" + (f" of at least {at_least}" if at_least else "")
            return
        for index, entry in enumerate(value):
            yield from item(entry, f"{where}[{index}]")
    return check


def satisfies(test: Callable[[Any], bool], wanted: str) -> Shape:
    def check(value: Any, where: str) -> Iterator[str]:
        if not test(value):
            yield f"{where} must be {wanted}"
    return check


def matching(pattern: "re.Pattern[str]", wanted: str) -> Shape:
    return satisfies(lambda value: isinstance(value, str) and bool(pattern.fullmatch(value)), wanted)


def one_of(choices: tuple) -> Shape:
    return satisfies(lambda value: isinstance(value, str) and value in choices, "one of " + ", ".join(choices))


def optional(shape: Shape) -> Shape:
    def check(value: Any, where: str) -> Iterator[str]:
        if value is not None:
            yield from shape(value, where)
    return check


def written(value: Any, where: str) -> Iterator[str]:
    if not isinstance(value, str) or not value:
        yield f"{where} must be non-empty text"
        return
    why = text_problem(value)
    if why:
        yield f"{where} {why}"
    if "<!--" in value or "```" in value:
        yield f"{where} may not contain an HTML comment opener or a backtick fence"


def pointer(value: Any, where: str) -> Iterator[str]:
    issues = list(written(value, where))
    yield from issues or matching(_POINTER, "a JSON pointer like /repos/alpha/ci_wall_ms, without backticks")(value, where)


def entry_title(value: Any, where: str) -> Iterator[str]:
    yield from written(value, where)
    if isinstance(value, str) and _READS_AS_DONE.search(f". {value}"):
        yield f'{where} ends in "- Done", which the roadmap reader takes as finished work'
    if isinstance(value, str) and _READS_AS_ID.match(value):
        yield f"{where} starts like 'step 2.', which the roadmap reader takes as part of the entry's id"


MONEY_SHAPE = optional(matching(_MONEY, "null or a money string like 12.50"))
LABEL_SHAPE = one_of(LABELS)
OPTION_SHAPE = exact(
    kind=one_of(OPTION_KINDS),
    what=written,
    cost=exact(cash_once_usd=MONEY_SHAPE, cash_monthly_usd=MONEY_SHAPE, api_equivalent_usd=MONEY_SHAPE,
               label=LABEL_SHAPE, basis=written),
    quality=each(exact(key=pointer, effect=written, label=LABEL_SHAPE)),
    undo=exact(possible=satisfies(lambda value: isinstance(value, bool), "true or false"), how=written),
    blast_radius=exact(text=written, label=LABEL_SHAPE),
    sources=each(written, at_least=1),
    entry=exact(**{key: entry_title if key == "title" else written for key in ENTRY_KEYS}),
)
PROPOSAL_SHAPE = exact(
    version=satisfies(lambda value: type(value) is int and value == 1, "1"),
    risk=matching(_ID, "a risk id like A7"),
    question=matching(_QUESTION, "a question id like Q3"),
    date=satisfies(lambda value: isinstance(value, str) and valid_date(value), "a real date like 2026-11-27"),
    options=each(OPTION_SHAPE),
    recommendation=exact(option=one_of(OPTION_KINDS), reason=written, label=LABEL_SHAPE,
                         decision=optional(matching(_QUESTION, "null or a question id like Q3"))),
)


def strict_json(data: bytes) -> Any:
    def unique(pairs: list) -> dict:
        found = dict(pairs)
        if len(found) != len(pairs):
            raise ValueError("an object has a duplicate key")
        return found

    def finite(text: str) -> float:
        number = float(text)
        if abs(number) == float("inf"):
            raise ValueError("a number is too large")
        return number

    def constant(text: str) -> None:
        raise ValueError(f"{text} is not JSON")

    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=unique, parse_float=finite, parse_constant=constant)
    except RecursionError as error:
        raise ValueError("it is nested too deeply") from error


def read_object(name: str, data: bytes | None, problems: list[Problem]) -> dict:
    if data is None:
        return {}
    try:
        value = strict_json(data)
    except ValueError as error:
        problems.append(Problem(name, 1, f"is not a JSON object ({sanitize(str(error))})"))
        return {}
    if not isinstance(value, dict):
        problems.append(Problem(name, 1, "is not a JSON object"))
        return {}
    return value


def resolve(document: dict, key: str) -> tuple[bool, Any]:
    node: Any = document
    for token in key[1:].split("/"):
        token = token.replace("~1", "/").replace("~0", "~")
        if not isinstance(node, dict) or token not in node:
            return False, None
        node = node[token]
    return (False, None) if isinstance(node, (dict, list)) else (True, node)


def quality_items(proposal: dict) -> Iterator[dict]:
    for option in proposal["options"]:
        yield from option["quality"]


def proposal_issues(name: str, proposal: Any, files: BookFiles, risks: dict, proposed: set) -> list[str]:
    issues = list(PROPOSAL_SHAPE(proposal, "proposal"))
    if issues:
        return issues
    if [option["kind"] for option in proposal["options"]] != list(OPTION_KINDS):
        return ["proposal.options must be exactly three, in this order of kind: " + ", ".join(OPTION_KINDS)]
    risk_id, question = proposal["risk"], proposal["question"]
    if name != f"{question}.json":
        issues.append(f"the file name must be {question}.json, after the question inside")
    if risk_id not in risks:
        issues.append(f"risk {risk_id} is not in the register")
    elif (risk_id, question) not in proposed:
        issues.append(f"risk {risk_id} has no propose row with question {question}")
    recommendation = proposal["recommendation"]
    chosen = proposal["options"][OPTION_KINDS.index(recommendation["option"])]
    if not chosen["undo"]["possible"] and f"{recommendation['decision']}.md" not in files.decisions:
        issues.append(f"the recommended option cannot be undone, so recommendation.decision must name an existing {DECISIONS}/Q<n>.md")
    if recommendation["decision"] == question:
        issues.append(f"recommendation.decision must be an earlier decision, not {question}, which this proposal asks")
    return issues


def inspect_proposals(files: BookFiles, rows: list[Row], risks: dict, view: BaseView) -> tuple[dict, dict, dict, list[Problem]]:
    problems = [Problem(f"{PROPOSALS}/{sanitize(name)}", 1, f"only Q<n>.json and {PROPOSALS_README} belong in {PROPOSALS}/")
                for name in files.strays]
    cfo = read_object(f"{INPUTS}/{CFO_INPUT}", files.cfo, problems)
    quality = read_object(f"{INPUTS}/{QUALITY_INPUT}", files.quality, problems)
    proposed = {(row.cells["risk_id"], row.cells["question"]) for row in rows if row.cells["event"] == "propose"}
    proposals: dict = {}
    for name, data in files.proposals.items():
        where = f"{PROPOSALS}/{name}"
        try:
            proposal = strict_json(data)
        except ValueError as error:
            problems.append(Problem(where, 1, f"is not usable JSON ({sanitize(str(error))})"))
            continue
        issues = proposal_issues(name, proposal, files, risks, proposed)
        problems += [Problem(where, 1, issue) for issue in issues]
        if not issues:
            proposals[name] = proposal
    if view.proposals is not None:
        problems += base_proposal_problems(files, rows, proposals, quality, view)
    return proposals, cfo, quality, problems


def base_proposal_problems(files: BookFiles, rows: list[Row], proposals: dict, quality: dict, view: BaseView) -> Iterator[Problem]:
    asked: set = set()
    for row in rows:
        risk_id, question = row.cells["risk_id"], row.cells["question"]
        if row.cells["event"] != "propose" or not _QUESTION.fullmatch(question):
            continue
        reused = question in asked
        asked.add(question)
        if row.line <= view.old_lines:
            continue
        if reused:
            yield Problem(RISKS, row.line, f"{question} already asked about a proposal; propose again with a new question and a new file")
        name = f"{question}.json"
        if name not in files.proposals or proposals.get(name, {}).get("risk", risk_id) != risk_id:
            yield Problem(RISKS, row.line, f"propose needs {PROPOSALS}/{name} for {sanitize(risk_id)}")
    yield from accept_record_problems(files, rows, view)
    for name, proposal in proposals.items():
        if name in view.proposals:
            continue
        for key in sorted({item["key"] for item in quality_items(proposal)}):
            if not resolve(quality, key)[0]:
                yield Problem(f"{PROPOSALS}/{name}", 1, f"quality key {sanitize(key)} is not found in {INPUTS}/{QUALITY_INPUT}")
    for name, blob in sorted(view.proposals.items()):
        if name not in files.proposals:
            yield Problem(f"{PROPOSALS}/{name}", 1, "was deleted; a proposal stays as it is at the base")
        elif blob_id(files.proposals[name], blob) != blob:
            yield Problem(f"{PROPOSALS}/{name}", 1, "was edited; a proposal stays byte for byte as it is at the base")


def accept_record_problems(files: BookFiles, rows: list[Row], view: BaseView) -> Iterator[Problem]:
    for row in rows:
        risk_id, question = row.cells["risk_id"], row.cells["question"]
        if row.cells["event"] != "accept" or f"{question}.json" not in files.proposals:
            continue
        name = f"{question}.md"
        data = files.decisions.get(name)
        if data is None and name in files.decisions and view.decisions_folder is not None:
            data = read_small(view.decisions_folder / name, MAX_FILE_BYTES)
        if row.line <= view.old_lines:
            blob = view.decisions.get(name)
            if blob is not None and (data is None or blob_id(data, blob) != blob):
                yield Problem(f"{DECISIONS}/{name}", 1, "was edited or deleted; the record of an accepted option stays as it is at the base")
            continue
        found = parse_decision(data or b"")
        if found is None or found[0] != risk_id:
            yield Problem(RISKS, row.line, f"accept needs {DECISIONS}/{name} naming {sanitize(risk_id)} and the chosen option")


def append_only_problems(ref: str, name: str, base_data: bytes | None, current: bytes) -> Iterator[Problem]:
    old, new = _lines(base_data or b""), _lines(current)
    for index, line in enumerate(old):
        if index >= len(new) or new[index] != line:
            fix = "" if index == 0 else " and record the change as a new row"
            yield Problem(name, index + 1, f"a past row was edited or deleted (line {index + 1} differs from {ref}); restore it as it is at {ref}{fix}")
            return


def inspect_books(files: BookFiles, view: BaseView | None = None, project_ids: set | None = None) -> Inspection:
    rubric, problems = read_rubric(files.rubric)
    rows, table_problems = read_table(RISKS, files.risks, RISK_COLUMNS)
    risks, row_problems = fold(rows, rubric, view)
    all_problems = problems + sorted(table_problems + row_problems, key=lambda p: p.line)
    latest: dict = {}
    if files.observations is not None:
        obs_rows, obs_table = read_table(OBSERVATIONS, files.observations, OBS_COLUMNS)
        latest, obs_problems = fold_observations(obs_rows)
        all_problems += sorted(obs_table + obs_problems, key=lambda p: p.line)
    systems = None
    if files.systems is not None:
        systems, system_problems = read_systems(files.systems, project_ids)
        all_problems += system_problems
    proposals, cfo, quality, proposal_problems = inspect_proposals(files, rows, risks, view or BaseView())
    all_problems += proposal_problems
    return Inspection(risks, rubric, len(rows), all_problems, latest, systems, proposals, cfo, quality)


def judge(books_dir: str, files: BookFiles, base: str | None = None, project_ids: set | None = None) -> tuple[Inspection, BaseView]:
    view = BaseView(decisions_folder=Path(books_dir) / DECISIONS)
    base_problems: list[Problem] = []
    if base is not None:
        base_problems, shown = read_base(books_dir, base)
        if RISKS in shown:
            view.old_lines = len(_lines(shown[RISKS]))
        if RUBRIC in shown:
            view.rubric = read_rubric(shown[RUBRIC])[0]
        if not base_problems:
            view.proposals, view.decisions = shown[PROPOSALS], shown[DECISIONS]
            base_problems = list(append_only_problems(base, RISKS, shown.get(RISKS), files.risks))
            if files.observations is not None or OBSERVATIONS in shown:
                base_problems += append_only_problems(base, OBSERVATIONS, shown.get(OBSERVATIONS), files.observations or b"")
    inspection = inspect_books(files, view, project_ids)
    inspection.problems += base_problems
    return inspection, view


def load(books_dir: str, base: str | None = None, project_ids: set | None = None) -> Inspection:
    return judge(books_dir, read_books_with_proposals(books_dir), base, project_ids)[0]


def risk_record(risk: Risk) -> dict:
    scores = risk.scores
    consequence, likelihood, detection = scores if scores else (None, None, None)
    total = score(*scores) if scores else None
    return {
        "risk_id": risk.risk_id,
        "state": risk.state,
        "live": risk.state in LIVE_STATES,
        "component": risk.component,
        "failure_mode": risk.failure_mode,
        "consequence": consequence,
        "likelihood": likelihood,
        "detection": detection,
        "score": total,
        "tier": tier(consequence, likelihood, total) if scores else None,
        "first_date": risk.first_date,
        "last_date": risk.last_date,
        "question": risk.question,
        "events": risk.events,
    }


def rank_key(record: dict) -> tuple:
    group = 0 if record["live"] else 1 if record["state"] == "observed" else 2
    rank = TIERS.index(record["tier"]) if record["tier"] else len(TIERS)
    return group, rank, -(record["score"] or 0), int(record["risk_id"][1:])


def summarize(risks: dict) -> dict:
    records = sorted((risk_record(risk) for risk in risks.values()), key=rank_key)
    by_state = {state: 0 for state in STATES if state != UNSEEN}
    by_tier = {name: 0 for name in TIERS}
    live = 0
    for record in records:
        by_state[record["state"]] += 1
        if record["live"]:
            live += 1
            by_tier[record["tier"]] += 1
    return {"version": 1, "risks": records, "counts": {"by_state": by_state, "by_tier": by_tier, "live": live}}


def figure(value: Any) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    text = str(value)
    return Decimal(text) if _FIGURE.fullmatch(text) else None


def cfo_dates(cfo: dict) -> dict | None:
    month, as_of = cfo.get("month"), cfo.get("as_of")
    dated = isinstance(month, str) and _MONTH.fullmatch(month) and isinstance(as_of, str) and valid_date(as_of)
    return {"month": month, "as_of": as_of} if dated else None


def spend_is_partial(unknown: Any, month: str) -> bool:
    if not isinstance(unknown, list):
        return True
    dates = [charge.get("charge_date") if isinstance(charge, dict) else None for charge in unknown]
    return any(not isinstance(when, str) or not valid_date(when) or when.startswith(month) for when in dates)


def headroom(cfo: dict) -> dict | None:
    envelope, run_rate = cfo.get("envelope"), cfo.get("monthly_equivalent")
    dates = cfo_dates(cfo)
    if dates is None or not dates["as_of"].startswith(dates["month"]) or spend_is_partial(cfo.get("unknown", []), dates["month"]):
        return None
    if not isinstance(envelope, dict) or not isinstance(run_rate, dict) or envelope.get("status") != "confirmed":
        return None
    usd, spent, monthly = (figure(value) for value in (envelope.get("usd"), envelope.get("spent"), run_rate.get("total")))
    if usd is None or spent is None or monthly is None:
        return None
    figures = {"envelope_usd": usd, "spent_usd": spent, "run_rate_usd": monthly,
               "month_usd": usd - spent, "monthly_usd": usd - monthly}
    return {name: str(value.quantize(Decimal("0.01"), rounding=ROUND_FLOOR)) for name, value in figures.items()}


def staged_inputs(cfo: dict, quality: dict) -> dict:
    week = quality.get("week")
    weekly = isinstance(week, str) and _WEEK.fullmatch(week)
    return {"cfo": cfo_dates(cfo),
            "quality": {"week": week} if weekly else None}


def fits(cost: dict, room: dict | None) -> str:
    once, monthly = (None if cost[name] is None else Decimal(cost[name]) for name in CASH_FIGURES)
    if once == 0 and monthly == 0:
        return "yes"
    if once is None or monthly is None or room is None:
        return "unjudged"
    within = once + monthly <= Decimal(room["month_usd"]) and monthly <= Decimal(room["monthly_usd"])
    return "yes" if within else "no"


def proposal_record(proposal: dict, risk: dict, quality: dict, room: dict | None) -> dict:
    options = []
    for option in proposal["options"]:
        measured = []
        for item in option["quality"]:
            found, value = resolve(quality, item["key"])
            measured.append({**item, "value": value, "found": found})
        shown = {key: value for key, value in option.items() if key != "entry"}
        options.append({**shown, "quality": measured, "fits": fits(option["cost"], room)})
    ranked = {key: risk[key] for key in ("tier", "score", "component", "failure_mode")}
    return {**proposal, **ranked, "options": options}


def proposal_summary(inspection: Inspection, ranked: list) -> dict:
    room = headroom(inspection.cfo)
    records = []
    for risk in ranked:
        proposal = inspection.proposals.get(f"{risk['question']}.json")
        if risk["state"] == "proposed" and proposal is not None and proposal["risk"] == risk["risk_id"]:
            records.append(proposal_record(proposal, risk, inspection.quality, room))
    return {"inputs": staged_inputs(inspection.cfo, inspection.quality), "headroom": room, "proposals": records}


def quoted_value(item: dict) -> str:
    if not item["found"]:
        return "not in the staged summary"
    return "`" + json.dumps(item["value"]).replace("`", "\\u0060").replace("<", "\\u003c") + "`"


def dollars(amount: str | None) -> str:
    return "not stated" if amount is None else f"${amount}"


def option_lines(option: dict, staged: str) -> Iterator[str]:
    cost, undo, radius = option["cost"], option["undo"], option["blast_radius"]
    yield f"**{option['kind'].capitalize()}**"
    yield ""
    yield f"- What: {option['what']}"
    yield (f"- Cost ({cost['label']}): cash once {dollars(cost['cash_once_usd'])}, cash monthly {dollars(cost['cash_monthly_usd'])}, "
           f"API-equivalent {dollars(cost['api_equivalent_usd'])}. Basis: {cost['basis']}")
    for item in option["quality"]:
        yield f"- Quality effect on `{item['key']}`, now {quoted_value(item)} ({item['label']}): {item['effect']}"
    if not option["quality"]:
        yield "- Quality effect: none stated"
    yield f"- Can be undone: yes. {undo['how']}" if undo["possible"] else f"- One-way door: {undo['how']}"
    yield f"- Blast radius ({radius['label']}): {radius['text']}"
    for source in option["sources"]:
        yield f"- Source: {source}"
    yield f"{FITS_LINE} {FITS_WORDS[option['fits']]} ({staged})"


def staged_text(inputs: dict) -> str:
    cfo = inputs["cfo"]
    return f"CFO figures for {cfo['month']}, as of {cfo['as_of']}" if cfo else "no CFO figures staged"


def render_proposal(record: dict, inputs: dict) -> str:
    staged = staged_text(inputs)
    lines = [f"### {record['risk']} ({record['tier']}, score {record['score']}): `{record['component']}`, `{record['failure_mode']}`"]
    for option in record["options"]:
        lines += ["", *option_lines(option, staged)]
    recommendation = record["recommendation"]
    lines += ["", f"- Recommendation: {recommendation['option']}", f"- Reason: {recommendation['reason']}",
              f"- Label: {recommendation['label']}"]
    if recommendation["decision"]:
        lines.append(f"- Decision: {recommendation['decision']}")
    return "\n".join(lines)


def render_decision(cells: dict, chosen: str, proposal: dict, inspection: Inspection) -> bytes:
    risk_id, question = cells["risk_id"], cells["question"]
    record = proposal_record(proposal, risk_record(inspection.risks[risk_id]), inspection.quality, headroom(inspection.cfo))
    recommended = proposal["recommendation"]["option"]
    differs = "no" if chosen == recommended else f"yes, which was {recommended}"
    staged = staged_text(staged_inputs(inspection.cfo, inspection.quality))
    lines = [f"# {question}: decision on risk {risk_id}", "",
             f"{DECISION_RISK}{risk_id}", f"- Question: {question}", f"- Date: {cells['date']}",
             f"{DECISION_OPTION}{chosen}", f"- Owner's answer: {cells['evidence']}",
             f"- Differs from the recommendation: {differs}", "",
             *option_lines(record["options"][OPTION_KINDS.index(chosen)], staged)]
    return ("\n".join(lines) + "\n").encode("utf-8")


def parse_decision(data: bytes) -> tuple[str, str] | None:
    lines = [line.rstrip("\r") for line in data.decode("utf-8", "replace").split("\n")]
    values = []
    for prefix in (DECISION_RISK, DECISION_OPTION):
        found = [line[len(prefix):] for line in lines if line.startswith(prefix)]
        if len(found) != 1:
            return None
        values.append(found[0])
    risk_id, chosen = values
    return (risk_id, chosen) if chosen in OPTION_KINDS else None


def render_json(summary: dict) -> str:
    return json.dumps(summary, indent=2, sort_keys=True, ensure_ascii=True) + "\n"


def render_text(summary: dict) -> str:
    lines = []
    for record in summary["risks"]:
        lines.append("  ".join([
            record["risk_id"], record["tier"] or "--", str(record["score"] if record["score"] is not None else "--"),
            record["state"], record["component"], record["failure_mode"]]))
    counts = summary["counts"]
    lines.append("states: " + ", ".join(f"{k} {v}" for k, v in counts["by_state"].items()))
    lines.append(f"live {counts['live']}; live tiers: " + ", ".join(f"{k} {v}" for k, v in counts["by_tier"].items()))
    return "\n".join(lines) + "\n"


class Job(NamedTuple):
    key: str
    program: str
    schedule: str
    logs: tuple = ()


class Obs(NamedTuple):
    sensor: str
    subject: str
    fact: str
    detail: str


@dataclass
class Project:
    state: str
    paths: list


@dataclass
class Activity:
    fact: str
    last_ref_move: str
    read: int
    skipped: list


def read_projects(data: bytes, name: str) -> dict:
    def unusable(line: int, message: str) -> Unusable:
        return Unusable(f"{name}:{line}: {message}")

    try:
        tree = parse_yaml(data.decode("utf-8"))
    except UnicodeDecodeError as error:
        raise unusable(1, f"is not valid UTF-8 ({error.reason} at byte {error.start})") from error
    except YamlError as error:
        raise unusable(error.line, sanitize(error.message, 300)) from error
    listed = tree.get("projects") if isinstance(tree, dict) else None
    if not isinstance(listed, dict):
        raise unusable(1, "must be a mapping with a projects mapping")
    projects: dict = {}
    for pid, body in listed.items():
        shown = sanitize(str(pid))
        if not _PROJECT.fullmatch(str(pid)):
            raise unusable(1, f"project id {shown} must be letters, digits, dots, underscores and hyphens, at most 64 characters")
        if not isinstance(body, dict):
            raise unusable(1, f"project {shown} must be a mapping with a state")
        state = body.get("state")
        if state not in PROJECT_STATES:
            raise unusable(1, f"project {shown} state must be one of {', '.join(PROJECT_STATES)}")
        paths = body.get("paths", [])
        if paths is None:
            paths = []
        if not isinstance(paths, list) or not all(isinstance(path, str) and path for path in paths):
            raise unusable(1, f"project {shown} paths must be a list of non-empty text")
        for path in paths:
            if text_problem(path):
                raise unusable(1, f"project {shown} has a path with {text_problem(path)}")
        projects[str(pid)] = Project(state, paths)
    return projects


def scan_launch_agents(root: Path) -> tuple[dict, list]:
    jobs: dict = {}
    skips: list = []
    try:
        names = sorted(os.listdir(root))
    except OSError as error:
        raise Unusable(f"cannot read {root}: {error.strerror or error}") from error
    for name in names:
        if not name.endswith(".plist"):
            continue
        shown = sanitize(name)
        path = root / name
        if path.is_symlink():
            skips.append(f"launchd {shown}: is a symlink, not followed")
            continue
        try:
            if not path.is_file() or path.stat().st_size > MAX_PLIST_BYTES:
                skips.append(f"launchd {shown}: is not a regular file under {MAX_PLIST_BYTES} bytes")
                continue
            data = plistlib.loads(path.read_bytes())
        except Exception:
            skips.append(f"launchd {shown}: is not a readable property list")
            continue
        label = data.get("Label") if isinstance(data, dict) else None
        if not isinstance(label, str) or label_problem(label):
            skips.append(f"launchd {shown}: has no Label that passes the text rules")
            continue
        program = data.get("Program")
        if not isinstance(program, str):
            arguments = data.get("ProgramArguments")
            program = arguments[0] if isinstance(arguments, list) and arguments and isinstance(arguments[0], str) else ""
        name = PurePosixPath(program).name
        base = "none" if not name else name if _PROGRAM.fullmatch(name) else "unreadable"
        kind = "runner" if label.startswith(RUNNER_PREFIX) else "launchd"
        key = f"{kind}:{label}"
        if key in jobs:
            skips.append(f"launchd {shown}: repeats the label of an earlier file")
            continue
        schedule = ",".join(item for item in SCHEDULE_KEYS if item in data) or "none"
        logs = tuple(path for path in (data.get("StandardOutPath"), data.get("StandardErrorPath")) if isinstance(path, str) and path)
        jobs[key] = Job(key, base, schedule, logs)
    return jobs, skips


def scan_tasks(root: Path) -> tuple[dict, list]:
    jobs: dict = {}
    skips: list = []
    try:
        names = sorted(os.listdir(root))
    except OSError as error:
        raise Unusable(f"cannot read {root}: {error.strerror or error}") from error
    for name in names:
        path = root / name
        shown = sanitize(name)
        if path.is_symlink():
            skips.append(f"task {shown}: is a symlink, not followed")
            continue
        skill = path / "SKILL.md"
        if not path.is_dir() or not os.path.lexists(skill):
            continue
        if skill.is_symlink() or not skill.is_file():
            skips.append(f"task {shown}: SKILL.md is not a regular file")
            continue
        if label_problem(name):
            skips.append(f"task {shown}: folder name fails the text rules")
            continue
        key = f"task:{name}"
        jobs[key] = Job(key, "none", "unseen")
    return jobs, skips


def classify_jobs(found: dict, systems: Systems) -> list:
    out = []
    for key in sorted(found):
        if key in systems.claims:
            fact = "listed"
        elif job_ignored(key, systems.ignore):
            fact = "ignored"
        else:
            fact = "unlisted"
        job = found[key]
        out.append(Obs("schedule", key, fact, f"program={job.program}; schedule={job.schedule}"))
    for key in sorted(systems.claims):
        if key not in found:
            out.append(Obs("schedule", key, "missing", f"component={systems.claims[key]}"))
    return out


def origin_is(url: str, owner: str) -> bool:
    if not url.isprintable():
        return False
    for prefix in ("git@github.com:", "ssh://git@github.com/", "https://github.com/"):
        if url.startswith(prefix):
            head, slash, rest = url[len(prefix):].partition("/")
            return head == owner and bool(slash) and bool(rest)
    return False


def home_relative(path: Path, home: Path, position: int) -> str:
    try:
        relative = path.relative_to(home).as_posix()
    except ValueError:
        return f"path {position}"
    return "~" if relative == "." else "~/" + sanitize(relative)


def expand_path(raw: str, home: Path) -> Path | None:
    if raw == "~":
        return home
    if raw.startswith("~/"):
        return Path(os.path.normpath(home / raw[2:]))
    path = Path(raw)
    return Path(os.path.normpath(path)) if path.is_absolute() else None


def link_kind(path: Path) -> str | None:
    try:
        mode = os.lstat(path).st_mode
    except OSError:
        return None
    if stat.S_ISLNK(mode):
        return "link"
    return "dir" if stat.S_ISDIR(mode) else "file" if stat.S_ISREG(mode) else "other"


def read_small(path: Path | str, limit: int, dir_fd: int | None = None) -> bytes | None:
    try:
        descriptor = open_regular(path, dir_fd=dir_fd)
    except OSError:
        return None
    try:
        handle = os.fdopen(descriptor, "rb")
    except OSError:
        os.close(descriptor)
        return None
    with handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            return None
        try:
            return handle.read()
        except OSError:
            return None


def origin_from_config(data: bytes) -> str | None:
    url = None
    inside = False
    for raw in data.decode("utf-8", "replace").splitlines():
        line = raw.strip()
        if line.startswith("["):
            header = _SECTION.match(line)
            if header is None:
                inside = False
                continue
            inside = header[1].lower() == "remote" and header[2] == "origin"
            line = line[header.end():].strip()
        if not inside or not line:
            continue
        found = _KEYLINE.fullmatch(line)
        if found and found[1].lower() == "url":
            value = re.split(r"[#;]", found[2], maxsplit=1)[0].strip()
            url = None if not value or '"' in value or "\\" in value else value
    return url


def read_tail(path: Path) -> bytes | None:
    try:
        descriptor = open_regular(path)
    except OSError:
        return None
    with os.fdopen(descriptor, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            return None
        start = max(0, info.st_size - MAX_LOG_TAIL)
        try:
            if start:
                handle.seek(start - 1)
            data = handle.read(MAX_LOG_TAIL + (1 if start else 0))
        except OSError:
            return None
    if not start:
        return data
    if data[:1] == b"\n":
        return data[1:]
    return data.partition(b"\n")[2]


def stamp_limit(today: date) -> int:
    return int(datetime.combine(today + timedelta(days=2), time.min, tzinfo=timezone.utc).timestamp())


def counted_move(line: str, limit: int) -> int | None:
    head, _, message = line.partition("\t")
    found = _REFLOG_HEAD.fullmatch(head)
    if found is None or message.startswith(UNCOUNTED_MOVES):
        return None
    stamp = int(found[1])
    return stamp if stamp < limit else None


class RefLogs(NamedTuple):
    newest: int | None
    symlinks: int
    others: int
    truncated: bool


def read_ref_logs(heads: Path, limit: int) -> RefLogs:
    newest = None
    symlinks = others = seen = 0
    truncated = False
    pending = [(heads, 0)]
    while pending and not truncated:
        folder, depth = pending.pop()
        try:
            with os.scandir(folder) as listing:
                entries = sorted(listing, key=lambda entry: entry.name)
        except OSError:
            others += 1
            continue
        for entry in entries:
            if seen >= MAX_LOG_ENTRIES:
                truncated = True
                break
            seen += 1
            if entry.is_symlink():
                symlinks += 1
            elif entry.is_dir(follow_symlinks=False):
                if depth < MAX_LOG_DEPTH:
                    pending.append((Path(entry.path), depth + 1))
                else:
                    others += 1
            elif entry.is_file(follow_symlinks=False):
                data = read_tail(Path(entry.path))
                if data is None:
                    others += 1
                    continue
                for line in data.decode("utf-8", "replace").split("\n"):
                    stamp = counted_move(line, limit)
                    if stamp is not None and (newest is None or stamp > newest):
                        newest = stamp
            else:
                others += 1
    return RefLogs(newest, symlinks, others, truncated)


class Clone(NamedTuple):
    path: Path
    shown: str
    origin: str


def owned_clone(raw: str, position: int, home: Path, owner: str) -> Clone | str:
    path = expand_path(raw, home)
    if path is None:
        return f"path {position}: path is not absolute or ~/"
    shown = home_relative(path, home, position)
    if not path.is_dir():
        return f"{shown}: path is missing"
    kind = link_kind(path / ".git")
    if kind is None:
        return f"{shown}: the folder itself holds no .git"
    if kind != "dir":
        return f"{shown}: .git is a pointer, not followed"
    config = read_small(path / ".git" / "config", MAX_CONFIG_BYTES)
    origin = origin_from_config(config) if config is not None else None
    if origin is None or not origin_is(origin, owner):
        return f"{shown}: origin is not {owner}'s"
    return Clone(path, shown, origin)


def scan_project(project: Project, home: Path, owner: str, today: date, window_days: int) -> Activity:
    last = ""
    read = 0
    skips: list = []
    limit = stamp_limit(today)
    for position, raw in enumerate(project.paths, 1):
        clone = owned_clone(raw, position, home, owner)
        if isinstance(clone, str):
            skips.append(clone)
            continue
        shown, git_dir = clone.shown, clone.path / ".git"
        folders = [git_dir / "logs", git_dir / "logs" / "refs", git_dir / "logs" / "refs" / "heads"]
        kinds = [link_kind(folder) for folder in folders]
        if "link" in kinds:
            skips.append(f"{shown}: ref logs are a symlink, not followed")
            continue
        if kinds != ["dir", "dir", "dir"]:
            skips.append(f"{shown}: has no ref logs")
            continue
        logs = read_ref_logs(folders[-1], limit)
        read += 1
        if logs.symlinks:
            skips.append(f"{shown}: {logs.symlinks} symlink{'s' * (logs.symlinks != 1)} in the ref logs, not followed")
        if logs.others:
            skips.append(f"{shown}: {logs.others} ref log entries that are not plain files or folders, not read")
        if logs.truncated:
            skips.append(f"{shown}: more than {MAX_LOG_ENTRIES} ref logs, the rest were not read")
        if logs.newest is not None:
            moved = datetime.fromtimestamp(logs.newest, timezone.utc).date().isoformat()
            if moved > last:
                last = moved
    if not read:
        fact = "unread"
    elif project.state == "proposed":
        fact = "consistent"
    else:
        recent = bool(last) and (today - date.fromisoformat(last)).days <= window_days
        if project.state == "active":
            fact = "consistent" if recent else "active-quiet"
        else:
            fact = "dormant-busy" if recent else "consistent"
    return Activity(fact, last or "none", read, skips)


def classify_use(value: str) -> str | None:
    if value.startswith("./"):
        return None
    if value.startswith("docker://"):
        return "sha" if _USE_DIGEST.search(value) else "tag"
    repo, at, ref = value.rpartition("@")
    if at and _USE_SHA.fullmatch(ref):
        return "sha"
    if at and _USE_TAG.fullmatch(ref):
        return "first_party_tag" if repo.partition("/")[0].lower() in FIRST_PARTY_OWNERS else "tag"
    return "branch"


def use_text(value: str) -> str | None:
    value = value.strip()
    if value[:1] in ("'", '"'):
        end = value.find(value[0], 1)
        value = value[1:end] if end > 0 else value[1:]
    else:
        value = re.split(r"\s#", value, maxsplit=1)[0]
    return value.strip() or None


def split_key(text: str) -> tuple | None:
    if text[:1] in ("'", '"'):
        end = text.find(text[0], 1)
        after = text[end + 1:].lstrip() if end > 0 else ""
        if not after.startswith(":"):
            return None
        key, value = text[1:end], after[1:]
    else:
        key, colon, value = text.partition(":")
        if not colon:
            return None
        key = key.strip()
    if value[:1] not in ("", " ", "\t"):
        return None
    return key, value.strip()


def is_indicator(value: str) -> bool:
    words = value.split(None, 1)
    return bool(words) and _INDICATOR.fullmatch(words[0]) is not None and (len(words) == 1 or words[1].startswith("#"))


def flow_pairs(text: str) -> list | None:
    depth, start, quote, escaped = 0, 1, "", False
    pieces = []
    for position, char in enumerate(text):
        if quote:
            if escaped:
                escaped = False
            elif char == "\\" and quote == '"':
                escaped = True
            elif char == quote:
                quote = ""
        elif char in "'\"":
            quote = char
        elif char in "{[":
            depth += 1
        elif char in "}]":
            depth -= 1
            if depth == 0:
                pieces.append(text[start:position])
                return [pair for pair in (split_key(piece.strip()) for piece in pieces) if pair is not None]
        elif char == "," and depth == 1:
            pieces.append(text[start:position])
            start = position + 1
    return None


def workflow_uses(text: str) -> tuple:
    values: list = []
    unreadable = 0
    below = None
    for raw in text.splitlines():
        body = raw.lstrip(" ")
        if not body.strip():
            continue
        indent = len(raw) - len(body)
        if below is not None:
            if indent > below:
                continue
            below = None
        dash = indent
        position = 0
        while body[position:position + 1] == "-" and body[position + 1:position + 2] in ("", " ", "\t"):
            dash = indent + position
            position += 1
            while body[position:position + 1] in (" ", "\t"):
                position += 1
        column = indent + position
        body = body[position:]
        if not body:
            continue
        if body[0] == "{":
            pairs = flow_pairs(body) if len(body) <= MAX_PIN_FLOW_CHARS else None
            if pairs is None:
                unreadable += 1
                continue
        elif is_indicator(body):
            below = dash
            continue
        else:
            pair = split_key(body)
            pairs = [pair] if pair is not None else []
            if pair is not None and is_indicator(pair[1]):
                below = column
                unreadable += pair[0] == "uses"
                continue
        for key, value in pairs:
            used = use_text(value) if key == "uses" else None
            if used is not None:
                values.append(used)
    return values, unreadable


def list_declares(lines: list, position: int, value: str) -> bool:
    if value == "[":
        following = position + 1
        while following < len(lines) and not lines[following]:
            following += 1
        return following < len(lines) and not lines[following].startswith("]")
    return value.startswith("[") and value.strip("[] ") != ""


def pyproject_declares(text: str) -> bool:
    section = ""
    lines = [line.split("#", 1)[0].strip() for line in text.splitlines()]
    for position, line in enumerate(lines):
        if line.startswith("["):
            section = line.strip("[] ")
            continue
        key, equals, value = line.partition("=")
        key, value = key.strip().strip('"'), value.strip()
        if not equals:
            continue
        if (section, key) in (("project", "dependencies"), ("tool.uv", "dev-dependencies")):
            if list_declares(lines, position, value):
                return True
        elif section in ("project.optional-dependencies", "dependency-groups"):
            if list_declares(lines, position, value):
                return True
        elif key != "python" and (section == "tool.poetry.dependencies"
                                  or section.startswith("tool.poetry.group.") and section.endswith(".dependencies")):
            return True
    return False


def requirement_lines(text: str) -> list:
    lines = (re.split(r"\s#", raw.strip().rstrip("\\"), maxsplit=1)[0].strip() for raw in text.splitlines())
    return [line for line in lines if _REQUIREMENT_HEAD.match(line)]


def is_manifest_name(name: str) -> bool:
    return name in ("package.json", "pyproject.toml") or name.startswith("requirements") and name.endswith(".txt")


def judge_manifest(name: str, text: str, locks: set, listed_fully: bool = True) -> tuple | None:
    if name == "package.json":
        try:
            tree = json.loads(text)
        except (ValueError, RecursionError):
            return None
        if not isinstance(tree, dict):
            return None
        declares = any(isinstance(tree.get(key), dict) and tree[key] for key in NODE_DEPENDENCY_KEYS)
        return declares, declares and listed_fully and not locks.intersection(NODE_LOCKS)
    if name == "pyproject.toml":
        declares = pyproject_declares(text)
        return declares, declares and listed_fully and not locks.intersection(PYTHON_LOCKS)
    lines = requirement_lines(text)
    return bool(lines), any("==" not in line.partition(";")[0] for line in lines)


@dataclass
class CloneFindings:
    uses: dict = field(default_factory=lambda: {"sha": 0, "tag": 0, "branch": 0, "first_party_tag": 0})
    files: int = 0
    reads: int = 0
    listed: int = 0
    manifests: int = 0
    unlocked: int = 0
    actions_incomplete: bool = False
    deps_incomplete: bool = False
    notes: list = field(default_factory=list)

    def add(self, other: "CloneFindings") -> None:
        for kind, count in other.uses.items():
            self.uses[kind] += count
        self.files += other.files
        self.manifests += other.manifests
        self.unlocked += other.unlocked
        self.actions_incomplete |= other.actions_incomplete
        self.deps_incomplete |= other.deps_incomplete


def branch_of(data: bytes | None, prefix: str) -> str | None:
    found = _HEAD_REF.fullmatch(data.decode("utf-8", "replace").strip()) if data is not None else None
    if found is None or not found[1].startswith(prefix):
        return None
    name = found[1][len(prefix):]
    return name if name and len(name) <= MAX_BRANCH_NAME and name.isprintable() else None


FOLDER_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)


@contextlib.contextmanager
def opened_folder(name: Path | str, parent: int | None = None) -> Iterator[int]:
    descriptor = os.open(name, FOLDER_FLAGS | (getattr(os, "O_NOFOLLOW", 0) if parent is not None else 0), dir_fd=parent)
    try:
        yield descriptor
    finally:
        os.close(descriptor)


def open_chain(stack: contextlib.ExitStack, descriptor: int, parts: tuple) -> int:
    for part in parts:
        descriptor = stack.enter_context(opened_folder(part, descriptor))
    return descriptor


def on_default_branch(clone: Path) -> bool:
    with contextlib.ExitStack() as stack:
        try:
            git_dir = open_chain(stack, stack.enter_context(opened_folder(clone)), (".git",))
            origin = open_chain(stack, git_dir, ("refs", "remotes", "origin"))
        except OSError:
            return False
        default = branch_of(read_small("HEAD", MAX_CONFIG_BYTES, dir_fd=origin), "refs/remotes/origin/")
        current = branch_of(read_small("HEAD", MAX_CONFIG_BYTES, dir_fd=git_dir), "refs/heads/")
    return default is not None and default == current


def read_pin_text(folder: int, name: str, found: CloneFindings) -> str | None:
    found.reads += 1
    data = read_small(name, MAX_PIN_FILE_BYTES, dir_fd=folder)
    return None if data is None else data.decode("utf-8", "replace")


def sorted_entries(folder: int, limit: int) -> tuple:
    with os.scandir(folder) as listing:
        taken = list(itertools.islice(listing, limit + 1))
    return sorted(taken[:limit], key=lambda entry: entry.name), len(taken) > limit


def read_workflows(root: int, found: CloneFindings) -> None:
    with contextlib.ExitStack() as stack:
        try:
            folder = open_chain(stack, root, (".github", "workflows"))
            entries, cut = sorted_entries(folder, MAX_PIN_ENTRIES - found.listed)
        except FileNotFoundError:
            return
        except OSError:
            found.actions_incomplete = True
            found.notes.append("the workflows folder is not a plain readable folder, not read")
            return
        found.listed += len(entries)
        links = unreadable = capped = unread_uses = 0
        for entry in entries:
            if not entry.name.endswith((".yml", ".yaml")):
                continue
            if entry.is_symlink():
                links += 1
            elif not entry.is_file(follow_symlinks=False):
                unreadable += 1
            elif found.reads >= MAX_PIN_FILES:
                capped += 1
            else:
                text = read_pin_text(folder, entry.name, found)
                if text is None:
                    unreadable += 1
                    continue
                found.files += 1
                values, hidden = workflow_uses(text)
                unread_uses += hidden
                for value in values:
                    kind = classify_use(value)
                    if kind is not None:
                        found.uses[kind] += 1
    for count, why in ((links, "workflow symlinks, not followed"), (unreadable, "workflow files that could not be read"),
                       (capped, f"workflow files past the {MAX_PIN_FILES} file cap, not read"),
                       (unread_uses, "uses entries that could not be read"),
                       (int(cut), f"workflows listing stopped at {MAX_PIN_ENTRIES} entries")):
        if count:
            found.actions_incomplete = True
            found.notes.append(f"{count} {why}")


def read_manifests(root: int, found: CloneFindings) -> None:
    pending = deque([((), frozenset())])
    links = folder_links = nested = unreadable = capped = 0
    stopped = False
    while pending and not stopped:
        parts, above = pending.popleft()
        with contextlib.ExitStack() as stack:
            try:
                folder = open_chain(stack, root, parts)
                entries, cut = sorted_entries(folder, MAX_PIN_ENTRIES - found.listed)
            except OSError:
                unreadable += 1
                continue
            found.listed += len(entries)
            stopped = cut
            if parts and any(entry.name == ".git" for entry in entries):
                nested += 1
                continue
            siblings: set = set()
            candidates = []
            subfolders = []
            for entry in entries:
                walked = entry.name not in SKIPPED_FOLDERS and len(parts) < MAX_PIN_DEPTH
                if entry.is_symlink():
                    links += is_manifest_name(entry.name)
                    folder_links += walked and not is_manifest_name(entry.name) and entry.is_dir()
                elif entry.is_dir(follow_symlinks=False):
                    if walked:
                        subfolders.append(parts + (entry.name,))
                elif entry.is_file(follow_symlinks=False):
                    siblings.add(entry.name)
                    if is_manifest_name(entry.name):
                        candidates.append(entry)
            locks = above | siblings.intersection(LOCK_NAMES)
            pending.extend((subfolder, locks) for subfolder in subfolders)
            for entry in candidates:
                if found.reads >= MAX_PIN_FILES:
                    capped += 1
                    continue
                text = read_pin_text(folder, entry.name, found)
                judged = judge_manifest(entry.name, text, locks, not cut) if text is not None else None
                if judged is None:
                    unreadable += 1
                    continue
                found.manifests += judged[0]
                found.unlocked += judged[1]
    for count, why in ((links, "manifest symlinks, not followed"), (unreadable, "manifests or folders that could not be read"),
                       (capped, f"manifests past the {MAX_PIN_FILES} file cap, not read"),
                       (int(stopped), f"clone listing stopped at {MAX_PIN_ENTRIES} entries")):
        if count:
            found.deps_incomplete = True
            found.notes.append(f"{count} {why}")
    if folder_links:
        found.notes.append(f"{folder_links} folder symlinks, not followed")
    if nested:
        found.notes.append(f"{nested} nested repos or worktrees, not read")


def scan_clone_pins(root: Path) -> CloneFindings:
    found = CloneFindings()
    with contextlib.ExitStack() as stack:
        try:
            descriptor = stack.enter_context(opened_folder(root))
        except OSError:
            found.actions_incomplete = found.deps_incomplete = True
            found.notes.append("the clone folder could not be opened, not read")
            return found
        read_workflows(descriptor, found)
        read_manifests(descriptor, found)
    return found


def actions_fact(found: CloneFindings) -> str:
    uses = found.uses
    if uses["tag"] + uses["branch"]:
        return "floating"
    if found.actions_incomplete:
        return "unread"
    return "sha" if sum(uses.values()) else "none"


def deps_fact(found: CloneFindings) -> str:
    if found.unlocked:
        return "unlocked"
    if found.deps_incomplete:
        return "unread"
    return "locked" if found.manifests else "none"


class PinsReading(NamedTuple):
    actions: Obs | None
    deps: Obs | None
    skips: list
    path_skips: list


def scan_pins(pid: str, project: Project, home: Path, owner: str) -> PinsReading:
    total = CloneFindings()
    skips: list = []
    path_skips: list = []
    read = False
    for position, raw in enumerate(project.paths, 1):
        clone = owned_clone(raw, position, home, owner)
        if isinstance(clone, str):
            path_skips.append(clone)
        elif not on_default_branch(clone.path):
            skips.append(f"{clone.shown}: not on its default branch, not read")
        else:
            found = scan_clone_pins(clone.path)
            if not on_default_branch(clone.path):
                skips.append(f"{clone.shown}: not on its default branch, not read")
                continue
            total.add(found)
            skips += [f"{clone.shown}: {note}" for note in found.notes]
            read = True
    if not read:
        return PinsReading(None, None, skips, path_skips)
    uses = total.uses
    actions = Obs("pins", f"{pid}:actions", actions_fact(total),
                  f"sha={uses['sha']}; tag={uses['tag']}; branch={uses['branch']}; first_party_tag={uses['first_party_tag']}; files={total.files}")
    deps = Obs("pins", f"{pid}:deps", deps_fact(total), f"manifests={total.manifests}; unlocked={total.unlocked}")
    return PinsReading(actions, deps, skips, path_skips)


class Entry(NamedTuple):
    running: bool
    status: int


class Standing(NamedTuple):
    loaded: bool | None
    running: bool | None
    status: int | None
    last_output: date | None


_LIST_PID = re.compile(r"-|[0-9]{1,10}")
_LIST_STATUS = re.compile(r"-?[0-9]{1,10}")


def read_launchd_list(path: str, wanted: set) -> dict:
    data = read_small(Path(path), MAX_LIST_BYTES)
    if data is None:
        raise Unusable(f"--launchd-list is not a readable regular file of at most {MAX_LIST_BYTES} bytes (a symlink is not followed)")
    lines = data.decode("utf-8", "replace").split("\n")
    if lines[0] != LIST_HEADER:
        raise Unusable("--launchd-list does not start with the header line launchctl list prints, so it is not read as a list")
    entries: dict = {}
    for line in lines[1:]:
        parts = line.split("\t")
        if len(parts) != 3 or parts[2] not in wanted or parts[2] in entries:
            continue
        pid, status, label = parts
        if _LIST_PID.fullmatch(pid) and _LIST_STATUS.fullmatch(status):
            entries[label] = Entry(pid != "-", int(status))
    return entries


def newest_output(paths: tuple, today: date) -> date | None:
    limit = stamp_limit(today)
    newest = None
    for raw in paths:
        if not os.path.isabs(raw):
            continue
        try:
            info = os.lstat(raw)
        except (OSError, ValueError):
            continue
        if not stat.S_ISREG(info.st_mode):
            continue
        stamp = info.st_mtime
        if 0 <= stamp < limit and (newest is None or stamp > newest):
            newest = stamp
    return None if newest is None else datetime.fromtimestamp(int(newest), timezone.utc).date()


def liveness_fact(standing: Standing, quiet_after: int | None, today: date) -> str:
    if standing.loaded is False:
        return "not-loaded"
    if standing.loaded and not standing.running and standing.status > 0:
        return "failing"
    if quiet_after is not None and standing.last_output is not None and (today - standing.last_output).days > quiet_after:
        return "quiet"
    if standing.loaded or standing.last_output is not None:
        return "ok"
    return "unread"


def standing_of(entry: Entry | None, listed: bool, has_plist: bool, last_output: date | None) -> Standing:
    if not listed or (entry is None and not has_plist):
        return Standing(None, None, None, last_output)
    if entry is None:
        return Standing(False, False, None, last_output)
    return Standing(True, entry.running, entry.status, last_output)


def standing_detail(standing: Standing) -> str:
    def word(value: bool | None) -> str:
        return "unread" if value is None else "yes" if value else "no"

    status = "none" if standing.status is None else str(standing.status)
    last = "none" if standing.last_output is None else standing.last_output.isoformat()
    return f"exit={status}; running={word(standing.running)}; loaded={word(standing.loaded)}; last_output={last}"


def repo_of(origin: str) -> str | None:
    name = origin.rstrip("/").rsplit("/", 1)[-1]
    name = name[:-4] if name.endswith(".git") else name
    return name if _PROJECT.fullmatch(name) else None


def audit_reasons(why: str) -> list:
    if why == "no .agents/context-audit.json":
        return ["no-record"]
    if why.startswith(".agents/context-audit.json unreadable"):
        return ["unreadable-record"]
    reasons = []
    for part in why.split("; "):
        grew = re.fullmatch(r"(always|index|invoke) text grew from [0-9]+ to [0-9]+ bytes", part)
        if grew:
            reasons.append(f"{grew[1]}-grew")
        elif re.fullmatch(r"last audit [0-9-]+ is [0-9]+ days old \(limit [0-9]+\)", part):
            reasons.append("old")
        elif not re.fullmatch(r"audited [0-9-]+", part):
            reasons.append("unknown")
    return reasons


def audit_env() -> dict:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_COUNT="2",
               GIT_CONFIG_KEY_0="core.fsmonitor", GIT_CONFIG_VALUE_0="false",
               GIT_CONFIG_KEY_1="core.hooksPath", GIT_CONFIG_VALUE_1=os.devnull)
    return env


def run_due(script: Path, checkout: Path, today: str) -> tuple[str, list]:
    command = [sys.executable, "-I", str(script), "due", str(checkout), "--today", today, "--json"]
    try:
        done = subprocess.run(command, capture_output=True, text=True, errors="replace", env=audit_env(),
                              cwd=script.parent, timeout=AUDIT_TIMEOUT)
    except subprocess.TimeoutExpired:
        return "unread", ["timeout"]
    except OSError:
        return "unread", ["not-started"]
    try:
        results = json.loads(done.stdout)
    except ValueError:
        results = None
    answer = results[0] if isinstance(results, list) and len(results) == 1 and isinstance(results[0], dict) else {}
    due, why = answer.get("due"), answer.get("why")
    if not isinstance(due, bool) or not isinstance(why, str) or done.returncode != int(due):
        return "unread", ["no-answer"]
    return ("due", audit_reasons(why) or ["unknown"]) if due else ("ok", [])


def scan_audits(script: Path, projects: dict, home: Path, owner: str, today: str) -> tuple[list, list]:
    observations: list = []
    skips: list = []
    seen: set = set()
    for pid in sorted(projects):
        if projects[pid].state != "active":
            continue
        for position, raw in enumerate(projects[pid].paths, 1):
            clone = owned_clone(raw, position, home, owner)
            if isinstance(clone, str):
                continue
            repo = repo_of(clone.origin)
            if repo is None:
                skips.append(f"project {pid}: {clone.shown}: its origin names no repo the books can hold")
                continue
            if repo in seen:
                skips.append(f"project {pid}: {clone.shown}: {repo} was already checked")
                continue
            seen.add(repo)
            fact, reasons = run_due(script, clone.path, today)
            observations.append(Obs(CONTEXT_AUDIT, repo, fact, f"reasons={','.join(reasons) or 'none'}"))
    return observations, skips


def component_for(key: str) -> str:
    kind, _, label = key.partition(":")
    slug = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")[:46].rstrip("-")
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:8]
    return f"{kind}-{slug}-{digest}" if slug else f"{kind}-{digest}"


def open_section(lines: list) -> tuple[int, int] | None:
    for index, line in enumerate(lines):
        if line.startswith("## ") and line[3:].strip().lower() == "open":
            end = index + 1
            while end < len(lines) and not lines[end].startswith("#"):
                end += 1
            return index, end
    return None


def add_bullets(text: str, bullets: list) -> str:
    lines = text.split("\n")
    heading, end = open_section(lines)
    last = end - 1
    while last > heading and not lines[last].strip():
        last -= 1
    padding = [""] if last == heading else []
    return "\n".join(lines[:last + 1] + padding + bullets + lines[last + 1:])


def question_bullets(text: str, today: str, asks: list) -> list:
    lines = text.split("\n")
    start, end = open_section(lines)
    open_text = "\n".join(lines[start:end])
    number = max((int(found) for found in re.findall(r"Q([0-9]+)", text) if len(found) <= 18), default=0)
    bullets = []
    for key, title, body in asks:
        if key in open_text:
            continue
        number += 1
        bullets.append(f"- **Q{number} ({today}) {title}** {body} Key: `{key}`.")
    return bullets


def activity_ask(pid: str, state: str, fact: str, detail: str) -> tuple:
    guess = "dormant" if fact == "active-quiet" else "active"
    return f"activity:{pid}:{fact}", f"Is {pid} still {state}?", f"The survey saw {detail}. Best guess: {guess}."


def audit_ask(repo: str, detail: str) -> tuple:
    codes = detail.removeprefix("reasons=").split(",")
    words = ", ".join(AUDIT_REASONS.get(code, AUDIT_REASONS["unknown"]) for code in codes)
    return (f"{CONTEXT_AUDIT}:{repo}:due", f"Run a context audit in {repo}?",
            f"The survey saw {words}. The audit and its edits belong to {repo}: run the `context-audit` skill "
            "there, in a session you start. Best guess: yes.")


def csv_bytes(columns: tuple, rows: list) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    for cells in rows:
        writer.writerow([cells[column] for column in columns])
    return buffer.getvalue().encode("utf-8")


class Reading:
    def __init__(self, names: tuple, systems: Systems, projects: dict, launch_agents: Path, tasks_dir: Path,
                 home: Path, owner: str, today: date, window_days: int, launchd_list: str | None = None,
                 heartbeat: bool = False, audit_script: Path | None = None):
        self.names = names
        self.audit_script = audit_script
        self.heartbeat = heartbeat
        self.launchd_list = launchd_list
        self.systems = systems
        self.projects = projects
        self.launch_agents = launch_agents
        self.tasks_dir = tasks_dir
        self.home = home
        self.owner = owner
        self.today = today
        self.window_days = window_days

    @cached_property
    def agents(self) -> tuple[dict, list]:
        return scan_launch_agents(self.launch_agents)

    @cached_property
    def tasks(self) -> tuple[dict, list]:
        return scan_tasks(self.tasks_dir)

    @cached_property
    def found(self) -> dict:
        return {**self.agents[0], **self.tasks[0]}

    @cached_property
    def activities(self) -> dict:
        return {pid: scan_project(self.projects[pid], self.home, self.owner, self.today, self.window_days)
                for pid in sorted(self.projects)}

    @cached_property
    def launchd(self) -> dict | None:
        if self.launchd_list is None:
            return None
        wanted = {key.partition(":")[2] for key in self.systems.claims if key.partition(":")[0] in RISK_KINDS}
        return read_launchd_list(self.launchd_list, wanted)


class Sensor(NamedTuple):
    name: str
    heading: str
    facts: tuple
    facts_for: Callable
    observe: Callable
    subject_problem: Callable
    risk_for: Callable
    ask_for: Callable
    listed: Callable


def observe_schedule(reading: Reading) -> tuple[list, list]:
    return classify_jobs(reading.found, reading.systems), reading.agents[1] + reading.tasks[1]


def observe_activity(reading: Reading) -> tuple[list, list]:
    found = sorted(reading.activities.items())
    return ([Obs("activity", pid, activity.fact,
                 f"last_ref_move={activity.last_ref_move}; read={activity.read}; skipped={len(activity.skipped)}")
             for pid, activity in found],
            [f"project {pid}: {skip}" for pid, activity in found for skip in activity.skipped])


def observe_pins(reading: Reading) -> tuple[list, list]:
    out: list = []
    skips: list = []
    for pid in sorted(reading.projects):
        found = scan_pins(pid, reading.projects[pid], reading.home, reading.owner)
        out += [obs for obs in (found.actions, found.deps) if obs is not None]
        skips += [f"pins, project {pid}: {skip}"
                  for skip in found.skips + ([] if "activity" in reading.names else found.path_skips)]
    return out, skips


def observe_context_audit(reading: Reading) -> tuple[list, list]:
    found, skips = scan_audits(reading.audit_script, reading.projects, reading.home, reading.owner, reading.today.isoformat())
    return found, [f"context audit, {skip}" for skip in skips]


def observe_liveness(reading: Reading) -> tuple[list, list]:
    systems = reading.systems
    jobs = reading.agents[0]
    listing = reading.launchd
    out = []
    for key in sorted(systems.claims):
        kind, _, label = key.partition(":")
        if kind not in RISK_KINDS:
            continue
        plist = jobs.get(key)
        last = newest_output(plist.logs if plist else (), reading.today)
        standing = standing_of(None if listing is None else listing.get(label), listing is not None, plist is not None, last)
        fact = liveness_fact(standing, systems.quiet_after(key), reading.today)
        out.append(Obs("liveness", key, fact, standing_detail(standing)))
    return out, [] if "schedule" in reading.names else reading.agents[1]


def liveness_subject_problem(subject: str) -> str | None:
    if subject == HEARTBEAT[1] or (job_key_problem(subject) is None and subject.partition(":")[0] in RISK_KINDS):
        return None
    return "must be survey, or launchd:LABEL or runner:LABEL"


def liveness_risk(obs: Obs, reading: Reading, today: str) -> tuple | None:
    systems = reading.systems
    mode = LIVENESS_MODES.get(obs.fact)
    if mode is None or obs.subject not in systems.claims:
        return None
    return (systems.claims[obs.subject], mode, f"survey {today}: {obs.subject} is {obs.fact}")


def liveness_facts_for(subject: str) -> tuple:
    return (HEARTBEAT_FACT,) if subject == HEARTBEAT[1] else LIVENESS_FACTS


def pins_subject_problem(subject: str) -> str | None:
    pid, colon, half = subject.rpartition(":")
    if colon and half in PINS_HALVES and _PROJECT.fullmatch(pid):
        return None
    return "must be PROJECT:actions or PROJECT:deps, with a project id of letters, digits, dots, underscores and hyphens, at most 64 characters"


def pins_facts_for(subject: str) -> tuple:
    return PINS_HALVES.get(subject.rpartition(":")[2], PINS_FACTS)


def pins_risk(obs: Obs, reading: Reading, today: str) -> tuple | None:
    mode = PINS_MODES.get(obs.fact)
    pid = obs.subject.rpartition(":")[0]
    project = reading.projects.get(pid)
    if mode is None or project is None or project.state != "active":
        return None
    return component_for(f"project:{pid}"), mode, f"survey {today}: {obs.subject} is {obs.fact}"


def pins_listed(reading: Reading) -> set:
    return {("pins", f"{pid}:{half}") for pid in reading.projects for half in PINS_HALVES}


def no_keys(reading: Reading) -> set:
    return set()


def schedule_subject_problem(subject: str) -> str | None:
    return job_key_problem(subject)


def activity_subject_problem(subject: str) -> str | None:
    if _PROJECT.fullmatch(subject):
        return None
    return "must be a project id of letters, digits, dots, underscores and hyphens, at most 64 characters"


def schedule_risk(obs: Obs, reading: Reading, today: str) -> tuple | None:
    if obs.fact != "unlisted" or obs.subject.partition(":")[0] not in RISK_KINDS:
        return None
    return (component_for(obs.subject), UNLISTED, f"survey {today}: {obs.subject} has no component in systems.yaml")


def every_fact(facts: tuple) -> Callable:
    return lambda subject: facts


def no_risk(obs: Obs, reading: Reading, today: str) -> None:
    return None


def activity_question(obs: Obs, reading: Reading) -> tuple | None:
    if obs.fact not in ("active-quiet", "dormant-busy"):
        return None
    return activity_ask(obs.subject, reading.projects[obs.subject].state, obs.fact, obs.detail)


def audit_question(obs: Obs, reading: Reading) -> tuple | None:
    return audit_ask(obs.subject, obs.detail) if obs.fact == "due" else None


def no_question(obs: Obs, reading: Reading) -> None:
    return None


SENSORS = {sensor.name: sensor for sensor in (
    Sensor("schedule", "jobs by fact (task jobs have no schedule the sensor can see, so they open no risk):",
           SCHEDULE_FACTS, every_fact(SCHEDULE_FACTS), observe_schedule, schedule_subject_problem, schedule_risk,
           no_question, no_keys),
    Sensor("activity", "projects by fact:", ACTIVITY_FACTS, every_fact(ACTIVITY_FACTS), observe_activity,
           activity_subject_problem, no_risk, activity_question, no_keys),
    Sensor("liveness", "liveness by fact:", LIVENESS_FACTS + (HEARTBEAT_FACT,), liveness_facts_for, observe_liveness,
           liveness_subject_problem, liveness_risk, no_question, no_keys),
    Sensor("pins", "pins by fact:", PINS_FACTS, pins_facts_for, observe_pins, pins_subject_problem, pins_risk,
           no_question, pins_listed),
    Sensor(CONTEXT_AUDIT, "repos by context audit:", CONTEXT_AUDIT_FACTS, every_fact(CONTEXT_AUDIT_FACTS),
           observe_context_audit, activity_subject_problem, no_risk, audit_question, no_keys),
)}
FLAGGED_SENSORS = (CONTEXT_AUDIT,)
NAMED_SENSORS = tuple(name for name in SENSORS if name not in FLAGGED_SENSORS)


def parse_sensors(text: str | None) -> tuple:
    if text is None:
        return DEFAULT_SENSORS
    names = text.split(",")
    for name in names:
        if name not in NAMED_SENSORS:
            raise Unusable(f"--sensors names {sanitize(name) or 'nothing'}, which is not a sensor; use a comma-separated list of {', '.join(NAMED_SENSORS)}")
    if len(set(names)) != len(names):
        raise Unusable("--sensors names a sensor twice")
    return tuple(name for name in NAMED_SENSORS if name in names)


def sensors_on(named: tuple, audit: bool) -> tuple:
    return tuple(name for name in SENSORS if name in named or (audit and name == CONTEXT_AUDIT))


def plan_survey(files: BookFiles, inspection: Inspection, reading: Reading, questions: str, today: str) -> dict:
    systems = inspection.systems
    seen = [SENSORS[name].observe(reading) for name in reading.names]
    current = [obs for found, _ in seen for obs in found]
    skips = [skip for _, found in seen for skip in found]
    produced = {(obs.sensor, obs.subject) for obs in current}
    for name in reading.names:
        produced |= SENSORS[name].listed(reading)
    for key in sorted(inspection.observations):
        if key[0] in reading.names and key != HEARTBEAT and key not in produced and inspection.observations[key]["fact"] != GONE:
            current.append(Obs(key[0], key[1], GONE, "not found"))
    added = [obs for obs in current
             if (inspection.observations.get((obs.sensor, obs.subject)) or {}).get("fact") != obs.fact]
    if reading.heartbeat:
        beat = inspection.observations.get(HEARTBEAT)
        if beat is None or beat["date"] < today:
            judged = sum(1 for obs in current if obs.sensor == "liveness" and obs.fact != GONE)
            added.append(Obs(*HEARTBEAT, HEARTBEAT_FACT, f"jobs={judged}; list={'yes' if reading.launchd is not None else 'no'}"))
    taken = {(risk.component, risk.failure_mode) for risk in inspection.risks.values()}
    next_id = max((int(risk_id[1:]) for risk_id in inspection.risks), default=0) + 1
    risk_rows = []
    for obs in current:
        concern = SENSORS[obs.sensor].risk_for(obs, reading, today) if obs.sensor in SENSORS else None
        if concern is None:
            continue
        component, mode, evidence = concern
        scores = inspection.rubric.get(mode)
        if scores is None or (component, mode) in taken:
            continue
        taken.add((component, mode))
        risk_id = f"A{next_id}"
        next_id += 1
        blank = {column: "" for column in RISK_COLUMNS}
        risk_rows.append({**blank, "risk_id": risk_id, "date": today, "event": "observe", "component": component,
                          "failure_mode": mode, "evidence": evidence})
        risk_rows.append({**blank, "risk_id": risk_id, "date": today, "event": "open",
                          "consequence": str(scores[0]), "likelihood": str(scores[1]), "detection": str(scores[2])})
    asks = [ask for obs in added if obs.sensor in SENSORS and (ask := SENSORS[obs.sensor].ask_for(obs, reading))]
    bullets = question_bullets(questions, today, asks)
    obs_rows = [{"date": today, "sensor": o.sensor, "subject": o.subject, "fact": o.fact, "detail": o.detail}
                for o in added]
    observations = files.observations
    if obs_rows:
        header = b"" if observations is not None else (",".join(OBS_COLUMNS) + "\n").encode()
        observations = (observations or b"") + header + csv_bytes(OBS_COLUMNS, obs_rows)
    new = replace(files, risks=files.risks + csv_bytes(RISK_COLUMNS, risk_rows), observations=observations)
    return {"current": current, "added": added, "risk_rows": risk_rows, "bullets": bullets, "files": new,
            "names": reading.names, "skips": skips, "questions": add_bullets(questions, bullets) if bullets else questions}


def render_report(plan: dict, skips: list, today: str, window_days: int, dry_run: bool) -> str:
    lines = [f"survey {today}, window {window_days} days" + (", dry run" if dry_run else "")]
    for name in plan["names"]:
        lines.append(SENSORS[name].heading)
        for fact in SENSORS[name].facts:
            for obs in plan["current"]:
                if obs.sensor == name and obs.fact == fact:
                    lines.append(f"  {fact}: {obs.subject}  {obs.detail}")
    lines.append("skipped:" if skips else "skipped: nothing")
    lines += [f"  {skip}" for skip in skips]
    verb = "would add" if dry_run else "added"
    lines.append(f"{verb} {len(plan['added'])} observations, {len(plan['risk_rows']) // 2} risks, {len(plan['bullets'])} questions")
    lines += [f"  observation {obs.sensor} {obs.subject} {obs.fact}" for obs in plan["added"]]
    lines += [f"  risk {row['risk_id']} {row['component']}" for row in plan["risk_rows"] if row["event"] == "observe"]
    lines += [f"  question {bullet.split(' ', 2)[1].strip('*')}" for bullet in plan["bullets"]]
    return "\n".join(lines) + "\n"


def observation_summary(latest: dict) -> dict:
    counts = {name: {fact: 0 for fact in sensor.facts} for name, sensor in SENSORS.items()}
    items = []
    for key in sorted(latest):
        cells = latest[key]
        counts[cells["sensor"]][cells["fact"]] += 1
        items.append({column: cells[column] for column in ("sensor", "subject", "date", "fact", "detail")})
    beat = latest.get(HEARTBEAT)
    return {"latest": items, "counts": counts, "heartbeat": beat["date"] if beat else None}


def render_observations(observations: dict) -> str:
    parts = [f"{sensor} " + ", ".join(f"{fact} {n}" for fact, n in counts.items())
             for sensor, counts in observations["counts"].items()]
    parts.append(f"heartbeat {observations['heartbeat'] or 'none'}")
    return "observations: " + "; ".join(parts) + "\n"


def projects_for_check(path: str | None) -> set | None:
    if path is None:
        return None
    return set(read_projects(read_input(path), path))


def read_input(path: str) -> bytes:
    try:
        if os.path.getsize(path) > MAX_FILE_BYTES:
            raise Unusable(f"{path} is over the {MAX_FILE_BYTES} byte limit")
        with open(path, "rb") as handle:
            return handle.read()
    except OSError as error:
        raise Unusable(f"cannot read {path}: {error.strerror or error}") from error


def cmd_check(args: argparse.Namespace) -> int:
    try:
        inspection = load(args.books, args.base, projects_for_check(args.projects))
    except Unusable as error:
        print(f"arch.py: {tilde(str(error), home_folder(None))}", file=sys.stderr)
        return 2
    for problem in inspection.problems:
        print(problem)
    if inspection.problems:
        print(f"{len(inspection.problems)} problems")
        return 1
    print(f"ok, {inspection.count} rows, 0 problems")
    return 0


def cmd_summary(args: argparse.Namespace) -> int:
    try:
        inspection = load(args.books, args.base)
    except Unusable as error:
        print(f"arch.py: {tilde(str(error), home_folder(None))}", file=sys.stderr)
        return 2
    if inspection.problems:
        for problem in inspection.problems:
            print(problem, file=sys.stderr)
        print(f"arch.py: refusing to summarize books with {len(inspection.problems)} problems; run check", file=sys.stderr)
        return 1
    summary = summarize(inspection.risks)
    summary["observations"] = observation_summary(inspection.observations)
    summary.update(proposal_summary(inspection, summary["risks"]))
    if args.json:
        sys.stdout.write(render_json(summary))
    elif args.proposals:
        blocks = [render_proposal(record, summary["inputs"]) for record in summary["proposals"]]
        sys.stdout.write("".join(f"{block}\n" for block in ["\n\n".join(blocks)] if block))
    else:
        sys.stdout.write(render_text(summary) + render_observations(summary["observations"]))
    return 0


def read_questions_file(books: str) -> tuple[bytes, str]:
    data = read_file(Path(books), QUESTIONS, False)
    if data is None:
        raise Unusable(f"cannot read {Path(books) / QUESTIONS}: the file must exist with a '## Open' section")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise Unusable(f"{QUESTIONS} is not valid UTF-8 ({error.reason} at byte {error.start})") from error
    if open_section(text.split("\n")) is None:
        raise Unusable(f"{QUESTIONS} has no '## Open' section")
    return data, text


def tilde(message: str, home: Path | None) -> str:
    if home is None:
        return message
    return re.sub(re.escape(str(home)) + r"(?![A-Za-z0-9._-])", "~", message)


def home_folder(given: str | None) -> Path | None:
    if given:
        return Path(os.path.normpath(given))
    try:
        return Path(os.path.normpath(Path.home()))
    except RuntimeError:
        return None


def run_survey(args: argparse.Namespace, home: Path) -> tuple[int, str]:
    if not _OWNER.fullmatch(args.owner):
        raise Unusable(f"--owner {sanitize(args.owner)} is not a GitHub login")
    if not 1 <= args.window_days <= MAX_WINDOW_DAYS:
        raise Unusable(f"--window-days must be from 1 to {MAX_WINDOW_DAYS}")
    named = parse_sensors(args.sensors)
    names = sensors_on(named, bool(args.context_audit))
    if args.launchd_list is not None and "liveness" not in names:
        raise Unusable("--launchd-list needs the liveness sensor; add it to --sensors")
    if args.heartbeat and "liveness" not in names:
        raise Unusable("--heartbeat needs the liveness sensor; add it to --sensors")
    launch_agents = Path(args.launch_agents) if args.launch_agents else home / "Library" / "LaunchAgents"
    tasks_dir = Path(args.tasks_dir) if args.tasks_dir else home / ".claude" / "scheduled-tasks"
    if args.context_audit and not Path(args.context_audit).is_file():
        raise Unusable("--context-audit names no file; pass the path of the context-audit skill's context_audit.py")
    today = utc_today()
    files = read_books(args.books)
    projects = read_projects(read_input(args.projects), args.projects)
    if files.systems is None:
        raise Unusable(f"cannot read {Path(args.books) / SYSTEMS}: write one with 'version: 1' and 'components: {{}}'")
    try:
        files.systems.decode("utf-8")
    except UnicodeDecodeError as error:
        raise Unusable(f"{SYSTEMS} is not valid UTF-8 ({error.reason} at byte {error.start})") from error
    questions_data, questions = read_questions_file(args.books)
    inspection = inspect_books(files, project_ids=set(projects))
    if inspection.problems:
        out = "".join(f"{problem}\n" for problem in inspection.problems)
        return 1, out + f"{len(inspection.problems)} problems; the books fail check, so the survey wrote nothing\n"
    if UNLISTED not in inspection.rubric:
        raise Unusable(f"{RUBRIC} has no {UNLISTED} row; add one before surveying")
    audit_script = Path(args.context_audit).resolve() if args.context_audit else None
    reading = Reading(names, inspection.systems, projects, launch_agents, tasks_dir, home, args.owner, today, args.window_days,
                      args.launchd_list, args.heartbeat, audit_script)
    plan = plan_survey(files, inspection, reading, questions, today.isoformat())
    after = inspect_books(plan["files"], project_ids=set(projects))
    if after.problems:
        out = "".join(f"{problem}\n" for problem in after.problems)
        return 1, out + f"{len(after.problems)} problems in the books the survey would write, so it wrote nothing\n"
    report = render_report(plan, plan["skips"], today.isoformat(), args.window_days, args.dry_run)
    root = Path(args.books)
    changes = [(name, before, now) for name, before, now in
               ((QUESTIONS, questions_data, plan["questions"].encode("utf-8")),
                (RISKS, files.risks, plan["files"].risks),
                (OBSERVATIONS, files.observations, plan["files"].observations)) if now != before]
    for name, _, now in changes:
        if len(now) > MAX_FILE_BYTES:
            raise Unusable(f"the survey would write {root / name} at {len(now)} bytes, over the {MAX_FILE_BYTES} byte limit")
    if not args.dry_run:
        for name, before, _ in changes:
            if read_file(root, name, False) != before:
                raise Unusable(f"{root / name} changed since it was read; nothing was written")
        for name, before, now in changes:
            try:
                write_atomic(root, name, now, before)
            except OSError as error:
                raise Unusable(f"cannot write {root / name}: {error.strerror or error}; rerun the survey to finish") from error
    return 0, report


class LockHeld(Exception):
    pass


LOCK_HELD = 3


def emit(text: str) -> None:
    try:
        if sys.stdout is not None:
            sys.stdout.write(text)
            sys.stdout.flush()
    except (ValueError, OSError):
        pass


def lock_holder(path: Path) -> str:
    data = read_small(path, 200)
    parts = (data or b"").decode("utf-8", "replace").split()
    if len(parts) == 2 and parts[0].isdigit():
        try:
            began = datetime.strptime(parts[1], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        except ValueError:
            began = None
        if began is not None:
            age = max(0, int((datetime.now(timezone.utc) - began).total_seconds()))
            return f"held by pid {parts[0]} for {age} seconds"
    return "held by an unknown pid for an unknown time (the lock file text is unreadable)"


@contextlib.contextmanager
def books_lock(books_dir: str) -> Iterator[None]:
    root = Path(books_dir)
    if root.is_symlink():
        raise Unusable(f"{books_dir} is a symlink, not followed")
    if not root.is_dir():
        raise Unusable(f"not a directory: {books_dir}")
    path = root / LOCK
    if path.is_symlink():
        raise Unusable(f"{path} is a symlink, not followed; remove it by hand")
    try:
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0), 0o644)
    except FileExistsError as error:
        raise LockHeld(f"{path} is {lock_holder(path)}; another writer is using these books, "
                       f"so nothing was written. If no writer is running, remove it by hand: rm {path}") from error
    except OSError as error:
        raise Unusable(f"cannot create {path}: {error.strerror or error}") from error
    try:
        made = os.fstat(descriptor)
        os.write(descriptor, f"{os.getpid()} {datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}\n".encode())
        yield
    finally:
        try:
            now = os.lstat(path)
        except FileNotFoundError:
            now = None
        os.close(descriptor)
        if now is None:
            print(f"arch.py: {path} was removed while this writer ran", file=sys.stderr)
        elif (now.st_dev, now.st_ino) == (made.st_dev, made.st_ino):
            with contextlib.suppress(FileNotFoundError):
                os.unlink(path)
        else:
            print(f"arch.py: {path} was replaced while this writer ran; it was left alone", file=sys.stderr)


def cmd_survey(args: argparse.Namespace) -> int:
    home = home_folder(args.home)
    if home is None:
        print("arch.py: cannot find the home folder; pass --home", file=sys.stderr)
        return 2
    try:
        with contextlib.nullcontext() if args.dry_run else books_lock(args.books):
            code, text = run_survey(args, home)
    except LockHeld as error:
        print(f"arch.py: {tilde(str(error), home)}", file=sys.stderr)
        return LOCK_HELD
    except Unusable as error:
        print(f"arch.py: {tilde(str(error), home)}", file=sys.stderr)
        return 2
    emit(text)
    return code


def next_risk_id(rows: list[Row]) -> str:
    taken = [int(row.cells["risk_id"][1:]) for row in rows if _ID.fullmatch(row.cells["risk_id"])]
    return f"A{max(taken, default=0) + 1}"


def risk_row(args: argparse.Namespace, files: BookFiles, inspection: Inspection, view: BaseView) -> dict:
    if args.event != "observe":
        for flag, value in (("--component", args.component), ("--failure-mode", args.failure_mode)):
            if value:
                raise Unusable(f"{flag} belongs to observe; {args.event} takes the risk's own from its observe row")
    if args.option and args.event != "accept":
        raise Unusable(f"--option belongs to accept; {args.event} takes no option")
    cells = {column: "" for column in RISK_COLUMNS}
    scores = {column: getattr(args, column) or "" for column in SCORE_COLUMNS}
    if args.event == "observe":
        if args.id:
            raise Unusable("observe takes the next free id; do not pass --id")
        cells["risk_id"] = next_risk_id(read_table(RISKS, files.risks, RISK_COLUMNS)[0])
    elif not args.id:
        raise Unusable(f"{args.event} needs --id")
    else:
        cells["risk_id"] = args.id
    if args.event == "open":
        if any(scores.values()):
            raise Unusable("open takes its scores from rubric.csv; do not pass --consequence, --likelihood or --detection")
        known = inspection.risks.get(args.id)
        expected = expected_scores(inspection.rubric, view, known.failure_mode) if known is not None else None
        if expected is not None:
            scores = dict(zip(SCORE_COLUMNS, (str(value) for value in expected)))
    cells.update(scores)
    cells.update(date=utc_today().isoformat(), event=args.event, component=args.component or "",
                 failure_mode=args.failure_mode or "", evidence=args.evidence or "",
                 question=args.question or "", note=args.note or "")
    return cells


def decision_record(args: argparse.Namespace, cells: dict, inspection: Inspection) -> tuple[str, bytes] | None:
    proposal = inspection.proposals.get(f"{args.question}.json")
    if args.event != "accept" or proposal is None or proposal["risk"] != args.id:
        return None
    if not args.option:
        raise Unusable(f"accept needs --option ({', '.join(OPTION_KINDS)}): {PROPOSALS}/{args.question}.json offers three")
    return f"{args.question}.md", render_decision(cells, args.option, proposal, inspection)


def run_risk(args: argparse.Namespace) -> tuple[int, str]:
    files = read_books_with_proposals(args.books)
    inspection, view = judge(args.books, files, args.base)
    cells = risk_row(args, files, inspection, view)
    record = decision_record(args, cells, inspection)
    added = csv_bytes(RISK_COLUMNS, [cells])
    changed = replace(files, risks=files.risks + added,
                      decisions={**files.decisions, **dict([record] if record else [])})
    after = judge(args.books, changed, args.base)[0]
    if after.problems:
        out = "".join(f"{problem}\n" for problem in after.problems)
        return 1, out + f"{len(after.problems)} problems; the row was not added and no file changed\n"
    if args.option and record is None:
        raise Unusable(f"no {PROPOSALS}/{args.question}.json offers options for {args.id}; accept it without --option")
    folder, unwritten = Path(args.books) / DECISIONS, None
    if record:
        name, data = record
        refuse_symlink(folder)
        current = read_file(folder, name, False)
        if current is None:
            unwritten = record
        elif current != data:
            return 1, (f"{DECISIONS}/{name} exists and differs from what this accept would write; no file changed. "
                       "If a run that stopped halfway left it, remove it and run again.\n")
    if args.dry_run:
        text = f"would add: {added.decode('utf-8')}"
        if record:
            text += f"would write {DECISIONS}/{record[0]}:\n{record[1].decode('utf-8')}"
        return 0, text
    try:
        if unwritten:
            folder.mkdir(exist_ok=True)
            write_atomic(folder, *unwritten, None)
        write_atomic(Path(args.books), RISKS, changed.risks, files.risks)
    except OSError as error:
        raise Unusable(f"cannot write in {args.books}: {error.strerror or error}") from error
    return 0, f"added {cells['risk_id']} {args.event}\n"


def cmd_risk(args: argparse.Namespace) -> int:
    home = home_folder(None)
    try:
        with contextlib.nullcontext() if args.dry_run else books_lock(args.books):
            code, text = run_risk(args)
    except LockHeld as error:
        print(f"arch.py: {tilde(str(error), home)}", file=sys.stderr)
        return LOCK_HELD
    except Unusable as error:
        print(f"arch.py: {tilde(str(error), home)}", file=sys.stderr)
        return 2
    emit(text)
    return code


class Heading(NamedTuple):
    line: int
    level: int
    text: str


def plain_heading(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("**", "")).strip()


def roadmap_headings(lines: list[str]) -> list[Heading]:
    found, fence = [], ""
    for index, line in enumerate(lines):
        mark = _FENCE.match(line.rstrip("\r\n"))
        if fence:
            if mark and mark[1].startswith(fence) and not mark[2].strip():
                fence = ""
        elif mark:
            fence = mark[1]
        elif heading := _HEADING.match(line):
            found.append(Heading(index, len(heading[1]), plain_heading(heading[2])))
    if fence:
        raise Refused("the roadmap has a code block that is not closed")
    return found


def refuse_second_entry(lines: list[str], risk_id: str, question: str) -> None:
    owner = "outside any entry"
    for line in lines:
        heading = _HEADING.match(line)
        if heading and len(heading[1]) == 3 and (entry := _ENTRY_ID.match(heading[2])):
            owner = entry["id"]
        if line.startswith(RISK_FIELD) and all(re.search(rf"\b{word}\b", line) for word in (risk_id, question)):
            raise Refused(f"the roadmap already has an entry for {risk_id} and {question}: {owner}")


def tier_heading(headings: list[Heading], tier_name: str, section: str | None) -> tuple[Heading, int]:
    found, track = [], Heading(0, 1, "")
    for heading in headings:
        if heading.level == 1:
            track = heading
        elif heading.level == 2 and (match := _TIER_HEADING.match(heading.text)) and match[1] == tier_name:
            found.append((heading, track))
    if not found:
        raise Refused(f"the roadmap has no ## {tier_name} heading")
    chosen = [pair for pair in found if section is None or pair[1].text == plain_heading(section)]
    if len(chosen) != 1:
        titles = ", ".join(sanitize(above.text) or "(none)" for _, above in found)
        raise Refused(f"--section must name one # heading that has one ## {tier_name}; the choices are: {titles}")
    return chosen[0][0], chosen[0][1].line


def other_repos(roadmap: Path, observations: dict) -> set[str]:
    folder = str(roadmap.parent)
    asked = _git(folder, "config", "--get", "remote.origin.url")
    own = repo_of(asked.stdout.decode("utf-8", "replace").strip()) or roadmap.parent.resolve().name
    return {subject for sensor, subject in observations if sensor == CONTEXT_AUDIT and subject.lower() != own.lower()}


def without_other_repo_ids(text: str, prefix: str, others: set[str]) -> str:
    if not others:
        return text
    names = "|".join(re.escape(name) for name in sorted(others, key=len, reverse=True))
    one = rf"{prefix}[0-9]+(?![A-Za-z0-9])"
    return re.sub(rf"(?<![A-Za-z0-9._-])(?:{names})(?:['’]s)?\s+{one}(?:\s+(?:and|or|to)\s+{one})*", "", text,
                  flags=re.IGNORECASE)


def next_roadmap_id(text: str, headings: list[Heading], track: int, others: set[str]) -> str:
    entries = [(h.line, match["prefix"], match["id"]) for h in headings if h.level == 3 and (match := _ENTRY_ID.match(h.text))]
    if not entries:
        raise Refused("the roadmap has no entry headings like '### R1. Title', so there is no shape to follow")
    end = next((h.line for h in headings if h.level == 1 and h.line > track), len(text))
    prefixes = sorted({prefix for line, prefix, _ in entries if track <= line < end})
    if not prefixes:
        raise Refused("the section has no id prefix: no '### <id>. Title' heading is under it")
    if len(prefixes) > 1:
        raise Refused(f"the section has more than one id prefix ({', '.join(prefixes)}), so the next id is not clear")
    dotted = [entry_id for line, _, entry_id in entries if track <= line < end and "." in entry_id]
    if dotted:
        raise Refused(f"the section numbers its entries like {dotted[0]}, so the next id is not clear")
    numbers = re.findall(rf"(?<![A-Za-z0-9]){prefixes[0]}([0-9]{{1,9}})(?![0-9])",
                         without_other_repo_ids(text, prefixes[0], others), re.IGNORECASE)
    if not numbers:
        raise Refused(f"no id like {prefixes[0]}1 can be read from the roadmap, so the next id is not clear")
    return f"{prefixes[0]}{max(map(int, numbers)) + 1}"


def reader_place(lines: list[str]) -> tuple[str, str]:
    track, under = "", ""
    for line in lines:
        heading = _HEADING.match(line)
        if heading and len(heading[1]) == 1:
            track, under = plain_heading(heading[2]), ""
        elif heading and len(heading[1]) == 2:
            under = plain_heading(heading[2])
    return track, under


def in_comment(lines: list[str]) -> bool:
    shown = re.sub(r"`[^`\n]*`", "", BRIEF_FENCE.sub("", "".join(lines)))
    return shown.rfind("<!--") > shown.rfind("-->")


def place_entry(text: str, tier_name: str, section: str | None, risk_id: str, question: str,
                entry: dict, others: set[str]) -> tuple[str, str, str]:
    lines = text.splitlines(keepends=True)
    headings = roadmap_headings(lines)
    refuse_second_entry(lines, risk_id, question)
    under, track = tier_heading(headings, tier_name, section)
    new_id = next_roadmap_id(text, headings, track, others)
    at = next((h.line for h in headings if h.level <= 2 and h.line > under.line), len(lines))
    while at > under.line + 1 and not lines[at - 1].strip():
        at -= 1
    title = next((h.text for h in headings if h.level == 1 and h.line == track), "")
    if reader_place(lines[:at]) != (title, under.text):
        raise Refused(f"a heading inside a code block means the roadmap reader would not place it under {tier_name} there")
    if in_comment(lines[:at]):
        raise Refused(f"the ## {tier_name} section ends inside an HTML comment, which would hide the entry")
    eol = "\r\n" if "\r\n" in text else "\n"
    block = eol.join([f"### {new_id}. {entry['title']}", *(f"**{label}:** {entry[key]}" for label, key in ENTRY_LABELS),
                      f"{RISK_FIELD} {risk_id} (question {question})"])
    head, tail = "".join(lines[:at]), "".join(lines[at:])
    ended = head.endswith(("\n", "\r"))
    if not tail:
        return f"{head}{eol}{block}{eol}" if ended else f"{head}{eol}{eol}{block}", new_id, block
    gap = eol if lines[at].strip() else ""
    return f"{head}{eol}{block}{eol}{gap}{tail}", new_id, block


def accepted_entry(args: argparse.Namespace, files: BookFiles, inspection: Inspection) -> tuple[str, str, dict]:
    risk = inspection.risks.get(args.id)
    if risk is None:
        raise Refused(f"{sanitize(args.id)} is not in the register")
    if risk.state != "accepted":
        raise Refused(f"{args.id} is {risk.state}, not accepted")
    rows = read_table(RISKS, files.risks, RISK_COLUMNS)[0]
    question = [row.cells["question"] for row in rows
                if row.cells["risk_id"] == args.id and row.cells["event"] == "accept"][-1]
    proposal = inspection.proposals.get(f"{question}.json")
    if proposal is None or proposal["risk"] != args.id:
        raise Refused(f"no {PROPOSALS}/{question}.json offers options for {args.id}")
    folder = Path(args.books) / DECISIONS
    refuse_symlink(folder)
    found = parse_decision(read_file(folder, f"{question}.md", False) or b"")
    if found is None or found[0] != args.id:
        raise Refused(f"{args.id} needs {DECISIONS}/{question}.md naming it and the chosen option")
    entry = proposal["options"][OPTION_KINDS.index(found[1])]["entry"]
    return risk_record(risk)["tier"], question, entry


def run_roadmap_entry(args: argparse.Namespace) -> tuple[int, str]:
    files = read_books_with_proposals(args.books)
    inspection = judge(args.books, files, args.base)[0]
    if inspection.problems:
        out = "".join(f"{problem}\n" for problem in inspection.problems)
        return 1, out + f"{len(inspection.problems)} problems in the books; no file changed\n"
    tier_name, question, entry = accepted_entry(args, files, inspection)
    path = Path(args.roadmap)
    data = read_file(path.parent, path.name, True)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise Unusable(f"{path} is not UTF-8") from error
    others = other_repos(path, inspection.observations)
    changed, new_id, block = place_entry(text, tier_name, args.section, args.id, question, entry, others)
    if args.dry_run:
        return 0, f"would add {new_id} under ## {tier_name} in {path.name}:\n\n{block}\n"
    try:
        write_atomic(path.parent, path.name, changed.encode("utf-8"), data)
    except OSError as error:
        raise Unusable(f"cannot write {path}: {error.strerror or error}") from error
    return 0, f"added {new_id} under ## {tier_name} in {path.name}\n### {new_id}. {entry['title']}\n"


def cmd_roadmap_entry(args: argparse.Namespace) -> int:
    home = home_folder(None)
    try:
        code, text = run_roadmap_entry(args)
    except (Unusable, Refused) as error:
        print(f"arch.py: {tilde(str(error), home)}", file=sys.stderr)
        return 2 if isinstance(error, Unusable) else 1
    emit(text)
    return code


BRIEF_FENCE = re.compile(r"^[ \t]*(?P<mark>```|~~~)[^\n]*\n(?P<body>.*?)^[ \t]*(?P=mark)[ \t]*$", re.S | re.M)
BRIEF_MONTH = r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|Sept?(?:ember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
BRIEF_DAY = r"(?:[0-2]?\d|3[01])(?:st|nd|rd|th)?"
BRIEF_YEAR = r"(?:19|20)\d{2}"
BRIEF_SKIP = re.compile("|".join([
    r"https?://\S+",
    r"\bv\d+(?:\.\d+)+\b",
    r"\b(?:Python|Node|Go|Ruby|Rust|Java|uv|pytest|ruff|pip|npm) \d+(?:\.\d+)+\b",
    r"#\S+",
    r"\b\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?Z?)?\b",
    r"\b\d{4}-W\d{2}\b",
    r"\b\d{1,2}:\d{2}(?::\d{2})?\b",
    rf"\bQ[1-4] {BRIEF_YEAR}\b",
    rf"\b{BRIEF_MONTH}\.? {BRIEF_DAY}(?:[-–]{BRIEF_DAY})?(?:,? {BRIEF_YEAR})?\b",
    rf"\b{BRIEF_MONTH}\.? {BRIEF_YEAR}\b",
    rf"\b{BRIEF_DAY} {BRIEF_MONTH}\b(?:,? {BRIEF_YEAR})?",
]))
BRIEF_NUMBER = re.compile(r"(?<![\w.])(?<![A-Za-z]-)-?\d+(?:,\d{3})*(?:\.\d+)?%?(?!\.\d)(?!(?:st|nd|rd|th)\b)")


def brief_blank(match: "re.Match[str]") -> str:
    return "\n" * match.group(0).count("\n")


def brief_prose(text: str) -> str:
    text = BRIEF_FENCE.sub(brief_blank, text)
    text = re.sub(r"<!--.*?-->", brief_blank, text, flags=re.S)
    text = re.sub(r"`[^`\n]*`", " ", text)
    return re.sub(r"\]\([^)\n]*\)", "]", text)


def brief_numbers(text: str) -> list[tuple[int, str, Decimal]]:
    found = []
    last = 0
    for n, line in enumerate(text.splitlines(), 1):
        marker = re.match(r"^\s*(?:#+\s*)?(\d+)[.)]\s", line)
        if marker and int(marker.group(1)) in (1, last + 1):
            last = int(marker.group(1))
            line = line[marker.end():]
        line = re.sub(r"(?<=\d)-(?=\d)", " to ", BRIEF_SKIP.sub(" ", line))
        for m in BRIEF_NUMBER.finditer(line):
            digits = m.group(0).replace(",", "").rstrip("%")
            try:
                value = Decimal(digits)
            except InvalidOperation:
                continue
            if re.match(r"\s*(?:ms|s|%)?\s*(?:\w+\s+)?(?:lower|less|faster|shorter|smaller|fewer)\b", line[m.end():]):
                value = -abs(value)
            if len(digits.lstrip("-").replace(".", "")) < 10:
                found.append((n, m.group(0), value))
    return found


def brief_summary_values(node: object, out: set | None = None) -> set:
    out = set() if out is None else out
    if isinstance(node, dict):
        for value in node.values():
            brief_summary_values(value, out)
    elif isinstance(node, list):
        for value in node:
            brief_summary_values(value, out)
    elif isinstance(node, bool) or node is None:
        pass
    elif isinstance(node, (int, float)):
        out.add(Decimal(str(node)))
    elif isinstance(node, str):
        out.update(value for _, _, value in brief_numbers(node))
    return out


def brief_embedded_summary(text: str, shapes: tuple) -> object:
    found = []
    for match in BRIEF_FENCE.finditer(text):
        try:
            value = json.loads(match.group("body"))
        except ValueError:
            continue
        if isinstance(value, dict) and any(shape.issubset(value) for shape in shapes):
            found.append(value)
    return found or None


def brief_item_count(text: str, noun: str) -> int | None:
    lines = re.sub(r"<!--.*?-->", brief_blank, BRIEF_FENCE.sub(brief_blank, text), flags=re.S).splitlines()
    heading = re.compile(rf"^(#{{1,6}})\s*{noun}s?\b", re.I)
    total, found = 0, False
    for start, first in enumerate(lines):
        if not heading.match(first):
            continue
        found = True
        level = len(heading.match(first).group(1))
        items, headed, below = [], 0, False
        for line in lines[start + 1:]:
            sub = re.match(r"^(#{1,6})\s+(.*)", line)
            if sub:
                if len(sub.group(1)) <= level:
                    break
                below = True
                headed += bool(re.match(rf"\W*{noun}\b", sub.group(2), re.I))
            elif not below:
                item = re.match(r"^(\s*)(?:[-*+]|\d+[.)])\s+\S", line)
                if item:
                    items.append(len(item.group(1)))
        total += (items.count(min(items)) if items else 0) + headed
    return total if found else None


def brief_problems(text: str, summary: object, noun: str, cap: int | None) -> list[str]:
    allowed = brief_summary_values(summary)
    problems = [f"line {n}: {token} is not in the summary" for n, token, value in brief_numbers(brief_prose(text)) if value not in allowed]
    if cap is not None:
        count = brief_item_count(text, noun)
        if count is None:
            problems.append(f"no {noun}s section found; the brief template requires one")
        elif count > cap:
            problems.append(f"{noun}s: {count} items, at most {cap} allowed")
    return problems


def brief_check_run(prog: str, brief: str, summary_file: str | None, noun: str, cap: int | None, shapes: tuple, extra: object = None, stricter: object = None) -> int:
    try:
        with open(brief, encoding="utf-8") as handle:
            text = handle.read()
        if summary_file:
            with open(summary_file, encoding="utf-8") as handle:
                summary = json.load(handle)
        else:
            summary = brief_embedded_summary(text, shapes)
    except (OSError, ValueError) as error:
        print(f"{prog}: {error}", file=sys.stderr)
        return 2
    if summary is None:
        print(f"{prog}: {brief} embeds no summary JSON block with the summary's top-level keys; give --summary FILE", file=sys.stderr)
        return 2
    problems = brief_problems(text, [summary, extra], noun, cap)
    if stricter:
        problems = stricter(text, [summary, extra]) + problems
    for problem in problems:
        print(problem)
    if problems:
        print(f"{len(problems)} problems")
        return 1
    print(f"ok, {len(brief_numbers(brief_prose(text)))} numbers, all in the summary")
    return 0


def brief_shown(text: str) -> str:
    text = re.sub(r"<!--.*?-->", brief_blank, BRIEF_FENCE.sub(brief_blank, text), flags=re.S)
    return re.split(r"<!--|^[ \t]*(?:```|~~~)", text, maxsplit=1, flags=re.M)[0]


def brief_proposal_problems(text: str, sources: list) -> list[str]:
    embedded = sources[0]
    shown = f"\n{brief_shown(text)}\n"
    problems = []
    blocks = set()
    for summary in embedded if isinstance(embedded, list) else [embedded]:
        if not isinstance(summary, dict):
            continue
        records = summary.get("proposals", [])
        if not isinstance(records, list):
            problems.append("the summary's proposals is not a list")
            continue
        for number, record in enumerate(records, 1):
            try:
                block = render_proposal(record, summary["inputs"])
                risk = sanitize(record["risk"])
            except (AttributeError, IndexError, KeyError, RecursionError, TypeError, ValueError):
                problems.append(f"proposal {number} in the summary is malformed; paste the output of summary --json again")
                continue
            if f"\n{block}\n" not in shown:
                problems.append(f"the proposal for {risk} is not in the brief as summary --proposals prints it")
            blocks.add(block)
        carried = [record.get("risk") for record in records if isinstance(record, dict)]
        problems += [f"{sanitize(risk)} is proposed and the pasted summary has no proposal for it; paste the output of summary --json again"
                     for risk in proposed_risks(summary) if risk not in carried]
    fit = FITS_LINE[2:].lower()
    if not problems and unstyled(shown).count(fit) != sum(unstyled(block).count(fit) for block in blocks):
        problems.append("the brief states a fit with the CFO's headroom outside the blocks summary --proposals prints")
    return problems


def unstyled(text: str) -> str:
    return re.sub(r"[*_`]", "", text).lower()


def proposed_risks(summary: dict) -> list[str]:
    risks = summary.get("risks")
    return [str(risk.get("risk_id")) for risk in (risks if isinstance(risks, list) else [])
            if isinstance(risk, dict) and risk.get("state") == "proposed"]


def rendered_proposals(brief: str, summary_file: str | None, shapes: tuple) -> list[str]:
    try:
        if summary_file:
            found = [json.loads(Path(summary_file).read_text(encoding="utf-8"))]
        else:
            found = brief_embedded_summary(Path(brief).read_text(encoding="utf-8"), shapes) or []
    except (OSError, ValueError):
        return []
    blocks = []
    for summary in found:
        records = summary.get("proposals") if isinstance(summary, dict) else None
        for record in records if isinstance(records, list) else []:
            with contextlib.suppress(AttributeError, IndexError, KeyError, TypeError, ValueError):
                blocks.append(brief_prose(render_proposal(record, summary["inputs"])))
    return blocks


def cmd_brief_check(args: argparse.Namespace) -> int:
    shapes = (frozenset({"risks", "counts"}),)
    try:
        return brief_check_run("arch.py", args.brief, args.summary, "Risk", None, shapes,
                               extra=rendered_proposals(args.brief, args.summary, shapes), stricter=brief_proposal_problems)
    except RecursionError:
        print("the summary is nested too deeply to check")
        return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="arch.py", description="Work with the Head of Architecture's books.")
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check", help="validate the register")
    check.add_argument("books", metavar="BOOKS")
    check.add_argument("--base", metavar="REF", help="fail if a row of risks.csv at REF was edited or deleted; rows from REF are not re-judged by the rubric")
    check.add_argument("--projects", metavar="FILE", help="also fail a component whose project is not in this projects file")
    check.set_defaults(func=cmd_check)
    summary = sub.add_parser("summary", help="fold the register into states, scores and tiers")
    summary.add_argument("books", metavar="BOOKS")
    form = summary.add_mutually_exclusive_group()
    form.add_argument("--json", action="store_true")
    form.add_argument("--proposals", action="store_true", help="print each proposed risk's options as the markdown block a brief carries verbatim")
    summary.add_argument("--base", metavar="REF", help="refuse books whose rows at REF were edited or deleted; judge rows by the rubric at REF")
    summary.set_defaults(func=cmd_summary)
    survey = sub.add_parser("survey", help="append observations, open risks and add questions from rule-only sensors")
    survey.add_argument("books", metavar="BOOKS")
    survey.add_argument("--projects", metavar="FILE", required=True, help="the projects file, read only")
    survey.add_argument("--owner", metavar="LOGIN", required=True, help="the GitHub login whose clones the activity sensor may read")
    survey.add_argument("--launch-agents", metavar="DIR", help="folder of launchd plists; default HOME/Library/LaunchAgents")
    survey.add_argument("--tasks-dir", metavar="DIR", help="folder of scheduled-task folders; default HOME/.claude/scheduled-tasks")
    survey.add_argument("--home", metavar="DIR", help="home folder for ~ in project paths; default the current user's")
    survey.add_argument("--window-days", metavar="N", type=int, default=30, help="a branch move this recent counts as activity, 1 to 60; default 30")
    survey.add_argument("--sensors", metavar="LIST", help=f"comma-separated sensors to run, from {', '.join(NAMED_SENSORS)}; default {','.join(DEFAULT_SENSORS)}")
    survey.add_argument("--launchd-list", metavar="FILE", help="the text of launchctl list, read as a file; arch.py never runs launchctl; needs the liveness sensor")
    survey.add_argument("--heartbeat", action="store_true", help="add a liveness survey row once per UTC day, so a brief can tell a quiet week from a dead job; needs the liveness sensor")
    survey.add_argument("--context-audit", metavar="SCRIPT", help="the context-audit skill's context_audit.py; runs its due on each active project's clones, the one sensor that starts a process")
    survey.add_argument("--dry-run", action="store_true", help="print the report and write nothing")
    survey.set_defaults(func=cmd_survey)
    risk = sub.add_parser("risk", help="append one row for one event in a risk's life, judged by the same rules as check")
    risk.add_argument("event", choices=EVENTS)
    risk.add_argument("books", metavar="BOOKS")
    risk.add_argument("--id", metavar="A12", help="the risk; required for every event but observe, which takes the next free id")
    risk.add_argument("--component", metavar="NAME", help="observe only; any other event refuses it (exit 2)")
    risk.add_argument("--failure-mode", metavar="NAME", help="observe only, and must be in rubric.csv; any other event refuses it (exit 2)")
    risk.add_argument("--evidence", metavar="TEXT")
    risk.add_argument("--question", metavar="Q7")
    risk.add_argument("--note", metavar="TEXT")
    risk.add_argument("--option", choices=OPTION_KINDS, help="accept only: the option the owner chose; needed when the question has a proposal")
    risk.add_argument("--consequence", metavar="N", help="rescore only, 1 to 4")
    risk.add_argument("--likelihood", metavar="N", help="rescore only, 1 to 4")
    risk.add_argument("--detection", metavar="N", help="rescore only, 1 to 4")
    risk.add_argument("--base", metavar="REF", help="judge as check --base REF does: rows at REF are not re-judged, new rows use the rubric at REF")
    risk.add_argument("--dry-run", action="store_true", help="print the row it would add and write nothing")
    risk.set_defaults(func=cmd_risk)
    entry = sub.add_parser("roadmap-entry", help="add the roadmap entry of an accepted risk's chosen option to a ROADMAP.md")
    entry.add_argument("books", metavar="BOOKS")
    entry.add_argument("--id", metavar="A12", required=True, help="an accepted risk with a proposal and a decision record")
    entry.add_argument("--roadmap", metavar="PATH", required=True, help="the owning repo's ROADMAP.md, the one file this command edits")
    entry.add_argument("--section", metavar="TITLE", help="the # heading to add under, when more than one has the risk's ## tier")
    entry.add_argument("--base", metavar="REF", help="judge the books as check --base REF does")
    entry.add_argument("--dry-run", action="store_true", help="print the entry and write nothing")
    entry.set_defaults(func=cmd_roadmap_entry)
    bc = sub.add_parser("brief-check", help="fail when a number in a brief is not in the summary JSON it embeds, or a proposal there is not in the brief as summary --proposals prints it")
    bc.add_argument("brief", metavar="BRIEF")
    bc.add_argument("--summary", metavar="FILE", help="the summary JSON to check against; by default every fenced JSON block of the brief that has the summary's top-level keys. Skipped: dates, times, week ids, #ids, URLs, code, version labels, numbers of ten digits or more")
    bc.set_defaults(func=cmd_brief_check)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
