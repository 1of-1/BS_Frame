# make test       run everything (creates .venv with dev tools if needed)
# make test-fast  everything except the browser tests
VENV ?= .venv
PY := $(VENV)/bin/python
STAMP := $(VENV)/.dev-installed

.PHONY: test test-fast test-pipeline test-bot test-page test-scripts lint clean

test: $(STAMP)
	$(PY) -m pytest -q tests

test-fast: $(STAMP)
	$(PY) -m pytest -q tests --ignore=tests/test_page.py

test-pipeline: $(STAMP)
	$(PY) -m pytest -q tests/test_images.py tests/test_config.py tests/test_ingest.py

test-bot: $(STAMP)
	$(PY) -m pytest -q tests/test_bot.py

test-page: $(STAMP)
	$(PY) -m pytest -q tests/test_page.py

test-scripts: $(STAMP)
	$(PY) -m pytest -q tests/test_scripts.py

lint: $(STAMP)
	$(VENV)/bin/shellcheck scripts/*.sh scripts/ingest system/kiosk.sh

$(STAMP): requirements.txt requirements-dev.txt
	test -x $(PY) || python3 -m venv $(VENV)
	$(PY) -m pip install -q --disable-pip-version-check -r requirements-dev.txt
	touch $(STAMP)

clean:
	rm -rf tests/artifacts .pytest_cache
