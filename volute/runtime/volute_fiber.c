#define _DEFAULT_SOURCE

#include "volute_fiber.h"
#include "volute_runtime.h"

#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unwind.h>

#if defined(_WIN32)
#include <windows.h>
#else
#include <pthread.h>
#include <sys/mman.h>
#include <unistd.h>
#endif

/*
 * Guard-paged virtual stack pool (`VoluteStackPool`)
 */

enum {
    VOLUTE_MIN_STACK_SIZE = 65536,
    VOLUTE_STACK_POOL_CAP = 16,
    VOLUTE_STACK_POOL_MAX_BYTES = 16u * 1024u * 1024u,
    VOLUTE_STACK_MADV_THRESHOLD = 256u * 1024u,
};

typedef struct VoluteStack {
    void *mapping;
    size_t total_size;
    size_t usable_size;
    void *top;
    struct VoluteStack *prev;
    struct VoluteStack *next;
} VoluteStack;

typedef struct VoluteStackPool {
    VoluteStack *head;
    VoluteStack *tail;
    size_t count;
    size_t total_bytes;
    bool atexit_registered;
} VoluteStackPool;

static VoluteStackPool volute_stack_pool = { NULL, NULL, 0, 0, false };
#if defined(_WIN32)
static SRWLOCK volute_stack_pool_lock = SRWLOCK_INIT;
static void volute_pool_acquire(void) { AcquireSRWLockExclusive(&volute_stack_pool_lock); }
static void volute_pool_release(void) { ReleaseSRWLockExclusive(&volute_stack_pool_lock); }
#else
static pthread_mutex_t volute_stack_pool_lock = PTHREAD_MUTEX_INITIALIZER;
static void volute_pool_acquire(void) { pthread_mutex_lock(&volute_stack_pool_lock); }
static void volute_pool_release(void) { pthread_mutex_unlock(&volute_stack_pool_lock); }
#endif

static size_t volute_page_size(void) {
#if defined(_WIN32)
    SYSTEM_INFO si;
    GetSystemInfo(&si);
    return (size_t)si.dwPageSize;
#else
    long sz = sysconf(_SC_PAGESIZE);
    return sz > 0 ? (size_t)sz : 4096u;
#endif
}

static size_t volute_round_up(size_t n, size_t align) {
    return (n + align - 1u) & ~(align - 1u);
}

static void volute_stack_unmap(VoluteStack *stack) {
#if defined(_WIN32)
    VirtualFree(stack->mapping, 0, MEM_RELEASE);
#else
    munmap(stack->mapping, stack->total_size);
#endif
    free(stack);
}

static void volute_pool_unlink_locked(VoluteStack *stack) {
    if (stack->prev != NULL) {
        stack->prev->next = stack->next;
    } else {
        volute_stack_pool.head = stack->next;
    }
    if (stack->next != NULL) {
        stack->next->prev = stack->prev;
    } else {
        volute_stack_pool.tail = stack->prev;
    }
    stack->prev = NULL;
    stack->next = NULL;
    volute_stack_pool.count--;
    volute_stack_pool.total_bytes -= stack->total_size;
}

static void volute_stack_pool_drain(void) {
    volute_pool_acquire();
    VoluteStack *cur = volute_stack_pool.head;
    volute_stack_pool.head = NULL;
    volute_stack_pool.tail = NULL;
    volute_stack_pool.count = 0;
    volute_stack_pool.total_bytes = 0;
    volute_pool_release();
    while (cur != NULL) {
        VoluteStack *nxt = cur->next;
        volute_stack_unmap(cur);
        cur = nxt;
    }
}

