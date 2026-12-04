extern int module_offset;
extern int module_step(int value);

int legacy_value = 37;

int legacy_transform(int value)
{
    return module_step(value) + module_offset;
}
