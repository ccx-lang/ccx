static int hits;
static int initial = 2 && 3;

static int observe(int n)
{
    ++hits;
    return n;
}

int main(void)
{
    int a = observe(1);
    if (a && 1) ++hits;
    if (1 && 1) ++hits;
    if (0 || 0) ++hits;
    if ((a = a) || 0) ++hits;
    if (0 || (a && 1)) ++hits;
    if (1 ? 1 : observe(0)) ++hits;
    if ((1 ? 0 : 1) || a) ++hits;
    switch (initial) {
    case 1 && 1:
        ++hits;
        break;
    default:
        --hits;
    }
    return 42;
}
