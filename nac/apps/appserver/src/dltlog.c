/* Records the NAC's system log while logging is on (dltlog.h). */
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <time.h>
#include <unistd.h>

#include "child.h"
#include "cluster.h"
#include "dltlog.h"

#define SEGMENT (16LL * 1024 * 1024)
#define TOTAL (64LL * 1024 * 1024)      /* of the full ones; about 2.5 hours */
#define TMP_FREE (80LL * 1024 * 1024)   /* /tmp is memory, and the NAC needs it */
#define CONF_CHECK_S 3
#define RULES_CHECK_S 30
#define SILENT_S 60                     /* the log is never this quiet */
#define RETRY_S 10
#define NAME_LEN 32                     /* syslog-NNNN.dlt.gz.new */

static char root[256], dir[288], conf[256];
static long long segment_max = SEGMENT, total_max = TOTAL;
static pthread_mutex_t files_lock = PTHREAD_MUTEX_INITIALIZER;
static volatile sig_atomic_t stopping;
static volatile pid_t receiver;
static char current[NAME_LEN];
static int sequence;

void dltlog_hold(void) { pthread_mutex_lock(&files_lock); }
void dltlog_release(void) { pthread_mutex_unlock(&files_lock); }

static time_t uptime(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec;
}

static void program(char *path, size_t size, const char *name)
{
    snprintf(path, size, "%s%s", root, name);
}

/* ---- the firewall --------------------------------------------------------- */

static int rule(const char *what, int input)
{
    char path[320];
    program(path, sizeof path, "/usr/sbin/iptables");
    char *const in[] = { "iptables", "-w", (char *)what, "INPUT", "-i", "lo", "-p", "tcp", "--dport", "3490",
                         "-j", "ACCEPT", NULL };
    char *const out[] = { "iptables", "-w", (char *)what, "OUTPUT", "-o", "lo", "-p", "tcp", "--sport", "3490",
                          "-j", "ACCEPT", NULL };
    return child_run(path, input ? in : out, -1, 0, 20);
}

static void open_port(void)
{
    for (int input = 0; input < 2; input++)
        if (rule("-C", input) != 0 && !stopping)
            rule("-I", input);
}

static void close_port(void)
{
    for (int input = 0; input < 2; input++)
        for (int i = 0; i < 5 && rule("-D", input) == 0; i++)
            ;
}

/* ---- the files ------------------------------------------------------------ */

static int ends_with(const char *s, const char *end)
{
    size_t n = strlen(s), k = strlen(end);
    return n >= k && !strcmp(s + n - k, end);
}

static int ours(const struct dirent *e)
{
    return !strncmp(e->d_name, "syslog-", 7) && strlen(e->d_name) < NAME_LEN;
}

/* /tmp is writable by others: only a folder of our own */
static int make_dir(void)
{
    struct stat st;
    if (mkdir(dir, 0700) != 0 && errno != EEXIST)
        return -1;
    return lstat(dir, &st) == 0 && S_ISDIR(st.st_mode) && st.st_uid == geteuid() ? 0 : -1;
}

static long long size_of(const char *name)
{
    char path[640];
    struct stat st;
    snprintf(path, sizeof path, "%s/%s", dir, name);
    return lstat(path, &st) == 0 ? (long long)st.st_size : 0;
}

