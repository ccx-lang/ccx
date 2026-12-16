#ifdef __APPLE__
#define PROBE_EIGHT _probe_eight
#define RUN_X86_CALLS _run_x86_calls
#define MAIN _main
#else
#define PROBE_EIGHT probe_eight
#define RUN_X86_CALLS run_x86_calls
#define MAIN main
#endif

.text
.globl PROBE_EIGHT
#ifndef __APPLE__
.type PROBE_EIGHT,@function
#endif
PROBE_EIGHT:
    movq %rsp, %r10
    andq $15, %r10
    cmpq $8, %r10
    jne 1f
    # Weight the eight arguments by position, including the two on the stack.
    leaq (%rdi,%rsi,2), %rax
    leaq (%rax,%rdx,4), %rax
    leaq (%rax,%rcx,8), %rax
    shlq $4, %r8
    shlq $5, %r9
    movq 8(%rsp), %r10
    movq 16(%rsp), %r11
    shlq $6, %r10
    shlq $7, %r11
    addq %r8, %rax
    addq %r9, %rax
    addq %r10, %rax
    addq %r11, %rax
    # Each call overwrites all volatile integer registers except the result.
    movl $71, %edi
    movl $73, %esi
    movl $79, %edx
    movl $83, %ecx
    movl $89, %r8d
    movl $97, %r9d
    movl $101, %r10d
    movl $103, %r11d
    retq
1:
    movq $-1, %rax
    retq
#ifndef __APPLE__
.size PROBE_EIGHT, .-PROBE_EIGHT
#endif

.globl MAIN
#ifndef __APPLE__
.type MAIN,@function
#endif
MAIN:
    pushq %r13
    pushq %r14
    subq $8, %rsp
    movq $113, %r13
    movq $217, %r14
    leaq PROBE_EIGHT(%rip), %rdi
    movl $29, %esi
    movl $37, %edx
    movabsq $0x100000023, %rcx
    call RUN_X86_CALLS
    movabsq $0x240000a902, %r10
    cmpq %r10, %rax
    jne 1f
    cmpq $113, %r13
    jne 1f
    cmpq $217, %r14
    jne 1f
    movl $42, %eax
    jmp 2f
1:
    movl $1, %eax
2:
    addq $8, %rsp
    popq %r14
    popq %r13
    retq
#ifndef __APPLE__
.size MAIN, .-MAIN
#endif
