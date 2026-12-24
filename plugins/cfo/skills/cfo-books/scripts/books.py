#!/usr/bin/env python3
"""Check the CFO's books (the private repo that holds the ledger, projects, budgets and renewals).

Usage:
    uv run --python 3.12 books.py check BOOKS_DIR [--base REF]
    uv run --python 3.12 books.py append BOOKS_DIR ROWS_CSV
    uv run --python 3.12 books.py summary BOOKS_DIR --month YYYY-MM [--as-of YYYY-MM-DD] [--json]
    uv run --python 3.12 books.py forecast BOOKS_DIR [--month YYYY-MM] [--as-of YYYY-MM-DD] [--runs TIER=PER_WEEK ...] [--json]
    uv run --python 3.12 books.py vercel BOOKS_DIR FOCUS_JSONL [--through YYYY-MM-DD] [--dry-run] [--json]
    uv run --python 3.12 books.py runs BOOKS_DIR REPO_DIR [--run RUN_ID] [--source NAME] [--dry-run] [--json]
    uv run --python 3.12 books.py actions-fetch --since MONDAY --out FILE [--until MONDAY] [--owner LOGIN] [--gh PATH]
    uv run --python 3.12 books.py actions BOOKS_DIR FETCH_JSONL [--through YYYY-MM-DD] [--dry-run] [--json]
    uv run --python 3.12 books.py history BOOKS_DIR --tier N [--roles ROLES] [--json]

`check` prints one `path:line: message` line per problem (path relative to BOOKS_DIR), then
`ok, N rows, 0 problems` or `N problems`. Exit 0 when clean, 1 when there are problems,
2 on bad usage. `append` adds rows to the ledger only if the whole result passes every check.
`summary` reports one month, and only for books that pass the checks. Standard library only;
needs Python 3.10 or later (run it through uv).

Shape: `Books` is loaded once (CSV rows with line numbers, parsed YAML, text of every
tracked file). Each entry in `CHECKS` takes a `Books` and yields `Problem`s. A new check is a
new entry in that registry.
"""
import sys

if sys.version_info < (3, 10):
    sys.stderr.write(
        f"books.py needs Python 3.10 or later (this is {sys.version_info[0]}.{sys.version_info[1]}). "
        "Run it with: uv run --python 3.12 <path to books.py> ...\n")
    raise SystemExit(2)

import argparse
import csv
import io
import json
import math
import os
import random
import re
import shutil
import statistics
import subprocess
import tempfile
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_CEILING, ROUND_HALF_UP, Context, Decimal, Inexact, InvalidOperation, Overflow
from pathlib import Path
from typing import Any

SCHEMA = ("charge_date", "period_start", "period_end", "provider", "service", "charge_type",
          "billed_cost", "currency", "api_equivalent_cost", "project", "status", "source",
          "evidence")
CHARGE_TYPES = frozenset({"subscription", "usage", "prepaid", "adjustment", "usage-equivalent"})
STATUSES = frozenset({"verified", "unknown"})
CURRENCIES = frozenset({"USD"})

LEDGER = "ledger/charges.csv"
RUNS = "ledger/runs.csv"
RUNS_SCHEMA = ("sealed_date", "source", "run_id", "row_type", "tier", "staffing",
               "estimate_usd", "estimate_tokens", "estimate_wall_clock", "budget_usd", "budget_tokens",
               "actual_usd", "actual_tokens", "actual_wall_s", "spend_entries", "estimated_entries", "evidence")
ACTIONS = "ledger/actions.csv"
ACTIONS_SCHEMA = ("period_start", "period_end", "repo", "visibility", "workflow", "runner", "jobs", "minutes",
                  "gross_usd", "included", "source", "evidence")
VISIBILITIES = frozenset({"public", "private"})
RUN_TYPES = frozenset({"run", "adjustment"})
RUN_ID = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}-[a-z0-9]+(-[a-z0-9]+)*\Z")
SOURCE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\Z")
YAML_KEYS = {
    "projects.yaml": ("version", "projects"),
    "budgets.yaml": ("version", "monthly_envelope", "alerts"),
    "renewals.yaml": ("version", "renewals"),
}


@dataclass(frozen=True)
class Problem:
    path: str
    line: int
    message: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.message}"


@dataclass
class Row:
    line: int
    end_line: int
    cells: dict[str, str]


@dataclass
class Books:
    dir: Path
    base: str | None
    header: list[str] | None = None
    rows: list[Row] = field(default_factory=list)
    yaml: dict[str, Any] = field(default_factory=dict)  # file name -> parsed value; absent if load reported it
    ledger_bytes: bytes = b""
    runs_header: list[str] | None = None
    run_rows: list[Row] = field(default_factory=list)
    runs_bytes: bytes = b""
    runs_present: bool = False
    actions_header: list[str] | None = None
    action_rows: list[Row] = field(default_factory=list)
    actions_bytes: bytes = b""
    actions_present: bool = False
    texts: dict[str, str] = field(default_factory=dict)  # relative path -> text of each text file
    load_problems: list[Problem] = field(default_factory=list)


# ---------------------------------------------------------------------------
# YAML subset reader
# ---------------------------------------------------------------------------

class YamlError(Exception):
    def __init__(self, line: int, message: str):
        super().__init__(message)
        self.line = line
        self.message = message


def _strip_comment(s: str) -> str:
    quote = None
    i = 0
    while i < len(s):
        ch = s[i]
        prev = s[i - 1] if i else " "
        if quote:
            if ch == "\\" and quote == '"':
                i += 2
                continue
            if ch == quote:
                quote = None
        elif ch in "\"'" and (prev in " \t[{,"):
            quote = ch
        elif ch == "#" and prev in " \t":
            return s[:i]
        i += 1
    return s


_INT = re.compile(r"[-+]?(0|[1-9]\d*)\Z")  # a leading zero (012) stays a string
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
    """Parse a quoted string at text[start]; return (value, index after the closing quote)."""
    q = text[start]
    out: list[str] = []
    i = start + 1
    while i < len(text):
        ch = text[i]
        if q == '"' and ch == "\\" and i + 1 < len(text):
            esc = {"n": "\n", "t": "\t", '"': '"', "\\": "\\"}.get(text[i + 1])
            if esc is None:
                raise YamlError(n, "unsupported YAML: escape \\" + text[i + 1] + " (only \\n \\t \\\" \\\\ are supported)")
            out.append(esc)
            i += 2
            continue
        if q == "'" and ch == "'" and text[i + 1:i + 2] == "'":
            out.append("'")
            i += 2
            continue
        if ch == q:
            return "".join(out), i + 1
        out.append(ch)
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
        ch = self.s[self.i]
        if ch == "{":
            return self.mapping()
        if ch == "[":
            return self.sequence()
        if ch in "\"'":
            v, self.i = _quoted(self.s, self.i, self.n)
            return v
        if ch in "&*!|>":
            raise YamlError(self.n, "unsupported YAML: anchors, tags and block markers inside flow collections")
        start = self.i
        while self.i < len(self.s) and self.s[self.i] not in ",]}":
            self.i += 1
        return _plain(self.s[start:self.i].strip(), self.n)

    def sequence(self) -> list[Any]:
        self.i += 1
        out: list[Any] = []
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

    def mapping(self) -> dict[str, Any]:
        self.i += 1
        out: dict[str, Any] = {}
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
        v = flow.value()
        flow.ws()
        if flow.i != len(text):
            raise YamlError(n, "unsupported YAML: text after a flow collection")
        return v
    if text[:1] in ("\"", "'"):
        v, end = _quoted(text, 0, n)
        if text[end:].strip():
            raise YamlError(n, "unsupported YAML: text after a quoted string")
        return v
    if text[:1] in ("&", "*", "!", "|", ">", "@", "`", "%"):
        raise YamlError(n, "unsupported YAML: anchors, aliases, tags or block scalars here")
    return _plain(text, n)


def _split_key(text: str) -> tuple[str, str] | None:
    """Split `key: rest` (rest may be empty). None when the text is not a mapping entry."""
    if text[:1] in ("\"", "'"):
        try:
            key, end = _quoted(text, 0, 0)
        except YamlError:
            return None
        after = text[end:]
        if after.startswith(":") and (len(after) == 1 or after[1] == " "):
            return key, after[1:].strip()
        return None
    m = re.search(r":(?: |\Z)", text)
    if not m or m.start() == 0:
        return None
    return text[:m.start()].strip(), text[m.end():].strip()


def _is_seq(text: str) -> bool:
    return text == "-" or text.startswith("- ")


class _Yaml:
    def __init__(self, text: str):
        self.raw = text.splitlines()
        self.entries: list[tuple[int, int, str]] = []  # (line number, indent, stripped content)
        for n, line in enumerate(self.raw, 1):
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
            n, _, _ = self.entries[self.pos]
            raise YamlError(n, "unsupported YAML: unexpected indentation")
        return value

    def node(self, indent: int) -> Any:
        return self.seq(indent) if _is_seq(self.entries[self.pos][2]) else self.map(indent)

    def peek_deeper(self, indent: int) -> bool:
        return self.pos < len(self.entries) and self.entries[self.pos][1] > indent

    def map(self, indent: int) -> dict[str, Any]:
        out: dict[str, Any] = {}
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
            if rest in (">", ">-", "|", "|-"):
                out[key] = self.block_scalar(n, indent, rest)
            elif rest == "":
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

    def seq(self, indent: int) -> list[Any]:
        out: list[Any] = []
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
                if rest == "" or rest in (">", ">-", "|", "|-") or self.peek_deeper(indent):
                    raise YamlError(n, "unsupported YAML: multi-line mapping inside a list item")
                out.append({key: _inline(rest, n)})
            else:
                out.append(_inline(item, n))
        self.reject_leftover(indent)
        return out

    def reject_leftover(self, indent: int) -> None:
        if self.pos < len(self.entries):
            n, ind, text = self.entries[self.pos]
            if ind > indent:
                raise YamlError(n, "unsupported YAML: unexpected indentation")
            if ind == indent:
                raise YamlError(n, "unsupported YAML: list item and mapping key at the same level")

    def block_scalar(self, n: int, key_indent: int, style: str) -> str:
        content: list[str] = []
        first_indent = None
        last = n
        blank_seen = False
        for j in range(n, len(self.raw)):  # raw index j is line j + 1
            line = self.raw[j]
            if line.strip() == "":
                blank_seen = True
                continue
            indent = len(line) - len(line.lstrip(" "))
            if indent <= key_indent:
                break
            if blank_seen:
                raise YamlError(n, "unsupported YAML: blank line inside a block scalar")
            if first_indent is None:
                first_indent = indent
            elif indent != first_indent:
                raise YamlError(n, "unsupported YAML: block scalar lines must share one indentation")
            content.append(line.strip())
            last = j + 1
        while self.pos < len(self.entries) and self.entries[self.pos][0] <= last:
            self.pos += 1
        text = (" " if style.startswith(">") else "\n").join(content)
        return text if style.endswith("-") else text + "\n"


def parse_yaml(text: str) -> Any:
    """Parse the YAML subset the books use. Raises YamlError with a line number otherwise."""
    return _Yaml(text).parse()


# ---------------------------------------------------------------------------
# Loading (the boundary: parse once, checks trust the result)
# ---------------------------------------------------------------------------

def _git(books_dir: Path, *args: str) -> "subprocess.CompletedProcess[bytes]":
    return subprocess.run(["git", "-C", str(books_dir)] + list(args), capture_output=True)


def _text_files(books_dir: Path) -> tuple[list[str], list[Problem]]:
    rels: list[str] = []
    problems: list[Problem] = []
    try:
        inside = _git(books_dir, "rev-parse", "--is-inside-work-tree")
    except OSError:
        inside = None
    if inside is not None and inside.returncode == 0:
        out = _git(books_dir, "ls-files", "--cached", "--others", "--exclude-standard", "-z")
        if out.returncode == 0:
            rels = [p for p in out.stdout.decode("utf-8", "replace").split("\0") if p]
        else:
            problems.append(Problem(".", 1, "git ls-files failed, so the scan of tracked files did not run: "
                                    + out.stderr.decode("utf-8", "replace").strip()[:200]))
    else:
        for p in sorted(books_dir.rglob("*")):
            if ".git" in p.relative_to(books_dir).parts or not p.is_file():
                continue
            rels.append(p.relative_to(books_dir).as_posix())
    return sorted(set(rels)), problems


