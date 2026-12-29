.PHONY: install test coverage lint typecheck check run demo serve benchmark sweep verify legacy-build legacy-test clean

PYTHON ?= python

install:
	$(PYTHON) -m pip install -e ".[dev]"

test:
	$(PYTHON) -m pytest -q

coverage:
	$(PYTHON) -m pytest --cov=rescuemind --cov-report=term-missing --cov-report=xml -q

lint:
	$(PYTHON) -m ruff check rescuemind tests
	$(PYTHON) -m ruff format --check rescuemind tests
	node --check rescuemind/webui/app.js
	$(PYTHON) scripts/list_unverified.py

typecheck:
	$(PYTHON) -m mypy rescuemind

check: lint typecheck coverage

run:
	$(PYTHON) -m rescuemind run --scenario warehouse_fire --brain auto --trace traces/demo.jsonl

demo:
	$(PYTHON) -m rescuemind run --scenario training_ground --brain heuristic

serve:
	$(PYTHON) -m rescuemind serve --open

benchmark:
	$(PYTHON) -m rescuemind benchmark --seeds 1 2 3 4 5 6 7 8 --difficulty standard \
		--json-out benchmarks/results/core-v0.2.json \
		--markdown-out benchmarks/results/core-v0.2.md

sweep:
	$(PYTHON) scripts/robustness_sweep.py --json-out benchmarks/results/robustness-v0.2.json

verify:
	$(PYTHON) -m rescuemind verify-trace traces/demo.jsonl

legacy-build:
	$(MAKE) -C rescue_agent

legacy-test: legacy-build
	cd rescue_agent && build/rescue_agent.exe --fsm-test && build/rescue_agent.exe --hal-test && build/vision_test.exe

clean:
	$(PYTHON) -c "import shutil, pathlib; [shutil.rmtree(p, ignore_errors=True) for p in ['.pytest_cache','.mypy_cache','.ruff_cache','htmlcov','dist','build','rescuemind.egg-info']]; [p.unlink(missing_ok=True) for p in ['.coverage','coverage.xml']]"
