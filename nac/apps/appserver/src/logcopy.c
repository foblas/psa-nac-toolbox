/* GET and POST logs.json: copies the apps' logs to a USB drive (logcopy.h). */
#define _GNU_SOURCE
#include <ctype.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <sys/types.h>
#include <sys/utsname.h>
#include <time.h>
#include <stdint.h>
#include <unistd.h>

#include "child.h"
#include "dltlog.h"
#include "logcopy.h"
#include "settings.h"

#define LOGS_API 1
#define MAX_DRIVES 8
#define MAX_LOGS 256
#define MARGIN (8 * 1024 * 1024)    /* bytes left free on the drive, and for info.txt and system/ */
#define CRASH_MAX (64LL * 1024 * 1024)   /* a larger crash file is left out */
#define PROGRAM_S 30            /* for one program of system/ */
#define LOCK_WAIT_S 20          /* for the USB updater to finish with a drive */
#define FOLDER "nac-logs"

struct drive {
    char id[64];
    char mount[256];
    char name[64];              /* printable ASCII without quotes and backslashes */
    int read_only;
    unsigned long long size, free;
};

struct logfile { char from[384], to[128]; };

enum copy_state { IDLE, COPYING, DONE, FAILED };
static const char *const state_names[] = { "idle", "copying", "done", "failed" };

static char fs_root[256];       /* "" on the NAC */
static __thread int for_zip;    /* this thread makes a download (logcopy_zip): leave the USB copy's state alone */
static char app_version[64] = "unknown";
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static struct {
    enum copy_state state;
    char drive[64], folder[128], error[160];
    int files;
    unsigned long long bytes;
} copy;

void logcopy_root(const char *dir)
{
    snprintf(fs_root, sizeof fs_root, "%s", dir);
}

/* ---- drives ------------------------------------------------------------- */

/* The mount table writes a space in a path as \040 */
static void unescape(char *s)
{
    char *out = s;
    while (*s) {
        if (s[0] == '\\' && s[1] >= '0' && s[1] <= '3' && s[2] >= '0' && s[2] <= '7' && s[3] >= '0' && s[3] <= '7') {
            *out++ = (char)((s[1] - '0') << 6 | (s[2] - '0') << 3 | (s[3] - '0'));
            s += 4;
        } else {
            *out++ = *s++;
        }
    }
    *out = '\0';
}

static int id_ok(const char *s)
{
    if (!*s || *s == '.')
        return 0;
    for (; *s; s++)
        if (!isalnum((unsigned char)*s) && !strchr("-_.", *s))
            return 0;
    return 1;
}

static int has_option(const char *options, const char *name)
{
    size_t n = strlen(name);
    for (const char *p = options; p; p = strchr(p, ',') ? strchr(p, ',') + 1 : NULL)
        if (!strncmp(p, name, n) && (p[n] == ',' || p[n] == '\0'))
            return 1;
    return 0;
}

/* Appends a sysfs text (the disk's vendor or model) to name, trimmed */
static void add_name(char *name, size_t size, const char *disk, const char *what)
{
    char path[384], text[64];
    snprintf(path, sizeof path, "%s/sys/block/%s/device/%s", fs_root, disk, what);
    FILE *f = fopen(path, "r");
    if (!f)
        return;
    size_t len = fread(text, 1, sizeof text - 1, f);
    fclose(f);
    text[len] = '\0';
    size_t n = strlen(name);
    int space = n > 0;
    for (char *p = text; *p && n + 2 < size; p++) {
        if (*p <= ' ' || *p > '~' || *p == '"' || *p == '\\') {
            space = n > 0;
            continue;
        }
        if (space)
            name[n++] = ' ';
        space = 0;
        name[n++] = *p;
    }
    name[n] = '\0';
}

