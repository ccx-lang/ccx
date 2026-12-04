typedef struct {
    signed char delta;
    unsigned char marker;
    int value;
    unsigned int serial;
} State;

typedef int Result;
Result calculate(State *s, unsigned long max_serial);

static unsigned long largest = 18446744073709551615UL;
static char plain = 255;

static signed char narrow(int n) { return n; }

Result calculate(State *s, unsigned long max_serial) {
    long widened = s->serial;
    if (s->serial < 1 || widened != max_serial || largest < 1) {
        return 1;
    }
    if (-s->delta != 1 || s->marker != 255 || plain != 255) {
        return 2;
    }
    if (narrow(255) != -1 || sizeof(State) != 12UL) {
        return 3;
    }
    return s->value - s->delta + ('b' - 'a');
}

int main(void) {
    State state = {-1, 255, 050, 4294967295U};
    unsigned long end = state.serial;
    if (end != 4294967295UL || 0xffffffff > end) {
        return 4;
    }
    {
        typedef unsigned long Result;
        Result value = 0x100000000UL;
        if (value <= state.serial) {
            return 5;
        }
        {
            int Result = 1;
            if (!Result) {
                return 6;
            }
        }
    }
    if (0xffffffffffffffffUL != 18446744073709551615UL ||
        0x100000000L != 4294967296L) {
        return 7;
    }
    Result result = calculate(&state, end);
    return result;
}
