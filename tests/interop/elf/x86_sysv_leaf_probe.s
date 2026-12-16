.text
.globl main
.type main,@function
main:
    pushq %r13
    pushq %r14
    subq $8, %rsp
    movq $113, %r13
    movq $217, %r14
    movl $121, %edi
    movl $4, %esi
    movl $7, %edx
    movl $41, %ecx
    call mix
    cmpq $437, %rax
    jne .Lbad
    cmpq $113, %r13
    jne .Lbad
    cmpq $217, %r14
    jne .Lbad
    movl $59, %edi
    movl $1, %esi
    movl $13, %edx
    movl $12, %ecx
    call wrap
    cmpq $95, %rax
    jne .Lbad
    cmpq $113, %r13
    jne .Lbad
    cmpq $217, %r14
    jne .Lbad
    movl $42, %eax
    jmp .Ldone
.Lbad:
    movl $1, %eax
.Ldone:
    addq $8, %rsp
    popq %r14
    popq %r13
    retq
.size main, .-main
