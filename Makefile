PYTHON ?= .venv/bin/python
PORT ?= 8040
REVIEW ?= rules
UV_CACHE_DIR ?= $(CURDIR)/.m4-state/uv-cache

.PHONY: setup demo-m1 demo-m4 serve-m4 test serve-line-offline serve-line demo-line-offline prepare-line-rich-menu \
        setup-line-research demo-line-research demo-line-combo

setup:
	UV_CACHE_DIR="$(UV_CACHE_DIR)" uv sync --locked --no-python-downloads

demo-m4:
	$(PYTHON) -m m4.demo

demo-m1:
	$(PYTHON) -m m1.demo

serve-m4:
	$(PYTHON) -m m4.api --port $(PORT) --review $(REVIEW)

test:
	$(PYTHON) -m unittest discover -s tests -v

demo-line-offline:
	$(PYTHON) -m line_advisor.demo

demo-line-research:
	$(PYTHON) -m line_advisor.demo --open-research

demo-line-combo:
	$(PYTHON) -m line_advisor.combo_replay

setup-line-research:
	npm --prefix vendor/domain-alpha-mcp ci --ignore-scripts --no-audit --no-fund
	npm --prefix vendor/domain-alpha-mcp run build

serve-line-offline:
	$(PYTHON) -m line_advisor.api

serve-line:
	$(PYTHON) -m line_advisor.api --live

prepare-line-rich-menu:
	$(PYTHON) -m line_advisor.rich_menu
