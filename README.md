<h2 align="center">Code2LiveDeck: Agentic Generation of Dynamic Presentations</h2>

<p align="center">
  <a href="https://ruize-ma.github.io/Code2LiveDeck/"><img src="https://img.shields.io/badge/Project_Page-467168?style=flat-square" alt="Project Page"></a>
  <a href="https://arxiv.org/abs/2612.11425"><img src="https://img.shields.io/badge/arXiv-40464d?style=flat-square&logo=arxiv&logoColor=white" alt="arXiv"></a>
  <a href="https://huggingface.co/NJURuizeMa/LiveDeck-27B-SFT"><img src="https://img.shields.io/badge/Models-40464d?style=flat-square&logo=huggingface" alt="Models"></a>
  <a href="#data"><img src="https://img.shields.io/badge/Dataset-40464d?style=flat-square&logo=huggingface" alt="Dataset"></a>
  <a href="https://github.com/ZUOHS/LiveDeckBench"><img src="https://img.shields.io/badge/Benchmark-40464d?style=flat-square&logo=github&logoColor=white" alt="Benchmark"></a>
</p>

**LiveDeck** generates dynamic HTML presentations from natural-language requests. An agent writes code, renders slides, inspects screenshots, and revises the result using browser feedback. The output is a `deck.html` presentation with its local assets, including animations and audience-controlled interactions.

![LiveDeck framework](assets/main-figure.webp)

Try the [interactive showcases](https://ruize-ma.github.io/Code2LiveDeck/#showcase). This repository contains the inference agent and its six tools.

## Quick start

Use Python 3.10 or later on Linux or macOS. On Windows, use WSL. The agent needs an OpenAI-compatible vision-language model server with tool calling; model serving can run on a separate GPU machine.

```bash
git clone --single-branch --branch main https://github.com/Ruize-Ma/Code2LiveDeck.git
cd Code2LiveDeck
python -m venv .venv
source .venv/bin/activate
python -m pip install -e .
python -m playwright install chromium
```

On a Linux machine without Chromium system libraries, install them with `python -m playwright install --with-deps chromium`. Install a CJK font such as Noto Sans CJK for Chinese presentations.

Start the model server as described under [Models](#models), then generate a presentation:

```bash
code2livedeck \
  --prompt-file examples/solar_system.txt \
  --output outputs/solar_system
```

For Chinese, use `examples/solar_system_zh.txt`. You can also supply a request directly:

```bash
code2livedeck \
  --prompt "Create a three-slide interactive presentation about orbital motion using Canvas and SVG, without generated images." \
  --output outputs/orbits
```

The defaults connect to `http://127.0.0.1:8000/v1` and select the served model name `livedeck-27b-sft`. To use another endpoint, pass `--base-url` and `--model`. Set `MODEL_API_KEY` in your environment when the endpoint requires authentication. Credentials are not command-line arguments or part of the generated presentation.

Serve a completed presentation locally:

```bash
python -m http.server 8080 --directory outputs/solar_system
```

Open `http://localhost:8080/deck.html` in a browser.

## Models

[**LiveDeck-27B-SFT**](https://huggingface.co/NJURuizeMa/LiveDeck-27B-SFT) is based on Qwen3.8-27B and fine-tuned on our trajectory SFT data.

Start the model with vLLM in your GPU environment:

```bash
bash scripts/serve.sh
```

See the [model card](https://huggingface.co/NJURuizeMa/LiveDeck-27B-SFT#serving) for serving requirements and configuration.

## Agent loop and tools

The agent can read and write files, make exact edits, execute workspace commands, inspect images, and request image generation. The same model receives its rendered screenshots as image inputs. The browser helpers render individual slides and exercise controls such as clicks, sliders, drags, and keyboard navigation.

The output directory contains:

```text
deck.html       Interactive presentation
assets/         Images and other local assets
plan.md         Authoring plan, when created by the agent
shots/          Rendered slide images and browser observations
runtime/        Browser helpers available to the agent
_trace/         Local conversation state and execution records
```

To resume an interrupted task, use the same prompt and output directory:

```bash
code2livedeck \
  --prompt-file examples/solar_system.txt \
  --output outputs/solar_system \
  --resume
```

`--max-rounds` limits model turns; its default of `0` allows the agent to finish naturally. `--max-tokens` defaults to 131,072, with the client reducing the output budget as the conversation approaches the server's context limit. Use `code2livedeck --help` for the complete options.

Image generation is optional. For prompts needing generated images, configure an OpenAI-compatible image generation endpoint using `IMAGE_GENERATION_ENDPOINT`, `IMAGE_GENERATION_MODEL`, and `IMAGE_GENERATION_API_KEY`; `.env.example` lists these variables. The CLI reads the process environment and does not automatically load `.env` files. The supplied examples use browser-native graphics and require no image service.

The agent executes model-generated commands. Run it in a dedicated environment with only the credentials and files it needs. The local backend applies workspace checks; it is not an operating-system security boundary. Local traces can contain prompts, generated content, and endpoint information. Share the presentation and assets rather than the entire task directory when those records should remain private.

## Repository layout

```text
code2livedeck/
  agent.py              Model/tool loop and task resumption
  client.py             Streaming API client and image-message handling
  cli.py                Command-line interface
  tools.py              Six authoring tools
  local_process.py      Workspace command execution
  py_guard/             Python subprocess restrictions
  prompts/              System prompt and tool definitions
  runtime/              Slide rendering and interaction probes
scripts/serve.sh         Model-server launch recipe
examples/               English and Chinese presentation requests
tests/                  Agent, client, and tool tests
```

## Paper

[**Code2LiveDeck: Agentic Generation of Dynamic Presentations**](https://arxiv.org/abs/2612.11425). arXiv:2612.11425, 2026.

```bibtex
@misc{ma2026code2livedeck,
  title = {{Code2LiveDeck}: Agentic Generation of Dynamic Presentations},
  author = {Ruize Ma and Haosheng Zuo and Mingyu Pei and Yilei Jiang and Zheng Ma and Jiatong He and Hao Zheng and Zongpu Zhang and Bo Wang and Yi Feng and Chuanyi Li and Vincent Ng and Xin Wang and Wenxiu Sun and Xiangyu Yue and Zhen Wu and Jianbing Zhang and Xinyu Dai and Lewei Lu},
  year = {2026},
  eprint = {2612.11425},
  archivePrefix = {arXiv},
  primaryClass = {cs.AI},
  url = {https://arxiv.org/abs/2612.11425}
}
```

## Data

LiveDeck-SFT-8k will be linked here when released.

## Benchmark

[**LiveDeckBench**](https://github.com/ZUOHS/LiveDeckBench) evaluates the visual quality and runtime behavior of dynamic HTML presentations through browser execution.

## Development

```bash
python -m pip install -e '.[dev]'
python -m pytest
python -m build
```

## Contact and license

Contact Ruize Ma at [ruizema@smail.nju.edu.cn](mailto:ruizema@smail.nju.edu.cn).

The agent code is released under [Apache-2.0](LICENSE). Model weights retain the license supplied with their model repository. Third-party packages retain their own licenses.
