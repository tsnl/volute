.text
.p2align 4

/*
 * Windows x64 ABI (mingw-w64 / windows-gnu):
 * 16-byte struct VoluteTransfer is returned via caller-allocated hidden pointer
 * in %rcx (and passed by pointer in %rcx for >8-byte struct args).
 *   jump(%rcx=ret, %rdx=to, %r8=vp) -> %rax (target's saved ret)
 *   ontop(%rcx=ret, %rdx=to, %r8=vp, %r9=fn)
 *   make(%rcx=sp, %rdx=usable_size, %r8=total_size, %r9=fn) -> %rax
 *
 * Frame layout (264 bytes below return address; 264 % 16 == 8 so %rsp % 16 == 0):
 *   0..159:   xmm6..xmm15
 *   160:      gs:0x08   (NT_TIB.StackBase)
 *   168:      gs:0x10   (NT_TIB.StackLimit)
 *   176:      gs:0x1478 (TEB.DeallocationStack)
 *   184..240: r15, r14, r13, r12, rsi, rdi, rbx, rbp
 *   248:      saved hidden VoluteTransfer* return pointer (%rcx)
 *   256:      MXCSR (4 bytes)
 *   260:      x87 FCW (2 bytes)
 *   264:      return address
 */

.globl volute_fcontext_jump
volute_fcontext_jump:
    .seh_proc volute_fcontext_jump
    subq $264, %rsp
    .seh_stackalloc 264
    movaps %xmm6, 0(%rsp)
    .seh_savexmm %xmm6, 0
    movaps %xmm7, 16(%rsp)
    .seh_savexmm %xmm7, 16
    movaps %xmm8, 32(%rsp)
    .seh_savexmm %xmm8, 32
    movaps %xmm9, 48(%rsp)
    .seh_savexmm %xmm9, 48
    movaps %xmm10, 64(%rsp)
    .seh_savexmm %xmm10, 64
    movaps %xmm11, 80(%rsp)
    .seh_savexmm %xmm11, 80
    movaps %xmm12, 96(%rsp)
    .seh_savexmm %xmm12, 96
    movaps %xmm13, 112(%rsp)
    .seh_savexmm %xmm13, 112
    movaps %xmm14, 128(%rsp)
    .seh_savexmm %xmm14, 128
    movaps %xmm15, 144(%rsp)
    .seh_savexmm %xmm15, 144
    movq %r15, 184(%rsp)
    .seh_savereg %r15, 184
    movq %r14, 192(%rsp)
    .seh_savereg %r14, 192
    movq %r13, 200(%rsp)
    .seh_savereg %r13, 200
    movq %r12, 208(%rsp)
    .seh_savereg %r12, 208
    movq %rsi, 216(%rsp)
    .seh_savereg %rsi, 216
    movq %rdi, 224(%rsp)
    .seh_savereg %rdi, 224
    movq %rbx, 232(%rsp)
    .seh_savereg %rbx, 232
    movq %rbp, 240(%rsp)
    .seh_savereg %rbp, 240
    .seh_endprologue
    movq %gs:0x08, %r10
    movq %r10, 160(%rsp)
    movq %gs:0x10, %r10
    movq %r10, 168(%rsp)
    movq %gs:0x1478, %r10
    movq %r10, 176(%rsp)
    movq %rcx, 248(%rsp)
    stmxcsr 256(%rsp)
    fnstcw 260(%rsp)

    movq %rsp, %rax
    movq %rdx, %rsp
    movq 248(%rsp), %rcx
    movq %rax, 0(%rcx)
    movq %r8, 8(%rcx)

    ldmxcsr 256(%rsp)
    fldcw 260(%rsp)
    movq 160(%rsp), %r10
    movq %r10, %gs:0x08
    movq 168(%rsp), %r10
    movq %r10, %gs:0x10
    movq 176(%rsp), %r10
    movq %r10, %gs:0x1478
    movaps 0(%rsp), %xmm6
    movaps 16(%rsp), %xmm7
    movaps 32(%rsp), %xmm8
    movaps 48(%rsp), %xmm9
    movaps 64(%rsp), %xmm10
    movaps 80(%rsp), %xmm11
    movaps 96(%rsp), %xmm12
    movaps 112(%rsp), %xmm13
    movaps 128(%rsp), %xmm14
    movaps 144(%rsp), %xmm15
    movq 184(%rsp), %r15
    movq 192(%rsp), %r14
    movq 200(%rsp), %r13
    movq 208(%rsp), %r12
    movq 216(%rsp), %rsi
    movq 224(%rsp), %rdi
    movq 232(%rsp), %rbx
    movq 240(%rsp), %rbp
    addq $264, %rsp
    movq %rcx, %rax
    retq
    .seh_endproc

