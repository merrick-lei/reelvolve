"""Generate videos, evaluate them and improve their production programs."""

import argparse
import json
import logging
import subprocess
import sys
import sysconfig
from pathlib import Path

from .config import Config
from .data.task import Task
from .inference.pipeline import run
from .runtime.sandbox import check_sandbox
from .runtime.workspace import program_hash


def default_program():
    source = Path(__file__).resolve().parents[1] / "programs" / "f0"
    if source.is_dir():
        return source
    return Path(sysconfig.get_path("data")) / "share" / "reelvolve" / "programs" / "f0"


def main(argv=None):
    parser = argparse.ArgumentParser(prog="reelvolve", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    infer = commands.add_parser("infer", help="Run a scene and video program.")
    infer.add_argument("--task", type=Path, required=True, help="Task JSON file")
    infer.add_argument(
        "--program", type=Path, default=default_program(), help="Path to a program directory"
    )
    infer.add_argument("--stop-after", choices=("scene", "plan", "video"), default="video")
    infer.add_argument(
        "--check",
        action="store_true",
        help="Validate local inputs and dependencies without contacting a model.",
    )
    video = commands.add_parser(
        "generate", help="Submit an existing request without rerunning the agents."
    )
    video.add_argument("--request", type=Path, required=True)
    video.add_argument(
        "--check",
        action="store_true",
        help="Validate a saved request locally without uploading or generating.",
    )
    for command in (infer, video):
        command.add_argument("--config", type=Path, help="YAML settings file")
        command.add_argument(
            "--output", type=Path, help="New run directory for infer or new MP4 for generate"
        )
    from . import research_cli

    research_cli.add_commands(commands, default_program())
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        if args.command in {"evaluate", "evolve", "replay"}:
            print(json.dumps(research_cli.execute(args), indent=2, ensure_ascii=False))
            return 0
        config = Config.load(args.config)
        if args.command == "infer":
            task = Task.load(args.task)
            if args.check:
                from playwright.sync_api import Error as BrowserError
                from playwright.sync_api import sync_playwright

                check_sandbox()
                if args.stop_after != "scene":
                    config.video.check_inputs(task.duration, task.ratio, task.references)
                with sync_playwright() as browser:
                    try:
                        instance = browser.chromium.launch()
                    except BrowserError as exc:
                        raise RuntimeError(
                            "Chromium could not start. Run playwright install chromium."
                        ) from exc
                    instance.close()
                print(f"Program SHA-256  {program_hash(args.program)}")
                if args.stop_after != "scene":
                    print(f"Backend  {config.video.backend} / {config.video.model}")
                print(f"Proxy  {task.size[0]} × {task.size[1]}, {task.frames} frames")
                print("Local inputs and Chromium are ready. No endpoints were contacted.")
                return 0
            if args.output is None:
                parser.error("infer requires --output DIR")
            run(task, args.program, config, args.output, stop_after=args.stop_after)
        else:
            from .models.video import check_request, generate

            if args.check:
                request = check_request(args.request, config.video)
                print(
                    f"Backend  {config.video.backend} / {config.video.model} / {config.video.resolution}"
                )
                print(
                    f"References  {len(request.images)} image(s), {int(request.proxy is not None)} video(s)"
                )
                print("Local validation passed. No media was uploaded and no task was submitted.")
                return 0

            if args.output is None:
                parser.error("generate requires --output FILE.mp4")
            generate(args.request, config.video, args.output)
        print(args.output.resolve())
        return 0
    except FileExistsError:
        parser.exit(1, "Output already exists. Choose a new path.\n")
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Inference failed. {exc}\n")


if __name__ == "__main__":
    sys.exit(main())
