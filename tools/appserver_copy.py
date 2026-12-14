"""Copy the bridge's current web app to the NAC app service's folder.

    python tools/appserver_copy.py [--bridge HOST] [--nac IP] [--save DIR]

For testing by hand: nac-appserver keeps its copy itself (from the bridge
named in the NAC's start page), but this puts one in place from the PC, from
any bridge: downloads bootloader.js and the app envelope the way the NAC
browser does, checks the envelope against the transfer metadata (size and
bundleId), and writes both into /Data/mnt-wt/custom/www on the NAC. The
service replaces it at its next check if the start page names another bridge.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "manager" / "src"))

from nac_manager import appserver as asv  # noqa: E402
from nac_manager.nac_ssh import DEFAULT_HOST, NacSsh  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--bridge", help="default: [bridge] host in config.toml")
    ap.add_argument("--nac", default=DEFAULT_HOST)
    ap.add_argument("--save", help="also save both files in this local folder")
    args = ap.parse_args()

    host = args.bridge or asv.default_bridge_host(ROOT / "manager/config.toml")
    app = asv.fetch_app(host)
    print(f"bridge {host}: bootloader {len(app.bootloader)} bytes, app {len(app.bundle)} bytes, "
          f"bundle {app.bundle_id}")
    if args.save:
        out = Path(args.save)
        out.mkdir(parents=True, exist_ok=True)
        (out / "bootloader.js").write_bytes(app.bootloader)
        (out / "app-bundle.json").write_bytes(app.bundle)
    ssh = NacSsh(args.nac)
    ssh.run(f"mkdir -p {asv.WWW}")
    # The bundle first: the server serves only when both files are there.
    for path, data in ((asv.BUNDLE, app.bundle), (asv.BOOTLOADER, app.bootloader)):
        ssh.run(f"cat > {path}.new && mv {path}.new {path}", input=data)
    print(ssh.run(f"ls -l {asv.WWW}").decode().strip())
    return 0


if __name__ == "__main__":
    sys.exit(main())
