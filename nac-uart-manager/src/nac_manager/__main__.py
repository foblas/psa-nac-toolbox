"""Entry point: TUI or CLI mode."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from nac_manager.config import load_config


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="nac-manager",
        description="NAC UART Manager — manage a Peugeot/Citroën NAC head unit via UART",
    )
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

    act_undo = act_sub.add_parser("undo", help="Undo a journal entry")
    act_undo.add_argument("journal_id", help="Journal entry ID")
    act_undo.add_argument("--port", help="Serial port")

    j = sub.add_parser("journal", help="Show journal entries")
    j.add_argument("--limit", type=int, default=20)
    j.add_argument("--export", action="store_true")

    ports_cmd = sub.add_parser("ports", help="List serial ports")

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
                port = getattr(args, "port", None) or config.serial.port
                if not port:
                    print("Error: specify --port or set serial.port in config", file=sys.stderr)
                    sys.exit(1)
                if not manager.connect(port):
                    print("Connection failed", file=sys.stderr)
                    sys.exit(1)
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
                port = getattr(args, "port", None) or config.serial.port
                if not port:
                    print("Error: specify --port", file=sys.stderr)
                    sys.exit(1)
                if not manager.connect(port):
                    print("Connection failed", file=sys.stderr)
                    sys.exit(1)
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
        print("Subcommands: status, ports, action list, action run, journal")

    finally:
        manager.close_journal()


if __name__ == "__main__":
    main()
