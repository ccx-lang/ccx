struct Counter {
    int value;
    void add(struct Counter *self, int delta);
    int get(const struct Counter *self);
};

struct Meter {
    int marker;
    struct Counter counter;
    long recorded;
};

struct MeterData {
    int marker;
    int counter_value;
    long recorded;
};

void Counter::add(struct Counter *self, int delta) {
    self->value += delta;
}

int Counter::get(const struct Counter *self) {
    return self->value;
}

struct Counter *next_counter(struct Meter *meter) {
    meter->marker += 1;
    return &meter->counter;
}

int main(void) {
    struct Meter meter = {0};
    const struct Counter *view = &meter.counter;
    meter.recorded = 4294967297L;
    while (meter.marker < 3) {
        next_counter(&meter)->add(14);
    }
    if (meter.marker != 3 || meter.recorded != 4294967297L) {
        return 1;
    }
    if (sizeof(struct Meter) != sizeof(struct MeterData)) {
        return 2;
    }
    return meter.counter.get() == view->get() ? view->get() : 3;
}
