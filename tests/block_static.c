static int tick(void)
{
    static int count;
    return ++count;
}

static int alternate(void)
{
    static const int count[2] = {20, 21};
    return count[1];
}

int main(void)
{
    if (tick() != 1 || tick() != 2)
        return 1;
    {
        static int count = 5;
        if (++count != 6)
            return 2;
    }
    if (tick() != 3)
        return 3;
    switch (1) {
        static const int count = 21;
    case 1:
        return alternate() + count;
    }
    return 4;
}
