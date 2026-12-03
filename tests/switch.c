static int classify(unsigned key)
{
    int score = 0;
    switch (key) {
    case -1:
        score += 12;
    case 7:
        score += 8;
        break;
    case 1:
    case 2:
        score -= 9;
        break;
    default:
        score = 1;
    }
    return score;
}

static int wide(unsigned long key)
{
    switch (key) {
    default:
        return 1;
    case 0x100000000UL:
        return 0;
    }
}

int main(void)
{
    int counter = 0, total = 0;
    for (int i = 0; i < 4; ++i) {
        switch (i + counter++) {
        case 0:
            continue;
        case 2:
            while (1) {
                total += 3;
                break;
            }
            break;
        case 4:
            switch (i) {
            case 2:
                total += 4;
                break;
            default:
                return 1;
            }
            break;
        default:
            total += 5;
        }
        ++total;
    }

    switch (total)
    case 16:
        return 2;

    if (counter != 4 || total != 15)
        return 3;
    if (classify(-1) != 20 || classify(7) != 8 || classify(2) != -9 || classify(42) != 1)
        return 4;
    if (wide(0x100000000UL) || wide(0) != 1)
        return 5;
    return 42;
}
