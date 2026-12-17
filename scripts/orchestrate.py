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
import uuid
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
    layout = as_text(beat.get("layout") or "single").lower()
    beat["layout"] = "collage" if "collage" in layout or "multi" in layout else "single"
    beat["caption"] = as_text(beat.get("caption") or "")
    return beat


CHANGE_VERBS = re.compile(
    r"\b(removes?|unties?|unbuttons?|opens?|slips?|drops?|loosens?|pulls? off|takes? off|undresses?)\b",
    re.I,
)


def scene_clauses(scene: str) -> dict[str, str]:
    clauses = {}
    for line in scene.splitlines():
        match = re.match(r"\s*([A-Z][A-Za-z]+):\s+(.+)", line)
        if match and len(match.group(2).split()) >= 4:
            clauses[match.group(1)] = match.group(2).strip().rstrip(".")
    return clauses


def clause_map(text: str) -> dict[str, str]:
    clauses = {}
    for match in re.finditer(r"([A-Z][A-Za-z]+):\s*", text):
        start = match.end()
        nxt = re.search(r"\s+[A-Z][A-Za-z]+:\s*", text[start:])
        end = start + nxt.start() if nxt else len(text)
        clause = re.sub(r"\s+", " ", text[start:end]).strip(" .;")
        if clause:
            clauses[match.group(1)] = clause
    return clauses


def character_changes(action: str, name: str) -> bool:
    return name.lower() in action.lower() and bool(CHANGE_VERBS.search(action))


def format_clothing(clauses: dict[str, str]) -> str:
    return " ".join(f"{name}: {text}." for name, text in clauses.items())


def restate_clothing(prompt: str, clothing_state: str) -> str:
    exact = f"Exact clothing, do not redesign sleeves or fabric: {clothing_state}"
    body = prompt.strip()
    if body.startswith("Exact clothing"):
        return body
    return f"{exact} {body}"


def opened_clause(previous: str, action: str) -> str:
    updated = previous
    updated = re.sub(r"\bworn closed\b", "worn open at the chest", updated, flags=re.I)
    updated = re.sub(r"\bbuttoned up\b", "unbuttoned", updated, flags=re.I)
    updated = re.sub(r"\bbuttoned\b", "unbuttoned", updated, flags=re.I)
    note = "Changed only by this action: " + action.strip()
    if note.lower() in updated.lower():
        return updated
    return updated + ". " + note


def lock_clothing(scene: str, beats: list[dict]) -> list[dict]:
    canonical = scene_clauses(scene)
    previous = dict(canonical)
    for beat in beats:
        current = clause_map(beat["clothing_state"])
        names = list(dict.fromkeys([*previous.keys(), *current.keys()]))
        merged: dict[str, str] = {}
        for name in names:
            changed = character_changes(beat["action"], name)
            if name in previous and not changed:
                merged[name] = previous[name]
            elif changed and current.get(name) and current[name] != previous.get(name):
                merged[name] = current[name]
            elif changed and name in previous:
                merged[name] = opened_clause(previous[name], beat["action"])
            elif current.get(name):
                merged[name] = current[name]
            elif name in previous:
                merged[name] = previous[name]
        if merged:
            beat["clothing_state"] = format_clothing(merged)
            previous = merged
        elif previous and not CHANGE_VERBS.search(beat["action"]):
            beat["clothing_state"] = format_clothing(previous)
        beat["prompt_ready"] = restate_clothing(beat["prompt_ready"], beat["clothing_state"])
    return beats


def apply_blocking(beats: list[dict]) -> None:
    for beat in beats:
        names = list(clause_map(beat["clothing_state"]).keys())
        if len(names) < 2:
            beat["pair"] = False
            continue
        left, right = names[0], names[1]
        block = (
            f"Exactly two adults in the foreground, both the same size, both facing the camera, both faces fully visible and sharp. "
            f"{left} stands on the left half. {right} stands on the right half. "
            f"Neither person is in the background. Neither person is turned away. Not a solo portrait."
        )
        beat["prompt_ready"] = f"{block} {beat['prompt_ready']}"
        beat["pair"] = True


