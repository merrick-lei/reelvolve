<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/readme/reelvolve-dark.svg">
    <img src="assets/readme/reelvolve.svg" width="238" alt="Reelvolve">
  </picture>
  <br>
  <sub>递归自演化的代码视频智能体</sub>
</h1>

<p align="center">
  <a href="https://reelvolve.github.io/"><img src="assets/readme/badges/project.svg" alt="项目主页"></a>
  <a href="#introduction" title="观看方法短片"><img src="assets/readme/badges/video.svg" alt="方法介绍视频"></a>
  <a href="https://arxiv.org/abs/2612.45391"><img src="assets/readme/badges/arxiv.svg" alt="arXiv 2612.45391"></a>
  <a href="#快速上手"><img src="assets/readme/badges/quick-start.svg" alt="快速上手"></a>
</p>

<p align="center">Online Video BU, Tencent</p>

<p align="center"><a href="README.md">English</a> &nbsp;|&nbsp; <strong>中文</strong></p>

<a name="introduction"></a>

https://github.com/user-attachments/assets/7b07328b-64d3-4840-b0e2-134ac31a70c4

## 方法概览

![Reelvolve 方法框架。改进器根据开发集上的实验修订制作程序。系统在评估集上进行跨任务比较，决定是否采用候选程序。即使候选程序未被采用，本轮积累的知识也会传给下一轮。](assets/readme/method.png)

**摘要**　代码视频智能体使用三维程序编排场景，渲染出代理视频来引导视频基础模型。然而，代码与视频模型的协作仍面临遵循不足和过度遵循的双重挑战。生成的视频可能偏离代码规定的交互时序，却又忠实地复现代理视频的粗糙外观。因此，很难靠人工设计一套通用策略，统一决定哪些内容应由代码显式控制、控制到何种程度，以及如何将这些约束传递给视频模型。为此，我们提出 **Reelvolve**，一种递归自演化的代码视频智能体框架。Reelvolve 拓展了代码的作用。智能体既能用代码表达单个场景的创作意图，也能用它对视频生成过程开展受控实验，并将跨任务共享的制作策略写成可演化的程序。由此，代码与视频模型之间的控制分工可以随经验积累而演化。在层级化的程序演化空间中，智能体依据自主实验获得的证据选择修改粒度。它可以调整行为指令、开发可复用工具或重构工作流程，协同改进场景构建与视频生成条件的组织方式。通过程序与知识的双重继承，Reelvolve 能够保留经过验证的制作能力和探索中积累的经验。我们还提出了 CVRSI-Bench，用于评估代码视频智能体的递归自改进能力。实验表明，Reelvolve 通过程序演化同时提升了时空控制能力和视频质量。使用 MiniMax H3 和 Seedance 2.5 时，其综合得分较初始智能体分别提升了 **7.1%** 和 **6.0%**。

## 定性对比

《高山双列车》要求在第 3、6 和 9 秒分别切到仰拍、反打和航拍。下图按时间对齐了 MiniMax H3 的三组结果。第一行是直接生成（Proxy-free）的结果，第二行和第三行分别使用初始制作程序 **F₀** 和七轮演化后保留的主干程序 **F★**。

![《高山双列车》在 2、4.5、6.75、8.5 和 11.25 秒的画面。直接生成的仰拍镜头出现得太晚。F₀ 生成的列车和岩石保留了代理视频中的简化外形。F★ 保持了镜头顺序，画面细节更丰富。](assets/readme/evolution.png)

https://github.com/user-attachments/assets/b28b5adf-483e-4a64-83f7-a593eee597cd

## 定量对比

CVRSI-Bench 包含 122 道任务和 1,653 项时空控制要求。开发集包含 92 道任务，评估集包含 30 道任务。我们针对两种视频模型各自独立进行了七轮程序演化，并在同一评估集上比较直接生成（Proxy-free）、初始制作程序（F₀）和最终保留的主干程序（F★）。

MiniMax H3 实验中，制作智能体（F）默认使用 GPT-6.2 Sol（medium），改进器（M）使用 Claude Opus 5.5（high），评判器（J）使用 Gemini 4 Argon（high）。medium 和 high 表示推理强度。Seedance 2.5 实验中的制作智能体使用 GPT-6 Astra。

