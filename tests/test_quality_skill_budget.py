"""The qualitydirector skill loads whole each time it runs, so its size is budgeted, and the flags it
names must be ones quality.py's argparse has. The command reference lives in `quality.py help TOPIC`."""
import argparse
import contextlib
import importlib.util
import io
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKILL_DIR = ROOT / "plugins/bstack/skills/qualitydirector"
SKILL = SKILL_DIR / "SKILL.md"
REFERENCES = sorted((SKILL_DIR / "references").glob("*.md"))

SKILL_BUDGET_BYTES = 20_000

spec = importlib.util.spec_from_file_location("quality_for_budget", SKILL_DIR / "scripts/quality.py")
quality = importlib.util.module_from_spec(spec)
spec.loader.exec_module(quality)

OTHER_TOOLS_FLAGS = {
    "uv": {"--python", "--no-project", "--with"},
    "pytest": {"--junitxml"},
    "coverage json": {"--show-contexts"},
    "gh": {"--paginate", "--jq"},
    "git": {"--depth"},
    "the cfo weekly job": {"--quality-repo"},
}
FOREIGN = set().union(*OTHER_TOOLS_FLAGS.values())
FLAG_RE = re.compile(r"(?<![\w-])(--[a-z][a-z0-9-]*)")
HELP_REF_RE = re.compile(r"quality\.py help `?([a-z][a-z-]*)`?")
TOPIC_CELL_RE = re.compile(r"`Q help [^|]*")
TOPIC_NAME_RE = re.compile(r"`(?:Q help )?([a-z][a-z-]*)`")
ROW_RE = re.compile(r"^\| `([a-z][a-z-]*)[ `]")


def flags_by_command() -> dict[str, set[str]]:
    by: dict[str, set[str]] = {}
    original = argparse.ArgumentParser.add_argument

    def spy(self, *names, **kw):
        by.setdefault(self.prog.split()[-1], {"--help"}).update(n for n in names if n.startswith("--"))
        return original(self, *names, **kw)

    argparse.ArgumentParser.add_argument = spy
    try:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.suppress(SystemExit):
            quality.main(["check", "--help"])
    finally:
        argparse.ArgumentParser.add_argument = original
    return by


def argparse_flags() -> set[str]:
    return {"--help"} | FOREIGN | set().union(*flags_by_command().values())


def topic_refs(text: str) -> set[str]:
    refs = set(HELP_REF_RE.findall(text))
    for line in text.splitlines():
        if line.startswith("|"):
            for cell in TOPIC_CELL_RE.findall(line):
                refs.update(TOPIC_NAME_RE.findall(cell))
    return refs


class SkillBudget(unittest.TestCase):
    def test_skill_md_stays_under_its_byte_budget(self):
        size = len(SKILL.read_bytes())
        self.assertLessEqual(size, SKILL_BUDGET_BYTES,
                             f"SKILL.md is {size} bytes, over the {SKILL_BUDGET_BYTES} budget: move command, column and "
                             f"validation reference into a topic of `quality.py help` (HELP_TOPICS) and keep here only "
                             f"when to use a command, the order of a run and the judgment rules")

    def test_flags_named_in_skill_and_references_exist_in_argparse(self):
        known = argparse_flags()
        for path in [SKILL, *REFERENCES]:
            for flag in sorted(set(FLAG_RE.findall(path.read_text()))):
                self.assertIn(flag, known, f"{path.name} names {flag}, which no quality.py subcommand takes")

    def test_flags_named_in_help_topics_exist_in_argparse(self):
        known = argparse_flags()
        for topic, text in quality.HELP_TOPICS.items():
            for flag in sorted(set(FLAG_RE.findall(text))):
                self.assertIn(flag, known, f"help topic {topic} names {flag}, which no quality.py subcommand takes")

    def test_help_topics_named_in_docs_and_topics_exist(self):
        texts = {p.name: p.read_text() for p in [SKILL, *REFERENCES]}
        texts.update({f"help {k}": v for k, v in quality.HELP_TOPICS.items()})
        for name, text in texts.items():
            for topic in sorted(topic_refs(text) - {"TOPIC"}):
                self.assertTrue(topic in quality.HELP_TOPICS, f"{name} points at help topic {topic}, which does not exist")

    def test_flags_in_a_command_row_belong_to_that_command(self):
        by = flags_by_command()
        for line in SKILL.read_text().splitlines():
            m = ROW_RE.match(line)
            if not m or m.group(1) not in by:
                continue
            for flag in sorted(set(FLAG_RE.findall(line))):
                self.assertIn(flag, by[m.group(1)], f"SKILL.md's {m.group(1)} row names {flag}, which {m.group(1)} does not take")

    def test_the_checks_catch_a_bad_topic_and_a_misplaced_flag(self):
        self.assertIn("local-runz", topic_refs("| x | `Q help fetch`, `local-runz` |"))
        self.assertIn("visibilty", topic_refs("See `quality.py help visibilty`."))
        self.assertNotIn("--workers", flags_by_command()["check"])

    def test_every_command_names_topics_that_exist(self):
        for command, topics in quality.COMMAND_TOPICS.items():
            for topic in topics:
                self.assertIn(topic, quality.HELP_TOPICS, f"{command} points at missing topic {topic}")

    def test_books_topic_lists_every_books_column_set(self):
        books = quality.HELP_TOPICS["books"]
        for path, schema in quality.TABLE_SCHEMAS.items():
            self.assertIn(",".join(schema), books, f"help books does not list the columns of {path}")


if __name__ == "__main__":
    unittest.main()
