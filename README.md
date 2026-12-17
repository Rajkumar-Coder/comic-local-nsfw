# comic-local-nsfw

Local adult storybook pipeline for a Mac mini M4 with 16 GB unified memory. A story name, chapter name, and scene become ordered beats, one page per beat, an accept/reject step, and a chapter PDF. Later beats follow the last accepted image. Registered adult faces stay on IP-Adapter FaceID Plus V2. Ollama and ComfyUI stay on this machine. No cloud APIs.

People in every scene must be adults aged 21 or older.

## One-time setup

```bash
bash scripts/setup_local.sh
```

That installs Ollama if it is missing, pulls `qwen2.5:7b`, clones ComfyUI into `runtime/ComfyUI`, installs a Python 3.12 virtualenv with PyTorch, and downloads `RealVisXL_V5.0_fp16.safetensors` (about 6.5 GB). It also installs IP-Adapter FaceID Plus V2: the SDXL adapter, its LoRA, CLIP-ViT-H, and the InsightFace `buffalo_l` pack.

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

From the second beat on, the last accepted image is the img2img reference at denoise 0.58, so clothing, sleeves, and the room stay put. Omit `--faces` and the run stays on that path with no face adapter. One person stays one 768×1024 panel. Two people are drawn one at a time and placed side by side, and each later beat continues from that person's own panel.

To start ComfyUI yourself instead:

```bash
bash scripts/start_comfyui.sh
```

## Phase 2: clothing, faces, collage, captions

Register face photos in `characters/registry.json`. Each entry is a name, an image path, and an optional portrait prompt used only when that file is missing. The first name is the person on the left. Ishika and Madhan are the sample pair. Point the registry at your own adult photos instead of generating them.

```bash
.venv/bin/python scripts/orchestrate.py \
  --story "After Hours" \
  --chapter "The Closed Shop" \
  --scene-file prompts/sample_bookstore_scene.txt \
  --faces characters/registry.json \
  --max-beats 2 \
  --accept-all
```

That command is the continuity test. It locks Ishika's clause, including `short sleeves ending above the elbow`, into every beat. If a later action opens a garment, only that person's clause changes. Ishika and Madhan are each rendered alone with FaceID Plus V2 (CPU InsightFace) on a tight crop of the reference face, then placed side by side. Beat 2 is a collage: that side-by-side page, plus a closer crop of the same panels. The next beat continues from each person's own panel, so a sleeve change on one person cannot repaint the other. ComfyUI unloads weights between panels. Ollama is unloaded before ComfyUI starts.

Captions may be Tamil, English, or Tanglish. They are stored on the beat and drawn under the page with Tamil Sangam MN.

A beat sets `"layout": "collage"` when it needs both a wider view and a face close-up. Anything else stays one panel.

## What the pipeline does

1. Ollama (`qwen2.5:7b`) converts the scene into JSON beats. Each beat has `beat_number`, `location`, `characters_present`, `clothing_state`, `expression`, `action`, `camera`, `prompt_ready`, `layout`, and `caption`.
2. Exact clothing clauses from the scene are copied forward unless that person's action opens or removes a garment.
3. ComfyUI renders with RealVisXL at 768×1024, 12 steps. A beat with two people renders each adult alone, then stitches the panels. Later beats use that person's last accepted panel as the img2img reference. Registered faces use IP-Adapter FaceID Plus V2. A collage adds a closer crop of those same panels.
4. You accept, regenerate, or skip each page.
5. Pillow writes a chapter PDF: a title page, then one storybook page per accepted image with the caption under the picture.

Multi-chapter story export is a later phase.

## Layout

```text
prompts/      system prompt and the sample bookstore scene
characters/   face registry; generated photos stay untracked
workflows/    ComfyUI API graph for SDXL text-to-image
scripts/      setup, ComfyUI launcher, orchestrator
outputs/      generated chapters (not committed)
runtime/      ComfyUI, FaceID weights, and checkpoints (not committed)
config.json   local URLs, checkpoint name, sampler and continuity settings
```