def _decode(data: bytes) -> str | None:
    """Text of a file, or None when it is binary. UTF-16 and UTF-8 files with a BOM are text."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", "replace")
    if b"\0" in data[:8192]:
        return None
    return data.decode("utf-8-sig", "replace")


def _read(books_dir: Path, rel: str) -> tuple[str | None, bytes, Problem | None]:
    """(text, raw bytes, problem). Exactly one of text and problem is set."""
    try:
        data = (books_dir / rel).read_bytes()
    except FileNotFoundError:
        return None, b"", Problem(rel, 1, "missing file")
    except OSError as e:
        return None, b"", Problem(rel, 1, f"unreadable file ({e.strerror or type(e).__name__})")
    if _is_audit_session(rel):
        return "", data, None  # see _is_audit_session
    text = _decode(data)
    if text is None:
        return None, data, Problem(rel, 1, "binary file; the books hold text only")
    return text, data, None


def _read_table(books: Books, rel: str, schema: tuple[str, ...], text: str) -> tuple[list[str] | None, list[Row]]:
    header: list[str] | None = None
    rows: list[Row] = []
    reader = csv.reader(io.StringIO(text, newline=""))
    while True:
        before = reader.line_num
        try:
            record = next(reader)
        except StopIteration:
            break
        except csv.Error as e:
            books.load_problems.append(Problem(rel, before + 1, f"unreadable CSV: {e}"))
            break
        start, end = before + 1, reader.line_num
        if header is None:
            header = record
        elif end != start:
            books.load_problems.append(
                Problem(rel, start, "row spans more than one line (embedded newline or unclosed quote)"))
        elif len(record) != len(schema):
            books.load_problems.append(
                Problem(rel, start, f"row has {len(record)} columns, expected {len(schema)}"))
        else:
            rows.append(Row(start, end, dict(zip(schema, record))))
    return header, rows


def _load_book(books: Books, rel: str, schema: tuple[str, ...],
               override: bytes | None) -> tuple[list[str] | None, list[Row], bytes, bool]:
    """(header, rows, bytes, present) of an optional book, from disk or from `override`."""
    if override is None:
        if not (books.dir / rel).exists():
            return None, [], b"", False
        text, data, problem = _read(books.dir, rel)
    else:
        data = override
        text = _decode(override)
        problem = Problem(rel, 1, "binary file; the books hold text only") if text is None else None
        if text is not None:
            books.texts[rel] = text
    if problem:
        books.load_problems.append(problem)
        return None, [], data, True
    header, rows = _read_table(books, rel, schema, text)
    return header, rows, data, True


def load(books_dir: Path, base: str | None = None, ledger_override: bytes | None = None,
         runs_override: bytes | None = None, actions_override: bytes | None = None) -> Books:
    """Load the books. The overrides replace a book's bytes, so a candidate can be checked in
    memory before anything is written."""
    books = Books(dir=books_dir, base=base)
    rels, problems = _text_files(books_dir)
    books.load_problems.extend(problems)
    for rel in rels:
        if not (books_dir / rel).is_file():
            continue  # listed by git but deleted from disk
        text, _, problem = _read(books_dir, rel)
        if problem:
            books.load_problems.append(problem)
        else:
            books.texts[rel] = text

    if ledger_override is None:
        ledger, books.ledger_bytes, problem = _read(books_dir, LEDGER)
    else:
        books.ledger_bytes = ledger_override
        ledger = _decode(ledger_override)
        problem = Problem(LEDGER, 1, "binary file; the books hold text only") if ledger is None else None
        if ledger is not None:
            books.texts[LEDGER] = ledger
    if problem:
        books.load_problems.append(problem)
    else:
        books.header, books.rows = _read_table(books, LEDGER, SCHEMA, ledger)

    books.runs_header, books.run_rows, books.runs_bytes, books.runs_present = _load_book(books, RUNS, RUNS_SCHEMA, runs_override)
    books.actions_header, books.action_rows, books.actions_bytes, books.actions_present = _load_book(
        books, ACTIONS, ACTIONS_SCHEMA, actions_override)

    for name in YAML_KEYS:
        text, _, problem = _read(books_dir, name)
        if problem:
            books.load_problems.append(problem)
            continue
        try:
            doc = parse_yaml(text)
        except YamlError as e:
            msg = e.message if e.message.startswith("unsupported YAML") else f"unsupported YAML: {e.message}"
            books.load_problems.append(Problem(name, e.line, msg))
            continue
        if doc is None:
            books.load_problems.append(Problem(name, 1, "empty file"))
            continue
        books.yaml[name] = doc  # only files that parsed to something are here
    return books


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------

Check = Callable[[Books], Iterable[Problem]]


def check_load(books: Books) -> Iterator[Problem]:
    yield from books.load_problems


def check_header(books: Books) -> Iterator[Problem]:
    if books.header is not None and tuple(books.header) != SCHEMA:
        yield Problem(LEDGER, 1, "header does not match the schema: expected " + ",".join(SCHEMA))
    if books.runs_present and books.runs_header is None and RUNS in books.texts:
        yield Problem(RUNS, 1, "empty file; it needs the header " + ",".join(RUNS_SCHEMA))
    if books.runs_header is not None and tuple(books.runs_header) != RUNS_SCHEMA:
        yield Problem(RUNS, 1, "header does not match the schema: expected " + ",".join(RUNS_SCHEMA))
    if books.actions_present and books.actions_header is None and ACTIONS in books.texts:
        yield Problem(ACTIONS, 1, "empty file; it needs the header " + ",".join(ACTIONS_SCHEMA))
    if books.actions_header is not None and tuple(books.actions_header) != ACTIONS_SCHEMA:
        yield Problem(ACTIONS, 1, "header does not match the schema: expected " + ",".join(ACTIONS_SCHEMA))


def _is_date(s: str) -> bool:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return False
    try:
        date.fromisoformat(s)
    except ValueError:
        return False
    return True


def _decimal(s: str) -> bool:
    try:
        return Decimal(s).is_finite()
    except InvalidOperation:
        return False


def project_keys(books: Books) -> frozenset:
    """Project names; empty when projects.yaml is unusable, so the project rule never switches off."""
    doc = books.yaml.get("projects.yaml")
    if isinstance(doc, dict) and isinstance(doc.get("projects"), dict):
        return frozenset(doc["projects"])
    return frozenset()


def check_rows(books: Books) -> Iterator[Problem]:
    if books.header is None or tuple(books.header) != SCHEMA:
        return
    projects = project_keys(books)
    for row in books.rows:
        c, n = row.cells, row.line

        def bad(msg: str) -> Problem:
            return Problem(LEDGER, n, msg)

        if not _is_date(c["charge_date"]):
            yield bad("charge_date is not a YYYY-MM-DD date")
        if not _is_date(c["period_start"]):
            yield bad("period_start is required and must be a YYYY-MM-DD date")
        if c["period_end"] and not _is_date(c["period_end"]):
            yield bad("period_end is not empty and not a YYYY-MM-DD date")
        if _is_date(c["period_start"]) and _is_date(c["period_end"]) and c["period_start"] > c["period_end"]:
            yield bad("period_start is after period_end")
        for col, known in (("charge_type", CHARGE_TYPES), ("status", STATUSES), ("currency", CURRENCIES)):
            if c[col] not in known:
                yield bad(f"{col} '{c[col]}' is not one of: {', '.join(sorted(known))}")
        if c["status"] == "unknown" and c["billed_cost"] != "":
            yield bad("billed_cost must be empty when status is unknown")
        elif c["status"] == "verified" and c["billed_cost"] == "":
            yield bad("billed_cost is empty but status is not unknown")
        if c["billed_cost"] != "" and not _decimal(c["billed_cost"]):
            yield bad("billed_cost is not a decimal number")
        if c["api_equivalent_cost"] != "" and not _decimal(c["api_equivalent_cost"]):
            yield bad("api_equivalent_cost is not empty and not a decimal number")
        if not c["evidence"].strip():
            yield bad("evidence is empty")
        if c["project"] != "unassigned" and c["project"] not in projects:
            yield bad(f"project '{c['project']}' is not a key in projects.yaml and not 'unassigned'")


_COUNT = re.compile(r"(0|[1-9]\d*)\Z")
_SIGNED_COUNT = re.compile(r"-?(0|[1-9]\d*)\Z")
RUN_ONLY = ("tier", "staffing", "estimate_usd", "estimate_tokens", "estimate_wall_clock", "budget_usd",
            "budget_tokens", "actual_wall_s", "spend_entries", "estimated_entries")


def check_runs(books: Books) -> Iterator[Problem]:
    """ledger/runs.csv: one `run` row per sealed agent-ledger run, and `adjustment` rows that correct one."""
    if books.runs_header is None or tuple(books.runs_header) != RUNS_SCHEMA:
        return
    runs: set[tuple[str, str]] = set()
    for row in books.run_rows:
        c, n = row.cells, row.line

        def bad(msg: str) -> Problem:
            return Problem(RUNS, n, msg)

        if not _is_date(c["sealed_date"]):
            yield bad("sealed_date is not a YYYY-MM-DD date")
        if not SOURCE.match(c["source"]):
            yield bad("source must be a repo name (letters, digits, '.', '_', '-')")
        if not RUN_ID.match(c["run_id"]):
            yield bad("run_id is not an agent-ledger run id like 2026-01-05-demo")
        if not c["evidence"].strip():
            yield bad("evidence is empty")
        key = (c["source"], c["run_id"])
        if c["row_type"] == "run":
            if key in runs:
                yield bad(f"run {c['source']}:{c['run_id']} is already booked; correct it with an adjustment row")
            runs.add(key)
            if c["tier"] not in ("", "1", "2", "3"):
                yield bad("tier is not empty, 1, 2 or 3")
            for col in ("estimate_usd", "budget_usd", "actual_usd"):
                if c[col] != "" and not (_decimal(c[col]) and not c[col].startswith("-")):
                    yield bad(f"{col} is not empty and not a non-negative decimal number")
            for col in ("estimate_tokens", "budget_tokens", "actual_tokens", "actual_wall_s"):
                if c[col] != "" and not _COUNT.match(c[col]):
                    yield bad(f"{col} is not empty and not a whole number")
            for col in ("spend_entries", "estimated_entries"):
                if not _COUNT.match(c[col]):
                    yield bad(f"{col} is not a whole number")
            if (_COUNT.match(c["spend_entries"]) and _COUNT.match(c["estimated_entries"])
                    and int(c["estimated_entries"]) > int(c["spend_entries"])):
                yield bad("estimated_entries is more than spend_entries")
        elif c["row_type"] == "adjustment":
            if key not in runs:
                yield bad(f"adjustment for {c['source']}:{c['run_id']}, which has no run row above it")
            if not _decimal(c["actual_usd"]):
                yield bad("an adjustment needs actual_usd, the change in dollars (negative lowers the run)")
            if c["actual_tokens"] != "" and not _SIGNED_COUNT.match(c["actual_tokens"]):
                yield bad("actual_tokens is not empty and not a whole number")
            filled = [col for col in RUN_ONLY if c[col] != ""]
            if filled:
                yield bad("an adjustment changes only actual_usd and actual_tokens; empty " + ", ".join(filled))
        else:
            yield bad(f"row_type '{c['row_type']}' is not one of: {', '.join(sorted(RUN_TYPES))}")


ACTIONS_EVIDENCE = re.compile(r"gh-actions:(\d{4}-W\d{2}):fetched-(\d{4}-\d{2}-\d{2})\Z")
SELF_HOSTED = "self-hosted:"
UNPRICED = "unpriced:"


def _iso_week(day: date) -> str:
    iso = day.isocalendar()
    return f"{iso[0]}-W{iso[1]:02d}"


def check_actions(books: Books) -> Iterator[Problem]:
    """ledger/actions.csv: one row per (segment, repo, workflow, runner), a segment being an ISO week
    clipped at the month boundary."""
    if books.actions_header is None or tuple(books.actions_header) != ACTIONS_SCHEMA:
        return
    seen: set[tuple[str, str, str, str]] = set()
    for row in books.action_rows:
        c, n = row.cells, row.line

        def bad(msg: str) -> Problem:
            return Problem(ACTIONS, n, msg)

        start_ok, end_ok = _is_date(c["period_start"]), _is_date(c["period_end"])
        if not start_ok:
            yield bad("period_start is not a YYYY-MM-DD date")
        if not end_ok:
            yield bad("period_end is not a YYYY-MM-DD date")
        if start_ok and end_ok:
            start, end = date.fromisoformat(c["period_start"]), date.fromisoformat(c["period_end"])
            if end < start:
                yield bad("period_start is after period_end")
            elif (start.year, start.month) != (end.year, end.month):
                yield bad("the period crosses a month boundary; split it at the 1st")
            elif _iso_week(start) != _iso_week(end):
                yield bad("the period crosses an ISO week boundary; one row covers one week")
        if c["visibility"] not in VISIBILITIES:
            yield bad(f"visibility '{c['visibility']}' is not one of: {', '.join(sorted(VISIBILITIES))}")
        if c["included"] not in ("yes", "no"):
            yield bad(f"included '{c['included']}' is not yes or no")
        for col in ("jobs", "minutes"):
            if not _COUNT.match(c[col]):
                yield bad(f"{col} is not a whole number")
        if c["gross_usd"] == "":
            if not c["runner"].startswith(UNPRICED):
                yield bad("gross_usd is empty; only an unpriced runner has no dollar figure")
        elif not (_decimal(c["gross_usd"]) and not c["gross_usd"].startswith("-")):
            yield bad("gross_usd is not empty and not a non-negative decimal number")
        if not c["source"].strip():
            yield bad("source is empty")
        evidence = ACTIONS_EVIDENCE.match(c["evidence"])
        if not evidence or not _is_date(evidence.group(2)):
            yield bad("evidence is not gh-actions:YYYY-Www:fetched-YYYY-MM-DD")
        elif start_ok and evidence.group(1) != _iso_week(date.fromisoformat(c["period_start"])):
            yield bad(f"evidence week {evidence.group(1)} is not the week of period_start")
        key = (c["period_start"], c["repo"], c["workflow"], c["runner"])
        if key in seen:
            yield bad("a row for this period, repo, workflow and runner is already booked")
        seen.add(key)


def check_yaml(books: Books) -> Iterator[Problem]:
    for name, keys in YAML_KEYS.items():
        if name not in books.yaml:
            continue  # load already reported it
        doc = books.yaml[name]
        if not isinstance(doc, dict):
            yield Problem(name, 1, "top level must be a mapping")
            continue
        for key in keys:
            if key not in doc:
                yield Problem(name, 1, f"missing top-level key '{key}'")
    doc = books.yaml.get("projects.yaml")
    if isinstance(doc, dict) and "projects" in doc and not isinstance(doc["projects"], dict):
        yield Problem("projects.yaml", 1, "'projects' must be a mapping of project names")
    elif isinstance(doc, dict) and "projects" in doc:
        for name, entry in doc["projects"].items():
            paths = entry.get("paths") if isinstance(entry, dict) else None
            if paths is not None and not (isinstance(paths, list) and all(isinstance(p, str) and p for p in paths)):
                yield Problem("projects.yaml", 1, f"project '{name}': 'paths' must be a list of directory paths")
    doc = books.yaml.get("budgets.yaml")
    if isinstance(doc, dict) and "api_equivalent_cap" in doc:
        for message in _cap_problems(doc["api_equivalent_cap"]):
            yield Problem("budgets.yaml", 1, f"api_equivalent_cap: {message}")
    if isinstance(doc, dict) and "actions_included" in doc:
        included = doc["actions_included"]
        messages = ["must be a mapping with usd and basis"] if not isinstance(included, dict) else list(_usd_problems(included.get("usd")))
        for message in messages:
            yield Problem("budgets.yaml", 1, f"actions_included: {message}")


CAP_STATUSES = ("proposed", "confirmed")
CAP_MAX_USD = 1000000000


def _usd_problems(value: Any) -> Iterator[str]:
    usd = _yaml_decimal(value)
    if usd is None or not usd.is_finite() or not 0 < usd < CAP_MAX_USD or usd != _q(usd):
        yield f"'usd' must be a dollar amount above 0 and under {CAP_MAX_USD:,}, in whole cents, like 400"


def _cap_problems(cap: Any) -> Iterator[str]:
    if not isinstance(cap, dict):
        yield "must be a mapping with usd, status, proposed_on and basis, like monthly_envelope"
        return
    yield from _usd_problems(cap.get("usd"))
    if cap.get("status") not in CAP_STATUSES:
        yield f"'status' must be {' or '.join(CAP_STATUSES)}"
    for key in ("proposed_on", "confirmed_on"):
        if (key in cap or key == "proposed_on") and not _is_date(str(cap.get(key))):
            yield f"'{key}' must be a YYYY-MM-DD date"
    if not (isinstance(cap.get("basis"), str) and cap["basis"].strip()):
        yield "'basis' must say where the figure came from"


def _luhn(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


# Separators allowed between digit groups: space, dot, hyphen, no-break space, Unicode hyphens and dashes.
_SEP = "[ .\\- ‐-―]"
_CARD_RUN = re.compile(r"(?<!\d)\d{13,19}(?!\d)")
_CARD_4444 = re.compile(r"(?<!\d)\d{4}{S}\d{4}{S}\d{4}{S}\d{4}(?:{S}\d{1,3})?(?!\d)".replace("{S}", _SEP))
_CARD_465 = re.compile(r"(?<!\d)\d{4}{S}\d{6}{S}\d{5}(?!\d)".replace("{S}", _SEP))
_ACCOUNT_RUN = re.compile(r"(?<![\d.])\d{12}(?!\d)")
_ACCOUNT_GROUPED = re.compile(r"(?<!\d)(?<!\d[ -])\d{4}([ -])\d{4}\1\d{4}(?!\d|[ -]\d{4})")
_SECRETS = [
    ("Anthropic API key", re.compile(r"(?<![A-Za-z0-9])sk-ant-[A-Za-z0-9_-]{20,}")),
    ("API key (sk-)", re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{20,}")),
    ("Stripe key", re.compile(r"(?<![A-Za-z0-9])sk_(?:live|test)_[A-Za-z0-9]{20,}")),
    ("AWS access key ID", re.compile(r"(?<![A-Za-z0-9])A(?:KIA|SIA)[A-Z0-9]{16}(?![A-Za-z0-9])")),
    ("GitHub token", re.compile(r"(?<![A-Za-z0-9_])gh[pousr]_[A-Za-z0-9]{36,}")),
    ("GitHub fine-grained token", re.compile(r"(?<![A-Za-z0-9_])github_pat_[A-Za-z0-9_]{22,}")),
    ("Slack token", re.compile(r"(?<![A-Za-z0-9])xox[abeprs]-[A-Za-z0-9-]{10,}")),
    ("Google API key", re.compile(r"(?<![A-Za-z0-9_-])AIza[A-Za-z0-9_-]{35}(?![A-Za-z0-9_-])")),
]


# A git SHA or sha256 (hex with at least one letter) often holds a 12-digit run; it is not an account ID.
# Only files under HASH_DIR, agent-ledger's run records, may carry them: elsewhere a hash-shaped
# token could hide a real account ID fused to hex.
HASH_DIR = ".audit/"


def _is_audit_session(rel: str) -> bool:
    """An agent-ledger session archive, .audit/runs/<run>/sessions/<id>.jsonl.gz. The books check
    skips these: they are gzip, agent-ledger's own `ledger scan` (the ledger-verify CI check) scans
    them for secrets, and a transcript quotes hashes and test fixtures that the ID rules here flag."""
    return bool(re.fullmatch(r"\.audit/runs/[^/]+/sessions/[^/]+\.jsonl\.gz", rel))
_HEX_HASH = re.compile(r"(?<![0-9A-Za-z])(?=(?:[0-9]*[a-f]){8})[0-9a-f]{40}(?:[0-9a-f]{24})?(?![0-9A-Za-z])")
# (?=...{8}): a real hash has about 15 (SHA-1) or 24 (sha256) letters; an ID fused to a few hex letters is kept


def _account_ids(text: str, hashes_ok: bool = False) -> bool:
    if hashes_ok:
        text = _HEX_HASH.sub(" ", text)
    if _ACCOUNT_RUN.search(text):
        return True
    for m in _ACCOUNT_GROUPED.finditer(text):
        start = m.start()
        if start > 0 and text[start - 1] == "#":
            # "#1234-5678-9012" is a receipt number unless the text just before says account
            if not re.search(r"account|acct", text[max(0, start - 21):start - 1], re.I):
                continue
        return True
    return False


def scan_line(text: str, account_text: str | None = None, hashes_ok: bool = False) -> list[str]:
    """Return what kinds of forbidden content `text` holds. `account_text` is the part of the
    line the 12-digit rule applies to (default: all of it). `hashes_ok` skips hex hashes in the
    account and card scans. Never returns the matched text."""
    found: list[str] = []
    unhashed = _HEX_HASH.sub(" ", text) if hashes_ok else text
    for pat in (_CARD_RUN, _CARD_4444, _CARD_465):
        for m in pat.finditer(unhashed):
            digits = re.sub(r"\D", "", m.group(0))
            # a 4-4-4-4 group may be followed by a CVV, expiry or amount: try the first 16 digits too
            for candidate in ([digits[:16], digits] if pat is _CARD_4444 else [digits]):
                if 13 <= len(candidate) <= 19 and _luhn(candidate):
                    msg = f"looks like a card number (Luhn-valid, {len(candidate)} digits)"
                    if msg not in found:
                        found.append(msg)
                    break
    if _account_ids(text if account_text is None else account_text, hashes_ok):
        found.append("looks like a 12-digit cloud account ID")
    for label, pat in _SECRETS:
        if pat.search(text):
            found.append(f"looks like a secret ({label} shape)")
    # sk-ant- keys also match the plain sk- rule; keep the specific one
    if any("Anthropic" in f for f in found):
        found = [f for f in found if "(sk-)" not in f]
    return found


def _ledger_account_text(line: str) -> str | None:
    """For a ledger line that parses as a row, the line without its evidence cell."""
    try:
        cells = next(csv.reader([line]))
    except (csv.Error, StopIteration):
        return None
    return ",".join(cells[:-1]) if len(cells) == len(SCHEMA) else None


COMMITTED_FIX = "if it is already committed, tell the user, because history needs cleaning"


def forbidden_fix(kind: str, rel: str) -> str:
    fix = f"remove it from the file; {COMMITTED_FIX}"
    if "account ID" in kind and rel == LEDGER:
        fix += "; a 12-digit receipt or invoice number belongs in the evidence column, which this rule skips"
    return fix


def check_forbidden(books: Books) -> Iterator[Problem]:
    rows_by_line = {r.line: r for r in books.rows}
    for rel, text in books.texts.items():
        for kind in scan_line(rel):
            yield Problem(rel, 1, f"forbidden content in file name: {kind}; rename the file; {COMMITTED_FIX}")
        for n, line in enumerate(text.split("\n"), 1):
            account_text = None
            if rel == LEDGER and n in rows_by_line:
                cells = rows_by_line[n].cells
                account_text = ",".join(v for k, v in cells.items() if k != "evidence")
            for kind in scan_line(line, account_text, rel.startswith(HASH_DIR)):
                yield Problem(rel, n, f"forbidden content: {kind}; {forbidden_fix(kind, rel)}")


def _base_problem(books: Books) -> Problem | None:
    ref = books.base
    try:
        if _git(books.dir, "rev-parse", "--verify", "--quiet", ref + "^{commit}").returncode != 0:
            return Problem(LEDGER, 1, f"cannot check against {ref}: not a commit here (is this a git repo, and is the ref fetched?)")
    except OSError as e:
        return Problem(LEDGER, 1, f"cannot check against {ref}: git could not run ({e})")
    return None


def _lines(data: bytes) -> list[bytes]:
    parts = data.split(b"\n")
    if parts and parts[-1] == b"":
        parts.pop()
    return parts


def check_append_only(books: Books) -> Iterator[Problem]:
    ref = books.base
    if ref is None:
        return
    problem = _base_problem(books)
    if problem:
        yield problem
        return
    for rel, data in ((LEDGER, books.ledger_bytes), (RUNS, books.runs_bytes), (ACTIONS, books.actions_bytes)):
        listed = _git(books.dir, "ls-tree", "--name-only", ref, "--", rel)
        if listed.returncode != 0:
            yield Problem(rel, 1, f"cannot check against {ref}: git ls-tree failed")
            continue
        if not listed.stdout.strip():
            continue
        shown = _git(books.dir, "show", f"{ref}:./{rel}")
        if shown.returncode != 0:
            yield Problem(rel, 1, f"cannot check against {ref}: git show failed")
            continue
        old, new = _lines(shown.stdout), _lines(data)
        for i, line in enumerate(old):
            fix = f"restore the header as it is at {ref}" if i == 0 else f"restore the line as it is at {ref} and add an adjustment row instead"
            if i >= len(new):
                yield Problem(rel, i + 1, f"removed since {ref}: {fix}")
            elif new[i] != line:
                yield Problem(rel, i + 1, f"changed since {ref}: {fix}")


_HUNK = re.compile(r"^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def check_history(books: Books) -> Iterator[Problem]:
    """Scan every line added in base..HEAD, so a secret committed and then removed still fails."""
    ref = books.base
    if ref is None:
        return
    problem = _base_problem(books)
    if problem:
        yield problem
        return
    log = _git(books.dir, "-c", "core.quotepath=off", "log", "-p", "-U0", "--no-color",
               "--format=commit:%H", f"{ref}..HEAD", "--")
    if log.returncode != 0:
        yield Problem(LEDGER, 1, f"cannot scan history since {ref}: git log failed")
        return
    sha, path, new_line, old_left, new_left = "", "", 0, 0, 0
    for raw in log.stdout.decode("utf-8", "replace").split("\n"):
        if old_left or new_left:
            if raw.startswith("+"):
                new_left -= 1
                account_text = _ledger_account_text(raw[1:]) if path == LEDGER else None
                for kind in scan_line(raw[1:], account_text, path.startswith(HASH_DIR)):
                    yield Problem(path, new_line, f"forbidden content in commit {sha[:7]}: {kind}; history needs cleaning; tell the user, and push or merge nothing more until it is cleaned")
                new_line += 1
                continue
            if raw.startswith("-"):
                old_left -= 1
                continue
            if raw.startswith("\\"):
                continue
        if raw.startswith("commit:"):
            sha = raw[len("commit:"):]
        elif raw.startswith("+++ "):
            path = raw[6:] if raw.startswith("+++ b/") else ""
        elif raw.startswith("Binary files "):
            m = re.search(r" and b/(.*) differ$", raw)
            if m and not _is_audit_session(m.group(1)):
                yield Problem(m.group(1), 1, f"binary file changed in commit {sha[:7]}; the books hold text only")
        else:
            m = _HUNK.match(raw)
            if m:
                old_left = int(m.group(1)) if m.group(1) is not None else 1
                new_line = int(m.group(2))
                new_left = int(m.group(3)) if m.group(3) is not None else 1
    yield from _history_names(books, ref)


def _history_names(books: Books, ref: str) -> Iterator[Problem]:
    log = _git(books.dir, "-c", "core.quotepath=off", "log", "--format=commit:%H", "--name-only", f"{ref}..HEAD", "--")
    if log.returncode != 0:
        yield Problem(LEDGER, 1, f"cannot scan history since {ref}: git log failed")
        return
    sha, seen = "", set(books.texts)
    for name in log.stdout.decode("utf-8", "replace").split("\n"):
        if name.startswith("commit:"):
            sha = name[len("commit:"):]
            continue
        if not name or name in seen or _is_audit_session(name):
            continue
        seen.add(name)
        for kind in scan_line(name, None, name.startswith(HASH_DIR)):
            yield Problem(name, 1, f"forbidden content in a file name in commit {sha[:7]}: {kind}; history needs cleaning; tell the user, and push or merge nothing more until it is cleaned")


QUESTIONS = "questions.md"
_QUESTION = re.compile(r"- \*\*Q(\d+) \((\d{4}-\d{2}-\d{2})\) [^*]*[^*\s]\.\*\*(?: |$)")
_ANSWERED = re.compile(r"\*\*Answered (\d{4}-\d{2}-\d{2}):\*\*")


def _valid_date(text: str) -> bool:
    try:
        date.fromisoformat(text)
    except ValueError:
        return False
    return True


def check_questions(books: Books) -> Iterator[Problem]:
    text = books.texts.get(QUESTIONS)
    if text is None:
        yield Problem(QUESTIONS, 1, "missing; the CFO keeps its open and answered questions here")
        return
    lines = text.splitlines()
    headings = {ln.strip(): n for n, ln in enumerate(lines, 1) if ln.startswith("## ")}
    for name in ("## Open", "## Answered"):
        if name not in headings:
            yield Problem(QUESTIONS, 1, f"missing heading '{name}'")
    section: str | None = None
    seen: dict[str, int] = {}
    bullets: list[tuple[int, str, str]] = []  # (line, section, text incl. continuation lines)
    for n, ln in enumerate(lines, 1):
        if ln.startswith("## "):
            section = ln.strip()[3:]
        elif ln.startswith("- **Q"):
            bullets.append((n, section or "", ln))
        elif bullets and ln.startswith((" ", "\t")) and ln.strip():
            first = bullets[-1]
            bullets[-1] = (first[0], first[1], first[2] + " " + ln.strip())
    for n, sec, bullet in bullets:
        m = _QUESTION.match(bullet)
        if not m:
            yield Problem(QUESTIONS, n, "question must start '- **Q<n> (YYYY-MM-DD) <title>.**' then the question text")
            continue
        if not _valid_date(m.group(2)):
            yield Problem(QUESTIONS, n, f"{m.group(2)} is not a real date")
        qid = "Q" + m.group(1)
        if qid in seen:
            yield Problem(QUESTIONS, n, f"{qid} is already used on line {seen[qid]}; ids are unique across Open and Answered")
        else:
            seen[qid] = n
        if sec == "Answered":
            a = _ANSWERED.search(bullet)
            if not a:
                yield Problem(QUESTIONS, n, f"{qid} is under Answered but has no '**Answered YYYY-MM-DD:**'")
            elif not _valid_date(a.group(1)):
                yield Problem(QUESTIONS, n, f"{a.group(1)} is not a real date")
        elif sec != "Open":
            yield Problem(QUESTIONS, n, f"{qid} is not under '## Open' or '## Answered'")


CHECKS: tuple[tuple[str, Check], ...] = (
    ("load", check_load),
    ("header", check_header),
    ("rows", check_rows),
    ("runs", check_runs),
    ("actions", check_actions),
    ("yaml", check_yaml),
    ("forbidden", check_forbidden),
    ("append-only", check_append_only),
    ("history", check_history),
    ("questions", check_questions),
)


@dataclass(frozen=True)
class Warn:
    """Worth reading, never a failure: `check` still exits 0."""
    path: str
    line: int
    message: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: warning: {self.message}"


PRICING_MAX_AGE_DAYS = 90
PRICING_REL = "scripts/pricing.json"


def warn_pricing_age(books: Books, today: date) -> Iterator[Warn]:
    try:
        text = PRICING_FILE.read_text()
        as_of = json.loads(text)["as_of"]
        if not _is_date(as_of):
            raise ValueError("as_of is not a YYYY-MM-DD date")
    except (OSError, ValueError, KeyError, TypeError) as e:
        yield Warn(PRICING_REL, 1, f"cannot read the pricing date ({type(e).__name__}); API-equivalent costs may be stale")
        return
    age = (today - date.fromisoformat(as_of)).days
    if age > PRICING_MAX_AGE_DAYS:
        line = next((i for i, ln in enumerate(text.split("\n"), 1) if '"as_of"' in ln), 1)
        yield Warn(PRICING_REL, line, f"pricing is from {as_of}, {age} days old (limit {PRICING_MAX_AGE_DAYS});"
                   " check the source URL and update the table")


WarnCheck = Callable[[Books, date], Iterable[Warn]]
WARNINGS: tuple[tuple[str, WarnCheck], ...] = (
    ("pricing-age", warn_pricing_age),
)


def run_warnings(books: Books, today: date) -> list[Warn]:
    return sorted({w for _, check in WARNINGS for w in check(books, today)},
                  key=lambda w: (w.path, w.line, w.message))


def run_checks(books: Books) -> list[Problem]:
    problems = [p for _, check in CHECKS for p in check(books)]
    return sorted(set(problems), key=lambda p: (p.path, p.line, p.message))

# ---------------------------------------------------------------------------
# append
# ---------------------------------------------------------------------------

class UsageError(Exception):
    pass


def _read_new_rows(path: Path, schema: tuple[str, ...] = SCHEMA) -> list[dict[str, str]]:
    """Rows of ROWS_CSV as full `schema` dicts; columns not in the file stay empty."""
    try:
        text = path.read_bytes().decode("utf-8-sig")
    except (OSError, UnicodeDecodeError) as e:
        raise UsageError(f"cannot read {path}: {getattr(e, 'strerror', None) or type(e).__name__}")
    reader = csv.reader(io.StringIO(text, newline=""))
    try:
        header = next(reader, None)
        if header is None:
            raise UsageError(f"{path} is empty; it needs a header row with at least 'evidence'")
        header = [h.strip() for h in header]
        unknown = [h for h in header if h not in schema]
        if unknown:
            raise UsageError("unknown column(s) in the rows file: " + ", ".join(repr(h) for h in unknown)
                             + "; allowed: " + ", ".join(schema))
        if len(set(header)) != len(header):
            raise UsageError("duplicate column in the rows file header")
        if "evidence" not in header:
            raise UsageError("the rows file needs an 'evidence' column")
        out: list[dict[str, str]] = []
        for record in reader:
            if not record:
                continue
            if len(record) != len(header):
                raise UsageError(f"{path} line {reader.line_num}: {len(record)} values, header has {len(header)}")
            cells = {k: "" for k in schema}
            cells.update(zip(header, record))
            cells["evidence"] = cells["evidence"].strip()
            out.append(cells)
    except csv.Error as e:
        raise UsageError(f"unreadable CSV in {path}: {e}")
    return out


def _write_atomic(path: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".charges-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if path.exists():
            shutil.copymode(str(path), tmp)
        os.replace(tmp, str(path))
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _evidence_key(cells: dict[str, str]) -> tuple[str, ...]:
    return (cells["evidence"].strip(),)


def _action_key(cells: dict[str, str]) -> tuple[str, ...]:
    return (cells["period_start"], cells["repo"], cells["workflow"], cells["runner"])


# A book's columns, the Books fields that hold it, the keyword that overrides its bytes on load, and
# what makes an incoming row a repeat. A week of Actions rows shares one evidence, so only the key
# (period, repo, workflow, runner) tells them apart.
BOOK_SHAPES: dict[str, tuple[tuple[str, ...], str, str, Callable[[dict[str, str]], tuple[str, ...]]]] = {
    LEDGER: (SCHEMA, "rows", "ledger_override", _evidence_key),
    RUNS: (RUNS_SCHEMA, "run_rows", "runs_override", _evidence_key),
    ACTIONS: (ACTIONS_SCHEMA, "action_rows", "actions_override", _action_key),
}


def append_cells(books_dir: Path, incoming: list[dict[str, str]],
                 write: bool = True, book: str = LEDGER) -> tuple[int, list[dict[str, str]], int]:
    """The one path that adds rows to a book (ledger/charges.csv, or ledger/runs.csv or
    ledger/actions.csv with `book=RUNS` or `book=ACTIONS`): skip rows already there, run the full
    check on the books as they would be after the append, then write atomically. Returns (exit code,
    rows added or that would be added, rows skipped). Prints the problems and "refused" itself.
    `write=False` runs every step except the write."""
    schema, rows_field, override_kw, key = BOOK_SHAPES[book]
    books = load(books_dir)
    before = run_checks(books)  # the books must be clean before and after
    if before:
        for p in before:
            print(p)
        print("refused, ledger unchanged")
        return 1, [], 0

    seen = {key(r.cells) for r in getattr(books, rows_field)}
    fresh: list[dict[str, str]] = []
    skipped = 0
    for cells in incoming:
        if key(cells) in seen:
            skipped += 1
        else:
            seen.add(key(cells))
            fresh.append(cells)
    if not fresh:
        return 0, [], skipped

    old = {LEDGER: books.ledger_bytes, RUNS: books.runs_bytes, ACTIONS: books.actions_bytes}[book]
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    if book != LEDGER and not old:
        writer.writerow(schema)
    for cells in fresh:
        writer.writerow([cells[k] for k in schema])
    candidate = old + (b"" if not old or old.endswith(b"\n") else b"\n") + buf.getvalue().encode("utf-8")

    problems = run_checks(load(books_dir, **{override_kw: candidate}))
    if problems:
        for p in problems:
            print(p)
        print("refused, ledger unchanged")
        return 1, [], skipped
    if write:
        _write_atomic(books_dir / book, candidate)
    return 0, fresh, skipped


def cmd_append(args: argparse.Namespace) -> int:
    books_dir = Path(args.books_dir)
    if not books_dir.is_dir():
        print(f"books.py: not a directory: {args.books_dir}", file=sys.stderr)
        return 2
    book = {"charges": LEDGER, "runs": RUNS, "actions": ACTIONS}[args.book]
    try:
        incoming = _read_new_rows(Path(args.rows_csv), BOOK_SHAPES[book][0])
    except UsageError as e:
        print(f"books.py: {e}", file=sys.stderr)
        return 2
    code, fresh, skipped = append_cells(books_dir, incoming, book=book)
    if code == 0:
        already = {LEDGER: "evidence already in the ledger", RUNS: "evidence already in ledger/runs.csv",
                   ACTIONS: "row already in ledger/actions.csv"}[book]
        print(f"added {len(fresh)}, skipped {skipped} ({already})")
    return code


# ---------------------------------------------------------------------------
# summary
# ---------------------------------------------------------------------------

CENT = Decimal("0.01")
MONTH_DAYS = Decimal("30.4375")
RENEWAL_WINDOW_DAYS = 30


def _q(d: Decimal) -> Decimal:
    q = d.quantize(CENT, rounding=ROUND_HALF_UP)
    return Decimal("0.00") if q == 0 else q  # no "-0.00"


def _m(d: Decimal) -> str:
    return str(_q(d))


def _yaml_decimal(v: Any) -> Decimal | None:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return Decimal(str(v))
    if isinstance(v, str) and _decimal(v.strip()):
        return Decimal(v.strip())
    return None


def _add(totals: dict[str, Decimal], key: str, amount: Decimal) -> None:
    totals[key] = totals.get(key, Decimal(0)) + amount


def _money_map(totals: dict[str, Decimal]) -> dict[str, str]:
    return {k: _m(totals[k]) for k in sorted(totals)}


def _month_bounds(month: str) -> tuple[date, date]:
    start = date(int(month[:4]), int(month[5:7]), 1)
    nxt = date(start.year + (start.month == 12), start.month % 12 + 1, 1)
    return start, nxt - timedelta(days=1)


def _envelope(books: Books, spent: Decimal) -> dict[str, Any] | None:
    budgets = books.yaml.get("budgets.yaml")
    env = budgets.get("monthly_envelope") if isinstance(budgets, dict) else None
    usd = _yaml_decimal(env.get("usd")) if isinstance(env, dict) else None
    if usd is None:
        return None
    alerts = budgets.get("alerts")
    warn = alerts.get("envelope_warning_pct") if isinstance(alerts, dict) else None
    warn = warn if isinstance(warn, (int, float)) and not isinstance(warn, bool) else None
    pct = spent / usd * 100 if usd > 0 else None
    return {
        "usd": _m(usd), "status": env.get("status"), "spent": _m(spent),
        "pct": None if pct is None else str(pct.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)),
        "warning_pct": warn,
        "over_warning": bool(pct is not None and warn is not None and pct > Decimal(str(warn))),
        "over_envelope": spent > usd,
    }


def _monthly_equivalent(books: Books, first: date, last: date) -> dict[str, Any]:
    """Run-rate for the month. A subscription renewed in the month has two rows covering it;
    only the latest row per (provider, service) counts, so a monthly plan is not counted twice."""
    latest: dict[tuple[str, str], Row] = {}
    for r in books.rows:
        c = r.cells
        if c["charge_type"] != "subscription" or c["status"] != "verified":
            continue
        start = date.fromisoformat(c["period_start"])
        end = date.fromisoformat(c["period_end"]) if c["period_end"] else None
        if start > last or (end is not None and end < first):
            continue
        key = (c["provider"], c["service"])
        rank = (c["period_start"], r.line)
        if key not in latest or rank > (latest[key].cells["period_start"], latest[key].line):
            latest[key] = r
    total = Decimal(0)
    lines: list[dict[str, Any]] = []
    for key in sorted(latest):
        c = latest[key].cells
        cost = Decimal(c["billed_cost"])
        months = 1
        if c["period_end"]:
            days = (date.fromisoformat(c["period_end"]) - date.fromisoformat(c["period_start"])).days + 1
            months = max(1, int((Decimal(days) / MONTH_DAYS).quantize(Decimal(1), rounding=ROUND_HALF_UP)))
        monthly = cost / months
        total += monthly
        if months >= 2:
            lines.append({"provider": c["provider"], "service": c["service"], "billed_cost": _m(cost),
                          "period_start": c["period_start"], "period_end": c["period_end"],
                          "months": months, "monthly": _m(monthly)})
    return {"total": _m(total), "lines": lines}


def _renewals(books: Books, as_of: date) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    doc = books.yaml.get("renewals.yaml")
    entries = doc.get("renewals") if isinstance(doc, dict) else None
    due: list[tuple[date, dict[str, Any]]] = []
    undated: list[dict[str, Any]] = []
    for e in entries if isinstance(entries, list) else []:
        if not isinstance(e, dict):
            continue
        nxt = e.get("next")
        if not (isinstance(nxt, str) and _is_date(nxt)):  # null, or a value we cannot read as a date
            undated.append({"vendor": e.get("vendor"), "plan": e.get("plan")})
            continue
        days = (date.fromisoformat(nxt) - as_of).days
        if 0 <= days <= RENEWAL_WINDOW_DAYS:
            amount = _yaml_decimal(e.get("amount_usd"))
            due.append((date.fromisoformat(nxt), {
                "vendor": e.get("vendor"), "plan": e.get("plan"),
                "amount_usd": None if amount is None else _m(amount),
                "cadence": e.get("cadence"), "next": nxt, "days": days}))
    due.sort(key=lambda t: t[0])
    return [d for _, d in due], undated


# Evidence written by `claude-code`; the week sorts as text because it is zero-padded.
CLAUDE_CODE_EVIDENCE = re.compile(r"claude-code:(\d{4}-W\d{2}):")


def summarize(books: Books, month: str, as_of: date) -> dict[str, Any]:
    first, last = _month_bounds(month)
    cash_total = Decimal(0)
    by_provider: dict[str, Decimal] = {}
    by_project: dict[str, Decimal] = {}
    api_total = Decimal(0)
    api_by_project: dict[str, Decimal] = {}
    cash_rows = 0
    unknown: list[dict[str, Any]] = []
    latest_cc_week: str | None = None
    for r in books.rows:
        c = r.cells
        cc = CLAUDE_CODE_EVIDENCE.match(c["evidence"])
        if cc and (latest_cc_week is None or cc.group(1) > latest_cc_week):
            latest_cc_week = cc.group(1)
        in_month = c["charge_date"].startswith(month)
        if c["status"] == "unknown":
            unknown.append({"line": r.line, "charge_date": c["charge_date"], "provider": c["provider"],
                            "service": c["service"], "evidence": c["evidence"]})
        elif in_month and c["status"] == "verified" and c["charge_type"] != "usage-equivalent":
            amount = Decimal(c["billed_cost"])
            cash_total += amount
            cash_rows += 1
            _add(by_provider, c["provider"], amount)
            _add(by_project, c["project"], amount)
        if in_month and c["api_equivalent_cost"] != "":
            api = Decimal(c["api_equivalent_cost"])
            api_total += api
            _add(api_by_project, c["project"], api)
    renewals, undated = _renewals(books, as_of)
    return {
        "month": month, "as_of": as_of.isoformat(), "currency": "USD",
        "cash": {"total": _m(cash_total), "by_provider": _money_map(by_provider),
                 "by_project": _money_map(by_project), "rows": cash_rows},
        "envelope": _envelope(books, cash_total),
        "monthly_equivalent": _monthly_equivalent(books, first, last),
        "renewals": renewals,
        "renewals_undated": undated,
        "unknown": unknown,
        "api_equivalent": {"total": _m(api_total), "by_project": _money_map(api_by_project),
                           "claude_code_latest_week": latest_cc_week},
        "runs": _runs_summary(books, month),
        "actions": _actions_summary(books, month),
    }


@dataclass(frozen=True)
class RunRecord:
    """One `run` row of ledger/runs.csv with its adjustment rows applied. Money is API-equivalent, never cash."""
    source: str
    run_id: str
    sealed_date: str
    tier: int | None
    staffing: str
    estimate_usd: Decimal | None
    actual_usd: Decimal | None
    estimate_tokens: int | None
    actual_tokens: int | None
    spend_entries: int
    estimated_entries: int
    adjustments: int
    line: int


def run_records(books: Books) -> list[RunRecord]:
    adjust: dict[tuple[str, str], list[Row]] = {}
    for r in books.run_rows:
        if r.cells["row_type"] == "adjustment":
            adjust.setdefault((r.cells["source"], r.cells["run_id"]), []).append(r)
    out: list[RunRecord] = []
    for r in books.run_rows:
        c = r.cells
        if c["row_type"] != "run":
            continue
        adj = adjust.get((c["source"], c["run_id"]), [])
        actual = None if c["actual_usd"] == "" and not adj else (
            Decimal(c["actual_usd"] or 0) + sum((Decimal(a.cells["actual_usd"]) for a in adj), Decimal(0)))
        tokens = None if c["actual_tokens"] == "" and not any(a.cells["actual_tokens"] for a in adj) else (
            int(c["actual_tokens"] or 0) + sum(int(a.cells["actual_tokens"] or 0) for a in adj))
        out.append(RunRecord(
            source=c["source"], run_id=c["run_id"], sealed_date=c["sealed_date"],
            tier=int(c["tier"]) if c["tier"] else None, staffing=c["staffing"],
            estimate_usd=Decimal(c["estimate_usd"]) if c["estimate_usd"] else None, actual_usd=actual,
            estimate_tokens=int(c["estimate_tokens"]) if c["estimate_tokens"] else None, actual_tokens=tokens,
            spend_entries=int(c["spend_entries"]), estimated_entries=int(c["estimated_entries"]),
            adjustments=len(adj), line=r.line))
    return out


def _runs_summary(books: Books, month: str) -> dict[str, Any]:
    """Runs sealed in the month, each actual with its adjustments applied. API-equivalent, never cash."""
    rows: list[dict[str, Any]] = []
    actual_total, cmp_est, cmp_act, compared = Decimal(0), Decimal(0), Decimal(0), 0
    for rec in run_records(books):
        if not rec.sealed_date.startswith(month):
            continue
        if rec.actual_usd is not None:
            actual_total += rec.actual_usd
            if rec.estimate_usd is not None:
                compared += 1
                cmp_est += rec.estimate_usd
                cmp_act += rec.actual_usd
        rows.append({"source": rec.source, "run_id": rec.run_id, "sealed_date": rec.sealed_date,
                     "tier": rec.tier,
                     "estimate_usd": None if rec.estimate_usd is None else str(rec.estimate_usd),
                     "actual_usd": None if rec.actual_usd is None else _m(rec.actual_usd),
                     "estimate_tokens": rec.estimate_tokens,
                     "actual_tokens": rec.actual_tokens, "spend_entries": rec.spend_entries,
                     "estimated_entries": rec.estimated_entries, "adjustments": rec.adjustments, "line": rec.line})
    return {"count": len(rows), "actual_total": _m(actual_total),
            "compared": {"runs": compared, "estimate": _m(cmp_est), "actual": _m(cmp_act)}, "rows": rows}


def _pct(part: Decimal, whole: Decimal) -> str:
    return str((part / whole * 100).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def _actions_included(books: Books) -> Decimal | None:
    budgets = books.yaml.get("budgets.yaml")
    block = budgets.get("actions_included") if isinstance(budgets, dict) else None
    return _yaml_decimal(block.get("usd")) if isinstance(block, dict) else None


def _actions_summary(books: Books, month: str) -> dict[str, Any] | None:
    """GitHub Actions for the month: minutes, gross metered dollars, and the share of the plan's included
    usage used. Gross is what GitHub meters at list rates; included usage is spent by hosted private rows only."""
    if not books.action_rows:
        return None
    first, last = _month_bounds(month)
    latest = max(m.group(1) for r in books.action_rows if (m := ACTIONS_EVIDENCE.match(r.cells["evidence"])))
    rows = [r.cells for r in books.action_rows if r.cells["period_start"].startswith(month)]
    days: set[date] = set()
    for c in rows:
        start, end = date.fromisoformat(c["period_start"]), date.fromisoformat(c["period_end"])
        days.update(start + timedelta(days=i) for i in range((end - start).days + 1))
    through = max((date.fromisoformat(c["period_end"]) for c in rows), default=None)
    covered = len(days)

    def gross(c: dict[str, str]) -> Decimal:
        return Decimal(c["gross_usd"] or 0)

    def hosted(c: dict[str, str]) -> bool:
        return not c["runner"].startswith(SELF_HOSTED)

    def mins(chosen: Iterable[dict[str, str]]) -> int:
        return sum(int(c["minutes"]) for c in chosen)

    used = sum((gross(c) for c in rows if c["included"] == "yes"), Decimal(0))
    minutes = {"total": mins(rows), "included": mins(c for c in rows if c["included"] == "yes"),
               "public": mins(c for c in rows if hosted(c) and c["visibility"] == "public"),
               "self_hosted": mins(c for c in rows if not hosted(c))}
    included = None
    usd = _actions_included(books)
    if usd is not None and through is not None:
        projected = used + used * (last - through).days / covered  # used / covered is the daily rate
        used_up = used >= usd
        runs_out = None
        if used > 0 and not used_up:
            day = through + timedelta(days=int(((usd - used) * covered / used).to_integral_value(rounding=ROUND_CEILING)))
            runs_out = day.isoformat() if day <= last else None
        included = {"usd": _m(usd), "used": _m(used), "pct": _pct(used, usd), "projected": _m(projected),
                    "projected_pct": _pct(projected, usd), "used_up": used_up,
                    "on_course_to_run_out": used_up or projected > usd, "runs_out_on": runs_out}

    repos: dict[str, dict[str, Any]] = {}
    workflows: dict[tuple[str, str, str], dict[str, Any]] = {}
    for c in rows:
        if c["repo"] == "-":
            continue
        repo = repos.setdefault(c["repo"], {"visibility": c["visibility"], "minutes": 0, "gross": Decimal(0)})
        repo["minutes"] += int(c["minutes"])
        repo["gross"] += gross(c)
        flow = workflows.setdefault((c["repo"], c["workflow"], c["runner"]), {"minutes": 0, "gross": Decimal(0)})
        flow["minutes"] += int(c["minutes"])
        flow["gross"] = None if c["gross_usd"] == "" else flow["gross"] + gross(c)
    by_repo = [{"repo": name, "visibility": v["visibility"], "minutes": v["minutes"], "gross": _m(v["gross"])}
               for name, v in sorted(repos.items(), key=lambda kv: (-kv[1]["gross"], kv[0]))]
    ordered = sorted(workflows.items(), key=lambda kv: (kv[1]["gross"] is None, -(kv[1]["gross"] or 0), -kv[1]["minutes"], kv[0]))
    return {
        "latest_week": latest, "through": None if through is None else through.isoformat(),
        "covered_days": covered, "partial_month": through is None or covered != (through - first).days + 1,
        "minutes": minutes,
        "gross": {"total": _m(sum((gross(c) for c in rows if hosted(c)), Decimal(0))), "included": _m(used)},
        "unpriced_minutes": mins(c for c in rows if c["runner"].startswith(UNPRICED)),
        "included": included,
        "by_repo": by_repo,
        "by_workflow": [{"repo": r, "workflow": w, "runner": n, "minutes": v["minutes"],
                         "gross": None if v["gross"] is None else _m(v["gross"])}
                        for (r, w, n), v in ordered],
    }


HISTORY_MIN_RUNS = 5


def _role_set(staffing: str) -> tuple[str, ...]:
    return tuple(sorted({part.split()[0] for part in staffing.split(";") if part.strip()}))


def _history(books: Books, tier: int, roles: tuple[str, ...] | None, typical: Decimal | None = None) -> dict[str, Any]:
    comparable = sorted((r for r in run_records(books)
                         if r.tier == tier and r.estimate_usd and r.actual_usd is not None),
                        key=lambda r: (r.sealed_date, r.run_id))
    chosen, fallback = comparable, None
    if roles is not None:
        narrowed = [r for r in comparable if _role_set(r.staffing) == roles]
        if len(narrowed) >= HISTORY_MIN_RUNS:
            chosen = narrowed
        else:
            fallback = (f"fell back to tier {tier}: {len(narrowed)} runs have the role set {','.join(roles)},"
                        f" {HISTORY_MIN_RUNS} are needed")
    ratios = [(r.actual_usd / r.estimate_usd).quantize(CENT, rounding=ROUND_HALF_UP) for r in chosen]
    exact = [r.actual_usd / r.estimate_usd for r in chosen]
    out: dict[str, Any] = {
        "tier": tier, "roles": None if roles is None else list(roles),
        "scope": "roles" if chosen is not comparable else "tier", "fallback": fallback,
        "count": len(chosen), "enough": len(chosen) >= HISTORY_MIN_RUNS,
        "median_ratio": None, "lowest_ratio": None, "highest_ratio": None, "median_actual_usd": None, "typical_usd": None, "high_usd": None,
        "runs": [{"run_id": r.run_id, "sealed_date": r.sealed_date, "estimate_usd": _m(r.estimate_usd),
                  "actual_usd": _m(r.actual_usd), "ratio": str(ratio)}
                 for r, ratio in zip(chosen, ratios)]}
    if chosen:
        median_actual = statistics.median([r.actual_usd for r in chosen])
        base = median_actual if typical is None else typical
        out.update(median_ratio=str(_q(statistics.median(exact))), lowest_ratio=str(min(ratios)),
                   highest_ratio=str(max(ratios)), median_actual_usd=_m(median_actual),
                   typical_usd=_m(base), high_usd=_m(base * max(ratios)))
    return out


def _usd_arg(text: str) -> str:
    if not (_decimal(text) and not text.startswith("-")):
        raise argparse.ArgumentTypeError(f"must be a dollar amount like 36.00, got {text!r}")
    return text


def render_history(h: dict[str, Any]) -> str:
    if not h["enough"]:
        return f"history: {h['count']} run{'' if h['count'] == 1 else 's'}, too few to calibrate"
    out = [h["fallback"]] if h["fallback"] else []
    out.extend(f"  {r['run_id']} (sealed {r['sealed_date']}): estimate ${r['estimate_usd']},"
               f" actual ${r['actual_usd']}, ratio {r['ratio']}" for r in h["runs"])
    out.append(f"Past tier {h['tier']} runs cost {h['median_ratio']} times their estimate,"
               f" from {h['lowest_ratio']} to {h['highest_ratio']}, over {h['count']} runs")
    out.append(f"median actual ${h['median_actual_usd']} per run")
    out.append(f"typical ${h['typical_usd']}, high ${h['high_usd']} (typical times the highest ratio {h['highest_ratio']})")
    return "\n".join(out)


def cmd_history(args: argparse.Namespace) -> int:
    books_dir = Path(args.books_dir)
    if not books_dir.is_dir():
        print(f"books.py: not a directory: {args.books_dir}", file=sys.stderr)
        return 2
    roles = None if args.roles is None else tuple(sorted({r.strip() for r in args.roles.split(",") if r.strip()}))
    books = load(books_dir)
    problems = run_checks(books)
    if problems:
        for p in problems:
            print(p)
        print(f"{len(problems)} problems; no history from unchecked books")
        return 1
    result = _history(books, args.tier, roles, None if args.typical is None else Decimal(args.typical))
    print(json.dumps(result, indent=2) if args.json else render_history(result))
    return 0


def render_summary(s: dict[str, Any]) -> str:
    out: list[str] = []
    cash = s["cash"]
    out.append(f"Cash for {s['month']}: ${cash['total']} ({cash['rows']} verified rows)")
    out.append("  By provider:")
    out.extend(f"    {k}: ${v}" for k, v in cash["by_provider"].items())
    out.append("  By project:")
    out.extend(f"    {k}: ${v}" for k, v in cash["by_project"].items())
    out.append("")
    e = s["envelope"]
    if e is None:
        out.append("Envelope: none set in budgets.yaml")
    else:
        pct = "n/a" if e["pct"] is None else e["pct"] + "%"
        warn = "no warning level set" if e["warning_pct"] is None else f"warning at {e['warning_pct']}%"
        flags = (", OVER WARNING" if e["over_warning"] else "") + (", OVER ENVELOPE" if e["over_envelope"] else "")
        out.append(f"Envelope: ${e['spent']} of ${e['usd']} ({pct}), {warn}, status {e['status']}{flags}")
    out.append("")
    me = s["monthly_equivalent"]
    out.append(f"Monthly equivalent (run-rate): ${me['total']} a month")
    for ln in me["lines"]:
        out.append(f"  {ln['provider']} {ln['service']}: ${ln['billed_cost']} over {ln['months']} months"
                   f" = ${ln['monthly']} a month ({ln['period_start']} to {ln['period_end']})")
    out.append("")
    out.append(f"Renewals in the next {RENEWAL_WINDOW_DAYS} days (as of {s['as_of']}):")
    if not s["renewals"]:
        out.append("  none")
    for r in s["renewals"]:
        amount = "unknown amount" if r["amount_usd"] is None else f"${r['amount_usd']}"
        out.append(f"  {r['next']} (in {r['days']} days): {r['vendor']} {r['plan']}, {amount}, {r['cadence']}")
    for r in s["renewals_undated"]:
        out.append(f"  no date: {r['vendor']} {r['plan']}")
    out.append("")
    out.append("Unknown amounts (open until resolved):")
    if not s["unknown"]:
        out.append("  none")
    for u in s["unknown"]:
        out.append(f"  ledger line {u['line']}: {u['charge_date']} {u['provider']} {u['service']} ({u['evidence']})")
    out.append("")
    api = s["api_equivalent"]
    out.append(f"API-equivalent for {s['month']} (not cash): ${api['total']}")
    out.extend(f"  {k}: ${v}" for k, v in api["by_project"].items())
    out.append(f"  latest Claude Code week in the ledger: {api['claude_code_latest_week'] or 'none'}")
    out.append("")
    runs = s["runs"]
    out.append(f"Agent runs sealed in {s['month']} (API-equivalent, not cash, not in the totals above):"
               f" {runs['count']} runs, ${runs['actual_total']} actual")
    cmp = runs["compared"]
    if cmp["runs"]:
        out.append(f"  runs with an estimate: {cmp['runs']}, estimated ${cmp['estimate']}, actual ${cmp['actual']}")
    for r in runs["rows"]:
        est = f"${r['estimate_usd']}" if r["estimate_usd"] else "no estimate"
        act = f"${r['actual_usd']}" if r["actual_usd"] else "no actual"
        adj = f", {r['adjustments']} adjustment{'s' * (r['adjustments'] != 1)}" if r["adjustments"] else ""
        out.append(f"  {r['source']} {r['run_id']}: estimate {est}, actual {act}"
                   f" ({r['spend_entries']} spend entries, {r['estimated_entries']} estimated{adj})")
    out.append("")
    out.extend(render_actions(s["actions"], s["month"]))
    return "\n".join(out)


def render_actions(a: dict[str, Any] | None, month: str) -> list[str]:
    if a is None:
        return ["GitHub Actions: no usage booked"]
    m = a["minutes"]
    span = "no week booked in this month" if a["through"] is None else (
        f"through {a['through']}, {a['covered_days']} days covered" + (", partial month" if a["partial_month"] else ""))
    out = [f"GitHub Actions for {month} (gross metered dollars, not cash): {span}",
           f"  Minutes: {m['total']} total, {m['included']} against included usage, {m['public']} in public repos,"
           f" {m['self_hosted']} on self-hosted runners, {a['unpriced_minutes']} unpriced",
           f"  Gross: ${a['gross']['total']} on hosted runners, ${a['gross']['included']} against included usage"]
    i = a["included"]
    if i is not None:
        out.append(f"  Included usage: ${i['used']} of ${i['usd']} ({i['pct']}%), projected ${i['projected']} ({i['projected_pct']}%) by month end")
        out.append("  " + ("Included usage is used up" if i["used_up"] else
                           f"On course to run out on {i['runs_out_on']}" if i["on_course_to_run_out"] else
                           "Not on course to run out"))
    out.append("  By repo:")
    out.extend(f"    {r['repo']} ({r['visibility']}): {r['minutes']} min, ${r['gross']}" for r in a["by_repo"])
    out.append("  By workflow:")
    out.extend(f"    {w['repo']} {w['workflow']} on {w['runner']}: {w['minutes']} min, "
               + ("unpriced" if w["gross"] is None else f"${w['gross']}") for w in a["by_workflow"][:10])
    if len(a["by_workflow"]) > 10:
        out.append(f"    and {len(a['by_workflow']) - 10} more in --json")
    return out


def _open_books(args: argparse.Namespace) -> tuple[Books, str, date] | int:
    books_dir = Path(args.books_dir)
    if not books_dir.is_dir():
        print(f"books.py: not a directory: {args.books_dir}", file=sys.stderr)
        return 2
    if args.month is not None and not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", args.month):
        print(f"books.py: --month must look like 2026-10, got {args.month!r}", file=sys.stderr)
        return 2
    if args.as_of is None:
        as_of = date.today()
    elif _is_date(args.as_of):
        as_of = date.fromisoformat(args.as_of)
    else:
        print(f"books.py: --as-of must look like 2026-10-31, got {args.as_of!r}", file=sys.stderr)
        return 2
    books = load(books_dir)
    problems = run_checks(books)
    if problems:
        for p in problems:
            print(p)
        print(f"{len(problems)} problems; no {args.command} from unchecked books")
        return 1
    return books, args.month or as_of.strftime("%Y-%m"), as_of


def cmd_summary(args: argparse.Namespace) -> int:
    opened = _open_books(args)
    if isinstance(opened, int):
        return opened
    books, month, as_of = opened
    result = summarize(books, month, as_of)
    print(json.dumps(result, indent=2) if args.json else render_summary(result))
    return 0


FORECAST_TIERS = (1, 2, 3)
FORECAST_WINDOW_DAYS = 28
WEEKS_IN_WINDOW = Decimal(FORECAST_WINDOW_DAYS // 7)
WEEKS_PER_MONTH = Decimal(52) / Decimal(12)


def _rate(d: Decimal) -> str:
    return format(d.normalize(), "f")


def forecast(books: Books, month: str, as_of: date, extra: dict[int, Decimal], seed: int | None = None) -> dict[str, Any]:
    first, _ = _month_bounds(month)
    records = run_records(books)
    in_month = [r for r in records if r.sealed_date.startswith(month)]
    renewals, _ = _renewals(books, as_of)
    window_start = as_of - timedelta(days=FORECAST_WINDOW_DAYS)
    tiers: list[dict[str, Any]] = []
    samples: dict[int, list[Decimal]] = {}
    for tier in FORECAST_TIERS:
        mine = [r for r in records if r.tier == tier]
        recent = [r for r in mine if window_start < date.fromisoformat(r.sealed_date) <= as_of]
        priced = [r.actual_usd for r in mine if r.actual_usd is not None]
        observed = Decimal(len(recent)) / WEEKS_IN_WINDOW
        asked = observed + extra.get(tier, Decimal(0))
        samples[tier] = sorted(priced)
        median = statistics.median(priced) if priced else None
        tiers.append({
            "tier": tier, "runs_in_window": len(recent), "observed_per_week": _rate(observed),
            "extra_per_week": _rate(extra.get(tier, Decimal(0))), "asked_per_week": _rate(asked),
            "runs_priced": len(priced),
            "median_actual": None if median is None else _m(median),
            "monthly": None if median is None else _m(asked * median * WEEKS_PER_MONTH),
        })
    api_equivalent: dict[str, Any] = {"tiers": tiers}
    if seed is not None:
        api_equivalent["ranges"] = _ranges(books, tiers, samples, seed)
    return {
        "month": month, "as_of": as_of.isoformat(), "currency": "USD",
        "window_days": FORECAST_WINDOW_DAYS,
        "cash": {"monthly_equivalent": _monthly_equivalent(books, first, _month_bounds(month)[1])["total"],
                 "renewals": renewals,
                 "runs_sealed_in_month": len(in_month),
                 "billed_entries": sum(r.spend_entries - r.estimated_entries for r in in_month)},
        "api_equivalent": api_equivalent,
    }


RANGE_MIN_RUNS = 10
RANGE_DRAWS = 10000
RANGE_SEED = 0
RANGE_MAX_RUNS_A_MONTH = 1000


def _nearest_rank(ordered: list[Any], pct: int) -> tuple[Any, int]:
    rank = (pct * len(ordered) + 99) // 100
    return ordered[rank - 1], rank


def _month_draw(rng: random.Random, units: list[int], runs_a_month: Decimal) -> int:
    whole = int(runs_a_month)
    count = whole + (rng.random() < float(runs_a_month - whole))
    return sum(rng.choices(units, k=count))


def _api_cap(books: Books) -> dict[str, Any] | None:
    budgets = books.yaml.get("budgets.yaml")
    cap = budgets.get("api_equivalent_cap") if isinstance(budgets, dict) else None
    usd = _yaml_decimal(cap.get("usd")) if isinstance(cap, dict) else None
    return None if usd is None else {"usd": usd, "status": cap.get("status")}


def _ranges(books: Books, tiers: list[dict[str, Any]], samples: dict[int, list[Decimal]], seed: int) -> dict[str, Any]:
    rng = random.Random(seed)
    places = max((-d.as_tuple().exponent for sample in samples.values() for d in sample), default=0)
    unit = Decimal(1).scaleb(-max(places, 0))
    totals = [0] * RANGE_DRAWS
    calibrated, point = 0, Decimal(0)
    for t in tiers:
        sample = samples[t["tier"]]
        if len(sample) < RANGE_MIN_RUNS:
            t["range"] = None
            if t["monthly"] is not None:
                point += Decimal(t["monthly"])
            continue
        calibrated += 1
        runs_a_month = Decimal(t["asked_per_week"]) * WEEKS_PER_MONTH
        if runs_a_month > RANGE_MAX_RUNS_A_MONTH:
            raise UsageError(f"--ranges draws at most {RANGE_MAX_RUNS_A_MONTH:,} runs a month per tier;"
                             f" tier {t['tier']} asks {t['asked_per_week']} a week, {runs_a_month:.0f} a month")
        units = [int(d / unit) for d in sample]
        draws = [_month_draw(rng, units, runs_a_month) for _ in range(RANGE_DRAWS)]
        totals = [a + b for a, b in zip(totals, draws)]
        draws.sort()
        per_run_p90, rank = _nearest_rank(sample, 90)
        t["range"] = {"p50": _m(_nearest_rank(draws, 50)[0] * unit), "p90": _m(_nearest_rank(draws, 90)[0] * unit),
                      "per_run_p90": _m(per_run_p90), "per_run_p90_rank": rank}
    cap = _api_cap(books)
    out: dict[str, Any] = {"draws": RANGE_DRAWS, "seed": seed, "min_runs": RANGE_MIN_RUNS,
                           "point_added_usd": _m(point), "cap": None}
    if cap is not None:
        over = None
        if calibrated:
            hits = sum(1 for total in totals if total * unit + point > cap["usd"])
            over = str((Decimal(hits) * 100 / RANGE_DRAWS).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))
        out["cap"] = {"usd": _m(cap["usd"]), "status": cap["status"], "chance_over_pct": over}
    return out


def _runs(n: int) -> str:
    return f"{n} run" if n == 1 else f"{n} runs"


def render_forecast(f: dict[str, Any]) -> str:
    cash = f["cash"]
    out = [f"Cash for {f['month']} (stage 1, from the ledger; agent runs add to it only through billed spend entries):",
           f"  monthly equivalent (run-rate): ${cash['monthly_equivalent']} a month",
           f"  renewals in the next {RENEWAL_WINDOW_DAYS} days (as of {f['as_of']}):"]
    if not cash["renewals"]:
        out.append("    none")
    for r in cash["renewals"]:
        amount = "unknown amount" if r["amount_usd"] is None else f"${r['amount_usd']}"
        out.append(f"    {r['next']} (in {r['days']} days): {r['vendor']} {r['plan']}, {amount}, {r['cadence']}")
    out.append(f"  billed agent-run spend entries sealed in {f['month']}: {cash['billed_entries']}"
               f" (from {_runs(cash['runs_sealed_in_month'])})")
    out.append("")
    out.append("API-equivalent (stage 2, not cash, never added to the cash line):")
    for t in f["api_equivalent"]["tiers"]:
        if t["median_actual"] is None:
            out.append(f"  no runs to price tier {t['tier']}")
            continue
        asked = f"asked {t['asked_per_week']} a week"
        asked += f" (observed + {t['extra_per_week']})" if t["extra_per_week"] != "0" else " (no --runs)"
        out.append(f"  tier {t['tier']}: observed {t['observed_per_week']} a week"
                   f" ({_runs(t['runs_in_window'])} in the {f['window_days']} days to {f['as_of']}), {asked};"
                   f" median actual ${t['median_actual']} a run over {_runs(t['runs_priced'])};"
                   f" ${t['monthly']} a month")
    if "ranges" in f["api_equivalent"]:
        out.extend(render_ranges(f["api_equivalent"]))
    return "\n".join(out)


def render_ranges(api: dict[str, Any]) -> list[str]:
    r = api["ranges"]
    how = f"{r['draws']:,} draws, seed {r['seed']}"
    out = ["", f"API-equivalent ranges (resampled from each tier's priced runs; a tier needs {r['min_runs']}):"]
    for t in api["tiers"]:
        g = t["range"]
        if g is not None:
            out.append(f"  tier {t['tier']}: P50 ${g['p50']}, P90 ${g['p90']} per month ({how});"
                       f" one run's P90 ${g['per_run_p90']} ({_ordinal(g['per_run_p90_rank'])} of {_runs(t['runs_priced'])})")
        elif t["monthly"] is None:
            out.append(f"  tier {t['tier']}: no range, no runs to price")
        else:
            out.append(f"  tier {t['tier']}: no range, {_runs(t['runs_priced'])} priced of the {r['min_runs']} needed;"
                       f" point figure ${t['monthly']} a month")
    cap = r["cap"]
    if cap is None:
        out.append("  chance over the cap: no api_equivalent_cap in budgets.yaml, so none computed")
    elif cap["chance_over_pct"] is None:
        out.append(f"  chance over the ${cap['usd']} API-equivalent cap ({cap['status']}): none, no tier has a range")
    else:
        added = "" if r["point_added_usd"] == "0.00" else f" (tiers without a range add their point figures, ${r['point_added_usd']}, to every draw)"
        out.append(f"  chance over the ${cap['usd']} API-equivalent cap ({cap['status']}): {cap['chance_over_pct']}%{added}")
    return out


def _ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _tier_rate(text: str) -> tuple[int, Decimal]:
    tier, sep, rate = text.partition("=")
    if not (sep and tier.isdigit() and int(tier) in FORECAST_TIERS and _decimal(rate) and not rate.startswith("-")):
        raise argparse.ArgumentTypeError(f"must look like 3=2 (tier 1, 2 or 3, runs per week), got {text!r}")
    return int(tier), Decimal(rate)


def cmd_forecast(args: argparse.Namespace) -> int:
    extra: dict[int, Decimal] = {}
    for tier, rate in args.runs or []:
        if tier in extra:
            print(f"books.py: --runs names tier {tier} twice", file=sys.stderr)
            return 2
        extra[tier] = rate
    if args.seed is not None and not args.ranges:
        print("books.py: --seed needs --ranges", file=sys.stderr)
        return 2
    opened = _open_books(args)
    if isinstance(opened, int):
        return opened
    books, month, as_of = opened
    seed = None if not args.ranges else RANGE_SEED if args.seed is None else args.seed
    try:
        result = forecast(books, month, as_of, extra, seed)
    except UsageError as e:
        print(f"books.py: {e}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2) if args.json else render_forecast(result))
    return 0


# ---------------------------------------------------------------------------
# claude-code: price local Claude Code session logs at API rates
# ---------------------------------------------------------------------------

PRICING_FILE = Path(__file__).resolve().parent / "pricing.json"
PRICE_KINDS = ("input", "output", "cache_write_5m", "cache_write_1h", "cache_read")
MILLION = Decimal(1000000)
UNASSIGNED = "unassigned"


@dataclass(frozen=True)
class Pricing:
    source: str
    as_of: str
    models: dict[str, dict[str, Decimal]]  # model id -> kind -> USD per million tokens
    fast_multiplier: dict[str, Decimal]    # only models with a documented fast-mode price


def load_pricing(path: Path) -> Pricing:
    try:
        doc = json.loads(path.read_text())
        models: dict[str, dict[str, Decimal]] = {}
        fast: dict[str, Decimal] = {}
        for model, entry in doc["models"].items():
            models[model] = {k: Decimal(str(entry[k])) for k in PRICE_KINDS}
            if "fast_multiplier" in entry:
                fast[model] = Decimal(str(entry["fast_multiplier"]))
        if not _is_date(doc["as_of"]):
            raise ValueError("as_of is not a YYYY-MM-DD date")
        return Pricing(str(doc["source"]), doc["as_of"], models, fast)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, InvalidOperation) as e:
        raise UsageError(f"cannot use {path.name}: {type(e).__name__}: {e}")


@dataclass
class Tokens:
    input: int = 0
    output: int = 0
    cache_write_5m: int = 0
    cache_write_1h: int = 0
    cache_read: int = 0

    def add(self, other: "Tokens") -> None:
        for k in PRICE_KINDS:
            setattr(self, k, getattr(self, k) + getattr(other, k))

    def as_dict(self) -> dict[str, int]:
        return {k: getattr(self, k) for k in PRICE_KINDS}


@dataclass(frozen=True)
class Message:
    model: str
    day: date  # UTC
    cwd: str
    speed: str
    tokens: Tokens


def _int(v: Any) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else 0


def _message(d: Any) -> tuple[tuple[str, str | None], Message] | None:
    """The few fields the pricing needs, or None for a line that is not a priced assistant message.
    Nothing else in the line is read, so no prompt or tool text can leave this function."""
    msg = d.get("message") if isinstance(d, dict) else None
    if not isinstance(msg, dict) or not isinstance(msg.get("usage"), dict):
        return None
    usage = msg["usage"]
    mid, model, ts = msg.get("id"), msg.get("model"), d.get("timestamp")
    if not (isinstance(mid, str) and isinstance(model, str) and isinstance(ts, str)) or model == "<synthetic>":
        return None
    try:
        when = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    if when.tzinfo is not None:
        when = when.astimezone(timezone.utc)
    split = usage.get("cache_creation")
    w5 = w1 = 0
    if isinstance(split, dict):
        w5, w1 = _int(split.get("ephemeral_5m_input_tokens")), _int(split.get("ephemeral_1h_input_tokens"))
    w5 += max(0, _int(usage.get("cache_creation_input_tokens")) - w5 - w1)  # unsplit writes price as 5m
    tokens = Tokens(_int(usage.get("input_tokens")), _int(usage.get("output_tokens")), w5, w1,
                    _int(usage.get("cache_read_input_tokens")))
    cwd = d.get("cwd") if isinstance(d.get("cwd"), str) else ""
    speed = usage.get("speed") if isinstance(usage.get("speed"), str) else "standard"
    request = d.get("requestId") if isinstance(d.get("requestId"), str) else None
    return (mid, request), Message(model, when.date(), cwd, speed, tokens)


def read_logs(logs: Path) -> tuple[list[Message], int]:
    """Unique messages under `logs` and the number of duplicate lines dropped. The same message is
    written on several lines; of a repeated (message id, request id) the line with the most output
    tokens wins, because a streamed message's early lines are partial."""
    unique: dict[tuple[str, str | None], Message] = {}
    duplicates = 0
    for path in sorted(logs.glob("**/*.jsonl")):
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                for line in f:
                    if '"usage"' not in line:
                        continue
                    try:
                        found = _message(json.loads(line))
                    except ValueError:
                        continue
                    if found is None:
                        continue
                    key, m = found
                    if key in unique:
                        duplicates += 1
                        if m.tokens.output <= unique[key].tokens.output:
                            continue
                    unique[key] = m
        except OSError:
            continue
    return list(unique.values()), duplicates


