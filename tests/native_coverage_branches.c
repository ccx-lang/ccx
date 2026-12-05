static int seen;
static volatile int external_value;
static const int FLAG = 0;
static const int ENABLED = 1;
static const volatile int runtime_flag = 0;

static int observe(int value)
{
    ++seen;
    return value;
}

static int exercise(int a, int b, int c)
{
    int score = a && (b || c);
    if (!(a && b))
        ++score;
    if (a && observe(b) && c)
        ++score;
    if ((a || b) && c)
        ++score;
    if ((observe(a), b && c))
        ++score;
    if (2 * 2 - 4)
        ++score;
    if ((external_value, 2))
        ++score;
    if (((void)a, 2))
        ++score;
    int scratch;
    if ((scratch = 2) == 2)
        ++score;
    if (4 / 2)
        ++score;
    if (4U % 2U)
        ++score;
    const int local_flag = 0;
    if (a && FLAG)
        ++score;
    if (FLAG && a)
        ++score;
    if (ENABLED || a)
        score += 0;
    if (a && local_flag)
        ++score;
    if (a && runtime_flag)
        ++score;
    if (a && 0)
        ++score;
    if (0 && a)
        ++score;
    if (1 || a)
        ++score;
    if ((0 ? b : 1))
        ++score;
    if ((0 && a) ? 1 : 1)
        ++score;
    while (1) {
        ++score;
        break;
    }
    do {
        ++score;
    } while (0);
    switch (a) {
    case 0:
        score += 2;
    case 1:
        ++score;
        break;
    default:
        --score;
    }
    switch (c) {
    case 1:
        ++score;
        break;
    case 2:
        --score;
    }
    switch (b) {
    }
    switch (1) {
    case 1:
        ++score;
    }
    switch (scratch = 1) {
    case 1:
        ++score;
    }
    return score + (a ? b : c);
}

int main(void)
{
    int first = exercise(0, 0, 0);
    int second = exercise(1, 1, 2);
    int third = exercise(2, 0, 1);
    return first + second + third + seen - 8;
}