static void compress(const char *name)
{
    char gzip[320], from[640], to[660], done[660];
    program(gzip, sizeof gzip, "/bin/gzip");
    snprintf(from, sizeof from, "%s/%s", dir, name);
    snprintf(to, sizeof to, "%s.gz.new", from);
    snprintf(done, sizeof done, "%s.gz", from);
    int out = open(to, O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (out < 0)
        return;
    char *const argv[] = { "gzip", "-c", from, NULL };
    int rc = child_run(gzip, argv, out, 19, 300);
    if (close(out) == 0 && rc == 0 && rename(to, done) == 0)
        unlink(from);
    else
        unlink(to);     /* stays as it is, and is tried again with the next one */
}

static long long tmp_free(void)
{
    struct statvfs vfs;
    return statvfs(dir, &vfs) == 0 ? (long long)vfs.f_bavail * (long long)vfs.f_frsize : 0;
}

/* Compresses the full files and removes the oldest ones beyond the limits.
 * Returns 0 when there is room to go on. */
static int tidy(void)
{
    struct dirent **names;
    char path[640];
    dltlog_hold();
    int n = scandir(dir, &names, ours, alphasort);
    for (int i = 0; i < n; i++) {
        snprintf(path, sizeof path, "%s/%s", dir, names[i]->d_name);
        if (ends_with(names[i]->d_name, ".new"))
            unlink(path);       /* left by a service that was killed */
        else if (ends_with(names[i]->d_name, ".dlt") && strcmp(names[i]->d_name, current))
            compress(names[i]->d_name);
        free(names[i]);
    }
    if (n >= 0)
        free(names);

    long long total = 0;
    n = scandir(dir, &names, ours, alphasort);
    for (int i = 0; i < n; i++)
        if (strcmp(names[i]->d_name, current))
            total += size_of(names[i]->d_name);
    for (int i = 0; i < n; i++) {
        if (strcmp(names[i]->d_name, current) && (total > total_max || tmp_free() < TMP_FREE)) {
            total -= size_of(names[i]->d_name);
            snprintf(path, sizeof path, "%s/%s", dir, names[i]->d_name);
            unlink(path);
        }
        free(names[i]);
    }
    if (n >= 0)
        free(names);
    dltlog_release();
    return tmp_free() < TMP_FREE ? -1 : 0;
}

static int last_sequence(void)
{
    struct dirent **names;
    int last = 0, n = scandir(dir, &names, ours, alphasort);
    for (int i = 0; i < n; i++) {
        int v = atoi(names[i]->d_name + 7);
        if (v > last)
            last = v;
        free(names[i]);
    }
    if (n >= 0)
        free(names);
    return last;
}

/* ---- recording ------------------------------------------------------------ */

static void start_receiver(void)
{
    char dlt[320], path[640], name[NAME_LEN];
    program(dlt, sizeof dlt, "/usr/bin/dlt-receive");
    snprintf(name, sizeof name, "syslog-%04d.dlt", ++sequence % 1000000);
    snprintf(path, sizeof path, "%s/%s", dir, name);
    char *const argv[] = { "dlt-receive", "-o", path, "127.0.0.1", NULL };
    dltlog_hold();
    strcpy(current, name);
    dltlog_release();
    pid_t pid = child_start(dlt, argv, -1, 5);
    receiver = pid > 0 ? pid : 0;
}

static void stop_child(pid_t pid)
{
    if (pid > 0) {
        kill(pid, SIGTERM);
        child_wait(pid, 3);
    }
}

static void stop_receiver(void)
{
    pid_t pid = receiver;
    receiver = 0;
    stop_child(pid);
    dltlog_hold();
    current[0] = '\0';
    dltlog_release();
}

static void *record_thread(void *arg)
{
    (void)arg;
    int on = 0;
    long long size = 0;
    time_t conf_at = 0, rules_at = 0, grown_at = 0, retry_at = 0;

    close_port();               /* left open by a service that was killed */
    for (; !stopping; sleep(1)) {
        time_t now = uptime();
        if (!conf_at || now - conf_at >= CONF_CHECK_S) {
            conf_at = now;
            int want = cluster_logging(conf);
            if (want != on)
                fprintf(stderr, "system log: recording %s\n", want ? "on" : "off");
            if (on && !want) {
                stop_receiver();
                close_port();
                tidy();
            }
            if (want && !on)
                retry_at = 0;
            on = want;
        }
        if (!on)
            continue;

        if (!receiver) {
            if (now < retry_at)
                continue;
            retry_at = now + RETRY_S;
            if (make_dir() < 0)
                continue;
            if (!sequence)
                sequence = last_sequence();
            if (tidy() < 0) {
                fprintf(stderr, "system log: /tmp is nearly full, paused\n");
                retry_at = uptime() + 60;
                continue;
            }
            open_port();
            if (!stopping)
                start_receiver();
            size = 0;
            rules_at = grown_at = uptime();
            continue;
        }

        long long have = size_of(current);
        if (have > size) {
            size = have;
            grown_at = now;
        }
        if (child_ended(receiver) || now - grown_at >= SILENT_S) {
            fprintf(stderr, "system log: the receiver stopped, starting it again\n");
            stop_receiver();
            retry_at = now + RETRY_S;
        } else if (size >= segment_max || tmp_free() < TMP_FREE) {
            /* the next one first, so nothing is missed */
            pid_t old = receiver;
            start_receiver();
            sleep(1);
            stop_child(old);
            size = 0;
            grown_at = uptime();
            if (tidy() < 0)
                stop_receiver();
        } else if (now - rules_at >= RULES_CHECK_S) {
            rules_at = now;
            open_port();
        }
    }
    return NULL;
}

void dltlog_start(const char *conf_path, const char *root_dir)
{
    char path[320];
    const char *v;
    pthread_t t;
    pthread_attr_t attr;
    snprintf(root, sizeof root, "%s", root_dir);
    snprintf(dir, sizeof dir, "%s" DLTLOG_DIR, root);
    snprintf(conf, sizeof conf, "%s", conf_path ? conf_path : "");
    if (root[0]) {
        if ((v = getenv("NAC_DLT_SEGMENT")))
            segment_max = atoll(v);
        if ((v = getenv("NAC_DLT_TOTAL")))
            total_max = atoll(v);
    }
    program(path, sizeof path, "/usr/bin/dlt-receive");
    if (!conf[0] || access(path, X_OK) != 0)
        return;
    pthread_attr_init(&attr);
    pthread_attr_setdetachstate(&attr, PTHREAD_CREATE_DETACHED);
    if (pthread_create(&t, &attr, record_thread, NULL) != 0)
        fprintf(stderr, "system log: can't start the thread\n");
    pthread_attr_destroy(&attr);
}

void dltlog_stop(void)
{
    stopping = 1;
    if (receiver > 0) {
        kill(receiver, SIGTERM);
        close_port();
    }
}