def ensure_requested_layout(scene: str, beats: list[dict]) -> None:
    if "collage" not in scene.lower() or not beats:
        return
    if any(beat["layout"] == "collage" for beat in beats):
        return
    beats[-1]["layout"] = "collage"
    print(f"Scene asked for a collage. Beat {beats[-1]['beat_number']} will be a two-panel page.")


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


def upload_image(cfg: dict, path: Path) -> str:
    boundary = "----ComicBoundary" + uuid.uuid4().hex
    mime = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="image"; filename="{path.name}"\r\n'
        f"Content-Type: {mime}\r\n\r\n"
    ).encode()
    tail = (
        f"\r\n--{boundary}\r\n"
        f'Content-Disposition: form-data; name="overwrite"\r\n\r\n'
        f"true\r\n--{boundary}--\r\n"
    ).encode()
    request = urllib.request.Request(
        cfg["comfy_url"].rstrip("/") + "/upload/image",
        data=head + path.read_bytes() + tail,
        method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    with urllib.request.urlopen(request, timeout=120) as response:
        result = json.loads(response.read().decode("utf-8"))
    name = result["name"]
    if result.get("subfolder"):
        return result["subfolder"].rstrip("/") + "/" + name
    return name


def face_models_ready(cfg: dict) -> bool:
    comfy = ROOT / cfg["comfy_dir"]
    needed = [
        comfy / "models/ipadapter/ip-adapter-faceid-plusv2_sdxl.bin",
        comfy / "models/loras/ip-adapter-faceid-plusv2_sdxl_lora.safetensors",
        comfy / "models/clip_vision/CLIP-ViT-H-14-laion2B-s32B-b79K.safetensors",
    ]
    return all(path.exists() and path.stat().st_size > 1_000_000 for path in needed)


def side_mask(workflow: dict, node_id: str, width: int, height: int, x: int, strip: int) -> str:
    black = str(int(node_id) + 1)
    white = str(int(node_id) + 2)
    workflow[black] = {
        "class_type": "SolidMask",
        "inputs": {"value": 0.0, "width": width, "height": height},
    }
    workflow[white] = {
        "class_type": "SolidMask",
        "inputs": {"value": 1.0, "width": strip, "height": height},
    }
    workflow[node_id] = {
        "class_type": "MaskComposite",
        "inputs": {
            "destination": [black, 0],
            "source": [white, 0],
            "x": x,
            "y": 0,
            "operation": "add",
        },
    }
    return node_id


def image_size(path: Path) -> tuple[int, int]:
    from PIL import Image

    with Image.open(path) as image:
        return image.size


def frame_size(cfg: dict, face_count: int, continuity: Path | None) -> tuple[int, int]:
    if continuity is not None:
        return image_size(continuity)
    if face_count >= 2:
        return int(cfg.get("pair_width", 1024)), int(cfg.get("pair_height", 768))
    return int(cfg["width"]), int(cfg["height"])


def build_workflow(
    cfg: dict,
    prompt: str,
    seed: int,
    prefix: str,
    continuity_name: str | None = None,
    face_names: list[str] | None = None,
    denoise: float | None = None,
    size: tuple[int, int] | None = None,
) -> dict:
    workflow = json.loads((ROOT / cfg["workflow"]).read_text(encoding="utf-8"))
    workflow = copy.deepcopy(workflow)
    width, height = size or (int(cfg["width"]), int(cfg["height"]))
    workflow["4"]["inputs"]["ckpt_name"] = cfg["checkpoint"]
    workflow["5"]["inputs"]["width"] = width
    workflow["5"]["inputs"]["height"] = height
    workflow["6"]["inputs"]["text"] = prompt
    negative = cfg["negative_prompt"]
    if "short sleeve" in prompt.lower() or "above the elbow" in prompt.lower():
        negative += ", long sleeves, sleeves past the elbow, different sleeve length, different fabric, different top color"
    if "exactly one adult" in prompt.lower():
        negative += ", two people, second person, extra person, crowd, duplicate, twins, back of head, turned away, from behind"
    if ("short-sleeve" in prompt.lower() or "short sleeve" in prompt.lower()) and "saree" not in prompt.lower():
        negative += ", saree, sari, dupatta, pallu, shawl, scarf, embroidered blouse, silk drape"
    if "sleeves down" in prompt.lower() and "short sleeve" not in prompt.lower() and "above the elbow" not in prompt.lower():
        negative += ", short sleeves, rolled sleeves, t-shirt, tank top, sleeveless"
    if "exactly two adults" in prompt.lower():
        negative += (
            ", solo, only one person, single subject, solo portrait, missing person, cropped person, "
            "empty side of the frame, back of head, from behind, turned away, looking away, "
            "person in the background, blurred person, bokeh, out of focus, depth of field, "
            "saree, yellow blouse, maroon shirt"
        )
    workflow["7"]["inputs"]["text"] = negative
    workflow["3"]["inputs"]["seed"] = seed
    workflow["3"]["inputs"]["steps"] = int(cfg["steps"])
    workflow["3"]["inputs"]["cfg"] = float(cfg["cfg"])
    workflow["3"]["inputs"]["sampler_name"] = cfg["sampler"]
    workflow["3"]["inputs"]["scheduler"] = cfg["scheduler"]
    workflow["9"]["inputs"]["filename_prefix"] = prefix

    model_source = ["4", 0]
    faces = face_names or []
    if faces:
        workflow["20"] = {
            "class_type": "IPAdapterUnifiedLoaderFaceID",
            "inputs": {
                "model": ["4", 0],
                "preset": cfg.get("face_preset", "FACEID PLUS V2"),
                "lora_strength": float(cfg.get("face_lora_strength", 0.45)),
                "provider": "CPU",
            },
        }
        model_source = ["20", 0]
        on_reference = bool(continuity_name)
        weight = float(cfg.get("face_weight_continuity" if on_reference else "face_weight", 0.8))
        face_scale = float(cfg.get("faceid_v2_scale", 1.8))
        strip = width // len(faces)
        for index, face_name in enumerate(faces):
            load_id = str(50 + index)
            apply_id = str(30 + index)
            workflow[load_id] = {"class_type": "LoadImage", "inputs": {"image": face_name}}
            inputs = {
                "model": model_source,
                "ipadapter": ["20", 1],
                "image": [load_id, 0],
                "weight": weight,
                "weight_faceidv2": face_scale,
                "weight_type": "linear",
                "combine_embeds": "average",
                "start_at": 0.0,
                "end_at": 0.85,
                "embeds_scaling": "V only",
            }
            if len(faces) > 1:
                x = index * strip
                this_strip = width - x if index == len(faces) - 1 else strip
                mask_id = side_mask(workflow, str(70 + index * 3), width, height, x, this_strip)
                inputs["attn_mask"] = [mask_id, 0]
            workflow[apply_id] = {"class_type": "IPAdapterFaceID", "inputs": inputs}
            model_source = [apply_id, 0]
    workflow["3"]["inputs"]["model"] = model_source
    if "exactly two adults" in prompt.lower():
        add_pair_regions(workflow, prompt)

    if continuity_name:
        workflow["11"] = {"class_type": "LoadImage", "inputs": {"image": continuity_name}}
        workflow["12"] = {
            "class_type": "VAEEncode",
            "inputs": {"pixels": ["11", 0], "vae": ["4", 2]},
        }
        workflow["3"]["inputs"]["latent_image"] = ["12", 0]
        workflow["3"]["inputs"]["denoise"] = float(
            denoise if denoise is not None else cfg.get("continuity_denoise", 0.5)
        )
    return workflow


def add_pair_regions(workflow: dict, prompt: str) -> None:
    clauses = list(clause_map(prompt).items())
    if len(clauses) < 2:
        return
    span = 1.0 / len(clauses)
    combined = None
    for index, (name, clause) in enumerate(clauses):
        side = "left" if index == 0 else "right" if index == len(clauses) - 1 else "center"
        encode_id = str(80 + index)
        area_id = str(90 + index)
        workflow[encode_id] = {
            "class_type": "CLIPTextEncode",
            "inputs": {
                "text": (
                    f"{name} on the {side}, adult, facing the camera, full face visible, foreground, sharp focus, "
                    f"same height as the other adult, not in the background, not turned away. "
                    f"Exact clothing, do not redesign sleeves or fabric: {name}: {clause}."
                ),
                "clip": ["4", 1],
            },
        }
        workflow[area_id] = {
            "class_type": "ConditioningSetAreaPercentage",
            "inputs": {
                "conditioning": [encode_id, 0],
                "width": span,
                "height": 1.0,
                "x": round(index * span, 4),
                "y": 0.0,
                "strength": 1.5,
            },
        }
        if combined is None:
            combined = area_id
            continue
        merge_id = str(100 + index)
        workflow[merge_id] = {
            "class_type": "ConditioningCombine",
            "inputs": {"conditioning_1": [combined, 0], "conditioning_2": [area_id, 0]},
        }
        combined = merge_id
    workflow["109"] = {
        "class_type": "ConditioningCombine",
        "inputs": {"conditioning_1": ["6", 0], "conditioning_2": [combined, 0]},
    }
    workflow["3"]["inputs"]["positive"] = ["109", 0]


def free_comfy(cfg: dict) -> None:
    try:
        http_json(
            "POST",
            cfg["comfy_url"].rstrip("/") + "/free",
            {"unload_models": True, "free_memory": True},
            timeout=30,
        )
    except Exception as exc:
        print(f"Could not free ComfyUI memory: {exc}")


class FaceNotFound(RuntimeError):
    pass


def comfy_error_text(status: dict) -> str:
    messages = status.get("messages") or []
    parts = []
    for item in messages:
        if isinstance(item, (list, tuple)) and len(item) >= 2 and isinstance(item[1], dict):
            detail = item[1].get("exception_message") or item[1].get("exception_type")
            if detail:
                parts.append(str(detail))
                continue
        parts.append(str(item)[:160])
    return " ".join(parts)[:500] or "unknown error"


def generate_image(
    cfg: dict,
    prompt: str,
    dest: Path,
    prefix: str,
    continuity: Path | None = None,
    face_files: list[Path] | None = None,
    denoise: float | None = None,
) -> Path:
    free_comfy(cfg)
    seed = random.randint(1, 2_147_483_647)
    continuity_name = None
    if continuity is not None:
        staged = dest.with_name(f"ref_{dest.stem}_{seed}.png")
        staged.write_bytes(continuity.read_bytes())
        continuity_name = upload_image(cfg, staged)
        staged.unlink(missing_ok=True)
    face_names = [upload_image(cfg, path) for path in (face_files or [])]
    size = frame_size(cfg, len(face_files or []), continuity)
    workflow = build_workflow(cfg, prompt, seed, prefix, continuity_name, face_names, denoise, size)
    base = cfg["comfy_url"].rstrip("/")
    queued = http_json("POST", base + "/prompt", {"prompt": workflow}, timeout=60)
    if queued.get("node_errors"):
        raise SystemExit(f"ComfyUI rejected the workflow: {queued['node_errors']}")
    prompt_id = queued.get("prompt_id")
    if not prompt_id:
        raise SystemExit(f"ComfyUI did not queue the image: {queued}")
    print(f"Queued {prompt_id} seed {seed}")
    deadline = time.time() + 1500
    images = None
    while time.time() < deadline:
        history = http_json("GET", base + "/history/" + prompt_id, timeout=30)
        entry = history.get(prompt_id)
        if entry:
            status = entry.get("status", {})
            if status.get("status_str") == "error":
                detail = comfy_error_text(status)
                if "No face detected" in detail:
                    raise FaceNotFound(detail)
                raise SystemExit(f"ComfyUI failed this image: {detail}")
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

    for path in (
        "/System/Library/Fonts/Supplemental/Tamil Sangam MN.ttc",
        "/System/Library/Fonts/Supplemental/Tamil MN.ttc",
        "/Library/Fonts/Arial Unicode.ttf",
        "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    ):
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size=size)
            except OSError:
                continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def stack_panels(panel_paths: list[Path], dest: Path) -> Path:
    from PIL import Image

    panels = [Image.open(path).convert("RGB") for path in panel_paths]
    width = panels[0].width
    fitted = []
    for panel in panels:
        if panel.width != width:
            panel = panel.resize((width, max(1, int(panel.height * width / panel.width))), Image.Resampling.LANCZOS)
        fitted.append(panel)
    gutter = 12
    height = sum(panel.height for panel in fitted) + gutter * (len(fitted) - 1)
    page = Image.new("RGB", (width, height), "white")
    y = 0
    for panel in fitted:
        page.paste(panel, (0, y))
        y += panel.height + gutter
    dest.parent.mkdir(parents=True, exist_ok=True)
    page.save(dest)
    return dest


def solo_prompt(beat: dict, name: str, clause: str) -> str:
    if name.lower() in beat["action"].lower():
        action = beat["action"]
    else:
        action = "clothes unchanged"
    return (
        f"Exact clothing, do not redesign sleeves or fabric: {name}: {clause}. "
        f"Exactly one adult only, {name}, facing the camera, waist-up, sharp focus, in {beat['location']}. "
        f"Expression: {beat['expression']}. Action: {action}. "
        "One person in the frame. No second person. No text, no speech balloon, no watermark."
    )


def tight_face_crop(src: Path) -> Path:
    from PIL import Image

    dest = src.with_name(src.stem + "_facecrop.png")
    image = Image.open(src).convert("RGB")
    width, height = image.size
    side = int(width * 0.78)
    left = max(0, (width - side) // 2)
    top = int(height * 0.04)
    bottom = min(height, top + side)
    top = max(0, bottom - side)
    crop = image.crop((left, top, left + side, top + side))
    crop = crop.resize((512, 512), Image.Resampling.LANCZOS)
    crop.save(dest)
    return dest


def face_for(name: str, registry: dict[str, dict]) -> tuple[Path | None, Path | None]:
    for reg_name, entry in registry.items():
        path = entry["path"]
        if reg_name.lower() == name.lower() and path.exists():
            return tight_face_crop(path), path
    return None, None


def stitch_side_by_side(panel_paths: list[Path], dest: Path) -> Path:
    from PIL import Image

    panels = [Image.open(path).convert("RGB") for path in panel_paths]
    height = min(panel.height for panel in panels)
    fitted = []
    for panel in panels:
        if panel.height != height:
            width = max(1, int(panel.width * height / panel.height))
            panel = panel.resize((width, height), Image.Resampling.LANCZOS)
        fitted.append(panel)
    gutter = 8
    width = sum(panel.width for panel in fitted) + gutter * (len(fitted) - 1)
    page = Image.new("RGB", (width, height), "white")
    x = 0
    for panel in fitted:
        page.paste(panel, (x, 0))
        x += panel.width + gutter
    dest.parent.mkdir(parents=True, exist_ok=True)
    page.save(dest)
    return dest


def zoom_face(src: Path, dest: Path) -> Path:
    from PIL import Image

    image = Image.open(src).convert("RGB")
    cropped = image.crop((0, 0, image.width, max(1, int(image.height * 0.55))))
    cropped = cropped.resize(image.size, Image.Resampling.LANCZOS)
    dest.parent.mkdir(parents=True, exist_ok=True)
    cropped.save(dest)
    return dest


def close_prompt(beat: dict, names: list[str]) -> str:
    positions = []
    for index, name in enumerate(names):
        if index == 0:
            side = "on the left"
        elif index == len(names) - 1:
            side = "on the right"
        else:
            side = "in the center"
        positions.append(f"{name} {side}")
    who = ", ".join(positions) if positions else "the same adults"
    text = (
        f"Tight close-up, camera much closer, exactly two adults, both faces filling the frame, {who}. "
        f"Expression: {beat['expression']}. Location: {beat['location']}. "
        "Same two people and the same clothing fabric and sleeve length as the wider panel. "
        "No text, no speech balloon, no watermark."
    )
    return restate_clothing(text, beat["clothing_state"])


def load_registry(path: Path) -> dict[str, dict]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    registry = {}
    for name, value in raw.items():
        if isinstance(value, str):
            entry = {"image": value, "prompt": ""}
        else:
            entry = {"image": value["image"], "prompt": value.get("prompt", "")}
        image = Path(entry["image"])
        if not image.is_absolute():
            image = ROOT / image
        entry["path"] = image
        registry[name] = entry
    return registry


def faces_for_beat(beat: dict, registry: dict[str, dict]) -> list[Path]:
    if not registry:
        return []
    text = json.dumps(beat).lower()
    chosen = [entry["path"] for name, entry in registry.items() if name.lower() in text]
    if not chosen:
        chosen = [entry["path"] for entry in registry.values()]
    return chosen


def ensure_portraits(cfg: dict, registry: dict[str, dict]) -> None:
    for name, entry in registry.items():
        path = entry["path"]
        if path.exists() and path.stat().st_size > 10_000:
            print(f"Face reference for {name}: {path}")
            continue
        if not entry.get("prompt"):
            raise SystemExit(f"Missing face photo for {name}: {path}")
        path.parent.mkdir(parents=True, exist_ok=True)
        print(f"Creating a front-facing adult reference for {name}")
        generate_image(cfg, entry["prompt"], path, f"faceref/{slug(name)}")


def render_pair(
    cfg: dict,
    beat: dict,
    dest: Path,
    continuity: dict[str, Path],
    registry: dict[str, dict],
    attempt: int,
) -> tuple[Path, dict[str, Path]]:
    clauses = clause_map(beat["clothing_state"])
    prefix = f"storybook/beat_{int(beat['beat_number']):03d}_{attempt}"
    panel_dir = dest.parent
    halves: list[Path] = []
    updated: dict[str, Path] = {}
    denoise_value = float(cfg.get("continuity_denoise", 0.5))
    for name, clause in clauses.items():
        half = panel_dir / f"beat_{int(beat['beat_number']):03d}_try{attempt:02d}_{slug(name)}.png"
        previous = continuity.get(name)
        face, original = face_for(name, registry)
        print(f"  {name} {'from previous panel' if previous else 'new'}")
        face_files = [face] if face else []
        try:
            generate_image(
                cfg,
                solo_prompt(beat, name, clause),
                half,
                f"{prefix}_{slug(name)}",
                previous,
                face_files,
                denoise_value if previous else None,
            )
        except FaceNotFound:
            if original is None or face == original:
                raise
            print(f"  {name}: tight crop had no detectable face, using the full reference")
            generate_image(
                cfg,
                solo_prompt(beat, name, clause),
                half,
                f"{prefix}_{slug(name)}",
                previous,
                [original],
                denoise_value if previous else None,
            )
        halves.append(half)
        updated[name] = half
    if beat["layout"] != "collage":
        stitch_side_by_side(halves, dest)
        print(f"Side-by-side page {dest}")
        return dest, updated
    wide = panel_dir / f"beat_{int(beat['beat_number']):03d}_try{attempt:02d}_wide.png"
    close_row = panel_dir / f"beat_{int(beat['beat_number']):03d}_try{attempt:02d}_close.png"
    stitch_side_by_side(halves, wide)
    closes = [zoom_face(half, half.with_name(half.stem + "_close.png")) for half in halves]
    stitch_side_by_side(closes, close_row)
    stack_panels([wide, close_row], dest)
    print(f"Collage page {dest}")
    return dest, updated


def render_beat(
    cfg: dict,
    beat: dict,
    dest: Path,
    continuity: dict[str, Path],
    registry: dict[str, dict],
    attempt: int,
) -> tuple[Path, dict[str, Path]]:
    clauses = clause_map(beat["clothing_state"])
    if len(clauses) >= 2:
        return render_pair(cfg, beat, dest, continuity, registry, attempt)
    prefix = f"storybook/beat_{int(beat['beat_number']):03d}_{attempt}"
    previous = None
    if len(clauses) == 1:
        previous = continuity.get(next(iter(clauses)))
    if previous is None and continuity:
        previous = next(iter(continuity.values()))
    denoise = float(cfg.get("continuity_denoise", 0.5)) if previous else None
    face_files = faces_for_beat(beat, registry)
    if beat["layout"] != "collage":
        generate_image(cfg, beat["prompt_ready"], dest, prefix, previous, face_files, denoise)
        key = next(iter(clauses), "_frame")
        return dest, {key: dest}
    panel_dir = dest.parent
    panel_one = panel_dir / f"beat_{int(beat['beat_number']):03d}_try{attempt:02d}_wide.png"
    panel_two = panel_dir / f"beat_{int(beat['beat_number']):03d}_try{attempt:02d}_close.png"
    generate_image(cfg, beat["prompt_ready"], panel_one, prefix + "_wide", previous, face_files, denoise)
    names = []
    for path in face_files:
        names.append(path.stem.split("_")[0].capitalize() if path.stem else "Adult")
    # Prefer registry names already embedded in the clothing clause.
    clause_names = list(clause_map(beat["clothing_state"]).keys())
    generate_image(
        cfg,
        close_prompt(beat, clause_names or names),
        panel_two,
        prefix + "_close",
        panel_one,
        face_files,
        float(cfg.get("collage_denoise", 0.42)),
    )
    stack_panels([panel_one, panel_two], dest)
    print(f"Collage page {dest}")
    key = next(iter(clauses), "_frame")
    return dest, {key: panel_one}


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
        caption_body = beat.get("caption") or beat["action"]
        caption = (
            f"Beat {beat['beat_number']}  ·  {beat['camera']}\n"
            f"{beat['location']}\n"
            f"{caption_body}"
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
    print(f"FaceID Plus V2 weights: {'yes' if face_models_ready(cfg) else 'no'}")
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
    parser.add_argument("--faces", type=Path, help="JSON registry of character face photos")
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
    beats = lock_clothing(scene, beats)
    apply_blocking(beats)
    ensure_requested_layout(scene, beats)
    sleeve = "short sleeves ending above the elbow"
    if sleeve in scene:
        for beat in beats:
            if sleeve not in beat["clothing_state"] or sleeve not in beat["prompt_ready"]:
                raise SystemExit(f"Clothing lock lost the sleeve clause on beat {beat['beat_number']}")
    chapter_dir = ROOT / "outputs" / slug(args.story) / slug(args.chapter)
    image_dir = chapter_dir / "images"
    image_dir.mkdir(parents=True, exist_ok=True)
    (chapter_dir / "beats.json").write_text(json.dumps(beats, indent=2), encoding="utf-8")
    print(f"Wrote {chapter_dir / 'beats.json'} ({len(beats)} beats)")
    for beat in beats:
        print(f"  {beat['beat_number']}. [{beat['layout']}] {beat['clothing_state']}")

    stop_ollama(cfg)
    time.sleep(2)
    ensure_comfy(cfg)
    registry = load_registry(args.faces) if args.faces else {}
    if registry:
        if not face_models_ready(cfg):
            raise SystemExit("FaceID Plus V2 weights are missing. Run: bash scripts/setup_local.sh")
        info = http_json("GET", cfg["comfy_url"].rstrip("/") + "/object_info/IPAdapterFaceID", timeout=60)
        if "IPAdapterFaceID" not in info:
            raise SystemExit("ComfyUI did not load IPAdapter FaceID. Reinstall the custom node and restart ComfyUI.")
        ensure_portraits(cfg, registry)

    accepted: list[tuple[dict, Path]] = []
    continuity: dict[str, Path] = {}
    for beat in beats:
        attempt = 0
        while True:
            attempt += 1
            dest = image_dir / f"beat_{int(beat['beat_number']):03d}_try{attempt:02d}.png"
            print(f"\nBeat {beat['beat_number']}: {beat['action']}")
            page, continuity_next = render_beat(
                cfg,
                beat,
                dest,
                continuity,
                registry,
                attempt,
            )
            decision = choose(page, args.accept_all)
            if decision == "accept":
                accepted.append((beat, page))
                continuity = continuity_next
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