static VoluteStack *volute_stack_acquire(size_t requested) {
    size_t page = volute_page_size();
    if (requested > SIZE_MAX - 2u * page) {
        fprintf(stderr, "volute: fiber stack size overflow (%zu bytes)\n", requested);
        abort();
    }
    if (requested < VOLUTE_MIN_STACK_SIZE) {
        requested = VOLUTE_MIN_STACK_SIZE;
    }
    size_t usable = volute_round_up(requested, page);

    volute_pool_acquire();
    for (VoluteStack *cur = volute_stack_pool.head; cur != NULL; cur = cur->next) {
        if (cur->usable_size == usable) {
            volute_pool_unlink_locked(cur);
            volute_pool_release();
            return cur;
        }
    }
    volute_pool_release();

    size_t total = usable + page;
#if defined(_WIN32)
    void *mem = VirtualAlloc(NULL, total, MEM_RESERVE | MEM_COMMIT, PAGE_READWRITE);
    if (mem == NULL) {
        fprintf(stderr, "volute: failed to allocate fiber stack (%zu bytes)\n", total);
        abort();
    }
    DWORD old_prot = 0;
    if (!VirtualProtect(mem, page, PAGE_NOACCESS, &old_prot)) {
        fprintf(stderr, "volute: failed to protect fiber guard page\n");
        abort();
    }
#else
    void *mem = mmap(
        NULL, total, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0
    );
    if (mem == MAP_FAILED) {
        fprintf(stderr, "volute: failed to mmap fiber stack (%zu bytes)\n", total);
        abort();
    }
    if (mprotect(mem, page, PROT_NONE) != 0) {
        fprintf(stderr, "volute: failed to protect fiber guard page\n");
        abort();
    }
#endif
    VoluteStack *stack = (VoluteStack *)malloc(sizeof(VoluteStack));
    if (stack == NULL) {
        fprintf(stderr, "volute: out of memory allocating stack metadata\n");
        abort();
    }
    stack->mapping = mem;
    stack->total_size = total;
    stack->usable_size = usable;
    stack->top = (uint8_t *)mem + total;
    stack->prev = NULL;
    stack->next = NULL;

    bool register_atexit = false;
    volute_pool_acquire();
    if (!volute_stack_pool.atexit_registered) {
        volute_stack_pool.atexit_registered = true;
        register_atexit = true;
    }
    volute_pool_release();
    if (register_atexit) {
        atexit(volute_stack_pool_drain);
    }
    return stack;
}

static void volute_stack_release(VoluteStack *stack) {
    if (stack == NULL) {
        return;
    }
    if (stack->total_size > VOLUTE_STACK_POOL_MAX_BYTES) {
        volute_stack_unmap(stack);
        return;
    }
#if !defined(_WIN32)
    if (stack->usable_size >= VOLUTE_STACK_MADV_THRESHOLD) {
        size_t page = stack->total_size - stack->usable_size;
        (void)madvise((uint8_t *)stack->mapping + page, stack->usable_size, MADV_DONTNEED);
    }
#endif
    VoluteStack *evicted = NULL;
    volute_pool_acquire();
    while (volute_stack_pool.tail != NULL &&
           (volute_stack_pool.count >= VOLUTE_STACK_POOL_CAP ||
            volute_stack_pool.total_bytes + stack->total_size > VOLUTE_STACK_POOL_MAX_BYTES)) {
        VoluteStack *lru = volute_stack_pool.tail;
        volute_pool_unlink_locked(lru);
        lru->next = evicted;
        evicted = lru;
    }
    stack->prev = NULL;
    stack->next = volute_stack_pool.head;
    if (volute_stack_pool.head != NULL) {
        volute_stack_pool.head->prev = stack;
    } else {
        volute_stack_pool.tail = stack;
    }
    volute_stack_pool.head = stack;
    volute_stack_pool.count++;
    volute_stack_pool.total_bytes += stack->total_size;
    volute_pool_release();

    while (evicted != NULL) {
        VoluteStack *nxt = evicted->next;
        volute_stack_unmap(evicted);
        evicted = nxt;
    }
}

/*
 * Fiber, Continuation, Task, and Trampoline structures
 */

typedef enum VoluteFiberState {
    VOLUTE_FIBER_READY = 0,
    VOLUTE_FIBER_SUSPENDED = 1,
    VOLUTE_FIBER_DONE = 2,
    VOLUTE_FIBER_UNWOUND = 3,
} VoluteFiberState;

typedef struct VoluteFiber {
    VoluteFcontext ctx;
    VoluteFcontext caller_ctx;
    VoluteStack *stack;
    VoluteFiberState state;
    uintptr_t root_cfa;
    VoluteTaskEntryFn entry_fn;
    struct VoluteTask *start_task;
    void *body_ptr;
    VoluteAwaitThunkFn suspend_thunk;
    void *suspend_args;
    void *resume_slot;
    VoluteDropFn resume_drop_fn;
    struct _Unwind_Exception unwind_exc;
    struct VoluteFiber *next_ready;
} VoluteFiber;

typedef struct VoluteCont {
    VoluteFiber *fiber;
} VoluteCont;

typedef enum VoluteTaskKind {
    VOLUTE_TASK_START = 0,
    VOLUTE_TASK_RESUME = 1,
} VoluteTaskKind;

typedef struct VoluteTask {
    VoluteTaskKind kind;
    uint8_t consumed;
    size_t payload_size;
    size_t payload_offset;
    size_t stack_size;
    VoluteTaskEntryFn entry_fn;
    VoluteDropFn drop_fn;
    VoluteFiber *fiber;
} VoluteTask;

