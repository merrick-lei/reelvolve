# Video programs

A program chooses how to stage the scene and how to describe the final video. Select it by directory with `reelvolve infer --program /path/to/program`. Start with [f0](f0) for a one-session implementation of each stage.

```text
program/
├── f_code/
│   ├── instruction.md
│   ├── policy.py
│   ├── lib/                 optional JavaScript modules
│   └── tools/               optional scene utilities
└── f_video/
    ├── instruction.md
    └── policy.py
```

Keep the program self-contained. Regular files, including helper modules, contribute to the program fingerprint. Symbolic links are rejected. The runtime reads a temporary copy of the program and creates a separate working directory for each stage.

## Scene stage

[`build_proxy(task, base)`](f0/f_code/policy.py) receives `prompt`, `duration_seconds`, `aspect_ratio`, `reference_images` and `reference_images_jpeg`. Reference paths are relative to `base.workspace`.

Write the scene in `case/` and an optional UTF-8 `handoff.txt` of at most 30,000 characters next to it. The renderer provides Three.js at `../vendor/three.module.js`. The page must expose `window.reconstruction.pause()`, `seek(t)` and `getCameraState()`. A seek must produce the same pixels every time for a given time in seconds. The camera state contains `position`, `quaternion` and `fov`.

| Tool | Purpose |
| --- | --- |
| `file_editor`, `glob`, `grep`, `terminal` | Inspect and edit the scene in the isolated workspace |
| `preview` | Render up to 16 sample times or frame numbers |
| `render_video` | Render a complete draft and return a contact sheet |
| `view_frames` | Inspect the latest draft, optionally with a crop |
| `deliver` | Check for source changes and compare the encoded draft against a second render |

A successful delivery ends the stage. On an early close, the last complete draft is used if one exists. The delivery status records the difference.

## Request stage

[`plan_video(task, base)`](f0/f_video/policy.py) also receives `char_budget` and `artifact`. The latter contains the delivery status, render settings, handoff text and the path of a contact sheet when available.

Use `view_proxy` and `read_source` for inspection. `submit` accepts `text`, `use_proxy` and `images`, a list of distinct one-based indices into the original references. For example, `images=[3, 1]` assigns `[@Image1]` to the third input and `[@Image2]` to the first. Refer to an attached proxy as `[@Video1]`. The text limit is 7,000 characters.

Submission validates and saves a plan locally. Only the video backend can send the plan for generation. A policy can call `base.call("fallback")` to use the original text and references without a proxy when the general profile allows it.

## Runtime interface

- `base.read(name)` reads a UTF-8 file relative to the stage directory inside the program.
- `base.image(path)` converts a PNG or JPEG inside the workspace to a multimodal message item.
- `base.run_agent(instruction=..., message=[...], name="main", tools=None)` runs a session. Use different names for independent conversations. Named sessions share the stage workspace and limits.
- `base.call(tool, **kwargs)` invokes a stage tool directly. Check `ok` before using a result. The `budget` tool is available in both stages.

Run only programs you trust. A program can send instructions, workspace content and images to your selected model through the agent tools.
