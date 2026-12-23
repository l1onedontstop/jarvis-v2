#!/usr/bin/env python3
"""Read-only Windows UI Automation probe for jarvis-v2.

Examples:
  python scripts/uia_probe.py windows                 # list visible top-level windows
  python scripts/uia_probe.py probe                   # probe the foreground window
  python scripts/uia_probe.py probe --app notepad      # probe by exe name
  python scripts/uia_probe.py probe --title 记事本      # probe by title substring
  python scripts/uia_probe.py probe --fg --annotate    # screenshot + numbered badges + table

Nothing here clicks, types or moves the mouse. Screenshots are only saved
when --annotate is given.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_ROOT, "src", "speech"))


def _emit(obj) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def cmd_windows(args) -> int:
    import uia_tree

    wins = uia_tree.list_windows()
    if args.json:
        _emit({"ok": True, "windows": wins})
        return 0
    for w in wins:
        mark = "*" if w.get("foreground") else " "
        print(f"{mark} hwnd={w['hwnd']} pid={w['pid']:<6} exe={w['exe'] or '?':<22} "
              f"rect={w['rect']} title={w['title']}")
    return 0


def cmd_probe(args) -> int:
    import uia_tree

    try:
        res = uia_tree.probe(
            hwnd=args.hwnd,
            pid=args.pid,
            app=args.app,
            title=args.title,
            max_nodes=args.max_nodes,
            max_depth=args.max_depth,
            budget_s=args.budget,
            max_elements=args.max_elements,
        )
    except Exception as e:  # noqa: BLE001
        _emit({"ok": False, "error": f"{type(e).__name__}: {e}"})
        return 1

    win = res["window"]
    elements = res["elements"]
    stats = res["stats"]
    out = {
        "ok": True,
        "window": win,
        "stats": stats,
        "elements": elements,
    }

    annotate_paths = None
    if args.annotate:
        from visual_annotate import annotate_screen_to_files

        annotate_paths = annotate_screen_to_files(
            args.out_dir or os.path.join(_ROOT, "data", "annotated"),
            uia_tree.elements_to_annotate(elements),
            zoom=not args.no_zoom,
        )
        out["annotated_image"] = annotate_paths[0]
        out["annotated_table"] = annotate_paths[1]

    if args.json:
        _emit(out)
    else:
        print(f"[窗口] hwnd={win.get('hwnd')} exe={win.get('exe')} pid={win.get('pid')} "
              f"class={win.get('class_name')} title={win.get('title')}")
        print(f"[统计] nodes={stats['nodes_visited']} raw={stats['raw_controls']} "
              f"kept={stats['kept_elements']} truncated={stats['truncated']} "
              f"elapsed={stats['elapsed_ms']}ms roles={stats['role_counts']}")
        if annotate_paths:
            print(f"[标注图] {annotate_paths[0]}")
            print(f"[坐标表] {annotate_paths[1]}")
            print(annotate_paths[2])
        else:
            print(uia_tree.format_elements_table(elements))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Read-only UIA probe")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("windows", help="list visible top-level windows")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_windows)

    p = sub.add_parser("probe", help="probe one window's control tree")
    p.add_argument("--fg", action="store_true", help="foreground window (default)")
    p.add_argument("--hwnd", type=int, default=0)
    p.add_argument("--pid", type=int, default=0)
    p.add_argument("--app", default="", help="exe name without .exe, e.g. notepad")
    p.add_argument("--title", default="", help="title substring")
    p.add_argument("--max-nodes", type=int, default=500)
    p.add_argument("--max-depth", type=int, default=10)
    p.add_argument("--budget", type=float, default=1.5, help="seconds for tree walk")
    p.add_argument("--max-elements", type=int, default=80)
    p.add_argument("--annotate", action="store_true", help="save annotated screenshot + table")
    p.add_argument("--out-dir", default="")
    p.add_argument("--no-zoom", action="store_true")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_probe)

    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