static int find_drives(struct drive *drives)
{
    char path[320], media[320], line[1024];
    snprintf(path, sizeof path, "%s/proc/mounts", fs_root);
    snprintf(media, sizeof media, "%s/media/", fs_root);
    FILE *f = fopen(path, "r");
    if (!f)
        return 0;
    int count = 0;
    while (count < MAX_DRIVES && fgets(line, sizeof line, f)) {
        char dev[64], mount[256], type[32], options[256];
        struct statvfs vfs;
        if (sscanf(line, "%63s %255s %31s %255s", dev, mount, type, options) != 4)
            continue;
        unescape(mount);
        if (strncmp(dev, "/dev/sd", 7) || strcmp(type, "vfat") || strncmp(mount, media, strlen(media)))
            continue;
        const char *id = mount + strlen(media);
        if (!id_ok(id) || strlen(id) >= sizeof drives[0].id || statvfs(mount, &vfs) != 0)
            continue;
        int known = 0;
        for (int i = 0; i < count; i++)
            known |= !strcmp(drives[i].id, id);
        if (known)
            continue;
        struct drive *d = &drives[count++];
        memset(d, 0, sizeof *d);
        strcpy(d->id, id);
        strcpy(d->mount, mount);
        d->read_only = has_option(options, "ro");
        d->size = (unsigned long long)vfs.f_blocks * vfs.f_frsize;
        d->free = (unsigned long long)vfs.f_bavail * vfs.f_frsize;
        char disk[64];
        snprintf(disk, sizeof disk, "%s", dev + 5);
        disk[strcspn(disk, "0123456789")] = '\0';
        add_name(d->name, sizeof d->name, disk, "vendor");
        add_name(d->name, sizeof d->name, disk, "model");
        if (!d->name[0])
            strcpy(d->name, "USB drive");
    }
    fclose(f);
    return count;
}

/* ---- the lock shared with the USB updater -------------------------------- */

static void lock_path(char *path, size_t size)
{
    snprintf(path, size, "%s" LOGCOPY_LOCK, fs_root);
}

/* Whether the process named by the lock still runs and is one that takes it */
static int holder_alive(const char *target)
{
    long pid;
    char path[64], cmd[512];
    if (sscanf(target, "pid-%ld", &pid) != 1 || pid <= 1)
        return 0;
    snprintf(path, sizeof path, "/proc/%ld/cmdline", pid);
    FILE *f = fopen(path, "r");
    if (!f)
        return 0;
    size_t n = fread(cmd, 1, sizeof cmd - 1, f);
    fclose(f);
    for (size_t i = 0; i < n; i++)
        if (!cmd[i])
            cmd[i] = ' ';
    cmd[n] = '\0';
    return strstr(cmd, "usbupdate") || (strstr(cmd, "appserver") && pid != (long)getpid());
}

static int take_lock(void)
{
    char path[320], mine[32], target[64];
    lock_path(path, sizeof path);
    snprintf(mine, sizeof mine, "pid-%ld", (long)getpid());
    for (int tries = 0; tries < LOCK_WAIT_S * 4; tries++) {
        if (symlink(mine, path) == 0)
            return 0;
        if (errno != EEXIST)
            return -1;
        ssize_t n = readlink(path, target, sizeof target - 1);
        target[n > 0 ? n : 0] = '\0';
        if (n > 0 && !holder_alive(target))
            unlink(path);
        else
            usleep(250 * 1000);
    }
    errno = EBUSY;
    return -1;
}

static void drop_lock(void)
{
    char path[320];
    lock_path(path, sizeof path);
    unlink(path);
}

/* ---- the copy ------------------------------------------------------------ */

