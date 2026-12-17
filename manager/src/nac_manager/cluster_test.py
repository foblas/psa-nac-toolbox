"""Send a custom title to the instrument cluster (MATT), for testing.

nac-clustertest (nac/tools/clustertest/, copied to /Data/mnt-wt/custom/bin when
missing or a different build) sends one 0x328 media frame with the text given,
with the signal numbers of the NAC's firmware or at a chosen offset, using the same frame the appserver's Android Auto
track does (see docs/research/SENSOR_INJECT_44.md). A text that shows on the cluster
here will show from the appserver too, so it is a quick way to test the cluster
export on a firmware, or to find a new firmware's offset by trial.
"""

from __future__ import annotations

import hashlib
import shlex

from nac_manager import remote_files
from nac_manager.nac_ssh import NacSsh

BIN = "/Data/mnt-wt/custom/bin/nac-clustertest"


class ClusterTestError(Exception):
    pass


def ensure_agent(ssh: NacSsh) -> None:
    """Copy nac-clustertest to the NAC if it is missing or a different build."""
    try:
        data = remote_files.read(BIN)
    except OSError as e:
        raise ClusterTestError(
            "nac-clustertest is not built yet - run tools/build_nac.py (it builds "
            "and installs the NAC programs), then try again") from e
    want = hashlib.sha256(data).hexdigest()
    path = shlex.quote(BIN)
    check = f"sha256sum {path} 2>/dev/null || true"  # missing: no hash, not an error
    if want in ssh.run(check).decode(errors="replace"):
        return
    part = shlex.quote(BIN + ".part")
    ssh.run(f"mkdir -p {shlex.quote(BIN.rsplit('/', 1)[0])} && cat > {part} && chmod 755 {part} "
            f"&& [ \"$(sha256sum {part} | cut -c1-64)\" = {want} ] && mv -f {part} {path}", input=data)
    if want not in ssh.run(check).decode(errors="replace"):
        raise ClusterTestError(f"copying {BIN} to the NAC failed")


def inject(ssh: NacSsh, offset: int | None, text: str, artist: str = "") -> str:
    """Send one media frame with *text* (the title) and *artist* at *offset* (None: the
    numbers nac-appserver has for the firmware), as
    "Title - Artist"; return nac-clustertest's output line. The tool exits non-zero
    when the frame is rejected, so "|| true" keeps that from raising - the printed
    line (ACCEPTED, or FAILED: why) is the result."""
    ensure_agent(ssh)
    cmd = (f"{shlex.quote(BIN)} {'' if offset is None else f'--offset {int(offset)} '}--text {shlex.quote(text)} "
           f"--artist {shlex.quote(artist)} 2>&1 || true")
    return ssh.run(cmd).decode(errors="replace").strip()