def project_paths(books: Books) -> list[tuple[str, str]]:
    """(directory, project) pairs from the `paths:` lists in projects.yaml, longest directory first."""
    doc = books.yaml.get("projects.yaml")
    projects = doc.get("projects") if isinstance(doc, dict) else None
    pairs: list[tuple[str, str]] = []
    for name, entry in (projects.items() if isinstance(projects, dict) else []):
        for p in entry.get("paths") or [] if isinstance(entry, dict) else []:
            pairs.append((os.path.normpath(os.path.expanduser(p)), name))
    return sorted(pairs, key=lambda t: (-len(t[0]), t[1]))


def project_for(cwd: str, pairs: list[tuple[str, str]]) -> str:
    cwd = os.path.normpath(cwd) if cwd else ""
    for path, name in pairs:
        if cwd == path or cwd.startswith(path.rstrip("/") + "/"):
            return name
    return UNASSIGNED


def price(m: Message, pricing: Pricing) -> Decimal:
    p = pricing.models[m.model]
    cost = sum((Decimal(getattr(m.tokens, k)) * p[k] for k in PRICE_KINDS), Decimal(0)) / MILLION
    if m.speed == "fast" and m.model in pricing.fast_multiplier:
        cost *= pricing.fast_multiplier[m.model]
    return cost