typedef struct VoluteTrampoline {
    VoluteFiber *head;
    VoluteFiber *tail;
} VoluteTrampoline;

static _Thread_local VoluteFiber *volute_current_fiber = NULL;
static _Thread_local VoluteTrampoline *volute_current_trampoline = NULL;

static const _Unwind_Exception_Class VOLUTE_UNWIND_CLASS =
    ((uint64_t)'V' << 56) | ((uint64_t)'O' << 48) | ((uint64_t)'L' << 40) |
    ((uint64_t)'U' << 32) | ((uint64_t)'T' << 24) | ((uint64_t)'E' << 16) |
    ((uint64_t)'U' << 8) | ((uint64_t)'W');

static void volute_fiber_destroy(VoluteFiber *fiber) {
    if (fiber->start_task != NULL) {
        volute_free(fiber->start_task);
        fiber->start_task = NULL;
    }
    volute_stack_release(fiber->stack);
    fiber->stack = NULL;
    volute_free(fiber);
}

static void volute_fiber_entry(VoluteTransfer tr) {
    VoluteFiber *fiber = (VoluteFiber *)tr.data;
    volatile uintptr_t anchor = 0;
    fiber->caller_ctx = tr.fctx;
    fiber->root_cfa = (uintptr_t)&anchor;
    fiber->entry_fn(fiber->body_ptr);
    fiber->state = VOLUTE_FIBER_DONE;
    volute_fcontext_jump(fiber->caller_ctx, fiber);
    abort();
}

static void volute_unwind_cleanup(
    _Unwind_Reason_Code reason, struct _Unwind_Exception *exc
) {
    (void)reason;
    (void)exc;
}

static _Unwind_Reason_Code volute_unwind_stop(
    int version,
    _Unwind_Action actions,
    _Unwind_Exception_Class exc_class,
    struct _Unwind_Exception *exc,
    struct _Unwind_Context *context,
    void *stop_param
) {
    (void)version;
    (void)exc_class;
    (void)exc;
    VoluteFiber *fiber = (VoluteFiber *)stop_param;
    uintptr_t cfa = (uintptr_t)_Unwind_GetCFA(context);
    if ((actions & _UA_END_OF_STACK) ||
        (fiber->root_cfa != 0 && cfa > fiber->root_cfa)) {
        fiber->state = VOLUTE_FIBER_UNWOUND;
        volute_fcontext_jump(fiber->caller_ctx, fiber);
        abort();
    }
    return _URC_NO_REASON;
}

static void volute_unwind_ontop(VoluteTransfer tr) {
    VoluteFiber *fiber = (VoluteFiber *)tr.data;
    fiber->caller_ctx = tr.fctx;
    memset(&fiber->unwind_exc, 0, sizeof(fiber->unwind_exc));
    fiber->unwind_exc.exception_class = VOLUTE_UNWIND_CLASS;
    fiber->unwind_exc.exception_cleanup = volute_unwind_cleanup;
    _Unwind_ForcedUnwind(&fiber->unwind_exc, volute_unwind_stop, fiber);
    abort();
}

static void volute_fiber_force_unwind(VoluteFiber *fiber) {
    VoluteFiber *prev_fiber = volute_current_fiber;
    VoluteTrampoline *prev_tr = volute_current_trampoline;
    volute_current_fiber = NULL;
    volute_current_trampoline = NULL;
    volute_fcontext_ontop(fiber->ctx, fiber, volute_unwind_ontop);
    volute_current_fiber = prev_fiber;
    volute_current_trampoline = prev_tr;
    volute_fiber_destroy(fiber);
}

static void volute_trampoline_cleanup(VoluteTrampoline *tr) {
    while (tr->head != NULL) {
        VoluteFiber *f = tr->head;
        tr->head = f->next_ready;
        f->next_ready = NULL;
        if (f->state == VOLUTE_FIBER_SUSPENDED || f->state == VOLUTE_FIBER_READY) {
            if (f->root_cfa != 0) {
                if (f->resume_drop_fn != NULL && f->resume_slot != NULL) {
                    VoluteDropFn drop = f->resume_drop_fn;
                    f->resume_drop_fn = NULL;
                    drop(f->resume_slot);
                }
                volute_fiber_force_unwind(f);
            } else {
                if (f->start_task != NULL && f->start_task->drop_fn != NULL &&
                    f->start_task->payload_size > 0) {
                    f->start_task->drop_fn(f->body_ptr);
                }
                volute_fiber_destroy(f);
            }
        } else {
            volute_fiber_destroy(f);
        }
    }
    tr->tail = NULL;
}

