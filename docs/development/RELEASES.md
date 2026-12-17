# Making a release

Every release has the manager and the apps under one number, also when only one of them
changed. The manager's zip contains the apps, so the two always belong together, and the text
says who has to update.

| File | |
|---|---|
| `nac-manager-<number>.zip` | `nac-manager.exe` with the NAC's files in `payload/` beside it |
| `nac-release-<number>.tar.gz` | the apps, for a USB stick or the manager |
| `SHA256SUMS.txt` | checksums of both |

The number is a whole one and always goes up: the NAC refuses apps with a lower number than it has.

## Steps

1. When something under `nac/` changed: commit it, run `python tools/build_nac.py`, and commit
   the programs. GitHub can't build them, it takes them from `nac/prebuilt/`.
2. Make the files and try them on a NAC:

   ```powershell
   python tools/make_release.py 22
   ```

   They are in `dist/release-22/`, with a draft of the text in `NOTES.md`.
3. Push `main`, then the tag:

   ```powershell
   git push origin main
   ```
   ```powershell
   git tag v22
   ```
   ```powershell
   git push origin v22
   ```

4. The action [Release](../../.github/workflows/release.yml) runs the tests, makes the same
   files and leaves a **draft** under Releases, which only you can see. Edit the text, tick
   **Set as a pre-release** if it hasn't been tried in a car, and press **Publish release**.

To try the action without making a release: **Actions → Release → Run workflow**. The files
are then attached to that run.

## When it goes wrong

- **The action failed, nothing is published:** fix it, commit, and move the tag:
  `git tag -f v22`, then `git push -f origin v22`.
- **Already published:** don't move the tag. Make the next number.
- **"the NAC programs aren't built from this source":** step 1 was left out.

The manager shows the release number in its title, and with `nac-manager.exe --version`.
