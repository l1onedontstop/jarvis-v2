from pathlib import Path

import numpy as np
from PIL import Image

from visual_annotate import annotate, draw_ruler, normalize_elements, zoom_inset, table_text, annotate_screen_to_files


def make_img(w=800, h=600):
    arr = np.zeros((h, w, 3), dtype=np.uint8)
    arr[100:160, 120:260] = (30, 80, 120)
    arr[300:380, 500:700] = (200, 60, 40)
    return Image.fromarray(arr, "RGB")


def test_normalize_elements_supports_pixel_box_and_normalized():
    elems = normalize_elements([
        {"x": 10, "y": 20, "w": 100, "h": 50, "label": "打开"},
        {"box": [200, 300, 400, 380], "name": "确认"},
        {"nx": 100, "ny": 200, "nw": 200, "nh": 100},
        {"x": "bad"},
    ], 800, 600)
    assert len(elems) == 3
    assert elems[0]["index"] == 1 and elems[1]["box"] == [200, 300, 400, 380]
    assert elems[2]["box"] == [80, 120, 240, 180]
    assert eps_close(elems[0]["cx"], 60)


def eps_close(a, b):
    return abs(a - b) < 1e-6


def test_annotate_draws_badges_and_table():
    img = make_img()
    out, text = annotate(img, [
        {"box": [100, 90, 280, 170], "label": "开始"},
        {"box": [480, 290, 720, 390], "label": "发送"},
    ], zoom=False)
    assert out.size == img.size
    # pixels changed where badges/boxes drawn
    diff = np.abs(np.asarray(out, dtype=int) - np.asarray(img, dtype=int)).sum()
    assert diff > 1000
    assert "#1:" in text and "center=(" in text and "label='开始'" in text
    assert "#2:" in text and "label='发送'" in text
    # normalized coordinates are within 0..1000
    assert "(238,217)" in text  # center of box 1: 190/800*1000, 130/600*1000


def test_annotate_without_elements_falls_back_to_ruler():
    img = make_img()
    out, text = annotate(img, [])
    assert "坐标标尺" in text
    diff = np.abs(np.asarray(out, dtype=int) - np.asarray(img, dtype=int)).sum()
    assert diff > 1000


def test_zoom_inset_produces_magnified_copy():
    img = make_img(400, 300)
    out = zoom_inset(img, (20, 20, 120, 90), scale=2.0)
    assert out.size == img.size
    diff = np.abs(np.asarray(out, dtype=int) - np.asarray(img, dtype=int)).sum()
    assert diff > 0


def test_annotate_screen_to_files_from_image(tmp_path):
    img_path = tmp_path / "src.png"
    make_img().save(img_path)
    img_out, txt_out, text = annotate_screen_to_files(str(tmp_path / "out"), elements=[{"box": [10, 10, 80, 80]}], image_path=str(img_path))
    assert Path(img_out).exists() and Path(txt_out).exists()
    assert "#1" in text and Path(txt_out).read_text(encoding="utf-8").startswith("【编号坐标表】")
