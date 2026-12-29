"""Tests for the coverage book (`books/coverage.csv`): which lines of each source file a repo's tests run
(plugins/bstack/skills/qualitydirector/scripts/quality.py).

Every repo, path, sha and link here is made up. `fetch` is driven through the fake `gh` of test_quality_fetch.
"""
import io
import json
import unittest
import unittest.mock
import zipfile

import test_quality_fetch as tf
import test_quality_ingest as ti
import test_quality_visibility as tv

quality = tf.quality
OPEN, SECRET = tv.OPEN, tv.SECRET
W45, W46 = "2026-W45", "2026-W46"
SHA_A, SHA_B = "a" * 40, "b" * 40
BOOKS_REPO = "acme/ledger-room"
STARTED = "2026-11-10T06:00:00Z"
SHARED_PATH = "scripts/shared_tool.py"
SECRET_PATH = "src/billing/invoice_rules.py"


def cov_link(run: int, attempt: int = 1) -> str:
    return f"https://github.com/{BOOKS_REPO}/actions/runs/{run}/attempts/{attempt}"


def row(week=W46, repo="open-lib", sha=SHA_A, path="src/app.py", lines=10, covered=8, attributed=6, python="3.12",
        system="Linux", tool="7.18.0", evidence=None) -> list:
    return [week, repo, sha, path, lines, covered, attributed, python, system, tool, evidence or cov_link(900)]


def base_books(folder) -> None:
    b = tv.Builder(OPEN, SECRET).run("open-lib", "acme/open-lib", 1, tv.SHA_OPEN).run("secret-app", "acme/secret-app", 2, tv.SHA_SECRET)
    b.visibility(tv.STAMP, "open-lib", "acme/open-lib", "public").visibility(tv.STAMP, "secret-app", "acme/secret-app", "private")
    b.write(folder)


def coverage_book(folder, rows) -> None:
    tv.write_csv(folder / quality.COVERAGE, quality.COVERAGE_SCHEMA, rows)


class SummaryCoverageTest(tv.TempCase):
    def setUp(self):
        super().setUp()
        base_books(self.books)

    def out(self, *extra) -> str:
        code, out = tf.cli("summary", self.books, "--week", W46, *extra)
        self.assertEqual(code, 0, out)
        return out

    def test_without_the_coverage_key_the_json_is_byte_for_byte_what_it_was(self):
        for extra in (("--json",), ("--json", "--public-only")):
            before = self.out(*extra)
            self.assertNotIn("coverage", before)
            coverage_book(self.books, [row(), row(repo="secret-app", path=SECRET_PATH, evidence=cov_link(900))])
            after = json.loads(self.out(*extra))
            for entry in after["repos"].values():
                del entry["coverage"]
            self.assertEqual(json.dumps(after, indent=2, sort_keys=True) + "\n", before)
            (self.books / quality.COVERAGE).unlink()

    def test_the_weeks_totals_and_largest_uncovered_files(self):
        rows = [row(path="src/a.py", lines=20, covered=10, attributed=9), row(path="src/b.py", lines=30, covered=20, attributed=20),
                row(path="src/full.py", lines=5, covered=5, attributed=0)]
        rows += [row(path=f"src/n{i}.py", lines=i, covered=0, attributed=0) for i in (1, 2, 3, 4)]
        rows.append(row(week=W45, path="src/old.py", lines=999, covered=0, attributed=0, evidence=cov_link(800)))
        coverage_book(self.books, rows)
        got = json.loads(self.out("--json"))["repos"]
        self.assertEqual(got["open-lib"]["coverage"], {
            "week": W46, "sha": SHA_A, "evidence": cov_link(900), "python": "3.12", "system": "Linux", "tool": "7.18.0",
            "files": 7, "lines": 65, "covered": 35, "attributed": 29,
            "largest_uncovered": [{"path": "src/a.py", "lines": 20, "uncovered": 10}, {"path": "src/b.py", "lines": 30, "uncovered": 10},
                                  {"path": "src/n4.py", "lines": 4, "uncovered": 4}, {"path": "src/n3.py", "lines": 3, "uncovered": 3},
                                  {"path": "src/n2.py", "lines": 2, "uncovered": 2}]})
        self.assertIsNone(got["secret-app"]["coverage"])
        text = self.out()
        self.assertIn("  coverage: 35 of 65 lines in 7 files run (29 by a named test file)", text)
        self.assertIn("  coverage: not measured\n", text)

    def test_a_week_without_rows_is_null_and_never_an_earlier_week(self):
        coverage_book(self.books, [row(week=W45)])
        self.assertIsNone(json.loads(self.out("--json"))["repos"]["open-lib"]["coverage"])

    def test_coverage_rows_never_list_a_repo_and_public_only_drops_private_rows(self):
        coverage_book(self.books, [row(repo="ghost"), row(repo="secret-app", sha=SHA_B, path=SECRET_PATH)])
        full = json.loads(self.out("--json"))
        self.assertNotIn("ghost", full["repos"])
        self.assertEqual(full["repos"]["secret-app"]["coverage"]["sha"], SHA_B)
        public = self.out("--json", "--public-only")
        for text in (SECRET_PATH, SHA_B, "secret-app"):
            self.assertNotIn(text, public)

    def test_public_only_leaves_out_the_link_that_names_the_books_repo(self):
        coverage_book(self.books, [row()])
        self.assertEqual(json.loads(self.out("--json"))["repos"]["open-lib"]["coverage"]["evidence"], cov_link(900))
        public = self.out("--json", "--public-only")
        self.assertEqual(json.loads(public)["repos"]["open-lib"]["coverage"]["covered"], 8)
        self.assertNotIn(BOOKS_REPO, public)


