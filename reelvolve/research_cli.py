"""Evaluation, program evolution and offline decision replay."""

from __future__ import annotations

import json
import sysconfig
from pathlib import Path

from .config import Config
from .data.dataset import DATASET_SPLITS, Example, load_dataset
from .evaluation.aggregation import aggregate
from .evaluation.evaluator import evaluate, inputs, score_bundle
from .runtime.workspace import write_json


def add_commands(commands, program):
    scoring = commands.add_parser("evaluate", help="Score a video or a batch against task rubrics.")
    scoring.add_argument("--config", type=Path)
    scoring.add_argument(
        "--input",
        type=Path,
        help="An inference directory, or a directory containing one folder per task ID.",
    )
    scoring.add_argument("--video", type=Path, help="Standalone video file")
    scoring.add_argument("--proxy", type=Path, help="Proxy used by the standalone video")
    scoring.add_argument(
        "--responses", type=Path, help="Recompute from a saved response bundle without a model."
    )
    scoring.add_argument("--task", type=Path)
    scoring.add_argument("--rubric", type=Path)
    scoring.add_argument("--dataset", type=Path, help="JSONL manifest for batch scoring")
    scoring.add_argument("--split", choices=DATASET_SPLITS, default="selection")
    scoring.add_argument("--output", type=Path)
    scoring.add_argument(
        "--check", action="store_true", help="Prepare media and validate requests locally."
    )

    local = Path(__file__).resolve().parents[1] / "improvers/m"
    installed = Path(sysconfig.get_path("data")) / "share/reelvolve/improvers/m"
    evolution = commands.add_parser(
        "evolve", help="Improve a program using separate development and evaluation sets."
    )
    evolution.add_argument("--dataset", type=Path, required=True)
    evolution.add_argument("--config", type=Path, required=True)
    evolution.add_argument("--output", type=Path)
    evolution.add_argument(
        "--sampling", type=Path, help="Optional development tier quotas and seed"
    )
    evolution.add_argument("--program", type=Path, default=program)
    evolution.add_argument("--improver", type=Path, default=local if local.is_dir() else installed)
    evolution.add_argument("--rounds", type=int)
    evolution.add_argument(
        "--max-videos", type=int, help="Maximum number of generation jobs in this run"
    )
    evolution.add_argument("--resume", action="store_true")
    evolution.add_argument(
        "--check",
        action="store_true",
        help="Validate inputs and show the generation budget without running models.",
    )

    playback = commands.add_parser(
        "replay", help="Rebuild the selection graph from recorded scores."
    )
    playback.add_argument("--input", type=Path, required=True)
    playback.add_argument("--output", type=Path, required=True)


def _score(example, args, config, output, folder=None):
    if args.responses:
        scores = score_bundle(example, json.loads(args.responses.read_text(encoding="utf-8")))
        if output is not None:
            output.mkdir(parents=True, exist_ok=False)
            write_json(output / "scores.json", scores)
        return scores
    final, proxy = inputs(folder) if folder is not None else (args.video, args.proxy)
    if not final or not final.is_file() or (proxy and not proxy.is_file()):
        raise ValueError("Missing final video or selected proxy.")
    return evaluate(example, final, proxy, config.judge, output, check=args.check)


def score_command(args):
    if not args.check and not args.responses and not args.output:
        raise ValueError("Provide an --output directory.")
    if args.proxy and not args.video:
        raise ValueError("--proxy requires --video.")
    if sum(bool(option) for option in (args.input, args.video, args.responses)) != 1:
        raise ValueError("Choose exactly one of --input, --video and --responses.")
    config = Config.load(args.config)
    if args.dataset:
        if not args.input or args.task or args.rubric:
            raise ValueError("Use --dataset with --input instead of a single task.")
        examples = [ex for ex in load_dataset(args.dataset).values() if ex.split == args.split]
        if not examples:
            raise ValueError("The requested split is empty.")
        rows = {
            ex.name: _score(
                ex,
                args,
                config,
                args.output / ex.name if args.output else None,
                args.input / ex.name,
            )
            for ex in examples
        }
        if args.check:
            return {"validated": len(rows)}
        result = aggregate(rows)
        write_json(args.output / "summary.json", result)
        return result
    if not args.task or not args.rubric:
        raise ValueError("Specify --task and --rubric, or a --dataset.")
    ex = Example.load(args.task, args.rubric)
    result = _score(ex, args, config, None if args.check else args.output, args.input)
    return {k: v for k, v in result.items() if k not in ("details", "usage")}


def execute(args):
    if args.command == "evaluate":
        return score_command(args)
    if args.command == "replay":
        from .evolution.replay import replay

        return replay(args.input, args.output)
    from .evolution.engine import Evolution

    config = Config.load(args.config)
    if args.rounds is not None:
        if args.rounds < 1:
            raise ValueError("Specify at least one round.")
        config.evolution.rounds = args.rounds
    engine = Evolution(
        args.dataset, args.program, args.improver, config, sampling_file=args.sampling
    )
    if args.check:
        return engine.plan()
    if not args.output or not args.max_videos:
        raise ValueError("A live evolution run requires --max-videos and a new --output directory.")
    return engine.run(args.output, args.max_videos, resume=args.resume)
