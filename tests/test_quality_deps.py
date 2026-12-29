"""Tests for the dependency register: `quality.py check`'s rules for BOOKS_DIR/deps.yaml and `quality.py audit-deps`,
which compares a repo clone with it. Everything runs through `main` on temp folders."""
import contextlib
import importlib.util
import io
import json
import os
import random
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = Path(os.environ.get("QUALITY_SCRIPT")
              or ROOT / "plugins/bstack/skills/qualitydirector/scripts/quality.py")

spec = importlib.util.spec_from_file_location("quality_deps", SCRIPT)
quality = importlib.util.module_from_spec(spec)
spec.loader.exec_module(quality)

GOOD = {"repo": "widgets", "package": "fetchlib", "scope": "dev", "why": "call a service", "replaces": "nothing",
        "added": "2026-01-10", "review_by": "2027-01-10"}


def run(*argv) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = quality.main([str(a) for a in argv])
        except SystemExit as e:
            code = e.code
    return code, out.getvalue(), err.getvalue()


def register(*rows: dict) -> str:
    if not rows:
        return "# the register\nversion: 1\ndeps: []\n"
    lines = ["version: 1", "deps:"]
    for row in rows:
        for n, (name, value) in enumerate(row.items()):
            lines.append(("  - " if n == 0 else "    ") + f"{name}: {json.dumps(value, ensure_ascii=False)}")
    return "\n".join(lines) + "\n"


def row(**changes) -> dict:
    return {**GOOD, **changes}


def workflow(*scripts: str, uses: tuple[str, ...] = ()) -> str:
    steps = "".join(f"      - uses: {use}\n" for use in uses)
    for script in scripts:
        steps += "      - run: |\n" + "".join(f"          {line}\n" for line in script.split("\n"))
    return "on: push\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n" + steps


