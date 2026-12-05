extern _Noreturn void exit(int);
extern int atexit(void (*)(void));
extern int *__error(void);
extern int raise(int);

int getpid(void)
{
    return -1;
}

int link(const char *from, const char *to)
{
    return from == to;
}

static int callbacks;

static void on_exit(void)
{
    ++callbacks;
}

int main(int argc, char **argv)
{
    if (*__error() || getpid() != -1 || link(argv[0], argv[0]) != 1)
        return 43;
    if (atexit(on_exit))
        return 1;
    if (argc == 1)
        return 42;
    if (argv[1][0] != '-')
        return 1;
    if (argv[1][1] == 'e')
        exit(42);
    if (argv[1][1] == 'k')
        raise(9);
    return 1;
}
