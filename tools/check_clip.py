"""Exercise an already installed local model. No model downloads or user images."""

import argparse
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.update(
    HF_HUB_OFFLINE="1",
    HF_HUB_DISABLE_IMPLICIT_TOKEN="1",
    HF_HUB_DISABLE_TELEMETRY="1",
    TRANSFORMERS_OFFLINE="1",
)

from PIL import Image, ImageDraw  # noqa: E402

from personal_aesthetic_ai.catalog import Catalog  # noqa: E402
from personal_aesthetic_ai.index import build_index  # noqa: E402
from personal_aesthetic_ai.project import Project  # noqa: E402
from personal_aesthetic_ai.search import Search  # noqa: E402


def fixtures(folder):
    cases = []
    for color, c in (("blue", "蓝色"), ("red", "红色"), ("green", "绿色")):
        for shape, s in (("circle", "圆形"), ("square", "正方形"), ("triangle", "三角形")):
            filename = f"{len(cases):02d}.png"
            cases.append((filename, "白底" + c + s, f"a {color} {shape} on a white background"))
            with Image.new("RGB", (224, 224), "white") as im:
                draw = ImageDraw.Draw(im)
                if shape == "circle":
                    draw.ellipse((32, 32, 192, 192), fill=color)
                if shape == "square":
                    draw.rectangle((32, 32, 192, 192), fill=color)
                if shape == "triangle":
                    draw.polygon([(112, 22), (200, 192), (24, 192)], fill=color)
                im.save(folder / filename)
    return cases


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model_path")
    options = {"provider": "clip", "model_path": parser.parse_args().model_path}
    with TemporaryDirectory() as tmp:
        project = Project(Path(tmp).resolve())
        folder = project.root / "shapes"
        folder.mkdir()
        cases = fixtures(folder)
        project.add("test", "folder", folder)
        info = build_index(project, "test", **options)
        if info["indexed"] != len(cases):
            raise ValueError("Expected nine synthetic inputs")
        search = Search(Catalog(project))
        output = {"model": info["model"], "n": len(cases)}
        for column, lang in ((1, "zh"), (2, "en")):
            hits = 0
            for case in cases:
                result = search.query(case[column], limit=1, route="vector", **options)
                hits += result["results"][0]["path"] == case[0]
            output[lang + "_top1"] = hits
        print(json.dumps(output))


if __name__ == "__main__":
    main()
