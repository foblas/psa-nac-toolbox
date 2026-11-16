/*
 * nac-topswipe: change the NAC's volume by dragging along the top bar.
 *
 * Reads the touchscreen (/dev/input/event0, "Continental Local Gestures")
 * WITHOUT grabbing it: evdev gives every reader its own copy of each event,
 * so the head unit still gets every touch. A drag that starts in the zone
 * from the settings file changes the main volume; taps do nothing. See
 * gesture.c for the rules and the settings.
 *
 * How a volume step is made (METHOD in the settings file):
 *
 *  knob (default): the program turns the volume knob. It writes the knob's
 *    key frames to /dev/vuc_sim (ntw.ko), whose bytes go through the same
 *    routing as frames from the VUC. Channel 5 (keys) reaches the system HMI
 *    (/dev/vuc_key) and AudioSystemAdapter (/dev/vuc_key2) as a real knob turn.
 *    The volume changes and the head unit's own pop-up shows the right level.
 *    One notch, as captured from the knob on /dev/vuc_key3:
 *      05 01 0c 00 / 05 01 0c 10 / 05 01 0c 05 / 05 01 0c 09   (up; 0d = down)
 *
 *  dbus: the GENIVI AudioManager's
 *    org.genivi.audiomanager.CommandInterface.VolumeStep uint16:<sink> int16:<+-n>
 *    and, with FEEDBACK=1, the pop-up (show_volume_popup()). The pop-up's
 *    level does NOT follow: the audio app only re-reads the volume on
 *    AudioSystemAdapter's IAudioConfig.sgnSetPrimaryVolumeChange, which is
 *    sent only for a knob key event.
 *
 * Touch coordinates: lvds_ts.ko registers ABS_MT_POSITION_X/Y as 0..799 on
 * both axes, stretched over the 1920x720 screen.
 *
 * Signals: SIGHUP re-reads the settings file, SIGTERM/SIGINT stop.
 * Usage: nac-topswipe [-c settings.conf] [-p pidfile] [-v]
 */

#include "gesture.h"

#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/types.h>
#include <time.h>
#include <unistd.h>

#ifndef VERSION
#define VERSION "dev"
#endif

#define DEVICE "/dev/input/event0"
#define DEFAULT_CONF "/Data/mnt-wt/custom/etc/topswipe.conf"
#define DEFAULT_PIDFILE "/tmp/nac-topswipe.pid"
#define TOUCH_MAX 799
#define VUC_SIM "/dev/vuc_sim"
#define KNOB_UP 0x0c
#define KNOB_DOWN 0x0d
#define KNOB_FRAME_GAP_US 10000 /* between the frames of a notch */

/* Linux input event codes (linux/input-event-codes.h) */
#define EV_SYN 0x00
#define EV_KEY 0x01
#define EV_ABS 0x03
#define SYN_REPORT 0
#define BTN_TOUCH 0x14a
#define ABS_MT_SLOT 0x2f
#define ABS_MT_POSITION_X 0x35
#define ABS_MT_POSITION_Y 0x36
#define ABS_MT_TRACKING_ID 0x39

/* struct input_event as the NAC's 32-bit kernel writes it */
struct ev32 {
    uint32_t sec, usec;
    uint16_t type, code;
    int32_t value;
};

static volatile sig_atomic_t reload_requested = 0;
static volatile sig_atomic_t stop_requested = 0;
static int verbose = 0;

static void logmsg(const char *fmt, ...)
{
    va_list ap;
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    printf("[%5ld.%03ld] ", (long)ts.tv_sec, ts.tv_nsec / 1000000);
    va_start(ap, fmt);
    vprintf(fmt, ap);
    va_end(ap);
    putchar('\n');
    fflush(stdout);
}

static void on_signal(int sig)
{
    if (sig == SIGHUP)
        reload_requested = 1;
    else
        stop_requested = 1;
}

