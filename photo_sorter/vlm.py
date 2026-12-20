"""Optional heavy local VLM tagging via Ollama on localhost ONLY.

Accuracy-first path for a big model (even ~100GB): the user installs
Ollama (ollama.com), pulls a vision model once, e.g.
    ollama pull qwen2.5vl:72b
and this app sends resized images to http://127.0.0.1:11434 only.
Nothing goes to the internet. If Ollama/model is unavailable, the
caller falls back to CLIP, then to rule tags.
"""
import base64
import io
import json
import urllib.request
from urllib.parse import urlparse

from .categories import CATEGORIES

OLLAMA_URL = "http://127.0.0.1:11434/api/generate"

PROMPT = """You tag personal photos for organization. Look at the image and
choose ONLY from these Hebrew categories:
{categories}

Definitions:
- "אני+בחורה": one man and one woman together as the main subjects.
- "אישה+ים": a woman at the sea/beach.
- "צנוע": people dressed modestly by Haredi (ultra-Orthodox) standards:
  covered arms/legs, no swimwear, no revealing clothing.
- "לא צנוע": swimwear or revealing clothing by those same standards.
- "מטושטשות": the photo is blurry/out of focus.
Also describe the photo for free-text search: people (man/woman, hair
color like blonde/black/red, glasses, beard), clothing (dress, bikini,
modest), place (beach, cafe, festival, kitchen), objects and mood.
Answer with ONLY a JSON object:
{"tags": ["חברים","פסטיבל"], "description": "a blonde woman in a red dress smiling at a cafe"}
If no category fits, "tags": []."""


def parse_tags(text):
    """Extract known categories from model output (array or object)."""
    tags, _ = parse_result(text)
    return tags


def parse_result(text):
    """(tags, description) from VLM JSON object or legacy array."""
    if not text:
        return [], ""
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        try:
            data = json.loads(text[start:end + 1])
            tags = [t for t in data.get("tags", [])
                    if isinstance(t, str) and t in CATEGORIES]
            return tags, str(data.get("description", "") or "")
        except Exception:
            pass
    start, end = text.find("["), text.rfind("]")
    if start < 0 or end <= start:
        return [], ""
    try:
        items = json.loads(text[start:end + 1])
    except Exception:
        return [], ""
    return [t for t in items if isinstance(t, str) and t in CATEGORIES], ""


class OllamaVlmTagger:
    def __init__(self, model="qwen2.5vl:72b", url=OLLAMA_URL, log=print):
        host = urlparse(url).hostname
        if host not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("VLM מותר רק על localhost, לא לשרת חיצוני")
        self.model = model
        self.url = url
        self.available = False
        self.error = ""
        try:
            req = urllib.request.Request(
                url.rsplit("/api/", 1)[0] + "/api/tags")
            with urllib.request.urlopen(req, timeout=5) as r:
                data = json.loads(r.read().decode("utf-8"))
            names = [m.get("name", "") for m in data.get("models", [])]
            self.available = any(n == model or n.startswith(model.split(":")[0])
                                 for n in names)
            if not self.available:
                self.error = f"מודל {model} לא נמצא ב-Ollama. הרץ: ollama pull {model}"
                log(self.error)
            else:
                log(f"VLM מקומי פעיל: {model} (localhost בלבד)")
        except Exception as e:
            self.error = f"Ollama לא זמין ב-localhost: {e}"
            log(self.error)

    def _image_b64(self, path):
        from PIL import Image
        with Image.open(path) as im:
            im = im.convert("RGB")
            im.thumbnail((1024, 1024))
            buf = io.BytesIO()
            im.save(buf, format="JPEG", quality=85)
        return base64.b64encode(buf.getvalue()).decode()

    def tag(self, photo):
        if not self.available:
            return photo.tags
        try:
            payload = json.dumps({
                "model": self.model,
                "prompt": PROMPT.format(categories=", ".join(CATEGORIES.keys())),
                "images": [self._image_b64(photo.path)],
                "stream": False,
                "options": {"temperature": 0},
            }).encode("utf-8")
            req = urllib.request.Request(
                self.url, data=payload,
                headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=600) as r:
                data = json.loads(r.read().decode("utf-8"))
            found, description = parse_result(data.get("response", ""))
            if description:
                photo.caption = description
        except Exception:
            return photo.tags
        tags = [t for t in photo.tags if t["source"] != "vlm"]
        for name in found:
            tags.append({"tag": name, "score": 0.9, "source": "vlm"})
        photo.tags = tags
        return tags
