# Video evaluation

A task describes what to generate. A separate rubric specifies the visual requirements, their relative importance and any reference features that must survive generation. See the [example task](../examples/001/task.json) and [matching rubric](../examples/001/rubric.json).

## Inspect inputs locally

For an inference run containing `final.mp4`, point `--input` at its directory. The evaluator reads the video plan to determine whether the proxy was actually supplied to the generator.

```bash
reelvolve evaluate --check \
    --task examples/001/task.json \
    --rubric examples/001/rubric.json \
    --input outputs/001
```

For a standalone MP4 use `--video path/to/movie.mp4`. Include `--proxy path/to/proxy.mp4` only when the generator used it. The local check prepares the same video variants as a scoring run and reports the time anchors. It makes no model calls.

## Configure a video judge

The reference judge (J) is Gemini 4 Argon with high reasoning effort. If your endpoint supports it, set `reasoning_effort: high` under `judge` in [evaluation.yaml](../configs/evaluation.yaml).

In `.env` or your shell, set `REELVOLVE_JUDGE_BASE_URL`, `REELVOLVE_JUDGE_MODEL` and, if needed, `REELVOLVE_JUDGE_API_KEY`. Use an endpoint that accepts non-streaming Chat Completions with text, inline JPEGs (`image_url`), and one or two inline MP4s (`video_url`) in a user message. A text-only or image-only model cannot run this protocol.

```bash
reelvolve evaluate \
    --config configs/evaluation.yaml \
    --task examples/001/task.json \
    --rubric examples/001/rubric.json \
    --input outputs/001 \
    --output outputs/001-evaluation
```

Each video invokes four independent assessments. The evaluator requests one correction for a malformed response. A subsequent run with identical inputs reuses validated channel files. A different model, rubric or video requires a new output directory.

| Channel | Evidence | Assessment |
| --- | --- | --- |
| A | Silent final video at normal speed, references, time anchors | Checklist completion and required reference fidelity |
| B′ | Final video at one-third speed, relevant references and optional proxy | Appearance, identity drift and motion |
| C′ | Final video at one-third speed | Clarity, temporal stability, structural integrity and critical failures |
| D | Final video and optional proxy at one-third speed, original time anchors | Physical plausibility across five types of violation |

The proxy helps attribute errors. Only the final video receives a quality score. See the [judge prompts](../reelvolve/evaluation/prompts) for the observation schema.

## Read scores

`scores.json` contains values on a 0–1 scale, their status, delivery and reference checks, diagnostic observations and channel usage. Multiply by 100 for a 100-point scale.

| Metric | Meaning | Weight |
| --- | --- | --- |
| TC | Task and Control Compliance, combining checklist coverage and physical plausibility | 0.50 |
| MF | Motion Fidelity | 0.20 |
| AR | Appearance Realization | 0.20 |
| VQ | Visual Quality | 0.10 |

TC uses 70% checklist coverage (`TC_items`) and 30% physical plausibility (`TC_cf`). Core checklist items carry three times the weight of standard items. Audio requirements are excluded. An unavailable judgment remains missing. A video known to be undelivered has a separate status and scores zero. The live runner stops on unresolved provider failures to prevent them from silently affecting selection.

## Recompute without model calls

`responses.json` preserves the four structured observations and the evidence anchors. Use it to rerun schema validation and aggregation without sending media again.

```bash
reelvolve evaluate \
    --task examples/001/task.json \
    --rubric examples/001/rubric.json \
    --responses outputs/001-evaluation/responses.json \
    --output outputs/001-rescored
```

## Score a dataset

Prepare a [manifest](../benchmarks/cvrsi_bench/README.md) and an inference directory for each task under `outputs/batch/<task_id>/`. The command below uses the converter’s output and scores the evaluation set (`--split selection`). The batch summary gives equal weight to each task.

```bash
reelvolve evaluate --config configs/evaluation.yaml \
    --dataset outputs/benchmark/tasks.jsonl --split selection \
    --input outputs/batch --output outputs/batch-evaluation
```

Use the same judging model, settings, task definitions and inputs when comparing programs. In CVRSI-Bench, the evaluation set serves both cross-task program selection and final performance assessment.