static void load_config(struct ts_config *c, const char *path)
{
    char line[256];
    struct ts_config fresh;
    ts_config_defaults(&fresh);
    if (ts_config_load(&fresh, path, logmsg) != 0)
        logmsg("%s not readable (%s): using the defaults", path, strerror(errno));
    *c = fresh;
    ts_config_describe(c, line, sizeof line);
    logmsg("settings: %s", line);
}

/* Run dbus-send with *args* (NULL-terminated, after "dbus-send --system
 * --type=method_call") in the background; it is reaped through SIGCHLD. */
static int dbus_call(const char *const args[])
{
    const char *argv[12] = {"dbus-send", "--system", "--type=method_call"};
    int n = 3;
    pid_t pid;

    while (*args && n < 11)
        argv[n++] = *args++;
    argv[n] = NULL;
    pid = fork();
    if (pid == 0) {
        int null = open("/dev/null", O_WRONLY);
        if (null >= 0) {
            dup2(null, 1);
            dup2(null, 2);
        }
        execvp("dbus-send", (char *const *)argv);
        _exit(127);
    }
    if (pid < 0)
        logmsg("fork failed: %s", strerror(errno));
    return pid < 0 ? -1 : 0;
}

static void volume_step(int sink, int step)
{
    char sink_arg[32], step_arg[32];
    const char *args[] = {
        "--dest=com.contiautomotive.Multimedia.AudioManager",
        "/com/contiautomotive/Multimedia/AudioManager",
        "org.genivi.audiomanager.CommandInterface.VolumeStep",
        sink_arg, step_arg, NULL,
    };

    snprintf(sink_arg, sizeof sink_arg, "uint16:%d", sink);
    snprintf(step_arg, sizeof step_arg, "int16:%d", step);
    if (dbus_call(args) == 0)
        logmsg("volume %+d", step);
}

/* Turn the volume knob *step* notches (see the top of the file). Each frame
 * is one write(): the driver takes a write as one message. */
static void knob_step(int step)
{
    static const unsigned char states[] = {0x00, 0x10, 0x05, 0x09};
    unsigned char frame[4] = {0x05, 0x01, 0, 0};
    int fd, n, i, notches = step < 0 ? -step : step;

    fd = open(VUC_SIM, O_WRONLY);
    if (fd < 0) {
        logmsg("open %s: %s", VUC_SIM, strerror(errno));
        return;
    }
    frame[2] = step > 0 ? KNOB_UP : KNOB_DOWN;
    for (n = 0; n < notches; n++) {
        for (i = 0; i < (int)sizeof states; i++) {
            frame[3] = states[i];
            if (write(fd, frame, sizeof frame) != (ssize_t)sizeof frame) {
                logmsg("write %s: %s", VUC_SIM, strerror(errno));
                close(fd);
                return;
            }
            usleep(KNOB_FRAME_GAP_US);
        }
    }
    close(fd);
    logmsg("knob %+d", step);
}

/* The head unit's own volume pop-up (in the top bar), as the volume knob
 * shows it: AudioApp's sltRequestShowZoneAudio(zone 3, screen 0) calls
 * AudioHMIUIFwkAdaptor::showVolume() unless the pop-up is already shown
 * (libAudioHMILib, HMIAdaptor::sltRequestShowZoneAudio). */
static void show_volume_popup(void)
{
    const char *args[] = {
        "--dest=com.ovip.interHMI.Communication.AudioHMI",
        "/com/ovip/interHMI/Communication/AudioHMI",
        "com.ovip.interHMI.Communication.AudioHMI.sltRequestShowZoneAudio",
        "int32:3", "int32:0", NULL,
    };
    dbus_call(args);
}

static void write_pidfile(const char *path)
{
    FILE *f = fopen(path, "w");
    if (!f) {
        logmsg("cannot write %s: %s", path, strerror(errno));
        return;
    }
    fprintf(f, "%d\n", (int)getpid());
    fclose(f);
}

