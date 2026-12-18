/* GET and POST settings.json: the custom apps' settings for the NAC settings
 * page (settings.h; docs/development/NAC_SETTINGS_PLAN.md). */
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <signal.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

#include "elm327_link.h"
#include "speedlimit.h"
#include "settings.h"

#define MAX_SETTINGS 48
#define MAX_CHOICES 16
#define MAX_DESC 16384      /* bytes of a description */
#define MAX_CONF 65536      /* bytes of a settings file */
#define MAX_FILES 8192      /* bytes of an app's FILES */
#define LOG_BYTES 4096      /* the end of update.log read */
#define LOG_LINES 20
#define MAX_PROCS 1024
#define MAX_SCRIPTS 4       /* start.d scripts of apply=restart */
#define RESTART_LOGS "/tmp/nac-custom"   /* where the boot writes the start.d logs */

static char root[256] = SETTINGS_CUSTOM;
static pthread_mutex_t write_lock = PTHREAD_MUTEX_INITIALIZER;

void settings_root(const char *custom)
{
    if (custom && *custom && strlen(custom) < sizeof root)
        strcpy(root, custom);
}

const char *settings_dir(void) { return root; }

/* ---- the reply, growing as needed --------------------------------------- */

struct out { char *p; size_t n, size; };

static void put(struct out *o, const char *fmt, ...) __attribute__((format(printf, 2, 3)));
static void put(struct out *o, const char *fmt, ...)
{
    if (!o->p)
        return;
    for (;;) {
        va_list ap;
        va_start(ap, fmt);
        int k = vsnprintf(o->p + o->n, o->size - o->n, fmt, ap);
        va_end(ap);
        if (k < 0) {
            free(o->p);
            o->p = NULL;
            return;
        }
        if ((size_t)k < o->size - o->n) {
            o->n += (size_t)k;
            return;
        }
        size_t size = o->size * 2 + (size_t)k;
        char *p = realloc(o->p, size);
        if (!p) {
            free(o->p);
            o->p = NULL;
            return;
        }
        o->p = p;
        o->size = size;
    }
}

/* The length of the UTF-8 sequence at s, 0 when it isn't valid */
static int utf8_len(const unsigned char *s)
{
    int n = *s >= 0xf0 && *s < 0xf5 ? 4 : *s >= 0xe0 ? 3 : *s >= 0xc2 ? 2 : 0;
    for (int i = 1; i < n; i++)
        if ((s[i] & 0xc0) != 0x80)
            return 0;
    return n;
}

/* A JSON string of the n bytes at s; a byte that isn't valid UTF-8 becomes '?' */
static void put_strn(struct out *o, const char *s, size_t n)
{
    const unsigned char *c = (const unsigned char *)s, *end = c + n;
    put(o, "\"");
    while (c < end && o->p) {
        if (*c == '"' || *c == '\\') {
            put(o, "\\%c", *c);
            c++;
        } else if (*c < 0x20) {
            put(o, "\\u%04x", *c);
            c++;
        } else if (*c < 0x80) {
            put(o, "%c", *c);
            c++;
        } else {
            int k = utf8_len(c);
            if (k && c + k <= end) {
                put(o, "%.*s", k, (const char *)c);
                c += k;
            } else {
                put(o, "?");
                c++;
            }
        }
    }
    put(o, "\"");
}

static void put_str(struct out *o, const char *s) { put_strn(o, s, strlen(s)); }

