CC ?= cc
CFLAGS ?= -O2
CPPFLAGS ?=
WARNINGS = -std=c11 -Wall -Wextra -Wpedantic
SOURCES = src/main.c src/host.c src/parse.c src/target.c src/ir.c src/code.c src/elf.c src/c.c src/ir_write.c src/pp.c src/build.c
CORE_SOURCES = $(filter-out src/main.c,$(SOURCES))
PYTHON ?= python3
QUALITY_ARGS ?=

.PHONY: all check quality clean
all: ccx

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
	rm -f ccx build/unit
