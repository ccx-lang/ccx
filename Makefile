CC ?= cc
CFLAGS ?= -O2
CPPFLAGS ?=
WARNINGS = -std=c11 -Wall -Wextra -Wpedantic
SOURCES = src/main.c src/host.c build/parse.c src/target.c src/ir.c src/code.c src/elf.c src/c.c src/ir_write.c src/pp.c src/build.c
CORE_SOURCES = $(filter-out src/main.c,$(SOURCES))
PYTHON ?= python3
QUALITY_ARGS ?=
HOST_VIEW_CCX ?= build/host-view-seed
HOST_VIEW_REV = 747b8f0a460fcbb402876a39cccc1bb824595e5f

.PHONY: all check quality clean
all: ccx

build/host-view-seed: Makefile
	@mkdir -p build
	+@set -eu; seed=$$(mktemp -d); trap 'rm -rf "$$seed"' EXIT HUP INT TERM; \
		git archive $(HOST_VIEW_REV) | tar -x -C "$$seed"; \
		$(MAKE) -C "$$seed" CC="$(CC)" CFLAGS=-O2 ccx; \
		cp "$$seed/ccx" "$@"

build/parse.c.deps.h: $(HOST_VIEW_CCX) src/parse.ccx src/location.ccx tools/lexer.ccx targets/riscv64-linux-lp64.target
	@mkdir -p build
	"$(HOST_VIEW_CCX)" build tools/lexer.ccx --emit=host-c -o build/parse.c

build/parse.c: build/parse.c.deps.h
	@test -f "$@" || "$(HOST_VIEW_CCX)" build tools/lexer.ccx --emit=host-c -o "$@"

ccx: $(SOURCES) src/ccx.h
	$(CC) $(CPPFLAGS) $(CFLAGS) $(WARNINGS) $(LDFLAGS) -o $@ $(SOURCES) $(LDLIBS)

build/unit: tests/unit.c $(CORE_SOURCES) src/ccx.h
	mkdir -p build
	$(CC) $(CPPFLAGS) $(CFLAGS) $(WARNINGS) -Isrc $(LDFLAGS) -o $@ tests/unit.c $(CORE_SOURCES) $(LDLIBS)

check: ccx build/unit
	./build/unit
	sh tests/check.sh ./ccx

quality:
	$(PYTHON) tools/quality_gate.py $(QUALITY_ARGS)

clean:
	rm -f ccx build/unit build/parse.c build/parse.c.deps.h build/host-view-seed
