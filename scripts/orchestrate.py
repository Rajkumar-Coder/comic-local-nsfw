#!/usr/bin/env python3
"""Turn a story chapter into accepted panel images and a chapter PDF.

Everything talks to local Ollama and local ComfyUI only.
"""

from __future__ import annotations

import argparse
import ast
import copy
import json
import os
import random
import re
import shutil
import subprocess
import sys
import textwrap
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REQUIRED_BEAT_FIELDS = (
    "beat_number",
    "location",
    "characters_present",
    "clothing_state",
    "expression",
    "action",
    "camera",
    "prompt_ready",
)
MINOR_MARKERS = (
    "loli",
    "shota",
    "underage",
    "preteen",
    "pre-teen",
    "child porn",
    "years old child",
)


def load_config(path: Path) -> dict:
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def slug(value: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "-", value.strip().lower()).strip("-")
    return cleaned or "untitled"


def http_json(method: str, url: str, payload: dict | None = None, timeout: float = 600) -> dict:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"} if data else {},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read().decode("utf-8")
    return json.loads(raw) if raw else {}


def http_bytes(url: str, timeout: float = 120) -> bytes:
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return response.read()


def ollama_up(cfg: dict) -> bool:
    try:
        http_json("GET", cfg["ollama_url"].rstrip("/") + "/api/tags", timeout=5)
        return True
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
        return False


def comfy_up(cfg: dict) -> bool:
    try:
        http_json("GET", cfg["comfy_url"].rstrip("/") + "/system_stats", timeout=5)
        return True
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
        return False


def extract_json(text: str) -> dict:
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```(?:json)?\s*", "", stripped)
        stripped = re.sub(r"\s*```$", "", stripped)
    start = stripped.find("{")
    end = stripped.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("Ollama did not return a JSON object")
    parsed = json.loads(stripped[start : end + 1])
    if isinstance(parsed, list):
        return {"beats": parsed}
    return parsed


def scene_is_disallowed(scene: str) -> bool:
    lowered = scene.lower()
    return any(marker in lowered for marker in MINOR_MARKERS)


def beats_from_ollama(cfg: dict, story: str, chapter: str, scene: str) -> list[dict]:
    system = (ROOT / "prompts" / "beat_system.txt").read_text(encoding="utf-8")
    user = (
        f"Story name: {story}\n"
        f"Chapter name: {chapter}\n\n"
        f"Scene:\n{scene.strip()}\n"
    )
    url = cfg["ollama_url"].rstrip("/") + "/api/chat"
    payload = {
        "model": cfg["ollama_model"],
        "stream": False,
        "format": "json",
        "keep_alive": "10m",
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "options": {"temperature": 0.3},
    }
    print(f"Asking {cfg['ollama_model']} for beats...")
    result = http_json("POST", url, payload, timeout=600)
    content = result.get("message", {}).get("content", "")
    parsed = extract_json(content)
    if parsed.get("error"):
        raise SystemExit(parsed["error"])
    beats = parsed.get("beats")
    if not isinstance(beats, list) or not beats:
        repair = http_json(
            "POST",
            url,
            {
                **payload,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                    {"role": "assistant", "content": content},
                    {
                        "role": "user",
                        "content": "That was not a JSON object with a non-empty beats array. Return the beats JSON only.",
                    },
                ],
            },
            timeout=600,
        )
        parsed = extract_json(repair.get("message", {}).get("content", ""))
        if parsed.get("error"):
            raise SystemExit(parsed["error"])
        beats = parsed.get("beats")
    if not isinstance(beats, list) or not beats:
        raise SystemExit("Ollama returned no beats")
    return [normalize_beat(beat, index) for index, beat in enumerate(beats, start=1)]


def as_text(value) -> str:
    if isinstance(value, list):
        return "; ".join(str(item).strip() for item in value)
    text = str(value).strip()
    if text.startswith("[") and text.endswith("]"):
        try:
            parsed = ast.literal_eval(text)
        except (SyntaxError, ValueError):
            return text
        if isinstance(parsed, list):
            return "; ".join(str(item).strip() for item in parsed)
    return text


