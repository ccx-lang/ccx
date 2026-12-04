int unused(void)
{
    return 0;
}

int main(int argc, char **argv)
{
    int count;
    if (argc > 1 && argv[1][0] == 'y') {
        count = 3;
    } else {
        count = 4;
    }
    while (count < 5) {
        ++count;
    }
    return count + (int)sizeof(argc ? 1 : 0) + 33;
}
