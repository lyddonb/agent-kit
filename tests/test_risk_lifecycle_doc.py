"""The risk lifecycle doc is generated from arch.py's TRANSITIONS, so `make check` fails when they drift."""
import contextlib
import importlib.util
import io
import tempfile
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LIFECYCLE = "plugins/architecture/skills/arch-books/references/risk-lifecycle.md"

spec = importlib.util.spec_from_file_location("kitgen", ROOT / "tools/kitgen.py")
kitgen = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kitgen)


def check():
    err = io.StringIO()
    with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
        code = kitgen.main(["--check"])
    return code, err.getvalue()


class RiskLifecycleDocTest(unittest.TestCase):
    def test_the_committed_doc_matches_transitions(self):
        _, err = check()
        self.assertNotIn(LIFECYCLE, err, f"kitgen --check finds the lifecycle doc up to date\n{err}")

    def test_a_changed_transition_makes_check_fail_on_the_doc(self):
        source = kitgen.ARCH_SCRIPT.read_text()
        legal = '    ("closed", "reopen"): "open",\n'
        self.assertIn(legal, source, "the fixture edits a transition that exists")
        with tempfile.TemporaryDirectory() as tmp:
            drifted = Path(tmp) / "arch.py"
            drifted.write_text(source.replace(legal, legal + '    ("closed", "rescore"): "closed",\n'))
            with unittest.mock.patch.object(kitgen, "ARCH_SCRIPT", drifted):
                code, err = check()
        self.assertEqual(code, 1, "a TRANSITIONS change the doc does not show fails kitgen --check")
        self.assertIn(f"{LIFECYCLE} (GENERATED block)", err, f"the failure names the lifecycle doc\n{err}")


if __name__ == "__main__":
    unittest.main()
