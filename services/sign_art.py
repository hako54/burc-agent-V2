"""
Burç görselleri
───────────────
Her burcu temsil eden sinematik, dikey (9:16) görseller. Bir kez üretilip
DATA_DIR/sign_art/<burç>/ altında saklanır; günlük burç videolarında
stok videolar yerine bu görseller (yavaş yakınlaşma ile) kullanılır.

Üretim: Gemini görsel modeli (GEMINI_API_KEY; ücretsiz kotası varsa ücretsiz).
"""

import os
import base64
import logging
from pathlib import Path

import requests

log = logging.getLogger(__name__)

MODELS = ["gemini-2.5-flash-image", "gemini-2.5-flash-image-preview",
          "gemini-2.0-flash-preview-image-generation"]

STYLE = ("Cinematic, ultra detailed digital art, mystical night atmosphere, "
         "deep purple and gold palette, glowing stars and soft volumetric "
         "light, majestic and eye-catching, vertical 9:16 composition with "
         "the main subject in the center and calm space at top and bottom. "
         "No text, no letters, no logos, no watermark.")

SUBJECTS = {
    "koc": ["a majestic golden ram with spiraling glowing horns standing on a "
            "cliff under a starry sky, embers in the air",
            "a fiery ram made of constellations charging through a nebula",
            "a warrior-like ram head silhouette framed by a blazing red-gold "
            "zodiac ring"],
    "boga": ["a powerful celestial bull with golden horns resting in a "
             "moonlit flower meadow, emerald and gold tones",
             "a bull made of glowing stars and green crystals in the night sky",
             "a serene bull beside an ancient golden tree under a full moon"],
    "ikizler": ["two ethereal twin figures made of starlight facing each other, "
                "mirrored, joined by a glowing thread of light",
                "twin glowing butterflies circling a crystal sphere in space",
                "two silhouettes back to back under a double moon, airy and "
                "bright"],
    "yengec": ["a luminous silver crab on a moonlit beach with gentle glowing "
               "waves, full moon above",
               "a crab made of pearl light and constellations rising from the sea",
               "a moon goddess shell shrine with a glowing crab, soft silver light"],
    "aslan": ["a regal lion with a mane of golden fire and a sun crown, "
              "radiant and proud",
              "a lion made of glowing constellations roaring across a golden "
              "nebula",
              "a majestic lion resting on a throne of sunlight and stars"],
    "basak": ["a graceful maiden of starlight holding a sheaf of golden wheat "
              "in a moonlit field",
              "golden wheat stalks glowing like stars under a violet sky",
              "an elegant celestial maiden surrounded by floating flowers and "
              "light"],
    "terazi": ["golden balance scales floating in the cosmos, perfectly level, "
               "with rose petals and starlight",
               "an elegant goddess holding glowing scales, pink and gold tones",
               "two glowing orbs in harmony on ornate celestial scales"],
    "akrep": ["a mysterious obsidian scorpion with glowing crimson details "
              "under a dark violet sky",
              "a scorpion made of red constellations in a deep nebula",
              "a phoenix rising from shadows next to a glowing scorpion, "
              "transformation theme"],
    "yay": ["a centaur archer drawing a bow of light aiming at a shining star",
            "a golden arrow of light flying through a purple galaxy",
            "a free spirited archer on a mountain peak at dawn, cosmic sky"],
    "oglak": ["a mountain goat standing on the highest snowy peak under the "
              "stars, determined and majestic",
              "a sea-goat of myth made of constellations, silver and navy",
              "a goat with crystal horns on a rocky summit, aurora behind"],
    "kova": ["a mystical figure pouring glowing star water from a golden jar "
             "into the cosmos, electric blue and gold",
             "a stream of glowing stardust flowing from an ancient urn across "
             "the night sky",
             "an ethereal water bearer surrounded by floating light orbs, "
             "visionary and futuristic"],
    "balik": ["two luminous fish swimming in a circle in a dreamy ocean of "
              "stars, turquoise and violet",
              "glowing koi fish made of starlight in a cosmic sea",
              "a dreamy underwater scene with two fish and a full moon reflection"],
}


def art_dir(sign: str) -> Path:
    return Path(os.environ.get("DATA_DIR", "data")) / "sign_art" / sign


def list_art(sign: str) -> list:
    d = art_dir(sign)
    return sorted(str(p) for p in d.glob("*.png")) if d.exists() else []


