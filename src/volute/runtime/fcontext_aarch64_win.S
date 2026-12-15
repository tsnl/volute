.text
.p2align 2

.globl volute_fcontext_jump
volute_fcontext_jump:
    .seh_proc volute_fcontext_jump
    sub sp, sp, #192
    .seh_stackalloc 192
    stp d8, d9, [sp, #0]
    .seh_save_fregp d8, 0
    stp d10, d11, [sp, #16]
    .seh_save_fregp d10, 16
    stp d12, d13, [sp, #32]
    .seh_save_fregp d12, 32
    stp d14, d15, [sp, #48]
    .seh_save_fregp d14, 48
    stp x19, x20, [sp, #64]
    .seh_save_regp x19, 64
    stp x21, x22, [sp, #80]
    .seh_save_regp x21, 80
    stp x23, x24, [sp, #96]
    .seh_save_regp x23, 96
    stp x25, x26, [sp, #112]
    .seh_save_regp x25, 112
    stp x27, x28, [sp, #128]
    .seh_save_regp x27, 128
    stp x29, x30, [sp, #144]
    .seh_save_fplr 144
    .seh_endprologue
    ldr x9, [x18, #0x08]
    ldr x10, [x18, #0x10]
    stp x9, x10, [sp, #160]
    ldr x9, [x18, #0x1478]
    mrs x10, fpcr
    stp x9, x10, [sp, #176]

    mov x2, sp
    mov sp, x0
    mov x0, x2

    ldp x9, x10, [sp, #160]
    str x9, [x18, #0x08]
    str x10, [x18, #0x10]
    ldp x9, x10, [sp, #176]
    str x9, [x18, #0x1478]
    msr fpcr, x10
    ldp d8, d9, [sp, #0]
    ldp d10, d11, [sp, #16]
    ldp d12, d13, [sp, #32]
    ldp d14, d15, [sp, #48]
    ldp x19, x20, [sp, #64]
    ldp x21, x22, [sp, #80]
    ldp x23, x24, [sp, #96]
    ldp x25, x26, [sp, #112]
    ldp x27, x28, [sp, #128]
    ldp x29, x30, [sp, #144]
    add sp, sp, #192
    ret
    .seh_endproc

.p2align 2
.globl volute_fcontext_ontop
volute_fcontext_ontop:
    .seh_proc volute_fcontext_ontop
    sub sp, sp, #192
    .seh_stackalloc 192
    stp d8, d9, [sp, #0]
    .seh_save_fregp d8, 0
    stp d10, d11, [sp, #16]
    .seh_save_fregp d10, 16
    stp d12, d13, [sp, #32]
    .seh_save_fregp d12, 32
    stp d14, d15, [sp, #48]
    .seh_save_fregp d14, 48
    stp x19, x20, [sp, #64]
    .seh_save_regp x19, 64
    stp x21, x22, [sp, #80]
    .seh_save_regp x21, 80
    stp x23, x24, [sp, #96]
    .seh_save_regp x23, 96
    stp x25, x26, [sp, #112]
    .seh_save_regp x25, 112
    stp x27, x28, [sp, #128]
    .seh_save_regp x27, 128
    stp x29, x30, [sp, #144]
    .seh_save_fplr 144
    .seh_endprologue
    ldr x9, [x18, #0x08]
    ldr x10, [x18, #0x10]
    stp x9, x10, [sp, #160]
    ldr x9, [x18, #0x1478]
    mrs x10, fpcr
    stp x9, x10, [sp, #176]

    mov x3, sp
    mov sp, x0
    mov x0, x3

    ldp x9, x10, [sp, #160]
    str x9, [x18, #0x08]
    str x10, [x18, #0x10]
    ldp x9, x10, [sp, #176]
    str x9, [x18, #0x1478]
    msr fpcr, x10
    ldp d8, d9, [sp, #0]
    ldp d10, d11, [sp, #16]
    ldp d12, d13, [sp, #32]
    ldp d14, d15, [sp, #48]
    ldp x19, x20, [sp, #64]
    ldp x21, x22, [sp, #80]
    ldp x23, x24, [sp, #96]
    ldp x25, x26, [sp, #112]
    ldp x27, x28, [sp, #128]
    ldp x29, x30, [sp, #144]
    add sp, sp, #192
    br x2
    .seh_endproc

.p2align 2
.globl volute_fcontext_make
volute_fcontext_make:
    .seh_proc volute_fcontext_make
    .seh_endprologue
    /* x0=sp, x1=usable_size, x2=total_size, x3=fn */
    and x0, x0, #-16
    mov x4, x0
    sub x5, x4, x1
    sub x6, x4, x2
    sub x0, x0, #192
    stp xzr, xzr, [x0, #0]
    stp xzr, xzr, [x0, #16]
    stp xzr, xzr, [x0, #32]
    stp xzr, xzr, [x0, #48]
    stp x3, xzr, [x0, #64]
    stp xzr, xzr, [x0, #80]
    stp xzr, xzr, [x0, #96]
    stp xzr, xzr, [x0, #112]
    stp xzr, xzr, [x0, #128]
    adr x7, volute_fcontext_trampoline
    stp xzr, x7, [x0, #144]
    stp x4, x5, [x0, #160]
    mrs x7, fpcr
    stp x6, x7, [x0, #176]
    ret
    .seh_endproc

.p2align 2
volute_fcontext_trampoline:
    .seh_proc volute_fcontext_trampoline
    .seh_endprologue
    blr x19
    brk #0
    .seh_endproc
