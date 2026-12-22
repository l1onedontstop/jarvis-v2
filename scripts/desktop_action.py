#!/usr/bin/env python3
"""Desktop action helper CLI (used by Claude Code through Bash).

Examples:
  python scripts/desktop_action.py annotate                 # 截图 + 编号/坐标尺，输出路径
  python scripts/desktop_action.py click --nx 500 --ny 500  # 点击归一化坐标(0-1000)，自动前后截图复核
  python scripts/desktop_action.py press --keys "ctrl+s"
  python scripts/desktop_action.py type --text "你好"
  python scripts/desktop_action.py open --target "notepad"
  python scripts/desktop_action.py scroll --dy 300

Prints a single JSON line with the result. When invoked inside a Jarvis voice
turn (env JARVIS_TURN_ID / JARVIS_VOICE_COMMAND), successful actions are recorded
so Jarvis can learn click memories and multi-step sequences afterwards.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_ROOT, "src", "speech"))

import action_runtime as rt  # noqa: E402
from safety_guard import verify_visible_change  # noqa: E402


def _emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _step_index(turn_id: str) -> int:
    rec = rt.load_turn_record(turn_id) or {}
    return len(rec.get("steps") or [])


def _record(turn_id: str, command: str, act: dict, frame_path: str = "",
            verified=None) -> None:
    if not turn_id:
        return
    elapsed = 400.0
    rec = rt.load_turn_record(turn_id)
    if rec and rec.get("steps"):
        last_at = rec["steps"][-1].get("at")
        if last_at:
            elapsed = max(50.0, (time.time() - float(last_at)) * 1000.0)
    rt.append_turn_step(turn_id, command, act, frame_path=frame_path,
                        verified=verified, elapsed_ms=elapsed)


def cmd_click(args) -> dict:
    if args.nx is None or args.ny is None:
        return {"ok": False, "error": "click requires --nx and --ny (0-1000 normalized coordinates)"}
    nx, ny = float(args.nx), float(args.ny)
    if not (0 <= nx <= 1000 and 0 <= ny <= 1000):
        return {"ok": False, "error": "coordinates must be within 0-1000"}
    action = args.action
    turn_id, command = rt.read_turn_context_from_env()
    before = rt.capture_screen_rgb()
    if before is None:
        return {"ok": False, "error": "screen capture unavailable"}
    h, w = before.shape[:2]
    px, py = rt.normalized_to_px(nx, ny, w, h)
    frame_path = ""
    if turn_id:
        frame_path = os.path.join(rt.FRAMES_DIR, f"{turn_id}_{_step_index(turn_id)}.png")
        rt.save_frame_png(before, frame_path)
    res = rt.execute_act({"action": action, "x": nx, "y": ny}, before.shape)
    if not res.get("ok"):
        return {"ok": False, "error": res.get("error", "action failed"), "nx": nx, "ny": ny}
    time.sleep(0.28)
    after = rt.capture_screen_rgb()
    bbox = (px - 110, py - 80, px + 110, py + 80)
    check = verify_visible_change(before, after, bbox=bbox)
    _record(turn_id, command, {"action": action, "x": nx, "y": ny}, frame_path, verified=check["changed"])
    return {
        "ok": True, "action": action, "nx": nx, "ny": ny, "px": px, "py": py,
        "verified": check["changed"], "mae": check["mae"], "changed_ratio": check["changed_ratio"],
    }


def cmd_press(args) -> dict:
    turn_id, command = rt.read_turn_context_from_env()
    res = rt.execute_act({"action": "press", "text": args.keys})
    if res.get("ok"):
        _record(turn_id, command, {"action": "press", "text": args.keys})
    return {"ok": bool(res.get("ok")), "action": "press", "keys": args.keys,
            **({"error": res.get("error")} if not res.get("ok") else {})}


def cmd_type(args) -> dict:
    turn_id, command = rt.read_turn_context_from_env()
    res = rt.execute_act({"action": "type", "text": args.text})
    if res.get("ok"):
        _record(turn_id, command, {"action": "type", "text": args.text})
    return {"ok": bool(res.get("ok")), "action": "type"}


def cmd_open(args) -> dict:
    turn_id, command = rt.read_turn_context_from_env()
    res = rt.execute_act({"action": "open", "text": args.target})
    if res.get("ok"):
        _record(turn_id, command, {"action": "open", "text": args.target})
    return {"ok": bool(res.get("ok")), "action": "open", "target": args.target}


def cmd_scroll(args) -> dict:
    turn_id, command = rt.read_turn_context_from_env()
    res = rt.execute_act({"action": "scroll", "dy": int(args.dy)})
    if res.get("ok"):
        _record(turn_id, command, {"action": "scroll", "dy": int(args.dy)})
    return {"ok": bool(res.get("ok")), "action": "scroll", "dy": int(args.dy)}


def cmd_annotate(args) -> dict:
    from visual_annotate import annotate_screen_to_files
    elements = []
    if args.elements_json:
        raw = args.elements_json
        if os.path.isfile(raw):
            with open(raw, "r", encoding="utf-8") as f:
                elements = json.load(f)
        else:
            elements = json.loads(raw)
    out_dir = args.out_dir or os.path.join(_ROOT, "data", "annotated")
    img_out, txt_out, text = annotate_screen_to_files(out_dir, elements, image_path=args.image, zoom=not args.no_zoom)
    return {"ok": True, "image": img_out, "table": txt_out, "text": text}


def main(argv=None):
    ap = argparse.ArgumentParser(description="Jarvis desktop action helper")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("click")
    p.add_argument("--nx", type=float)
    p.add_argument("--ny", type=float)
    p.add_argument("--action", default="click", choices=["click", "double_click", "right_click"])
    p.add_argument("--verify", action="store_true")
    p.set_defaults(fn=cmd_click)

    p = sub.add_parser("press"); p.add_argument("--keys", required=True); p.set_defaults(fn=cmd_press)
    p = sub.add_parser("type"); p.add_argument("--text", required=True); p.set_defaults(fn=cmd_type)
    p = sub.add_parser("open"); p.add_argument("--target", required=True); p.set_defaults(fn=cmd_open)
    p = sub.add_parser("scroll"); p.add_argument("--dy", type=int, required=True); p.set_defaults(fn=cmd_scroll)

    p = sub.add_parser("annotate")
    p.add_argument("--elements-json", default="")
    p.add_argument("--image", default=None)
    p.add_argument("--out-dir", default="")
    p.add_argument("--no-zoom", action="store_true")
    p.set_defaults(fn=cmd_annotate)

    args = ap.parse_args(argv)
    try:
        out = args.fn(args)
    except Exception as e:  # noqa: BLE001
        out = {"ok": False, "error": str(e)}
    _emit(out)
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