def _monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


def _week(monday: date) -> str:
    iso = monday.isocalendar()
    return f"{iso[0]}-W{iso[1]:02d}"


def price_weeks(messages: list[Message], pricing: Pricing, pairs: list[tuple[str, str]],
                first: date, until: date) -> dict[str, Any]:
    """Cost per (week, project) for whole weeks that start on or after `first` and end before `until`."""
    cells: dict[tuple[date, str], dict[str, Any]] = {}
    unpriced: dict[str, Tokens] = {}
    counted = outside = 0
    speeds: dict[str, int] = {}
    fast_at_standard = 0
    for m in messages:
        monday = _monday(m.day)
        if monday < first or monday + timedelta(days=6) >= until:
            outside += 1
            continue
        counted += 1
        speeds[m.speed] = speeds.get(m.speed, 0) + 1
        if m.model not in pricing.models:
            unpriced.setdefault(m.model, Tokens()).add(m.tokens)
            continue
        if m.speed != "standard" and m.model not in pricing.fast_multiplier:
            fast_at_standard += 1
        cell = cells.setdefault((monday, project_for(m.cwd, pairs)), {"tokens": Tokens(), "cost": Decimal(0)})
        cell["tokens"].add(m.tokens)
        cell["cost"] += price(m, pricing)
    return {"cells": cells, "unpriced": unpriced, "counted": counted, "outside": outside,
            "speeds": speeds, "nonstandard_at_standard_price": fast_at_standard}


