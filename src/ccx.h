#ifndef CCX_H
#define CCX_H

#include <stddef.h>
#include <stdint.h>

#define NAME_SIZE 80
#define MAX_INSNS 64
#define MAX_FIELDS 16
#define MAX_OPERANDS 4
#define MAX_REG_ARGS 16
#define MAX_ARGS 32
#define MAX_FUNCS 64
#define MAX_BLOCKS 64
#define MAX_VALUES 192
#define MAX_IR_OPS 256
#define MAX_CODE (512 * 1024)
#define MAX_FIXUPS (MAX_CODE / 4)

typedef struct {
    const char *path;
    unsigned line;
    unsigned column;
} Location;

typedef struct {
    const char *path;
    unsigned line;
} SourceLine;

typedef struct {
    char *text;
    SourceLine *lines;
    unsigned line_count;
    char *paths[128];
    unsigned path_count;
} CSource;

typedef struct {
    Location loc;
    char text[NAME_SIZE];
    const char *cursor;
    const char *path;
    const SourceLine *source_lines;
    unsigned source_line_count;
    unsigned line;
    unsigned column;
    int c_mode;
} Parser;

typedef struct {
    unsigned width;
    unsigned sign;
    unsigned align;
} Constraint;

typedef struct {
    unsigned dst, width, operand, src;
} Field;

typedef struct {
    char name[NAME_SIZE];
    uint32_t word;
    unsigned argc, fields;
    Constraint constraints[MAX_OPERANDS];
    Field field[MAX_FIELDS];
} Instruction;

typedef struct {
    char name[NAME_SIZE];
    unsigned instruction;
    unsigned dynamic;
    int64_t bindings[MAX_OPERANDS];
} Rule;

typedef struct {
    char name[NAME_SIZE];
    unsigned machine, flags, call_reloc;
    unsigned stack, alignment, result, link, scratch[2];
    unsigned int_align, long_align, ptr_align;
    unsigned args[MAX_REG_ARGS], argc;
    unsigned instruction_count, rule_count;
    Instruction instructions[MAX_INSNS];
    Rule rules[MAX_INSNS];
} Target;

typedef enum { I32, I64, PTR, VOID } Type;
typedef enum {
    BINARY, CALL, RET, BR, CBR, ALLOC, PTRADD, LOAD, STORE, COMPARE, CAST
} Kind;

typedef struct {
    Location loc;
    char name[NAME_SIZE];
    int64_t integer;
} Value;

typedef struct {
    char label[NAME_SIZE];
    unsigned argc;
    Value args[MAX_ARGS];
} Edge;

typedef struct {
    Location loc;
    Kind kind;
    char name[NAME_SIZE];
    Type type;
    unsigned result;
    unsigned argc;
    unsigned size, alignment;
    Value args[MAX_ARGS];
    Edge edges[2];
} Operation;

typedef struct {
    Location loc;
    char name[NAME_SIZE];
    Type type;
    int block, order;
} Definition;

typedef struct {
    Location loc;
    char name[NAME_SIZE];
    unsigned param_base, argc, first, end;
} Block;

typedef struct {
    Location loc;
    char name[NAME_SIZE];
    Type result;
    int declared;
    unsigned argc, definitions, blocks, operations;
    Definition def[MAX_VALUES];
    Block block[MAX_BLOCKS];
    Operation *op;
    unsigned op_capacity;
    size_t offset, size;
    uint64_t abi_shape;
} Function;

typedef struct {
    char target[NAME_SIZE];
    unsigned layout;
    unsigned count;
    Function functions[MAX_FUNCS];
} Module;

typedef struct {
    Location loc;
    size_t offset;
    const char *rule;
    unsigned target;
    unsigned function;
} Fixup;

typedef struct {
    size_t size, entry_size;
    unsigned fix_count;
    unsigned char bytes[MAX_CODE];
    Fixup fixups[MAX_FIXUPS];
} Code;

_Noreturn void fail(Location loc, const char *message, const char *detail);
void *host_resize(void *old, size_t size);
char *host_read(const char *path);
unsigned char *host_read_binary(const char *path, size_t *size);
void host_write(const char *path, const void *bytes, size_t size, int executable);

void parser_init(Parser *p, const char *path, const char *source);
void c_parser_init(Parser *p, const char *path, const CSource *source);
void next(Parser *p);
int take(Parser *p, const char *text);
void expect(Parser *p, const char *text);
void name(Parser *p, char out[NAME_SIZE]);
int64_t number(Parser *p);
unsigned bounded(Parser *p, unsigned max);

void target_parse(Target *t, Parser *p);
unsigned target_layout(const Target *t);
const Rule *target_rule(const Target *t, const char *name);
int target_fits(const Target *t, const Rule *rule, const int64_t *args);
uint32_t target_word(const Target *t, const Rule *rule, const int64_t *args, Location loc);

void ir_parse(Module *m, Parser *p);
void ir_validate(const Module *m);
const char *ir_type_name(Type type);
unsigned ir_define(Function *f, Location loc, const char *id, Type type, int block, int order);
Operation *ir_append(Function *f, Location loc, Kind kind);
void ir_write(const char *path, const Module *m);
void c_parse(Module *m, const Target *t, Parser *p);
void c_preprocess(CSource *s, const char *path);
void c_source_free(CSource *s);
int ir_function(const Module *m, const char *name);
int ir_block(const Function *f, const char *name);
int ir_value(const Function *f, const char *name);

void compile(Code *code, Module *module, const Target *target, int executable, int relocatable);
void code_start(Code *code, const Target *target);
void code_patch_call(Code *code, const Target *target, Location loc, size_t from, size_t to);
void put_le(unsigned char *dst, uint64_t value, unsigned width);
void elf_write(const char *path, const Target *target, const Module *module,
               const Code *code, int executable);
void elf_link(const Target *target, Module *symbols, Code *code,
              const char *const *paths, unsigned count);

#endif
