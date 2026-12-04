static unsigned volatile short counter = 1;

struct Box {
    unsigned fields[2];
};

static unsigned sum(struct Box box)
{
    return box.fields[0] + box.fields[1];
}

int main(void)
{
    volatile struct Box box = {{17, 21}};
    const volatile unsigned short *volatile source = &counter;
    unsigned i = 0;
    unsigned value;

    counter;
    (void)counter;
    (void)sizeof counter;
    for (counter; i < 1; (void)counter)
        ++i;
    ++counter;
    value = (counter, *source);
    box.fields[0] += value;
    return sum(box) + value;
}
