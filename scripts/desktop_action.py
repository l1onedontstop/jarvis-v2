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

def _rt():
    """Lazy import: numpy/PIL 只在真正需要截屏/键鼠时加载（UIA 批量/写值路径更快）."""
    import action_runtime
    return action_runtime


def _verify_change(before, after, bbox):
    from safety_guard import verify_visible_change
    return verify_visible_change(before, after, bbox=bbox)


_REF_ERROR_HINTS = {
    "no_observation": "还没有控件观察记录：先运行 desktop_action.py see",
    "stale_observation": "控件观察已超过时限（默认 15 秒）：先重新运行 see 再操作",
    "unknown_element": "编号不在最近一次控件表里：先重新运行 see",
    "disabled_element": "该控件当前不可用（disabled）：不要操作它",
    "window_gone": "目标窗口已关闭、最小化或换了进程：重新 see 或询问用户",
    "element_not_found": "该控件在最新界面里找不到了（界面可能已变化）：重新 see，不要重试同一步",
    "point_not_on_target": "目标控件被其他窗口遮挡或已移动：重新 see，不要盲点",
}


def _emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _step_index(turn_id: str) -> int:
    rt = _rt()
    rec = rt.load_turn_record(turn_id) or {}
    return len(rec.get("steps") or [])


def _record(turn_id: str, command: str, act: dict, frame_path: str = "",
            verified=None) -> None:
    if not turn_id:
        return
    rt = _rt()
    elapsed = 400.0
    rec = rt.load_turn_record(turn_id)
    if rec and rec.get("steps"):
        last_at = rec["steps"][-1].get("at")
        if last_at:
            elapsed = max(50.0, (time.time() - float(last_at)) * 1000.0)
    rt.append_turn_step(turn_id, command, act, frame_path=frame_path,
                        verified=verified, elapsed_ms=elapsed)


def _takeover_error():
    """If the user took over (physical input / stop) during this turn, refuse to act."""
    turn_id = os.environ.get("JARVIS_TURN_ID", "").strip()
    if not turn_id:
        return None
    try:
        from input_guard import stop_reason_for_turn

        reason = stop_reason_for_turn(turn_id)
    except Exception:
        reason = None
    if reason:
        return {
            "ok": False, "error": "user_takeover", "reason": reason,
            "hint": "用户已接管键鼠或已停止当前任务：立即停止，不要再执行任何桌面操作",
        }
    return None


def _ref_error(code: str, element=None, **extra) -> dict:
    out = {"ok": False, "error": code}
    if code in _REF_ERROR_HINTS:
        out["hint"] = _REF_ERROR_HINTS[code]
    if element is not None:
        out["element"] = element
    out.update(extra)
    return out


def _load_ref(args):
    """Resolve args.ref against the latest observation; returns (obs, el, err_dict)."""
    import uia_session

    obs = uia_session.load_observation()
    el, err = uia_session.resolve_ref(obs, args.ref)
    if err:
        return None, None, _ref_error(err, uia_session.element_summary(el) if el else None)
    summary = uia_session.element_summary(el)
    risk = uia_session.confirmation_error(el)
    if risk:
        return None, None, _ref_error("needs_confirmation", summary, detail=risk,
                                      hint="该控件名称属于高风险操作，需要用户明确确认后才能操作")
    if not uia_session.window_alive(obs.get("hwnd") or 0, obs.get("pid") or None):
        return None, None, _ref_error("window_gone", summary)
    return obs, el, None


def cmd_see(args) -> dict:
    """Read-only UIA observation: control table + annotated screenshot."""
    import uia_tree
    import uia_session
    rt = _rt()

    try:
        res = uia_tree.probe(
            hwnd=args.hwnd or None,
            pid=args.pid or None,
            app=args.app or None,
            title=args.title or None,
            max_nodes=args.max_nodes,
            max_depth=args.max_depth,
            budget_s=args.budget,
            max_elements=args.max_elements,
        )
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}
    elements = res["elements"]
    obs = uia_session.build_observation(res)
    try:
        uia_session.save_observation(obs)
    except Exception as e:  # noqa: BLE001
        print(f"[see] 保存观察失败（忽略）: {e}", file=sys.stderr)
    win = res.get("window") or {}
    out = {
        "ok": True,
        "window": {k: win.get(k) for k in ("hwnd", "pid", "exe", "title", "class_name", "rect")},
        "stats": res.get("stats"),
        "elements": [uia_session.element_summary(e) for e in elements],
        "elements_text": uia_tree.format_elements_table(elements),
        "texts": list(res.get("texts") or []),
        "max_age_s": uia_session._max_age(),
    }
    before = rt.capture_screen_rgb()
    if before is not None:
        try:
            from PIL import Image
            from visual_annotate import annotate

            img = Image.fromarray(before, "RGB")
            ann, text = annotate(img, uia_tree.elements_to_annotate(elements), zoom=not args.no_zoom)
            out_dir = args.out_dir or os.path.join(_ROOT, "data", "annotated")
            os.makedirs(out_dir, exist_ok=True)
            stamp = str(time.time_ns())
            image_path = os.path.join(out_dir, f"see_{stamp}.png")
            txt_path = os.path.join(out_dir, f"see_{stamp}.txt")
            ann.save(image_path)
            with open(txt_path, "w", encoding="utf-8") as f:
                f.write(text + "\n")
            out["image"] = image_path
            out["table_file"] = txt_path
        except Exception as e:  # noqa: BLE001
            out["annotate_error"] = f"{type(e).__name__}: {e}"
    out["hint"] = (
        "先用 Read 看 image 标注图；再用 click --ref N / type --ref N --text ... 操作；"
        "编号在 max_age_s 秒内有效，过期或被遮挡就重新 see；不要重复执行结果不明的动作"
    )
    return out


