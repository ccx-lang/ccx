.text
.globl win_probe_eight
.def win_probe_eight
    .scl 2
    .type 32
.endef
win_probe_eight:
    movq %rsp, %r10
    andq $15, %r10
    cmpq $8, %r10
    jne 1f
    # The four stack arguments follow the return address and 32-byte home area.
    leaq (%rcx,%rdx,2), %rax
    leaq (%rax,%r8,4), %rax
    leaq (%rax,%r9,8), %rax
    movq 40(%rsp), %r10
    shlq $4, %r10
    addq %r10, %rax
    movq 48(%rsp), %r10
    shlq $5, %r10
    addq %r10, %rax
    movq 56(%rsp), %r10
    shlq $6, %r10
    addq %r10, %rax
    movq 64(%rsp), %r10
    shlq $7, %r10
    addq %r10, %rax
    movl $71, %ecx
    movl $73, %edx
    movl $79, %r8d
    movl $83, %r9d
    movl $89, %r10d
    movl $97, %r11d
    retq
1:
    movq $-1, %rax
    retq

.globl win_probe_unwind
.def win_probe_unwind
    .scl 2
    .type 32
.endef
win_probe_unwind:
    # Capture the CCX caller's active state and keep this function frameless.
    movq (%rsp), %rcx
    leaq 8(%rsp), %rdx
    movq %r13, %r8
    movq %r14, %r9
    jmp win_verify_unwind

.globl main
.def main
    .scl 2
    .type 32
.endef
.seh_proc main
main:
    pushq %r13
    .seh_pushreg %r13
    pushq %r14
    .seh_pushreg %r14
    subq $40, %rsp
    .seh_stackalloc 40
    .seh_endprologue
    movq %rsp, win_expected_rsp(%rip)
    movq $113, %r13
    movq $217, %r14
    leaq win_probe_eight(%rip), %rcx
    movl $29, %edx
    movl $37, %r8d
    movabsq $0x100000023, %r9
    call win_run_calls
.globl win_after_calls
win_after_calls:
    movabsq $0x240000a902, %r10
    cmpq %r10, %rax
    jne 2f
    cmpq $113, %r13
    jne 2f
    cmpq $217, %r14
    jne 2f
    movl $42, %eax
    jmp 3f
2:
    movl $1, %eax
3:
    addq $40, %rsp
    popq %r14
    popq %r13
    retq
.seh_endproc

.data
.p2align 3
.globl win_expected_rsp
win_expected_rsp:
    .quad 0
