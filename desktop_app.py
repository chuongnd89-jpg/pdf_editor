"""Desktop application entry point for PDF Ink Eraser."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import List


def _parse_args(argv: List[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="PDF Ink Eraser — Ứng dụng Desktop xóa chữ viết tay mực tím trên PDF"
    )
    parser.add_argument("input", nargs="?", default="", help="Đường dẫn file PDF hoặc ảnh mở sẵn.")
    return parser.parse_args(argv)


def main() -> int:
    args = _parse_args(sys.argv[1:])
    initial = str(Path(args.input).resolve()) if args.input else None
    try:
        from ui.desktop_window import run_desktop_gui

        run_desktop_gui(initial_path=initial)
        return 0
    except Exception as exc:
        try:
            import tkinter as tk
            from tkinter import messagebox

            root = tk.Tk()
            root.withdraw()
            messagebox.showerror("Lỗi khởi chạy PDF Ink Eraser", str(exc))
            root.destroy()
        except Exception:
            print(f"Lỗi khởi chạy: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