def claude_code_rows(cells: dict[tuple[date, str], dict[str, Any]]) -> list[dict[str, str]]:
    rows = []
    for (monday, project), cell in sorted(cells.items()):
        sunday = monday + timedelta(days=6)
        row = {k: "" for k in SCHEMA}
        row.update(charge_date=sunday.isoformat(), period_start=monday.isoformat(), period_end=sunday.isoformat(),
                   provider="Anthropic", service="Claude Code (API-equivalent)", charge_type="usage-equivalent",
                   billed_cost="0", currency="USD", api_equivalent_cost=str(_q(cell["cost"])), project=project,
                   status="verified", source="claude-code-logs", evidence=f"claude-code:{_week(monday)}:{project}")
        rows.append(row)
    return rows


def cmd_claude_code(args: argparse.Namespace) -> int:
    books_dir = Path(args.books_dir)
    if not books_dir.is_dir():
        print(f"books.py: not a directory: {args.books_dir}", file=sys.stderr)
        return 2
    until = datetime.now(timezone.utc).date() if args.until is None else None  # weeks are UTC weeks
    for flag, value in (("--since", args.since), ("--until", args.until)):
        if value is not None and not _is_date(value):
            print(f"books.py: {flag} must look like 2026-10-19, got {value!r}", file=sys.stderr)
            return 2
    if args.until is not None:
        until = date.fromisoformat(args.until)
    first = _monday(date.fromisoformat(args.since))
    logs = Path(os.path.expanduser(args.logs))
    if not logs.is_dir():
        print(f"books.py: not a directory: {args.logs}", file=sys.stderr)
        return 2
    try:
        pricing = load_pricing(PRICING_FILE)
    except UsageError as e:
        print(f"books.py: {e}", file=sys.stderr)
        return 2

    books = load(books_dir)
    problems = run_checks(books)
    if problems:
        for p in problems:
            print(p)
        print(f"{len(problems)} problems; no Claude Code rows from unchecked books")
        return 1

    messages, duplicates = read_logs(logs)
    result = price_weeks(messages, pricing, project_paths(books), first, until)
    # A week is written whole by one run. Re-pricing a recorded week after a `paths:` change would
    # add rows under new project keys and count the week twice, so recorded weeks are skipped.
    recorded = {m.group(1) for r in books.rows if (m := CLAUDE_CODE_EVIDENCE.match(r.cells["evidence"]))}
    rows = [r for r in claude_code_rows(result["cells"])
            if CLAUDE_CODE_EVIDENCE.match(r["evidence"]).group(1) not in recorded]
    week_skipped = len(claude_code_rows(result["cells"])) - len(rows)
    code, fresh, skipped = append_cells(books_dir, rows, write=not args.dry_run)
    if code != 0:
        return code

    weeks = sorted({monday for monday, _ in result["cells"]})
    summary = {
        "weeks": [_week(w) for w in weeks], "messages_counted": result["counted"],
        "duplicates_dropped": duplicates, "messages_outside_weeks": result["outside"],
        "unpriced_models": {k: v.as_dict() for k, v in sorted(result["unpriced"].items())},
        "speeds": dict(sorted(result["speeds"].items())),
        "nonstandard_speed_priced_at_standard": result["nonstandard_at_standard_price"],
        "pricing_as_of": pricing.as_of, "dry_run": bool(args.dry_run),
        "totals": [{"week": _week(monday), "project": project, "tokens": cell["tokens"].as_dict(),
                    "api_equivalent_cost": str(_q(cell["cost"]))}
                   for (monday, project), cell in sorted(result["cells"].items())],
        "rows_added": len(fresh), "rows_skipped": skipped + week_skipped, "rows": fresh,
    }
    if args.json:
        print(json.dumps(summary, indent=2))
        return 0
    print(render_claude_code(summary))
    return 0