class CheckCoverageTest(tv.TempCase):
    def setUp(self):
        super().setUp()
        base_books(self.books)

    def check(self, rows) -> tuple[int, str]:
        coverage_book(self.books, rows)
        return tf.cli("check", self.books)

    def test_good_rows_pass(self):
        code, out = self.check([row(), row(path="src/other.py"), row(week=W45, sha=SHA_B, evidence=cov_link(1))])
        self.assertEqual(code, 0, out)

    def test_each_row_rule(self):
        bad = {"duplicate of line 2 (same week, repo and path)": [row(), row()],
               "attributed <= covered <= lines": [row(covered=11)],
               "attributed <= covered": [row(attributed=9)],
               "lines must be at least 1": [row(lines=0, covered=0, attributed=0)],
               "covered must be a non-negative integer": [row(covered=-1)],
               "week must be a real ISO week": [row(week="2026-W60")],
               "system must": [row(system="a b")],
               "tool must": [row(tool="")],
               "evidence must look like": [row(evidence="x")]}
        for path in ("/abs.py", "a/../b.py", "a//b.py", "./a.py", "a/b\x7f.py", "a\\b.py", "a/" * 200 + "b.py", ""):
            bad[f"path {path!r}"] = [row(path=path)]
        for message, rows in bad.items():
            with self.subTest(message):
                code, out = self.check(rows)
                self.assertEqual(code, 1, out)
                self.assertIn(("books/coverage.csv:2: path " if message.startswith("path ") else message), out)

    def test_the_rows_of_one_week_and_repo_must_agree_about_the_run(self):
        for name, other in {"sha": {"sha": SHA_B}, "python": {"python": "3.13"}, "system": {"system": "macOS"},
                            "tool": {"tool": "7.0"}, "evidence": {"evidence": cov_link(5)}}.items():
            with self.subTest(name):
                code, out = self.check([row(), row(path="src/b.py", **other)])
                self.assertEqual(code, 1, out)
                self.assertIn(f"books/coverage.csv:3: {name} differs from line 2 (same week and repo)", out)

    def test_the_book_is_append_only(self):
        coverage_book(self.books, [row()])
        for argv in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "x"]):
            quality._git(str(self.books), *argv)
        coverage_book(self.books, [row(covered=9)])
        code, out = tf.cli("check", self.books, "--base", "HEAD")
        self.assertEqual(code, 1, out)
        self.assertIn("books/coverage.csv:2: changed since HEAD", out)


