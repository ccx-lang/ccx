struct Pair {
    long first;
    long second;
};

extern int ccx_step(int value);
extern long ccx_value;
extern int ccx_values[3];

int elf_state[3];
static const char elf_bytes[] = "abc";
long *elf_pointer = &ccx_value;
int *const elf_element = ccx_values + 1;
int (*elf_callback)(int) = ccx_step;

struct Pair elf_rotate(struct Pair input)
{
    struct Pair result = {input.second + *elf_pointer, input.first + *elf_element};
    return result;
}

int elf_calculate(int value)
{
    return ccx_step(elf_callback(value)) + ++elf_state[1] + elf_bytes[value & 3] - 'a';
}