int main(int argc, char **argv)
{
    const char *conf_path = DEFAULT_CONF, *pidfile = DEFAULT_PIDFILE;
    struct ts_config cfg;
    struct ts_gesture g;
    struct sigaction sa;
    int opt, fd;
    int slot = 0, raw_x = -1, raw_y = -1, touching = 0, tracking = 0;

    while ((opt = getopt(argc, argv, "c:p:v")) != -1) {
        if (opt == 'c')
            conf_path = optarg;
        else if (opt == 'p')
            pidfile = optarg;
        else if (opt == 'v')
            verbose = 1;
        else {
            fprintf(stderr, "usage: %s [-c settings.conf] [-p pidfile] [-v]\n", argv[0]);
            return 2;
        }
    }

    memset(&sa, 0, sizeof sa);
    sa.sa_handler = on_signal; /* no SA_RESTART: a signal ends the blocking read() */
    sigaction(SIGHUP, &sa, NULL);
    sigaction(SIGTERM, &sa, NULL);
    sigaction(SIGINT, &sa, NULL);
    signal(SIGCHLD, SIG_IGN); /* reap dbus-send children automatically */

    logmsg("nac-topswipe %s starting", VERSION);
    load_config(&cfg, conf_path);
    write_pidfile(pidfile);
    memset(&g, 0, sizeof g);

    while (!stop_requested) {
        fd = open(DEVICE, O_RDONLY);
        if (fd < 0) {
            logmsg("open %s: %s (retrying)", DEVICE, strerror(errno));
            sleep(2);
            continue;
        }
        logmsg("watching %s", DEVICE);

        while (!stop_requested) {
            struct ev32 ev[64];
            ssize_t n;
            int i, count;

            if (reload_requested) {
                reload_requested = 0;
                load_config(&cfg, conf_path);
                memset(&g, 0, sizeof g);
            }
            n = read(fd, ev, sizeof ev);
            if (n < 0 && errno == EINTR)
                continue;
            if (n <= 0) {
                logmsg("read %s: %s (reopening)", DEVICE, n < 0 ? strerror(errno) : "EOF");
                break;
            }
            count = (int)(n / (ssize_t)sizeof(struct ev32));
            for (i = 0; i < count; i++) {
                const struct ev32 *e = &ev[i];

                if (e->type == EV_ABS) {
                    if (e->code == ABS_MT_SLOT)
                        slot = e->value;
                    else if (slot != 0)
                        continue; /* one finger only: slot 0 */
                    else if (e->code == ABS_MT_POSITION_X)
                        raw_x = e->value;
                    else if (e->code == ABS_MT_POSITION_Y)
                        raw_y = e->value;
                    else if (e->code == ABS_MT_TRACKING_ID)
                        tracking = e->value >= 0;
                } else if (e->type == EV_KEY && e->code == BTN_TOUCH) {
                    touching = e->value != 0;
                } else if (e->type == EV_SYN && e->code == SYN_REPORT) {
                    int down = (touching || tracking) && raw_x >= 0 && raw_y >= 0;
                    int sx = raw_x * (SCREEN_W - 1) / TOUCH_MAX;
                    int sy = raw_y * (SCREEN_H - 1) / TOUCH_MAX;
                    int was_active = g.active, steps;

                    steps = ts_gesture_frame(&g, &cfg, down, sx, sy);
                    if (verbose && g.active && !was_active)
                        logmsg("drag started in the zone at x=%d y=%d", sx, sy);
                    if (verbose && was_active && !down)
                        logmsg("release");
                    if (steps != 0 && cfg.method == TS_METHOD_KNOB) {
                        knob_step(steps);
                    } else if (steps != 0) {
                        volume_step(cfg.sink, steps);
                        if (cfg.feedback)
                            show_volume_popup();
                    }
                }
            }
        }
        close(fd);
        memset(&g, 0, sizeof g);
        if (!stop_requested)
            sleep(1);
    }
    unlink(pidfile);
    logmsg("stopped");
    return 0;
}
