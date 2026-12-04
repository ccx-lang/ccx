/* Structure results of ?:, assignment and comma are rvalues: members and methods see a copy. */
struct Counter {
    int value;
    int values[2];
    int add(struct Counter *self, int delta);
    int get(const struct Counter *self);
};

struct Large {
    long words[9];
    struct Counter counter;
    long bump(struct Large *self);
};

int Counter::add(struct Counter *self, int delta) {
    self->value += delta;
    return self->value;
}

int Counter::get(const struct Counter *self) {
    return self->value;
}

long Large::bump(struct Large *self) {
    self->words[8] += 1;
    return self->words[8];
}

const struct Counter fixed_global = {5, {6, 7}};
struct Counter mutable_global = {2, {3, 4}};
static int evaluations;

static int choose(int k) {
    evaluations += 1;
    return k;
}

int main(void) {
    struct Counter a = {1, {10, 11}}, b = {2, {20, 21}};
    const struct Counter fixed = {5, {50, 51}};
    struct Large big = {{0}}, other = {{0}};
    int k = choose(1);
    if ((k ? a : b).add(10) != 11 || a.value != 1)
        return 1;
    if ((choose(0) ? a : b).add(1) != 3 || b.value != 2 || evaluations != 2)
        return 2;
    if ((a = b).add(100) != 102 || a.value != 2)
        return 3;
    if ((k ? fixed : b).add(1000) != 1005 || fixed.value != 5)
        return 4;
    if ((k ? fixed_global : mutable_global).add(1) != 6 || fixed_global.value != 5)
        return 5;
    if ((evaluations++, a).add(7) != 9 || a.value != 2 || evaluations != 3)
        return 6;
    if ((k ? a : b).values[1] != 21 || (a = fixed).values[0] != 50 || a.value != 5)
        return 7;
    big.words[8] = 40;
    if ((k ? big : other).bump() != 41 || big.words[8] != 40)
        return 8;
    if ((k ? big : other).counter.add(3) != 3 || big.counter.value != 0)
        return 9;
    if ((other = big).bump() != 41 || other.words[8] != 40)
        return 10;
    return (k ? fixed : b).get() + 37;
}
