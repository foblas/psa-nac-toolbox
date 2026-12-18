/* Update files from the NAC page on a phone, into the USB updater's inbox (upload.h). */
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <time.h>
#include <unistd.h>

#include "settings.h"
#include "upload.h"

#define INBOX ".update-inbox"
#define PREFIX "job-phone-"
#define RESULT "nac-update-result.txt"
#define RESERVE (10ULL * 1024 * 1024)   /* left free on the flash: the NAC writes there too */

static pthread_mutex_t busy = PTHREAD_MUTEX_INITIALIZER;

static int digits(const char *s, size_t n)
{
    if (!n)
        return 0;
    for (size_t i = 0; i < n; i++)
        if (s[i] < '0' || s[i] > '9')
            return 0;
    return 1;
}

/* An app's or region's name, as the updater's valid_name */
static int app_name(const char *s, size_t n)
{
    if (!n || s[0] == '-' || (n == 3 && !strncmp(s, "all", 3)))
        return 0;
    for (size_t i = 0; i < n; i++)
        if (!((s[i] >= 'a' && s[i] <= 'z') || (s[i] >= '0' && s[i] <= '9') || s[i] == '-'))
            return 0;
    return 1;
}

static int ends(const char *s, const char *end, size_t *rest)
{
    size_t n = strlen(s), k = strlen(end);
    if (n < k || strcmp(s + n - k, end))
        return 0;
    *rest = n - k;
    return 1;
}

int upload_name_ok(const char *name)
{
    size_t n;
    if (strlen(name) > 100)
        return 0;
    if (!strncmp(name, "nac-release-", 12) && ends(name, ".tar.gz", &n))
        return n > 12 && digits(name + 12, n - 12);
    if (!strncmp(name, "nac-update-", 11) && ends(name, ".tar.gz", &n) && n > 11) {
        const char *s = name + 11, *dash = memrchr(s, '-', n - 11);
        return dash && app_name(s, (size_t)(dash - s)) && digits(dash + 1, (size_t)(name + n - dash - 1));
    }
    if (!strncmp(name, "nac-speedmap-", 13) && ends(name, ".dat", &n) && n > 13) {
        const char *s = name + 13, *dash = memrchr(s, '-', n - 13);
        return dash && app_name(s, (size_t)(dash - s)) && name + n - dash - 1 == 8 && digits(dash + 1, 8);
    }
    return 0;
}

static int job_name_ok(const char *job)
{
    return !strncmp(job, PREFIX, strlen(PREFIX)) && strlen(job) < 64 &&
           strspn(job + strlen(PREFIX), "0123456789-") == strlen(job + strlen(PREFIX)) && job[strlen(PREFIX)];
}

static char *reply(const char **status, const char *code, const char *fmt, const char *text)
{
    char *out = NULL;
    *status = code;
    return asprintf(&out, fmt, text) < 0 ? NULL : out;
}

static char *error(const char **status, const char *code, const char *text)
{
    return reply(status, code, "{\"ok\":false,\"error\":\"%s\"}", text);
}

/* A job folder with the files in it (no folders: the updater unpacks elsewhere) */
static void remove_job(const char *dir)
{
    DIR *d = opendir(dir);
    if (d) {
        for (struct dirent *e; (e = readdir(d));) {
            char path[1000];
            if (!strcmp(e->d_name, ".") || !strcmp(e->d_name, ".."))
                continue;
            snprintf(path, sizeof path, "%s/%s", dir, e->d_name);
            unlink(path);
        }
        closedir(d);
    }
    rmdir(dir);
}

/* The jobs of earlier uploads the updater has finished, and parts of uploads that
 * broke off (a restart while receiving) */
static void clean_inbox(const char *inbox)
{
    DIR *d = opendir(inbox);
    if (!d)
        return;
    for (struct dirent *e; (e = readdir(d));) {
        char dir[640], result[700];
        snprintf(dir, sizeof dir, "%s/%s", inbox, e->d_name);
        snprintf(result, sizeof result, "%s/" RESULT, dir);
        if (!strncmp(e->d_name, "." PREFIX, strlen(PREFIX) + 1) ||
            (job_name_ok(e->d_name) && access(result, F_OK) == 0))
            remove_job(dir);
    }
    closedir(d);
}

static int write_all(int fd, const char *p, size_t n)
{
    while (n) {
        ssize_t w = write(fd, p, n);
        if (w < 0 && errno == EINTR)
            continue;
        if (w <= 0)
            return -1;
        p += w;
        n -= (size_t)w;
    }
    return 0;
}