class LeakCoverageTest(tv.TempCase):
    def setUp(self):
        super().setUp()
        base_books(self.books)
        coverage_book(self.books, [
            row(repo="secret-app", sha=SHA_B, path=SECRET_PATH), row(repo="secret-app", sha=SHA_B, path=SHARED_PATH),
            row(repo="secret-app", sha=SHA_B, path="setup.py"), row(repo="secret-app", sha=SHA_B, path="__init__.py"),
            row(repo="secret-app", sha=SHA_B, path="tools/helpers.py"),
            row(path=SHARED_PATH), row(path="vendor/tools/helpers.py")])

    def leak(self, text: str, *extra) -> tuple[int, str]:
        path = self.tmp / "post.md"
        path.write_text(text)
        return tf.cli("leak-check", self.books, path, *extra)

    def test_a_private_repos_path_and_sha_are_leaks(self):
        code, out = self.leak(f"see {SECRET_PATH} at {SHA_B[:12]}\n")
        self.assertEqual(code, 1, out)
        self.assertIn(f"path: {SECRET_PATH}", out)
        self.assertIn(f"commit: {SHA_B[:12]}", out)
        self.assertIn("1 paths", out)

    def test_short_and_public_paths_are_not(self):
        code, out = self.leak(f"setup.py __init__.py {SHARED_PATH} vendor/tools/helpers.py tools/helpers.py\n")
        self.assertEqual(code, 0, out)

    def test_no_repo_learns_a_slug_or_a_link_from_a_coverage_row(self):
        books = quality.load(str(self.books))
        self.assertEqual(quality.private_repos(books), {"secret-app"})
        self.assertEqual(quality.repo_slugs(books), {"open-lib": {"acme/open-lib"}, "secret-app": {"acme/secret-app"}})
        code, out = self.leak(f"The books are in {BOOKS_REPO} (ledger-room), run {cov_link(900)}\n")
        self.assertEqual(code, 0, out)

    def test_without_the_book_the_count_line_names_no_paths(self):
        (self.books / quality.COVERAGE).unlink()
        self.assertNotIn("paths", self.leak("nothing\n")[1])


def report(files: dict, **meta) -> dict:
    """A coverage.py `json --show-contexts` report. files: path -> (executed, missing, {line: [contexts]})."""
    body = {"meta": {"format": 3, "version": "7.18.0", "show_contexts": True, "branch_coverage": False, **meta}, "files": {}, "totals": {}}
    for path, (executed, missing, contexts) in files.items():
        body["files"][path] = {"executed_lines": executed, "missing_lines": missing, "excluded_lines": [],
                               "summary": {"num_statements": len(executed) + len(missing)},
                               "contexts": {str(k): v for k, v in contexts.items()}}
    return body


GOOD = {"src/app.py": ([1, 2, 3], [4], {1: [""], 2: ["", "test_app"], 3: ["test_util"]}),
        "src/empty.py": ([], [], {}), "src/util.py": ([1], [2, 3], {1: ["test_util"]})}


