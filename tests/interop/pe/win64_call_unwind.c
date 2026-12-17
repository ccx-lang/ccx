typedef unsigned long long U64;

/* The Windows x64 CONTEXT integer and control records precede the extended register storage. */
typedef struct __attribute__((aligned(16))) {
    U64 home[6];
    unsigned flags, mxcsr;
    unsigned short segments[6];
    unsigned eflags;
    U64 debug[6];
    U64 integer[16];
    U64 rip;
    unsigned char extended[1024];
} Context;

enum { RSP = 4, R13 = 13, R14 = 14, CONTEXT_AMD64_CONTROL_INTEGER = 0x100003 };
_Static_assert(__builtin_offsetof(Context, integer[RSP]) == 0x98, "CONTEXT.Rsp");
_Static_assert(__builtin_offsetof(Context, integer[R13]) == 0xe0, "CONTEXT.R13");
_Static_assert(__builtin_offsetof(Context, rip) == 0xf8, "CONTEXT.Rip");
_Static_assert(sizeof(Context) >= 1232, "CONTEXT storage");

extern const void *RtlLookupFunctionEntry(U64 pc, U64 *image, void *history);
extern void *RtlVirtualUnwind(unsigned kind, U64 image, U64 pc, const void *entry, Context *context,
                              void **handler, U64 *frame, void *pointers);
extern const char win_after_calls[];
extern U64 win_expected_rsp;

U64 win_verify_unwind(U64 pc, U64 rsp, U64 r13, U64 r14)
{
    U64 image, frame;
    void *handler;
    const void *entry = RtlLookupFunctionEntry(pc, &image, 0);
    if (!entry)
        return 1;
#ifdef WIN64_UNALLOCATED
    if (r13 != 113 || r14 != 217)
#else
    if (r13 == 113 || r14 == 217)
#endif
        return 1;

    Context context;
    volatile unsigned char *bytes = (volatile unsigned char *)&context;
    for (unsigned i = 0; i < sizeof context; ++i)
        bytes[i] = 0;
    context.flags = CONTEXT_AMD64_CONTROL_INTEGER;
    context.integer[RSP] = rsp;
    context.integer[R13] = r13;
    context.integer[R14] = r14;
    context.rip = pc;
    RtlVirtualUnwind(0, image, pc, entry, &context, &handler, &frame, 0);
    return context.rip != (U64)win_after_calls || context.integer[RSP] != win_expected_rsp ||
           context.integer[R13] != 113 || context.integer[R14] != 217;
}
