# Video backends

Reelvolve separates planning from generation. A saved request contains the final prompt, the ordered images and an optional proxy. The [client](../reelvolve/models/video/http.py) uploads only the selected inputs. Choose a direct provider, a compatible HTTP service or a CodeVideoModel installation on your GPU host.

## Official video APIs

The default backend is MiniMax H3. Use [`minimax.yaml`](../configs/minimax.yaml), [`seedance.yaml`](../configs/seedance.yaml) or [`seedance-2.6.yaml`](../configs/seedance-2.6.yaml) for direct access. A language model is only needed to create a plan. The `generate` command takes the same saved `request.json` for all three configurations.

An empty `video.endpoint` has the same effect as omitting it. If you omit `backend`, a nonempty endpoint or `profile: cvm` selects HTTP. To supply the URL through `REELVOLVE_VIDEO_URL` alone, set `backend: http`.

Each provider receives the final prompt, selected reference images in order and the proxy only when selected. Image inputs have the `reference_image` role. The proxy has the `reference_video` role. Text-only requests omit both. No first-frame input is inferred from a single image.

Set `generate_audio: false` in the video block to request a silent video. `poll_interval_seconds` controls the time between status checks. `timeout_seconds` sets the local waiting budget. Expiry of this budget does not cancel a running job.

### MiniMax H3

