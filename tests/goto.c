static int select_value(int key)
{
    switch (key) {
        int value = 99;
    case 1:
        value = 40;
        return value;
    }
    return -1;
}

int main(void)
{
    int count = 0;
    goto start;
    int value;
again:
    count++;
    if (count < 2)
        goto start;
    return value + count;
start:
    value = select_value(1);
    goto again;
}
