void *ccx_runtime_memmove(void *dest, const void *src, unsigned long n);
int ccx_runtime_memcmp(const void *left, const void *right, unsigned long n);

int main(void)
{
    char data[] = "abcdef";
    if (ccx_runtime_memmove(data + 1, data, 4) != data + 1)
        return 2;
    if (ccx_runtime_memcmp(data, "aabcdf", sizeof data))
        return 2;
    if (ccx_runtime_memmove(data, data + 1, 5) != data)
        return 2;
    if (ccx_runtime_memcmp(data, "abcdff", sizeof data))
        return 2;
    if (ccx_runtime_memcmp(data, "abb", 3) <= 0 || ccx_runtime_memcmp("abb", data, 3) >= 0)
        return 2;
    return 42;
}
