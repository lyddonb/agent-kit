#!/usr/bin/env python3
"""Run only the tests a change can break.

    affected_tests.py --base origin/main -- python -m unittest discover -s {tests}

{tests} becomes `tests` for a full run, or a temporary folder holding links to the selected
modules. The change is everything since the branch left BASE, uncommitted and untracked files
included. The run is full when BASE is empty or unreadable, on main, when nothing changed, and
when any changed path is not covered below.

Standard library only.
"""
import argparse
import fnmatch
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Run for every change: each takes seconds, and each covers the whole repo or the repo's own tools.
ALWAYS = (
    "test_affected_tests",
    "test_cases",
    "test_check_versions",
    "test_kitgen_catalog",
    "test_risk_lifecycle_doc",
    "test_validate_commands",
    "test_whats_new",
)

# Source path prefix -> the test modules that read it, directly or through another skill's script.
TESTS_FOR = {
    "plugins/architecture/skills/arch-books/": ("test_arch_*", "test_brief_check"),
    "plugins/cfo/skills/cfo-books/": ("test_books*", "test_brief_check", "test_weekly_claude_code"),
    "plugins/bstack/hooks/": ("test_commit_gate", "test_leak_gate", "test_push_gate", "test_stop_checks"),
    "plugins/bstack/skills/beau-mode/": (
        "test_check_plan", "test_pr_ready", "test_role", "test_second_opinion", "test_sweep"),
    "plugins/bstack/skills/context-audit/": ("test_arch_daily_survey", "test_arch_survey", "test_context_audit"),
    "plugins/bstack/skills/debrief/": ("test_debrief", "test_receipt_script"),
    "plugins/bstack/skills/local-ci/": ("test_local_ci*",),
    "plugins/bstack/skills/no-comments/": ("test_comments",),
    "plugins/bstack/skills/parallel-next/": ("test_inflight", "test_next", "test_roadmap"),
    "plugins/bstack/skills/qualitydirector/": (
        "test_quality*", "test_brief_check", "test_leak_gate", "test_local_ci*", "test_weekly_claude_code"),
    "plugins/bstack/skills/root-cause/": ("test_rootcause",),
    "plugins/bstack/skills/scaffold-product/": ("test_check_product*", "test_receipt_script"),
    "plugins/bstack/skills/state-machines/": ("test_arch_register", "test_check_machine"),
    "plugins/bstack/skills/verify-work/": ("test_checklist", "test_receipt_script", "test_test_guard"),
    "plugins/bstack/skills/waiting-on-me/": (
        "test_arch_survey", "test_inflight", "test_next", "test_roadmap", "test_waiting"),
    ".agents/checklist.json": ("test_checklist",),
    "tests/fixtures/briefs/": ("test_brief_check",),
    "tests/fixtures/pr_ready/": ("test_pr_ready",),
}

# Paths only the ALWAYS modules read. Files listed in .generated and Markdown under plugins/
# that no row above claims count too.
NO_OWN_TESTS = (
    ".audit/", ".changes/", ".generated", "cases/", "docs/", "changes.yaml", "kit.yaml",
    "HUMAN_TASKS.md", "IDEAS.md", "LICENSE", "README.md", "REVIEW.md", "ROADMAP.md",
    "THIRD_PARTY_NOTICES.md",
)

_TEST_FILE = re.compile(r"tests/(test_\w+)\.py")
_IMPORT = re.compile(r"^\s*(?:from|import)\s+(test_\w+)", re.MULTILINE)


def matching(patterns, modules):
    return {m for m in modules for p in patterns if fnmatch.fnmatchcase(m, p)}


def importers(module, sources):
    """module and every test module that imports it, directly or not."""
    found, queue = {module}, [module]
    while queue:
        target = queue.pop()
        for name, text in sources.items():
            if name not in found and target in _IMPORT.findall(text):
                found.add(name)
                queue.append(name)
    return found


def tests_for_path(path, sources, generated):
    """The modules one changed path selects beyond ALWAYS, or None when only a full run is safe."""
    test = _TEST_FILE.fullmatch(path)
    if test:
        return importers(test.group(1), sources) & set(sources)
    if path in generated:
        return set()
    for prefix, patterns in TESTS_FOR.items():
        if path.startswith(prefix):
            return matching(patterns, sources)
    if any(path.startswith(p) if p.endswith("/") else path == p for p in NO_OWN_TESTS):
        return set()
    if path.startswith("plugins/") and path.endswith(".md"):
        return set()
    return None


def select(changed, sources, generated):
    """(modules to run, "") or (None, why the run is full)."""
    chosen = matching(ALWAYS, sources)
    for path in changed:
        tests = tests_for_path(path, sources, generated)
        if tests is None:
            return None, f"{path} can affect any test"
        chosen |= tests
    return chosen, ""


def _git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True).stdout


def changed_paths(root, base):
    """(changed paths, "") or (None, why they cannot be trusted to narrow the run)."""
    if not base:
        return None, "no base to compare with"
    try:
        if _git(root, "branch", "--show-current").strip() == "main":
            return None, "on main"
        fork = _git(root, "merge-base", base, "HEAD").strip()
        tracked = _git(root, "diff", "--name-only", "--no-renames", "-z", fork)
        untracked = _git(root, "ls-files", "--others", "--exclude-standard", "-z")
    except (OSError, subprocess.CalledProcessError):
        return None, f"git could not compare with {base}"
    paths = sorted({p for p in (tracked + untracked).split("\0") if p})
    return (paths, "") if paths else (None, f"nothing changed since {base}")


def _run(root, command, tests_dir, env=None):
    return subprocess.run([tests_dir if a == "{tests}" else a for a in command], cwd=root, env=env).returncode


def main(argv=None, root=ROOT):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--base", default="origin/main", help="compare with this ref; empty runs everything")
    ap.add_argument("command", nargs="+", help="the test command, with {tests} where the folder goes")
    args = ap.parse_args(argv)
    tests = root / "tests"
    sources = {p.stem: p.read_text() for p in sorted(tests.glob("test_*.py"))}
    changed, why = changed_paths(root, args.base)
    chosen = None
    if changed is not None:
        listing = root / ".generated"
        generated = set(listing.read_text().split()) if listing.is_file() else set()
        chosen, why = select(changed, sources, generated)
    if chosen is None:
        print(f"affected_tests: running all {len(sources)} test modules: {why}", file=sys.stderr, flush=True)
        return _run(root, args.command, "tests")
    print(f"affected_tests: running {len(chosen)} of {len(sources)} test modules for "
          f"{len(changed)} changed paths: {' '.join(sorted(chosen))}", file=sys.stderr, flush=True)
    with tempfile.TemporaryDirectory(prefix="affected-tests-") as staged:
        for name in chosen:
            os.symlink(tests / f"{name}.py", Path(staged) / f"{name}.py")
        path = os.pathsep.join(filter(None, [str(tests), os.environ.get("PYTHONPATH")]))
        return _run(root, args.command, staged, dict(os.environ, PYTHONPATH=path))


if __name__ == "__main__":
    sys.exit(main())
