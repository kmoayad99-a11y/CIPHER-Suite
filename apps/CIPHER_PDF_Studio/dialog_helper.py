"""Isolated native Windows file/folder dialog runner (always main-thread safe)."""

import argparse
import json
import sys
import tkinter as tk
from tkinter import filedialog


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["open", "save", "folder"], required=True)
    parser.add_argument("--title", default="اختر ملف PDF")
    parser.add_argument("--default-name", default="output.pdf")
    args = parser.parse_args()

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    root = tk.Tk()
    root.withdraw()
    try:
        root.attributes("-topmost", True)
    except Exception:
        pass
    root.update()

    result: dict = {"cancelled": True, "paths": [], "path": ""}
    if args.mode == "open":
        paths = filedialog.askopenfilenames(
            parent=root,
            title=args.title,
            filetypes=[("ملفات PDF", "*.pdf"), ("جميع الملفات", "*.*")],
        )
        plist = [str(p) for p in paths] if paths else []
        result = {"cancelled": len(plist) == 0, "paths": plist}
    elif args.mode == "save":
        p = filedialog.asksaveasfilename(
            parent=root,
            title=args.title,
            initialfile=args.default_name,
            defaultextension=".pdf",
            filetypes=[("ملفات PDF", "*.pdf")],
        )
        pstr = str(p or "").strip()
        result = {"cancelled": not pstr, "path": pstr}
    elif args.mode == "folder":
        p = filedialog.askdirectory(parent=root, title=args.title)
        pstr = str(p or "").strip()
        result = {"cancelled": not pstr, "path": pstr}

    try:
        root.destroy()
    except Exception:
        pass

    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
