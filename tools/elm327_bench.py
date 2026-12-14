"""Exercise the NAC's ELM327 bench WebSocket through a local SSH forward."""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "manager/src"), str(ROOT / "nac")]

from nac_manager.bridge import WebSocket
from nac_manager.elm327 import REQUEST_TIMEOUT, exchange


def request(ws: WebSocket, command: str) -> str | dict:
    return exchange(ws, command, lambda state: print(state, flush=True))


def show(reply: str | dict) -> None:
    if isinstance(reply, str):
        print(reply)
        return
    if "devices" in reply:
        for device in reply["devices"]:
            paired = "paired" if device["paired"] else "new"
            service = "SPP advertised" if device["spp"] else "SPP unconfirmed"
            print(f'{device["address"]}  {device["name"]}  ({paired}, {service})')
        if not reply["devices"]:
            print("No Bluetooth devices found.")
    else:
        print(" ".join(str(reply.get(field, "")) for field in ("state", "address", "message")).strip())


def select(ws: WebSocket, address: str, operation: str = "connect") -> int:
    reply = request(ws, f"{operation} {address}")
    while isinstance(reply, dict) and reply.get("state") == "pin-required":
        show(reply)
        reply = request(ws, "pin " + getpass.getpass("Bluetooth PIN: "))
    show(reply)
    if not isinstance(reply, dict) or reply.get("state") != "ready":
        return 1
    for command in ("ATI", "ATRV"):
        response = request(ws, command)
        print(f"{command} -> {response}")
        if not isinstance(response, str) or response.startswith("ERR"):
            return 1
    return 0


def manage(ws: WebSocket) -> None:
    print("Commands: list, scan, connect ADDRESS, pair ADDRESS, status, ATI, ATRV, disconnect, quit")
    print("Diagnostic commands are ecu TX RX, read DID, 10C0, zone XX, and 1081")
    show(request(ws, "list"))
    while True:
        try:
            command = input("elm327> ").strip()
        except EOFError:
            return
        if command in ("quit", "exit"):
            return
        if command.startswith("connect "):
            select(ws, command[8:].strip())
        elif command.startswith("pair "):
            select(ws, command[5:].strip(), "pair")
        elif command.startswith("ecu ") and len(command.split()) == 3:
            _, tx, rx = command.split()
            show(request(ws, f">{tx}:{rx}"))
        elif command.startswith("read ") and len(command.split()) == 2:
            _, did = command.split()
            show(request(ws, f"22{did}"))
        elif command.startswith("zone ") and len(command.split()) == 2:
            _, zone = command.split()
            show(request(ws, f"21{zone}"))
        elif command in ("list", "scan", "status", "ATI", "ATRV", "disconnect", "10C0", "1081"):
            show(request(ws, command))
        elif command:
            print("Use list, scan, connect ADDRESS, pair ADDRESS, status, ATI, ATRV, ecu TX RX, read DID, 10C0, zone XX, 1081, disconnect, or quit.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=18301, help="local SSH-forwarded port")
    parser.add_argument("--expect-disconnected", action="store_true",
                        help="pass if the adapter cannot connect")
    parser.add_argument("command", nargs="?", choices=("probe", "manage", "list", "scan", "connect", "pair"),
                        default="probe")
    parser.add_argument("address", nargs="?", help="Bluetooth address for connect or pair")
    args = parser.parse_args()
    if (args.command in ("connect", "pair")) != bool(args.address):
        parser.error("provide a Bluetooth address with connect or pair")
    if args.expect_disconnected and args.command != "probe":
        parser.error("--expect-disconnected applies only to probe")
    try:
        ws = WebSocket("127.0.0.1", "/elm327", args.port, timeout=REQUEST_TIMEOUT, origin="null")
        try:
            if args.command == "manage":
                manage(ws)
                return 0
            if args.command in ("connect", "pair"):
                return select(ws, args.address, args.command)
            if args.command != "probe":
                reply = request(ws, args.command)
                show(reply)
                return 0 if isinstance(reply, dict) and reply.get("state") != "error" else 1
            for command in ("connect", "ATI", "ATRV"):
                reply = request(ws, command)
                print(f"{command} -> {reply}")
                if args.expect_disconnected:
                    return 0 if reply == "ERR Bluetooth connection failed" else 1
                if not isinstance(reply, str) or reply.startswith("ERR"):
                    return 1
        finally:
            ws.close()
    except (OSError, ValueError) as exc:
        print(exc)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
