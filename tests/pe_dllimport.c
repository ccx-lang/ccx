__declspec(dllimport) unsigned int GetCurrentThreadId(void);

int main(void)
{
    return GetCurrentThreadId() ? 42 : 1;
}
