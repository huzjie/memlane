.PHONY: help check test doctor eval deps layers presets health audit clean fmt demo install

PY ?= python

help:
	@echo "memlane — long term memory layer for agents"
	@echo ""
	@echo "  make check      run every gate CI runs (this is what you want)"
	@echo "  make test       unit tests only"
	@echo "  make doctor     invariant self check (41 assertions)"
	@echo "  make eval       file driven eval cases"
	@echo "  make deps       assert zero third-party imports"
	@echo "  make layers     assert one-way layer dependencies"
	@echo "  make presets    assert every preset loads and differs"
	@echo "  make health     smoke test a fresh database end to end"
	@echo "  make audit      print the scale report (files, lines, modules)"
	@echo "  make demo       run all 13 examples"
	@echo "  make install    editable install"
	@echo "  make clean      remove build artefacts and scratch databases"

# Everything CI enforces. Run this before every commit.
check: test doctor eval deps layers presets health
	@echo ""
	@echo "all gates passed"

test:
	@echo "== unit tests =="
	@$(PY) -m unittest discover -s tests -q

doctor:
	@echo "== doctor =="
	@$(PY) -m memlane doctor

eval:
	@echo "== eval cases =="
	@$(PY) -m memlane eval --cases configs/eval-cases.json

deps:
	@echo "== dependency scan =="
	@$(PY) tools/check_deps.py

layers:
	@echo "== layer scan =="
	@$(PY) tools/check_layers.py

presets:
	@echo "== preset scan =="
	@$(PY) tools/check_presets.py

health:
	@echo "== healthcheck =="
	@$(PY) tools/healthcheck.py

audit:
	@$(PY) tools/audit_report.py

demo:
	@echo "== examples =="
	@for f in examples/*.py; do \
		echo "-- $$f"; \
		$(PY) "$$f" > /dev/null || exit 1; \
	done
	@echo "all 13 examples passed"

install:
	@$(PY) -m pip install -e .

clean:
	@rm -rf build dist *.egg-info .pytest_cache
	@find . -name __pycache__ -type d -prune -exec rm -rf {} +
	@find . -name '*.pyc' -delete
	@rm -f data/scratch.db data/scratch.db-* data/scratch.jsonl
	@echo "cleaned"
