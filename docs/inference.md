# Inference

## Tasks

Use one JSON object per task. Image paths resolve relative to the JSON file. List the images in the order you want the agents to see them.

See the [included task](../examples/001/task.json) for a complete input with three [reference images](../examples/001/refs/).

| Input | Accepted values |
| --- | --- |
| `prompt` | Nonempty text |
| `duration_seconds` | Integer from 5 through 15 |
| `aspect_ratio` | `21:9`, `16:9`, `4:3`, `1:1`, `3:4`, `9:16` |
| `reference_images` | Optional list of up to nine PNG, JPEG or WebP files |

The agents receive scaled JPEG previews. The generation request preserves the selected originals. The [self-hosted H3 adapter](backends.md#self-hosted-h3) has narrower input requirements.

## Model access

Both stages of the production program (F) use the same vision-language model. The MiniMax H3 experiments used GPT-6.2 Sol with medium reasoning effort. The Seedance 2.5 experiments used GPT-6 Astra. Set `llm.model` to the identifier served by your endpoint. If supported, set `llm.reasoning_effort` to `medium` for the H3 configuration.

The default protocol is OpenAI-compatible Chat Completions. Both protocols require non-streaming responses, multimodal input and native tool calling. The SDK works through a local stage controller. Only the controller reads the API credentials.

| Environment variable | Meaning |
| --- | --- |
| `REELVOLVE_LLM_BASE_URL` | API root, for example `http://127.0.0.1:8000/v1` |
| `REELVOLVE_LLM_MODEL` | Exact model name accepted by that server |
| `REELVOLVE_LLM_API_KEY` | Optional bearer credential for the language model |
| `REELVOLVE_VIDEO_URL` | Full URL of the video endpoint, including its route |
| `REELVOLVE_VIDEO_API_KEY` | Optional bearer credential for the video endpoint |
| `MINIMAX_API_KEY` | MiniMax video API credential for the selected region |
| `ARK_API_KEY` | Volcengine Ark credential for Seedance and temporary proxy uploads |

Copy [`.env.example`](../.env.example) to `.env` in the directory where you start Reelvolve. The CLI and Python API prefer nonempty shell variables over `.env`, then use the selected YAML file and finally the built-in defaults. Use literal values in `.env`. Only the selected YAML file is loaded. Keep credentials out of YAML and version control.

The model names in the paper describe the experiments. Use the exact model ID accepted by your endpoint. A local server may accept a different ID for the same model. The default [MiniMax H3 API](backends.md#minimax-h3) uses its own fixed route. `REELVOLVE_VIDEO_URL` applies only to an explicitly selected HTTP service. Use HTTPS or an SSH tunnel for remote services.

For a Responses endpoint, set these fields in the YAML file you pass to `--config`.

```yaml
llm:
  protocol: responses
  reasoning_effort: medium
  context_limit: 96000
  max_output_tokens: 16384
```

`chat_completions` appends `/chat/completions` to the base URL. `responses` appends `/responses`. Omit `reasoning_effort` if unsupported. Set the context and output limits to match your model. The controller groups text and image results from the same tool invocation before sending them to the Responses endpoint.

## Running from Python

From the directory containing `programs/` and `examples/`, after installation and endpoint configuration:

```python
from pathlib import Path

from reelvolve.config import Config
from reelvolve.data.task import Task
from reelvolve.inference.pipeline import run
from reelvolve.models.video import generate

config = Config.load(Path("configs/inference.yaml"))
task = Task.load(Path("examples/001/task.json"))
output = Path("outputs/001-python")
result = run(task, Path("programs/f0"), config, output, stop_after="plan")
print(result["scene"]["delivery"], result["plan"]["use_proxy"])

# Submit the reviewed request when the video endpoint is configured.
generate(output / "request.json", config.video, output / "final.mp4")
```

Choose a new output directory for each run. `stop_after="scene"` runs only the scene stage. `stop_after="video"` runs the full pipeline. For official APIs, keep the same output path to resume a confirmed task. For generic HTTP, check whether the service accepted the previous submission before retrying.

## Limits and delivery

`scene_limits` and `plan_limits` apply independently. Each accepts `max_requests`, `minutes` and an optional `max_total_tokens`. The defaults allow up to 200 model requests over 90 minutes for scene work and 32 over 15 minutes for planning. Set smaller limits for an initial test. Token limits use reported usage after each response and can overshoot by the final call. These settings do not define a spending cap at the provider.

| Result | Meaning |
| --- | --- |
| `scene.delivery = agent` | The submitted proxy passed a repeat render with identical encoded video |
| `scene.delivery = budget_handoff` | The stage ended early and the last complete draft was used |
| `scene.delivery = none` | No complete draft was available |
| `plan.kind = agent` | The request stage submitted a valid plan |
| `plan.kind = fallback` | The original prompt and references were retained without the proxy |

A per-run workspace holds sessions, drafts and temporary inputs. Only selected deliverables are copied to the output folder. Keep outputs private if prompts, references, program-specific scene code or handoff notes are sensitive.

## Troubleshooting

- **Chromium fails to start.** Use the same virtual environment for `python -m playwright install chromium` and the CLI.
- **The sandbox fails to start.** Verify that the host supports its native isolation mechanism. On Linux, confirm that local policy allows Bubblewrap to create user namespaces.
- **The endpoint rejects the first call.** Check the route suffix, protocol, model name, output token limit and support for tools with images.
- **The scene is incomplete.** Check `scene.delivery` and the stage limits in `result.json`. An incomplete proxy cannot be used with the H3 profile.