Set `MINIMAX_API_KEY` in `.env` or your shell for the region of your account. The configuration selects `MiniMax-H3` at `768P`. Set `minimax_region` to `cn` for `api.minimax.cn` or `global` for `api.minimax.io`. The adapter uses the V2 [create](https://platform.minimax.cn/docs/api-reference/video-generation-v2-create) and [query](https://platform.minimax.cn/docs/api-reference/video-generation-v2-query) routes. See also the international [create](https://platform.minimax.io/docs/api-reference/video-generation-v2-create) and [query](https://platform.minimax.io/docs/api-reference/video-generation-v2-query) references.

Local images and the MP4 proxy are embedded as Base64 data URIs. The adapter checks the encoded JSON against a 64 MB limit. Large files can use HTTPS addresses in a saved plan. The adapter rewrites program labels into numbered references such as “reference video 1” and “reference image 2” following the [MiniMax guide](https://platform.minimax.io/docs/guides/video-generation).

### Seedance on Volcengine Ark

Set `ARK_API_KEY` in `.env` or your shell for the Beijing endpoint. The [2.5 and 2.6 model guide](https://docs.volcengine.com/docs/ark/seedance-2-5-and-2-6?lang=zh) lists model availability and generation modes. The supplied configurations use `doubao-seedance-2-5-260628` and `doubao-seedance-2-6-261215` at `720p`. A compatible Ark endpoint ID beginning with `ep-` can also be supplied in `video.model`. Choose a resolution supported by that deployment.

For a local proxy, Reelvolve [uploads the MP4](https://docs.volcengine.com/docs/ark/upload-files-api?lang=zh) with `purpose=agent`, [checks the file](https://docs.volcengine.com/docs/ark/search-files-api?lang=zh) until it becomes active and passes the temporary signed URL to the video service. This requests a 25-hour file lifetime. The signed URL lasts up to 24 hours. Use an existing HTTPS URL or an approved `asset://` reference to skip that upload. Local images are embedded as Base64.

The [creation request](https://docs.volcengine.com/docs/ark/create-video-generation-task-api?lang=zh) sets `omni_reference_task_type` to `reference` when it includes media. The adapter translates program labels to `@图片1`, `@视频1` and so on. Describe a new video guided by the references. Instructions to edit or extend an existing clip can trigger different task constraints. On success the adapter retrieves the result from the [task query](https://docs.volcengine.com/docs/ark/get-video-generation-task-api?lang=zh).

For media subject to identity or portrait verification, use materials approved for your account. You can edit a saved request to provide asset IDs after approval. The references in `images` are already in the planner's selected order.

### Use hosted references

The example below shows a saved plan for Seedance with one approved asset and an externally hosted proxy. Replace both values with resources accessible to your account. For MiniMax, use HTTPS URLs or local paths. The generic HTTP and self-hosted backends accept local paths only.

```json
{
  "prompt": "Follow [@Video1] for motion and [@Image1] for appearance.",
  "duration_seconds": 5,
  "aspect_ratio": "16:9",
  "images": ["asset://YOUR_ASSET_ID"],
  "proxy": "https://media.example.org/motion.mp4"
}
```

Keep signed links in private request files. Reelvolve forwards hosted references to the selected provider without fetching them locally. `generate --check` validates local media and request structure. It cannot check the remote files, account entitlements or provider acceptance.

### Resume a job

For an output named `final.mp4`, keep `final.task.json` next to it. The receipt records the provider, model, request fingerprint, state and IDs. It excludes credentials, temporary URLs and media data. After an interruption, run the following command with the original configuration, request, attachments and output path.

```bash
reelvolve generate \
    --config configs/seedance.yaml \
    --request outputs/001-seedance/request.json \
    --output outputs/001-seedance/final.mp4
```

Once a task ID exists, this command queries the same job and downloads its result. Failed or cancelled jobs stop. If the service might have received the submission but no task ID was confirmed, the adapter blocks automatic resubmission. Check the provider console before starting a new job. A different output path requests a new job and can incur another charge.

## HTTP contract

Select [`configs/http.yaml`](../configs/http.yaml) and set `REELVOLVE_VIDEO_URL` to the **full** generation endpoint. Reelvolve sends one synchronous `POST` with `multipart/form-data`. When configured, the video credential goes in the `Authorization` header as a bearer token.

| Part | Content |
| --- | --- |
| `request` | One JSON metadata field |
| `image` | Zero or more image parts in the selected order |
| `proxy` | At most one `video/mp4` part |

Example metadata for a request with two references:

```json
{
  "model": "MiniMax-H3",
  "resolution": "720p",
  "prompt": "Follow [@Video1] for the motion. Take the subject from [@Image1] and the lighting from [@Image2].",
  "duration_seconds": 5,
  "aspect_ratio": "16:9",
  "image_count": 2,
  "use_proxy": true
}
```

Return HTTP 200 with `Content-Type: video/mp4` and a decodable MP4 body. Each submitted request produces one output. The client does not follow redirects or automatically retry submissions.

This is the Reelvolve HTTP contract. For services that return job IDs, accept different field names or use different reference tokens, run an adapter that translates this request, polls the job and returns the video. You can also use the saved `request.json` directly in a custom Python integration. Its attachment paths are relative to the request directory.

## Self-hosted H3

The [HTTP profile](../configs/h3.yaml) and [local GPU profile](../configs/h3-local.yaml) use [CodeVideoModel](https://github.com/code-video-model/CodeVideoModel). Both accept 16:9 tasks of **5–15 whole seconds**, including [example 001](../examples/001/). The input may have multiple images. The planner must select exactly one image and include a silent 960 × 544 proxy at 24 fps. Use the H3 profile for both planning and generation.

Within one evolution run, both self-hosted H3 profiles generate one video at a time. Planning and judging can still run in parallel. The official APIs and general HTTP backend keep the concurrency set by `evolution.workers`.

Reelvolve runs the full shot in one model call. CodeVideoModel uses a [124-frame default](https://github.com/code-video-model/CodeVideoModel/blob/main/cvm/__init__.py). The adapter sets the frame count in an isolated process before the H3 runner loads. It leaves your checkout and the source proxy unchanged.

The [H3 video encoder](https://github.com/huggingface/diffusers/blob/90b4e34e79a86ec5e7f2437634fe95ecd2108796/src/diffusers/modular_pipelines/minimax_h3/before_encoder.py#L420-L444) requires `17n + 5` frames within its duration limit. For 5–14 seconds, the adapter pads the final frame when necessary and trims the result. For 15 seconds, rounding 360 frames up to 362 would exceed that limit. The adapter samples the full proxy at 23 fps, generates 345 frames at 24 fps, then retimes the picture and audio to 15 seconds. The delivered video has 360 frames at 24 fps. Longer requests may need more GPU memory and time.

### Prepare the GPU host

Set up CodeVideoModel and its MiniMax-H3 reference checkpoint in a separate environment using the upstream installation instructions. Make `ffprobe` available on that host. Configure the following variables for the process that starts the adapter.

```bash
export CVM_ROOT="/path/to/CodeVideoModel"
export CVM_PYTHON="/path/to/cvm-environment/bin/python"
export H3_MODEL_ROOT="/path/to/MiniMax-H3-ref2va"
export H3_TEXT_DEVICE="cuda:1"
export H3_GENERATION_DEVICE="cuda:0"

(cd "$CVM_ROOT" && "$CVM_PYTHON" -m inference.generate_video --help)
```

The CLI must accept `--code-video`, `--reference-image`, `--prompt-file`, `--model-root`, `--output`, `--text-device` and `--generation-device`. Adjust the devices for your machine.

### Serve requests from another machine

In a separate Reelvolve environment on the GPU host, install the server dependencies. Set a strong shared token in `REELVOLVE_VIDEO_API_KEY` on both machines before starting the service.

```bash
python -m pip install '.[server]'
python -m reelvolve.models.video.server --port 8090
```

The service binds to loopback and accepts one job at a time. If another client occupies the GPU, the service rejects the request with HTTP 409 and `The GPU is busy.` You can [resume the run](evolution.md#inspect-and-resume) when the GPU is free. If a submission times out or its status is unclear, check the service before resubmitting.

The request size limit is 128 MiB. For remote access, start an SSH tunnel from your inference machine and keep that session open.

```bash
ssh -N -L 8090:127.0.0.1:8090 user@gpu-host
```

On the inference machine, configure the language model and shared token in `.env` or your shell. Run the following command through the tunnel.

```bash
export REELVOLVE_VIDEO_URL="http://127.0.0.1:8090/generate"
reelvolve infer --config configs/h3.yaml \
  --task examples/001/task.json --output outputs/h3-remote
```

### Run generation on the same GPU host

Set the CodeVideoModel environment variables on the GPU host and use the local profile.

```bash
reelvolve infer --config configs/h3-local.yaml \
  --task examples/001/task.json --output outputs/h3-local
```

To separate planning and generation across machines without a running service, use `--stop-after plan` with the H3 profile, copy `request.json`, `images/` and `proxy.mp4` together, and use `reelvolve generate --config configs/h3-local.yaml --request request.json --output final.mp4` on the GPU host.
