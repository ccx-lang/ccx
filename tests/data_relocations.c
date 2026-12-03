extern int counter;
int increment(int value);

static int *address = &counter;

struct Entry {
    const char *name;
    int (*run)(int);
};

static const struct Entry entries[] = {{"answer", increment}};

int main(void)
{
    static const char label[] = "answer";
    static const char *const again = label;
    if (entries[0].name[0] != again[0] || address != &counter)
        return 1;
    return entries[0].run(*address);
}