static char *error_reply(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static char *error_reply(const char *fmt, ...)
{
    char text[256];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(text, sizeof text, fmt, ap);
    va_end(ap);
    struct out o = { malloc(512), 0, 512 };
    put(&o, "{\"ok\":false,\"error\":");
    put_str(&o, text);
    put(&o, "}");
    return o.p;
}

/* ---- a strict little JSON reader for the request ------------------------- */

enum { J_NONE, J_STR, J_INT, J_NUM, J_TRUE, J_FALSE, J_NULL, J_OBJ, J_ARR };
struct jv { int t; char s[128]; long long i; const char *at; };

static const char *skip_ws(const char *p)
{
    while (*p == ' ' || *p == '\t' || *p == '\n' || *p == '\r')
        p++;
    return p;
}

static int hex(int c)
{
    return c >= '0' && c <= '9' ? c - '0' : c >= 'a' && c <= 'f' ? c - 'a' + 10 : c >= 'A' && c <= 'F' ? c - 'A' + 10 : -1;
}

/* The string at p into out (too long: an error); after it, or NULL */
static const char *j_string(const char *p, char *out, size_t size)
{
    size_t n = 0;
    if (*p++ != '"')
        return NULL;
    while (*p != '"') {
        unsigned c = (unsigned char)*p;
        if (c < 0x20)
            return NULL;
        if (c == '\\') {
            p++;
            switch (*p) {
            case '"': case '\\': case '/': c = (unsigned char)*p; break;
            case 'b': c = '\b'; break;
            case 'f': c = '\f'; break;
            case 'n': c = '\n'; break;
            case 'r': c = '\r'; break;
            case 't': c = '\t'; break;
            case 'u': {
                int a = hex(p[1]), b = a < 0 ? -1 : hex(p[2]), d = b < 0 ? -1 : hex(p[3]), e = d < 0 ? -1 : hex(p[4]);
                if (e < 0)
                    return NULL;
                c = (unsigned)(a << 12 | b << 8 | d << 4 | e);
                if (!c || c >= 0x80)     /* only ASCII: no key or choice needs more */
                    return NULL;
                p += 4;
                break;
            }
            default:
                return NULL;
            }
        }
        if (n + 1 >= size)
            return NULL;
        out[n++] = (char)c;
        p++;
    }
    out[n] = '\0';
    return p + 1;
}

static const char *j_object(const char *p, int depth, struct jv **fields, const char *const *names, int count);

/* The value at p into v (an object or array is only checked and skipped) */
static const char *j_value(const char *p, struct jv *v, int depth)
{
    p = skip_ws(p);
    v->at = p;
    if (*p == '"') {
        v->t = J_STR;
        return j_string(p, v->s, sizeof v->s);
    }
    if (*p == '{') {
        v->t = J_OBJ;
        return j_object(p, depth + 1, NULL, NULL, 0);
    }
    if (*p == '[') {
        struct jv item;
        v->t = J_ARR;
        if (depth >= 8)
            return NULL;
        p = skip_ws(p + 1);
        if (*p == ']')
            return p + 1;
        for (;;) {
            p = j_value(p, &item, depth + 1);
            if (!p)
                return NULL;
            p = skip_ws(p);
            if (*p == ']')
                return p + 1;
            if (*p++ != ',')
                return NULL;
        }
    }
    if (*p == '-' || (*p >= '0' && *p <= '9')) {
        int neg = *p == '-', digits = 0;
        long long i = 0;
        if (neg)
            p++;
        if (*p < '0' || *p > '9')
            return NULL;
        while (*p >= '0' && *p <= '9') {
            if (++digits > 15)
                return NULL;
            i = i * 10 + (*p++ - '0');
        }
        v->t = J_INT;
        v->i = neg ? -i : i;
        if (*p == '.' || *p == 'e' || *p == 'E') {
            v->t = J_NUM;
            p++;
            while ((*p >= '0' && *p <= '9') || *p == '+' || *p == '-' || *p == 'e' || *p == 'E')
                p++;
        }
        return p;
    }
    if (!strncmp(p, "true", 4)) { v->t = J_TRUE; return p + 4; }
    if (!strncmp(p, "false", 5)) { v->t = J_FALSE; return p + 5; }
    if (!strncmp(p, "null", 4)) { v->t = J_NULL; return p + 4; }
    return NULL;
}

/* The object at p; the members named in names go into fields (once each) */
static const char *j_object(const char *p, int depth, struct jv **fields, const char *const *names, int count)
{
    char key[64];
    struct jv skip;
    if (depth >= 8)
        return NULL;
    p = skip_ws(p);
    if (*p++ != '{')
        return NULL;
    p = skip_ws(p);
    if (*p == '}')
        return p + 1;
    for (;;) {
        struct jv *v = &skip;
        p = j_string(skip_ws(p), key, sizeof key);
        if (!p)
            return NULL;
        p = skip_ws(p);
        if (*p++ != ':')
            return NULL;
        for (int i = 0; i < count; i++)
            if (!strcmp(key, names[i])) {
                if (fields[i]->t != J_NONE)
                    return NULL;     /* twice */
                v = fields[i];
            }
        p = j_value(p, v, depth);
        if (!p)
            return NULL;
        p = skip_ws(p);
        if (*p == '}')
            return p + 1;
        if (*p++ != ',')
            return NULL;
    }
}

struct request { struct jv method, path, data, app, key, value; };

static int read_request(const char *text, struct request *r)
{
    memset(r, 0, sizeof *r);
    struct jv *top[] = { &r->method, &r->path, &r->data };
    static const char *const top_names[] = { "method", "path", "data" };
    const char *p = j_object(text, 0, top, top_names, 3);
    if (!p || *skip_ws(p))
        return -1;
    if (r->data.t == J_OBJ) {
        struct jv *data[] = { &r->app, &r->key, &r->value };
        static const char *const data_names[] = { "app", "key", "value" };
        if (!j_object(r->data.at, 0, data, data_names, 3))
            return -1;
    }
    return 0;
}

/* ---- files -------------------------------------------------------------- */

/* The file (at most max bytes; a longer one: NULL, errno EFBIG), NUL-terminated */
static char *read_file(const char *path, size_t max, size_t *len)
{
    FILE *f = fopen(path, "rb");
    if (!f)
        return NULL;
    char *buf = malloc(max + 1);
    size_t n = buf ? fread(buf, 1, max + 1, f) : 0;
    fclose(f);
    if (!buf)
        return NULL;
    if (n > max) {
        free(buf);
        errno = EFBIG;
        return NULL;
    }
    buf[n] = '\0';
    if (len)
        *len = n;
    return buf;
}

static void first_line(const char *path, char *out, size_t size)
{
    out[0] = '\0';
    FILE *f = fopen(path, "r");
    if (!f)
        return;
    if (fgets(out, (int)size, f))
        out[strcspn(out, "\r\n")] = '\0';
    fclose(f);
}

static int name_ok(const char *s, size_t max, const char *more)
{
    size_t n = strlen(s);
    if (!n || n > max)
        return 0;
    for (; *s; s++)
        if (!((*s >= 'a' && *s <= 'z') || (*s >= 'A' && *s <= 'Z') || (*s >= '0' && *s <= '9') || strchr(more, *s)))
            return 0;
    return 1;
}

static int app_ok(const char *s) { return name_ok(s, 31, "_-") && s[0] != '-'; }

/* ---- descriptions ------------------------------------------------------- */

enum { T_BOOL, T_INT, T_ENUM };
enum { A_NONE, A_HUP, A_RESTART, A_LIVE };

struct setting {
    char key[32], def[24], label[128];
    int type, nchoices;
    long lo, hi;
    char choices[MAX_CHOICES][24];
};

struct desc {
    char title[64], file[64], pidfile[128], problem[160];
    char scripts[MAX_SCRIPTS][64];   /* apply=restart: start.d/<name>.sh, run in this order */
    int apply, count, nscripts;
    struct setting s[MAX_SETTINGS];
};

static char *trim(char *s)
{
    while (*s == ' ' || *s == '\t')
        s++;
    char *e = s + strlen(s);
    while (e > s && (e[-1] == ' ' || e[-1] == '\t' || e[-1] == '\r'))
        *--e = '\0';
    return s;
}

static int parse_long(const char *s, long *v)
{
    char *end;
    if (!*s || strlen(s) > 10)
        return 0;
    errno = 0;
    *v = strtol(s, &end, 10);
    return !errno && !*end && (s[0] == '-' || (s[0] >= '0' && s[0] <= '9'));
}

/* Whether text is a valid value of the setting */
static int value_ok(const struct setting *s, const char *text)
{
    long v;
    switch (s->type) {
    case T_BOOL:
        return !strcmp(text, "0") || !strcmp(text, "1");
    case T_INT:
        return parse_long(text, &v) && v >= s->lo && v <= s->hi;
    default:
        for (int i = 0; i < s->nchoices; i++)
            if (!strcmp(text, s->choices[i]))
                return 1;
        return 0;
    }
}

/* One setting line ("KEY TYPE RANGE DEFAULT "Label""); 0, or why not */
static const char *parse_setting(char *line, struct setting *s)
{
    char *tok[4];
    char *p = line;
    memset(s, 0, sizeof *s);
    for (int i = 0; i < 4; i++) {
        while (*p == ' ' || *p == '\t')
            p++;
        if (!*p)
            return "not KEY TYPE RANGE DEFAULT \"Label\"";
        tok[i] = p;
        while (*p && *p != ' ' && *p != '\t')
            p++;
        if (*p)
            *p++ = '\0';
    }
    char *label = trim(p);
    size_t n = strlen(label);
    if (n < 2 || label[0] != '"' || label[n - 1] != '"' || memchr(label + 1, '"', n - 2))
        return "the label must be in double quotes";
    if (n - 2 >= sizeof s->label)
        return "label too long";
    memcpy(s->label, label + 1, n - 2);
    if (!name_ok(tok[0], sizeof s->key - 1, "_") || tok[0][0] < 'A' || tok[0][0] > 'Z')
        return "bad key";
    strcpy(s->key, tok[0]);
    if (!strcmp(tok[1], "bool")) {
        s->type = T_BOOL;
        if (strcmp(tok[2], "-"))
            return "a bool's range must be -";
    } else if (!strcmp(tok[1], "int")) {
        char *dots = strstr(tok[2], "..");
        s->type = T_INT;
        if (!dots)
            return "an int's range must be LO..HI";
        *dots = '\0';
        if (!parse_long(tok[2], &s->lo) || !parse_long(dots + 2, &s->hi) || s->lo > s->hi)
            return "an int's range must be LO..HI";
    } else if (!strcmp(tok[1], "enum")) {
        s->type = T_ENUM;
        for (char *c = strtok(tok[2], "|"); c; c = strtok(NULL, "|")) {
            if (s->nchoices == MAX_CHOICES || !name_ok(c, sizeof s->choices[0] - 1, "_.-"))
                return "bad choices";
            strcpy(s->choices[s->nchoices++], c);
        }
        if (!s->nchoices)
            return "bad choices";
    } else {
        return "type must be bool, int or enum";
    }
    if (strlen(tok[3]) >= sizeof s->def || !value_ok(s, tok[3]))
        return "the default is not a valid value";
    strcpy(s->def, tok[3]);
    return NULL;
}

static int path_ok(const char *s)
{
    return name_ok(s, 127, "/._-") && !strstr(s, "..") && !strstr(s, "//");
}

/* "start.d/65-a.sh start.d/66-b.sh": the scripts of apply=restart into d;
 * NULL, or why they aren't valid */
static const char *parse_scripts(char *v, struct desc *d)
{
    char *at = NULL;
    for (char *s = strtok_r(v, " \t", &at); s; s = strtok_r(NULL, " \t", &at)) {
        size_t n = strlen(s);
        if (strncmp(s, "start.d/", 8) || n < 12 || strcmp(s + n - 3, ".sh") || s[8] == '.' ||
            !name_ok(s + 8, sizeof d->scripts[0] - 9, "._-"))
            return "restart takes start.d/<name>.sh scripts";
        if (d->nscripts == MAX_SCRIPTS)
            return "too many restart scripts";
        strcpy(d->scripts[d->nscripts++], s);
    }
    return d->nscripts ? NULL : "restart takes start.d/<name>.sh scripts";
}

/* CUSTOM/share/<app>/settings into d: 1 read, 0 there is none, -1 not
 * valid (d->problem says why) */
static int read_desc(const char *app, struct desc *d)
{
    char path[512];
    memset(d, 0, sizeof *d);
    snprintf(path, sizeof path, "%s/share/%s/settings", root, app);
    char *text = read_file(path, MAX_DESC, NULL);
    if (!text) {
        if (errno == ENOENT)
            return 0;
        snprintf(d->problem, sizeof d->problem, "can't read the description: %s", strerror(errno));
        return -1;
    }
    int lineno = 0;
    char *save = NULL;
    for (char *line = strtok_r(text, "\n", &save); line; line = strtok_r(NULL, "\n", &save)) {
        lineno++;      /* (strtok_r skips empty lines; only the problem's number is off) */
        char *l = trim(line);
        if (!*l || *l == '#')
            continue;
        char *eq = strchr(l, '=');
        const char *why = NULL;
        if (eq && name_ok((*eq = '\0', l), 8, "") && l[0] >= 'a' && l[0] <= 'z') {
            char *v = trim(eq + 1);
            if (!strcmp(l, "title")) {
                if (strlen(v) >= sizeof d->title)
                    why = "title too long";
                else
                    strcpy(d->title, v);
            } else if (!strcmp(l, "file")) {
                if (strncmp(v, "etc/", 4) || !name_ok(v + 4, sizeof d->file - 5, "._-") || v[4] == '.')
                    why = "file must be etc/<name>";
                else
                    strcpy(d->file, v);
            } else if (!strcmp(l, "apply")) {
                if (!strcmp(v, "none")) {
                    d->apply = A_NONE;
                } else if (!strcmp(v, "live")) {
                    d->apply = A_LIVE;
                } else if (!strncmp(v, "hup ", 4) && trim(v + 4)[0] == '/' && path_ok(trim(v + 4))) {
                    d->apply = A_HUP;
                    strcpy(d->pidfile, trim(v + 4));
                } else if (!strncmp(v, "restart ", 8)) {
                    d->apply = A_RESTART;
                    why = parse_scripts(v + 8, d);
                } else {
                    why = "apply must be hup <pidfile>, restart <script>, live or none";
                }
            } else {
                why = "unknown header";
            }
        } else {
            if (eq)
                *eq = '=';
            if (d->count == MAX_SETTINGS) {
                why = "too many settings";
            } else {
                why = parse_setting(l, &d->s[d->count]);
                for (int i = 0; !why && i < d->count; i++)
                    if (!strcmp(d->s[i].key, d->s[d->count].key))
                        why = "the key is there twice";
                if (!why)
                    d->count++;
            }
        }
        if (why) {
            snprintf(d->problem, sizeof d->problem, "description line %d: %s", lineno, why);
            free(text);
            return -1;
        }
    }
    free(text);
    if (!d->file[0]) {
        snprintf(d->problem, sizeof d->problem, "the description names no file=");
        return -1;
    }
    return 1;
}

/* ---- settings files ----------------------------------------------------- */

/* The KEY=value line of len bytes at line, as the apps read it: '#' starts a
 * comment, spaces around key and value don't count. 0 when it isn't one. */
static int conf_line(const char *line, size_t len, size_t *ks, size_t *ke, size_t *vs, size_t *ve)
{
    const char *hash = memchr(line, '#', len);
    size_t end = hash ? (size_t)(hash - line) : len;
    const char *eq = memchr(line, '=', end);
    if (!eq)
        return 0;
    size_t e = (size_t)(eq - line);
    *ks = 0;
    while (*ks < e && (line[*ks] == ' ' || line[*ks] == '\t'))
        (*ks)++;
    *ke = e;
    while (*ke > *ks && (line[*ke - 1] == ' ' || line[*ke - 1] == '\t'))
        (*ke)--;
    *vs = e + 1;
    while (*vs < end && (line[*vs] == ' ' || line[*vs] == '\t'))
        (*vs)++;
    *ve = end;
    while (*ve > *vs && (line[*ve - 1] == ' ' || line[*ve - 1] == '\t' || line[*ve - 1] == '\r'))
        (*ve)--;
    return 1;
}

/* The value of key in text (the last line counts) into out; 0 if none */
static int conf_value(const char *text, const char *key, char *out, size_t size)
{
    int found = 0;
    size_t klen = strlen(key);
    for (const char *line = text; *line;) {
        const char *nl = strchr(line, '\n');
        size_t len = nl ? (size_t)(nl - line) : strlen(line), ks, ke, vs, ve;
        if (conf_line(line, len, &ks, &ke, &vs, &ve) && ke - ks == klen && !memcmp(line + ks, key, klen)) {
            size_t n = ve - vs < size - 1 ? ve - vs : size - 1;
            memcpy(out, line + vs, n);
            out[n] = '\0';
            found = 1;
        }
        line += len + (nl ? 1 : 0);
    }
    return found;
}

static void put_value(struct out *o, const struct setting *s, const char *text)
{
    if (s->type == T_BOOL)
        put(o, "%s", strcmp(text, "1") ? "false" : "true");
    else if (s->type == T_INT)
        put(o, "%ld", strtol(text, NULL, 10));
    else
        put_str(o, text);
}

static void put_status(struct out *o, const char *key, const char *label, const char *value)
{
    put(o, "{\"key\":");
    put_str(o, key);
    put(o, ",\"type\":\"status\",\"label\":");
    put_str(o, label);
    put(o, ",\"value\":");
    put_str(o, value);
    put(o, "}");
}

/* The settings of d with their values from the settings file (conf may be NULL);
 * the speed limits also with the maps and what they do now */
static const char *elm327_problem(void);
static void put_elm327_rows(struct out *o);

static void put_settings(struct out *o, const char *app, const struct desc *d, const char *conf)
{
    put(o, "[");
    for (int i = 0; i < d->count; i++) {
        const struct setting *s = &d->s[i];
        char value[64];
        int have = conf && conf_value(conf, s->key, value, sizeof value);
        put(o, "%s{\"key\":", i ? "," : "");
        put_str(o, s->key);
        put(o, ",\"type\":\"%s\",\"label\":", s->type == T_BOOL ? "bool" : s->type == T_INT ? "int" : "enum");
        put_str(o, s->label);
        if (s->type == T_INT)
            put(o, ",\"min\":%ld,\"max\":%ld", s->lo, s->hi);
        if (s->type == T_ENUM) {
            put(o, ",\"choices\":[");
            for (int c = 0; c < s->nchoices; c++) {
                put(o, "%s", c ? "," : "");
                put_str(o, s->choices[c]);
            }
            put(o, "]");
        }
        put(o, ",\"default\":");
        put_value(o, s, s->def);
        put(o, ",\"value\":");
        if (have && value_ok(s, value)) {
            put_value(o, s, value);
        } else {
            put_value(o, s, s->def);
            if (have) {
                put(o, ",\"invalid\":");
                put_str(o, value);
            }
        }
        put(o, "}");
    }
    if (!strcmp(app, "speedlimit")) {
        char text[512];
        speedlimit_state_text(text, sizeof text);
        put(o, "%s", d->count ? "," : "");
        put_status(o, "STATE", "Now", text);
        speedlimit_maps_text(text, sizeof text);
        put(o, ",");
        put_status(o, "MAPS", "Maps", text);
    }
    if (!strcmp(app, "appserver") && !elm327_problem()) {
        put(o, "%s", d->count ? "," : "");
        put_elm327_rows(o);
    }
    put(o, "]");
}

/* Why etc/elm327.conf can't be read (a missing file is fine: the defaults), else NULL */
static const char *elm327_problem(void)
{
    char path[512];
    snprintf(path, sizeof path, "%s/etc/elm327.conf", root);
    char *conf = read_file(path, MAX_CONF, NULL);
    if (!conf && errno != ENOENT)
        return strerror(errno);
    free(conf);
    return NULL;
}

/* ELM327 settings are changed through the manager. Never send the PIN itself
 * over settings.json, which any page in the NAC's browser can read. */
static void put_elm327_rows(struct out *o)
{
    char path[512], configured_port[64], port_text[16] = "Off";
    char adapter[BT_ADDRESS_LEN] = "", pin[17] = "";
    snprintf(path, sizeof path, "%s/etc/elm327.conf", root);
    char *conf = read_file(path, MAX_CONF, NULL);
    if (conf) {
        long port;
        if (conf_value(conf, "websocket", configured_port, sizeof configured_port) &&
            parse_long(configured_port, &port) && port >= 1024 && port <= 65535)
            snprintf(port_text, sizeof port_text, "%ld", port);
        free(conf);
        elm327_conf_read(path, adapter, pin);
    }
    put_status(o, "WEBSOCKET", "ELM327 WebSocket port", port_text);
    put(o, ",");
    put_status(o, "ADAPTER", "ELM327 Bluetooth adapter", adapter[0] ? adapter : "Automatic");
    put(o, ",");
    put_status(o, "PIN", "ELM327 Bluetooth PIN", pin[0] ? "Custom PIN" : "Default PIN");
}

/* App service without a description (installed before share/appserver/settings): the ELM327 rows only */
static void put_appserver_settings(struct out *o)
{
    const char *why = elm327_problem();
    if (why) {
        put(o, ",\"settings\":null,\"problem\":");
        put_str(o, why);
        return;
    }
    put(o, ",\"settings\":[");
    put_elm327_rows(o);
    put(o, "]");
}

int settings_conf_flag(const char *file, const char *key, int def)
{
    char path[512], value[16];
    long v = def;
    snprintf(path, sizeof path, "%s/%s", root, file);
    char *conf = read_file(path, MAX_CONF, NULL);
    if (!conf)
        return def;
    int ok = conf_value(conf, key, value, sizeof value) && parse_long(value, &v) && (v == 0 || v == 1);
    free(conf);
    return ok ? (int)v : def;
}

/* ---- programs ----------------------------------------------------------- */

struct procs { char *exe[MAX_PROCS]; int n; };

static void read_procs(struct procs *p)
{
    p->n = 0;
    DIR *d = opendir("/proc");
    if (!d)
        return;
    struct dirent *e;
    while ((e = readdir(d)) && p->n < MAX_PROCS) {
        char path[300], exe[512];
        if (e->d_name[0] < '1' || e->d_name[0] > '9')
            continue;
        snprintf(path, sizeof path, "/proc/%s/exe", e->d_name);
        ssize_t n = readlink(path, exe, sizeof exe - 1);
        if (n <= 0)
            continue;
        exe[n] = '\0';
        if ((p->exe[p->n] = strdup(exe)))
            p->n++;
    }
    closedir(d);
}

static void free_procs(struct procs *p)
{
    for (int i = 0; i < p->n; i++)
        free(p->exe[i]);
    p->n = 0;
}

/* Whether exe (as /proc/<pid>/exe names it) is CUSTOM/<file> */
static int is_program(const char *exe, const char *file)
{
    size_t r = strlen(root), f = strlen(file);
    if (strncmp(exe, root, r) || exe[r] != '/' || strncmp(exe + r + 1, file, f))
        return 0;
    return !exe[r + 1 + f] || !strcmp(exe + r + 1 + f, " (deleted)");
}

/* Whether exe is one of the app's programs (the bin/ files in apps/<app>/FILES,
 * not .so or .sh); with exe NULL: how many programs the app has. */
static int app_program(const char *app, const char *exe)
{
    char path[512];
    snprintf(path, sizeof path, "%s/apps/%s/FILES", root, app);
    char *files = read_file(path, MAX_FILES, NULL);
    int count = 0, match = 0;
    char *save = NULL;
    for (char *l = files ? strtok_r(files, "\n", &save) : NULL; l; l = strtok_r(NULL, "\n", &save)) {
        l[strcspn(l, "\r")] = '\0';
        size_t n = strlen(l);
        /* a library or a script is never a process's exe */
        if (strncmp(l, "bin/", 4) || (n > 3 && (!strcmp(l + n - 3, ".so") || !strcmp(l + n - 3, ".sh"))))
            continue;
        count++;
        if (exe && is_program(exe, l))
            match = 1;
    }
    free(files);
    return exe ? match : count;
}

/* null: no programs; else whether one of them runs */
static const char *app_running(const char *app, const struct procs *p)
{
    if (!app_program(app, NULL))
        return "null";
    for (int i = 0; i < p->n; i++)
        if (app_program(app, p->exe[i]))
            return "true";
    return "false";
}

/* ---- GET ---------------------------------------------------------------- */

static int compare_names(const void *a, const void *b)
{
    return strcmp(*(char *const *)a, *(char *const *)b);
}

static void put_log(struct out *o)
{
    char path[512];
    snprintf(path, sizeof path, "%s/update.log", root);
    put(o, "[");
    FILE *f = fopen(path, "rb");
    if (!f) {
        put(o, "]");
        return;
    }
    char buf[LOG_BYTES + 1];
    long start = 0;
    if (fseek(f, 0, SEEK_END) == 0) {
        long size = ftell(f);
        start = size > LOG_BYTES ? size - LOG_BYTES : 0;
        fseek(f, start, SEEK_SET);
    }
    size_t n = fread(buf, 1, LOG_BYTES, f);
    fclose(f);
    buf[n] = '\0';
    const char *lines[LOG_LINES];   /* the last LOG_LINES, as a ring */
    size_t lens[LOG_LINES];
    int count = 0;
    char *p = buf;
    if (start > 0) {                /* started inside a line: skip it */
        char *nl = memchr(buf, '\n', n);
        p = nl ? nl + 1 : buf + n;
    }
    while (p < buf + n) {
        char *nl = memchr(p, '\n', (size_t)(buf + n - p));
        size_t len = nl ? (size_t)(nl - p) : (size_t)(buf + n - p);
        if (len && p[len - 1] == '\r')
            len--;
        if (len) {
            lines[count % LOG_LINES] = p;
            lens[count % LOG_LINES] = len;
            count++;
        }
        if (!nl)
            break;
        p = nl + 1;
    }
    for (int i = count > LOG_LINES ? count - LOG_LINES : 0, first = 1; i < count; i++, first = 0) {
        put(o, "%s", first ? "" : ",");
        put_strn(o, lines[i % LOG_LINES], lens[i % LOG_LINES]);
    }
    put(o, "]");
}

static char *get_reply(void)
{
    char path[512];
    snprintf(path, sizeof path, "%s/apps", root);
    char *names[128];
    int count = 0;
    DIR *dir = opendir(path);
    if (dir) {
        struct dirent *e;
        while ((e = readdir(dir)) && count < 128)
            if (app_ok(e->d_name) && (names[count] = strdup(e->d_name)))
                count++;
        closedir(dir);
    }
    qsort(names, (size_t)count, sizeof names[0], compare_names);

    struct procs *procs = calloc(1, sizeof *procs);
    struct desc *d = malloc(sizeof *d);
    struct out o = { malloc(8192), 0, 8192 };
    if (procs)
        read_procs(procs);
    if (!procs || !d) {
        free(o.p);
        o.p = NULL;
    }
    put(&o, "{\"ok\":true,\"data\":{\"api\":%d,\"apps\":[", SETTINGS_API);
    for (int i = 0; i < count && o.p; i++) {
        char version[64], conf_path[512];
        snprintf(path, sizeof path, "%s/apps/%s/VERSION", root, names[i]);
        first_line(path, version, sizeof version);
        put(&o, "%s{\"app\":", i ? "," : "");
        put_str(&o, names[i]);
        put(&o, ",\"version\":");
        put_str(&o, version);
        put(&o, ",\"running\":%s", app_running(names[i], procs));
        int appserver = !strcmp(names[i], "appserver");
        int have = read_desc(names[i], d);
        if (appserver && have <= 0) {
            put_appserver_settings(&o);
        } else if (have > 0) {
            snprintf(conf_path, sizeof conf_path, "%s/%s", root, d->file);
            char *conf = read_file(conf_path, MAX_CONF, NULL);
            int conf_errno = errno;
            put(&o, ",\"title\":");
            put_str(&o, d->title[0] ? d->title : names[i]);
            put(&o, ",\"file\":");
            put_str(&o, d->file);
            put(&o, ",\"apply\":\"%s\",\"settings\":",
                d->apply == A_HUP || d->apply == A_LIVE ? "reload" : d->apply == A_RESTART ? "restart" : "next start");
            put_settings(&o, names[i], d, conf);
            if (!conf && conf_errno != ENOENT) {
                put(&o, ",\"problem\":");
                put_str(&o, strerror(conf_errno));
            }
            free(conf);
        } else {
            put(&o, ",\"settings\":null");
            if (have < 0) {
                put(&o, ",\"problem\":");
                put_str(&o, d->problem);
            }
        }
        put(&o, "}");
    }
    put(&o, "],\"log\":");
    put_log(&o);
    put(&o, "}}");
    for (int i = 0; i < count; i++)
        free(names[i]);
    if (procs)
        free_procs(procs);
    free(procs);
    free(d);
    return o.p;
}

/* ---- POST --------------------------------------------------------------- */

/* text with key's lines set to value (appended when there is none), malloc'd */
static char *rewrite(const char *text, const char *key, const char *value)
{
    size_t klen = strlen(key), vlen = strlen(value);
    struct out o = { malloc(strlen(text) + 256), 0, strlen(text) + 256 };
    int found = 0;
    for (const char *line = text; *line;) {
        const char *nl = strchr(line, '\n');
        size_t len = nl ? (size_t)(nl - line) : strlen(line), ks, ke, vs, ve;
        if (conf_line(line, len, &ks, &ke, &vs, &ve) && ke - ks == klen && !memcmp(line + ks, key, klen)) {
            put(&o, "%.*s%s%.*s", (int)vs, line, value, (int)(len - ve), line + ve);
            found = 1;
        } else {
            put(&o, "%.*s", (int)len, line);
        }
        if (nl)
            put(&o, "\n");
        line += len + (nl ? 1 : 0);
    }
    if (!found) {
        if (o.n && o.p && o.p[o.n - 1] != '\n')
            put(&o, "\n");
        put(&o, "%s=%.*s\n", key, (int)vlen, value);
    }
    return o.p;
}

static int write_file(const char *path, const char *text)
{
    char tmp[600];
    snprintf(tmp, sizeof tmp, "%s.tmp", path);
    int fd = open(tmp, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (fd < 0)
        return -1;
    size_t len = strlen(text), done = 0;
    while (done < len) {
        ssize_t n = write(fd, text + done, len - done);
        if (n <= 0) {
            int e = errno;
            close(fd);
            unlink(tmp);
            errno = e;
            return -1;
        }
        done += (size_t)n;
    }
    if (fsync(fd) != 0 || close(fd) != 0 || rename(tmp, path) != 0) {
        int e = errno;
        unlink(tmp);
        errno = e;
        return -1;
    }
    return 0;
}

/* apply=restart: the start.d scripts run again, in order, as the boot runs them
 * (setsid sh, output to RESTART_LOGS/<name>.log), by one thread at a time. A
 * save while they run queues one more round after it (with the scripts of every
 * save queued meanwhile), so each change is applied, and runs never overlap: the
 * scripts read the settings file when they start. */
static pthread_mutex_t restart_lock = PTHREAD_MUTEX_INITIALIZER;
static int restarting;                       /* a restart thread runs */
static char queued[MAX_SCRIPTS * 2][64];     /* scripts for the round after it */
static int nqueued;

static void queue_scripts(const struct desc *d)
{
    for (int i = 0; i < d->nscripts; i++) {
        int have = 0;
        for (int j = 0; j < nqueued; j++)
            have |= !strcmp(queued[j], d->scripts[i]);
        if (!have && nqueued < MAX_SCRIPTS * 2)
            strcpy(queued[nqueued++], d->scripts[i]);
    }
}

/* One script, waited for. The child only calls async-signal-safe functions (this
 * process has threads); the D-Bus address is set by the shell, since the scripts
 * use systemctl and dbus-send (outside a login shell they silently fail without it). */
static void run_script(const char *script)
{
    char path[512], log[512];
    const char *name = strrchr(script, '/') + 1;
    snprintf(path, sizeof path, "%s/%.63s", root, script);
    snprintf(log, sizeof log, RESTART_LOGS "/%.*s.log", (int)(strlen(name) - 3), name);
    mkdir(RESTART_LOGS, 0755);
    pid_t pid = fork();
    if (pid == 0) {
        setsid();
        int in = open("/dev/null", O_RDONLY);
        int out = open(log, O_WRONLY | O_CREAT | O_TRUNC, 0644);
        if (in >= 0)
            dup2(in, 0);
        if (out >= 0) {
            dup2(out, 1);
            dup2(out, 2);
        }
        for (int fd = 3; fd < 1024; fd++)
            close(fd);
        execl("/bin/sh", "sh", "-c",
              "DBUS_SYSTEM_BUS_ADDRESS=${DBUS_SYSTEM_BUS_ADDRESS:-unix:path=/run/dbus/system_bus_socket} "
              "exec sh \"$0\"", path, (char *)NULL);
        _exit(127);
    }
    if (pid > 0)
        while (waitpid(pid, NULL, 0) < 0 && errno == EINTR)
            ;
}

static void *restart_thread(void *arg)
{
    (void)arg;
    for (;;) {
        char scripts[MAX_SCRIPTS * 2][64];
        pthread_mutex_lock(&restart_lock);
        int n = nqueued;
        memcpy(scripts, queued, sizeof scripts);
        nqueued = 0;
        if (!n)
            restarting = 0;
        pthread_mutex_unlock(&restart_lock);
        if (!n)
            return NULL;
        for (int i = 0; i < n; i++)
            run_script(scripts[i]);
    }
}

static const char *restart(const struct desc *d)
{
    pthread_mutex_lock(&restart_lock);
    queue_scripts(d);
    const char *result = "restarting";
    if (!restarting) {
        pthread_t t;
        pthread_attr_t attr;
        pthread_attr_init(&attr);
        pthread_attr_setdetachstate(&attr, PTHREAD_CREATE_DETACHED);
        if (pthread_create(&t, &attr, restart_thread, NULL) == 0) {
            restarting = 1;
        } else {
            nqueued = 0;
            result = "next start";
        }
        pthread_attr_destroy(&attr);
    }
    pthread_mutex_unlock(&restart_lock);
    return result;
}

/* SIGHUP to the pid in d->pidfile if it is one of the app's programs; the
 * scripts of apply=restart run again */
static const char *apply(const char *app, const struct desc *d)
{
    if (d->apply == A_RESTART)
        return restart(d);
    if (d->apply == A_LIVE)
        return "reloaded";
    if (d->apply != A_HUP)
        return "next start";
    char line[32], path[64], exe[512];
    first_line(d->pidfile, line, sizeof line);
    long pid;
    if (!parse_long(line, &pid) || pid <= 1)
        return "not running";
    snprintf(path, sizeof path, "/proc/%ld/exe", pid);
    ssize_t n = readlink(path, exe, sizeof exe - 1);
    if (n <= 0)
        return "not running";
    exe[n] = '\0';
    if (!app_program(app, exe) || kill((pid_t)pid, SIGHUP) != 0)
        return "not running";
    return "reloaded";
}

static char *post_reply(const struct request *r)
{
    if (r->data.t != J_OBJ || r->app.t != J_STR || r->key.t != J_STR || r->value.t == J_NONE)
        return error_reply("data must be {\"app\",\"key\",\"value\"}");
    if (!app_ok(r->app.s))
        return error_reply("unknown app");
    char path[512];
    struct stat st;
    snprintf(path, sizeof path, "%s/apps/%s", root, r->app.s);
    if (stat(path, &st) != 0 || !S_ISDIR(st.st_mode))
        return error_reply("unknown app %s", r->app.s);
    struct desc *d = malloc(sizeof *d);
    if (!d)
        return NULL;
    int have = read_desc(r->app.s, d);
    if (have <= 0) {
        char *e = have < 0 ? error_reply("%s", d->problem) : error_reply("%s has no settings", r->app.s);
        free(d);
        return e;
    }
    const struct setting *s = NULL;
    for (int i = 0; i < d->count; i++)
        if (!strcmp(d->s[i].key, r->key.s))
            s = &d->s[i];
    if (!s) {
        free(d);
        return error_reply("unknown setting %s", r->key.s);
    }

    char value[32];
    const char *bad = NULL;
    if (s->type == T_BOOL) {
        if (r->value.t == J_TRUE || (r->value.t == J_INT && r->value.i == 1))
            strcpy(value, "1");
        else if (r->value.t == J_FALSE || (r->value.t == J_INT && r->value.i == 0))
            strcpy(value, "0");
        else
            bad = "must be true or false";
    } else if (s->type == T_INT) {
        if (r->value.t != J_INT || r->value.i < s->lo || r->value.i > s->hi)
            bad = "out of range";
        else
            snprintf(value, sizeof value, "%lld", r->value.i);
    } else {
        if (r->value.t != J_STR || strlen(r->value.s) >= sizeof value)
            bad = "not one of the choices";
        else
            strcpy(value, r->value.s);
    }
    if (!bad && !value_ok(s, value))
        bad = s->type == T_INT ? "out of range" : "not one of the choices";
    if (bad) {
        char *e = s->type == T_INT ? error_reply("%s: %s %ld..%ld", s->key, bad, s->lo, s->hi)
                                   : error_reply("%s: %s", s->key, bad);
        free(d);
        return e;
    }

    pthread_mutex_lock(&write_lock);
    char conf_path[512];
    snprintf(conf_path, sizeof conf_path, "%s/%s", root, d->file);
    char *text = read_file(conf_path, MAX_CONF, NULL);
    char *e = NULL;
    if (!text && errno != ENOENT) {
        e = error_reply("can't read %s: %s", d->file, strerror(errno));
    } else {
        char *next = rewrite(text ? text : "", s->key, value);
        snprintf(path, sizeof path, "%s/etc", root);
        mkdir(path, 0755);
        if (!next)
            e = error_reply("no memory");
        else if (write_file(conf_path, next) != 0)
            e = error_reply("can't write %s: %s", d->file, strerror(errno));
        free(next);
    }
    free(text);
    char now[64] = "";
    if (!e) {
        text = read_file(conf_path, MAX_CONF, NULL);
        if (!text || !conf_value(text, s->key, now, sizeof now) || strcmp(now, value))
            e = error_reply("%s: not in the file after writing it", s->key);
        free(text);
    }
    pthread_mutex_unlock(&write_lock);
    if (e) {
        free(d);
        return e;
    }

    const char *applied = apply(r->app.s, d);
    struct out o = { malloc(512), 0, 512 };
    put(&o, "{\"ok\":true,\"data\":{\"app\":");
    put_str(&o, r->app.s);
    put(&o, ",\"key\":");
    put_str(&o, s->key);
    put(&o, ",\"value\":");
    put_value(&o, s, now);
    put(&o, ",\"applied\":\"%s\"}}", applied);
    free(d);
    return o.p;
}

/* ---- the request -------------------------------------------------------- */

int settings_api(const char *request, char **reply)
{
    struct request r;
    *reply = NULL;
    if (read_request(request, &r) != 0) {
        if (!strstr(request, "\"settings.json\""))
            return 0;
        *reply = error_reply("bad request");
    } else if (r.path.t != J_STR || strcmp(r.path.s, "settings.json")) {
        return 0;
    } else if (r.method.t == J_STR && !strcmp(r.method.s, "GET")) {
        *reply = get_reply();
    } else if (r.method.t == J_STR && !strcmp(r.method.s, "POST")) {
        *reply = post_reply(&r);
    } else {
        *reply = error_reply("settings.json: GET or POST");
    }
    return 1;
}

int settings_request(const char *request, const char *path, const char *key, char *method, size_t method_size,
                     char *value, size_t value_size)
{
    struct request r;
    char quoted[64];
    method[0] = value[0] = '\0';
    if (read_request(request, &r) != 0) {
        snprintf(quoted, sizeof quoted, "\"%s\"", path);
        return strstr(request, quoted) ? -1 : 0;
    }
    if (r.path.t != J_STR || strcmp(r.path.s, path))
        return 0;
    if (r.method.t == J_STR)
        snprintf(method, method_size, "%s", r.method.s);
    if (r.data.t == J_OBJ) {
        struct jv member;
        memset(&member, 0, sizeof member);
        struct jv *fields[] = { &member };
        const char *const names[] = { key };
        if (!j_object(r.data.at, 0, fields, names, 1))
            return -1;
        if (member.t == J_STR)
            snprintf(value, value_size, "%s", member.s);
    }
    return 1;
}
