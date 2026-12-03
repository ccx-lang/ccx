enum Grid {
    Rows = (2 << 1) / 2,
    Columns = 0x13 & 7,
    Cells = Rows * Columns,
    Negative = -8 >> 2,
    TopBit = (1U << 31) >> 31,
    Next
};

typedef int Row[Columns];

struct Sample {
    Row values;
    int marker;
};

static const int adjustment[Rows] = {(1 | 2) ^ 1, 18 % 7};
static int scratch[Cells];

static int lookup(int rows[][Columns], enum Grid row, int column) {
    return rows[row][column];
}

int main(void) {
    int table[Rows][Columns] = {{11, 12, 13}, {14, 15}};
    int (*tail)[Columns] = table + 1;
    struct Sample from = {{1, 2, 3}, 4};
    struct Sample to = {0};
    to = from;
    if (lookup(table, TopBit, Next) || tail[0][1] != 15 || Negative != -2) {
        return 1;
    }
    if (sizeof(Row) != 12 || sizeof(int[Rows][Columns]) != 24 || to.marker != 4) {
        return 2;
    }
    scratch[2] = 2[table[0]];
    int *p = &to.values[2];
    return scratch[2] + *(p - 1) + to.values[2] + tail[0][0] +
           adjustment[0] + adjustment[1] + to.marker;
}