class RecordCoverageTest(tv.TempCase):
    def record(self, rep, outcomes=None, **args) -> tuple[int, str]:
        (self.tmp / "report.json").write_text(rep if isinstance(rep, str) else json.dumps(rep))
        (self.tmp / "outcomes.json").write_text(json.dumps({"test_app": 0, "test_util": 0} if outcomes is None else outcomes))
        self.dest = self.tmp / "coverage.json"
        self.dest.unlink(missing_ok=True)
        return tf.cli("record-coverage", self.tmp / "report.json", "--outcomes", self.tmp / "outcomes.json", "--repo",
                      args.get("repo", "open-lib"), "--sha", args.get("sha", SHA_A), "--out", self.dest)

    def test_the_record(self):
        with unittest.mock.patch.dict("os.environ", {"RUNNER_OS": "Linux"}):
            code, out = self.record(report(GOOD), {"test_app": 0, "test_util": 1, "test_slow": None})
        self.assertEqual(code, 0, out)
        got = json.loads(self.dest.read_text())
        self.assertEqual(got, {"v": 1, "repo": "open-lib", "sha": SHA_A, "python": f"{quality.sys.version_info[0]}.{quality.sys.version_info[1]}",
                               "system": "Linux", "tool": "7.18.0", "test_files": 3, "failed": 1, "unfinished": 1,
                               "files": [{"path": "src/app.py", "lines": 4, "covered": 3, "attributed": 2},
                                         {"path": "src/util.py", "lines": 3, "covered": 1, "attributed": 1}]})

    def test_a_test_file_killed_by_a_signal_counts_as_failed(self):
        code, out = self.record(report(GOOD), {"test_app": -9, "test_util": 0})
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(self.dest.read_text())["failed"], 1)

    def test_refusals(self):
        wrong = report(GOOD)
        wrong["files"]["src/app.py"]["summary"]["num_statements"] = 9
        cases = {"format": report(GOOD, format=2), "show_contexts": report(GOOD, show_contexts=False),
                 "branch": report(GOOD, branch_coverage=True), "num_statements": wrong,
                 "path": report({"/abs/app.py": ([1], [], {})}), "no files": report({}),
                 "no file has a statement": report({"a.py": ([], [], {})}), "not valid JSON": "{",
                 "measured nothing": report({"a.py": ([], [1, 2], {})}),
                 "no line to a test file": report({"a.py": ([1], [2], {1: [""]})})}
        for why, rep in cases.items():
            with self.subTest(why):
                code, out = self.record(rep)
                self.assertEqual(code, 1, out)
                self.assertIn(why, out)
                self.assertFalse(self.dest.exists())

    def test_a_test_file_that_ran_no_line_is_named(self):
        code, out = self.record(report(GOOD), {"test_app": 0, "test_util": 0, "test_lost": 0})
        self.assertEqual(code, 0, out)
        self.assertIn("ran no measured line: test_lost\n", out)
        self.assertNotIn("ran no measured line", self.record(report(GOOD))[1])

    def test_outcomes_must_name_every_context_and_not_be_empty(self):
        for why, outcomes in {"test_util": {"test_app": 0}, "empty": {}, "exit code": {"test_app": True, "test_util": 0}}.items():
            with self.subTest(why):
                code, out = self.record(report(GOOD), outcomes)
                self.assertEqual(code, 1, out)
                self.assertIn(why, out)
                self.assertFalse(self.dest.exists())


def record_body(repo="open-lib", sha=SHA_A, failed=0, unfinished=0, files=None, **over) -> dict:
    body = {"v": 1, "repo": repo, "sha": sha, "python": "3.12", "system": "Linux", "tool": "7.18.0", "test_files": 3,
            "failed": failed, "unfinished": unfinished,
            "files": files or [{"path": "src/app.py", "lines": 4, "covered": 3, "attributed": 2}]}
    body.update(over)
    return body


def fetched(run=900, attempt=1, repo="open-lib", slug="acme/open-lib", started=STARTED, record=None, **over) -> dict:
    body = {"v": 1, "repo": repo, "github": slug, "week": quality.week_of(started), "started": started,
            "evidence": cov_link(run, attempt), "record": record_body(repo) if record is None else record}
    body.update(over)
    return body


