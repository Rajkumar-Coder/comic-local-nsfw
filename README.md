# comic-local-nsfw

Local adult storybook pipeline for a Mac mini M4 with 16 GB unified memory. Phase 1 turns a story name, a chapter name, and a scene into ordered beats, one image per beat, an accept/reject step, and a chapter PDF. Ollama and ComfyUI stay on this machine. No cloud APIs.

People in every scene must be adults aged 21 or older.

## One-time setup

```bash
bash scripts/setup_local.sh
```

That installs Ollama if it is missing, pulls `qwen2.5:7b`, clones ComfyUI into `runtime/ComfyUI`, installs a Python 3.12 virtualenv with PyTorch, and downloads `RealVisXL_V5.0_fp16.safetensors` (about 6.5 GB) into `runtime/ComfyUI/models/checkpoints/`.

Check services:

```bash
.venv/bin/python scripts/orchestrate.py --check
```

## Run a chapter

Ollama should be running (`brew services start ollama`). ComfyUI can be closed; the orchestrator starts it on `127.0.0.1:8188` after the beat list is written, then unloads the chat model first so both are not resident together.

```bash
.venv/bin/python scripts/orchestrate.py \
  --story "After Hours" \
  --chapter "The Closed Shop" \
  --scene-file prompts/sample_bookstore_scene.txt
```

For each saved image the terminal asks:

```text
Accept this image? [a]ccept / [r]egenerate / [s]kip:
```

On a Mac, each image opens in Preview, then the terminal waits for your answer. Accepted images are collected into:

```text
outputs/after-hours/the-closed-shop/chapter.pdf
```

The beat list is `beats.json` in that same folder. Rejected tries stay on disk and are left out of the PDF.

Pass scene text inline with `--scene "..."`. `--accept-all` accepts every image without a prompt. `--max-beats 2` keeps only the first beats, which is useful for a short test.

To start ComfyUI yourself instead:

```bash
bash scripts/start_comfyui.sh
```

## What Phase 1 does

1. Ollama (`qwen2.5:7b`) converts the scene into JSON beats. Each beat has `beat_number`, `location`, `characters_present`, `clothing_state`, `expression`, `action`, `camera`, and `prompt_ready`.
2. ComfyUI renders `prompt_ready` with RealVisXL at 768×1024, 12 steps, so the checkpoint fits in 16 GB.
3. You accept, regenerate, or skip each image.
4. Pillow writes a chapter PDF: a title page, then one storybook page per accepted image with the beat caption under the picture.

Character face upload, multi-chapter story export, and panel pages with several frames are later phases.

## Layout

```text
prompts/      system prompt and the sample bookstore scene
workflows/    ComfyUI API graph for SDXL text-to-image
scripts/      setup, ComfyUI launcher, orchestrator
outputs/      generated chapters (not committed)
runtime/      ComfyUI and model weights (not committed)
config.json   local URLs, checkpoint name, sampler settings
```
