struct Counter {
    int value;
    int (*adjust)(int);
    void (*save)(int *, int);
    void run(struct Counter *self);
};

void Counter::run(struct Counter *self) {
    self->save(&self->value, self->adjust(self->value));
}

extern int increment(int);

void save(int *value, int n) {
    *value = n;
}

int call9(int (*callback)(int, int, int, int, int, int, int, int, int)) {
    return callback(1, 2, 3, 4, 5, 6, 7, 8, 9);
}

int pick9(int a, int b, int c, int d, int e, int f, int g, int h, int ninth) {
    return ninth;
}

int main(void) {
    struct Counter c = {0};
    int (*increment_ptr)(int) = &increment;
    int (*choose)(int) = 1 ? increment : *increment_ptr;
    c.adjust = choose;
    c.save = save;
    if (c.adjust != increment || call9(pick9) != 9) {
        return 1;
    }
    c.value = 40;
    c.run();
    return c.value;
}