def render_claude_code(s: dict[str, Any]) -> str:
    out = [f"Claude Code API-equivalent cost (not cash), pricing as of {s['pricing_as_of']}",
           "Weeks covered: " + (", ".join(s["weeks"]) if s["weeks"] else "none (no complete week with priced usage)")]
    for t in s["totals"]:
        k = t["tokens"]
        out.append(f"  {t['week']} {t['project']}: ${t['api_equivalent_cost']}  (input {k['input']}, output {k['output']},"
                   f" cache write 5m {k['cache_write_5m']}, cache write 1h {k['cache_write_1h']}, cache read {k['cache_read']})")
    out.append(f"Messages counted after dedupe: {s['messages_counted']}; duplicates dropped: {s['duplicates_dropped']};"
               f" messages outside the weeks: {s['messages_outside_weeks']}")
    if s["unpriced_models"]:
        out.append("Unpriced models (tokens listed, cost EXCLUDED from every total above):")
        for model, k in s["unpriced_models"].items():
            out.append(f"  {model}: input {k['input']}, output {k['output']}, cache write 5m {k['cache_write_5m']},"
                       f" cache write 1h {k['cache_write_1h']}, cache read {k['cache_read']}")
    else:
        out.append("Unpriced models: none")
    speeds = ", ".join(f"{k} {v}" for k, v in s["speeds"].items()) or "none"
    out.append(f"Speed of counted messages: {speeds}; non-standard speed priced at standard rates:"
               f" {s['nonstandard_speed_priced_at_standard']}")
    verb = "would add" if s["dry_run"] else "added"
    out.append(f"Rows {verb}: {s['rows_added']}, skipped: {s['rows_skipped']} (week or evidence already in the ledger)")
    if s["dry_run"] and s["rows"]:
        out.append(_csv_block(s["rows"]))
    return "\n".join(out)


def _csv_block(rows: list[dict[str, str]], schema: tuple[str, ...] = SCHEMA) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    for r in rows:
        w.writerow([r[k] for k in schema])
    return ",".join(schema) + "\n" + buf.getvalue().rstrip("\n")


# ---------------------------------------------------------------------------
# vercel: FOCUS v1.3 billing charges -> weekly rows
# ---------------------------------------------------------------------------

VERCEL_EVIDENCE = re.compile(r"vercel-focus:(\d{4}-W\d{2}):")
FOCUS_REQUIRED = ("BilledCost", "ChargePeriodStart", "ChargePeriodEnd", "BillingCurrency", "ChargeCategory")
SHARED = "shared"


@dataclass(frozen=True)
class FocusRow:
    line: int
    day: date  # UTC date of the midpoint of the charge period; Vercel days start at local midnight
    cost: Decimal
    category: str
    project: str  # the Vercel project name, "" for team-level cost
    # (ServiceName, SkuId, RegionId, Tags): Vercel sends one row per series per day. A service has one
    # series per region and per project tag, so ServiceName and SkuId alone are too coarse.
    series: tuple[str, str, str, str] = ("", "", "", "")


def _focus_time(value: Any, line: int, field_name: str) -> datetime:
    try:
        t = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        raise UsageError(f"FOCUS line {line}: {field_name} is not an ISO timestamp: {value!r}") from None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _reject_constant(name: str) -> Any:
    raise ValueError(f"{name} is not a number")


def read_focus(text: str) -> list[FocusRow]:
    """Parse FOCUS JSONL. Lines that don't start with `{` (the CLI's hint lines) are ignored; a
    JSON line that is malformed, missing a required field or not USD is an error naming its line.
    Costs are parsed from the raw JSON text, so 1e-10 stays exact."""
    rows: list[FocusRow] = []
    for n, raw in enumerate(text.splitlines(), 1):
        if not raw.lstrip().startswith("{"):
            continue
        try:
            obj = json.loads(raw, parse_float=Decimal, parse_constant=_reject_constant)
        except ValueError as e:
            raise UsageError(f"FOCUS line {n}: not valid JSON ({e})") from None
        if not isinstance(obj, dict):
            raise UsageError(f"FOCUS line {n}: expected a JSON object")
        for f in FOCUS_REQUIRED:
            if obj.get(f) is None:
                raise UsageError(f"FOCUS line {n}: missing {f}")
        cost = obj["BilledCost"]
        if isinstance(cost, bool) or not isinstance(cost, (int, Decimal)) or not Decimal(cost).is_finite():
            raise UsageError(f"FOCUS line {n}: BilledCost is not a number: {cost!r}")
        if obj["BillingCurrency"] != "USD":
            raise UsageError(f"FOCUS line {n}: BillingCurrency is {obj['BillingCurrency']!r}, only USD is supported")
        start = _focus_time(obj["ChargePeriodStart"], n, "ChargePeriodStart")
        end = _focus_time(obj["ChargePeriodEnd"], n, "ChargePeriodEnd")
        tags = obj.get("Tags") or {}
        project = tags.get("ProjectName") if isinstance(tags, dict) else None
        rows.append(FocusRow(n, (start + (end - start) / 2).astimezone(timezone.utc).date(), Decimal(cost),
                             str(obj["ChargeCategory"]), project if isinstance(project, str) else "",
                             (str(obj.get("ServiceName") or ""), str(obj.get("SkuId") or ""),
                              str(obj.get("RegionId") or ""), json.dumps(tags, sort_keys=True))))
    return rows


def vercel_projects(books: Books) -> dict[str, str]:
    """Vercel project name -> books project, from the `vercel:<name>` entries in `resources:`."""
    doc = books.yaml.get("projects.yaml")
    projects = doc.get("projects") if isinstance(doc, dict) else None
    found: dict[str, str] = {}
    for name, entry in (projects.items() if isinstance(projects, dict) else []):
        for res in entry.get("resources") or [] if isinstance(entry, dict) else []:
            if isinstance(res, str) and res.startswith("vercel:"):
                other = found.setdefault(res[len("vercel:"):], name)
                if other != name:
                    raise UsageError(f"projects.yaml: resource {res} is listed under both {other} and {name}")
    return found


def vercel_weeks(rows: list[FocusRow], mapping: dict[str, str], through: date) -> dict[str, Any]:
    """Exact cost per (Monday, books project) for the complete, closed weeks of `rows`.

    Vercel sends one row per series (ServiceName, SkuId, RegionId, Tags) per day, even at $0. A week
    is complete when every series seen anywhere in the input has a row on each of the week's 7 days, so a fetch cut
    off mid-file leaves the weeks it lost incomplete instead of booking them as $0. In range: the
    input's first day is not after the Monday and its last day is not before the Sunday. Closed:
    the Sunday is at least a day before `through`, because Sunday Pacific ends on Monday UTC.
    Incomplete in-range weeks that are closed are returned in `incomplete`, not written. Rows with
    no project go to `shared`, a name missing from `mapping` to `unassigned`. Purchase rows (plan
    fees) are skipped, and are not series."""
    usage = [r for r in rows if r.category != "Purchase"]
    seen: dict[tuple[str, str], set[date]] = {}
    for r in usage:
        seen.setdefault(r.series, set()).add(r.day)
    weeks: list[date] = []
    incomplete: list[date] = []
    if usage:
        first = min(r.day for r in usage)
        last = max(r.day for r in usage)
        monday = _monday(first)
        while monday <= last:
            if monday + timedelta(days=7) < through:  # closed
                week_days = {monday + timedelta(days=i) for i in range(7)}
                whole = first <= monday and monday + timedelta(days=6) <= last
                (weeks if whole and all(week_days <= d for d in seen.values()) else incomplete).append(monday)
            monday += timedelta(days=7)
    cells: dict[tuple[date, str], Decimal] = {}
    purchases = outside = counted = 0
    unmapped: set[str] = set()
    ctx = Context(prec=400, traps=[Inexact, InvalidOperation, Overflow])  # any rounding is an error
    for r in rows:
        if r.category == "Purchase":
            purchases += 1
            continue
        monday = _monday(r.day)
        if monday not in weeks:
            outside += 1
            continue
        counted += 1
        if not r.project:
            key = SHARED
        elif r.project in mapping:
            key = mapping[r.project]
        else:
            key = UNASSIGNED
            unmapped.add(r.project)
        cells[(monday, key)] = ctx.add(cells.get((monday, key), Decimal(0)), r.cost)
    return {"weeks": weeks, "incomplete": incomplete, "cells": cells, "purchases_skipped": purchases,
            "rows_outside_weeks": outside, "rows_counted": counted, "unmapped_projects": sorted(unmapped)}


def vercel_rows(weeks: list[date], cells: dict[tuple[date, str], Decimal]) -> list[dict[str, str]]:
    out = []
    for monday in weeks:
        priced = [(project, _q(cost)) for (m, project), cost in sorted(cells.items()) if m == monday]
        keep = [(p, c) for p, c in priced if abs(c) >= CENT]  # a credit is booked as negative usage
        for project, cost, service in ([(p, c, "Vercel usage") for p, c in keep]
                                       or [(SHARED, Decimal("0.00"), "usage read")]):
            row = {k: "" for k in SCHEMA}
            sunday = monday + timedelta(days=6)
            row.update(charge_date=sunday.isoformat(), period_start=monday.isoformat(), period_end=sunday.isoformat(),
                       provider="Vercel", service=service, charge_type="usage", billed_cost=str(cost),
                       currency="USD", project=project, status="verified", source="vercel-focus",
                       evidence=f"vercel-focus:{_week(monday)}:{project}")
            out.append(row)
    return out


