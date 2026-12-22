#!/usr/bin/env python3
"""Annotate the screen (or an image file) with numbered Set-of-Mark badges and a
normalized coordinate table. Prints JSON with the output image/text paths.

Usage:
  python scripts/screen_annotate.py                        # capture screen + ruler
  python scripts/screen_annotate.py --elements '[{"box":[100,100,300,180],"label":"确定"}]'
  python scripts/screen_annotate.py --elements-json elems.json --image shot.png
"""

from __future__ import annotations

import argparse
import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_ROOT, "src", "speech"))

from visual_annotate import annotate_screen_to_files  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser(description="Annotate screenshot with SoM badges / coordinate ruler")
    ap.add_argument("--elements", default="", help="JSON array string of elements")
    ap.add_argument("--elements-json", default="", help="Path to JSON file of elements")
    ap.add_argument("--image", default=None, help="Existing image path (default: capture screen)")
    ap.add_argument("--out-dir", default=os.path.join(_ROOT, "data", "annotated"))
    ap.add_argument("--no-zoom", action="store_true")
    args = ap.parse_args(argv)
    try:
        elements = []
        if args.elements_json:
            with open(args.elements_json, "r", encoding="utf-8") as f:
                elements = json.load(f)
        elif args.elements:
            elements = json.loads(args.elements)
        img_out, txt_out, text = annotate_screen_to_files(
            args.out_dir, elements, image_path=args.image, zoom=not args.no_zoom
        )
        print(json.dumps({"ok": True, "image": img_out, "table": txt_out, "text": text}, ensure_ascii=False))
        return 0
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())
