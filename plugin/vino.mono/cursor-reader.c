// Mono cursor reader — polls Hyprland's command socket for the cursor
// position at 25 Hz and prints "x, y" only when it changed.
//
// Built once by cursor-reader.sh into ~/.local/state/mono/ and exec'd
// by it (the python fallback in that script does the same job at ~2x the CPU
// and ~10 MB more RSS). Exits when its parent (quickshell) dies: a TERM to
// quickshell leaves Process children orphaned, and a leftover poll loop
// burns the machine. If HYPRLAND_INSTANCE_SIGNATURE goes stale (Hyprland
// restarted) the newest runtime socket that answers is used instead.
#include <dirent.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

#define MAXP 64

static char paths[MAXP][256];
static int npaths;

static void add_path(const char *p) {
  if (npaths >= MAXP || strlen(p) >= 256) return;
  for (int i = 0; i < npaths; i++)
    if (!strcmp(paths[i], p)) return;
  strcpy(paths[npaths++], p);
}

static const char *runtime_dir(char *buf, size_t sz) {
  const char *rt = getenv("XDG_RUNTIME_DIR");
  if (rt && *rt) return rt;
  snprintf(buf, sz, "/run/user/%d", (int)getuid());
  return buf;
}

// configured signature paths first; only a fallback when none answers
static void init_paths(void) {
  const char *sig = getenv("HYPRLAND_INSTANCE_SIGNATURE");
  char rtbuf[64];
  const char *rt = runtime_dir(rtbuf, sizeof rtbuf);
  if (sig && *sig) {
    char p[256];
    snprintf(p, sizeof p, "%s/hypr/%s/.socket.sock", rt, sig);
    add_path(p);
    snprintf(p, sizeof p, "/tmp/hypr/%s/.socket.sock", sig);
    add_path(p);
  }
}

struct cand {
  char p[256];
  long long mtime;
};

// newest $XDG_RUNTIME_DIR/hypr/*/.socket.sock first
static void rescan_paths(void) {
  char rtbuf[64], dir[300];
  const char *rt = runtime_dir(rtbuf, sizeof rtbuf);
  if (snprintf(dir, sizeof dir, "%s/hypr", rt) >= (int)sizeof dir) return;
  DIR *d = opendir(dir);
  if (!d) return;
  struct cand c[MAXP];
  int n = 0;
  struct dirent *e;
  while ((e = readdir(d)) && n < MAXP) {
    if (e->d_name[0] == '.') continue;
    char p[600];
    if (snprintf(p, sizeof p, "%s/%s/.socket.sock", dir, e->d_name)
        >= (int)sizeof p) continue;
    struct stat st;
    if (stat(p, &st) == 0 && S_ISSOCK(st.st_mode) && strlen(p) < 256) {
      strcpy(c[n].p, p);
      c[n].mtime = (long long)st.st_mtim.tv_sec * 1000000000LL
        + st.st_mtim.tv_nsec;
      n++;
    }
  }
  closedir(d);
  for (int i = 0; i < n; i++)
    for (int j = i + 1; j < n; j++)
      if (c[j].mtime > c[i].mtime) {
        struct cand t = c[i];
        c[i] = c[j];
        c[j] = t;
      }
  for (int i = 0; i < n; i++) add_path(c[i].p);
}

static int query(const char *path, char *out, size_t outsz) {
  int fd = socket(AF_UNIX, SOCK_STREAM, 0);
  if (fd < 0) return -1;
  struct sockaddr_un a;
  memset(&a, 0, sizeof a);
  a.sun_family = AF_UNIX;
  if (strlen(path) >= sizeof a.sun_path) {
    close(fd);
    return -1;
  }
  strcpy(a.sun_path, path);
  if (connect(fd, (struct sockaddr *)&a, sizeof a) < 0) {
    close(fd);
    return -1;
  }
  if (write(fd, "cursorpos", 9) != 9) {
    close(fd);
    return -1;
  }
  struct pollfd pfd = { .fd = fd, .events = POLLIN };
  if (poll(&pfd, 1, 500) <= 0) {
    close(fd);
    return -1;
  }
  ssize_t n = read(fd, out, outsz - 1);
  close(fd);
  if (n <= 0) return -1;
  out[n] = 0;
  while (n > 0 && (out[n - 1] == '\n' || out[n - 1] == '\r'
                   || out[n - 1] == ' ' || out[n - 1] == '\t'))
    out[--n] = 0;
  return n > 0 ? 0 : -1;
}

int main(void) {
  char line[128], last[128] = "";
  int last_ok = 0;
  pid_t ppid = getppid();
  init_paths();
  while (getppid() == ppid) {
    int ok = -1;
    // try the socket that worked last time first, then the rest
    for (int k = 0; k < npaths && ok < 0; k++) {
      int i = (last_ok + k) % npaths;
      if (query(paths[i], line, sizeof line) == 0) ok = i;
    }
    if (ok < 0) {
      int before = npaths;
      rescan_paths();
      for (int i = before; i < npaths && ok < 0; i++)
        if (query(paths[i], line, sizeof line) == 0) ok = i;
    }
    if (ok < 0) {
      struct timespec ts = { 0, 200000000 };
      nanosleep(&ts, NULL);
      continue;
    }
    last_ok = ok;
    if (strcmp(line, last) != 0) {
      strcpy(last, line);
      printf("%s\n", line);
      fflush(stdout);
    }
    struct timespec ts = { 0, 40000000 };
    nanosleep(&ts, NULL);
  }
  return 0;
}
