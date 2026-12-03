typedef struct {
    int first;
    int second;
    int third;
} Triple;

typedef struct {
    unsigned char first;
    signed char second;
} Bytes;

typedef struct {
    long cells[300];
} Large;

static Large data;

static int split(int a, int b, int c, int d, int e, int f, int g, Triple arg, int tail) {
    arg.first += a + b + c + d + e + f + g;
    return arg.first + arg.second + arg.third + tail;
}

static int spilled(int a, int b, int c, int d, int e, int f, int g, int h, Triple arg, int tail) {
    return a + b + c + d + e + f + g + h + arg.second + arg.third + tail;
}

static int pair(Bytes arg) {
    return arg.first + arg.second;
}

static int call_bytes(int (*callback)(Bytes), Bytes arg) {
    return callback(arg);
}

static int indirect(Large arg) {
    arg.cells[299] += 5;
    return arg.cells[299];
}

int main(void) {
    Triple t = {1, 2, 3};
    Bytes b = {6, -2};
    data.cells[299] = 9;
    if (split(1, 1, 1, 1, 1, 1, 1, t, 2) != 15 || t.first != 1)
        return 1;
    if (spilled(1, 1, 1, 1, 1, 1, 1, 1, t, 2) != 15)
        return 2;
    if (call_bytes(pair, b) != 4 || indirect(data) != 14 || data.cells[299] != 9)
        return 3;
    return 42;
}
