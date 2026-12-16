# Updating the NAC's apps from a USB stick

You can install, update and remove the extra apps on your NAC (the App
service, Swipe volume, Android Auto turn-by-turn and the USB updater itself)
with a USB stick. You
don't need a laptop in the car or any cables.

## Before you start

- **The USB updater must already be on your NAC.** Whoever set up your NAC
  installs it once with the NAC UART Manager (Tasks → Apps & updates → USB
  updater → Install). If it isn't there, the NAC ignores the stick and you won't get a
  result file (see "Nothing happened" below).
- **You need a USB stick formatted FAT32.** Sticks of 32 GB or less usually
  come formatted that way. Bigger sticks usually come as exFAT, and the NAC
  doesn't read exFAT at all. On Windows, right-click the stick → Properties
  shows the file system. To change it, right-click → Format → File system:
  FAT32 (this deletes what's on the stick). Windows only offers FAT32 for
  sticks up to 32 GB, so a small stick is easiest.
- **Only use files from a source you trust.** What's on the stick is
  installed with full control over the NAC.

## Updating the NAC with one release

A `nac-release-<version>.tar.gz` archive contains the App service, Swipe
volume, Android Auto turns, Wireless Android Auto, Android Auto full
screen, Speed limits, and the USB updater.
The release installs or updates every app in it. Apps already on the NAC
keep their settings. An app the release adds starts switched off, and does
nothing until you switch it on in the NAC settings page (the **NAC** button
in the bridge app). Each app's switch is its first setting there. The App
service and the USB updater have no switch: they run the page and the
updates.

In **Tasks → Apps & updates → Update NAC apps**, select the release
with **Browse…**. Click **Review changes** to check each app's current and target
version on the NAC, then click **Apply release**.

For USB, copy just the release archive to the top folder of the FAT32 stick.
The NAC's screen shows the progress and the result (see "On the NAC's screen"
below), and the result is also in `nac-update-result.txt`. Keep the NAC running
until the update finishes, especially when it restarts Android Auto.

With more than one release on the stick, the NAC uses the newest. Don't put
single app updates or remove files next to a release: nothing is installed then.

**Going back to an older release:** the NAC refuses a release that is older than
what is installed, so a forgotten stick can't undo an update. To go back on
purpose, put an empty file named `nac-allow-older.txt` next to the older release
on the stick, and make sure that it's the only release there. Delete the file
afterwards. The manager doesn't need it: it shows both versions before it
installs.

An older updater needs a one-time upgrade. In the manager, click **Set up
updater** in the update task or open **Apps & updates → USB updater → Install**.
For USB, install `nac-update-usbupdate-<version>.tar.gz` by itself and use the
release archive on the next plug-in.

Updaters from release 12 and older only accept a release with exactly the
apps they knew, so they refuse a release that also contains Android Auto full
screen with "invalid NAC release archive". Upgrade the updater once, as
described above, with a package from release 13 or later. Newer updaters take
the list of apps from the release itself.

## Installing or updating an individual app

1. **Download the file** for the app, for example
   `nac-update-appserver-13.tar.gz`. The number is the version.
2. **Copy it to the stick.** Put it in the top folder, not in a folder on
   the stick. Don't unpack it and don't rename it. You can put files for
   several apps on one stick, but only one file per app.
3. **Plug the stick into the car.** Turn the car on (the NAC must be
   running), plug in the stick and wait about a minute. Leave the engine
   running or the ignition on until you unplug it. The NAC's screen shows
   when it's done (see "On the NAC's screen" below).
4. **Check the result.** Unplug the stick and plug it into a computer. A
   new file, `nac-update-result.txt`, says what happened, for example:

   ```
   NAC USB update, 2026-12-02 17:41:09
   appserver: installed 13 (was 12)
   ```

The new version runs straight away; you don't need to restart anything.

To change an app's settings on the NAC screen, open **Connected Apps** and tap
**NAC** on the bridge app's Home screen. Select the app to see its settings.
The button requires the App service with the settings page and a bridge web
app that supports it. Update the USB updater to version 4 before installing
packages that include the settings page or an app's settings description.

**Going back to an older version:** put the older file on the stick
(`nac-update-appserver-12.tar.gz`) and plug it in. The NAC installs
whichever version is on the stick. (A whole release needs one more file, see
above.)

## Speed limit maps

A `nac-speedmap-<region>-<date>.dat` file on the stick is a map for the Speed limits
app. It installs on its own or next to a release or single updates. See
[SPEED_LIMITS.md](SPEED_LIMITS.md).

## On the NAC's screen

When the NAC installs or removes something from a stick, it opens
**Connected Apps** by itself. Keep the car on and the drive connected until the
green message says you can remove it. Check the result above that message to
see whether the update succeeded. If something failed, the page shows the
first problem and tells you if it saved the report on the drive.

Tap **Details** to see all the results so far. The arrows scroll through long
lists. **Back** takes you from Details to the summary. Once the update finishes,
**Back** on the summary returns to the previous Connected Apps page. Use the
NAC's own buttons to return to the radio or map.

The page doesn't open when there is nothing to do: the same version is already
installed, or the release on the stick is older. The update goes on without the
page if Connected Apps doesn't start. The page needs a USB updater that has it,
so the update that brings it doesn't show it yet.

## Installing packages from the NAC UART Manager

Connect the manager to the NAC over SSH and open **Tasks → Apps & updates →
Update NAC apps**. Click **Browse…** to select a release or a
`nac-update-*.tar.gz` archive. Choose **Use this folder** for a folder
with one archive per app. Run **Set up the USB updater**
first if the NAC is running an older updater. The Task reports each
package's result and the NAC keeps it in `update.log`. Existing app
settings are kept, just as when the packages are installed from a stick.