def pacific_week(monday: str) -> dict[str, str]:
    from zoneinfo import ZoneInfo

    first = date.fromisoformat(monday)
    if first.weekday() != 0:
        raise UsageError(f"--week must be a Monday, got {monday} ({first.strftime('%A')})")
    zone = ZoneInfo("America/Los_Angeles")

    def midnight(day: date) -> datetime:
        return datetime(day.year, day.month, day.day, tzinfo=zone)

    def utc(moment: datetime) -> str:
        return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")

    def offset(moment: datetime) -> str:
        minutes = int(moment.utcoffset().total_seconds() // 60)
        return f"{'-' if minutes < 0 else '+'}{abs(minutes) // 60:02d}:{abs(minutes) % 60:02d}"

    start, end = midnight(first), midnight(first + timedelta(days=7))
    year, week, _ = first.isocalendar()
    return {"week": f"{year}-W{week:02d}", "start": utc(start), "end": utc(end),
            "start_offset": offset(start), "end_offset": offset(end)}


def cmd_vercel_week(args: argparse.Namespace) -> int:
    if not _is_date(args.week):
        print(f"books.py: --week must look like 2026-11-09, got {args.week!r}", file=sys.stderr)
        return 2
    try:
        week = pacific_week(args.week)
    except UsageError as e:
        print(f"books.py: {e}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(week, indent=2))
    else:
        print(f"week {week['week']}\nstart {week['start']} (UTC{week['start_offset']})\nend {week['end']} (UTC{week['end_offset']})")
    return 0


def cmd_vercel(args: argparse.Namespace) -> int:
    if args.week is not None:
        return cmd_vercel_week(args)
    if args.books_dir is None or args.focus_jsonl is None:
        print("books.py: vercel needs BOOKS_DIR and FOCUS_JSONL, or --week MONDAY alone", file=sys.stderr)
        return 2
    books_dir = Path(args.books_dir)
    if not books_dir.is_dir():
        print(f"books.py: not a directory: {args.books_dir}", file=sys.stderr)
        return 2
    if args.through is not None and not _is_date(args.through):
        print(f"books.py: --through must look like 2026-11-09, got {args.through!r}", file=sys.stderr)
        return 2
    through = datetime.now(timezone.utc).date() if args.through is None else date.fromisoformat(args.through)
    books = load(books_dir)
    problems = run_checks(books)
    if problems:
        for p in problems:
            print(p)
        print(f"{len(problems)} problems; no Vercel rows from unchecked books")
        return 1
    try:
        text = Path(args.focus_jsonl).read_text(encoding="utf-8")
        focus = read_focus(text)
        if not focus:
            raise UsageError(f"no FOCUS rows in {args.focus_jsonl}; the fetch may have failed")
        if all(r.category == "Purchase" for r in focus):
            raise UsageError(f"only Purchase (plan fee) rows in {args.focus_jsonl}; the fetch may have failed")
        result = vercel_weeks(focus, vercel_projects(books), through)
    except (OSError, UsageError) as e:
        print(f"books.py: {e}", file=sys.stderr)
        return 2

    # A week is written whole by one run, so a late sub-cent change never splits a recorded week.
    recorded = {m.group(1) for r in books.rows if (m := VERCEL_EVIDENCE.match(r.cells["evidence"]))}
    built = vercel_rows(result["weeks"], result["cells"])
    rows = [r for r in built if VERCEL_EVIDENCE.match(r["evidence"]).group(1) not in recorded]
    code, fresh, skipped = append_cells(books_dir, rows, write=not args.dry_run)
    if code != 0:
        return code
    below = sorted((_week(m), p, format(c, "f")) for (m, p), c in result["cells"].items()
                   if c != 0 and abs(_q(c)) < CENT)
    summary = {
        "weeks": [_week(w) for w in result["weeks"]], "incomplete_weeks": [_week(w) for w in result["incomplete"]],
        "rows_counted": result["rows_counted"],
        "purchase_rows_skipped": result["purchases_skipped"], "rows_outside_weeks": result["rows_outside_weeks"],
        "unmapped_projects": result["unmapped_projects"],
        "below_one_cent": [{"week": w, "project": p, "cost": c} for w, p, c in below],
        "dry_run": bool(args.dry_run), "rows_added": len(fresh),
        "rows_skipped": skipped + len(built) - len(rows), "rows": fresh,
    }
    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        print(render_vercel(summary))
    return 1 if result["incomplete"] else 0  # the weekly run must notice a cut-off fetch


def render_vercel(s: dict[str, Any]) -> str:
    out = ["Vercel billing (FOCUS), billed cost in USD",
           "Weeks covered: " + (", ".join(s["weeks"]) if s["weeks"] else "none (no closed week in the input)"),
           f"FOCUS rows counted: {s['rows_counted']}; Purchase rows skipped: {s['purchase_rows_skipped']};"
           f" rows outside the weeks: {s['rows_outside_weeks']}"]
    if s["incomplete_weeks"]:
        out.append("INCOMPLETE, not written (a service or SKU has no row on some day; refetch): "
                   + ", ".join(s["incomplete_weeks"]))
    if s["unmapped_projects"]:
        out.append("Vercel projects not in projects.yaml (booked as unassigned): " + ", ".join(s["unmapped_projects"]))
    for b in s["below_one_cent"]:
        out.append(f"Not booked, rounds below $0.01: {b['week']} {b['project']} {b['cost']}")
    verb = "would add" if s["dry_run"] else "added"
    out.append(f"Rows {verb}: {s['rows_added']}, skipped: {s['rows_skipped']} (week or evidence already in the ledger)")
    if s["dry_run"] and s["rows"]:
        out.append(_csv_block(s["rows"]))
    return "\n".join(out)


# ---------------------------------------------------------------------------
# actions: GitHub Actions job timing -> weekly rows
# ---------------------------------------------------------------------------

ACTIONS_RATES_FILE = Path(__file__).resolve().parent / "actions-rates.json"
ACTIONS_SOURCE = "gh-actions-jobs"
RUNS_SEARCH_CAP = 1000  # a runs search returns at most this many results
PAGE = 100
RUN_LEAD_DAYS = 7  # a rerun can start a week or more after its run was created
REPO_NAME = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")
LOGIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*\Z")


@dataclass(frozen=True)
class ActionsRates:
    as_of: str
    rates: dict[str, Decimal]  # SKU -> USD a minute
    labels: dict[str, str]  # runner label -> SKU


def load_actions_rates(path: Path) -> ActionsRates:
    try:
        doc = json.loads(path.read_text())
        rates = {sku: Decimal(str(rate)) for sku, rate in doc["rates"].items()}
        labels = {str(label): str(sku) for label, sku in doc["labels"].items()}
        if not _is_date(doc["as_of"]):
            raise ValueError("as_of is not a YYYY-MM-DD date")
        unknown = sorted(sku for sku in labels.values() if sku not in rates)
        if unknown:
            raise ValueError("labels map to SKUs with no rate: " + ", ".join(unknown))
        return ActionsRates(doc["as_of"], rates, labels)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, InvalidOperation) as e:
        raise UsageError(f"cannot use {path.name}: {type(e).__name__}: {e}")


def runner_for(labels: Iterable[str], table: dict[str, str]) -> str:
    """A rate SKU for a hosted job whose labels name exactly one; `self-hosted:<other labels>` for a
    self-hosted job; otherwise `unpriced:<labels>`, so a label is never guessed."""
    names = sorted(labels)
    if "self-hosted" in (n.lower() for n in names):
        return SELF_HOSTED + "+".join(n for n in names if n.lower() != "self-hosted")
    skus = {table[n.lower()] for n in names if n.lower() in table}
    return skus.pop() if len(skus) == 1 else UNPRICED + "+".join(names)


def job_minutes(started: datetime | None, completed: datetime | None, conclusion: str | None, ran: bool) -> int:
    """GitHub rounds each job up to a whole minute. A skipped job, one that never started or finished, and one no runner took cost none."""
    if conclusion == "skipped" or started is None or completed is None or not ran:
        return 0
    micros = (completed - started) // timedelta(microseconds=1)
    return max(0, -(-micros // 60000000))


@dataclass(frozen=True)
class ActionJob:
    repo: str
    workflow: str
    day: date | None  # UTC date of started_at
    minutes: int
    running: bool  # a runner took it and it has not completed
    labels: tuple[str, ...]


@dataclass(frozen=True)
class ActionsFetch:
    since: date
    until: date
    fetched: date
    billing: str  # "ok", "HTTP 404", ...
    private: dict[str, bool]
    jobs: list[ActionJob]


def _utc_time(value: Any, where: str, name: str) -> datetime | None:
    if value is None:
        return None
    try:
        t = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        raise UsageError(f"{where}: {name} is not an ISO timestamp: {value!r}") from None
    return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def _fetch_date(obj: dict[str, Any], key: str, monday: bool = False) -> date:
    value = obj.get(key)
    if not (isinstance(value, str) and _is_date(value)):
        raise UsageError(f"the fetch line has no {key} date like 2026-12-14")
    day = date.fromisoformat(value)
    if monday and day.weekday() != 0:
        raise UsageError(f"the fetch line's {key} {value} is not a Monday")
    return day


def read_actions_fetch(text: str) -> ActionsFetch:
    """Parse and validate `actions-fetch` output. A file that is cut off, or whose counts disagree, is an
    error: a short fetch must never be booked as a quiet week."""
    entries: list[tuple[int, dict[str, Any]]] = []
    for n, raw in enumerate(text.splitlines(), 1):
        if not raw.strip():
            continue
        try:
            obj = json.loads(raw)
        except ValueError:
            raise UsageError(f"fetch line {n}: not valid JSON") from None
        if not isinstance(obj, dict) or not isinstance(obj.get("kind"), str):
            raise UsageError(f"fetch line {n}: expected a JSON object with a kind")
        entries.append((n, obj))
    if not entries or entries[0][1]["kind"] != "fetch":
        raise UsageError("the fetch file does not start with a fetch line")
    if entries[-1][1]["kind"] != "end":
        raise UsageError("the fetch file has no end line; the fetch was cut off")
    head, end = entries[0][1], entries[-1][1]
    since, until, fetched = _fetch_date(head, "since", True), _fetch_date(head, "until", True), _fetch_date(head, "fetched")
    if until < since:
        raise UsageError("the fetch line's until is before its since")
    billing = head.get("billing_usage_api")
    if not (isinstance(billing, (int, str)) and not isinstance(billing, bool)):
        raise UsageError("the fetch line's billing_usage_api is not a status code or a word")

    private: dict[str, bool] = {}
    declared: dict[str, int] = {}
    seen_runs: dict[tuple[str, str], dict[str, Any]] = {}
    counted: dict[tuple[str, str], int] = {}
    for n, obj in entries[1:-1]:
        kind = obj["kind"]
        if kind == "repo":
            if not (isinstance(obj.get("repo"), str) and isinstance(obj.get("private"), bool) and _whole(obj.get("runs"))):
                raise UsageError(f"fetch line {n}: a repo line needs repo, private and runs")
            if obj["repo"] in private:
                raise UsageError(f"fetch line {n}: repo listed twice")
            private[obj["repo"]] = obj["private"]
            declared[obj["repo"]] = obj["runs"]
        elif kind == "run":
            key = (str(obj.get("repo")), str(obj.get("run")))
            if obj.get("repo") not in private or obj.get("run") is None or not isinstance(obj.get("workflow"), str) or not _whole(obj.get("jobs")):
                raise UsageError(f"fetch line {n}: a run line needs a listed repo, run, workflow and jobs")
            if key in seen_runs:
                raise UsageError(f"fetch line {n}: run listed twice")
            seen_runs[key] = obj
            counted[key] = 0
        elif kind == "job":
            key = (str(obj.get("repo")), str(obj.get("run")))
            if key not in seen_runs:
                raise UsageError(f"fetch line {n}: a job line names a run that has no run line")
            counted[key] += 1
        else:
            raise UsageError(f"fetch line {n}: unknown kind {kind!r}")
    for key, run in seen_runs.items():
        if counted[key] != run["jobs"]:
            raise UsageError(f"a run in {key[0]} has {counted[key]} job lines but its run line says {run['jobs']}; the fetch is incomplete")
    for repo, runs in declared.items():
        found = sum(1 for key in seen_runs if key[0] == repo)
        if found != runs:
            raise UsageError(f"{repo} has {found} run lines but its repo line says {runs}; the fetch is incomplete")
    totals = {"repos": len(private), "runs": len(seen_runs), "jobs": sum(counted.values())}
    for name, value in totals.items():
        if end.get(name) != value:
            raise UsageError(f"the end line says {end.get(name)!r} {name}, the file holds {value}; the fetch is incomplete")

    jobs: list[ActionJob] = []
    for n, obj in entries[1:-1]:
        if obj["kind"] != "job":
            continue
        run = seen_runs[(str(obj.get("repo")), str(obj.get("run")))]
        labels = obj.get("labels")
        if not (isinstance(labels, list) and all(isinstance(x, str) for x in labels) and isinstance(obj.get("ran"), bool)):
            raise UsageError(f"fetch line {n}: a job line needs labels (a list of text) and ran (true or false)")
        started = _utc_time(obj.get("started_at"), f"fetch line {n}", "started_at")
        completed = _utc_time(obj.get("completed_at"), f"fetch line {n}", "completed_at")
        jobs.append(ActionJob(
            repo=obj["repo"], workflow=run["workflow"], day=None if started is None else started.date(),
            minutes=job_minutes(started, completed, obj.get("conclusion"), obj["ran"]),
            running=obj["ran"] and started is not None and obj.get("status") != "completed", labels=tuple(labels)))
    return ActionsFetch(since, until, fetched, billing if isinstance(billing, str) else f"HTTP {billing}", private, jobs)


def _segment(day: date) -> tuple[date, date]:
    """The part of `day`'s ISO week that lies in `day`'s month."""
    monday = _monday(day)
    first, last = _month_bounds(day.strftime("%Y-%m"))
    return max(monday, first), min(monday + timedelta(days=6), last)


def actions_weeks(fetch: ActionsFetch, recorded: set[str], through: date) -> dict[str, list[date]]:
    """Closed weeks of the fetch, sorted into new (`weeks`), `recorded` (skipped whole, before anything else
    is asked of them) and `incomplete` (a runner took a job that has not completed). Days are UTC days, so
    a week is closed once `through` reaches the next Monday."""
    out: dict[str, list[date]] = {"weeks": [], "recorded": [], "incomplete": []}
    running = {_monday(j.day) for j in fetch.jobs if j.running and j.day is not None}
    monday = fetch.since
    while monday < fetch.until:
        if monday + timedelta(days=7) <= through:
            state = "recorded" if _week(monday) in recorded else "incomplete" if monday in running else "weeks"
            out[state].append(monday)
        monday += timedelta(days=7)
    return out


def actions_rows(fetch: ActionsFetch, mondays: list[date], rates: ActionsRates) -> tuple[list[dict[str, str]], dict[str, int], int]:
    """The rows of those weeks, the minutes of each unpriced runner, and the jobs counted."""
    cells: dict[tuple[date, date, str, str, str], list[int]] = {}
    unpriced: dict[str, int] = {}
    counted = 0
    wanted = set(mondays)
    for job in fetch.jobs:
        if job.day is None or job.minutes == 0 or _monday(job.day) not in wanted:
            continue
        runner = runner_for(job.labels, rates.labels)
        cell = cells.setdefault((*_segment(job.day), job.repo, job.workflow, runner), [0, 0])
        cell[0] += 1
        cell[1] += job.minutes
        counted += 1
        if runner.startswith(UNPRICED):
            unpriced[runner] = unpriced.get(runner, 0) + job.minutes

    def row(start: date, end: date, repo: str, visibility: str, workflow: str, runner: str, jobs: int, minutes: int,
            gross: str, included: str) -> dict[str, str]:
        return dict(zip(ACTIONS_SCHEMA, (
            start.isoformat(), end.isoformat(), repo, visibility, workflow, runner, str(jobs), str(minutes), gross,
            included, ACTIONS_SOURCE, f"gh-actions:{_week(_monday(start))}:fetched-{fetch.fetched.isoformat()}")))

    out: list[dict[str, str]] = []
    for monday in mondays:
        for start, end in dict.fromkeys(_segment(monday + timedelta(days=i)) for i in range(7)):
            mine = sorted(k for k in cells if k[:2] == (start, end))
            for _, _, repo, workflow, runner in mine:
                jobs, minutes = cells[(start, end, repo, workflow, runner)]
                visibility = "private" if fetch.private[repo] else "public"
                if runner.startswith(SELF_HOSTED):
                    gross = "0"
                elif runner.startswith(UNPRICED):
                    gross = ""
                else:
                    gross = format(Decimal(minutes) * rates.rates[runner], "f")
                included = "no" if runner.startswith(SELF_HOSTED) or visibility == "public" else "yes"
                out.append(row(start, end, repo, visibility, workflow, runner, jobs, minutes, gross, included))
            if not mine:
                out.append(row(start, end, "-", "public", "usage read", "-", 0, 0, "0", "no"))
    return out, unpriced, counted


def cmd_actions(args: argparse.Namespace) -> int:
    books_dir = Path(args.books_dir)
    if not books_dir.is_dir():
        print(f"books.py: not a directory: {args.books_dir}", file=sys.stderr)
        return 2
    if args.through is not None and not _is_date(args.through):
        print(f"books.py: --through must look like 2026-11-09, got {args.through!r}", file=sys.stderr)
        return 2
    through = datetime.now(timezone.utc).date() if args.through is None else date.fromisoformat(args.through)
    books = load(books_dir)
    problems = run_checks(books)
    if problems:
        for p in problems:
            print(p)
        print(f"{len(problems)} problems; no GitHub Actions rows from unchecked books")
        return 1
    try:
        rates = load_actions_rates(ACTIONS_RATES_FILE)
        fetch = read_actions_fetch(Path(args.fetch_jsonl).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, UsageError) as e:
        print(f"books.py: {e}", file=sys.stderr)
        return 2

    recorded = {m.group(1) for r in books.action_rows if (m := ACTIONS_EVIDENCE.match(r.cells["evidence"]))}
    state = actions_weeks(fetch, recorded, through)
    built, unpriced, counted = actions_rows(fetch, state["weeks"], rates)
    code, fresh, skipped = append_cells(books_dir, built, write=not args.dry_run, book=ACTIONS)
    if code != 0:
        return code
    recorded_rows = len(actions_rows(fetch, state["recorded"], rates)[0])
    report = {
        "source": f"per-job timing (billing usage API: {fetch.billing})", "rates_as_of": rates.as_of,
        "weeks": [_week(w) for w in state["weeks"]], "recorded_weeks": [_week(w) for w in state["recorded"]],
        "incomplete_weeks": [_week(w) for w in state["incomplete"]],
        "jobs_counted": counted, "jobs_outside_weeks": sum(1 for j in fetch.jobs if j.minutes) - counted,
        "unpriced_minutes": dict(sorted(unpriced.items())),
        "dry_run": bool(args.dry_run), "rows_added": len(fresh), "rows_skipped": skipped + recorded_rows, "rows": fresh,
    }
    print(json.dumps(report, indent=2) if args.json else render_actions_import(report))
    return 1 if state["incomplete"] else 0  # the weekly run must notice a job still running


def render_actions_import(s: dict[str, Any]) -> str:
    out = [f"GitHub Actions usage: {s['source']}, rates as of {s['rates_as_of']}",
           "Weeks covered: " + (", ".join(s["weeks"]) if s["weeks"] else "none (no new closed week in the fetch)")]
    if s["recorded_weeks"]:
        out.append("Already in ledger/actions.csv, skipped: " + ", ".join(s["recorded_weeks"]))
    if s["incomplete_weeks"]:
        out.append("INCOMPLETE, not written (a job started and has not completed; refetch): " + ", ".join(s["incomplete_weeks"]))
    out.append(f"Jobs counted: {s['jobs_counted']}; jobs with minutes outside those weeks: {s['jobs_outside_weeks']}")
    if s["unpriced_minutes"]:
        out.append("Unpriced runners (minutes counted, no dollar figure; add the label to actions-rates.json):")
        out.extend(f"  {name}: {minutes} min" for name, minutes in s["unpriced_minutes"].items())
    verb = "would add" if s["dry_run"] else "added"
    out.append(f"Rows {verb}: {s['rows_added']}, skipped: {s['rows_skipped']} (week already in the book)")
    if s["dry_run"] and s["rows"]:
        out.append(_csv_block(s["rows"], ACTIONS_SCHEMA))
    return "\n".join(out)


def _gh(gh: str, endpoint: str) -> Any:
    try:
        done = subprocess.run([gh, "api", endpoint], capture_output=True, text=True)
    except OSError as e:
        raise UsageError(f"cannot run `{gh}` ({e.strerror or type(e).__name__}); install the GitHub CLI or pass --gh PATH")
    if done.returncode != 0:
        first = (done.stderr.strip().splitlines() or [""])[0][:200]
        raise UsageError(f"`gh api {endpoint}` failed (exit {done.returncode}): {first}")
    try:
        return json.loads(done.stdout)
    except ValueError:
        raise UsageError(f"`gh api {endpoint}` did not return JSON") from None


def _gh_pages(gh: str, path: str, key: str | None, cap: int | None = None) -> tuple[list[Any], int | None]:
    """Every item of a paginated endpoint, and its total_count. With `cap`, a total at or over it stops after page 1
    and returns no items: the caller must ask for less."""
    items: list[Any] = []
    total: int | None = None
    page = 1
    while True:
        data = _gh(gh, f"{path}{'&' if '?' in path else '?'}per_page={PAGE}&page={page}")
        batch = data if key is None else data.get(key) if isinstance(data, dict) else None
        if not isinstance(batch, list):
            raise UsageError(f"`gh api {path}` did not return a list" + (f" under {key}" if key else ""))
        if page == 1 and isinstance(data, dict) and _whole(data.get("total_count")):
            total = data["total_count"]
            if cap is not None and total >= cap:
                return [], total
        items += batch
        if len(batch) < PAGE:
            return items, total
        page += 1


def _with_ids(repo: str, runs: list[Any]) -> list[dict[str, Any]]:
    if not all(isinstance(r, dict) and isinstance(r.get("id"), int) for r in runs):
        raise UsageError(f"a run in {repo} has no id")
    return runs


def _repo_runs(gh: str, repo: str, first: date, last: date) -> list[dict[str, Any]]:
    base = f"repos/{repo}/actions/runs"
    items, total = _gh_pages(gh, f"{base}?created={first}..{last}", "workflow_runs", RUNS_SEARCH_CAP)
    if total is None or total < RUNS_SEARCH_CAP:
        return _with_ids(repo, items)
    runs: list[dict[str, Any]] = []
    for i in range((last - first).days + 1):
        day = first + timedelta(days=i)
        items, total = _gh_pages(gh, f"{base}?created={day}", "workflow_runs", RUNS_SEARCH_CAP)
        if total is not None and total >= RUNS_SEARCH_CAP:
            raise UsageError(f"{repo} has {total} runs created on {day}; a runs search stops at {RUNS_SEARCH_CAP}, so that day cannot be read whole")
        runs += items
    return _with_ids(repo, runs)


def cmd_actions_fetch(args: argparse.Namespace) -> int:
    gh = args.gh
    try:
        today = datetime.now(timezone.utc).date()
        for flag, value in (("--since", args.since), ("--until", args.until)):
            if value is not None and not (_is_date(value) and date.fromisoformat(value).weekday() == 0):
                raise UsageError(f"{flag} must be a Monday like 2026-12-14, got {value!r}")
        since = date.fromisoformat(args.since)
        until = _monday(today) if args.until is None else date.fromisoformat(args.until)
        if until < since:
            raise UsageError("--until is before --since")
        owner = args.owner
        if owner is None:
            user = _gh(gh, "user")
            owner = user.get("login") if isinstance(user, dict) else None
        if not (isinstance(owner, str) and LOGIN.match(owner)):
            raise UsageError("cannot tell whose repos to read; pass --owner LOGIN")
        try:
            probe = subprocess.run([gh, "api", f"users/{owner}/settings/billing/usage"], capture_output=True, text=True)
        except OSError as e:
            raise UsageError(f"cannot run `{gh}` ({e.strerror or type(e).__name__}); install the GitHub CLI or pass --gh PATH")
        status = re.search(r"\(HTTP (\d{3})\)", probe.stderr)
        billing: int | str = "ok" if probe.returncode == 0 else int(status.group(1)) if status else "error"

        repos, _ = _gh_pages(gh, "user/repos?affiliation=owner", None)
        lines: list[dict[str, Any]] = []
        run_count = job_count = 0
        names = []
        for r in repos:
            if not (isinstance(r, dict) and isinstance(r.get("full_name"), str) and REPO_NAME.match(r["full_name"])
                    and isinstance(r.get("private"), bool)):
                raise UsageError("a repo in the list has no usable full_name and private")
            names.append((r["full_name"], r["private"]))
        names.sort()
        for name, private in names:
            runs = _repo_runs(gh, name, since - timedelta(days=RUN_LEAD_DAYS), until - timedelta(days=1))
            repo_lines: list[dict[str, Any]] = []
            kept = 0
            for run in sorted({r["id"]: r for r in runs}.values(), key=lambda r: r["id"]):
                updated = _utc_time(run.get("updated_at"), f"a run in {name}", "updated_at")
                if updated is None or updated.date() < since:
                    continue
                jobs, _ = _gh_pages(gh, f"repos/{name}/actions/runs/{run['id']}/jobs?filter=all", "jobs")
                workflow = run.get("path") or run.get("name")
                if not isinstance(workflow, str):
                    raise UsageError(f"a run in {name} has no workflow path")
                repo_lines.append({"kind": "run", "repo": name, "run": run["id"], "workflow": workflow.split("@", 1)[0], "jobs": len(jobs)})
                repo_lines.extend({"kind": "job", "repo": name, "run": run["id"], "started_at": j.get("started_at"),
                                   "completed_at": j.get("completed_at"), "status": j.get("status"),
                                   "conclusion": j.get("conclusion"), "labels": j.get("labels") or [],
                                   "ran": bool(j.get("runner_name"))} for j in jobs)
                kept += 1
                job_count += len(jobs)
            lines.append({"kind": "repo", "repo": name, "private": private, "runs": kept})
            lines.extend(repo_lines)
            run_count += kept
        head = {"kind": "fetch", "owner": owner, "since": since.isoformat(), "until": until.isoformat(),
                "fetched": today.isoformat(), "billing_usage_api": billing}
        tail = {"kind": "end", "repos": len(names), "runs": run_count, "jobs": job_count}
        out = Path(args.out)
        if not out.parent.is_dir():
            raise UsageError(f"not a directory: {out.parent}")
        fd, tmp = tempfile.mkstemp(dir=str(out.parent), prefix=".actions-fetch-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write("".join(json.dumps(line) + "\n" for line in [head, *lines, tail]))
            os.replace(tmp, out)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise
    except UsageError as e:
        print(f"books.py: {e}", file=sys.stderr)
        return 2
    print(f"fetched {len(names)} repos, {run_count} runs, {job_count} jobs; billing usage API: "
          + (f"HTTP {billing}" if isinstance(billing, int) else billing))
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

RUN_EVIDENCE = "ledger-run:{source}:{run_id}"
MICROS = Decimal(1000000)


@dataclass
class SealedRun:
    run_id: str
    sealed_date: str
    spend: list[dict[str, Any]]
    charter: dict[str, Any] | None


class RunRefused(Exception):
    pass


def _whole(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def _run_entries(path: Path) -> list[dict[str, Any]]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as e:
        raise RunRefused(f"cannot read {path.name} ({getattr(e, 'strerror', None) or type(e).__name__})")
    entries = []
    for n, line in enumerate(lines, 1):
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            raise RunRefused(f"ledger.jsonl line {n} is not JSON")
        if not isinstance(entry, dict):
            raise RunRefused(f"ledger.jsonl line {n} is not an entry")
        entries.append(entry)
    return entries


def _charter(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    text = path.read_text(encoding="utf-8")
    parts = text.split("---\n")
    if not text.startswith("---\n") or len(parts) < 3:
        raise RunRefused("charter.md has no front matter")
    try:
        doc = parse_yaml(parts[1])
    except YamlError as e:
        raise RunRefused(f"charter.md front matter line {e.line + 1}: {e.message}")
    if not isinstance(doc, dict):
        raise RunRefused("charter.md front matter is not a map")
    return doc


def read_sealed_run(repo: Path, run_id: str, indexed: set[str]) -> SealedRun:
    if not RUN_ID.match(run_id):
        raise RunRefused("not an agent-ledger run id like 2026-01-05-demo")
    folder = repo / ".audit" / "runs" / run_id
    if not (folder / "ledger.jsonl").is_file():
        raise RunRefused("no such run (no .audit/runs/<run>/ledger.jsonl)")
    entries = _run_entries(folder / "ledger.jsonl")
    if not entries or entries[-1].get("type") != "seal" or run_id not in indexed:
        raise RunRefused("not sealed: a run is booked only after `ledger seal` closes it")
    return SealedRun(run_id, str(entries[-1].get("ts", ""))[:10],
                     [e for e in entries if e.get("type") == "spend"], _charter(folder / "charter.md"))


def _usd(v: Any) -> str:
    if isinstance(v, bool) or not isinstance(v, (int, float, str)):
        return ""
    try:
        d = Decimal(str(v))
    except InvalidOperation:
        return ""
    return _m(d) if d.is_finite() and d >= 0 else ""


def _count(v: Any) -> str:
    return str(v) if _whole(v) else ""


def _staffing(charter: dict[str, Any]) -> str:
    staff = charter.get("staffing")
    if not isinstance(staff, list):
        return ""
    parts = []
    for s in staff:
        if isinstance(s, dict):
            parts.append(f"{s.get('role', '?')} {s.get('tool', '?')}/{s.get('model', '?')} x{s.get('count', '?')}")
    return "; ".join(parts)


def run_cells(source: str, run: SealedRun) -> tuple[dict[str, str], list[int]]:
    """One `run` row, and the seqs of spend entries left out of the actual because their usd_micros
    is missing or not a whole number (the same rule as `ledger spend`)."""
    micros = [e["data"]["usd_micros"] for e in run.spend
              if isinstance(e.get("data"), dict) and _whole(e["data"].get("usd_micros"))]
    uncounted = [e.get("seq") for e in run.spend
                 if not (isinstance(e.get("data"), dict) and _whole(e["data"].get("usd_micros")))]

    def total(key: str) -> str:
        vals = [e["data"][key] for e in run.spend if isinstance(e.get("data"), dict) and _whole(e["data"].get(key))]
        return str(sum(vals)) if vals else ""

    c = run.charter or {}
    est = c.get("estimate") if isinstance(c.get("estimate"), dict) else {}
    bud = c.get("budget") if isinstance(c.get("budget"), dict) else {}
    tier = c.get("tier")
    wall = est.get("wall_clock")
    cells = {
        "sealed_date": run.sealed_date, "source": source, "run_id": run.run_id, "row_type": "run",
        "tier": str(tier) if tier in (1, 2, 3) and not isinstance(tier, bool) else "",
        "staffing": _staffing(c),
        "estimate_usd": _usd(est.get("usd")), "estimate_tokens": _count(est.get("tokens")),
        "estimate_wall_clock": wall if isinstance(wall, str) else "",
        "budget_usd": _usd(bud.get("usd")), "budget_tokens": _count(bud.get("tokens")),
        "actual_usd": _m(Decimal(sum(micros)) / MICROS) if micros else "",
        "actual_tokens": total("tokens"), "actual_wall_s": total("wall_s"),
        "spend_entries": str(len(run.spend)),
        "estimated_entries": str(sum(1 for e in run.spend
                                     if isinstance(e.get("data"), dict) and e["data"].get("estimate") is True)),
        "evidence": RUN_EVIDENCE.format(source=source, run_id=run.run_id),
    }
    return cells, [s for s in uncounted if isinstance(s, int)]


def _source_name(repo: Path) -> str:
    try:
        url = _git(repo, "remote", "get-url", "origin")
    except OSError:
        url = None
    if url is not None and url.returncode == 0:
        name = url.stdout.decode("utf-8", "replace").strip().rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1]
        name = name[:-4] if name.endswith(".git") else name
        if SOURCE.match(name):
            return name
    return repo.resolve().name


def _indexed(repo: Path) -> set[str]:
    path = repo / ".audit" / "INDEX.jsonl"
    if not path.is_file():
        return set()
    out = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(entry, dict) and isinstance(entry.get("run_id"), str):
            out.add(entry["run_id"])
    return out


def cmd_runs(args: argparse.Namespace) -> int:
    books_dir, repo = Path(args.books_dir), Path(args.repo_dir)
    for given, path in ((args.books_dir, books_dir), (args.repo_dir, repo)):
        if not path.is_dir():
            print(f"books.py: not a directory: {given}", file=sys.stderr)
            return 2
    source = args.source or _source_name(repo)
    if not SOURCE.match(source):
        print(f"books.py: --source must be a repo name (letters, digits, '.', '_', '-'), got {source!r}", file=sys.stderr)
        return 2
    try:
        verify = subprocess.run([args.ledger, "verify", "--root", str(repo)], capture_output=True, text=True)
    except OSError as e:
        print(f"books.py: cannot run `{args.ledger} verify` ({e.strerror or type(e).__name__}); "
              "install agent-ledger or pass --ledger PATH", file=sys.stderr)
        return 2
    if verify.returncode != 0:
        for line in (verify.stdout + verify.stderr).strip().splitlines()[-20:]:
            print(f"  {line}")
        print(f"refused: `ledger verify` failed on {source} (exit {verify.returncode}), so no run there is booked")
        return 1

    indexed = _indexed(repo)
    runs_dir = repo / ".audit" / "runs"
    named = list(dict.fromkeys(args.run or []))
    if named:
        run_ids = named
    elif runs_dir.is_dir():
        run_ids = sorted(p.name for p in runs_dir.iterdir() if p.is_dir())
    else:
        run_ids = []
    rows: list[dict[str, str]] = []
    refused: list[dict[str, str]] = []
    no_spend: list[str] = []
    uncounted: dict[str, list[int]] = {}
    for run_id in run_ids:
        try:
            run = read_sealed_run(repo, run_id, indexed)
        except RunRefused as e:
            refused.append({"run_id": run_id, "reason": str(e)})
            continue
        cells, left_out = run_cells(source, run)
        if left_out:
            uncounted[run_id] = left_out
        if not run.spend and cells["estimate_usd"] == "":
            no_spend.append(run_id)
        else:
            rows.append(cells)

    code, fresh, skipped = append_cells(books_dir, rows, write=not args.dry_run, book=RUNS)
    if code != 0:
        return code
    report = {"source": source, "dry_run": args.dry_run, "runs_read": len(run_ids),
              "rows_added": len(fresh), "rows_skipped": skipped, "refused": refused,
              "no_spend": no_spend, "uncounted_entries": uncounted, "rows": fresh}
    print(json.dumps(report, indent=2) if args.json else render_runs(report))
    refused_named = named and refused
    unreadable = any(not r["reason"].startswith("not sealed") for r in refused)
    return 1 if refused_named or unreadable else 0


def render_runs(s: dict[str, Any]) -> str:
    verb = "that would be added" if s["dry_run"] else "added"
    out = [f"Runs read in {s['source']}: {s['runs_read']}",
           f"Rows {verb}: {s['rows_added']}, skipped: {s['rows_skipped']} (run already in ledger/runs.csv)"]
    for r in s["refused"]:
        out.append(f"  refused {r['run_id']}: {r['reason']}")
    if s["no_spend"]:
        out.append(f"  no spend entry and no charter estimate, not booked: {len(s['no_spend'])} runs")
    for run_id, seqs in s["uncounted_entries"].items():
        out.append(f"  {run_id}: spend entries without a whole usd_micros, left out of the actual: seq "
                   + ", ".join(str(n) for n in seqs))
    for r in s["rows"]:
        est = f"${r['estimate_usd']}" if r["estimate_usd"] else "no estimate"
        act = f"${r['actual_usd']}" if r["actual_usd"] else "no actual"
        out.append(f"  {r['run_id']} (sealed {r['sealed_date']}): estimate {est}, actual {act}"
                   f" ({r['spend_entries']} spend entries, {r['estimated_entries']} estimated)")
    return "\n".join(out)


def cmd_check(args: argparse.Namespace) -> int:
    books_dir = Path(args.books_dir)
    if not books_dir.is_dir():
        print(f"books.py: not a directory: {args.books_dir}", file=sys.stderr)
        return 2
    books = load(books_dir, args.base)
    problems = run_checks(books)
    if args.today is None:
        today = date.today()
    elif _is_date(args.today):
        today = date.fromisoformat(args.today)
    else:
        print(f"books.py: --today must look like 2026-10-31, got {args.today!r}", file=sys.stderr)
        return 2
    warnings = run_warnings(books, today)
    for p in problems:
        print(p)
    for w in warnings:
        print(w)
    if problems:
        print(f"{len(problems)} problems" + (f", {len(warnings)} warning{'s' * (len(warnings) != 1)}" if warnings else ""))
        return 1
    note = f", {len(warnings)} warning{'s' * (len(warnings) != 1)}" if warnings else ""
    print(f"ok, {len(books.rows)} rows, 0 problems{note}")
    return 0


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


BRIEF_FORECAST_SHAPE = frozenset({"month", "as_of", "api_equivalent"})


def cmd_brief_check(args: argparse.Namespace) -> int:
    shapes = (frozenset({"month", "cash", "envelope"}),)
    try:
        forecasts = brief_embedded_summary(Path(args.brief).read_text(encoding="utf-8"), (BRIEF_FORECAST_SHAPE,))
    except (OSError, ValueError) as error:
        print(f"books.py: {error}", file=sys.stderr)
        return 2
    extra: list[Any] | None = None if forecasts is None else [forecasts]
    if args.books:
        books = Path(args.books)
        try:
            with open(books / LEDGER, encoding="utf-8", newline="") as handle:
                extra = (extra or []) + [[row.get(column) or "" for column in ("billed_cost", "api_equivalent_cost")]
                                         for row in csv.DictReader(handle)]
            earlier = sorted(p for p in (books / "briefs").glob("2*.md") if p.name < Path(args.brief).name)
            if earlier:
                extra.append(brief_embedded_summary(earlier[-1].read_text(encoding="utf-8"), shapes))
        except OSError as error:
            print(f"books.py: {error}", file=sys.stderr)
            return 2
    return brief_check_run("books.py", args.brief, args.summary, "Decision", 5, shapes, extra)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="books.py", description="Work with the CFO's books.")
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check", help="validate the books")
    check.add_argument("books_dir", metavar="BOOKS_DIR")
    check.add_argument("--base", metavar="REF", help="fail if a ledger line at REF changed or was removed")
    check.add_argument("--today", metavar="YYYY-MM-DD", help=argparse.SUPPRESS)  # tests fix the date
    check.set_defaults(func=cmd_check)
    append = sub.add_parser("append", help="add ledger rows that are not already there, if the result passes check")
    append.add_argument("books_dir", metavar="BOOKS_DIR")
    append.add_argument("rows_csv", metavar="ROWS_CSV")
    append.add_argument("--book", choices=("charges", "runs", "actions"), default="charges",
                        help="ledger/charges.csv (default), ledger/runs.csv for an adjustment row, or ledger/actions.csv for a row a week's import missed")
    append.set_defaults(func=cmd_append)
    summary = sub.add_parser("summary", help="report one month: cash, envelope, run-rate, renewals, unknowns")
    summary.add_argument("books_dir", metavar="BOOKS_DIR")
    summary.add_argument("--month", required=True, metavar="YYYY-MM")
    summary.add_argument("--as-of", metavar="YYYY-MM-DD", help="today by default; fixes the renewals window")
    summary.add_argument("--json", action="store_true")
    summary.set_defaults(func=cmd_summary)
    fc = sub.add_parser("forecast", help="what a month costs from drivers: a cash line and API-equivalent lines per tier, never summed")
    fc.add_argument("books_dir", metavar="BOOKS_DIR")
    fc.add_argument("--month", metavar="YYYY-MM", help="the month of --as-of by default")
    fc.add_argument("--as-of", metavar="YYYY-MM-DD", help="today by default; ends the 28-day window and sets the renewals window")
    fc.add_argument("--runs", action="append", type=_tier_rate, metavar="TIER=PER_WEEK",
                    help="add this many runs a week to the tier's observed rate (repeatable, one per tier)")
    fc.add_argument("--ranges", action="store_true",
                    help=f"add P50 and P90 per month for each tier with {RANGE_MIN_RUNS} or more priced runs, and the chance over api_equivalent_cap")
    fc.add_argument("--seed", type=int, metavar="N", help=f"seed for --ranges' draws ({RANGE_SEED} by default)")
    fc.add_argument("--json", action="store_true")
    fc.set_defaults(func=cmd_forecast)
    cc = sub.add_parser("claude-code", help="price local Claude Code usage at API rates, one row per project per ISO week")
    cc.add_argument("books_dir", metavar="BOOKS_DIR")
    cc.add_argument("--since", required=True, metavar="YYYY-MM-DD", help="rounded down to its Monday")
    cc.add_argument("--logs", default="~/.claude/projects", metavar="DIR")
    cc.add_argument("--until", metavar="YYYY-MM-DD", help="today by default; only weeks ending before it are written")
    cc.add_argument("--dry-run", action="store_true", help="print totals and the rows, write nothing")
    cc.add_argument("--json", action="store_true")
    cc.set_defaults(func=cmd_claude_code)
    vc = sub.add_parser("vercel", help="turn Vercel FOCUS billing JSONL into weekly rows, one per project per ISO week")
    vc.add_argument("books_dir", nargs="?", metavar="BOOKS_DIR")
    vc.add_argument("focus_jsonl", nargs="?", metavar="FOCUS_JSONL", help="output of `vercel api /v1/billing/charges`")
    vc.add_argument("--week", metavar="MONDAY", help="print that Monday's Pacific week (UTC start, UTC end, offsets) and exit; reads no books")
    vc.add_argument("--through", metavar="YYYY-MM-DD", help="today (UTC) by default; only weeks ending before it are written")
    vc.add_argument("--dry-run", action="store_true", help="print the report and the rows, write nothing")
    vc.add_argument("--json", action="store_true")
    vc.set_defaults(func=cmd_vercel)
    rn = sub.add_parser("runs", help="book sealed agent-ledger runs from a repo: estimate beside actual, one row per run")
    rn.add_argument("books_dir", metavar="BOOKS_DIR")
    rn.add_argument("repo_dir", metavar="REPO_DIR", help="a repo whose .audit/ holds agent-ledger runs")
    rn.add_argument("--run", action="append", metavar="RUN_ID", help="book only this run (repeatable); every sealed run by default")
    rn.add_argument("--source", metavar="NAME", help="the repo's name in the books; its origin remote's name by default")
    rn.add_argument("--ledger", default="ledger", metavar="PATH", help="the agent-ledger CLI (default: ledger on PATH)")
    rn.add_argument("--dry-run", action="store_true", help="print the report and the rows, write nothing")
    rn.add_argument("--json", action="store_true")
    rn.set_defaults(func=cmd_runs)
    af = sub.add_parser("actions-fetch", help="read GitHub Actions jobs with the gh CLI into a JSONL file; reads no books")
    af.add_argument("--since", required=True, metavar="MONDAY", help="the first day to count (a Monday)")
    af.add_argument("--until", metavar="MONDAY", help="the day to stop before (a Monday); this week's Monday by default")
    af.add_argument("--out", required=True, metavar="FILE", help="written whole or not at all")
    af.add_argument("--owner", metavar="LOGIN", help="the account whose billing is probed; gh's own login by default")
    af.add_argument("--gh", default="gh", metavar="PATH", help="the GitHub CLI (default: gh on PATH)")
    af.set_defaults(func=cmd_actions_fetch)
    ac = sub.add_parser("actions", help="turn an actions-fetch file into weekly rows of Actions minutes and gross dollars")
    ac.add_argument("books_dir", metavar="BOOKS_DIR")
    ac.add_argument("fetch_jsonl", metavar="FETCH_JSONL", help="output of `actions-fetch`")
    ac.add_argument("--through", metavar="YYYY-MM-DD", help="today (UTC) by default; only weeks ending before it are written")
    ac.add_argument("--dry-run", action="store_true", help="print the report and the rows, write nothing")
    ac.add_argument("--json", action="store_true")
    ac.set_defaults(func=cmd_actions)
    hs = sub.add_parser("history", help="how far past estimates were from actuals, for runs of one tier")
    hs.add_argument("books_dir", metavar="BOOKS_DIR")
    hs.add_argument("--tier", required=True, type=int, choices=(1, 2, 3))
    hs.add_argument("--roles", metavar="ROLES", help="narrow to runs staffed with exactly these roles, like judgment,code,reviewers")
    hs.add_argument("--typical", metavar="USD", type=_usd_arg,
                    help="the typical figure to scale, when it is not the median actual; prints typical times the highest ratio")
    hs.add_argument("--json", action="store_true")
    hs.set_defaults(func=cmd_history)
    bc = sub.add_parser("brief-check", help="fail when a number in a brief is not in the summary JSON it embeds, or its decisions pass 5")
    bc.add_argument("brief", metavar="BRIEF")
    bc.add_argument("--summary", metavar="FILE", help="the summary JSON to check against; by default every fenced JSON block of the brief that has the summary's top-level keys. Skipped: dates, times, week ids, #ids, URLs, code, version labels, numbers of ten digits or more")
    bc.add_argument("--books", metavar="BOOKS_DIR", help="also accept the ledger's billed_cost and api_equivalent_cost values and the summary of the latest earlier brief in BOOKS_DIR/briefs")
    bc.set_defaults(func=cmd_brief_check)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
