PYTHON ?= python3
VERIFY_SETUP ?= local
PY := .venv/bin/python
NPM := npm --prefix frontend
export NEXT_TELEMETRY_DISABLED := 1

.PHONY: start setup build dev verify watch benchmark benchmark-delivery

start: build
	FDG_FRONTEND=next $(PY) -m fdg

# Restoring a checkout may preserve or rewind mtimes. Check the input bytes on
# every invocation, but leave the installation and its stamp alone on a hit.
.PHONY: check-install-inputs
check-install-inputs:

input_revision = "$(PYTHON)" -c 'import hashlib, pathlib, sys; print(" ".join(hashlib.sha256(pathlib.Path(p).read_bytes()).hexdigest() for p in sys.argv[1:]))' $(filter-out check-install-inputs,$^)
begin_install = set -e; revision=$$($(input_revision)); \
	if [ -f "$@" ] && [ "$$revision" = "$$(cat "$@")" ] && $(1); then exit 0; fi; \
	rm -f "$@"
finish_install = current=$$($(input_revision)); \
	if [ "$$revision" != "$$current" ]; then \
		echo '安装期间依赖清单或 Makefile 已变化，请重新运行 make setup。' >&2; exit 1; \
	fi; \
	printf '%s\n' "$$revision" > "$@"

# Package metadata may survive a partial restore. On a miss, reinstall even
# when the installer still considers the recorded versions satisfied.
python_ready = $(PY) -IB scripts/check_python_install.py
.venv/.fdg-ready: requirements-dev.lock requirements.txt requirements-dev.txt Makefile scripts/check_python_install.py check-install-inputs
	@$(call begin_install,test -x $(PY) && $(python_ready) 2>/dev/null); \
	test -x $(PY) || "$(PYTHON)" -m venv .venv; \
	if command -v uv >/dev/null 2>&1; then \
		uv pip install --reinstall --python $(PY) -r requirements-dev.lock -r requirements-dev.txt; \
	else \
		$(PY) -m pip install --force-reinstall -r requirements-dev.lock -r requirements-dev.txt; \
	fi; \
	$(python_ready); \
	$(finish_install)

frontend_ready = node frontend/scripts/check-install.mjs

# The static export and verification need TypeScript even under NODE_ENV=production.
frontend/node_modules/.fdg-ready: frontend/package-lock.json frontend/package.json Makefile frontend/scripts/check-install.mjs check-install-inputs
	@$(call begin_install,$(frontend_ready) 2>/dev/null); \
	$(NPM) ci --include=dev --no-fund --no-audit; \
	$(frontend_ready); \
	mkdir -p "$(@D)"; \
	$(finish_install)

setup: .venv/.fdg-ready frontend/node_modules/.fdg-ready

build: setup
	$(NPM) run build

dev: setup
	$(PY) scripts/dev.py

# The browser cache follows HOME or PLAYWRIGHT_BROWSERS_PATH, not the venv.
# Playwright reuses installed revisions. A partial cache can still lack the shell.
.PHONY: .venv/.fdg-browser
.venv/.fdg-browser: .venv/.fdg-ready
	PLAYWRIGHT_SKIP_BROWSER_GC=1 $(PY) -m playwright install chromium --only-shell
	@$(PY) -c 'from playwright.sync_api import sync_playwright; pw = sync_playwright().start(); pw.chromium.launch(timeout=15000).close(); pw.stop()' || \
		{ echo 'Chromium 无法启动，请检查当前浏览器缓存与系统依赖。详见 manual/06-engineering.md。'; exit 1; }

# Open the current report before installation. A failed install must invalidate
# an earlier success even on a fresh checkout without a virtual environment.
verify:
	"$(PYTHON)" scripts/verify.py --prepare "$(VERIFY_SETUP)"

watch:
	"$(PYTHON)" scripts/verify.py --watch

benchmark: .venv/.fdg-ready
	$(PY) scripts/benchmark.py --transport http --scenario mixed --samples 10000 --requests 150 --concurrency 12 --max-p95-ms 400

benchmark-delivery: .venv/.fdg-ready
	$(PY) scripts/benchmark_delivery.py

.PHONY: verify-voice-asr
verify-voice-asr: setup .venv/.fdg-browser
	FDG_VERIFY_BUILD=1 $(NPM) run build
	FDG_VERIFY_BUILD=1 FDG_TEST_FRONTEND=next $(PY) -m pytest -q --tb=short scripts/check_voice_asr.py

.PHONY: demos
demos: setup .venv/.fdg-browser
	@command -v ffmpeg >/dev/null || { echo '请先安装 FFmpeg。'; exit 1; }
	FDG_VERIFY_BUILD=1 $(NPM) run build
	FDG_VERIFY_BUILD=1 FDG_TEST_FRONTEND=next $(PY) -B -m pytest -q --tb=short scripts/demos/record.py
