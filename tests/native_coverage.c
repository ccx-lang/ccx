int unused(void)
{
    return 0;
}

/* A linked definition still overrides the compiler's syscall stub in a covered build. */
long __ccx_syscall6(long a, long b, long c, long d, long e, long f, long number)
{
    return a + b + c + d + e + f + number;
}

int main(int argc, char **argv)
{
    int count;
    if (argc > 1 && argv[1][0] == 'y') {
        count = 3;
    } else {
        count = 4;
    }
    while (count < 5) {
        ++count;
    }
    return count + (int)sizeof(argc ? 1 : 0) + (int)__ccx_syscall6(34, 0, 0, 0, 0, 0, -1);
}