def _click_ref(args) -> dict:
    """Click a numbered control from the latest ``see`` observation."""
    import uia_actions
    import uia_session
    rt = _rt()

    obs, el, err = _load_ref(args)
    if err:
        return err
    summary = uia_session.element_summary(el)
    before = rt.capture_screen_rgb()
    if before is None:
        return _ref_error("screen_unavailable", summary)
    h, w = before.shape[:2]
    cx, cy = uia_session.element_center(el)
    nx, ny = round(cx * 1000.0 / w), round(cy * 1000.0 / h)
    turn_id, command = rt.read_turn_context_from_env()
    frame_path = ""
    if turn_id:
        frame_path = os.path.join(rt.FRAMES_DIR, f"{turn_id}_{_step_index(turn_id)}.png")
        rt.save_frame_png(before, frame_path)
    action = args.action
    if action == "click":
        res = uia_actions.invoke_ref(obs, args.ref)
        if res.get("ok"):
            method = res.get("method") or "uia"
            time.sleep(0.18)
            after = rt.capture_screen_rgb()
            if after is None:
                after = before
            x0, y0, x1, y1 = el["rect"]
            bbox = (x0 - 12, y0 - 12, x1 + 12, y1 + 12)
            check = _verify_change(before, after, bbox)
            verified = bool(check["changed"])
            _record(turn_id, command, {"action": action, "x": nx, "y": ny}, frame_path, verified=verified)
            # 元素签名记忆（第 5 层）：把这句口令 → 这个控件 记住，下次同类口令本地秒回
            if turn_id and command and action == "click" and str(method).startswith("uia."):
                try:
                    from element_memory import default_memory
                    default_memory().remember(command, obs, el)
                except Exception:
                    pass
            return {
                "ok": True, "action": action, "ref": summary["index"], "method": method,
                "dispatched": True, "verified": verified, "mae": check["mae"],
                "changed_ratio": check["changed_ratio"], "px": [cx, cy], "nx": nx, "ny": ny,
                "element": summary,
                "note": "dispatched; check verified or run see again before claiming success",
            }
        if res.get("error") != "no_uia_pattern":
            code = str(res.get("error") or "pattern_failed")
            base = code.split(":", 1)[0]
            return _ref_error(base, summary, detail=code)

    # Coordinate fallback (controls without a UIA pattern, or double/right click).
    blocked = _takeover_error()
    if blocked:
        return blocked
    if not uia_session.point_hits_target(obs.get("pid") or 0, cx, cy):
        return _ref_error("point_not_on_target", summary, px=[cx, cy])
    res = rt.execute_act({"action": action, "x": nx, "y": ny}, before.shape)
    if not res.get("ok"):
        return {"ok": False, "error": res.get("error", "action failed"), "element": summary}
    time.sleep(0.28)
    after = rt.capture_screen_rgb()
    if after is not None:
        bbox = (cx - 110, cy - 80, cx + 110, cy + 80)
        check = _verify_change(before, after, bbox)
    else:
        check = {"changed": False, "mae": 0.0, "changed_ratio": 0.0}
    _record(turn_id, command, {"action": action, "x": nx, "y": ny}, frame_path, verified=check["changed"])
    return {
        "ok": True, "action": action, "ref": summary["index"], "method": "coordinate_fallback",
        "dispatched": True, "verified": bool(check["changed"]), "mae": check["mae"],
        "changed_ratio": check["changed_ratio"], "px": [cx, cy], "nx": nx, "ny": ny,
        "element": summary,
        "note": "dispatched; check verified or run see again before claiming success",
    }


