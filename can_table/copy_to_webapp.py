"""Copy the decoder and the table into the bridge's web app.

    python can_table/copy_to_webapp.py [--bridge PATH] [--check]

The master copies are here (can_table/decoder.js, aee2010.json). The web app
gets webapp/app/src/car/canDecoder.js (decoder.js as it is) and aee2010.js (the
table as an ES module, so webpack and node's tests import it the same way).
--check only compares, and exits 1 when the web app's copies differ.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_BRIDGE = Path(r"C:\GIT\espidf\PSAVanCanBridgeNext_github_build")
HEADER = ("// Generated from nac-uart-manager/can_table/aee2010.json by can_table/copy_to_webapp.py;\n"
          "// change it there. The AEE2010 CAN table: see that folder's README.md.\n")


def wanted() -> dict[str, str]:
    decoder = (HERE / "decoder.js").read_text(encoding="utf-8").replace("\r\n", "\n")
    decoder = decoder.replace(
        "// Table-driven CAN decoder:",
        "// Copied from nac-uart-manager/can_table/decoder.js by copy_to_webapp.py; change it there.\n"
        "// Table-driven CAN decoder:", 1)
    table = json.loads((HERE / "aee2010.json").read_text(encoding="utf-8"))
    module = HEADER + "export default " + json.dumps(table, indent=4) + ";\n"
    return {"canDecoder.js": decoder, "aee2010.js": module}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--bridge", type=Path, default=DEFAULT_BRIDGE)
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    target = args.bridge / "webapp" / "app" / "src" / "car"
    differ = []
    for name, text in wanted().items():
        path = target / name
        current = path.read_text(encoding="utf-8").replace("\r\n", "\n") if path.exists() else None
        if current == text:
            continue
        differ.append(name)
        if not args.check:
            target.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="\n")
            print("wrote", path)
    if args.check:
        print("web app copies:", "differ: " + ", ".join(differ) if differ else "up to date")
        return 1 if differ else 0
    if not differ:
        print("web app copies up to date")
    return 0


if __name__ == "__main__":
    sys.exit(main())
