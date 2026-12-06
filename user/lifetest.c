// W07 lifecycle test: sample file/inode/buffer and slab counters before and
// after a workload, 1 warm-up round + ROUNDS measured rounds.
// Built only with LIFETEST=1; needs the lifestat() test syscall.

#include "kernel/types.h"
#include "kernel/fcntl.h"
#include "user/user.h"

#ifndef LT_REV
#define LT_REV "unknown"
#endif
#ifndef LT_CPUS
#define LT_CPUS 0
#endif

#define ROUNDS 5
#define NF     10   // files per round
#define FSZ    2048 // bytes per file (2 blocks)

enum {
  S_FILE,
  S_INODE,
  S_CACHED,
  S_HELD,
  S_C64,
  S_C128 = S_C64 + 3,
  S_C256 = S_C128 + 3,
  S_C1280 = S_C256 + 3,
  S_FREE = S_C1280 + 3,
  S_N
};

static int pass, fail;
static char buf[FSZ];

static void
snap(uint64 *s)
{
  if (lifestat(s) < 0) {
    printf("KT|error|lifestat failed (kernel built without LIFETEST?)\n");
    exit(1);
  }
}

static void
report(char *id, char *expected, int want, int actual)
{
  if (want == actual)
    pass++;
  else
    fail++;
  printf("KT|case=%s|expected=%s|want=%d|actual=%d|result=%s\n", id, expected,
         want, actual, want == actual ? "PASS" : "FAIL");
}

static void
name_of(char *name, int i)
{
  name[0] = 'l';
  name[1] = 't';
  name[2] = '0' + i;
  name[3] = 0;
}

// Write, read back, share through fork/dup, then unlink NF files.
static int
workload(int round)
{
  char name[4];
  int i, j, bad = 0;

  for (i = 0; i < NF; i++) {
    name_of(name, i);
    memset(buf, 'a' + (round + i) % 26, FSZ);
    int fd = open(name, O_CREATE | O_RDWR);
    if (fd < 0 || write(fd, buf, FSZ) != FSZ)
      bad++;
    if (fd >= 0)
      close(fd);
  }
  for (i = 0; i < NF; i++) {
    name_of(name, i);
    int fd = open(name, O_RDONLY);
    if (fd < 0 || read(fd, buf, FSZ) != FSZ)
      bad++;
    for (j = 0; j < FSZ; j++)
      if (buf[j] != 'a' + (round + i) % 26) {
        bad++;
        break;
      }
    if (fd >= 0)
      close(fd);
  }
  int fd = open("lt0", O_RDONLY), kids = 0;
  for (i = 0; i < 2; i++) {
    int pid = fork();
    if (pid < 0) {
      bad++;
      continue;
    }
    if (pid == 0) {
      int fd2 = dup(fd);
      int ok = fd2 >= 0 && read(fd2, buf, 100) == 100;
      close(fd2);
      close(fd);
      exit(!ok);
    }
    kids++;
  }
  for (i = 0; i < kids; i++) {
    int st = -1;
    if (wait(&st) < 0 || st != 0)
      bad++;
  }
  close(fd);
  for (i = 0; i < NF; i++) {
    name_of(name, i);
    if (unlink(name) < 0)
      bad++;
  }
  return bad;
}

int
main(void)
{
  uint64 b[S_N], a[S_N], first[S_N];
  int r, st;
  int file_back = 0, inode_back = 0, held_zero = 0, slab_match = 0;
  int cache_same = 0, pages_same = 0, free_same = 0, wl_ok = 0;

  snap(b);
  printf("KT|begin|harness=lifecycle|rev=%s|cpus=%d|rounds=%d|warmup=1|nf=%d|"
         "fsz=%d\n",
         LT_REV, LT_CPUS, ROUNDS, NF, FSZ);
  for (r = 0; r <= ROUNDS; r++) {
    snap(b);
    st = -1;
    int pid = fork();
    if (pid == 0)
      exit(workload(r) != 0);
    if (pid < 0 || wait(&st) != pid)
      st = -1;
    snap(a);
    printf("KT|round=%d|warmup=%d|file=%lu>%lu|inode=%lu>%lu|cached=%lu>%lu|"
           "held=%lu|c64=%lu>%lu|c256=%lu>%lu|c1280=%lu>%lu|pages=%lu/%lu/"
           "%lu/%lu|empty=%lu/%lu/%lu/%lu|free=%lu>%lu|wl=%s\n",
           r, r == 0, b[S_FILE], a[S_FILE], b[S_INODE], a[S_INODE], b[S_CACHED],
           a[S_CACHED], a[S_HELD], b[S_C64], a[S_C64], b[S_C256], a[S_C256],
           b[S_C1280], a[S_C1280], a[S_C64 + 1], a[S_C128 + 1], a[S_C256 + 1],
           a[S_C1280 + 1], a[S_C64 + 2], a[S_C128 + 2], a[S_C256 + 2],
           a[S_C1280 + 2], b[S_FREE], a[S_FREE], st == 0 ? "ok" : "bad");
    if (r == 0)
      continue;
    if (r == 1)
      memmove(first, a, sizeof(a));
    file_back += a[S_FILE] == b[S_FILE];
    inode_back += a[S_INODE] == b[S_INODE];
    held_zero += a[S_HELD] == 0;
    slab_match += a[S_FILE] == a[S_C64] && a[S_INODE] == a[S_C256] &&
                  a[S_CACHED] == a[S_C1280];
    cache_same += a[S_CACHED] == first[S_CACHED];
    pages_same += a[S_C64 + 1] == first[S_C64 + 1] &&
                  a[S_C256 + 1] == first[S_C256 + 1] &&
                  a[S_C1280 + 1] == first[S_C1280 + 1];
    free_same += a[S_FREE] == first[S_FREE];
    wl_ok += st == 0;
  }
  report("L01-workload-ok", "rounds", ROUNDS, wl_ok);
  report("L02-file-back", "rounds", ROUNDS, file_back);
  report("L03-inode-back", "rounds", ROUNDS, inode_back);
  report("L04-buf-held-zero", "rounds", ROUNDS, held_zero);
  report("L05-client-eq-slab", "rounds", ROUNDS, slab_match);
  report("L06-buf-cache-stable", "rounds", ROUNDS, cache_same);
  report("L07-slab-pages-stable", "rounds", ROUNDS, pages_same);
  report("L08-free-pages-stable", "rounds", ROUNDS, free_same);
  printf("KT|end|harness=lifecycle|pass=%d|fail=%d|summary=%s\n", pass, fail,
         fail ? "HAS_FAIL" : "ALL_PASS");
  exit(fail != 0);
}
