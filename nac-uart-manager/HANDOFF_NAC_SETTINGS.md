# Handoff: the NAC settings page

State on 2026-12-03, for the next agent. The plan and its detailed notes are
[NAC_SETTINGS_PLAN.md](NAC_SETTINGS_PLAN.md): read it first. Read
[../CLAUDE.md](../CLAUDE.md) as well, because it lists traps that cost time
before.

## What this is

A settings page for the custom apps that nac-uart-manager installs on the NAC
(Swipe volume, wireless Android Auto, and so on), shown on the NAC's own
screen.

- **The page:** `webapp-nac/` (Preact, ES5, one script).
- **Who serves it:** nac-appserver serves the page and reads and writes the
  settings (`nac_src/appserver/settings.c`).
- **How it opens:** from the bridge's web app (the other repo). Its Home
  shows a **NAC** button, which loads the page into a full-screen iframe.
- **What it shows:** each app describes its settings in
  `share/<app>/settings`, and the page draws its controls from those
  descriptions.

## Where each step stands

Steps of NAC_SETTINGS_PLAN.md ("Steps"):

| Step | What | State |
|---|---|---|
| 1 | `share/` in the USB updater and packages | done, committed |
| 2 | nac-appserver: `settings.json`, `nacpage.json`, `?nacpage=1` | done, committed, on the bench (program 8ba22ac) |
| 3 | webapp-nac page, Swipe volume drawing, packaging | done, committed, on the bench (page b96224b6…) |
| 4 | bridge web app: NAC button, transfer, iframe | done, committed **in the bridge repo** (57b4a94); not on the bridge or NAC yet |
| extra | wireless Android Auto on/off on the page (`apply=restart`) | committed (4665b52); **not built, not on the bench** |
| 5 | bench: the whole path on the NAC | to do |
| 6 | App service's own settings; the manager's Swipe volume Task reads the description; USB_UPDATES.md | to do |

## The very next thing: build and bench-test the wireless switch

Commit 4665b52 adds:
- `apply=restart` to nac-appserver: after a save, it re-runs the listed
  start.d scripts, in order, detached and queued.
- `share/aawifi/settings`, with the `WIRELESS` switch.
- The page's texts for both.

1. **Build the NAC programs** from the clean tree. The working tree has no
   changes besides the untracked `.vs/` folder:
   `python tools/build_nac.py` (it runs the tests on the build VM, then
   copies the programs to `nac_files/.../bin/` and writes
   `nac_src/manifest.json`). Commit the rebuild on its own, like 7bc445d
   ("Rebuild the NAC programs (…)"). The manager test
   `tests/test_nac_src.py::test_sources_were_rebuilt` fails until then. That
   is expected.
2. **Install over SSH** with the manager's own actions. Ad hoc copies don't
   record the app for the USB updater. A short script does it:
   ```python
   import sys; sys.path.insert(0, r"C:\GIT\Priv\Pug\dropbear\nac-uart-manager\src")
   from nac_manager.actions.appserver import InstallAppServer   # then actions.aawifi.InstallAawifi
   from nac_manager.models import JournalEntry
   from nac_manager.shell.hybrid_runner import HybridRunner
   runner = HybridRunner(None); runner.configure_ssh("192.168.100.29", 2222)
   assert runner.probe(), runner.last_error
   a = InstallAppServer(runner); a.uploader = runner
   assert not a.check()
   j = a.apply(JournalEntry(action_name=a.id)); print(j.status.value, j.error, j.after_state)
   ```
   Install both the App service (new nac-appserver and page) and wireless
   Android Auto (`InstallAawifi`, for `share/aawifi/settings`).
3. **Try it on the NAC.** Switching wireless Android Auto on or off restarts
   the Android Auto service and Bluetooth, so a connected phone or a call
   drops. Ask the user before doing it.
   - Check `/tmp/nac-custom/65-aanav.log` and `66-aawifi.log`, and
     `/tmp/nac-aawifi.state`, which says "on: MIP port served…" or
     "off: WIRELESS=0…".
   - Switch it back to what it was. On the bench it is now `WIRELESS=0`;
     `CLIENT_OFF` is 0.
4. Write the results into NAC_SETTINGS_PLAN.md, as the earlier bench
   sections do.

## Then step 5: the whole path

The bridge app with the NAC button exists only in the bridge repo, at
`C:\GIT\espidf\PSAVanCanBridgeNext_github_build` (commit 57b4a94).
- **Getting it onto the NAC:** it has to go onto the bridge first, through
  the bridge's `/update` page. The bridge repo's build writes a test zip to
  `firmware/dev/`, or the app can go up on its own with
  `POST /api/webapp`. That changes the bridge, so ask the user first.
- **Picking it up:** nac-appserver on the NAC fetches the newer app by
  itself. The running app then offers "Reload now", or the next start loads
  it.
- **What to check:** the list is in NAC_SETTINGS_PLAN.md, step 5. In short:
  the button, open, ambience colours, a Swipe volume change tried on the
  screen, Back, the bridge offline (the button stays), the page removed (no
  button), and memory over a few open and close rounds.

