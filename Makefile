CC ?= cc
CFLAGS ?= -O2
CPPFLAGS ?=
WARNINGS = -std=c11 -Wall -Wextra -Wpedantic
SOURCES = src/main.c src/host.c src/parse.c src/target.c src/ir.c src/code.c src/elf.c src/c.c src/ir_write.c src/pp.c

.PHONY: all check clean
all: ccx

ccx: $(SOURCES) src/ccx.h
	$(CC) $(CPPFLAGS) $(CFLAGS) $(WARNINGS) $(LDFLAGS) -o $@ $(SOURCES) $(LDLIBS)

check: ccx
	sh tests/check.sh ./ccx

clean:
	rm -f ccx