def _gemini_image(prompt: str, images: list = None) -> bytes:
    """images: referans görseller [(bytes, mime)] (yüz/kimlik korunur)."""
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        raise RuntimeError("GEMINI_API_KEY yok")
    errors = []
    for model in [m for m in os.environ.get("GEMINI_IMAGE_MODELS", "").split(",")
                  if m.strip()] or MODELS:
        parts = [{"inlineData": {"mimeType": m,
                                 "data": base64.b64encode(b).decode()}}
                 for b, m in (images or [])] + [{"text": prompt}]
        body = {"contents": [{"parts": parts}],
                "generationConfig": {"responseModalities": ["IMAGE"],
                                     "imageConfig": {"aspectRatio": "9:16"}}}
        r = requests.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model}:generateContent", params={"key": key}, json=body,
            timeout=120)
        if r.status_code != 200:
            errors.append(f"{model}: HTTP {r.status_code} {r.text[:200]}")
            continue
        for c in r.json().get("candidates", []):
            for p in (c.get("content") or {}).get("parts", []):
                data = (p.get("inlineData") or p.get("inline_data") or {}).get("data")
                if data:
                    return base64.b64decode(data)
        errors.append(f"{model}: görsel dönmedi {r.text[:200]}")
    raise RuntimeError(" | ".join(errors))


def _pollinations_image(prompt: str, seed: int) -> bytes:
    """Ücretsiz, anahtarsız görsel üretimi (Pollinations.ai, Flux)."""
    import time
    from urllib.parse import quote
    for attempt in range(8):
        try:
            return _pollinations_once(prompt, seed, quote)
        except RuntimeError as e:
            if attempt == 7 or not any(c in str(e) for c in ("402", "429", "503")):
                raise
            time.sleep(50)


def _pollinations_once(prompt: str, seed: int, quote) -> bytes:
    r = requests.get(
        f"https://image.pollinations.ai/prompt/{quote(prompt)}",
        params={"width": 1080, "height": 1920, "nologo": "true",
                "model": os.environ.get("POLLINATIONS_MODEL", "flux"),
                "seed": seed, "enhance": "false"},
        timeout=180)
    if r.status_code != 200 or not r.headers.get("content-type", "").startswith("image"):
        raise RuntimeError(f"Pollinations HTTP {r.status_code}: {r.text[:200]}")
    return r.content


def _image(prompt: str, seed: int) -> bytes:
    """Sağlayıcı sırası: SIGN_ART_PROVIDER (gemini|pollinations), yoksa
    önce Gemini, olmazsa ücretsiz Pollinations."""
    prov = os.environ.get("SIGN_ART_PROVIDER", "pollinations").strip()
    if prov == "pollinations":
        return _pollinations_image(prompt, seed)
    try:
        return _gemini_image(prompt)
    except Exception as e:
        if prov == "gemini":
            raise
        log.warning(f"Gemini görsel üretemedi, Pollinations deneniyor: "
                    f"{str(e)[:120]}")
        return _pollinations_image(prompt, seed)


def generate(sign: str, indexes: list = None, send: bool = True) -> list:
    """Burç için görselleri üretir (indexes: hangi konular, varsayılan
    hepsi); Telegram'a gönderir. Üretilen dosya yollarını döner."""
    subjects = SUBJECTS[sign]
    out = []
    for i in (indexes if indexes is not None else range(len(subjects))):
        prompt = f"{subjects[i]}. {STYLE}"
        img = _image(prompt, seed=1000 + i * 7 + len(sign))
        d = art_dir(sign)
        d.mkdir(parents=True, exist_ok=True)
        path = d / f"{i + 1}.png"
        path.write_bytes(img)
        out.append(str(path))
        log.info(f"🎨 Burç görseli üretildi: {sign}/{i + 1}")
        import time
        time.sleep(50)  # ücretsiz sınır: 45 sn'de bir görsel
        if send:
            try:
                from telegram_bot import _bot_token, _allowed_chat
                requests.post(
                    f"https://api.telegram.org/bot{_bot_token()}/sendPhoto",
                    data={"chat_id": _allowed_chat(),
                          "caption": f"🎨 {sign} görseli {i + 1}"},
                    files={"photo": (path.name, img, "image/png")}, timeout=60)
            except Exception as e:
                log.warning(f"Görsel Telegram'a gönderilemedi: {e}")
    return out


def import_url(sign: str, url: str, name: str = "") -> str:
    """Başka yerde (ör. Higgsfield) üretilmiş görseli indirip ekler."""
    r = requests.get(url, timeout=120)
    r.raise_for_status()
    d = art_dir(sign)
    d.mkdir(parents=True, exist_ok=True)
    import re, time
    name = re.sub(r"[^A-Za-z0-9_-]", "", name) or f"h{int(time.time())}"
    path = d / f"{name}.png"
    from PIL import Image
    import io
    Image.open(io.BytesIO(r.content)).convert("RGB").save(path, "PNG")
    return str(path)


def remove(sign: str, name: str) -> bool:
    p = art_dir(sign) / os.path.basename(name)
    if p.exists():
        p.unlink()
        return True
    return False
