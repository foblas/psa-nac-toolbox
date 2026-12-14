"""A stand-in for nac-liveview (nac/tools/liveview/) for the PC tests: the same
protocol, on a framebuffer file. The real program is tested on the build
machine (nac/tools/liveview/test_liveview.py).

    python fake_liveview_agent.py FB_FILE PAN_FILE EVENT_FILE W H

Touch device 1 (the gestures device) is EVENT_FILE + "1".
"""

import sys
import zlib

TW, TH = 128, 48


def main() -> None:
    fb_path, pan_path, ev_path = sys.argv[1:4]
    w, h = int(sys.argv[4]), int(sys.argv[5])
    stride = w * 4
    sent = bytearray(w * h * 3)
    mask = 0xFF
    out = sys.stdout.buffer
    inp = sys.stdin.buffer

    def current() -> bytes:
        with open(pan_path) as f:
            y = int(f.read().split(",")[1])
        with open(fb_path, "rb") as f:
            f.seek(y * stride)
            raw = f.read(h * stride)
        rgb = bytearray(w * h * 3)
        rgb[0::3], rgb[1::3], rgb[2::3] = raw[2::4], raw[1::4], raw[0::4]
        return bytes(c & mask for c in rgb)

    while True:
        line = inp.readline()
        if not line:
            return
        parts = line.decode().split()
        if not parts:
            continue
        cmd = parts[0]
        if cmd == "info":
            out.write(f"INFO {w} {h} 32 {stride} {TW} {TH}\n".encode())
        elif cmd == "reset":
            sent[:] = bytes(len(sent))
            out.write(b"OK\n")
        elif cmd == "frame":
            new_mask = (0xFF << (8 - int(parts[2]))) & 0xFF
            if new_mask != mask:
                mask = new_mask
                sent[:] = bytes(len(sent))
            cur = current()
            for r in range(-(-h // TH)):
                for c in range(-(-w // TW)):
                    x0, y0 = c * TW, r * TH
                    tw, th = min(TW, w - x0), min(TH, h - y0)
                    rows = [slice((y0 + y) * w * 3 + x0 * 3, (y0 + y) * w * 3 + (x0 + tw) * 3) for y in range(th)]
                    new = b"".join(cur[s] for s in rows)
                    old = b"".join(sent[s] for s in rows)
                    if new == old:
                        continue
                    changed = sum(new[i:i + 3] != old[i:i + 3] for i in range(0, len(new), 3))
                    xor = changed * 10 < tw * th * 6
                    data = bytes(a ^ b for a, b in zip(new, old)) if xor else new
                    z = zlib.compressobj(6, zlib.DEFLATED, -15)
                    comp = z.compress(data) + z.flush()
                    out.write(f"T {c} {r} {int(xor)} {len(comp)}\n".encode() + comp)
                    for y, s in enumerate(rows):
                        sent[s] = new[y * tw * 3:(y + 1) * tw * 3]
            out.write(b"END 1 0 0\n")
        elif cmd == "touch":
            data = inp.read(int(parts[1]))
            dev = int(parts[2]) if len(parts) > 2 else 0
            with open(ev_path + ("1" if dev == 1 else ""), "ab") as f:
                f.write(data)
            out.write(b"OK\n")
        elif cmd == "quit":
            return
        else:
            out.write(b"ERR unknown request\n")
        out.flush()


if __name__ == "__main__":
    main()