.p2align 4
.globl volute_fcontext_ontop
volute_fcontext_ontop:
    .seh_proc volute_fcontext_ontop
    subq $264, %rsp
    .seh_stackalloc 264
    movaps %xmm6, 0(%rsp)
    .seh_savexmm %xmm6, 0
    movaps %xmm7, 16(%rsp)
    .seh_savexmm %xmm7, 16
    movaps %xmm8, 32(%rsp)
    .seh_savexmm %xmm8, 32
    movaps %xmm9, 48(%rsp)
    .seh_savexmm %xmm9, 48
    movaps %xmm10, 64(%rsp)
    .seh_savexmm %xmm10, 64
    movaps %xmm11, 80(%rsp)
    .seh_savexmm %xmm11, 80
    movaps %xmm12, 96(%rsp)
    .seh_savexmm %xmm12, 96
    movaps %xmm13, 112(%rsp)
    .seh_savexmm %xmm13, 112
    movaps %xmm14, 128(%rsp)
    .seh_savexmm %xmm14, 128
    movaps %xmm15, 144(%rsp)
    .seh_savexmm %xmm15, 144
    movq %r15, 184(%rsp)
    .seh_savereg %r15, 184
    movq %r14, 192(%rsp)
    .seh_savereg %r14, 192
    movq %r13, 200(%rsp)
    .seh_savereg %r13, 200
    movq %r12, 208(%rsp)
    .seh_savereg %r12, 208
    movq %rsi, 216(%rsp)
    .seh_savereg %rsi, 216
    movq %rdi, 224(%rsp)
    .seh_savereg %rdi, 224
    movq %rbx, 232(%rsp)
    .seh_savereg %rbx, 232
    movq %rbp, 240(%rsp)
    .seh_savereg %rbp, 240
    .seh_endprologue
    movq %gs:0x08, %r10
    movq %r10, 160(%rsp)
    movq %gs:0x10, %r10
    movq %r10, 168(%rsp)
    movq %gs:0x1478, %r10
    movq %r10, 176(%rsp)
    movq %rcx, 248(%rsp)
    stmxcsr 256(%rsp)
    fnstcw 260(%rsp)

    movq %rsp, %rax
    movq %rdx, %rsp
    movq 248(%rsp), %rcx
    movq %rax, 0(%rcx)
    movq %r8, 8(%rcx)

    ldmxcsr 256(%rsp)
    fldcw 260(%rsp)
    movq 160(%rsp), %r10
    movq %r10, %gs:0x08
    movq 168(%rsp), %r10
    movq %r10, %gs:0x10
    movq 176(%rsp), %r10
    movq %r10, %gs:0x1478
    movaps 0(%rsp), %xmm6
    movaps 16(%rsp), %xmm7
    movaps 32(%rsp), %xmm8
    movaps 48(%rsp), %xmm9
    movaps 64(%rsp), %xmm10
    movaps 80(%rsp), %xmm11
    movaps 96(%rsp), %xmm12
    movaps 112(%rsp), %xmm13
    movaps 128(%rsp), %xmm14
    movaps 144(%rsp), %xmm15
    movq 184(%rsp), %r15
    movq 192(%rsp), %r14
    movq 200(%rsp), %r13
    movq 208(%rsp), %r12
    movq 216(%rsp), %rsi
    movq 224(%rsp), %rdi
    movq 232(%rsp), %rbx
    movq 240(%rsp), %rbp
    addq $264, %rsp
    jmpq *%r9
    .seh_endproc

.p2align 4
.globl volute_fcontext_make
volute_fcontext_make:
    .seh_proc volute_fcontext_make
    .seh_endprologue
    /* %rcx=sp, %rdx=usable_size, %r8=total_size, %r9=fn */
    movq %rcx, %rax
    andq $-16, %rax
    movq %rax, %r10
    subq %rdx, %r10
    movq %rax, %r11
    subq %r8, %r11
    movq %rax, %rdx
    leaq -16(%rdx), %r8
    subq $288, %rax

    movq $36, %rcx
1:
    decq %rcx
    movq $0, (%rax,%rcx,8)
    jnz 1b

    movq %rdx, 160(%rax)
    movq %r10, 168(%rax)
    movq %r11, 176(%rax)
    movq %r9, 208(%rax)
    movq %r8, 248(%rax)
    stmxcsr 256(%rax)
    fnstcw 260(%rax)
    leaq volute_fcontext_trampoline(%rip), %r11
    movq %r11, 264(%rax)
    retq
    .seh_endproc

.p2align 4
volute_fcontext_trampoline:
    .seh_proc volute_fcontext_trampoline
    subq $32, %rsp
    .seh_stackalloc 32
    .seh_endprologue
    movq %rax, %rcx
    callq *%r12
    ud2
    .seh_endproc
