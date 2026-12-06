"""beau-help's catalog is one short line per skill, and make check fails when it is stale."""
import contextlib
import importlib.util
import io
import tempfile
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("kitgen", ROOT / "tools/kitgen.py")
kitgen = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kitgen)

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


if __name__ == "__main__":
    unittest.main()