**Bridge repo rules** (its `GIT-RULES.md`, `RULES.md` and
`webapp/AGENTS.md`):
- Never commit, push or touch branches there; you may stage only the files
  you changed. Suggest a commit message instead.
- CRLF line endings; braces on every `if`/`for`/`while`.
- Run `npm.cmd test` in `webapp/` (129 tests), then
  `python scripts/update_webapp.py` and `--check`, so the committed
  `data/app.js` matches.
- The user has unrelated uncommitted work there (for example
  `src/Helpers/CarState.hpp`): leave it alone.

## Small follow-ups found along the way

- **The App service install summary doesn't mention the page.** Its
  `after_state` should say the page (`share/appserver/nac-page.js`) was
  copied (`src/nac_manager/actions/appserver.py`).
- **A failed install can leave `<file>.tmp.part<pid>` files on the NAC**
  (seen once after a network drop), and the manager doesn't clean them up.
  NAC code should heal itself, so this belongs in the install, not in a
  manual SSH fix.
- `tests/test_canmon.py::test_can_tab_shows_the_table` failed once in the
  full run and passed alone. It looks like a timing flake.

## How things are built and checked

| What | Where | Command |
|---|---|---|
| NAC programs (C) | `nac_src/` | tests on the build VM: `python tools/build_nac.py` (needs a clean, committed tree) |
| The page | `webapp-nac/` | `npm.cmd test` (build + 15 tests); the build also copies the page into `nac_files/.../share/appserver/` |
| Shared UI kit, vs. the bridge | `webapp-nac/src/shared/` | `npm.cmd run check-shared -- C:/GIT/espidf/PSAVanCanBridgeNext_github_build` |
| Manager | `nac-uart-manager/` | `python -m pytest -q tests` (about 2 min) |
| USB updater, on the VM | | `python tools/test_usbupdate.py` (35 cases) |
| A USB package | | `python tools/make_usb_update.py appserver N` (refuses a stale page: `tools/nac_page.py`) |

- **Commit `webapp-nac/dist/` and the `nac_files` copy of the page** after
  every page change. They are versioned, `-text` in `.gitattributes`.
- This repo commits straight to `main`, without feature branches, and
  doesn't push.

## The bench

- **NAC:** `root@192.168.100.29`, port 2222. The bridge is at
  192.168.100.15; the build VM's settings are in `config.toml` `[build]`.
- **Installed now:** App service (nac-appserver 8ba22ac and the page from
  eb40db9), Swipe volume 3, USB updater 4, turn-by-turn, and wireless
  Android Auto (manager installs).
- **No SFTP on the NAC,** so `scp` fails. Copy with
  `ssh … 'cat > /tmp/x' < file`.
- **No `pkill` or `pgrep`:** use `ps | grep`, then `kill`.
- **Screenshot:** `python -m nac_manager.screenshot -o <dir>`.
- **Driving the NAC browser,** used to test the page before the bridge app
  had a button:
  1. Save the browser's URL.
  2. Start a BusyBox `httpd` on 127.0.0.1:18399 with a CGI that appends its
     query string to a log.
  3. Load a `data:text/html;base64,…` test page over D-Bus
     (`dbus-send --system --dest=conn.brw.Browser1000000`;
     `/Browser conn.brw.IBrowser.getPageWindows`; then
     `/Browser/IWebPageWindow<id> conn.brw.IWebPageWindow.load`/`getUrl`).
     Show it with
     `com.ovip.hmi.PortalBrowserService … sltShowPortalBrowserScreen int32:0`.
  4. The test page does what the bridge app does: `GET nacpage.json`, then
     `?nacpage=1`, then an iframe with `document.write`, then `nac-open`.
     It taps through the page from outside and reports each step to the
     log, URL-encoded (grep for `iframe%20removed`).
  5. Afterwards, load the saved URL back, kill the `httpd` and delete the
     files.

  Details are in `nac_src/NAC_BROWSER.md` and the bench sections of the
  plan.
- **Rebooting, `/tmp`, D-Bus outside a login shell, and not restarting
  `AndroidAutoApp`:** see `../CLAUDE.md`.

## Contracts in brief

- **The app's settings description** (`share/<app>/settings`):
  - header lines: `title=`, `file=etc/<name>`, and
    `apply=hup <pidfile> | restart start.d/<a>.sh [...] | none`;
  - then one setting per line: `KEY bool|int|enum RANGE DEFAULT "label"`.

  The format and the API are in `nac_src/appserver/settings.h`.
- **The page and the bridge app:**
  - The bridge app posts `{type:'nac-open'|'nac-theme', theme:{fill,bright,text,dim,chip}}`.
  - The page's Back posts `'nac-close'` to its parent, or reloads when it
    has none.
  - The page talks only to `ws://127.0.0.1:18300/?api=1`.
- **QtWebKit 5.5** (the NAC browser) has no `Object.assign`, Promise, Map,
  Set, Symbol or fetch. The page's tests remove these in jsdom before
  running it.
