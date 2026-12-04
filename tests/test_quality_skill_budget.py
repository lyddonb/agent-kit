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
    "uv": {"--python", "--no-project"},
    "pytest": {"--junitxml"},
    "gh": {"--paginate", "--jq"},
    "git": {"--depth"},
    "the cfo weekly job": {"--quality-repo"},
}
FOREIGN = set().union(*OTHER_TOOLS_FLAGS.values())
FLAG_RE = re.compile(r"(?<![\w-])(--[a-z][a-z0-9-]*)")
HELP_REF_RE = re.compile(r"quality\.py help ([a-z-]+)|`Q help ([a-z-]+)`")


def argparse_flags() -> set[str]:
    flags = {"--help"} | FOREIGN
    original = argparse.ArgumentParser.add_argument

    def spy(self, *names, **kw):
        flags.update(n for n in names if n.startswith("--"))
        return original(self, *names, **kw)

    argparse.ArgumentParser.add_argument = spy
    try:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.suppress(SystemExit):
            quality.main(["check", "--help"])
    finally:
        argparse.ArgumentParser.add_argument = original
    return flags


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

    def test_help_topics_named_in_docs_exist(self):
        for path in [SKILL, *REFERENCES]:
            for m in HELP_REF_RE.finditer(path.read_text()):
                topic = m.group(1) or m.group(2)
                self.assertIn(topic, quality.HELP_TOPICS, f"{path.name} points at help topic {topic}, which does not exist")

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
