/* The NAC settings page's API (docs/development/NAC_SETTINGS_PLAN.md): the
 * apps under CUSTOM/apps, and the settings each one describes in
 * CUSTOM/share/<app>/settings, read and changed over the api=1 socket.
 *
 * A description (share/<app>/settings, LF lines; '#' starts a comment):
 *   title=Swipe volume                  shown on the page
 *   file=etc/topswipe.conf              the settings file, under CUSTOM/etc/
 *   apply=hup /tmp/nac-topswipe.pid     after a change: SIGHUP to the pid in that
 *                                       file (if it is one of the app's programs);
 *                                       apply=restart start.d/65-a.sh start.d/66-b.sh:
 *                                       those scripts run again, in order, detached
 *                                       (logs in /tmp/nac-custom, as at boot);
 *                                       apply=live: nac-appserver uses it, and reads
 *                                       the file every second;
 *                                       apply=none (or none given): at the next start
 *   ENABLED  bool  -        1   "Swipe volume on"
 *   AXIS     enum  x|y      x   "Drag direction"
 *   STEP_PX  int   5..1000  80  "Movement per volume step (pixels)"
 * One setting per line: key, type, range, default, label in double quotes.
 * The settings file has KEY=value lines, read as the apps read them: '#'
 * starts a comment, spaces around key and value don't count, the last line
 * of a key counts. A missing key has its default.
 *
 * GET settings.json:
 *   {"ok":true,"data":{"api":1,"apps":[
 *     {"app":"topswipe","version":"3","running":true,"title":"Swipe volume",
 *      "file":"etc/topswipe.conf","apply":"reload"|"restart"|"next start",
 *      "settings":[{"key":"ENABLED","type":"bool","label":"...","default":true,"value":true},
 *                  {"key":"AXIS","type":"enum","choices":["x","y"],...,"value":"x"},
 *                  {"key":"STEP_PX","type":"int","min":5,"max":1000,...,"value":80}]},
 *     {"app":"usbupdate","version":"4","running":true,"settings":null}],
 *    "log":["NAC USB update, ...","topswipe: installed 3 (was 2)",...]}}
 *   "running": whether one of its programs (bin/ files in its FILES, not .so
 *   or .sh) runs; null for an app without programs.
 *   "settings" is null for an app without a description; "problem" says why
 *   when one can't be read. A value in the file that isn't valid is shown as
 *   the default, with "invalid":"<what the file says>".
 *   App service has read-only {"key":...,"type":"status","label":...,"value":...}
 *   rows for ELM327, after the settings of its description (PHONE) when it has
 *   one. The PIN row reports whether a custom PIN is configured.
 *   speedlimit has two such rows after its settings: what it does now, its maps.
 *   "log" is the end of CUSTOM/update.log (what the USB sticks did).
 *
 * POST settings.json, data {"app":"topswipe","key":"STEP_PX","value":90}:
 *   the key must be described and the value fit its type and range (bool:
 *   true/false or 1/0, written as 1/0; int: a whole number; enum: one of the
 *   choices, a string), else
 *   {"ok":false,"error":"..."} and nothing is written. Otherwise only that
 *   key's line is rewritten (comments and other lines kept; appended when
 *   missing), through a temporary file and a rename, then applied:
 *   {"ok":true,"data":{"app":...,"key":...,"value":90,
 *                      "applied":"reloaded"|"restarting"|"next start"|"not running"}}
 *   "restarting": the scripts run now or right after the round already running
 *   (a save during a round queues one more, so rounds never overlap). */
#ifndef APPSERVER_SETTINGS_H
#define APPSERVER_SETTINGS_H

#include <stddef.h>

#define SETTINGS_CUSTOM "/Data/mnt-wt/custom"
#define SETTINGS_API 1

/* The NAC settings page, under the custom folder; nac-appserver serves it on
 * ?nacpage=1 and says whether it is there in GET nacpage.json (appserver.c). */
#define NAC_PAGE "share/appserver/nac-page.js"

/* The folder with apps/, share/, etc/ and update.log (default SETTINGS_CUSTOM). */
void settings_root(const char *custom);
const char *settings_dir(void);

/* 1 when the api=1 request is for settings.json, with its reply in *reply
 * (malloc'd; NULL: no memory); 0 when it is for another path. */
int settings_api(const char *request, char **reply);

/* For the service's other requests with data of one text member, read as
 * strictly as settings.json's: 1 when the request is for path, with its method
 * and data's member key ("" when there is none or it isn't text); 0 when it is
 * for another path; -1 when it names path but can't be read. */
int settings_request(const char *request, const char *path, const char *key, char *method, size_t method_size,
                     char *value, size_t value_size);

/* A 0/1 key of a settings file under the custom folder (file: e.g. "etc/appserver.conf"),
 * read as settings.json reads it; def when the file, the key or a valid value is missing. */
int settings_conf_flag(const char *file, const char *key, int def);

#endif
