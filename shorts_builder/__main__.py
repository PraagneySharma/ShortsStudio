"""Allow launching with `py -3.13 -m shorts_builder`.

`py -3.13 -m shorts_builder daily ...` runs the daily autopilot instead of the window.
"""
import sys


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "daily":
        from shorts_builder.workflows.daily import main as daily
        sys.exit(daily(sys.argv[2:]))
    from shorts_builder.ui.app import main as window
    window()


if __name__ == "__main__":
    main()
