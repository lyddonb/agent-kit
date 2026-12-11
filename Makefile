# With uv, every target runs on Python 3.12 with PyYAML, the same as CI, whatever the system
# python3 is (macOS ships 3.9, which the cfo scripts refuse). Without uv, python3 is used as is.
UV := $(shell command -v uv 2>/dev/null)
ifdef UV
PYTHON ?= uv run --no-project --quiet --python 3.12 --with pyyaml python
else
PYTHON ?= python3
endif

.PHONY: help gen check validate versions claude-validate unit record test all

help:
	@echo "make gen              regenerate manifests, marketplaces, package.json, docs/CATALOG.md from kit.yaml"
	@echo "make check            fail if generated files are stale (what CI runs)"
	@echo "make validate         portability lint for skills and plugins"
	@echo "make versions         fail if a plugin changed since BASE (default origin/main) without a version bump"
	@echo "make claude-validate  run 'claude plugin validate --strict' on every plugin and the marketplace"
	@echo "make unit             unit tests the change since TESTS_BASE (default origin/main) can break; all of them on main or with TESTS_BASE=, after waiting for the machine's one heavy test slot (QUALITY_FULL_SEEDS=1 runs every property-test seed)"
	@echo "make record           the same tests through the quality recorder; writes per-test time and outcome to RECORD_OUT (CI: weekly only)"
	@echo "make all              gen + validate + claude-validate"

gen:
	$(PYTHON) tools/kitgen.py

check:
	$(PYTHON) tools/kitgen.py --check

validate:
	$(PYTHON) tools/validate.py

BASE ?= origin/main
versions:
	$(PYTHON) tools/check_versions.py --base $(BASE)

claude-validate:
	@command -v claude >/dev/null || { echo "claude CLI not found; skipping"; exit 0; }
	@set -e; for p in plugins/*/; do claude plugin validate --strict "$$p"; done
	claude plugin validate --strict .

test: check validate unit

# tools/affected_tests.py holds the table of which tests each path needs. TESTS_BASE= runs them all.
TESTS_BASE ?= origin/main
AFFECTED = $(PYTHON) tools/affected_tests.py --base "$(TESTS_BASE)" --
RECORDER = $(PYTHON) plugins/bstack/skills/qualitydirector/scripts/quality.py record {tests} --repo agent-kit

# More than one worker borrows the recorder as a parallel runner and throws its record away.
UNIT_WORKERS ?= 1
ifeq ($(UNIT_WORKERS),1)
UNIT_RUN = $(PYTHON) -m unittest discover -s {tests}
else
UNIT_RUN = $(RECORDER) --out /dev/null --workers $(UNIT_WORKERS)
endif

unit:
	$(AFFECTED) $(UNIT_RUN)

# The same tests, chosen and run as `make unit` does, with per-test time and outcome written for the
# quality books (lyddonb/quality). Only CI's weekly run uses this and uploads the file.
RECORD_OUT ?= $(or $(RUNNER_TEMP),$(TMPDIR),/tmp)/test-results.jsonl
RECORD_WORKERS ?= 1
record:
	$(AFFECTED) $(RECORDER) --out "$(RECORD_OUT)" --workers $(RECORD_WORKERS)

all: gen validate claude-validate
