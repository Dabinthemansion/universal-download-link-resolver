"""Allow ``python -m vikingfile_resolver`` to start the app."""

from .ui import run

if __name__ == "__main__":
    raise SystemExit(run())
