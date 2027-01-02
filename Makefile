CC ?= cc
CFLAGS ?= -O2
CPPFLAGS ?=
WARNINGS = -std=c11 -Wall -Wextra -Wpedantic
# The hosted CCX runtime binds these libc functions through an opaque stream type.
HOST_LIBC = -fno-builtin-fopen -fno-builtin-fread -fno-builtin-fwrite
HOST_RUNTIME = build/host.c build/host_platform.c build/bytes.c build/text_builder.c build/name_table.c
ifeq ($(shell uname -s),Darwin)
HOST_RUNTIME += build/host_darwin.c
else
HOST_RUNTIME += build/host_linux.c
endif
UNIT_VIEWS = build/unit.c build/lexer_unit.c build/encoding_unit.c build/data_unit.c
CLI_VIEWS = build/main.c build/cli.c build/args.c
HOST_VIEWS = $(CLI_VIEWS) build/version.c $(HOST_RUNTIME) build/parse.c build/digest.c build/target.c build/ir.c build/ir_attributes.c build/optimize.c build/mutate.c build/code.c build/wasm.c build/elf.c build/macho.c build/coff.c build/pe.c build/pdb.c build/object.c build/c.c build/ir_write.c build/build.c $(UNIT_VIEWS)
SOURCES = $(filter-out $(UNIT_VIEWS),$(HOST_VIEWS))
CORE_SOURCES = $(filter-out $(CLI_VIEWS),$(SOURCES))
PYTHON ?= python3
QUALITY_ARGS ?=
COVERAGE_SEED ?=
COVERAGE_TARGET ?= riscv64-linux-lp64
PERF_ARGS ?=
# make check runs the native unit tests and the test framework's own tests. The mutation scores
# run in make quality, or here with CCX_NATIVE_SCOPE=full.
check: export CCX_NATIVE_SCOPE ?= baseline
HOST_VIEW_CCX ?= build/host-view-seed
HOST_VIEW_REVISIONS = 747b8f0a460fcbb402876a39cccc1bb824595e5f \
	66b1c30876fd9e684329c3b9d1e74aa09d397d19 3830f4473b61af380304d8a25bfbb42f3f9f3ed6 \
	04c7481dcb914028ac95e086691cb28d3a671728 132873d9c474ceb7c8096805977f7db380d9252c \
	6c8eac769aac89308a195814a7deaced2116079b \
	28b34e9ba2a41cc94f9c77eb1df380dce12c1ca4 \
	64d1055d8ad5b756deecdcbbdc14d55b62040525 \
	66abf000ec40e9c308577823fa096305a1d3a2f4
HOST_MODULE_INTERFACES = src/location.ccx src/types.ccx src/abi.ccx runtime/text_builder.ccx targets/riscv64-linux-lp64.target

.PHONY: all check check-macos check-rv64-virt check-wasm quality performance coverage-native clean clean-reports
.PRECIOUS: build/%.c.deps.h
all: ccx

build/host-view-seed: Makefile
	@mkdir -p build
	+@set -eu; work=$$(mktemp -d); trap 'rm -rf "$$work"' EXIT HUP INT TERM; \
		previous=; for revision in $(HOST_VIEW_REVISIONS); do \
			if ! git cat-file -e "$$revision^{commit}" 2>/dev/null; then \
				echo "host view seed: pinned revision $$revision is not in this repository;" \
					"use a full clone or set HOST_VIEW_CCX to a host view tool" >&2; \
				exit 1; \
			fi; \
			seed="$$work/$$revision"; mkdir -p "$$seed"; \
			git archive -o "$$work/$$revision.tar" "$$revision"; \
			tar -x -f "$$work/$$revision.tar" -C "$$seed"; \
			$(MAKE) -C "$$seed" CC="$(CC)" CFLAGS=-O2 HOST_VIEW_CCX="$$previous" ccx; \
			previous="$$seed/ccx"; \
		done; cp "$$previous" "$@.tmp"; mv -f "$@.tmp" "$@"

