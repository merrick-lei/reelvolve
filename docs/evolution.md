# Program evolution

Reelvolve improves a program by alternating development experiments and independent selection. The initial production program [F₀](../programs/f0) and the fixed [improver](../improvers/m) are inputs. A run writes new programs only under its output directory.

## Start with a local check

Prepare a [task manifest](../benchmarks/cvrsi_bench/README.md#manifest) with separate development and evaluation sets. The one-round preset uses two development tasks per round and requires at least two evaluation tasks. The seven-round preset uses eight development tasks per round. Use distinct prompts across both sets.

The commands below assume the [converter](../benchmarks/cvrsi_bench/README.md#prepare-local-benchmark-files) wrote `outputs/benchmark/tasks.jsonl`. Substitute your own manifest path if needed.

```bash
reelvolve evolve --check \
    --config configs/example.yaml \
    --dataset outputs/benchmark/tasks.jsonl
```

This checks the program, data split and rubrics without calling a model. Review `video_job_upper_bound` before setting the job limit for your run.

## Configure the services

The [one-round](../configs/example.yaml) and [seven-round](../configs/evolution.yaml) presets both use the official MiniMax H3 API. Set `MINIMAX_API_KEY` and configure all three roles below in [`.env`](../.env.example) or the shell. Use the model IDs served by your endpoints. Nonempty shell values override `.env`, which overrides the selected YAML file. Blank entries are ignored.

| Role | Base URL | Model | Credential |
| --- | --- | --- | --- |
| Scene and request agents | `REELVOLVE_LLM_BASE_URL` | `REELVOLVE_LLM_MODEL` | `REELVOLVE_LLM_API_KEY` |
| Fixed improver | `REELVOLVE_IMPROVER_BASE_URL` | `REELVOLVE_IMPROVER_MODEL` | `REELVOLVE_IMPROVER_API_KEY` |
| Video judge | `REELVOLVE_JUDGE_BASE_URL` | `REELVOLVE_JUDGE_MODEL` | `REELVOLVE_JUDGE_API_KEY` |

The default improver (M) in the experiments was Claude Opus 5.5 with high reasoning effort. The [production model](inference.md#model-access) and the [judge](evaluation.md#configure-a-video-judge) have separate settings. Use `reasoning_effort: high` under `improver` only if your endpoint supports it.

The improver needs image input and native tool calls. The [judge](evaluation.md) must accept inline video. Use [video backends](backends.md) to choose the right video settings. To switch video services, replace the `video` block in your evolution configuration with the one from [Seedance](../configs/seedance.yaml), [self-hosted H3](../configs/h3.yaml) or [custom HTTP](../configs/http.yaml).

When `evolution.research_url` is set, the improver can request public research through a service you control. It receives a JSON POST with `operation` equal to `web_search` or `web_fetch` and `input` containing a query or URL. It should return plain text. The optional bearer credential is `REELVOLVE_RESEARCH_API_KEY`. The service is responsible for restricting access to public sources. Leave the URL unset to disable both tools.

## Run one round

Set `MAX_VIDEOS` to the maximum number of video jobs you want to allow, then run the command with the same manifest you checked.

```bash
reelvolve evolve \
    --config configs/example.yaml \
    --dataset outputs/benchmark/tasks.jsonl \
    --program programs/f0 \
    --improver improvers/m \
    --max-videos "${MAX_VIDEOS:?Set a video job limit}" \
    --output outputs/example-evolution
```

The command invokes configured services and can incur charges. `--max-videos` counts reserved video jobs across the entire run, including development experiments. Each reservation belongs to one named job. This is a count limit, not a currency limit. Scene-only experiments, model usage and scoring can add costs. Configure provider-side spending limits and inspect `scene_limits`, `plan_limits` and `improver_limits` before starting.

For a larger dataset, supply its [manifest](../benchmarks/cvrsi_bench/README.md) and pass `--sampling path/to/sampling.json` when using a prepared sampling schedule. Run `--check` again for the new split. Override the number of rounds with `--rounds` if needed.

## Inside a round

1. **Develop.** Sample development tasks by difficulty and run the scheduled parent. The default draws four hard, three medium and one easy task and generates two parent samples on each. Repeated strong results can move a hard task into the easy tier.
2. **Investigate.** The improver sees development observations, rendered evidence, previous hypotheses, helpers and handovers. It can inspect motion, change one stage, transform a proxy, resubmit a request or run a paired comparison. See the [tool contract](../reelvolve/evolution/spec.md).
3. **Freeze.** A submission must differ from the parent, pass program checks and provide completed development evidence and a paired comparison for that exact content fingerprint. The controller checks for task-specific edits and requires a rationale for a small or negative overall change. A round may end without submission.
4. **Select.** The controller compares the submitted candidate with the incumbent on the fixed evaluation set. The first incumbent uses the mean of two runs per task by default. Each candidate is evaluated once. The incumbent remains the baseline even when the improver starts from a different parent.
5. **Carry forward.** The next round starts from the incumbent program. The controller retains experimental evidence, hypotheses and reusable tools even when a revision is rejected or no candidate is submitted. The improver receives a summary of the selection outcome. Evaluation tasks, per-task judgments and raw scores on the evaluation set stay outside its workspace.

## Requesting another sample

For `compare`, use `tasks`, `candidate_runs` (1–4) and `parent_runs` (0–4 additional samples). Increasing a count from one to two reuses the first sample and requests the second. The parent baseline is always included. The comparison rejects `repeat` and other unknown options before scheduling work.

Individual generation experiments use `repeat` from 0 through 9. Omitting it selects sample 0. For example, `run_full` with `repeat=1` selects the second sample for the same task, program and role. Identical requests reuse a sample.

## Selection rules

Every scored baseline take and both sides of every paired task must supply a valid `TC_items` checklist score. Missing or invalid values stop selection before promotion or frontier admission. Platform failures are excluded from pairing under the separate missing-task rule.

The [selection implementation](../reelvolve/evolution/selection.py) uses the weighted mean described in [evaluation](evaluation.md). A candidate must improve the overall score to become the incumbent. On the 0–1 scale, a main promotion allows a drop of at most 0.03 on any dimension and on checklist coverage. The delivery and reference checks limit additional undelivered, unusable and reference-failing tasks.

A program that misses promotion can still occupy a per-metric frontier. Its overall score must stay within 0.02 of the incumbent. The drop limits are 0.045 for Task and Control Compliance (TC) and its checklist component and 0.08 for the remaining dimensions. A frontier gain is measured against the current holder using a margin of 1.5 estimated standard errors. Two initial runs supply the default calibration. The [lineage graph](../reelvolve/evolution/lineage.py) schedules subsequent mutations and merges.

## Inspect and resume

| Path relative to the run | Contents |
| --- | --- |
| `run.json`, `video_jobs.json` | Run identity, settings fingerprint, budget and reservations |
| `rounds/r01/knowledge/` | Development evidence, handover, hypotheses and reusable skills |
| `rounds/r01/selection.json` | Full controller decision when a candidate is evaluated |
| `rounds/r01/feedback.json` | Feedback available to the next improver |
| `checkpoint.json` | Completed rounds and sampling state |
| `lineage.json`, `results.json` | Program relationships, frontier slots and final outcome |
| `programs/`, `best/` | Initial program, promoted generations and a copy of the final incumbent program (F★) |
| `replay.json` | Baseline and candidate scores for offline selection replay |

Create a file named `STOP` in the run directory to pause before new examples or rounds. This does not cancel a remote task. Once outstanding submissions have been reconciled, remove the stop file and repeat the command with `--resume`, the same output directory and the same settings and limit. Completed jobs and validated judgments are reused. An interrupted, unfinished improver session may need to start again. For an ambiguous generic HTTP submission, reconcile it with the service before placing a verified output in the corresponding job directory.

Keep run folders private. They can contain original media, model responses, prompts, code, task identifiers and evaluation results. Share only the specific program files and records you intend to distribute.

## Offline replay and inference

```bash
reelvolve replay \
    --input outputs/example-evolution/replay.json \
    --output outputs/replayed-selection

reelvolve infer --check \
    --program outputs/example-evolution/best \
    --task examples/001/task.json
```

Replay reconstructs the decisions and lineage from stored scores without regenerating videos or asking a judge. To validate saved judge observations against the rubrics, use `evaluate --responses`.