/* Reads and stores the body; 0, or -1 with the reason in *why */
static int receive(int fd, int out, unsigned long long len, const char *start, size_t have, const char **why)
{
    char buf[16384];
    if (have > len)
        have = (size_t)len;
    if (write_all(out, start, have) < 0) {
        *why = "Can't write the file on the NAC";
        return -1;
    }
    len -= have;
    while (len) {
        ssize_t n = recv(fd, buf, len < sizeof buf ? (size_t)len : sizeof buf, 0);
        if (n < 0 && errno == EINTR)
            continue;
        if (n <= 0) {
            *why = "The file didn't arrive in full";
            return -1;
        }
        if (write_all(out, buf, (size_t)n) < 0) {
            *why = "Can't write the file on the NAC";
            return -1;
        }
        len -= (unsigned long long)n;
    }
    if (fsync(out) != 0) {
        *why = "Can't write the file on the NAC";
        return -1;
    }
    return 0;
}

char *upload_receive(int fd, const char *name, unsigned long long len, const char *start, size_t have,
                     const char **status)
{
    if (!upload_name_ok(name))
        return error(status, "400 Bad Request", "Not a NAC update file name");
    if (!len || len > UPLOAD_MAX)
        return error(status, "413 Payload Too Large", "The file is empty or too large");
    if (pthread_mutex_trylock(&busy) != 0)
        return error(status, "409 Conflict", "Another file is being sent");

    char inbox[320], part[400], job[400], path[512], id[48];
    static unsigned counter;
    snprintf(inbox, sizeof inbox, "%s/" INBOX, settings_dir());
    if (mkdir(inbox, 0700) != 0 && errno != EEXIST) {
        pthread_mutex_unlock(&busy);
        return error(status, "500 Internal Server Error", "Can't make the updater's inbox");
    }
    clean_inbox(inbox);
    struct statvfs fs;
    /* the package, the updater's unpacked copy, and the installed files */
    if (statvfs(inbox, &fs) != 0 ||
        (unsigned long long)fs.f_bavail * fs.f_frsize < 3 * len + RESERVE) {
        pthread_mutex_unlock(&busy);
        return error(status, "507 Insufficient Storage", "Not enough free space on the NAC");
    }
    snprintf(id, sizeof id, "%lld-%u", (long long)time(NULL), ++counter);
    snprintf(part, sizeof part, "%s/." PREFIX "%s", inbox, id);
    snprintf(job, sizeof job, "%s/" PREFIX "%s", inbox, id);
    snprintf(path, sizeof path, "%s/%s", part, name);
    const char *why = "Can't write the file on the NAC";
    int out = -1, ok = mkdir(part, 0700) == 0 &&
                       (out = open(path, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0600)) >= 0 &&
                       receive(fd, out, len, start, have, &why) == 0;
    if (out >= 0 && close(out) != 0)
        ok = 0;
    if (ok && rename(part, job) != 0)   /* the updater takes only complete jobs */
        ok = 0;
    if (!ok)
        remove_job(part);
    pthread_mutex_unlock(&busy);
    fprintf(stderr, "update: %s %s (%llu bytes)%s%s\n", ok ? "received" : "not received", name, len,
            ok ? "" : ": ", ok ? "" : why);
    if (!ok)
        return error(status, "500 Internal Server Error", why);
    return reply(status, "200 OK", "{\"ok\":true,\"job\":\"" PREFIX "%s\"}", id);
}

/* text as a JSON string's contents; NULL: no memory */
static char *json_text(const char *text)
{
    char *out = NULL;
    size_t len = 0;
    FILE *f = open_memstream(&out, &len);
    if (!f)
        return NULL;
    for (const unsigned char *p = (const unsigned char *)text; *p; p++) {
        if (*p == '"' || *p == '\\')
            fprintf(f, "\\%c", *p);
        else if (*p == '\n')
            fputs("\\n", f);
        else if (*p < ' ' || *p == 127)
            continue;
        else
            fputc(*p, f);
    }
    if (fclose(f) != 0) {
        free(out);
        return NULL;
    }
    return out;
}

char *upload_status(const char *job, const char **status)
{
    if (!job_name_ok(job))
        return error(status, "400 Bad Request", "No such job");
    char dir[400], path[512], text[8192] = "";
    const char *state = "done";
    snprintf(dir, sizeof dir, "%s/" INBOX "/%s", settings_dir(), job);
    snprintf(path, sizeof path, "%s/" RESULT, dir);
    FILE *f = fopen(path, "r");
    if (f) {
        size_t n = fread(text, 1, sizeof text - 1, f);
        text[n] = '\0';
        fclose(f);
    } else {
        struct stat st;
        snprintf(path, sizeof path, "%s/.started", dir);
        state = stat(dir, &st) != 0 ? "gone" : access(path, F_OK) == 0 ? "installing" : "waiting";
    }
    char *escaped = json_text(text), *out = NULL;
    if (!escaped)
        return NULL;
    *status = "200 OK";
    if (asprintf(&out, "{\"ok\":true,\"state\":\"%s\",\"result\":\"%s\"}", state, escaped) < 0)
        out = NULL;
    free(escaped);
    return out;
}
