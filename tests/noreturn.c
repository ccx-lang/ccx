_Noreturn void stop(void);

static int use(int flag) {
    if (!flag)
        stop();
    int values[3] = {10, 20, 30};
    int *p = values;
    int old = *p++;
    int prefix = ++*p;
    int previous = (*p)--;
    int last = *++p;
    if (old != 10 || prefix != 21 || previous != 21 || values[1] != 20 || last != 30)
        return 1;
    return 42;
}

int main(void) { return use(1); }
