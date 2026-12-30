"""Support `python -m meshcore_gui`; the pipx/console entry is main:main."""

from .main import main

if __name__ == "__main__":
    raise SystemExit(main())