"""Validate local crops and build the three navigation references."""
from pathlib import Path
import json
import sys
import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import vision as V
from ticket_ocr3 import TicketReaderV3


def main():
    folder = ROOT / "templates"
    expected = json.loads((ROOT / "template_sizes.json").read_text(encoding="utf8"))
    markers = {"trial": [131,39], "combat": [67,37], "speed": [40,33]}
    problems = []
    arrays = {}
    for name, size in {**expected, **markers}.items():
        path = folder / (name + ".png")
        try:
            with Image.open(path) as image:
                if list(image.size) != size:
                    problems.append(f"{name}.png 需要 {size[0]}×{size[1]}")
                elif name in markers:
                    arrays[name] = V.to_gray(image.convert("RGB"))
                else:
                    image.load()
        except OSError:
            problems.append(f"未找到或无法读取 {path.name}")
    for digit in range(10):
        if not (folder/"digits"/f"{digit}.png").is_file():
            problems.append(f"缺少 digits/{digit}.png")
    if problems:
        print("\n".join(problems))
        return 1
    TicketReaderV3(folder)
    np.savez_compressed(folder/"navigation_features.npz", **arrays)
    print("模板尺寸和数字校验通过，请先使用仅识别模式核对各个页面。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