static int fail(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static int fail(const char *fmt, ...)
{
    char text[sizeof copy.error];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(text, sizeof text, fmt, ap);
    va_end(ap);
    for (char *p = text; *p; p++)   /* it goes into the reply as it is */
        if (*p < ' ' || *p > '~' || *p == '"' || *p == '\\')
            *p = '?';
    if (for_zip) {
        fprintf(stderr, "logs: download: %s\n", text);
        return -1;
    }
    pthread_mutex_lock(&lock);
    if (!copy.error[0])             /* the first one is the cause */
        strcpy(copy.error, text);
    pthread_mutex_unlock(&lock);
    return -1;
}

/* mount -o remount,<mode>: BusyBox's keeps the other options (nodev, noexec, ...) */
static int remount(const char *mount, const char *mode)
{
    char program[320], options[32];
    snprintf(program, sizeof program, "%s/bin/mount", fs_root);
    snprintf(options, sizeof options, "remount,%s", mode);
    char *const argv[] = { "mount", "-o", options, (char *)mount, NULL };
    /* read-only writes out what is left first, which can take long */
    return child_run(program, argv, -1, 0, 300) == 0 ? 0 : -1;
}

static void add_log(struct logfile *logs, int *count, const char *from, const char *to)
{
    for (int i = 0; i < *count; i++)
        if (!strcasecmp(logs[i].to, to))    /* FAT: the same file */
            return;
    if (*count < MAX_LOGS && strlen(from) < sizeof logs->from && strlen(to) < sizeof logs->to) {
        strcpy(logs[*count].from, from);
        strcpy(logs[*count].to, to);
        ++*count;
    }
}

static int ends_with(const char *s, const char *end)
{
    size_t n = strlen(s), k = strlen(end);
    return n >= k && !strcmp(s + n - k, end);
}

/* The files in dir whose names start with prefix and end with one of the two
 * endings, as <folder><name> */
static void add_files(struct logfile *logs, int *count, const char *dir, const char *prefix, const char *end,
                      const char *end2, const char *folder)
{
    DIR *d = opendir(dir);
    if (!d)
        return;
    for (struct dirent *e; (e = readdir(d));) {
        char from[640], to[320];
        if (strncmp(e->d_name, prefix, strlen(prefix)) || !id_ok(e->d_name) ||
            (!ends_with(e->d_name, end) && !ends_with(e->d_name, end2)))
            continue;
        snprintf(from, sizeof from, "%s/%s", dir, e->d_name);
        snprintf(to, sizeof to, "%s%s", folder, e->d_name);
        add_log(logs, count, from, to);
    }
    closedir(d);
}

static void add_folder(struct logfile *logs, int *count, const char *dir, const char *prefix, const char *folder)
{
    add_files(logs, count, dir, prefix, ".log", ".log.1", folder);
}

/* What the NAC keeps of crashed programs, all in one folder: a file in a
 * folder of its own gets that folder's name in front */
static void add_crashes(struct logfile *logs, int *count, const char *dir, const char *to, int depth)
{
    DIR *d = opendir(dir);
    if (!d)
        return;
    for (struct dirent *e; (e = readdir(d));) {
        char from[640], name[384];
        struct stat st;
        if (!id_ok(e->d_name))
            continue;
        snprintf(from, sizeof from, "%s/%s", dir, e->d_name);
        snprintf(name, sizeof name, "%s%s", to, e->d_name);
        if (lstat(from, &st) != 0)
            continue;
        if (S_ISREG(st.st_mode) && st.st_size <= CRASH_MAX) {
            add_log(logs, count, from, name);
        } else if (S_ISDIR(st.st_mode) && depth > 0 && strlen(name) < 100) {
            strcat(name, "_");
            add_crashes(logs, count, from, name, depth - 1);
        }
    }
    closedir(d);
}

static int find_logs(struct logfile *logs)
{
    char path[512];
    int count = 0;
    snprintf(path, sizeof path, "%s/tmp", fs_root);
    add_folder(logs, &count, path, "nac-", "");
    snprintf(path, sizeof path, "%s/tmp/nac-custom", fs_root);
    add_folder(logs, &count, path, "", "startup/");
    snprintf(path, sizeof path, "%s/update.log", settings_dir());
    add_log(logs, &count, path, "update.log");
    snprintf(path, sizeof path, "%s/var", settings_dir());
    add_folder(logs, &count, path, "", "");
    snprintf(path, sizeof path, "%s" DLTLOG_DIR, fs_root);
    add_files(logs, &count, path, "syslog-", ".dlt", ".dlt.gz", "syslog/");
    snprintf(path, sizeof path, "%s/tmp/crash_reports", fs_root);
    add_crashes(logs, &count, path, "crash/", 3);
    return count;
}

/* Opens a log: only a plain file. /tmp is writable by other users of the NAC,
 * so a link there must not bring another file along. */
static int open_log(const char *path, struct stat *st)
{
    int fd = open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
    if (fd >= 0 && (fstat(fd, st) != 0 || !S_ISREG(st->st_mode))) {
        close(fd);
        return -1;
    }
    return fd;
}

static int write_all(int fd, const char *buf, size_t len)
{
    while (len) {
        ssize_t n = write(fd, buf, len);
        if (n < 0 && errno == EINTR)
            continue;
        if (n <= 0)
            return -1;
        buf += n;
        len -= (size_t)n;
    }
    return 0;
}

static void count_file(unsigned long long bytes)
{
    if (for_zip)
        return;
    pthread_mutex_lock(&lock);
    copy.files++;
    copy.bytes += bytes;
    pthread_mutex_unlock(&lock);
}

static int close_written(int fd, const char *name)
{
    int bad = fsync(fd) != 0, e = errno;
    if (close(fd) != 0 && !bad) {
        bad = 1;
        e = errno;
    }
    return bad ? fail("Can't write %s: %s", name, strerror(e)) : 0;
}

/* One log, as long as it was when opened (the apps keep writing); a log that
 * is gone meanwhile is left out */
static int copy_log(const struct logfile *log, const char *folder)
{
    char to[640], buf[16384];
    struct stat st;
    int in = open_log(log->from, &st);
    if (in < 0)
        return 0;
    snprintf(to, sizeof to, "%s/%s", folder, log->to);
    int out = open(to, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0644);
    if (out < 0) {
        int e = errno;
        close(in);
        return fail("Can't write %s: %s", log->to, strerror(e));
    }
    unsigned long long left = (unsigned long long)st.st_size, done = 0;
    int result = 0;
    while (left) {
        ssize_t n = read(in, buf, left < sizeof buf ? (size_t)left : sizeof buf);
        if (n < 0 && errno == EINTR)
            continue;
        if (n < 0)
            result = fail("Can't read %s: %s", log->to, strerror(errno));
        if (n <= 0)
            break;
        if (write_all(out, buf, (size_t)n) < 0) {
            result = fail("Can't write %s: %s", log->to, strerror(errno));
            break;
        }
        left -= (unsigned long long)n;
        done += (unsigned long long)n;
    }
    close(in);
    if (close_written(out, log->to) < 0)
        result = -1;
    if (result == 0)
        count_file(done);
    return result;
}

static void put_file_line(FILE *out, const char *label, const char *path)
{
    char line[256] = "";
    FILE *f = fopen(path, "r");
    if (f) {
        if (!fgets(line, sizeof line, f))
            line[0] = '\0';
        fclose(f);
    }
    line[strcspn(line, "\r\n")] = '\0';
    fprintf(out, "%s%s\n", label, line[0] ? line : "unknown");
}

static int is_secret(const char *line)
{
    static const char *const words[] = { "pin", "key", "pass", "psk", "secret", "token" };
    char key[64];
    size_t n = strcspn(line, "=#");
    if (line[n] != '=')
        return 0;
    snprintf(key, sizeof key, "%.*s", (int)n, line);
    for (size_t i = 0; i < sizeof words / sizeof *words; i++)
        if (strcasestr(key, words[i]))
            return 1;
    return 0;
}

static int by_name(const struct dirent **a, const struct dirent **b)
{
    return strcmp((*a)->d_name, (*b)->d_name);
}

static void put_info(FILE *out, const char *when)
{
    char path[640], line[512];
    struct utsname uts;
    struct timespec mono;
    struct dirent **names;

    fprintf(out, "NAC logs, %s\n\n", when);
    fprintf(out, "nac-appserver: %s\n", app_version);
    if (uname(&uts) == 0)
        fprintf(out, "kernel: %s %s\n", uts.release, uts.version);
    put_file_line(out, "uptime (s): ", "/proc/uptime");
    clock_gettime(CLOCK_MONOTONIC, &mono);
    fprintf(out, "\"t\" in the Android Auto logs is in milliseconds; it was %lld when this was written.\n",
            (long long)mono.tv_sec * 1000 + mono.tv_nsec / 1000000);

    fprintf(out, "The timestamps in syslog/ (DLT) and system/dmesg.txt are the same clock in seconds.\n");

    fprintf(out, "\nApps:\n");
    snprintf(path, sizeof path, "%s/apps", settings_dir());
    int n = scandir(path, &names, NULL, by_name);
    for (int i = 0; i < n; i++) {
        if (id_ok(names[i]->d_name)) {
            char label[300];
            snprintf(path, sizeof path, "%s/apps/%s/VERSION", settings_dir(), names[i]->d_name);
            snprintf(label, sizeof label, "  %s: ", names[i]->d_name);
            put_file_line(out, label, path);
        }
        free(names[i]);
    }
    if (n >= 0)
        free(names);

    fprintf(out, "\nSettings (PINs, keys and passwords left out):\n");
    snprintf(path, sizeof path, "%s/etc", settings_dir());
    n = scandir(path, &names, NULL, by_name);
    for (int i = 0; i < n; i++) {
        FILE *f = NULL;
        if (id_ok(names[i]->d_name) && ends_with(names[i]->d_name, ".conf")) {
            snprintf(path, sizeof path, "%s/etc/%s", settings_dir(), names[i]->d_name);
            f = fopen(path, "r");
        }
        if (f) {
            fprintf(out, "  [%s]\n", names[i]->d_name);
            while (fgets(line, sizeof line, f)) {
                char *p = line + strspn(line, " \t");
                p[strcspn(p, "\r\n")] = '\0';
                if (!*p || *p == '#')
                    continue;
                if (is_secret(p))
                    strcpy(p + strcspn(p, "="), "=");
                fprintf(out, "  %s%s\n", p, is_secret(p) ? "<left out>" : "");
            }
            fclose(f);
        }
        free(names[i]);
    }
    if (n >= 0)
        free(names);
}

static int write_info(const char *folder, const char *when)
{
    char path[640];
    char *text = NULL;
    size_t len = 0;
    FILE *mem = open_memstream(&text, &len);
    if (!mem)
        return fail("No memory");
    put_info(mem, when);
    if (fclose(mem) != 0 || !text) {
        free(text);
        return fail("No memory");
    }
    snprintf(path, sizeof path, "%s/info.txt", folder);
    int fd = open(path, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0644);
    int result = fd < 0 || write_all(fd, text, len) < 0 ? fail("Can't write info.txt: %s", strerror(errno)) : 0;
    if (fd >= 0 && close_written(fd, "info.txt") < 0)
        result = -1;
    free(text);
    if (result == 0)
        count_file(len);
    return result;
}

/* The NAC's state now: what its programs print, as system/<name>.txt. One that
 * is missing or fails is left out. */
static int write_system(const char *folder)
{
    static const struct { const char *program, *name; char *const argv[7]; } list[] = {
        { "/bin/dmesg", "dmesg", { "dmesg", NULL } },
        { "/usr/bin/journalctl", "journal", { "journalctl", "-b", "--no-pager", NULL } },
        { "/usr/bin/systemctl", "units", { "systemctl", "--no-pager", "--full", "--all", "list-units", NULL } },
        { "/bin/ps", "ps", { "ps", "w", NULL } },
        { "/usr/bin/top", "top", { "top", "-b", "-n", "1", NULL } },
        { "/usr/bin/lsusb", "lsusb", { "lsusb", NULL } },
        { "/bin/netstat", "netstat", { "netstat", "-tunp", NULL } },
        { "/bin/df", "df", { "df", NULL } },
    };
    for (size_t i = 0; i < sizeof list / sizeof *list; i++) {
        char program[320], name[64], path[640];
        struct stat st;
        snprintf(program, sizeof program, "%s%s", fs_root, list[i].program);
        if (access(program, X_OK) != 0)
            continue;
        snprintf(name, sizeof name, "system/%s.txt", list[i].name);
        snprintf(path, sizeof path, "%s/%s", folder, name);
        int fd = open(path, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0644);
        if (fd < 0)
            return fail("Can't write %s: %s", name, strerror(errno));
        child_run(program, list[i].argv, fd, 0, PROGRAM_S);
        unsigned long long size = fstat(fd, &st) == 0 ? (unsigned long long)st.st_size : 0;
        if (close_written(fd, name) < 0)
            return -1;
        if (size)
            count_file(size);
        else
            unlink(path);
    }
    return 0;
}

/* Makes nac-logs/<date>_<time> on the drive; its full path in folder */
static int make_folder(const struct drive *d, const char *stamp, char *folder, size_t size)
{
    char name[96];
    snprintf(folder, size, "%s/" FOLDER, d->mount);
    if (mkdir(folder, 0755) != 0 && errno != EEXIST)
        return fail("Can't write to the drive: %s", strerror(errno));
    for (int i = 1; i < 100; i++) {     /* the NAC's clock can be wrong: never into an older copy */
        snprintf(name, sizeof name, i > 1 ? FOLDER "/%s-%d" : FOLDER "/%s", stamp, i);
        snprintf(folder, size, "%s/%s", d->mount, name);
        if (mkdir(folder, 0755) == 0) {
            static const char *const subs[] = { "startup", "syslog", "system", "crash" };
            for (size_t k = 0; k < sizeof subs / sizeof *subs; k++) {
                char sub[640];
                snprintf(sub, sizeof sub, "%s/%s", folder, subs[k]);
                if (mkdir(sub, 0755) != 0)
                    return fail("Can't make a folder on the drive: %s", strerror(errno));
            }
            pthread_mutex_lock(&lock);
            strcpy(copy.folder, name);
            pthread_mutex_unlock(&lock);
            return 0;
        }
        if (errno != EEXIST)
            break;
    }
    return fail("Can't make a folder on the drive: %s", strerror(errno));
}

static int copy_to(const struct drive *d, const struct logfile *logs, int count)
{
    unsigned long long need = MARGIN;
    for (int i = 0; i < count; i++) {
        struct stat st;
        if (lstat(logs[i].from, &st) == 0 && S_ISREG(st.st_mode))
            need += (unsigned long long)st.st_size;
    }
    if (need > d->free)
        return fail("Not enough space: %llu MB needed, %llu MB free", need / 1000000 + 1, d->free / 1000000);

    char stamp[32], when[32], folder[512];
    time_t now = time(NULL);
    struct tm tm;
    localtime_r(&now, &tm);
    strftime(stamp, sizeof stamp, "%Y-%m-%d_%H-%M-%S", &tm);
    strftime(when, sizeof when, "%Y-%m-%d %H:%M:%S", &tm);
    if (make_folder(d, stamp, folder, sizeof folder) < 0 || write_info(folder, when) < 0 || write_system(folder) < 0)
        return -1;
    for (int i = 0; i < count; i++)
        if (copy_log(&logs[i], folder) < 0)
            return -1;
    return 0;
}

/* ---- the download: the same files as one ZIP archive ---------------------- */

/* Stored (not compressed): the NAC's CPU is slow, and the phone is close. Each entry's
 * CRC and size follow its data (flag bit 3), so nothing is read twice; readers take
 * them from the central directory at the end. Sizes stay far below 4 GB. */
struct zip_entry { char name[128]; uint32_t crc, size, offset; uint16_t time, date; };
struct zip {
    int fd, failed;
    uint32_t pos;
    int count;
    struct zip_entry entries[MAX_LOGS + 16];
};

static pthread_mutex_t zip_lock = PTHREAD_MUTEX_INITIALIZER;   /* one download at a time */

static uint32_t crc32_update(uint32_t crc, const unsigned char *p, size_t n)
{
    static uint32_t table[256];     /* filled at the first use; one download at a time (zip_lock) */
    if (!table[1]) {
        for (uint32_t i = 0; i < 256; i++) {
            uint32_t c = i;
            for (int k = 0; k < 8; k++)
                c = c & 1 ? 0xEDB88320u ^ (c >> 1) : c >> 1;
            table[i] = c;
        }
    }
    crc = ~crc;
    while (n--)
        crc = table[(crc ^ *p++) & 0xFF] ^ (crc >> 8);
    return ~crc;
}

static void zip_write(struct zip *z, const void *data, size_t len)
{
    if (z->failed)
        return;
    if (write_all(z->fd, data, len) < 0)
        z->failed = 1;
    else
        z->pos += (uint32_t)len;
}

static void le16(unsigned char *p, uint16_t v) { p[0] = (unsigned char)v; p[1] = (unsigned char)(v >> 8); }
static void le32(unsigned char *p, uint32_t v) { le16(p, (uint16_t)v); le16(p + 2, (uint16_t)(v >> 16)); }

static void dos_time(time_t t, uint16_t *time16, uint16_t *date16)
{
    struct tm tm;
    localtime_r(&t, &tm);
    if (tm.tm_year < 80) {          /* before 1980 (a NAC whose clock isn't set yet): 1980-01-01 */
        *time16 = 0;
        *date16 = (1 << 5) | 1;
        return;
    }
    *time16 = (uint16_t)(tm.tm_hour << 11 | tm.tm_min << 5 | tm.tm_sec / 2);
    *date16 = (uint16_t)((tm.tm_year - 80) << 9 | (tm.tm_mon + 1) << 5 | tm.tm_mday);
}

/* Starts an entry; NULL when the directory is full */
static struct zip_entry *zip_begin(struct zip *z, const char *name, time_t mtime)
{
    if (z->count == (int)(sizeof z->entries / sizeof *z->entries) || strlen(name) >= sizeof z->entries->name)
        return NULL;
    struct zip_entry *e = &z->entries[z->count++];
    memset(e, 0, sizeof *e);
    strcpy(e->name, name);
    e->offset = z->pos;
    dos_time(mtime, &e->time, &e->date);
    unsigned char h[30];
    memset(h, 0, sizeof h);
    le32(h, 0x04034b50);
    le16(h + 4, 20);                /* version needed: 2.0 */
    le16(h + 6, 1 << 3);            /* CRC and sizes after the data */
    le16(h + 10, e->time);
    le16(h + 12, e->date);
    le16(h + 26, (uint16_t)strlen(name));
    zip_write(z, h, sizeof h);
    zip_write(z, name, strlen(name));
    return e;
}

static void zip_data(struct zip *z, struct zip_entry *e, const void *data, size_t len)
{
    e->crc = crc32_update(e->crc, data, len);
    e->size += (uint32_t)len;
    zip_write(z, data, len);
}

static void zip_end(struct zip *z, const struct zip_entry *e)
{
    unsigned char d[16];
    le32(d, 0x08074b50);
    le32(d + 4, e->crc);
    le32(d + 8, e->size);
    le32(d + 12, e->size);
    zip_write(z, d, sizeof d);
}

static void zip_finish(struct zip *z)
{
    uint32_t start = z->pos;
    for (int i = 0; i < z->count; i++) {
        const struct zip_entry *e = &z->entries[i];
        unsigned char h[46];
        memset(h, 0, sizeof h);
        le32(h, 0x02014b50);
        le16(h + 4, 3 << 8 | 20);   /* made by: Unix, 2.0 */
        le16(h + 6, 20);
        le16(h + 8, 1 << 3);
        le16(h + 12, e->time);
        le16(h + 14, e->date);
        le32(h + 16, e->crc);
        le32(h + 20, e->size);
        le32(h + 24, e->size);
        le16(h + 28, (uint16_t)strlen(e->name));
        le32(h + 38, (uint32_t)0100644 << 16);
        le32(h + 42, e->offset);
        zip_write(z, h, sizeof h);
        zip_write(z, e->name, strlen(e->name));
    }
    unsigned char end[22];
    memset(end, 0, sizeof end);
    le32(end, 0x06054b50);
    le16(end + 8, (uint16_t)z->count);
    le16(end + 10, (uint16_t)z->count);
    le32(end + 12, z->pos - start);
    le32(end + 16, start);
    zip_write(z, end, sizeof end);
}

/* A file as an entry, as long as it was when opened (as copy_log does); left out when
 * it is gone or no plain file */
static void zip_file(struct zip *z, const char *from, const char *name)
{
    char buf[16384];
    struct stat st;
    int in = open_log(from, &st);
    if (in < 0)
        return;
    struct zip_entry *e = zip_begin(z, name, st.st_mtime);
    unsigned long long left = e ? (unsigned long long)st.st_size : 0;
    while (left && !z->failed) {
        ssize_t n = read(in, buf, left < sizeof buf ? (size_t)left : sizeof buf);
        if (n < 0 && errno == EINTR)
            continue;
        if (n <= 0)
            break;
        zip_data(z, e, buf, (size_t)n);
        left -= (unsigned long long)n;
    }
    close(in);
    if (e)
        zip_end(z, e);
}

/* info.txt and system/ go into a folder in /tmp first (small), then into the archive */
static void zip_folder(struct zip *z, const char *dir, const char *prefix)
{
    struct dirent **names;
    int n = scandir(dir, &names, NULL, by_name);
    for (int i = 0; i < n; i++) {
        char from[640], name[256];
        struct stat st;
        snprintf(from, sizeof from, "%s/%s", dir, names[i]->d_name);
        snprintf(name, sizeof name, "%s%s", prefix, names[i]->d_name);
        if (names[i]->d_name[0] != '.' && lstat(from, &st) == 0) {
            if (S_ISDIR(st.st_mode)) {
                strcat(name, "/");
                zip_folder(z, from, name);
            } else {
                zip_file(z, from, name);
            }
            unlink(from);
        }
        free(names[i]);
    }
    if (n >= 0)
        free(names);
    rmdir(dir);
}

int logcopy_zip(int fd, const char *version, const char *head)
{
    if (pthread_mutex_trylock(&zip_lock) != 0)
        return -2;
    struct zip *z = calloc(1, sizeof *z);
    struct logfile *logs = malloc(MAX_LOGS * sizeof *logs);
    char dir[320] = "", when[32], prefix[48];
    time_t now = time(NULL);
    struct tm tm;
    localtime_r(&now, &tm);
    strftime(when, sizeof when, "%Y-%m-%d %H:%M:%S", &tm);
    strftime(prefix, sizeof prefix, "nac-logs_%Y-%m-%d_%H-%M-%S/", &tm);
    snprintf(dir, sizeof dir, "%s/tmp/nac-logzip.%d.%lld", fs_root, (int)getpid(), (long long)now);
    if (!z || !logs || mkdir(dir, 0700) != 0) {
        free(z);
        free(logs);
        pthread_mutex_unlock(&zip_lock);
        return -1;
    }
    for_zip = 1;
    snprintf(app_version, sizeof app_version, "%s", version);
    char sub[400];
    snprintf(sub, sizeof sub, "%s/system", dir);
    mkdir(sub, 0700);
    write_info(dir, when);
    write_system(dir);

    z->fd = fd;
    zip_write(z, head, strlen(head));
    z->pos = 0;                     /* offsets count from the archive's start, after the HTTP head */
    zip_folder(z, dir, prefix);
    dltlog_hold();
    int count = find_logs(logs);
    for (int i = 0; i < count && !z->failed; i++) {
        char name[256];
        snprintf(name, sizeof name, "%s%s", prefix, logs[i].to);
        zip_file(z, logs[i].from, name);
    }
    dltlog_release();
    zip_finish(z);
    int result = z->failed ? -1 : 0;
    fprintf(stderr, "logs: download %s (%d files, %u bytes)\n", result ? "cut off" : "sent", z->count, z->pos);
    for_zip = 0;
    free(logs);
    free(z);
    pthread_mutex_unlock(&zip_lock);
    return result;
}

static int find_drive(const char *id, struct drive *out)
{
    struct drive drives[MAX_DRIVES];
    int n = find_drives(drives);
    for (int i = 0; i < n; i++)
        if (!strcmp(drives[i].id, id)) {
            *out = drives[i];
            return 0;
        }
    return -1;
}

static void run_copy(const char *id)
{
    struct drive d;
    struct logfile *logs = malloc(MAX_LOGS * sizeof *logs);
    if (!logs) {
        fail("No memory");
        return;
    }
    if (take_lock() < 0) {
        if (errno == EBUSY)
            fail("The USB updater is using the drive. Try again in a minute.");
        else
            fail("Can't lock the drive: %s", strerror(errno));
        free(logs);
        return;
    }
    if (find_drive(id, &d) < 0) {   /* as it is now: the wait may have been long */
        fail("The drive was removed");
    } else if (d.read_only && remount(d.mount, "rw") < 0) {
        fail("The drive can't be written to");
    } else {
        dltlog_hold();
        copy_to(&d, logs, find_logs(logs));
        dltlog_release();
        sync();
        /* read-only again: only then is it safe to pull it out */
        if (d.read_only && remount(d.mount, "ro") < 0)
            fail("The drive was removed too early, or is still in use");
    }
    drop_lock();
    free(logs);
}

static void *copy_thread(void *arg)
{
    char *id = arg;
    run_copy(id);
    free(id);
    pthread_mutex_lock(&lock);
    copy.state = copy.error[0] ? FAILED : DONE;
    fprintf(stderr, "logs: %s %s (%d files, %llu bytes)%s%s\n", copy.state == DONE ? "copied to" : "not copied to",
            copy.drive, copy.files, copy.bytes, copy.error[0] ? ": " : "", copy.error);
    pthread_mutex_unlock(&lock);
    return NULL;
}

/* ---- the requests -------------------------------------------------------- */

static char *error_text(const char *text)
{
    char *out = NULL;
    return asprintf(&out, "{\"ok\":false,\"error\":\"%s\"}", text) < 0 ? NULL : out;
}

static char *status_reply(void)
{
    struct drive drives[MAX_DRIVES];
    int n = find_drives(drives);
    char *text = NULL;
    size_t len = 0;
    FILE *out = open_memstream(&text, &len);
    if (!out)
        return NULL;
    fprintf(out, "{\"ok\":true,\"data\":{\"api\":%d,\"drives\":[", LOGS_API);
    for (int i = 0; i < n; i++)
        fprintf(out, "%s{\"id\":\"%s\",\"name\":\"%s\",\"size\":%llu,\"free\":%llu}", i ? "," : "", drives[i].id,
                drives[i].name, drives[i].size, drives[i].free);
    pthread_mutex_lock(&lock);
    fprintf(out, "],\"copy\":{\"state\":\"%s\",\"drive\":\"%s\",\"files\":%d,\"bytes\":%llu,\"folder\":\"%s\","
            "\"error\":\"%s\"}}}", state_names[copy.state], copy.drive, copy.files, copy.bytes, copy.folder, copy.error);
    pthread_mutex_unlock(&lock);
    if (fclose(out) != 0) {
        free(text);
        return NULL;
    }
    return text;
}

static char *start_copy(const char *id)
{
    struct drive d;
    if (!id_ok(id) || find_drive(id, &d) < 0)
        return error_text("That drive isn't plugged in any more");
    char *arg = strdup(id);
    if (!arg)
        return NULL;
    pthread_mutex_lock(&lock);
    if (copy.state == COPYING) {
        pthread_mutex_unlock(&lock);
        free(arg);
        return error_text("A copy is already running");
    }
    memset(&copy, 0, sizeof copy);
    strcpy(copy.drive, id);
    copy.state = COPYING;
    pthread_t t;
    pthread_attr_t attr;
    pthread_attr_init(&attr);
    pthread_attr_setdetachstate(&attr, PTHREAD_CREATE_DETACHED);
    int bad = pthread_create(&t, &attr, copy_thread, arg) != 0;
    pthread_attr_destroy(&attr);
    if (bad)
        copy.state = IDLE;
    pthread_mutex_unlock(&lock);
    if (bad) {
        free(arg);
        return error_text("Can't start the copy");
    }
    return status_reply();
}

int logcopy_api(const char *request, const char *version, char **reply)
{
    char method[16], drive[128];
    int known = settings_request(request, "logs.json", "drive", method, sizeof method, drive, sizeof drive);
    if (!known)
        return 0;
    snprintf(app_version, sizeof app_version, "%s", version);
    if (known < 0)
        *reply = error_text("bad request");
    else if (!strcmp(method, "GET"))
        *reply = status_reply();
    else if (!strcmp(method, "POST"))
        *reply = start_copy(drive);
    else
        *reply = error_text("logs.json: GET or POST");
    return 1;
}
