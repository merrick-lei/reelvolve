"""Prepare immutable inputs and private working directories for each stage."""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

from PIL import Image, ImageOps

from reelvolve.data.task import Task

ASSETS = Path(__file__).resolve().parents[1] / "inference" / "assets"
SCENE_READ_ONLY = ("lib", "tools", "vendor", "refs", "renders", "task.json", "settings.json")
PLAN_READ_ONLY = ("refs", "proxy_sheet.jpg", "proxy")


def write_json(path: Path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def program_hash(root: Path) -> str:
    for stage in ("f_code", "f_video"):
        for filename in ("policy.py", "instruction.md"):
            if not (root / stage / filename).is_file():
                raise ValueError(f"Missing {stage}/{filename} in the program directory.")
    h = hashlib.sha256()
    for item in sorted(root.rglob("*")):
        if "__pycache__" in item.parts:
            continue
        if item.is_symlink():
            raise ValueError("The program must contain only local files and directories.")
        if item.is_file():
            h.update(item.relative_to(root).as_posix().encode() + b"\0")
            h.update(hashlib.sha256(item.read_bytes()).digest())
    return h.hexdigest()


def reference_inputs(task: Task, work: Path):
    refs = work / "refs"
    (refs / "jpeg").mkdir(parents=True)
    previews = []
    for path, name in zip(task.references, task.public()["reference_images"], strict=True):
        shutil.copyfile(path, work / name)
        preview = refs / "jpeg" / (Path(name).stem + ".jpg")
        with Image.open(path) as image:
            rgb = ImageOps.exif_transpose(image).convert("RGB")
            rgb.thumbnail((1568, 1568), Image.Resampling.LANCZOS)
            rgb.save(preview, quality=88)
        previews.append(preview.relative_to(work).as_posix())
    return {**task.public(), "reference_images_jpeg": previews}


def prepare_scene(task: Task, program: Path, work: Path):
    payload = reference_inputs(task, work)
    (work / "case").mkdir()
    (work / "vendor").mkdir()
    (work / "renders").mkdir()
    shutil.copyfile(ASSETS / "index.html", work / "case" / "index.html")
    for name in ("three.module.js", "LICENSE.threejs"):
        shutil.copyfile(ASSETS / name, work / "vendor" / name)
    for name in ("lib", "tools"):
        source = program / "f_code" / name
        if source.is_dir():
            shutil.copytree(source, work / name)
        else:
            (work / name).mkdir()
    write_json(work / "task.json", task.public())
    write_json(work / "settings.json", task.settings())
    return payload
