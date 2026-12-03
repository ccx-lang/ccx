struct State {
    long count;
    int value;
};

struct State state;

int add(int a, int b) {
    return a + b;
}

int main(void) {
    int index = 0;
    while (index < 6) {
        state.value = add(state.value, 7);
        state.count += 1;
        index += 1;
    }
    if (state.count != 6) {
        return 1;
    }
    return state.value;
}
