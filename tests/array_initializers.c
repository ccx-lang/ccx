static const char marker[] = {"o" "k"};
static const int matrix[][2] = {{7, 0}, {11, 1},};

int main(void)
{
    int values[] = {(1, 2), 3,};
    char bytes[] = "a\0" "b";
    char exact[2] = "xy";
    char padded[4] = {"q"};

    if (sizeof matrix != 16 || matrix[1][0] != 11 || sizeof marker != 3 || marker[2])
        return 1;
    if (sizeof values != 8 || values[0] != 2 || values[1] != 3)
        return 2;
    if (sizeof bytes != 4 || bytes[0] != 'a' || bytes[1] || bytes[2] != 'b' || bytes[3])
        return 3;
    if (exact[0] != 'x' || exact[1] != 'y' || padded[0] != 'q' || padded[1] || padded[3])
        return 4;
    return 42;
}
