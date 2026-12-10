.PHONY: setup test lint bundle run

setup:
	./scripts/fetch-niti.sh
	uv sync

test: setup
	uv run pytest -q

lint: setup
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy src tests

# The Geneffic plugin bundle to publish from Settings -> Plugins.
bundle:
	mkdir -p dist
	cd plugin && python3 -c "import shutil; shutil.make_archive('../dist/niti-plugin', 'zip', '.')"

run: setup
	uv run python -m niti_mcp
