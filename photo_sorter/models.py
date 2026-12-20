"""Local model presets. Accuracy first, size does not matter (even 100GB).

Download happens ONLY on first run and ONLY with explicit user approval
(--allow-download). After that everything is offline from the local cache.
GPU is used automatically when available; on failure/OOM the loader
falls back to the next smaller model, then to rule-based tagging.
"""
from pathlib import Path

CACHE_DIR = Path.home() / ".photo_sorter" / "models"

# preset -> (open_clip model, pretrained, approx disk, notes)
CLIP_PRESETS = {
    "max":      ("ViT-bigG-14", "laion2b_s39b_b160k", "~10-20GB",
                 "הכי מדויק. מומלץ GPU עם 24GB+ VRAM, או RAM 64GB על CPU (איטי)"),
    "large":    ("ViT-H-14", "laion2b_s32b_b79k", "~4-6GB",
                 "מדויק מאוד. GPU 12GB+ VRAM או RAM 32GB"),
    "balanced": ("ViT-L-14-336", "openai", "~2GB",
                 "איזון טוב. GPU 8GB או RAM 16GB"),
    "small":    ("ViT-B-32", "openai", "~600MB",
                 "fallback מהיר. רץ על כל מחשב, RAM 8GB"),
}
# auto = try biggest first, fall back down the chain
FALLBACK_CHAIN = ["max", "large", "balanced", "small"]

# Optional local VLM (vision-language) via Ollama on localhost only.
# This is the truly heavy/accurate path: e.g. qwen2.5vl:72b is ~50-70GB
# quantized, qwen2.5vl:32b ~20-25GB. User installs Ollama and pulls the
# model once; the app only talks to 127.0.0.1, never to the internet.
VLM_EXAMPLES = {
    "qwen2.5vl:72b": "~50-70GB דיסק, GPU 48GB+ או RAM 96GB+ (איטי על CPU)",
    "qwen2.5vl:32b": "~20-25GB דיסק, GPU 24GB או RAM 48GB",
    "qwen2.5vl:7b": "~6GB דיסק, GPU 8GB או RAM 16GB (fallback)",
    "llava:34b": "~20GB דיסק, GPU 24GB או RAM 48GB",
}


def cache_has_model() -> bool:
    return CACHE_DIR.exists() and any(CACHE_DIR.rglob("*"))


def pick_device(requested="auto"):
    try:
        import torch
    except Exception:
        return "cpu"
    if requested and requested != "auto":
        return requested
    if torch.cuda.is_available():
        return "cuda"
    if getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
        return "mps"
    return "cpu"