static void volute_trampoline_scope_clear(int *unused) {
    (void)unused;
    volute_current_trampoline = NULL;
}

static void *volute_alloc_counted(size_t size, const char *type_name) {
    uint8_t *base = (uint8_t *)volute_alloc(
        VOLUTE_RC_HEADER_BYTES + size, VOLUTE_RC_HEADER_BYTES, type_name
    );
    _Atomic int64_t *rc = (_Atomic int64_t *)base;
    atomic_init(rc, 1);
    return base + VOLUTE_RC_HEADER_BYTES;
}

static void *volute_alloc_cont(VoluteFiber *fiber) {
    VoluteCont *cont = (VoluteCont *)volute_alloc_counted(sizeof(VoluteCont), "Cont");
    cont->fiber = fiber;
    return cont;
}

static VoluteFiber *volute_cont_take(VoluteCont *cont, const char *what) {
    VoluteFiber *fiber = cont->fiber;
    if (fiber == NULL) {
        fprintf(stderr, "volute: %s called on an already-consumed Cont\n", what);
        abort();
    }
    cont->fiber = NULL;
    return fiber;
}

static void volute_trampoline_drive(VoluteFiber *initial) {
    initial->next_ready = NULL;
    if (volute_current_trampoline != NULL) {
        if (volute_current_trampoline->tail != NULL) {
            volute_current_trampoline->tail->next_ready = initial;
        } else {
            volute_current_trampoline->head = initial;
        }
        volute_current_trampoline->tail = initial;
        return;
    }

    __attribute__((cleanup(volute_trampoline_cleanup))) VoluteTrampoline tr = {
        initial, initial
    };

    while (tr.head != NULL) {
        VoluteFiber *fiber = tr.head;
        tr.head = fiber->next_ready;
        if (tr.head == NULL) {
            tr.tail = NULL;
        }
        fiber->next_ready = NULL;

        VoluteFiber *prev_fiber = volute_current_fiber;
        volute_current_fiber = fiber;
        fiber->resume_drop_fn = NULL;
        VoluteTransfer res = volute_fcontext_jump(fiber->ctx, fiber);
        volute_current_fiber = prev_fiber;
        fiber->ctx = res.fctx;

        if (fiber->state == VOLUTE_FIBER_DONE) {
            volute_fiber_destroy(fiber);
        } else if (fiber->state == VOLUTE_FIBER_SUSPENDED) {
            VoluteAwaitThunkFn thunk = fiber->suspend_thunk;
            void *args = fiber->suspend_args;
            void *cont = volute_alloc_cont(fiber);
            __attribute__((cleanup(volute_trampoline_scope_clear))) int scope = 0;
            (void)scope;
            volute_current_trampoline = &tr;
            thunk(args, cont);
        }
    }
}

static void volute_task_release(void *ptr) {
    VoluteTask *task = (VoluteTask *)ptr;
    if (task == NULL) {
        return;
    }
    if (!task->consumed) {
        task->consumed = 1;
        if (task->drop_fn != NULL && task->payload_size > 0) {
            task->drop_fn((uint8_t *)task + task->payload_offset);
        }
        if (task->kind == VOLUTE_TASK_RESUME && task->fiber != NULL) {
            VoluteFiber *fiber = task->fiber;
            task->fiber = NULL;
            volute_fiber_force_unwind(fiber);
        }
    }
    volute_free(task);
}

static void *volute_wrap_task_host_ref(VoluteTask *task) {
    VoluteHostRef *ref =
        (VoluteHostRef *)volute_alloc_counted(sizeof(VoluteHostRef), "Task");
    ref->value = task;
    ref->release = volute_task_release;
    return ref;
}

static VoluteTask *volute_alloc_task(
    const void *payload_ptr, size_t payload_size, size_t payload_align
) {
    size_t align = payload_align > 8u ? payload_align : 8u;
    size_t off = volute_round_up(sizeof(VoluteTask), align);
    size_t total = off + payload_size;
    VoluteTask *task = (VoluteTask *)volute_alloc(total, align, "VoluteTask");
    memset(task, 0, sizeof(VoluteTask));
    task->payload_size = payload_size;
    task->payload_offset = off;
    if (payload_size > 0 && payload_ptr != NULL) {
        memcpy((uint8_t *)task + off, payload_ptr, payload_size);
    }
    return task;
}

/*
 * Public runtime entrypoints called by emitted LLVM IR
 */

