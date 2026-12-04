CC ?= cc
CFLAGS ?= -O2
CPPFLAGS ?=
WARNINGS = -std=c11 -Wall -Wextra -Wpedantic
SOURCES = build/main.c src/host.c build/parse.c build/digest.c build/target.c build/ir.c build/code.c build/elf.c build/c.c build/ir_write.c build/build.c
CORE_SOURCES = $(filter-out build/main.c,$(SOURCES))
PYTHON ?= python3
QUALITY_ARGS ?=
COVERAGE_SEED ?=
COVERAGE_TARGET ?= riscv64-linux-lp64
HOST_VIEW_CCX ?= build/host-view-seed
HOST_VIEW_REVISIONS = 747b8f0a460fcbb402876a39cccc1bb824595e5f \
	66b1c30876fd9e684329c3b9d1e74aa09d397d19 3830f4473b61af380304d8a25bfbb42f3f9f3ed6 \
	04c7481dcb914028ac95e086691cb28d3a671728
HOST_MODULE_INTERFACES = src/location.ccx src/types.ccx src/abi.ccx targets/riscv64-linux-lp64.target

.PHONY: all check quality coverage-native clean
.PRECIOUS: build/%.c.deps.h
all: ccx

build/host-view-seed: Makefile
	@mkdir -p build
	+@set -eu; work=$$(mktemp -d); trap 'rm -rf "$$work"' EXIT HUP INT TERM; \
		previous=; for revision in $(HOST_VIEW_REVISIONS); do \
			seed="$$work/$$revision"; mkdir -p "$$seed"; \
			git archive "$$revision" | tar -x -C "$$seed"; \
			$(MAKE) -C "$$seed" CC="$(CC)" CFLAGS=-O2 HOST_VIEW_CCX="$$previous" ccx; \
			previous="$$seed/ccx"; \
		done; cp "$$previous" "$@"

build/%.c.deps.h: src/%.ccx tools/%.ccx $(HOST_VIEW_CCX) $(HOST_MODULE_INTERFACES)
	@mkdir -p build
	"$(HOST_VIEW_CCX)" build tools/$*.ccx --emit=host-c -o build/$*.c

build/%.c: build/%.c.deps.h
	@test -f "$@" || "$(HOST_VIEW_CCX)" build tools/$*.ccx --emit=host-c -o "$@"

ccx: $(SOURCES) $(addsuffix .deps.h,$(filter build/%.c,$(SOURCES))) src/ccx.h Makefile
	$(CC) $(CPPFLAGS) $(CFLAGS) $(WARNINGS) $(LDFLAGS) -o $@ $(SOURCES) $(LDLIBS)

build/unit: tests/unit.c $(CORE_SOURCES) $(addsuffix .deps.h,$(filter build/%.c,$(CORE_SOURCES))) src/ccx.h Makefile
	mkdir -p build
	$(CC) $(CPPFLAGS) $(CFLAGS) $(WARNINGS) -Isrc $(LDFLAGS) -o $@ tests/unit.c $(CORE_SOURCES) $(LDLIBS)

check: ccx build/unit
	./build/unit
	sh tests/check.sh ./ccx

quality:
	$(PYTHON) tools/quality_gate.py $(QUALITY_ARGS)

coverage-native:
	sh tools/coverage_check.sh "$(COVERAGE_SEED)" "$(COVERAGE_TARGET)" "$(PYTHON)"

clean:
	rm -f ccx build/unit build/parse.c build/parse.c.deps.h build/ir_write.c build/ir_write.c.deps.h build/digest.c build/digest.c.deps.h build/target.c build/target.c.deps.h build/ir.c build/ir.c.deps.h build/code.c build/code.c.deps.h build/elf.c build/elf.c.deps.h build/c.c build/c.c.deps.h build/build.c build/build.c.deps.h build/main.c build/main.c.deps.h build/host-view-seed
