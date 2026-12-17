"""Entry point: TUI or CLI mode."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from nac_manager import RELEASE, __version__
from nac_manager.config import load_config


RELAY_HELP = "WebSocket relay to a shell on the NAC, instead of a serial port (e.g. ws://192.168.4.1/ws/shell)"
SHELL_HELP = "A bare shell the NAC serves on a TCP port, instead of a serial port (e.g. 192.168.4.2:31337)"


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="nac-manager",
        description="NAC UART Manager — manage a Peugeot/Citroën NAC head unit via UART",
    )
    parser.add_argument("--version", action="version",
                        version=f"nac-manager {'release ' + RELEASE if RELEASE else __version__}")
    parser.add_argument(
        "-c", "--config",
        type=Path,
        default=Path("config.toml"),
        help="Config file path (default: config.toml)",
    )
    parser.add_argument(
        "--no-tui",
        action="store_true",
        help="Use CLI mode instead of TUI",
    )

    sub = parser.add_subparsers(dest="command")

    # CLI sub-commands for --no-tui mode
    sub.add_parser("status", help="Show connection status")

    act_list = sub.add_parser("action", help="Action management")
    act_sub = act_list.add_subparsers(dest="action_command")
    act_sub.add_parser("list", help="List available actions")

    act_run = act_sub.add_parser("run", help="Run an action")
    act_run.add_argument("action_id", help="Action ID to run")
    act_run.add_argument("params", nargs="*", help="Parameters as key=value pairs")
    act_run.add_argument("--port", help="Serial port")
    act_run.add_argument("--relay", metavar="URL", help=RELAY_HELP)
    act_run.add_argument("--shell", metavar="HOST:PORT", help=SHELL_HELP)

    act_undo = act_sub.add_parser("undo", help="Undo a journal entry")
    act_undo.add_argument("journal_id", help="Journal entry ID")
    act_undo.add_argument("--port", help="Serial port")
    act_undo.add_argument("--relay", metavar="URL", help=RELAY_HELP)
    act_undo.add_argument("--shell", metavar="HOST:PORT", help=SHELL_HELP)

    j = sub.add_parser("journal", help="Show journal entries")
    j.add_argument("--limit", type=int, default=20)
    j.add_argument("--export", action="store_true")

    ports_cmd = sub.add_parser("ports", help="List serial ports")

    relay = sub.add_parser("relay-test", help="Try a WebSocket relay step by step and log everything to a file")
    relay.add_argument("url", nargs="?", help="Relay address (default: url under [relay] in the config)")

    args = parser.parse_args()

    config = load_config(args.config if args.config.exists() else None)

    if args.no_tui or args.command:
        _cli_mode(args, config)
    else:
        _tui_mode(config)


def _tui_mode(config) -> None:
    from nac_manager.tui.app import NACManagerApp
    app = NACManagerApp(config)
    app.run()


def _cli_connect(manager, args) -> None:
    """Connect to --relay, --shell, --port or the configured serial port, or exit."""
    port = args.port or manager.config.serial.port
    shell = getattr(args, "shell", None)
    if not args.relay and not shell and not port:
        print("Error: specify --port, --relay or --shell, or set serial.port in config", file=sys.stderr)
        sys.exit(1)
    try:
        if args.relay:
            connected = manager.connect_relay(args.relay)
        elif shell:
            connected = manager.connect_tcp_shell(shell)
        else:
            connected = manager.connect(port)
    except ValueError as e:  # not a relay or shell address
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    if not connected:
        print("Connection failed", file=sys.stderr)
        sys.exit(1)


def _cli_mode(args, config) -> None:
    from nac_manager.app import NACManager
    from nac_manager.transports.serial_uart import list_serial_ports

    manager = NACManager(config)
    manager.open_journal()

    try:
        if args.command == "ports":
            for p in list_serial_ports():
                print(f"{p['device']:10s}  {p['description']}")
            return

        if args.command == "relay-test":
            from nac_manager.relay_test import run_relay_test
            sys.stdout.reconfigure(errors="replace")  # the console's bytes may not fit cp1252
            try:
                ok = run_relay_test(args.url or config.relay.url, config.relay.log_dir or ".")
            except ValueError as e:  # not a relay address
                print(f"Error: {e}", file=sys.stderr)
                ok = False
            sys.exit(0 if ok else 1)

        if args.command == "journal":
            entries = manager.journal.list_entries(limit=args.limit)
            if args.export:
                data = manager.journal.export_json()
                print(json.dumps(data, indent=2, default=str))
            else:
                import datetime
                for e in entries:
                    ts = datetime.datetime.fromtimestamp(e.timestamp).strftime("%Y-%m-%d %H:%M:%S")
                    print(f"{e.id}  {ts}  {e.action_name:20s}  {e.status.value}")
            return

        if args.command == "action":
            if args.action_command == "list":
                from nac_manager.actions.registry import list_actions
                # Force action module imports
                import nac_manager.actions.device_info  # noqa
                import nac_manager.actions.firewall  # noqa
                import nac_manager.actions.services  # noqa
                import nac_manager.actions.transfers  # noqa
                import nac_manager.actions.files  # noqa
                for a in list_actions():
                    print(f"{a['id']:25s}  {a['name']:30s}  [{a['category']}]  {a['danger']}  {a['reversibility']}")
                return

            if args.action_command == "run":
                _cli_connect(manager, args)
                manager.discover_device()

                params = {}
                for p in args.params:
                    if "=" in p:
                        k, v = p.split("=", 1)
                        params[k] = v

                entry = manager.run_action(args.action_id, **params)
                print(f"Status: {entry.status.value}")
                if entry.error:
                    print(f"Error: {entry.error}")
                if entry.after_state:
                    print(json.dumps(entry.after_state, indent=2, default=str))
                manager.disconnect()
                return

            if args.action_command == "undo":
                _cli_connect(manager, args)
                result = manager.undo_action(args.journal_id)
                if result:
                    print(f"Undo: {result.status.value}")
                    if result.error:
                        print(f"Error: {result.error}")
                manager.disconnect()
                return

        if args.command == "status":
            print(f"Config: {args.config}")
            print(f"Serial port: {config.serial.port or '(not set)'}")
            print(f"Journal: {config.journal.path}")
            entries = manager.journal.list_entries(limit=5)
            print(f"Recent entries: {len(entries)}")
            return

        # Default: show help
        print("Use --no-tui with a subcommand, or run without --no-tui for TUI mode.")
        print("Subcommands: status, ports, relay-test, action list, action run, journal")

    finally:
        manager.close_journal()


if __name__ == "__main__":
    main()
