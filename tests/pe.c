extern unsigned int GetCurrentProcessId(void);
extern int IsWindow(void *window);
extern void *RtlLookupFunctionEntry(unsigned long long pc, unsigned long long *base, void *history);

static int values[3] = {1, 42, 3};
static int *const answer = &values[1];
static unsigned int (*const process_id)(void) = GetCurrentProcessId;
static int observed;

static int read_answer(void)
{
    return *answer;
}

int main(void)
{
    unsigned long long image_base = 0;
    unsigned long long pc = (unsigned long long)&read_answer;
    if (!process_id() || IsWindow(0))
        return 1;
    if (!RtlLookupFunctionEntry(pc, &image_base, 0) || !image_base || image_base >= pc)
        return 2;
    if (observed)
        return 3;
    observed = read_answer();
    return observed;
}
