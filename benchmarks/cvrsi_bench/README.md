# CVRSI-Bench data interface

The repository includes [one development task](../../examples/001/) for inference and scoring. For batch evaluation or program evolution, prepare a JSONL manifest with your own tasks.

## Manifest

Each line is one JSON object. The `task` and `rubric` paths are relative to the manifest. Each task's image paths are relative to the task file. The rubric's `task_id` must be unique. A manifest in the project root can reference the bundled task as follows.

```json
{"task":"examples/001/task.json","rubric":"examples/001/rubric.json","split":"development"}
```

For evolution, use distinct tasks in the two sets.

- `development` identifies the development set, where the improver runs experiments and revises the production program.
- `selection` identifies the evaluation set used for cross-task program selection and final performance assessment. Include at least two tasks.

Specify `hard`, `medium` or `easy` for every development example, or omit all tiers to estimate difficulty from initial program runs when there are at least three development tasks. Use different prompts across the splits.

## Task and rubric

The [task](../../examples/001/task.json) contains a prompt, duration, aspect ratio and ordered image paths. The [rubric](../../examples/001/rubric.json) contains a summary, optional shot plan, matching reference records, checklist items and notes. Each item has a scope and literal supporting phrases from the prompt. Use 4–16 visual items, including 2–5 core items. IDs beginning with `c`, `s` and `a` are core, standard and audio items respectively. See [rubric.py](../../reelvolve/evaluation/rubric.py) for the complete checks.

## Prepare local benchmark files

If your data is already a manifest, use it directly. For a JSONL task table with `id`, `prompt`, `duration_sec`, `target_resolution` as width and height, and `references` entries with `index` and `file`, run the converter from the project root.

```bash
python benchmarks/cvrsi_bench/prepare.py \
    --tasks /path/to/tasks.jsonl \
    --split /path/to/split.json \
    --rubrics /path/to/rubrics \
    --output outputs/benchmark
```

The split file contains lists of task IDs or objects with an `id`. Use `development` (or `dev_pool`) for the development set and `selection` for the evaluation set. Rubrics are named by task ID. Reference files are checked against any supplied SHA-256 values. A mismatch stops conversion so you can verify the source material.

The converter writes task descriptors and a manifest. It references your existing images and rubrics in place. If the split includes a tier state, the converter preserves its sampling seed, difficulty quotas and spatial schedule in `sampling.json`. Pass that file with `--sampling` to reproduce the sampling settings.
