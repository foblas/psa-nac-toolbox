"""End-to-end check: change the bridge's car state, see what reaches the NAC.

    python tools/bridge_e2e.py [--bridge HOST] [--nac HOST] [--port 2222]
                               [--set Field=value ...] [--baseline 6] [--after 6]

Streams the NAC's copy of the VUC link (nac-vucspy over SSH, as the VUC tab)
and the bridge's monitor (destination/outgoing) at the same time; after a
baseline it POSTs the car-state changes (default: ExternalTemperature and
FuelLevel), waits, prints the CAN IDs that changed at the bridge and whether
and how fast the NAC got each change, then puts the old values back.
Needs nac-vucspy on the NAC (the VUC tab copies it there on first use).
"""

from __future__ import annotations

import argparse
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "manager" / "src"))

from nac_manager import bridge, canmon  # noqa: E402
from nac_manager.nac_ssh import NacSsh  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--bridge", default="192.168.100.15")
    ap.add_argument("--nac", default="192.168.100.29")
    ap.add_argument("--port", type=int, default=2222)
    ap.add_argument("--set", action="append", default=[], metavar="FIELD=VALUE")
    ap.add_argument("--baseline", type=float, default=6.0)
    ap.add_argument("--after", type=float, default=6.0)
    args = ap.parse_args(argv)
    changes = dict(s.split("=", 1) for s in args.set) or {"ExternalTemperature": "60", "FuelLevel": "50"}
    changes = {k: int(v) for k, v in changes.items()}

    table = canmon.spy_monitor()
    link = canmon.LinkCompare(table)
    proc = NacSsh(args.nac, args.port).popen(canmon.STREAM_COMMAND)

    def read_nac() -> None:
        assert proc.stdout is not None
        for raw in proc.stdout:
            table.feed_line(raw.decode("ascii", "replace"), time.time())

    threading.Thread(target=read_nac, daemon=True).start()
    mon = bridge.BridgeMonitor(args.bridge, lambda f, t: link.bridge_frame(f.can_id, f.data, t))
    mon.start()
    before = {}
    try:
        time.sleep(args.baseline)
        state = bridge.get_carstate(args.bridge)
        before = {k: state.get(k) for k in changes}
        mark = time.time()
        _, seq = link.deliveries_since(0)
        print(f"baseline: bridge {len(link.bridge.ids)} IDs, NAC {len(table.ids)} IDs; setting {changes} "
              f"(was {before})")
        bridge.set_carstate(args.bridge, changes)
        time.sleep(args.after)
        link.sweep(time.time() + canmon.DELIVERY_TIMEOUT_S)  # finish what's still waiting
        done, _ = link.deliveries_since(seq)
        print(f"{len(done)} changes sent by the bridge after the change:")
        for d in done:
            got = (f"NAC got it after {d.latency_ms:.0f} ms" if d.latency_ms is not None
                   else "NOT received by the NAC")
            print(f"  {d.wall - mark:6.2f}s  {d.can_id:03X}  {canmon.fmt_data(d.old)}  ->  "
                  f"{canmon.fmt_data(d.new)}   {got}")
        print("per ID:")
        for r in link.rows():
            if r.delivered or r.missed or r.status in ("not at NAC", "NAC only"):
                print(f"  {r.can_id:03X}  {r.status:10s} {r.forwarding:13s} delivered {r.delivered} missed {r.missed}")
    finally:
        if before:
            bridge.set_carstate(args.bridge, {k: v for k, v in before.items() if v is not None})
        mon.stop()
        proc.terminate()
    return 0


if __name__ == "__main__":
    sys.exit(main())