## Removing an app

1. Download the remove file for the app, for example
   `nac-remove-topswipe.txt`. To remove every app at once, use
   `nac-remove-all.txt`.
2. Copy it to the top folder of the stick, plug the stick into the car and
   wait about a minute, as above.
3. The result file says `topswipe: removed`.

The app's settings are kept, so they're still there if you install it
again later. `nac-remove-all.txt` leaves the USB updater installed, so you
can install apps again afterwards.

Remove files and update files can be on the same stick. Removals are done
first.

## What the result file can say

| The line says | What it means | What to do |
|---|---|---|
| `appserver: installed 13 (was 12)` | Done. | Nothing. |
| `appserver: installed 13 (was manager)` | Done. Before, it was installed with the NAC UART Manager. | Nothing. |
| `appserver: 13 is already installed` | That version was already there, so nothing changed. Plugging the same stick in twice does this. | Nothing. |
| `nac-release-17.tar.gz: not used, nac-release-18.tar.gz is` | There was more than one release on the stick. The newest was used. | Nothing. You can delete the old one. |
| `NAC release 17 is older than what is installed (...), not installed` | Nothing was changed. | Nothing, or see "Going back to an older release". |
| `topswipe: removed` | Done. | Nothing. |
| `topswipe: isn't installed` | There was nothing to remove. | Nothing. |
| `all: no apps to remove` | `nac-remove-all.txt` found no apps. | Nothing. |
| `...: the file is damaged, copy it again` | The file is incomplete, or the stick was unplugged too early. Nothing was changed. | Download the file again, copy it again, try again. |
| `...: not a NAC update file` | The file isn't one of these updates. | Check that you downloaded the right file. |
| `...: not a NAC remove file` | The name of the remove file was changed. | Use the file as downloaded. A name like `nac-remove-topswipe (1).txt` doesn't work: rename it back to `nac-remove-topswipe.txt`. |
| `...: two files for appserver on the stick, neither installed` | Two versions of one app were on the stick. | Delete one of them from the stick and try again. |
| `...: bin/... belongs to topswipe, not installed` | The file would overwrite part of another app. | Ask whoever made the file. |
| `appserver: install.sh failed, plug the stick in again to retry` | The app's files are in place, but its setup step failed. | Plug the stick in again. If it keeps failing, report it with the result file. |
| `usbupdate: installed 3 (was 2)` | The USB updater updated itself. | Nothing. |
| `usbupdate: the new updater failed its self-test, kept 2` | The new updater didn't work on your NAC, so the old one is still in use. | Report it with the result file. |
| `usbupdate: the new updater is damaged, not installed` | The updater file is broken. The old one is still in use. | Download it again. |
| `usbupdate: the USB updater can't remove itself` | There is no remove file for the updater. | It can only be removed with the NAC UART Manager. |

## Nothing happened (no result file)

- **The stick is exFAT or NTFS.** The NAC didn't see it. Format it as FAT32
  (see "Before you start").
- **The stick was unplugged too soon.** Plug it in again and wait a full
  minute.
- **The file isn't in the top folder of the stick,** or it isn't called
  `nac-release-....tar.gz`, `nac-update-....tar.gz` or `nac-remove-....txt`. Some browsers unpack
  `.tar.gz` files by themselves (Safari on a Mac does). If you see a folder
  instead of the file, download it again with unpacking turned off.
- **The stick is write-protected.** The update may have happened, but the
  NAC couldn't write the result. Turn off the lock switch on the stick, if
  it has one.
- **The USB updater isn't installed on the NAC.** Ask whoever set up your
  NAC.

## Copying the logs to a USB drive

When something doesn't work, the NAC apps' logs help to find out why. You can
copy them in the car, without a computer:

1. Plug a FAT32 drive into the car and wait a few seconds.
2. Open **Connected Apps**, tap **NAC**, then **Logs**.
3. Tap **Copy logs to USB**. With more than one drive plugged in, choose one.
4. Wait for "You can remove the drive".

The logs are in a new folder under `nac-logs` on the drive. Copy them before
you switch the car off: most of them are lost when the NAC restarts.

Android Auto's directions and the NAC's own system log are only recorded when
you ask for it. To find a problem with the turns, or with Android Auto
disconnecting, switch on logging in **Navigation** under **Advanced** on the
same page, drive, then copy the logs. It works at once; Android Auto isn't
interrupted. About the last two and a half hours are kept.

Think before you share these files, and switch logging off again afterwards.
They contain the streets of your routes, and the system log can contain much
more, such as the names and addresses of phones and Wi-Fi networks. Each copy
also has the NAC's kernel and service messages and its crash reports, even with
logging off. In `info.txt`, PINs, keys and passwords in the apps' settings are
left out; the other files are copied as they are.

This needs an App service that has the **Logs** page.

## For whoever makes the files

Build the combined release with `python tools/make_usb_update.py --release 5`.
Use a release number higher than previously distributed app versions. The
builder stamps every included app with that number. Individual packages and
remove files are made with
`python tools/make_usb_update.py <app> <version>` and
`python tools/make_usb_update.py --remove <app>` (or `all`), and land in
`dist/`. How the updater works is in [USB_UPDATE_PLAN.md](../development/USB_UPDATE_PLAN.md).
The NAC keeps a log of every update in `/Data/mnt-wt/custom/update.log`.