def _click_refs(args) -> dict:
    """Batch-click several numbered controls from one ``see`` (UIA patterns only).

    Fail-closed: the first step that fails stops the batch; no coordinate fallback
    and no retry of already-dispatched steps.
    """
    import uia_actions
    import uia_session

    try:
        refs = uia_session.parse_ref_list(args.refs)
    except ValueError as exc:
        return {"ok": False, "error": str(exc), "hint": "用法：click --refs \"3,5,8\"（最多 12 个编号）"}
    results = []
    for i, n in enumerate(refs):
        if i > 0:
            time.sleep(0.15)
        blocked = _takeover_error()
        if blocked:
            return {**blocked, "step": i + 1, "ref": n, "done": results}
        obs = uia_session.load_observation()
        el, err = uia_session.resolve_ref(obs, n)
        if err:
            base = _ref_error(err, uia_session.element_summary(el) if el else None)
            return {**base, "step": i + 1, "ref": n, "done": results}
        summary = uia_session.element_summary(el)
        risk = uia_session.confirmation_error(el)
        if risk:
            base = _ref_error("needs_confirmation", summary, detail=risk,
                              hint="该控件名称属于高风险操作，需要用户明确确认后才能操作")
            return {**base, "step": i + 1, "ref": n, "done": results}
        if not uia_session.window_alive(obs.get("hwnd") or 0, obs.get("pid") or None):
            return {**_ref_error("window_gone", summary), "step": i + 1, "ref": n, "done": results}
        res = uia_actions.invoke_ref(obs, n)
        if not res.get("ok"):
            code = str(res.get("error") or "pattern_failed")
            base_code = code.split(":", 1)[0]
            extra = {}
            if base_code == "no_uia_pattern":
                extra["hint"] = "该控件没有 UIA 模式；改用单次 click --ref N（会走坐标回退）"
            elif base_code in _REF_ERROR_HINTS:
                extra["hint"] = _REF_ERROR_HINTS[base_code]
            return {"ok": False, "error": base_code, "detail": code, "step": i + 1, "ref": n,
                    "element": summary, "done": results, **extra}
        results.append({"ref": n, "method": res.get("method"), "element": summary})
    return {
        "ok": True, "action": "click", "refs": refs, "count": len(results), "steps": results,
        "dispatched": True, "verified": None,
        "note": "all steps dispatched via UIA patterns; run see again only if you need the resulting screen",
    }


def _type_ref(args) -> dict:
    """Write text into a numbered control (ValuePattern first, then click+type)."""
    import uia_actions
    import uia_session

    obs, el, err = _load_ref(args)
    if err:
        return err
    summary = uia_session.element_summary(el)
    cx, cy = uia_session.element_center(el)

    if not el.get("password"):
        res = uia_actions.set_value_ref(obs, args.ref, args.text)
        if res.get("ok"):
            # ValuePattern 写入并回读校验（verified True/False）；无需截屏，省 ~0.3s
            return {
                "ok": True, "action": "type", "ref": summary["index"], "method": "uia.value",
                "dispatched": True, "verified": res.get("verified"), "element": summary,
                "note": "dispatched; check verified or run see again before claiming success",
            }
        err_code = str(res.get("error") or "")
        if err_code.startswith("value_set_failed"):
            # A partial write may have happened: stop, do not fall back or retry.
            return _ref_error("value_set_failed", summary, detail=err_code)
        if err_code not in ("no_uia_value", "password_field"):
            base = err_code.split(":", 1)[0]
            return _ref_error(base, summary, detail=err_code)

    # Fallback: verified coordinate click at the element center, then type.
    rt = _rt()
    before = rt.capture_screen_rgb()
    if before is None:
        return _ref_error("screen_unavailable", summary)
    h, w = before.shape[:2]
    nx, ny = round(cx * 1000.0 / w), round(cy * 1000.0 / h)
    blocked = _takeover_error()
    if blocked:
        return blocked
    if not uia_session.point_hits_target(obs.get("pid") or 0, cx, cy):
        return _ref_error("point_not_on_target", summary, px=[cx, cy])
    res = rt.execute_act({"action": "click", "x": nx, "y": ny}, before.shape)
    if not res.get("ok"):
        return {"ok": False, "error": res.get("error", "click failed"), "element": summary}
    time.sleep(0.08)
    blocked = _takeover_error()
    if blocked:
        return blocked
    res = rt.execute_act({"action": "type", "text": args.text})
    if not res.get("ok"):
        return {"ok": False, "error": res.get("error", "type failed"), "element": summary}
    time.sleep(0.25)
    after = rt.capture_screen_rgb()
    x0, y0, x1, y1 = el["rect"]
    if after is not None:
        check = _verify_change(before, after, (x0 - 12, y0 - 12, x1 + 12, y1 + 12))
        verified = bool(check["changed"])
    else:
        verified = None
    return {
        "ok": True, "action": "type", "ref": summary["index"], "method": "coordinate_type",
        "dispatched": True, "verified": verified, "px": [cx, cy], "nx": nx, "ny": ny,
        "element": summary,
        "note": "dispatched; check verified or run see again before claiming success",
    }