### MiniMax H3

| 方法 | 智能体语言模型 | TC ↑ | MF ↑ | AR ↑ | VQ ↑ | 综合得分 ↑ |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: |
| Proxy-free | — | 70.6 | 61.8 | 65.0 | 64.7 | 67.1 |
| Reelvolve F₀ | GPT-6.2 Sol | 87.5 | 60.1 | 46.4 | 65.7 | 71.7 |
| Reelvolve F★ | GPT-6.2 Sol | **88.1** | **62.9** | **66.4** | **68.6** | **76.8** |

### Seedance 2.5

| 方法 | 智能体语言模型 | TC ↑ | MF ↑ | AR ↑ | VQ ↑ | 综合得分 ↑ |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: |
| Proxy-free | — | 76.3 | 64.2 | 69.8 | 68.1 | 71.7 |
| Reelvolve F₀ | GPT-6 Astra | 89.0 | 63.1 | 62.9 | 68.9 | 76.6 |
| Reelvolve F★ | GPT-6 Astra | **93.3** | **66.4** | **70.8** | **70.8** | **81.2** |

TC（任务与控制遵循度） · MF（运动保真度） · AR（外观实现度） · VQ（视觉质量）

与 F₀ 相比，F★ 在 MiniMax H3 和 Seedance 2.5 上的综合得分分别提高了 **5.1 分** 和 **4.6 分**。

**CVRSI-Bench 即将发布。**

[准备本地数据](benchmarks/cvrsi_bench/README.md) · [评分协议](docs/evaluation.md#read-scores)

## 快速上手

示例位于 [`examples/001/`](examples/001/)。

使用 Python 3.12。macOS 需提供 `sandbox-exec`，Linux 需安装 Bubblewrap。在项目根目录执行以下命令，安装 Reelvolve 并在本地检查任务。检查过程不调用模型。

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install .
python -m playwright install chromium

reelvolve infer --check \
    --config configs/minimax.yaml \
    --task examples/001/task.json
```

用 `--program` 指定自己演化出的任意一代[制作程序 F](programs/README.md)。假设[演化输出目录](docs/evolution.md#inspect-and-resume)为 `<run>`，`<run>/programs/f1` 对应首次晋升的程序，`<run>/best` 对应最终保留的主干程序。

默认视频服务为 [MiniMax H3 官方 API](docs/backends.md#minimax-h3)。将 [`.env.example`](.env.example) 复制为项目根目录下的 `.env`，填写以下字段。Reelvolve 从运行命令的目录自动读取该文件，空值会被跳过。

```dotenv
REELVOLVE_LLM_BASE_URL=https://your-provider.example/v1
REELVOLVE_LLM_MODEL=your-model-id
REELVOLVE_LLM_API_KEY=your-language-model-key
MINIMAX_API_KEY=your-minimax-key
```

请使用[视觉语言模型服务](docs/inference.md#model-access)提供的实际地址和模型 ID。若该服务无需密钥，留空 `REELVOLVE_LLM_API_KEY`。下面以 [F₀](programs/f0) 为例，生成时会调用语言模型和视频服务，可能产生费用。

```bash
PROGRAM=programs/f0
reelvolve infer \
    --config configs/minimax.yaml \
    --task examples/001/task.json \
    --program "$PROGRAM" \
    --output outputs/001
```

成片保存在 `outputs/001/final.mp4`。参阅[分步指南](docs/quick-start.md)，查看三维代理视频并评测成片。

| 用途 | 命令 | 指南 |
| --- | --- | --- |
| 生成视频 | `reelvolve infer` | [推理](docs/inference.md) · [视频服务](docs/backends.md) |
| 评测成片 | `reelvolve evaluate` | [评测](docs/evaluation.md) |
| 演化程序 | `reelvolve evolve` | [演化](docs/evolution.md) |
| 回放选优 | `reelvolve replay` | [离线回放](docs/evolution.md#offline-replay-and-inference) |

## 引用本工作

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

<sub>联系邮箱&nbsp;&nbsp;<merricklei@163.com> · <yujiazhang@tencent.com></sub>