class IngestCoverageTest(tv.TempCase):
    def setUp(self):
        super().setUp()
        self.art = self.tmp / "art"
        self.art.mkdir()
        base_books(self.books)
        coverage_book(self.books, [])

    def put(self, body, run=900, attempt=1, repo="open-lib") -> None:
        ti.put(self.art, f"{repo}/coverage/{run}-{attempt}.json", body if isinstance(body, str) else json.dumps(body))

    def ingest(self, *extra) -> tuple[int, str]:
        return ti.cli("ingest", self.books, self.art, *extra)

    def rows(self) -> list[list[str]]:
        return ti.csv_rows(self.books / quality.COVERAGE)[1:]

    def test_a_run_is_booked_once_and_check_passes(self):
        self.put(fetched())
        code, out = self.ingest("--dry-run")
        self.assertEqual((code, self.rows()), (0, []), out)
        self.assertIn(f"would book coverage open-lib {W46}: 3 of 4 lines in 1 files", out)
        code, out = self.ingest()
        self.assertEqual(code, 0, out)
        self.assertIn("booked coverage of 1 weeks; 0 unchanged, 0 not measured, rejected 0\n", out)
        self.assertEqual(self.rows(), [[W46, "open-lib", SHA_A, "src/app.py", "4", "3", "2", "3.12", "Linux", "7.18.0", cov_link(900)]])
        self.assertEqual(tf.cli("check", self.books)[0], 0)
        code, out = self.ingest("--json")
        self.assertEqual(code, 0, out)
        self.assertEqual([s["status"] for s in json.loads(out)["coverage"]], ["unchanged"])
        self.assertEqual(len(self.rows()), 1)

    def test_the_earliest_green_run_of_a_week_owns_it(self):
        self.put(fetched(run=5, started="2026-11-10T07:00:00Z"), run=5)
        self.put(fetched(run=900, started="2026-11-10T06:00:00Z"), run=900)
        self.put(fetched(run=2, started="2026-11-09T01:00:00Z", record=record_body(failed=1, unfinished=1)), run=2)
        code, out = self.ingest()
        self.assertEqual(code, 0, out)
        self.assertEqual([r[-1] for r in self.rows()], [cov_link(900)])
        self.assertIn(f"not measured: coverage open-lib {W46}: 1 of 3 test files failed, 1 did not finish", out)
        self.assertIn(f"coverage open-lib {W46}: unchanged, the week is owned by {cov_link(900)}", out)
        self.assertIn("booked coverage of 1 weeks; 1 unchanged, 1 not measured, rejected 0\n", out)

    def test_a_red_run_does_not_take_the_week(self):
        self.put(fetched(run=2, record=record_body(failed=2)), run=2)
        code, out = self.ingest()
        self.assertEqual((code, self.rows()), (0, []), out)
        self.put(fetched(run=900, started="2026-11-11T06:00:00Z"))
        self.assertEqual(self.ingest()[0], 0)
        self.assertEqual(len(self.rows()), 1)

    def test_a_run_that_was_only_cut_short_is_not_measured(self):
        self.put(fetched(record=record_body(unfinished=1)))
        code, out = self.ingest()
        self.assertEqual((code, self.rows()), (0, []), out)
        self.assertIn("not measured: coverage open-lib 2026-W46: 0 of 3 test files failed, 1 did not finish\n", out)

    def test_a_record_that_measured_nothing_is_rejected(self):
        for files in ([{"path": "a.py", "lines": 4, "covered": 0, "attributed": 0}], [{"path": "a.py", "lines": 4, "covered": 2, "attributed": 0}]):
            with self.subTest(files):
                self.put(fetched(record=record_body(files=files)))
                code, out = self.ingest()
                self.assertEqual((code, self.rows()), (1, []), out)

    def test_a_malformed_file_is_rejected_and_the_good_one_is_booked(self):
        app = {"path": "src/app.py", "lines": 4, "covered": 3, "attributed": 2}
        bad = {"not in folder": fetched(repo="secret-app"),
               "record repo": fetched(record=record_body("secret-app")),
               "is not acme/open-lib": fetched(slug="acme/other"),
               "week": fetched(week=W45),
               "started": {**fetched(), "started": "yesterday"},
               "evidence": fetched(evidence=cov_link(901)),
               "sha must": fetched(record=record_body(sha="XYZ")),
               "path": fetched(record=record_body(files=[{**app, "path": "../x"}])),
               "attributed <= covered": fetched(record=record_body(files=[{**app, "covered": 5}])),
               "twice": fetched(record=record_body(files=[app, app])),
               "no files": fetched(record={**record_body(), "files": []}),
               "test_files": fetched(record=record_body(failed=4)),
               "unknown key": {**fetched(), "extra": 1},
               "lines must be int": fetched(record=record_body(files=[{**app, "lines": 4.0}])),
               "not valid JSON": "{"}
        for why, body in bad.items():
            with self.subTest(why):
                self.put(body)
                code, out = self.ingest()
                self.assertEqual(code, 1, out)
                self.assertIn("rejected: open-lib/coverage/900-1.json: ", out)
                self.assertIn(why, out)
                self.assertEqual(self.rows(), [])
        self.put(fetched())
        self.put(fetched(repo="stray", slug="acme/stray"), repo="stray")
        code, out = self.ingest()
        self.assertEqual(code, 1, out)
        self.assertIn("is not on the watch list", out)
        self.assertEqual(len(self.rows()), 1)

    def test_the_file_and_file_count_caps(self):
        many = [{"path": f"src/module_number_{i}.py", "lines": 100, "covered": 90, "attributed": 80} for i in range(600)]
        self.put(fetched(record=record_body(files=many)))
        with unittest.mock.patch.object(ti.quality, "MAX_COVERAGE_FILES", 599):
            code, out = self.ingest()
        self.assertEqual(code, 1, out)
        self.assertIn("more than 599", out)
        code, out = self.ingest()
        self.assertEqual(code, 0, out)
        self.assertEqual(len(self.rows()), 600)

    def test_only_coverage_reads_nothing_else(self):
        self.put(fetched())
        ti.put(self.art, "open-lib/55/artifacts/x/test-results.jsonl", "not json")
        code, out = self.ingest("--only", "coverage", "--json")
        self.assertEqual(code, 0, out)
        got = json.loads(out)
        self.assertEqual((got["files"], sorted(got)), ([], ["coverage", "dry_run", "files", "totals", "wrote"]))
        self.assertEqual(got["totals"]["coverage_booked"], 1)
        self.assertEqual(len(self.rows()), 1)

    def test_only_coverage_prints_only_coverage_and_needs_the_book(self):
        self.put(fetched())
        code, out = self.ingest("--only", "coverage")
        self.assertEqual(code, 0, out)
        self.assertNotIn("runs,", out)
        (self.books / quality.COVERAGE).unlink()
        code, out = self.ingest("--only", "coverage")
        self.assertEqual(code, 2, out)

    def test_other_only_choices_leave_the_book_alone(self):
        self.put(fetched())
        for only in ("jobs", "visibility"):
            self.assertNotIn("coverage", self.ingest("--only", only)[1])
        self.assertEqual(self.rows(), [])

    def test_without_the_book_the_folder_is_ignored(self):
        (self.books / quality.COVERAGE).unlink()
        self.put("{")
        code, out = self.ingest("--json")
        self.assertEqual(code, 0, out)
        self.assertNotIn("coverage", out)


