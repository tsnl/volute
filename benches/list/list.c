#include <inttypes.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

typedef struct Node {
    uint64_t head;
    struct Node *tail;
} Node;

static Node *cons(uint64_t head, Node *tail) {
    Node *n = (Node *)malloc(sizeof(Node));
    n->head = head;
    n->tail = tail;
    return n;
}

static Node *build_list(uint64_t n) {
    Node *acc = NULL;
    for (uint64_t i = n; i > 0; i--) {
        acc = cons(i, acc);
    }
    return acc;
}

static void free_list(Node *xs) {
    while (xs != NULL) {
        Node *next = xs->tail;
        free(xs);
        xs = next;
    }
}

#if BENCH_MODE == 1
int main(void) {
    Node *xs = build_list(4096);
    uint64_t acc = 0;
    for (uint64_t i = 50000; i > 0; i--) {
        uint64_t k = i;
        for (Node *cur = xs; cur != NULL; cur = cur->tail) {
            acc = acc * 31 + cur->head + k;
        }
    }
    free_list(xs);
    printf("%" PRIu64 "\n", acc);
    return 0;
}
#elif BENCH_MODE == 2
static void inc_all(Node *xs, uint64_t delta) {
    for (Node *cur = xs; cur != NULL; cur = cur->tail) {
        cur->head += delta;
    }
}

int main(void) {
    Node *xs = build_list(10000);
    for (uint64_t i = 5000; i > 0; i--) {
        inc_all(xs, i & 7);
    }
    uint64_t sum = 0;
    for (Node *cur = xs; cur != NULL; cur = cur->tail) {
        sum += cur->head;
    }
    free_list(xs);
    printf("%" PRIu64 "\n", sum);
    return 0;
}
#elif BENCH_MODE == 3
static uint64_t walk_list(const Node *xs) {
    uint64_t acc = 0;
    for (const Node *cur = xs; cur != NULL; cur = cur->tail) {
        acc = acc * 31 + cur->head;
    }
    return acc;
}

int main(void) {
    Node *base = build_list(2048);
    uint64_t acc = 0;
    for (uint64_t r = 25000; r > 0; r--) {
        Node *a = cons(r, base);
        Node *b = cons(r + 1, base);
        acc = acc ^ walk_list(a) ^ walk_list(b);
        free(a);
        free(b);
    }
    free_list(base);
    printf("%" PRIu64 "\n", acc);
    return 0;
}
#elif BENCH_MODE == 4
typedef struct {
    bool some;
    uint64_t value;
} OptionU64;

static OptionU64 find_eq(const Node *xs, uint64_t target) {
    for (const Node *cur = xs; cur != NULL; cur = cur->tail) {
        if (cur->head == target) {
            return (OptionU64){true, cur->head};
        }
    }
    return (OptionU64){false, 0};
}

int main(void) {
    Node *xs = build_list(1024);
    uint64_t acc = 0;
    for (uint64_t i = 200000; i > 0; i--) {
        uint64_t target = (i & 1023) + 1;
        OptionU64 found = find_eq(xs, target);
        acc = acc * 31 + (found.some ? found.value : 0);
    }
    free_list(xs);
    printf("%" PRIu64 "\n", acc);
    return 0;
}
#endif
