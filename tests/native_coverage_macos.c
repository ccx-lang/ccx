extern _Noreturn void exit(int);
extern int atexit(void (*)(void));
extern int *__error(void);
extern int getpid(void);
extern int kill(int, int);

static int callbacks;

static void on_exit(void)
{
    ++callbacks;
}

int main(int argc, char **argv)
{
    if (*__error())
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
        kill(getpid(), 9);
    return 1;
}