class FetchCoverageTest(tv.FetchBase):
    def setUp(self):
        super().setUp()
        tv.Builder(OPEN, SECRET).write(self.books, repos=False, jobs=False)
        coverage_book(self.books, [])
        for slug in ("acme/open-lib", "acme/secret-app", BOOKS_REPO):
            self.put(f"repos/{slug}", {"full_name": slug, "default_branch": "main", "private": False})
        for slug in ("acme/open-lib", "acme/secret-app"):
            self.listing(slug)
        self.compare("acme/open-lib", SHA_A)

    def compare(self, slug, sha, status="ahead", base=None) -> None:
        self.put(f"repos/{slug}/compare/{sha}...main", {"status": status, "merge_base_commit": {"sha": base or sha}})

    def cov_run(self, n=900, **over) -> dict:
        run = tv.run_obj(n, BOOKS_REPO, name="coverage", event="schedule", head_branch="main", run_started_at=STARTED)
        run.update(over)
        return run

    def serve(self, run=900, artifacts=(("coverage-open-lib", None),), runs=None, **over) -> None:
        self.listing(BOOKS_REPO, *(runs or [self.cov_run(run)]))
        listed = []
        for i, (name, body) in enumerate(artifacts, 1):
            listed.append({"id": run * 10 + i, "name": name, "expired": False, "size_in_bytes": 100, "created_at": "2026-11-10T06:30:00Z", **over})
            body = json.dumps(record_body(name.removeprefix("coverage-"))) if body is None else body
            (self.data / "api" / f"repos__{BOOKS_REPO.replace('/', '__')}__actions__artifacts__{run * 10 + i}__zip.zip").write_bytes(
                body if isinstance(body, bytes) else tf.zip_of({"coverage.json": body.encode()}))
        self.put(f"repos/{BOOKS_REPO}/actions/runs/{run}/artifacts", {"total_count": len(listed), "artifacts": listed})

    def cov(self, *extra) -> tuple[int, str]:
        return self.fetch("--coverage-repo", BOOKS_REPO, *extra)

    def written(self) -> list[str]:
        return sorted(str(p.relative_to(self.out)) for p in self.out.rglob("coverage/*"))

    def test_a_confirmed_record_is_written_and_ingest_books_it(self):
        self.serve(artifacts=(("coverage-open-lib", None), ("raw-coverage-open-lib", "x"), ("coverage-stranger", None)))
        code, out = self.cov()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.written(), ["open-lib/coverage/900-1.json"])
        self.assertEqual(json.loads((self.out / "open-lib/coverage/900-1.json").read_text()), {
            "v": 1, "repo": "open-lib", "github": "acme/open-lib", "week": W46, "started": STARTED, "evidence": cov_link(900),
            "record": record_body()})
        self.assertIn("; 1 coverage records read; 0 failed\n", out)
        asked = " ".join(self.endpoints())
        for artifact in (9002, 9003):
            self.assertNotIn(f"artifacts/{artifact}/zip", asked)
        code, out = ti.cli("ingest", self.books, self.out, "--only", "coverage")
        self.assertEqual(code, 0, out)
        self.assertEqual(len(ti.csv_rows(self.books / quality.COVERAGE)), 2)

    def test_a_sha_github_does_not_put_on_the_default_branch_writes_nothing(self):
        for name, (status, base) in {"diverged": ("diverged", None), "behind": ("behind", None), "other base": ("ahead", SHA_B)}.items():
            with self.subTest(name):
                self.serve()
                self.compare("acme/open-lib", SHA_A, status, base)
                code, out = self.cov()
                self.assertEqual(code, 1, out)
                self.assertIn("FAILED coverage", out)
                self.assertEqual(self.written(), [])
        self.compare("acme/open-lib", SHA_A, "identical")
        self.assertEqual(self.cov()[0], 0)
        self.assertEqual(len(self.written()), 1)

    def test_only_the_books_own_scheduled_or_dispatched_runs_of_its_default_branch(self):
        for name, over in {"fork": {"head_repository": {"full_name": "eve/ledger-room"}}, "push": {"event": "push"},
                           "pull_request": {"event": "pull_request"}, "branch": {"head_branch": "feat/x"},
                           "workflow": {"name": "ci"}}.items():
            with self.subTest(name):
                self.serve(runs=[self.cov_run(**over)])
                code, out = self.cov()
                self.assertEqual(code, 0, out)
                self.assertEqual(self.written(), [])
                self.assertNotIn("zip", " ".join(self.endpoints()))

    def test_repo_limits_the_artifacts_read(self):
        self.serve(artifacts=(("coverage-open-lib", None), ("coverage-secret-app", None)))
        code, out = self.cov("--repo", "open-lib")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.written(), ["open-lib/coverage/900-1.json"])

    def test_a_record_that_is_not_one_and_an_unsafe_archive_fail(self):
        for name, body in {"not json": "{", "no sha": "{}", "too big": " " * (quality.MAX_COVERAGE_BYTES + 1)}.items():
            with self.subTest(name):
                self.serve(artifacts=(("coverage-open-lib", body),))
                code, out = self.cov()
                self.assertEqual(code, 1, out)
                self.assertIn("FAILED coverage", out)
                self.assertEqual(self.written(), [])

    def test_an_archive_that_is_unsafe_or_not_plainly_compressed_fails_and_the_rest_is_read(self):
        body = json.dumps(record_body()).encode()

        def packed(name="coverage.json", how=zipfile.ZIP_DEFLATED) -> bytes:
            raw = io.BytesIO()
            with zipfile.ZipFile(raw, "w", how) as z:
                z.writestr("coverage.json", body)
                if name != "coverage.json":
                    z.writestr(name, b"x")
            return raw.getvalue()

        plain = packed()
        entry = plain.index(b"PK\x01\x02")
        future = plain[:entry + 6] + bytes([99]) + plain[entry + 7:]
        self.compare("acme/secret-app", SHA_A)
        for name, raw in {"unsafe": packed("../x"), "bzip2": packed(how=zipfile.ZIP_BZIP2), "lzma": packed(how=zipfile.ZIP_LZMA),
                          "future version": future, "not a zip": b"PK"}.items():
            with self.subTest(name):
                self.serve(artifacts=(("coverage-open-lib", raw), ("coverage-secret-app", None)))
                code, out = self.cov()
                self.assertEqual(code, 1, out)
                self.assertRegex(out, r"FAILED coverage 900 open-lib: \S")
                self.assertNotIn("open-lib: None", out)
                self.assertEqual(self.written(), ["secret-app/coverage/900-1.json"])
                self.assertIn("; 1 coverage records read; 1 failed\n", out)

    def test_an_artifact_left_by_an_earlier_attempt_is_not_this_attempts(self):
        for made in ("2026-11-08T07:00:00Z", None):
            with self.subTest(made):
                self.serve(runs=[self.cov_run(run_attempt=2)], created_at=made)
                code, out = self.cov()
                self.assertEqual((code, self.written()), (0, []), out)
                self.assertIn("skipped coverage 900 open-lib: not made by attempt 2", out)

    def test_the_link_names_the_attempt(self):
        self.serve(runs=[self.cov_run(run_attempt=2)])
        self.assertEqual(self.cov()[0], 0)
        self.assertEqual(json.loads((self.out / "open-lib/coverage/900-2.json").read_text())["evidence"], cov_link(900, 2))

    def test_an_expired_artifact_and_a_short_listing_fail(self):
        self.serve(expired=True)
        code, out = self.cov()
        self.assertEqual((code, self.written()), (1, []), out)
        self.assertIn("artifact expired", out)
        with unittest.mock.patch.object(quality, "MAX_ZIP_BYTES", 99):
            self.serve()
            self.assertIn("artifact is larger than", self.cov()[1])
        self.put(f"repos/{BOOKS_REPO}/actions/runs", {"total_count": 5, "workflow_runs": [self.cov_run()]})
        code, out = self.cov()
        self.assertEqual(code, 1, out)
        self.assertIn("FAILED coverage listing: acme/ledger-room: 1 of 5 runs listed", out)

    def test_the_default_window_reaches_back_to_the_latest_booked_week(self):
        coverage_book(self.books, [row(week="2026-W43")])
        self.serve()
        code, out = self.cov()
        self.assertEqual(code, 0, out)
        self.assertIn("coverage (acme/ledger-room): runs created since 2026-10-19\n", out)
        code, out = self.cov("--since", "2026-11-01")
        self.assertIn("runs created since 2026-11-01\n", out)

    def test_a_record_already_booked_is_not_downloaded(self):
        coverage_book(self.books, [row()])
        self.serve()
        code, out = self.cov()
        self.assertEqual(code, 0, out)
        self.assertNotIn("zip", " ".join(self.endpoints()))

    def test_without_the_flag_one_line_says_so_and_the_exit_code_stands(self):
        code, out = self.fetch()
        self.assertEqual(code, 0, out)
        self.assertEqual(out.count("coverage: not fetched, no --coverage-repo OWNER/NAME was given"), 1)
        self.assertNotIn(BOOKS_REPO, " ".join(self.endpoints()))

    def test_without_the_book_the_flag_does_nothing(self):
        (self.books / quality.COVERAGE).unlink()
        code, out = self.cov()
        self.assertEqual(code, 0, out)
        self.assertNotIn("coverage", out)
        self.assertNotIn(BOOKS_REPO, " ".join(self.endpoints()))

    def test_a_bad_slug_is_usage(self):
        self.assertEqual(self.fetch("--coverage-repo", "../x")[0], 2)


if __name__ == "__main__":
    unittest.main()
