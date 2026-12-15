.text
.p2align 4

/*
 * System V AMD64 ABI:
 * Frame layout (64 bytes below return address):
 *   0:  MXCSR (4 bytes)
 *   4:  x87 FCW (2 bytes)
 *   16: r15
 *   24: r14
 *   32: r13
 *   40: r12
 *   48: rbx
 *   56: rbp
 *   64: return address
 */

.globl volute_fcontext_jump
volute_fcontext_jump:
    .cfi_startproc
    pushq %rbp
    .cfi_def_cfa_offset 16
    .cfi_offset %rbp, -16
    pushq %rbx
    .cfi_def_cfa_offset 24
    .cfi_offset %rbx, -24
    pushq %r12
    .cfi_def_cfa_offset 32
    .cfi_offset %r12, -32
    pushq %r13
    .cfi_def_cfa_offset 40
    .cfi_offset %r13, -40
    pushq %r14
    .cfi_def_cfa_offset 48
    .cfi_offset %r14, -48
    pushq %r15
    .cfi_def_cfa_offset 56
    .cfi_offset %r15, -56
    subq $16, %rsp
    .cfi_def_cfa_offset 72
    stmxcsr 0(%rsp)
    fnstcw 4(%rsp)

    movq %rsp, %rax
    movq %rdi, %rsp
    movq %rsi, %rdx

    ldmxcsr 0(%rsp)
    fldcw 4(%rsp)
    addq $16, %rsp
    .cfi_def_cfa_offset 56
    popq %r15
    .cfi_def_cfa_offset 48
    popq %r14
    .cfi_def_cfa_offset 40
    popq %r13
    .cfi_def_cfa_offset 32
    popq %r12
    .cfi_def_cfa_offset 24
    popq %rbx
    .cfi_def_cfa_offset 16
    popq %rbp
    .cfi_def_cfa_offset 8
    retq
    .cfi_endproc

.p2align 4
.globl volute_fcontext_ontop
volute_fcontext_ontop:
    .cfi_startproc
    pushq %rbp
    .cfi_def_cfa_offset 16
    .cfi_offset %rbp, -16
    pushq %rbx
    .cfi_def_cfa_offset 24
    .cfi_offset %rbx, -24
    pushq %r12
    .cfi_def_cfa_offset 32
    .cfi_offset %r12, -32
    pushq %r13
    .cfi_def_cfa_offset 40
    .cfi_offset %r13, -40
    pushq %r14
    .cfi_def_cfa_offset 48
    .cfi_offset %r14, -48
    pushq %r15
    .cfi_def_cfa_offset 56
    .cfi_offset %r15, -56
    subq $16, %rsp
    .cfi_def_cfa_offset 72
    stmxcsr 0(%rsp)
    fnstcw 4(%rsp)

    movq %rsp, %r8
    movq %rdi, %rsp
    movq %r8, %rdi

    ldmxcsr 0(%rsp)
    fldcw 4(%rsp)
    addq $16, %rsp
    .cfi_def_cfa_offset 56
    popq %r15
    .cfi_def_cfa_offset 48
    popq %r14
    .cfi_def_cfa_offset 40
    popq %r13
    .cfi_def_cfa_offset 32
    popq %r12
    .cfi_def_cfa_offset 24
    popq %rbx
    .cfi_def_cfa_offset 16
    popq %rbp
    .cfi_def_cfa_offset 8
    jmpq *%rdx
    .cfi_endproc

.p2align 4
.globl volute_fcontext_make
volute_fcontext_make:
    .cfi_startproc
    /* %rdi=sp, %rsi=usable_size, %rdx=total_size, %rcx=fn */
    movq %rdi, %rax
    andq $-16, %rax
    subq $88, %rax
    xorq %r8, %r8
    movq %r8, 0(%rax)
    movq %r8, 8(%rax)
    movq %r8, 16(%rax)
    movq %r8, 24(%rax)
    movq %r8, 32(%rax)
    movq %rcx, 40(%rax)
    movq %r8, 48(%rax)
    movq %r8, 56(%rax)
    leaq volute_fcontext_trampoline(%rip), %r9
    movq %r9, 64(%rax)
    movq %r8, 72(%rax)
    movq %r8, 80(%rax)
    stmxcsr 0(%rax)
    fnstcw 4(%rax)
    retq
    .cfi_endproc

.p2align 4
volute_fcontext_trampoline:
    .cfi_startproc
    .cfi_undefined rip
    movq %rax, %rdi
    movq %rdx, %rsi
    callq *%r12
    ud2
    .cfi_endproc

.section .note.GNU-stack,"",@progbits
