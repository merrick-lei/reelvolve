<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/readme/reelvolve-dark.svg">
    <img src="assets/readme/reelvolve.svg" width="238" alt="Reelvolve">
  </picture>
  <br>
  <sub>Recursively Self-Evolving Code&#8209;Video&nbsp;Agents</sub>
</h1>

<p align="center">
  <a href="https://reelvolve.github.io/"><img src="assets/readme/badges/project.svg" alt="Project Page"></a>
  <a href="#introduction" title="Watch introduction"><img src="assets/readme/badges/video.svg" alt="Intro Video"></a>
  <a href="https://arxiv.org/abs/2612.45391"><img src="assets/readme/badges/arxiv.svg" alt="arXiv 2612.45391"></a>
  <a href="#quick-start"><img src="assets/readme/badges/quick-start.svg" alt="Quick Start"></a>
</p>

<p align="center">Online Video BU, Tencent</p>

<p align="center"><strong>English</strong> &nbsp;|&nbsp; <a href="README_CN.md">中文</a></p>

<a name="introduction"></a>

https://github.com/user-attachments/assets/7b07328b-64d3-4840-b0e2-134ac31a70c4

## Method Overview

![Reelvolve framework. The improver revises the production program through experiments on the development set. The system uses the evaluation set to decide whether to adopt a revision. Knowledge carries over even when the revision is rejected.](assets/readme/method.png)

**Abstract** Code-video agents use 3D programs to stage scenes and render proxy videos that guide video foundation models. However, collaboration between code and video models still faces the dual challenges of under-following and over-following. The generated video may deviate from the interaction timing specified in code while faithfully reproducing the proxy video's crude appearance. This makes it difficult to handcraft a general strategy for deciding what code should explicitly control, to what extent, and how to convey these constraints to the video model. Thus, we propose **Reelvolve**, a framework for recursively self-evolving code-video agents. Reelvolve extends the role of code from expressing creative intent for individual scenes to supporting controlled experiments on video generation and encoding evolvable production strategies shared across tasks. This allows the division of control between code and the video model to evolve with experience. Within a hierarchical program evolution space, the agent uses evidence from its own experiments to choose the granularity of its revisions. It can refine behavioral instructions, develop reusable tools, or restructure workflows to jointly improve scene construction and video conditioning. Through dual inheritance of programs and knowledge, Reelvolve preserves both validated production capabilities and insights gained during exploration. We further introduce CVRSI-Bench to evaluate recursive self-improvement in code-video agents. Experiments show that Reelvolve improves both spatiotemporal control and video quality through evolution. Its overall score exceeds that of the initial agent by **7.1%** with MiniMax H3 and **6.0%** with Seedance 2.5.

## Qualitative Comparison

In *Alpine Crossing*, the camera must cut to a low angle at 3 s, a reverse shot at 6 s and an aerial view at 9 s. The figure compares MiniMax H3 outputs at matched timestamps. From top to bottom, the rows show direct generation (Proxy-free), the initial production program **F₀** and the final incumbent program **F★** after seven rounds of evolution.

![Alpine Crossing at 2, 4.5, 6.75, 8.5 and 11.25 seconds. Direct generation cuts to the low angle too late. With F₀, the train and rocks retain the simplified shapes of the proxy video. F★ preserves the shot sequence and renders finer detail.](assets/readme/evolution.png)

https://github.com/user-attachments/assets/b28b5adf-483e-4a64-83f7-a593eee597cd

## Quantitative Comparison

CVRSI-Bench covers 1,653 spatiotemporal requirements across 122 tasks. The development set contains 92 tasks and the evaluation set contains 30. We run seven rounds of program evolution independently for each video backbone. On the same evaluation set, we compare direct generation (Proxy-free), the initial production program (F₀) and the final incumbent program (F★).

For MiniMax H3, our default models were GPT-6.2 Sol (medium) for production (F), Claude Opus 5.5 (high) for the improver (M) and Gemini 4 Argon (high) for the judge (J). The levels indicate reasoning effort. With Seedance 2.5, we used GPT-6 Astra for production.

### MiniMax H3