def cmd_click(args) -> dict:
    if getattr(args, "refs", ""):
        return _click_refs(args)
    if getattr(args, "ref", 0):
        return _click_ref(args)
    rt = _rt()
    if args.nx is None or args.ny is None:
        return {"ok": False, "error": "click requires --ref N or --nx/--ny (0-1000 normalized coordinates)"}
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
    check = _verify_change(before, after, bbox)
    _record(turn_id, command, {"action": action, "x": nx, "y": ny}, frame_path, verified=check["changed"])
    return {
        "ok": True, "action": action, "nx": nx, "ny": ny, "px": px, "py": py,
        "verified": check["changed"], "mae": check["mae"], "changed_ratio": check["changed_ratio"],
    }


def cmd_press(args) -> dict:
    rt = _rt()
    turn_id, command = rt.read_turn_context_from_env()
    res = rt.execute_act({"action": "press", "text": args.keys})
    if res.get("ok"):
        _record(turn_id, command, {"action": "press", "text": args.keys})
    return {"ok": bool(res.get("ok")), "action": "press", "keys": args.keys,
            **({"error": res.get("error")} if not res.get("ok") else {})}


def cmd_type(args) -> dict:
    if getattr(args, "ref", 0):
        return _type_ref(args)
    rt = _rt()
    turn_id, command = rt.read_turn_context_from_env()
    res = rt.execute_act({"action": "type", "text": args.text})
    if res.get("ok"):
        _record(turn_id, command, {"action": "type", "text": args.text})
    return {"ok": bool(res.get("ok")), "action": "type"}


def cmd_open(args) -> dict:
    rt = _rt()
    turn_id, command = rt.read_turn_context_from_env()
    res = rt.execute_act({"action": "open", "text": args.target})
    if res.get("ok"):
        _record(turn_id, command, {"action": "open", "text": args.target})
    return {"ok": bool(res.get("ok")), "action": "open", "target": args.target}


def cmd_scroll(args) -> dict:
    rt = _rt()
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
    p.add_argument("--ref", default="", help="element number from the latest see (e.g. 3 or #3)")
    p.add_argument("--refs", default="", help="batch: comma/space separated element numbers, e.g. \"5,26,32\"")
    p.add_argument("--action", default="click", choices=["click", "double_click", "right_click"])
    p.add_argument("--verify", action="store_true")
    p.set_defaults(fn=cmd_click)

    p = sub.add_parser("press"); p.add_argument("--keys", required=True); p.set_defaults(fn=cmd_press)
    p = sub.add_parser("type")
    p.add_argument("--text", required=True)
    p.add_argument("--ref", default="", help="element number from the latest see (e.g. 3 or #3)")
    p.set_defaults(fn=cmd_type)
    p = sub.add_parser("open"); p.add_argument("--target", required=True); p.set_defaults(fn=cmd_open)
    p = sub.add_parser("scroll"); p.add_argument("--dy", type=int, required=True); p.set_defaults(fn=cmd_scroll)

    p = sub.add_parser("annotate")
    p.add_argument("--elements-json", default="")
    p.add_argument("--image", default=None)
    p.add_argument("--out-dir", default="")
    p.add_argument("--no-zoom", action="store_true")
    p.set_defaults(fn=cmd_annotate)

    p = sub.add_parser("see", help="UIA observation: numbered control table + annotated screenshot")
    p.add_argument("--hwnd", type=int, default=0)
    p.add_argument("--pid", type=int, default=0)
    p.add_argument("--app", default="", help="exe name without .exe, e.g. notepad")
    p.add_argument("--title", default="", help="title substring")
    p.add_argument("--max-nodes", type=int, default=500)
    p.add_argument("--max-depth", type=int, default=10)
    p.add_argument("--budget", type=float, default=1.5)
    p.add_argument("--max-elements", type=int, default=80)
    p.add_argument("--out-dir", default="")
    p.add_argument("--no-zoom", action="store_true")
    p.set_defaults(fn=cmd_see)

    args = ap.parse_args(argv)
    try:
        if getattr(args, "cmd", "") in ("click", "press", "type", "open", "scroll"):
            blocked = _takeover_error()
            if blocked:
                _emit(blocked)
                return 1
        out = args.fn(args)
    except Exception as e:  # noqa: BLE001
        out = {"ok": False, "error": str(e)}
    _emit(out)
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
