"""What nac-manager.exe starts (built by tools/build_exe.py)."""

import sys


def run() -> None:
    try:
        from nac_manager.__main__ import main
        main()
    except Exception as e:
        # started with a double click, the window would close before anyone can read it
        if not isinstance(e, FileNotFoundError):
            import traceback
            traceback.print_exc()
        print(f"\nNAC UART Manager can't go on: {e}", file=sys.stderr)
        if len(sys.argv) == 1 and sys.stdin and sys.stdin.isatty():
            input("Press Enter to close this window.")
        sys.exit(1)


if __name__ == "__main__":
    run()
