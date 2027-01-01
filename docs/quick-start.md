# Generate your first video

Run the commands from the project root. The example is in [`examples/001/`](../examples/001/).

If you already generated `outputs/001/final.mp4` with the README command, skip to [evaluation](#evaluate-a-video).

## Installation

Use Python 3.12 in a dedicated virtual environment. The scene agent uses `sandbox-exec` on macOS or Bubblewrap (`bwrap` with user namespaces enabled) on Linux. The renderer runs Chromium with software WebGL.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install .
python -m playwright install chromium
```

On Linux, install Bubblewrap with your distribution's package manager. If the browser needs system libraries, use `python -m playwright install --with-deps chromium`.

## Choose a production program

Use `--program` to run any saved generation of F. Set `PROGRAM` to the directory containing `f_code/` and `f_video/`. For an [evolution run](evolution.md#inspect-and-resume) saved in `outputs/example-evolution`, you can select its final incumbent with `PROGRAM=outputs/example-evolution/best` or a specific generation such as `PROGRAM=outputs/example-evolution/programs/f1`. Generation numbers advance only when a candidate replaces the incumbent.

For a first run, the following example selects the bundled [F₀](../programs/f0) and checks it locally.

```bash
PROGRAM=programs/f0
reelvolve infer --task examples/001/task.json --program "$PROGRAM" --check
```

This validates the local task, program and sandbox executable and launches Chromium. It makes no model calls and does not check credentials or network access. The commands below use the same `PROGRAM` variable.

## Build a preview and a video request

Use a vision-language endpoint that accepts images and native tool calls. Copy [`.env.example`](../.env.example) to `.env` in the project root. Reelvolve reads this file automatically when run from that directory. Replace the placeholders with your endpoint, its model ID and your keys.

```dotenv
REELVOLVE_LLM_BASE_URL=https://your-provider.example/v1
REELVOLVE_LLM_MODEL=your-model-id
REELVOLVE_LLM_API_KEY=your-language-model-key
MINIMAX_API_KEY=your-minimax-key
```

Leave the language model key blank if the endpoint needs no authentication. Planning requires only the language model. The video key is used when you submit the request. See [model access](inference.md#model-access) for configuration precedence and protocol settings.

```bash
reelvolve infer \
    --config configs/inference.yaml \
    --task examples/001/task.json \
    --program "$PROGRAM" \
    --stop-after plan \
    --output outputs/001
```

Both agents use your language model. Its calls may incur charges. Use `--stop-after scene` for just the first stage. Review `proxy.mp4` if available and inspect `request.json` to see exactly which images and video the program selected.

## Choose a video backend

Inference and both evolution presets default to the official MiniMax H3 API. To switch providers, pass a different YAML file to `--config`. The official adapters handle media preparation, task creation, polling and download. The language model and video service have separate credentials. Set keys in `.env`, your shell or a secret manager.

| Service | Config | Video credential |
| --- | --- | --- |
| [MiniMax H3](backends.md#minimax-h3) | [minimax.yaml](../configs/minimax.yaml) | `MINIMAX_API_KEY` |
| [Seedance 2.5](backends.md#seedance-on-volcengine-ark) | [seedance.yaml](../configs/seedance.yaml) | `ARK_API_KEY` |
| [Seedance 2.6](backends.md#seedance-on-volcengine-ark) | [seedance-2.6.yaml](../configs/seedance-2.6.yaml) | `ARK_API_KEY` |
| [Self-hosted H3](backends.md#self-hosted-h3) | [h3.yaml](../configs/h3.yaml) or [h3-local.yaml](../configs/h3-local.yaml) | `REELVOLVE_VIDEO_API_KEY` for the HTTP server |
| [Custom HTTP service](backends.md#http-contract) | [http.yaml](../configs/http.yaml) | Optional `REELVOLVE_VIDEO_API_KEY` |

For self-hosted H3, start with the H3 profile during planning so the request includes a proxy and one selected image. The [adapter](backends.md#self-hosted-h3) supports 16:9 tasks of 5–15 whole seconds, including the bundled example.

Check a saved request without uploading media or starting a task. Change `--config` to check another backend.

```bash
reelvolve generate --check \
    --config configs/minimax.yaml \
    --request outputs/001/request.json
```

Submit the reviewed request with MiniMax H3. This step uses the video API only and may incur charges.

```bash
reelvolve generate \
    --config configs/minimax.yaml \
    --request outputs/001/request.json \
    --output outputs/001/final.mp4
```

To run the same task end to end with Seedance 2.5, configure the language model and `ARK_API_KEY`. This starts a new run and may incur charges.

```bash
reelvolve infer \
    --config configs/seedance.yaml \
    --task examples/001/task.json \
    --program "$PROGRAM" \
    --output outputs/001-seedance
```

MiniMax and Seedance jobs write a `.task.json` receipt alongside the output. After a polling or download interruption, [resume the saved job](backends.md#resume-a-job) with `generate` and the same output path. For custom HTTP or self-hosted H3, use `REELVOLVE_VIDEO_URL` to select your service.

## What to inspect

| File | Contents |
| --- | --- |
| `result.json` | Program fingerprint, session status, request counts, token usage and delivery details |
| `scene/` | The authored scene files from the selected draft |
| `proxy.mp4` | Silent motion preview at 24 fps |
| `camera_trajectory.json` | Position, quaternion and field of view at each frame |
| `handoff.txt` | Optional notes from the scene stage |
| `preview.jpg` | Contact sheet supplied to the request stage when a draft exists |
| `request.json` and `images/` | Portable generation request and its selected image inputs |
| `final.task.json` | Job ID and status for an official API submission |
| `final.mp4` | Video returned by the configured backend |

A run can end without a complete draft. Check `scene.delivery`, `plan.kind` and `plan.use_proxy` in `result.json`. The general profile allows text and image requests without a proxy. The self-hosted H3 profile requires a proxy and exactly one selected image.

## Evaluate a video

After generating the video, configure a [video judge](evaluation.md) and run the four assessments. Add `--check` to inspect the media preparation without contacting a model.

```bash
reelvolve evaluate \
    --config configs/evaluation.yaml \
    --task examples/001/task.json \
    --rubric examples/001/rubric.json \
    --input outputs/001 \
    --output outputs/001-evaluation
```

## Extending Reelvolve

The [baseline program](../programs/f0) and [improver](../improvers/m) live outside the runtime. Supply another directory with `--program` or `--improver`. The runtime provides isolated workspaces, tools, rendering and model access.

For multi-task experiments, see [program evolution](evolution.md) and the [benchmark data interface](../benchmarks/cvrsi_bench/README.md).

Run the [offline tests](../tests) with `python -m pip install '.[test]'` and `python -m pytest`. See [third-party notices](../THIRD_PARTY_NOTICES.md) for the renderer and distributed assets.