void volute_fiber_suspend(
    VoluteAwaitThunkFn thunk,
    void *args_ptr,
    void *resume_slot
) {
    VoluteFiber *fiber = volute_current_fiber;
    if (fiber == NULL) {
        fprintf(stderr, "volute: await called outside of a Task\n");
        abort();
    }
    fiber->suspend_thunk = thunk;
    fiber->suspend_args = args_ptr;
    fiber->resume_slot = resume_slot;
    fiber->state = VOLUTE_FIBER_SUSPENDED;
    VoluteTrampoline *prev_tr = volute_current_trampoline;
    volute_current_trampoline = NULL;
    VoluteTransfer back = volute_fcontext_jump(fiber->caller_ctx, fiber);
    volute_current_trampoline = prev_tr;
    fiber->caller_ctx = back.fctx;
}

void *volute_task_start(
    const void *body_ptr,
    size_t body_size,
    size_t body_align,
    size_t stack_size,
    VoluteTaskEntryFn entry_fn,
    VoluteDropFn drop_fn
) {
    VoluteTask *task = volute_alloc_task(body_ptr, body_size, body_align);
    task->kind = VOLUTE_TASK_START;
    task->stack_size = stack_size;
    task->entry_fn = entry_fn;
    task->drop_fn = drop_fn;
    return volute_wrap_task_host_ref(task);
}

void volute_task_run(void *task_host_ref) {
    VoluteHostRef *ref = (VoluteHostRef *)task_host_ref;
    VoluteTask *task = (VoluteTask *)ref->value;
    if (task == NULL || task->consumed) {
        fprintf(stderr, "volute: task.run called on an already-consumed Task\n");
        abort();
    }
    task->consumed = 1;
    if (task->kind == VOLUTE_TASK_START) {
        ref->value = NULL;
        VoluteFiber *fiber = (VoluteFiber *)volute_alloc(
            sizeof(VoluteFiber), 16, "VoluteFiber"
        );
        memset(fiber, 0, sizeof(VoluteFiber));
        fiber->stack = volute_stack_acquire(task->stack_size);
        fiber->entry_fn = task->entry_fn;
        fiber->start_task = task;
        fiber->body_ptr =
            task->payload_size > 0 ? (uint8_t *)task + task->payload_offset : NULL;
        fiber->state = VOLUTE_FIBER_READY;
        fiber->ctx = volute_fcontext_make(
            fiber->stack->top,
            fiber->stack->usable_size,
            fiber->stack->total_size,
            volute_fiber_entry
        );
        volute_trampoline_drive(fiber);
    } else {
        VoluteFiber *fiber = task->fiber;
        task->fiber = NULL;
        if (task->payload_size > 0) {
            void *payload = (uint8_t *)task + task->payload_offset;
            if (fiber->resume_slot != NULL) {
                memcpy(fiber->resume_slot, payload, task->payload_size);
                fiber->resume_drop_fn = task->drop_fn;
            } else if (task->drop_fn != NULL) {
                task->drop_fn(payload);
            }
        }
        task->drop_fn = NULL;
        fiber->state = VOLUTE_FIBER_READY;
        volute_trampoline_drive(fiber);
    }
}

void volute_cont_resume(
    void *cont_ptr,
    const void *value_ptr,
    size_t value_size,
    VoluteDropFn drop_fn
) {
    VoluteFiber *fiber = volute_cont_take((VoluteCont *)cont_ptr, "cont.resume");
    if (value_size > 0 && value_ptr != NULL) {
        if (fiber->resume_slot != NULL) {
            memcpy(fiber->resume_slot, value_ptr, value_size);
            fiber->resume_drop_fn = drop_fn;
        } else if (drop_fn != NULL) {
            drop_fn((void *)value_ptr);
        }
    }
    fiber->state = VOLUTE_FIBER_READY;
    volute_trampoline_drive(fiber);
}

void *volute_cont_bind(
    void *cont_ptr,
    const void *value_ptr,
    size_t value_size,
    size_t value_align,
    VoluteDropFn drop_fn
) {
    VoluteFiber *fiber = volute_cont_take((VoluteCont *)cont_ptr, "cont.bind");
    VoluteTask *task = volute_alloc_task(value_ptr, value_size, value_align);
    task->kind = VOLUTE_TASK_RESUME;
    task->fiber = fiber;
    task->drop_fn = drop_fn;
    return volute_wrap_task_host_ref(task);
}

void volute_cont_drop(void *cont_ptr) {
    VoluteCont *cont = (VoluteCont *)cont_ptr;
    VoluteFiber *fiber = cont->fiber;
    if (fiber != NULL) {
        cont->fiber = NULL;
        volute_fiber_force_unwind(fiber);
    }
}