| Method | Agent LLM | TC ↑ | MF ↑ | AR ↑ | VQ ↑ | Overall ↑ |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: |
| Proxy-free | — | 70.6 | 61.8 | 65.0 | 64.7 | 67.1 |
| Reelvolve F₀ | GPT-6.2 Sol | 87.5 | 60.1 | 46.4 | 65.7 | 71.7 |
| Reelvolve F★ | GPT-6.2 Sol | **88.1** | **62.9** | **66.4** | **68.6** | **76.8** |

### Seedance 2.5

| Method | Agent LLM | TC ↑ | MF ↑ | AR ↑ | VQ ↑ | Overall ↑ |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: |
| Proxy-free | — | 76.3 | 64.2 | 69.8 | 68.1 | 71.7 |
| Reelvolve F₀ | GPT-6 Astra | 89.0 | 63.1 | 62.9 | 68.9 | 76.6 |
| Reelvolve F★ | GPT-6 Astra | **93.3** | **66.4** | **70.8** | **70.8** | **81.2** |

TC (Task and Control Compliance) · MF (Motion Fidelity) · AR (Appearance Realization) · VQ (Visual Quality)

Compared with F₀, F★ improves the overall score by **5.1 points** with MiniMax H3 and **4.6 points** with Seedance 2.5.

**CVRSI-Bench will be released soon.**

[Prepare a local benchmark](benchmarks/cvrsi_bench/README.md) · [Evaluation protocol](docs/evaluation.md#read-scores)

## Quick Start

An example is available in [`examples/001/`](examples/001/).

Use Python 3.12 with `sandbox-exec` on macOS or Bubblewrap on Linux. Run these commands from the project root to install Reelvolve and check the task locally without calling a model.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install .
python -m playwright install chromium

reelvolve infer --check \
    --config configs/minimax.yaml \
    --task examples/001/task.json
```

Pass the directory of any saved [production program F](programs/README.md) to `--program`. If `<run>` is your [evolution output directory](docs/evolution.md#inspect-and-resume), use `<run>/programs/f1` for the first promoted generation or `<run>/best` for the final incumbent.

The default video backend is the [official MiniMax H3 API](docs/backends.md#minimax-h3). Copy [`.env.example`](.env.example) to `.env` in the project root and fill in the following fields. Reelvolve reads `.env` from the working directory and skips blank values.

```dotenv
REELVOLVE_LLM_BASE_URL=https://your-provider.example/v1
REELVOLVE_LLM_MODEL=your-model-id
REELVOLVE_LLM_API_KEY=your-language-model-key
MINIMAX_API_KEY=your-minimax-key
```

Use the endpoint and model ID supplied by your [vision-language model provider](docs/inference.md#model-access). Leave `REELVOLVE_LLM_API_KEY` blank if authentication is optional. The following example uses [F₀](programs/f0). Calls to both services may incur charges.

```bash
PROGRAM=programs/f0
reelvolve infer \
    --config configs/minimax.yaml \
    --task examples/001/task.json \
    --program "$PROGRAM" \
    --output outputs/001
```

The video is saved to `outputs/001/final.mp4`. See the [step-by-step guide](docs/quick-start.md) to inspect the 3D proxy and evaluate the video.

| Goal | Command | Guide |
| --- | --- | --- |
| Generate a video | `reelvolve infer` | [Inference](docs/inference.md) · [Video backends](docs/backends.md) |
| Score a video | `reelvolve evaluate` | [Evaluation](docs/evaluation.md) |
| Improve a program | `reelvolve evolve` | [Evolution](docs/evolution.md) |
| Replay selection | `reelvolve replay` | [Offline replay](docs/evolution.md#offline-replay-and-inference) |

## Cite this work

```bibtex
@misc{lei2026reelvolve,
  title         = {{Reelvolve}: Recursively Self-Evolving Code-Video Agents},
  author        = {Merrick Lei and Yujia Zhang and Longbin Ji and Kaifei Wang
                   and Xiaodi Li and Le Wang and Quande Liu and Xi Chen},
  year          = {2026},
  eprint        = {2612.45391},
  archivePrefix = {arXiv},
  primaryClass  = {cs.AI},
  url           = {https://arxiv.org/abs/2612.45391}
}
```

<sub>Contact&nbsp;&nbsp;<merricklei@163.com> · <yujiazhang@tencent.com></sub>
