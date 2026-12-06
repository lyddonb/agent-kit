"""beau-help's catalog is one short line per skill, and make check fails when it is stale."""
import contextlib
import importlib.util
import io
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("kitgen", ROOT / "tools/kitgen.py")
kitgen = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kitgen)
vspec = importlib.util.spec_from_file_location("validate", ROOT / "tools/validate.py")
validate = importlib.util.module_from_spec(vspec)
sys.modules["validate"] = validate
vspec.loader.exec_module(validate)

CATALOG = "plugins/bstack/skills/beau-help/references/catalog.md"


def plugin_with(skills: dict[str, str]) -> Path:
    pdir = Path(tempfile.mkdtemp())
    for name, frontmatter in skills.items():
        d = pdir / "skills" / name
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(f"---\nname: {name}\n{frontmatter}\n---\n\nbody\n")
    return pdir


class CatalogTest(unittest.TestCase):
    def catalog(self, skills):
        pdir = plugin_with(skills)
        return kitgen.help_catalog([({"name": "p", "version": "1.0.0"}, pdir)])

    def test_description_is_cut_to_its_first_sentence(self):
        text = self.catalog({"a": "description: Does the thing. Use when you need the thing. Also more."})
        self.assertIn("- `a`: Does the thing.\n", text)
        self.assertNotIn("Use when", text)

    def test_short_field_replaces_the_description(self):
        text = self.catalog({"a": "description: Long first sentence that runs on. Second.\nshort: Tiny line."})
        self.assertIn("- `a`: Tiny line.\n", text)
        self.assertNotIn("Long first sentence", text)

    def test_first_sentence_keeps_a_description_with_no_stop(self):
        self.assertEqual(kitgen.first_sentence("No stop here"), "No stop here")
        self.assertEqual(kitgen.first_sentence("Use e.g. a thing. Next."), "Use e.g. a thing.")

    def test_first_sentence_ends_at_etc_and_at_a_closing_quote(self):
        self.assertEqual(kitgen.first_sentence("Supports hooks, skills, etc. Use it now."), "Supports hooks, skills, etc.")
        self.assertEqual(kitgen.first_sentence('Ask "Ready?" Then proceed.'), 'Ask "Ready?"')

    def test_first_sentence_does_not_split_after_abbreviations(self):
        for text in ("Run tools (e.g. a linter) now. Next.", "Prove it, i.e. run it. Next.",
                     "Ask Mr. Smith about it. Next.", "Pros vs. Cons are listed. Next."):
            self.assertEqual(kitgen.first_sentence(text), text.rsplit(". Next.", 1)[0] + ".")

    def test_catalog_on_disk_is_not_stale(self):
        files = kitgen.generate(kitgen.load_kit(), kitgen.load_principles(), kitgen.load_changes())
        self.assertEqual((ROOT / CATALOG).read_text(), files[CATALOG])

    def test_stale_catalog_fails_check(self):
        real = kitgen.generate

        def stale(*args, **kwargs):
            files = real(*args, **kwargs)
            files[CATALOG] += "- `ghost`: a skill added since the last make gen.\n"
            return files

        with unittest.mock.patch.object(kitgen, "generate", stale), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(kitgen.main(["--check"]), 1)
        self.assertIn(CATALOG, err.getvalue())


class ShortFieldValidationTest(unittest.TestCase):
    def errors(self, short_line: str) -> list[str]:
        root = Path(tempfile.mkdtemp())
        skill = root / "skills" / "a" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text(f"---\nname: a\ndescription: Does a thing for you. Use when you need the thing done.\n{short_line}\n---\n\nbody\n")
        report = validate.Report()
        with unittest.mock.patch.object(validate, "ROOT", root):
            validate.check_skill(skill, report)
        return [e for e in report.errors + report.warnings if "short" in e]

    def test_a_string_within_the_limit_passes(self):
        self.assertEqual(self.errors("short: Does a thing."), [])

    def test_a_list_fails(self):
        self.assertTrue(self.errors("short: [one, two]"))

    def test_a_number_fails(self):
        self.assertTrue(self.errors("short: 42"))

    def test_an_empty_string_fails(self):
        self.assertTrue(self.errors('short: ""'))

    def test_a_string_over_160_characters_fails(self):
        self.assertTrue(self.errors("short: " + "x" * 161))
        self.assertEqual(self.errors("short: " + "x" * 160), [])


class RepoCatalogTest(unittest.TestCase):
    def lines(self):
        text = (ROOT / CATALOG).read_text()
        return dict(line[3:].split("`: ", 1) for line in text.splitlines() if line.startswith("- `"))

    def test_every_skill_line_says_what_it_is_for(self):
        thin = {name: line for name, line in self.lines().items() if len(line.split()) < 6}
        self.assertEqual(thin, {}, "a skill line under 6 words needs a short: field")

    def test_a_flaky_test_leads_to_qualitydirector(self):
        self.assertIn("flaky", self.lines()["qualitydirector"])

    def test_catalog_is_under_a_third_of_the_full_descriptions_it_replaced(self):
        self.assertLess(len((ROOT / CATALOG).read_bytes()), 24789 // 3)


if __name__ == "__main__":
    unittest.main()
