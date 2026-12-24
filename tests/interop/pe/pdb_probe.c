typedef unsigned long long U64;
typedef unsigned short WideChar;

/* The Windows x64 SYMBOL_INFO header followed by storage for the result name. */
typedef struct {
    unsigned size_of_struct, type_index;
    U64 reserved[2];
    unsigned index, size;
    U64 module_base;
    unsigned flags;
    U64 value, address;
    unsigned reg, scope, tag, name_length, max_name_length;
    char name[256];
} SymbolInfo;
_Static_assert(__builtin_offsetof(SymbolInfo, name) == 84, "x64 SYMBOL_INFO.Name");

extern void *GetModuleHandleW(const WideChar *name);
extern unsigned GetModuleFileNameW(void *module, WideChar *name, unsigned length);
extern int SymInitializeW(void *session, const WideChar *search_path, int invade);
extern unsigned SymSetOptions(unsigned options);
extern U64 SymLoadModuleExW(void *session, void *file, const WideChar *image, const WideChar *module,
                            U64 base, unsigned size, void *data, unsigned flags);
extern int SymFromAddr(void *session, U64 address, U64 *displacement, SymbolInfo *symbol);
extern int SymFromName(void *session, const char *name, SymbolInfo *symbol);
extern int SymCleanup(void *session);

static int check_address(void *session, U64 address, const char *expected)
{
    SymbolInfo symbol;
    U64 displacement = 1;
    symbol.size_of_struct = 88;
    symbol.max_name_length = sizeof symbol.name;
    if (!SymFromAddr(session, address, &displacement, &symbol) || displacement || symbol.address != address)
        return 0;
    for (unsigned i = 0; i <= symbol.name_length; ++i) {
        if (symbol.name[i] != expected[i])
            return 0;
        if (!expected[i])
            return 1;
    }
    return 0;
}

enum { SYMOPT_NO_UNQUALIFIED_LOADS = 0x100, SYMOPT_EXACT_SYMBOLS = 0x400, SYMOPT_PUBLICS_ONLY = 0x4000 };

static WideChar debug_name[] = {'p', 'd', 'b', 0};
static char main_name[] = "pdb!main";
static char local_name[] = "ccx.module.tests.pdb_symbols.pdb_local";
static char verify_name[] = "pdb_verify";

int pdb_verify(int (*entry)(void), int (*local)(void));

static int check_lookup(void *module, const WideChar *path, U64 entry, U64 local, unsigned options)
{
    /* DbgHelp accepts any unique nonzero handle for an offline symbol session. */
    int result = 0;
    void *session = &result;
    SymSetOptions(options);
    if (!SymInitializeW(session, 0, 0))
        return 2;

    SymbolInfo symbol;
    symbol.size_of_struct = 88;
    symbol.max_name_length = sizeof symbol.name;
    if (!SymLoadModuleExW(session, 0, path, debug_name, (U64)module, 0, 0, 0))
        result = 3;
    else if (!SymFromName(session, main_name, &symbol) || symbol.address != entry)
        result = 4;
    else if (!check_address(session, local, local_name))
        result = 5;
    else if (!check_address(session, (U64)pdb_verify, verify_name))
        result = 6;
    if (!SymCleanup(session) && !result)
        result = 7;
    return result;
}

int pdb_verify(int (*entry)(void), int (*local)(void))
{
    WideChar path[1024];
    void *module = GetModuleHandleW(0);
    unsigned length = GetModuleFileNameW(module, path, sizeof path / sizeof *path);
    if (!module || !length || length >= sizeof path / sizeof *path)
        return 1;

    unsigned options = SYMOPT_EXACT_SYMBOLS | SYMOPT_NO_UNQUALIFIED_LOADS;
    int result = check_lookup(module, path, (U64)entry, (U64)local, options);
    if (result)
        return result;
    result = check_lookup(module, path, (U64)entry, (U64)local, options | SYMOPT_PUBLICS_ONLY);
    return result ? result + 10 : local();
}
