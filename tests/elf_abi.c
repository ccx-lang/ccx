struct Pair {
    long first;
    long second;
};

int ccx_step(int value) { return value + 1; }
long ccx_value = 7;
int ccx_values[3] = {19, 5, 11};

extern int elf_state[3];
extern struct Pair elf_rotate(struct Pair input);
extern int elf_calculate(int value);

int main(void)
{
    struct Pair input = {11, 13};
    struct Pair output = elf_rotate(input);
    return output.first + output.second + elf_calculate(2) + elf_state[1] - 2;
}
