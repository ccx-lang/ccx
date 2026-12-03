#include "ccx.h"
#include <string.h>

_Noreturn void trap(void);

_Noreturn void fail(Location loc, const char *message, const char *detail)
{
    (void)loc;
    (void)message;
    (void)detail;
    trap();
}

static int runtime_string(void)
{
    char bytes[16] = {0};
    strcpy(bytes, "abcdef");
    memmove(bytes + 2, bytes, 5);
    if (strcmp(bytes, "ababcde") || memchr(bytes, 'd', 7) != bytes + 5)
        return 0;
    memmove(bytes, bytes + 2, 6);
    if (strcmp(bytes, "abcde") || strncmp(bytes, "abcdER", 4) || !strncmp(bytes, "abcdER", 5))
        return 0;
    memcpy(bytes + 6, "xyz", 4);
    memset(bytes + 5, '!', 1);
    strcat(bytes, "!");
    if (strlen(bytes) != 10 || strcmp(bytes, "abcde!xyz!") ||
        strrchr(bytes, '!') != bytes + 9 || strchr(bytes, 0) != bytes + 10 ||
        strspn(bytes, "abcde") != 5)
        return 0;
    if (strcmp("z\x0a" "\141", "z\na"))
        return 0;
    const char *long_literal =
        "This literal is intentionally longer than the ordinary token buffer used for identifiers and opcodes.";
    if (strlen(long_literal) <= NAME_SIZE)
        return 0;
    return memcmp(bytes, "abcde!xyz!", 11) == 0;
}

static int control_flow(void)
{
    int sum = 0;
    for (int i = 0; i < 7; ++i) {
        if (i == 2)
            continue;
        if (i == 5)
            break;
        int j = i;
        do {
            ++j;
        } while (j < i + 1);
        sum += j;
    }
    int counter = 0;
    if (sizeof(counter++) != 4 || counter)
        return 0;
    return sum == 12;
}

int main(void)
{
    Parser p;
    parser_init(&p, "test", "# empty\n0x2a -9223372036854775808");
    if (p.loc.line != 2 || number(&p) != 42 || number(&p) != INT64_MIN || p.text[0])
        return 1;
    if (!runtime_string())
        return 2;
    if (!control_flow())
        return 3;

    CSource input = {"// ignore\n'a' 4294967295U"};
    c_parser_init(&p, "c-input", &input);
    if (!take(&p, "'a'") || p.loc.line != 2)
        return 4;
    int u, l;
    uint64_t n = c_number(&p, &u, &l);
    return n == UINT32_MAX && u && !l && !p.text[0] ? 42 : 5;
}