$(addsuffix .deps.h,$(filter-out build/args.c $(HOST_RUNTIME) $(UNIT_VIEWS),$(HOST_VIEWS))): build/%.c.deps.h: src/%.ccx
$(addsuffix .deps.h,build/args.c $(HOST_RUNTIME)): build/%.c.deps.h: runtime/%.ccx
$(addsuffix .deps.h,$(UNIT_VIEWS)): build/%.c.deps.h: tests/unit/%.ccx
build/main.c.deps.h build/cli.c.deps.h: src/cli_api.ccx
build/cli.c.deps.h build/args.c.deps.h: runtime/args_api.ccx
build/pe.c.deps.h: runtime/name_table.ccx
# A module's parts compile with it, so each host view also depends on every part its manifest lists.
build/host-view-parts.mk: $(wildcard tools/*.ccx)
	@mkdir -p build
	@awk '$$1 == "module-part" { view = FILENAME; sub(/^tools\//, "build/", view); \
		sub(/\.ccx$$/, ".c.deps.h", view); print view ": " $$3 }' $^ > $@.tmp && mv -f $@.tmp $@
-include build/host-view-parts.mk

# The host view tool writes the header before the C file. Remove both when generation fails or
# is interrupted, so that a fresh header never stands in for a stale or truncated C file.
$(addsuffix .deps.h,$(HOST_VIEWS)): build/%.c.deps.h: tools/%.ccx $(HOST_VIEW_CCX) $(HOST_MODULE_INTERFACES)
	@mkdir -p build
	@rm -f build/$*.c build/$*.c.deps.h
	@trap 'rm -f build/$*.c build/$*.c.deps.h; exit 1' HUP INT TERM; \
		echo '"$(HOST_VIEW_CCX)" build tools/$*.ccx --emit=host-c -o build/$*.c'; \
		"$(HOST_VIEW_CCX)" build tools/$*.ccx --emit=host-c -o build/$*.c || \
		{ rm -f build/$*.c build/$*.c.deps.h; exit 1; }

build/%.c: build/%.c.deps.h
	@test -f "$@" || "$(HOST_VIEW_CCX)" build tools/$*.ccx --emit=host-c -o "$@"

ccx: $(SOURCES) $(addsuffix .deps.h,$(filter build/%.c,$(SOURCES))) Makefile
	$(CC) $(CPPFLAGS) $(CFLAGS) $(WARNINGS) $(HOST_LIBC) $(LDFLAGS) -o $@ $(SOURCES) $(LDLIBS)

build/unit: $(UNIT_VIEWS) $(CORE_SOURCES) $(addsuffix .deps.h,$(UNIT_VIEWS) $(CORE_SOURCES)) Makefile
	mkdir -p build
	$(CC) $(CPPFLAGS) $(CFLAGS) $(WARNINGS) $(HOST_LIBC) $(LDFLAGS) -o $@ $(UNIT_VIEWS) $(CORE_SOURCES) $(LDLIBS)

check: ccx build/unit
	./build/unit
	$(PYTHON) tests/tools/doc_links_test.py
	$(PYTHON) tools/check_markdown.py
	$(PYTHON) tests/tools/benchmark_pair_test.py
	$(PYTHON) tests/tools/performance_verdict_test.py
	$(PYTHON) tests/tools/performance_build_test.py
	$(PYTHON) tests/tools/performance_records_test.py
	$(PYTHON) tests/tools/performance_gate_test.py
	$(PYTHON) tests/tools/host_imported_methods_test.py ./ccx
	sh tests/check.sh ./ccx
	sh tests/installed_targets.sh ./ccx
	sh tests/macho.sh ./ccx
	sh tests/macho.sh ./ccx x86-64-macos-lp64
	sh tests/elf_interop.sh ./ccx
	sh tests/coff.sh ./ccx
	sh tests/pe.sh ./ccx
	sh tests/optimize.sh ./ccx
	sh tests/native_test.sh ./ccx

check-macos:
	$(PYTHON) tools/check_macos.py

check-rv64-virt: ccx
	$(PYTHON) tests/virt/rv64_virt.py ./ccx build/rv64-virt

check-wasm: ccx
	sh tests/wasm.sh ./ccx --run build/wasm

quality:
	$(PYTHON) tools/quality_gate.py $(QUALITY_ARGS)

performance:
	$(PYTHON) tools/performance_gate.py $(if $(BASE),--base "$(BASE)") $(if $(CANDIDATE),--candidate "$(CANDIDATE)") $(PERF_ARGS)

coverage-native:
	sh tools/coverage_check.sh "$(COVERAGE_SEED)" "$(COVERAGE_TARGET)" "$(PYTHON)"

clean:
	rm -f ccx build/unit $(HOST_VIEWS) $(addsuffix .deps.h,$(HOST_VIEWS)) build/host-view-seed build/host-view-parts.mk

# Remove gate, native test and native coverage reports. Each run keeps only recent ones already.
clean-reports:
	rm -rf build/quality build/test build/native-quality
