.text
.globl probe_eight
.type probe_eight,@function
probe_eight:
    movq %rsp, %r10
    andq $15, %r10
    cmpq $8, %r10
    jne .Lbad_alignment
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
.Lbad_alignment:
    movq $-1, %rax
    retq
.size probe_eight, .-probe_eight

.globl main
.type main,@function
main:
    pushq %r13
    pushq %r14
    subq $8, %rsp
    movq $113, %r13
    movq $217, %r14
    leaq probe_eight(%rip), %rdi
    movl $29, %esi
    movl $37, %edx
    movabsq $0x100000023, %rcx
    call run_x86_calls
    movabsq $0x240000a902, %r10
    cmpq %r10, %rax
    jne .Lbad_result
    cmpq $113, %r13
    jne .Lbad_result
    cmpq $217, %r14
    jne .Lbad_result
    movl $42, %eax
    jmp .Ldone
.Lbad_result:
    movl $1, %eax
.Ldone:
    addq $8, %rsp
    popq %r14
    popq %r13
    retq
.size main, .-main
