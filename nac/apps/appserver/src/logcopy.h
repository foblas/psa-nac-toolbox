/* Copies the custom apps' logs to a USB drive, for the NAC settings page.
 *
 * GET logs.json:
 *   {"ok":true,"data":{"api":1,
 *     "drives":[{"id":"1234-ABCD","name":"Kingston DataTraveler","size":15518924800,"free":15000000000}],
 *     "copy":{"state":"idle"|"copying"|"done"|"failed","drive":"1234-ABCD","files":7,"bytes":1300000,
 *             "folder":"nac-logs/2026-12-15_18-30-05","error":""}}}
 *   The drives are the FAT partitions of USB disks the NAC has mounted under
 *   /media; "id" is the folder there (the volume's UUID). "copy" is the
 *   latest copy since the service started.
 * POST logs.json, data {"drive":"1234-ABCD"}: starts a copy in the background
 *   and replies as GET does. Refused for a drive that isn't in the list and
 *   while another copy runs.
 *
 * Each copy has its own folder on the drive, nac-logs/<date>_<time>/:
 *   info.txt         versions, uptime, the clock the logs use, the apps'
 *                    settings (the values of PINs, keys and passwords left out)
 *   nac-*.log        from /tmp, the older half of a rotated one as *.log.1
 *   startup/         the logs in /tmp/nac-custom, the start.d scripts' output
 *   syslog/          the NAC's system log, if logging was on (dltlog.h)
 *   system/          what dmesg, journalctl, ps, ... print now
 *   crash/           the NAC's own crash reports
 *   update.log, aawifi-events.log   from the custom folder
 *
 * The NAC mounts drives read-only: the copy remounts the drive read-write and
 * back. The USB updater (start.d/40-usbupdate.sh) does the same, so both hold
 * LOGCOPY_LOCK while they use a drive: a symbolic link to "pid-<their pid>",
 * which is made in one step and tells a lock left by a killed process. */
#ifndef APPSERVER_LOGCOPY_H
#define APPSERVER_LOGCOPY_H

#define LOGCOPY_LOCK "/tmp/nac-usbdrive.lock"

/* Tests: use dir/proc/mounts, dir/sys, dir/media, dir/tmp and dir/bin/mount
 * instead of the NAC's own. */
void logcopy_root(const char *dir);

/* 1 when the api=1 request is for logs.json, with its reply in *reply
 * (malloc'd; NULL: no memory); 0 when it is for another path. */
int logcopy_api(const char *request, const char *version, char **reply);

/* The download for the phone page (GET /logs.zip on nac-appserver's -W port):
 * head (the HTTP response head), then the files a copy to USB has, as one ZIP
 * archive written to fd as it is read: nac-logs_<date>_<time>/info.txt,
 * system/, the logs. Stored, not compressed. 0 when it was all written, -1
 * when not (the client went away, no memory), -2 when another download runs
 * (nothing written). */
int logcopy_zip(int fd, const char *version, const char *head);

#endif