def normalize_beat(beat: dict, index: int) -> dict:
    if not isinstance(beat, dict):
        raise SystemExit(f"Beat {index} is not an object")
    missing = [field for field in REQUIRED_BEAT_FIELDS if field not in beat]
    if missing:
        raise SystemExit(f"Beat {index} is missing {', '.join(missing)}")
    people = beat["characters_present"]
    if isinstance(people, str):
        people = [people]
    if not isinstance(people, list) or not people:
        raise SystemExit(f"Beat {index} has no characters_present")
    prompt = str(beat["prompt_ready"]).strip()
    if scene_is_disallowed(prompt) or scene_is_disallowed(json.dumps(people)):
        raise SystemExit("Refusing a beat that depicts a minor")
    beat = dict(beat)
    beat["beat_number"] = int(beat["beat_number"])
    beat["characters_present"] = [as_text(person) for person in people]
    for field in ("location", "clothing_state", "expression", "action", "camera", "prompt_ready"):
        beat[field] = as_text(beat[field])
    return beat


def stop_ollama(cfg: dict) -> None:
    print(f"Unloading {cfg['ollama_model']} so image generation can use memory...")
    subprocess.run(["ollama", "stop", cfg["ollama_model"]], check=False, capture_output=True)


def ensure_comfy(cfg: dict) -> subprocess.Popen | None:
    if comfy_up(cfg):
        print(f"ComfyUI is already running at {cfg['comfy_url']}")
        return None
    comfy_dir = ROOT / cfg["comfy_dir"]
    python = comfy_dir / ".venv" / "bin" / "python"
    main_py = comfy_dir / "main.py"
    checkpoint = comfy_dir / "models" / "checkpoints" / cfg["checkpoint"]
    if not python.exists() or not main_py.exists():
        raise SystemExit("ComfyUI is not installed. Run: bash scripts/setup_local.sh")
    if not checkpoint.exists() or checkpoint.stat().st_size < 1_000_000_000:
        raise SystemExit(f"Checkpoint missing: {checkpoint}. Run: bash scripts/setup_local.sh")
    log_path = ROOT / "outputs" / "comfyui.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_handle = log_path.open("a", encoding="utf-8")
    print(f"Starting ComfyUI. Log: {log_path}")
    env = dict(os.environ)
    env["PYTORCH_ENABLE_MPS_FALLBACK"] = "1"
    env["PYTORCH_MPS_HIGH_WATERMARK_RATIO"] = "0.0"
    process = subprocess.Popen(
        [str(python), "main.py", "--listen", "127.0.0.1", "--port", "8188", "--force-fp16"],
        cwd=comfy_dir,
        env=env,
        stdout=log_handle,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    deadline = time.time() + 180
    while time.time() < deadline:
        if process.poll() is not None:
            raise SystemExit(f"ComfyUI exited early. See {log_path}")
        if comfy_up(cfg):
            print("ComfyUI is ready.")
            return process
        time.sleep(2)
    raise SystemExit(f"ComfyUI did not open {cfg['comfy_url']} within 180s. See {log_path}")


def build_workflow(cfg: dict, prompt: str, seed: int, prefix: str) -> dict:
    workflow = json.loads((ROOT / cfg["workflow"]).read_text(encoding="utf-8"))
    workflow = copy.deepcopy(workflow)
    workflow["4"]["inputs"]["ckpt_name"] = cfg["checkpoint"]
    workflow["5"]["inputs"]["width"] = int(cfg["width"])
    workflow["5"]["inputs"]["height"] = int(cfg["height"])
    workflow["6"]["inputs"]["text"] = prompt
    workflow["7"]["inputs"]["text"] = cfg["negative_prompt"]
    workflow["3"]["inputs"]["seed"] = seed
    workflow["3"]["inputs"]["steps"] = int(cfg["steps"])
    workflow["3"]["inputs"]["cfg"] = float(cfg["cfg"])
    workflow["3"]["inputs"]["sampler_name"] = cfg["sampler"]
    workflow["3"]["inputs"]["scheduler"] = cfg["scheduler"]
    workflow["9"]["inputs"]["filename_prefix"] = prefix
    return workflow


def generate_image(cfg: dict, prompt: str, dest: Path, prefix: str) -> Path:
    seed = random.randint(1, 2_147_483_647)
    workflow = build_workflow(cfg, prompt, seed, prefix)
    base = cfg["comfy_url"].rstrip("/")
    queued = http_json("POST", base + "/prompt", {"prompt": workflow}, timeout=60)
    if queued.get("node_errors"):
        raise SystemExit(f"ComfyUI rejected the workflow: {queued['node_errors']}")
    prompt_id = queued.get("prompt_id")
    if not prompt_id:
        raise SystemExit(f"ComfyUI did not queue the image: {queued}")
    print(f"Queued {prompt_id} seed {seed}")
    deadline = time.time() + 900
    images = None
    while time.time() < deadline:
        history = http_json("GET", base + "/history/" + prompt_id, timeout=30)
        entry = history.get(prompt_id)
        if entry:
            status = entry.get("status", {})
            if status.get("status_str") == "error":
                raise SystemExit(f"ComfyUI failed this image: {status}")
            outputs = entry.get("outputs", {})
            for node in outputs.values():
                found = node.get("images") if isinstance(node, dict) else None
                if found:
                    images = found
                    break
            if images:
                break
        time.sleep(2)
    if not images:
        raise SystemExit("Timed out waiting for ComfyUI")
    image = images[0]
    query = urllib.parse.urlencode(
        {
            "filename": image["filename"],
            "subfolder": image.get("subfolder", ""),
            "type": image.get("type", "output"),
        }
    )
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(http_bytes(base + "/view?" + query))
    print(f"Saved {dest}")
    return dest


def choose(path: Path, accept_all: bool) -> str:
    if accept_all:
        print(f"Accepted {path}")
        return "accept"
    if sys.platform == "darwin" and sys.stdin.isatty():
        subprocess.run(["open", str(path)], check=False)
    while True:
        answer = input("Accept this image? [a]ccept / [r]egenerate / [s]kip: ").strip().lower()
        if answer in {"a", "accept", "y", "yes"}:
            return "accept"
        if answer in {"r", "regenerate", "retry", "n", "no"}:
            return "regenerate"
        if answer in {"s", "skip"}:
            return "skip"
        print("Type a, r, or s.")


def load_font(size: int):
    from PIL import ImageFont

    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def make_pdf(story: str, chapter: str, accepted: list[tuple[dict, Path]], dest: Path) -> None:
    from PIL import Image, ImageDraw

    pages = []
    title = Image.new("RGB", (768, 1024), "white")
    draw = ImageDraw.Draw(title)
    title_font = load_font(36)
    body_font = load_font(22)
    draw.text((48, 360), story, fill="black", font=title_font)
    draw.text((48, 430), chapter, fill="black", font=body_font)
    draw.text((48, 500), f"{len(accepted)} accepted page(s)", fill="black", font=body_font)
    pages.append(title)

    for beat, image_path in accepted:
        panel = Image.open(image_path).convert("RGB")
        caption_height = 180
        page = Image.new("RGB", (panel.width, panel.height + caption_height), "white")
        page.paste(panel, (0, 0))
        draw = ImageDraw.Draw(page)
        caption = (
            f"Beat {beat['beat_number']}  ·  {beat['camera']}\n"
            f"{beat['location']}\n"
            f"{beat['action']}"
        )
        wrapped = "\n".join(textwrap.wrap(caption, width=64, replace_whitespace=False))
        draw.multiline_text((24, panel.height + 16), wrapped, fill="black", font=body_font, spacing=6)
        pages.append(page)

    dest.parent.mkdir(parents=True, exist_ok=True)
    pages[0].save(dest, "PDF", save_all=True, append_images=pages[1:], resolution=72.0)
    print(f"Wrote {dest}")


def check_environment(cfg: dict) -> int:
    print(f"Ollama: {'yes' if ollama_up(cfg) else 'no'} ({cfg['ollama_url']})")
    if shutil.which("ollama"):
        version = subprocess.run(["ollama", "--version"], capture_output=True, text=True)
        print((version.stdout or version.stderr).strip())
    else:
        print("ollama command: no")
    print(f"ComfyUI: {'yes' if comfy_up(cfg) else 'no'} ({cfg['comfy_url']})")
    checkpoint = ROOT / cfg["comfy_dir"] / "models" / "checkpoints" / cfg["checkpoint"]
    if checkpoint.exists():
        print(f"Checkpoint: yes ({checkpoint.stat().st_size} bytes)")
    else:
        print(f"Checkpoint: no ({checkpoint})")
    python = ROOT / cfg["comfy_dir"] / ".venv" / "bin" / "python"
    print(f"ComfyUI Python: {'yes' if python.exists() else 'no'}")
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Local story → beats → images → chapter PDF")
    parser.add_argument("--story", help="Story name")
    parser.add_argument("--chapter", help="Chapter name")
    parser.add_argument("--scene", help="Scene text")
    parser.add_argument("--scene-file", type=Path, help="Text file containing the scene")
    parser.add_argument("--config", type=Path, default=ROOT / "config.json")
    parser.add_argument("--max-beats", type=int, default=0, help="Use only the first N beats")
    parser.add_argument("--accept-all", action="store_true", help="Accept every image without asking")
    parser.add_argument("--check", action="store_true", help="Report local services and exit")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    cfg = load_config(args.config)
    if args.check:
        return check_environment(cfg)
    if not args.story or not args.chapter or (not args.scene and not args.scene_file):
        raise SystemExit("Provide --story, --chapter, and --scene or --scene-file")
    scene = args.scene if args.scene is not None else args.scene_file.read_text(encoding="utf-8")
    if scene_is_disallowed(scene):
        raise SystemExit("Refusing a scene that depicts a minor")
    if not ollama_up(cfg):
        raise SystemExit("Ollama is not running. Start it with: brew services start ollama")

    beats = beats_from_ollama(cfg, args.story, args.chapter, scene)
    if args.max_beats > 0:
        beats = beats[: args.max_beats]
    chapter_dir = ROOT / "outputs" / slug(args.story) / slug(args.chapter)
    image_dir = chapter_dir / "images"
    image_dir.mkdir(parents=True, exist_ok=True)
    (chapter_dir / "beats.json").write_text(json.dumps(beats, indent=2), encoding="utf-8")
    print(f"Wrote {chapter_dir / 'beats.json'} ({len(beats)} beats)")
    for beat in beats:
        print(f"  {beat['beat_number']}. {beat['location']} — {beat['expression']}")

    stop_ollama(cfg)
    time.sleep(2)
    ensure_comfy(cfg)

    accepted: list[tuple[dict, Path]] = []
    for beat in beats:
        attempt = 0
        while True:
            attempt += 1
            dest = image_dir / f"beat_{int(beat['beat_number']):03d}_try{attempt:02d}.png"
            prefix = f"storybook/beat_{int(beat['beat_number']):03d}_{attempt}"
            print(f"\nBeat {beat['beat_number']}: {beat['action']}")
            generate_image(cfg, beat["prompt_ready"], dest, prefix)
            decision = choose(dest, args.accept_all)
            if decision == "accept":
                accepted.append((beat, dest))
                break
            if decision == "skip":
                print(f"Skipped beat {beat['beat_number']}")
                break
            print("Regenerating.")

    manifest = [{"beat_number": beat["beat_number"], "image": str(path)} for beat, path in accepted]
    (chapter_dir / "accepted.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    if not accepted:
        raise SystemExit("No images were accepted, so no PDF was written")
    pdf_path = chapter_dir / "chapter.pdf"
    make_pdf(args.story, args.chapter, accepted, pdf_path)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\nStopped.")
        raise SystemExit(130)
