"""GUI entry point.

Default is the modern local web gallery (webapp.py, localhost only,
opens in the browser). The old tkinter UI is kept as a fallback:
python -m photo_sorter gui --tk
"""
from pathlib import Path


def run_gui(db_path: Path, trash_dir: Path, port=8765, open_browser=True,
            restart_wait=0):
    from .webapp import run_web
    run_web(db_path, trash_dir, port=port, open_browser=open_browser,
            restart_wait=restart_wait)


def run_gui_tk(db_path: Path, trash_dir: Path):
    from .gui_tk import run_gui as _run_tk
    _run_tk(db_path, trash_dir)
