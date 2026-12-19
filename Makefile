PLAYWRIGHT := 1.64.1
RUN := mise exec --
PYTEST := $(RUN) uv run --no-project --with playwright==$(PLAYWRIGHT) python -m unittest -v

PYTHON := capture human libhuman scripts tests training
TORCH := 2.11.0
TORCH_INDEX := https://download.pytorch.org/whl/cpu

TORCH_RUN := $(RUN) uv run --no-project --python 3.13 --index $(TORCH_INDEX) --with torch==$(TORCH) python
DRILLS := drill-mix
ARM_TARGET := armv7-unknown-linux-musleabihf

# what `make clean-build` takes: the compiled app, cargo's output and the python
# and ruff caches, which `make build` and `make core` make again offline.
# NOT data/ (the captured sessions, trained.json, and trained.pt); no target
# takes it. no clean-deps: crates, torch and playwright come from uv's, cargo's
# and go's shared caches, not this tree.
CLEAN_BUILD := app/dist target .ruff_cache
# `make clean-intermediates`: target less the files at the top of each
# release/ dir: libhuman.so and the host and arm human-serve. the next build
# compiles every crate again
CLEAN_INTERMEDIATES := target

.PHONY: all build core core-arm lint test test-e2e precommit bump session drill drill-needs train evaluate check-export autoplay clean clean-build clean-intermediates clean-deps

all: build

build:
	$(RUN) tsc -p app

core:
	$(RUN) cargo build --release --locked --workspace --lib --bins --examples

core-arm:
	$(RUN) rustup target add $(ARM_TARGET)
	RUSTFLAGS="-C linker=rust-lld -C target-feature=+crt-static" $(RUN) cargo build --release --locked -p libhuman-core --bin human-serve --target $(ARM_TARGET)

lint:
	$(RUN) ruff check $(PYTHON)
	$(RUN) ruff format --check $(PYTHON)
	$(RUN) cargo fmt --all --check
	$(RUN) cargo clippy --workspace --all-targets -- -D warnings
	cd go && $(RUN) go vet ./...
	test -z "$$(cd go && $(RUN) gofmt -l .)"

test: build core
	$(RUN) cargo test --workspace
	cd go && $(RUN) go test ./...
	$(RUN) python3 -m unittest -v tests/test_release_workflow.py

test-e2e: build core
	$(PYTEST) tests/test_e2e.py tests/test_core.py tests/test_heuristic.py tests/test_intents.py tests/test_cdp.py

precommit: build core lint
	$(RUN) python3 -m unittest -v tests/test_release_workflow.py

bump:
	$(RUN) python3 scripts/bump.py $(if $(LEVEL),--level $(LEVEL),) $(if $(VERSION),--version $(VERSION),)

session: build
	$(RUN) python3 -m capture.session $(ARGS)

drill: build
	$(RUN) python3 -m capture.session --interrupt-delay 0 --chains $(if $(ONLY),$(ONLY),$(DRILLS)) $(ARGS)

drill-needs: build
	$(RUN) python3 -m capture.session --interrupt-delay 0 --chains drill-mix --mix "$$($(RUN) python3 -m training.needs)" $(ARGS)

train:
	$(TORCH_RUN) -m training.train $(ARGS)

evaluate:
	$(TORCH_RUN) -m training.evaluate $(ARGS)

check-export: core
	$(TORCH_RUN) -m training.check_export $(ARGS)

autoplay: build core
	$(RUN) uv run --no-project --with playwright==$(PLAYWRIGHT) python -m libhuman.autoplay $(ARGS)

clean-build:
	rm -rf $(CLEAN_BUILD)
	find $(PYTHON) -name __pycache__ -prune -exec rm -rf {} +

clean-intermediates:
	for t in $(CLEAN_INTERMEDIATES); do [ ! -d $$t ] || { \
		find $$t -regextype posix-extended ! -type d ! -name CACHEDIR.TAG \
			\( -name '*.d' -o ! -regex "$$t/([^/]+/)?release/[^/]+" \) -delete && \
		find $$t -mindepth 1 -type d -empty -delete; } || exit 1; done

clean-deps:

clean: clean-build clean-deps
