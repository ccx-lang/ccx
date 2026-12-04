int strcmp(const char *left, const char *right);

#define SUM(x, y) ((x) + (y))
#define SUM_ALIAS SUM
#define RETURN_SUM() SUM
#define ID(x) x
#define CAT(a, b) a ## b
#define EXPANDED_CAT(a, b) CAT(a, b)
#define PREFIX va
#define STRINGIFY(x) #x
#define EMPTY()
#define NUMBER 42
#define APPLY_AND(a) 0 + SUM(a,
#define SUM_ALL(...) sum3(__VA_ARGS__)
#define LEAD(first, ...) sum3(first, __VA_ARGS__)
#define WORDS(...) #__VA_ARGS__
#define KEEP(value, ...) value

static int sum3(int a, int b, int c)
{
    return a + b + c;
}

int main(void)
{
    int value = 42;
    int CAT(PREFIX, lue) = 0;

    if (SUM_ALIAS (40, 2) != 42 || RETURN_SUM()(41, 1) != 42)
        return 1;
    if (ID(ID(42)) != 42 || SUM((1, 40), 2) != 42 || APPLY_AND(40) 2) != 42)
        return 2;
    if (EXPANDED_CAT(PREFIX, lue) != 42 || CAT(PREFIX, lue) || CAT(,value) != CAT(value,))
        return 3;
    if (strcmp(STRINGIFY(NUMBER), "NUMBER") || strcmp(STRINGIFY(), "") ||
        strcmp(STRINGIFY(SUM ( "a,b",   2 )), "SUM ( \"a,b\", 2 )"))
        return 4;
    if (SUM_ALL(1, 2, 39) != 42 || LEAD(ID(40), 1, 1) != 42 || KEEP(42,) != 42)
        return 6;
    if (strcmp(WORDS(a,  b), "a, b") || strcmp(WORDS(), ""))
        return 7;
    if (SUM_ALIAS
        /* A function-like macro can open on a later line. */

        (41,
         1) != 42 || RETURN_SUM()
         (40, 2) != 42)
        return 8;
    if (strcmp(STRINGIFY(one
                         two), "one two") || APPLY_AND
        (40)
        2) != 42)
        return 9;
    if (EMPTY() value != NUMBER)
        return 5;
    return 42;
}