class Folders(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = Path(tmp.name)
        self.books = self.top / "books-repo"
        (self.books / "books").mkdir(parents=True)
        for path, schema in quality.SCHEMAS.items():
            (self.books / path).write_text(",".join(schema) + "\n")
        self.clone = self.top / "clone"
        self.clone.mkdir()

    def deps(self, text: str | bytes) -> None:
        (self.books / "deps.yaml").write_bytes(text if isinstance(text, bytes) else text.encode())

    def put(self, rel: str, text: str) -> None:
        path = self.clone / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def check(self) -> tuple[int, str]:
        code, out, err = run("check", self.books)
        self.assertEqual(err, "")
        return code, out

    def audit(self, *rows: dict, expect: int = 0) -> dict:
        self.deps(register(*rows))
        code, out, err = run("audit-deps", self.clone, "--books", self.books, "--repo", "widgets", "--as-of", "2026-06-01",
                             "--json")
        self.assertEqual(code, expect, out + err)
        return json.loads(out)


def names(report: dict, key: str = "unregistered") -> list[str]:
    return [item.get("name", item.get("package")) for item in report[key]]


class Check(Folders):
    def refused(self, text: str | bytes, wanted: str) -> str:
        self.deps(text)
        code, out = self.check()
        self.assertEqual(code, 1, out)
        self.assertIn(wanted, out)
        self.assertTrue(out.startswith("deps.yaml:"), out)
        return out

    def accepted(self, text: str) -> None:
        self.deps(text)
        self.assertEqual(self.check(), (0, "ok, 0 rows, 0 problems\n"))

    def test_output_is_the_same_without_a_register_or_with_a_good_one(self):
        self.assertEqual(self.check(), (0, "ok, 0 rows, 0 problems\n"))
        for text in (register(), register(GOOD, row(package="@scope/tool", scope="ci"), row(package="owner/action"),
                                          row(repo="agent-ledger"), row(repo="other", scope="runtime"))):
            with self.subTest(text=text):
                self.accepted(text)

    def test_a_file_the_reader_cannot_take_is_one_problem_with_its_line(self):
        for text, wanted in (("version: 1\ndeps: [a: b]\n", "deps.yaml:2: "), ("version: 1\nversion: 1\n", "appears twice"),
                             (b"\xff\xfe", "not UTF-8"), ("", "no content"),
                             (register(GOOD).replace('"call a service"', "@scope"), "deps.yaml:6: "),
                             ("#" * (quality.MAX_WORKFLOW_BYTES + 1), "larger than")):
            with self.subTest(wanted=wanted):
                self.assertTrue(self.refused(text, wanted).endswith("1 problems\n"))

    def test_a_symlinked_or_unreadable_register_is_a_problem(self):
        (self.top / "real.yaml").write_text(register())
        (self.books / "deps.yaml").symlink_to(self.top / "real.yaml")
        code, out = self.check()
        self.assertEqual((code, "symbolic link" in out), (1, True), out)
        (self.books / "deps.yaml").unlink()
        (self.books / "deps.yaml").mkdir()
        self.assertIn("not a regular file", self.check()[1])

    def test_the_shape_of_the_file(self):
        for text, wanted in (("version: 1\n", "exactly `version` and `deps`"), (register() + "extra: 1\n", "exactly"),
                             ("- version\n", "exactly"), ("version: 2\ndeps: []\n", "version must be 1"),
                             ("version: 1\ndeps:\n", "deps must be a list"), ("version: 1\ndeps: none\n", "must be a list"),
                             ("version: 1\ndeps:\n  - fetchlib\n", "entry 1 (repo '?', package '?'): is not a map")):
            with self.subTest(text=text):
                self.refused(text, wanted)

    def test_each_entry_rule(self):
        cases = [
            ({"why": ""}, "why is empty"), ({"why": "  "}, "why is empty"), ({"why": ["a"]}, "why is not text"),
            ({"owner": "me"}, "unknown field 'owner'"), ({"repo": "Widgets"}, "repo must match"),
            ({"scope": "test"}, "scope must be one of runtime, dev, ci"),
            ({"repo": "agent-ledger", "scope": "runtime"}, "standard library only"),
            ({"added": "2026-02-30"}, "added must be a real date"), ({"review_by": "soon"}, "review_by must be a real date"),
            ({"review_by": "2026-01-10"}, "review_by must be after added"),
            ({"review_by": "2025-01-10"}, "review_by must be after added"),
            ({"why": "=1+1"}, "why starts with"), ({"replaces": "-"}, "replaces starts with"),
            ({"why": "@cmd"}, "why starts with"), ({"package": "@SUM(A1)"}, "package starts with"),
            ({"why": "a\u202eb"}, "why contains a control character"),
            *(({"package": name}, "package must be a bare name") for name in
              ("ruff>=1", "ruff==2", "not a name", " ruff", "ruff[x]", "https://x.invalid/z", "owner/", "ruff@1", "owner/action@v1", "@scope/tool@1.2")),
        ]
        for changes, wanted in cases:
            with self.subTest(changes=changes):
                out = self.refused(register(row(**changes)), wanted)
                self.assertIn("entry 1 (repo ", out)
                self.assertNotIn("\u202e", out)
        for name in quality.DEP_FIELDS:
            with self.subTest(missing=name):
                self.refused(register({k: v for k, v in GOOD.items() if k != name}), f"missing field {name}")

    def test_a_register_written_by_hand(self):
        self.accepted('# what each repo uses\nversion: 1\ndeps:\n  # tests\n  - repo: widgets\n    package: "@scope/name"  # npm\n'
                      '    scope: dev\n    why: render the pages, in tests\n    replaces: nothing\n    added: 2026-01-10\n'
                      '    review_by: 2027-01-10\n')

    def test_old_dates_are_not_a_problem(self):
        self.accepted(register(row(added="2020-01-01", review_by="2020-01-02")))

    def test_one_entry_per_repo_and_package_in_any_spelling(self):
        for first, second in (("Gear_Extras", "gear.extras"), ("Owner/Action", "owner/action"),
                              ("@Scope/Tool", "@scope/tool")):
            with self.subTest(first=first):
                self.refused(register(row(package=first), row(package=second)),
                             "entry 2 (repo 'widgets', package " + repr(second) + "): the same repo and package as entry 1")
                self.accepted(register(row(package=first), row(package=second, repo="other")))

    def test_a_bad_register_blocks_check_only(self):
        self.deps("version: 9\n")
        self.assertEqual(self.check()[0], 1)
        fetched = self.top / "fetched"
        fetched.mkdir()
        for argv in (("ingest", self.books, fetched), ("summary", self.books), ("fetch", self.books, self.top / "out")):
            with self.subTest(command=argv[0]), unittest.mock.patch.object(quality, "find_gh", return_value="gh"):
                bad = run(*argv)
                (self.books / "deps.yaml").rename(self.top / "aside")
                without = run(*argv)
                (self.top / "aside").rename(self.books / "deps.yaml")
                self.assertEqual(bad, without)
                self.assertNotIn("deps.yaml", bad[1] + bad[2])


INSTALL_FORMS = [
    ("pip install alpha", {"alpha"}, 0),
    ("pip3 install -U 'alpha>=1,<2' beta==2.0", {"alpha", "beta"}, 0),
    ('pip install "Alpha_Pkg[extra,more]; python_version > \'3\'"', {"alpha-pkg"}, 0),
    ("pip install alpha>=1.0 > log.txt 2>&1", {"alpha"}, 0),
    ("python -m pip install --upgrade alpha", {"alpha"}, 0),
    ("python3.12 -m pip install --index-url https://example.invalid/simple alpha", {"alpha"}, 0),
    (".venv/bin/pip install --target=build alpha", {"alpha"}, 0),
    ("uv pip install --system -p 3.12 alpha", {"alpha"}, 0),
    ("uv tool install alpha==1.0 --with beta", {"alpha", "beta"}, 0),
    ("uv tool run alpha check beta", {"alpha"}, 0),
    ("uvx alpha@0.4.1 check gamma", {"alpha"}, 0),
    ("uvx --python 3.12 --from alpha==1 alpha-cli gamma", {"alpha"}, 0),
    ("uv run --with alpha,beta --with=gamma --python 3.12 python -m unittest delta", {"alpha", "beta", "gamma"}, 0),
    ("uv run --no-project --with alpha pip install beta", {"alpha", "beta"}, 0),
    ("uv --quiet run --with alpha tool --with gamma", {"alpha"}, 0),
    ("pipx install alpha", {"alpha"}, 0),
    ("pipx run --spec alpha==2 alpha-cli gamma", {"alpha"}, 0),
    ("pipx run alpha gamma", {"alpha"}, 0),
    ("npm install -g alpha@1 @scope/tool@^2", {"alpha", "@scope/tool"}, 0),
    ("npm i --save-dev alpha && npm ci", {"alpha"}, 0),
    ("npm add alpha --no-audit", {"alpha"}, 0),
    ("npm --prefix web install mini.debounce", {"mini.debounce"}, 0),
    ("npx --yes alpha@latest --flag gamma", {"alpha"}, 0),
    ("npx -p alpha -p beta gamma", {"alpha", "beta"}, 0),
    ("pip install \\\n  alpha \\\n  beta", {"alpha", "beta"}, 0),
    ("# pip install nothing\npip install alpha  # pip install neither", {"alpha"}, 0),
    ("true; pip install alpha || pip install beta | tee log", {"alpha", "beta"}, 0),
    ("if true; then pip install alpha; fi\nDEBUG=1 sudo pip install beta", {"alpha", "beta"}, 0),
    ("pip install . && pip install -e . && pip install '.[dev]' && pip install --editable=.[a,b]", set(), 0),
    ("npm install\nnpm ci\nnpm run build\nuv sync --frozen\ntool -q", set(), 0),
    ("cat <<'EOF' > notes\nhello\nEOF\npip install alpha", {"alpha"}, 0),
    ("big=\"$(sizes \\\n  | grep '\"wide\"')\"\npip install alpha", {"alpha"}, 0),
    ('found="$(pip install alpha | grep "$(uvx beta)")"\nnpx gamma', {"alpha", "beta", "gamma"}, 0),
    ('found="$(pip install ")alpha" )"', set(), 1),
    ('found="`pip install alpha`"', set(), 1),
    ('pip install "$(cat list)" alpha', {"alpha"}, 1),
    ('found="$(pip install alpha"', set(), 1),
    ("uv pip install --python $(which python) alpha", {"alpha"}, 0),
    ("pip install --index-url $(show url | tr -d ' ') alpha", {"alpha"}, 0),
    ("pip install -t `pwd` alpha", {"alpha"}, 0),
    ("$(which pip) install alpha", set(), 1),
    ("(cd web && npm install alpha)\nfound=$(uvx beta)", {"alpha", "beta"}, 0),
    ("echo `uvx alpha`", {"alpha"}, 0),
    ("found=$(uvx alpha", set(), 1),
    ("timeout 60 uv tool run alpha", set(), 1),
    ('bash -c "uv tool run alpha"', set(), 1),
    ("uv --no-config tool run alpha", set(), 1),
    ('"$UV" tool run alpha', set(), 1),
    ("pipx --global install alpha", set(), 1),
    ("pip $VERB alpha", set(), 1),
    ("pip $OPTIONS install alpha", set(), 1),
    ("uv run $OPTIONS --with alpha tool", set(), 1),
    ("uv run $SCRIPT --flag", set(), 0),
    (".venv/Scripts/pip.exe install alpha\nnpm.cmd install beta", {"alpha", "beta"}, 0),
    ("pip install alpha $EXTRA", {"alpha"}, 1),
    ("pip install ${{ matrix.package }}", set(), 1),
    ("pip install $(cat list)", set(), 1),
    ("pip install `cat list`", set(), 1),
    ("pip install -r requirements.txt alpha", {"alpha"}, 1),
    ("pip install -rrequirements.txt", set(), 1),
    ("pip install https://example.invalid/a.tar.gz", set(), 1),
    ("pip install git+https://example.invalid/a.git#egg=a", set(), 1),
    ("pip install dist/alpha.whl alpha-1.0.whl", set(), 2),
    ("pip install -e ./packages/thing", set(), 1),
    ("npm install owner/repo file:../x alias@npm:other", set(), 3),
    ("pip install --mystery value alpha", set(), 1),
    ("npx --no-install alpha", set(), 1),
    ('bash -c "pip install alpha"', set(), 1),
    ("$PIP install alpha", set(), 1),
    ("sudo -H pip install alpha", set(), 1),
    ("xargs pip install < list", set(), 1),
    ("python - <<EOF\nos.system('pip install alpha')\nEOF", set(), 1),
    ("cat <<EOF\nnever closed", set(), 1),
    ("npm exec alpha", set(), 1),
    ("uv add alpha && uv pip sync list.txt", set(), 2),
    ("pipx inject alpha beta", set(), 1),
    ('echo "unclosed', set(), 1),
]


class AuditDeps(Folders):
    def test_each_install_form(self):
        for script, wanted, unclear in INSTALL_FORMS:
            with self.subTest(script=script):
                self.put(".github/workflows/ci.yml", workflow(script))
                report = self.audit()
                self.assertEqual((set(names(report)), len(report["unclear"])), (wanted, unclear), report["unclear"])

    def test_hostile_text_ends_in_a_report(self):
        self.put(".github/workflows/ci.yml", workflow("uv run " * 2000 + "pip install deep", "uv run uv run pip install near", uses=('"./a\\0b"',)))
        report = self.audit()
        self.assertEqual((names(report), len(report["unclear"])), (["near"], 2), report["unclear"])

    def test_a_default_shell_that_is_python(self):
        script = 'subprocess.run(["pip", "install", "alpha"])'
        for where in ("workflow", "job", "step", "none"):
            with self.subTest(where=where):
                default = "defaults:\n{0}  run:\n{0}    shell: python\n"
                text = workflow(script)
                if where == "workflow":
                    text = default.format("") + text
                elif where == "job":
                    text = text.replace("    steps:\n", "    " + default.format("    ") + "    steps:\n")
                elif where == "step":
                    text = text.replace("      - run: |", "      - shell: python\n        run: |")
                self.put(".github/workflows/ci.yml", text)
                self.assertEqual([u["reason"] for u in self.audit()["unclear"]],
                                 [] if where == "none" else ["a run step in Python that names an installer"])

    def test_a_long_script_is_read_in_one_pass(self):
        many = 40_000
        scripts = ["$(" * many, '"$(' * many, '"$(' * 200 + "pip install alpha" + ')"' * 200, "echo " + "pip " * many, "${{" * many, "pip " + "-q " * many + "install alpha", "pip install 'alpha" + " " * many + "@'",
                   "uv run --with " + "alpha," * many]
        self.put(".github/workflows/ci.yml", workflow(*scripts))
        start = time.monotonic()
        self.assertEqual(names(self.audit()), ["alpha"])
        self.assertLess(time.monotonic() - start, 20, "a script under the size limit must not cost quadratic time")

    def test_a_file_full_of_substitutions_is_read_in_one_pass(self):
        for script in ('echo "' + "$()" * 330_000 + '"', "echo " + "$()" * 330_000):
            with self.subTest(script=script[:10]):
                self.put(".github/workflows/ci.yml", workflow(script, "pip install alpha"))
                start = time.monotonic()
                self.assertEqual(names(self.audit()), ["alpha"])
                self.assertLess(time.monotonic() - start, 20, "a script under the size limit must not cost quadratic time")

    def test_a_long_register_and_a_long_path_are_read_in_one_pass(self):
        many = 8_000
        self.put("pyproject.toml", "[dependency-groups]\ndev = " + json.dumps([f"pkg{n}" for n in range(many)]) + "\n")
        self.put(".github/workflows/ci.yml", workflow("true", uses=("./" + "a/" * 20_000 + "x",)))
        self.deps(register(*(row(package=f"pkg{n}", why="x", replaces="x") for n in range(many // 2))))
        start = time.monotonic()
        code, out, err = run("audit-deps", self.clone, "--books", self.books, "--repo", "widgets", "--as-of", "2026-06-01", "--json")
        self.assertLess(time.monotonic() - start, 20, "a clone under the size limits must not cost quadratic time")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual((len(json.loads(out)["unregistered"]), len(json.loads(out)["unclear"])), (many // 2, 1))

    def test_a_planted_package_is_reported_and_registered_ones_are_not(self):
        self.put(".github/workflows/ci.yml", workflow("pip install fetchlib Planted_One", uses=("Owner/Checkout@v4",)))
        self.put("pyproject.toml", '[dependency-groups]\ntest = ["gear.extras>=4", {include-group = "lint"}]\n'
                                   'lint = ["lintlet"]\n[project]\ndependencies = ["left-alone"]\n')
        self.put("package.json", json.dumps({"dependencies": {"left-too": "1"}, "devDependencies": {"@scope/tool": "^1"}}))
        report = self.audit(GOOD, row(package="gear_extras"), row(package="lintlet", scope="runtime"),
                            row(package="owner/checkout", scope="ci"), row(package="@scope/tool"),
                            row(package="gone", scope="ci"), row(package="gone-runtime", scope="runtime"),
                            row(package="planted-one", repo="other"))
        self.assertEqual(report["unregistered"], [{"name": "planted-one", "kind": "package", "files": [".github/workflows/ci.yml"]}])
        self.assertEqual(names(report, "unused"), ["gone"])
        self.assertEqual((report["unclear"], report["past_review"]), ([], []))

    def test_rows_past_review(self):
        report = self.audit(row(package="old", added="2025-01-01", review_by="2026-05-31"),
                            row(package="today", review_by="2026-06-01"),
                            row(package="elsewhere", repo="other", added="2025-01-01", review_by="2025-02-01"))
        self.assertEqual(names(report, "past_review"), ["old"])

    def test_actions_on_jobs_and_in_local_actions(self):
        self.put(".github/workflows/ci.yml",
                 workflow(uses=("./.github/actions/setup", "./.github/actions/setup", "./missing", "docker://example-image:3"))
                 + "  call:\n    uses: owner/shared/.github/workflows/test.yml@main\n"
                 + "  local:\n    uses: ./.github/workflows/called.yml\n")
        self.put(".github/workflows/called.yml", workflow("pip install from-called"))
        self.put(".github/actions/setup/action.yml",
                 "runs:\n  using: composite\n  steps:\n    - uses: owner/nested@v1\n    - uses: ./deeper\n"
                 "    - run: pip install from-composite\n      shell: bash\n")
        self.put("deeper/action.yaml", "runs:\n  using: composite\n  steps:\n    - uses: ./.github/actions/setup\n"
                                       "    - uses: owner/deepest@v2\n")
        report = self.audit()
        self.assertEqual(names(report), ["from-called", "from-composite", "owner/deepest", "owner/nested",
                                         "owner/shared/.github/workflows/test.yml"])
        self.assertEqual([u["reason"].split(":")[0] for u in report["unclear"]], ["uses ./missing", "uses docker"])

    def test_a_path_out_of_the_clone_is_not_read(self):
        (self.top / "action.yml").write_text("runs:\n  using: composite\n  steps:\n    - uses: owner/outside@v1\n")
        self.put(".github/workflows/ci.yml", workflow(uses=("./..", "./a/../..")))
        report = self.audit(expect=1)
        self.assertEqual((report["unregistered"], len(report["unclear"])), ([], 2), report)

    def test_no_symlink_is_followed(self):
        outside = self.top / "outside"
        outside.mkdir()
        (outside / "action.yml").write_text("runs:\n  using: composite\n  steps:\n    - uses: owner/outside@v1\n")
        (self.clone / "linked").symlink_to(outside)
        (self.clone / "filelink").mkdir()
        (self.clone / "filelink" / "action.yml").symlink_to(outside / "action.yml")
        (self.top / "package.json").write_text('{"devDependencies": {"outside-dev": "1"}}')
        (self.clone / "package.json").symlink_to(self.top / "package.json")
        self.put(".github/workflows/ci.yml", workflow(uses=("./linked", "./filelink")))
        (self.clone / ".github/workflows/other.yml").symlink_to(outside / "action.yml")
        report = self.audit(expect=1)
        self.assertEqual(report["unregistered"], [])
        self.assertEqual(sorted(u["file"] for u in report["unclear"]),
                         [".github/workflows/other.yml", "filelink/action.yml", "linked", "package.json"])

    def test_unreadable_files_exit_1_and_still_report_the_rest(self):
        self.put(".github/workflows/ci.yml", workflow("pip install alpha"))
        for rel, text in ((".github/workflows/bad.yml", "a: &x 1\n"), ("pyproject.toml", "[[["), ("package.json", "{")):
            with self.subTest(rel=rel):
                self.put(rel, text)
                report = self.audit(expect=1)
                self.assertEqual((names(report), [u["file"] for u in report["unclear"]]), (["alpha"], [rel]))
                (self.clone / rel).unlink()

    def test_the_count_limit_exits_1(self):
        self.put(".github/workflows/ci.yml", workflow(uses=("./one", "./two")))
        for name in ("one", "two"):
            self.put(f"{name}/action.yml", "runs:\n  using: node20\n  main: index.js\n")
        self.deps(register())
        with unittest.mock.patch.object(quality, "MAX_WORKFLOWS", 1):
            code, out, err = run("audit-deps", self.clone, "--books", self.books, "--repo", "widgets")
        self.assertEqual((code, out), (1, ""), err)

    def test_usage_errors_exit_2(self):
        command = ("audit-deps", self.clone, "--books", self.books, "--repo", "widgets")
        code, out, err = run(*command)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("no deps.yaml", err)
        self.deps("version: 2\ndeps: []\n")
        code, out, err = run(*command)
        self.assertEqual(code, 2)
        self.assertIn("version must be 1", out)
        self.deps(register())
        self.assertEqual(run(*command)[0], 0)
        for bad in (("audit-deps", self.top / "nowhere", *command[2:]), (*command[:-1], "No Repo"),
                    (*command, "--as-of", "today"), command[:-2]):
            with self.subTest(argv=bad):
                self.assertEqual(run(*bad)[0], 2)

    def test_the_default_day_is_today_in_utc(self):
        self.deps(register())
        with unittest.mock.patch.object(quality, "utc_stamp", return_value="2031-02-03T00:00:00Z"):
            out = run("audit-deps", self.clone, "--books", self.books, "--repo", "widgets", "--json")[1]
        self.assertEqual(json.loads(out)["as_of"], "2031-02-03")

    def test_output_is_the_same_every_run_and_safe_to_print(self):
        self.put(".github/workflows/ci.yml", workflow('pip install zulu alpha "bad\x7e name" $X', uses=("o/b@v1", "o/a@v1")))
        self.put("package.json", json.dumps({"devDependencies": {"evil\u001b[31m": "1"}}))
        self.deps(register(row(package="gone", added="2025-01-01", review_by="2025-02-01")))
        command = ("audit-deps", self.clone, "--books", self.books, "--repo", "widgets", "--as-of", "2026-06-01")
        for extra in ((), ("--json",)):
            first = run(*command, *extra)
            self.assertEqual(first, run(*command, *extra))
            self.assertNotIn("\x1b", first[1])
        text = run(*command)[1]
        for wanted in ("unregistered:", "action o/a (.github/workflows/ci.yml)", "package alpha", "gone (scope dev)",
                       "gone (review by 2025-02-01)", "unclear:"):
            self.assertIn(wanted, text)

    def test_unregistered_is_exactly_the_difference(self):
        rng = random.Random(7)
        stems = [f"pkg{n}" for n in range(40)]
        for case in range(300):
            used = rng.sample(stems, rng.randint(0, 8))
            known = set(rng.sample(stems, rng.randint(0, 20)))
            spelled = [rng.choice([f"{s}-x", f"{s}_x", f"{s.upper()}.X"]) for s in used]
            self.put(".github/workflows/ci.yml", workflow("pip install " + " ".join(spelled) if used else "true"))
            rows = {s: rng.choice([f"{s}-x", f"{s}.X"]) for s in sorted(known)}
            report = self.audit(*[row(package=p) for p in rows.values()])
            with self.subTest(case=case, used=spelled, known=known):
                self.assertEqual(names(report), sorted(f"{s}-x" for s in set(used) - known))
                self.assertEqual(names(report, "unused"), sorted(rows[s] for s in known - set(used)))


if __name__ == "__main__":
    unittest.main()
