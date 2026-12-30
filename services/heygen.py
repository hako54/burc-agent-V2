"""
HeyGen API Servisi
─────────────────
Lina (Photo Avatar) ve Charming Ceyda sesiyle video üretimi.

Akış:
1. generate_video() → video_id döner (üretim arka planda başlar)
2. wait_for_video() → video tamamlanana kadar bekler, URL döner
3. download_video() → URL'den dosyaya indir
"""

import os
import time
import logging
import requests

log = logging.getLogger(__name__)

API_BASE = "https://api.heygen.com"


def _api_key() -> str:
    key = os.environ.get("HEYGEN_API_KEY")
    if not key:
        raise RuntimeError("HEYGEN_API_KEY env değişkeni tanımlı değil")
    return key


def _headers(json_content: bool = True) -> dict:
    h = {"X-Api-Key": _api_key()}
    if json_content:
        h["Content-Type"] = "application/json"
    return h


def generate_video(
    avatar_id: str,
    voice_id: str,
    text: str,
    title: str = "soz",
    talking_photo_style: str = None,
    use_avatar_iv: bool = True,
    motion_prompt: str = None,
    enhance_motion: bool = True,
    speed: float = 1.0,
    width: int = 1080,
    height: int = 1920,
) -> str:
    """Video üretimini başlatır. video_id döner.

    avatar_id: Lina'nın bir look_id'si (talking_photo)
    voice_id: HeyGen voice_id (Charming Ceyda vs.)
    text: Sözün metni (Türkçe)
    use_avatar_iv: True ise Avatar IV motion engine kullanılır (daha doğal
        vücut hareketi, daha iyi dudak senkronizasyonu, el jestleri).
        Premium credit harcar (~$4/dakika 1080p ≈ $1 per 15sn).
    motion_prompt: Avatar IV için özel hareket talimatı (opsiyonel).
        Verilmezse default doğal motion prompt kullanılır.
        Örnek: "Speaks calmly with subtle hand gestures and gentle head
        tilts, warm friendly expression"
    enhance_motion: True ise HeyGen motion prompt'u AI ile zenginleştirir.
    talking_photo_style: Avatar IV kullanılmıyorsa Unlimited engine için
        'expressive' (daha hareketli) veya None. 'stable' artık desteklenmiyor.
    """
    character = {
        "type": "talking_photo",
        "talking_photo_id": avatar_id,
        "scale": 1.0,
    }
    # Avatar IV kullanılmıyorsa Unlimited engine — talking_photo_style ekle
    if not use_avatar_iv:
        if talking_photo_style and talking_photo_style.lower() != "stable":
            character["talking_photo_style"] = talking_photo_style

    payload = {
        "video_inputs": [
            {
                "character": character,
                "voice": {
                    "type": "text",
                    "input_text": text,
                    "voice_id": voice_id,
                    "speed": speed,
                },
            }
        ],
        "dimension": {"width": width, "height": height},
        "title": title[:100],
    }

    # Avatar IV motion engine — daha doğal vücut hareketi + lip-sync
    if use_avatar_iv:
        payload["use_avatar_iv_model"] = True

        # Default motion prompt — doğal söz okuma sahnesi
        if not motion_prompt:
            motion_prompt = (
                "The woman speaks naturally and warmly to the camera. "
                "She uses subtle hand gestures, gentle head tilts, and "
                "expressive facial movements that match the emotion of "
                "her words. Her body has small natural movements — "
                "slight shoulder shifts and breathing. Calm, friendly, "
                "engaging delivery."
            )

        payload["custom_motion_prompt"] = motion_prompt
        if enhance_motion:
            payload["enhance_custom_motion_prompt"] = True

    log.info(
        f"HeyGen payload: use_avatar_iv={use_avatar_iv}, "
        f"motion_prompt={'yes' if use_avatar_iv else 'n/a'}, "
        f"dim={width}x{height}"
    )

    log.info(f"HeyGen video başlatılıyor (avatar={avatar_id[:8]}..., "
             f"voice={voice_id[:8]}..., text_len={len(text)})")

    r = requests.post(
        f"{API_BASE}/v2/video/generate",
        headers=_headers(),
        json=payload,
        timeout=60,
        verify=False,
    )

    if r.status_code != 200:
        raise RuntimeError(
            f"HeyGen video/generate HTTP {r.status_code}: {r.text[:400]}"
        )

    data = r.json()
    if data.get("error"):
        raise RuntimeError(f"HeyGen API hatası: {data['error']}")

    video_id = data.get("data", {}).get("video_id")
    if not video_id:
        raise RuntimeError(f"HeyGen video_id dönmedi: {data}")

    log.info(f"✅ HeyGen video başlatıldı: {video_id}")
    return video_id


def get_video_status(video_id: str) -> dict:
    """Video durumunu çeker. Dönüş: {status, video_url, error, ...}

    Önce v3 (GET /v3/videos/{id}); eski v1 video_status.get yedek.
    status değerleri: 'pending', 'processing', 'completed', 'failed'
    """
    r = requests.get(f"{API_BASE}/v3/videos/{video_id}",
                     headers=_headers(json_content=False), timeout=30)
    if r.status_code == 200:
        d = r.json()
        d = d.get("data", d) if isinstance(d, dict) else {}
        st = (d.get("status") or "").lower()
        if st in ("success", "done", "complete"):
            st = "completed"
        if st in ("error", "fail"):
            st = "failed"
        d["status"] = st
        d["video_url"] = d.get("video_url") or d.get("url")
        return d
    r2 = requests.get(
        f"{API_BASE}/v1/video_status.get",
        headers=_headers(json_content=False),
        params={"video_id": video_id},
        timeout=30,
    )
    if r2.status_code != 200:
        raise RuntimeError(
            f"HeyGen video durumu: v3 HTTP {r.status_code} {r.text[:150]} / "
            f"v1 HTTP {r2.status_code} {r2.text[:150]}")
    return r2.json().get("data", {})


def wait_for_video(
    video_id: str,
    max_wait_sec: int = 600,
    poll_interval_sec: int = 10,
) -> str:
    """Video tamamlanana kadar bekler, video_url döner.

    max_wait_sec aşılırsa TimeoutError.
    """
    start = time.time()
    last_status = None
    while time.time() - start < max_wait_sec:
        info = get_video_status(video_id)
        status = info.get("status")

        if status != last_status:
            log.info(f"  ⏳ HeyGen {video_id[:8]}... durum: {status}")
            last_status = status

        if status == "completed":
            url = info.get("video_url")
            if not url:
                raise RuntimeError(
                    f"HeyGen video tamamlandı ama URL boş: {info}"
                )
            elapsed = int(time.time() - start)
            log.info(f"✅ HeyGen video hazır ({elapsed}sn): {video_id}")
            return url

        if status == "failed":
            err = info.get("error") or {}
            if not isinstance(err, dict):
                err = {"message": str(err)}
            # v3 nedeni failure_message / failure_code alanlarında verir
            msg = (info.get("failure_message") or err.get("message")
                   or err.get("detail") or info.get("failure_code")
                   or str(err))
            raise RuntimeError(f"HeyGen video başarısız: {msg}")

        time.sleep(poll_interval_sec)

    raise TimeoutError(
        f"HeyGen video {video_id} {max_wait_sec}sn içinde tamamlanmadı"
    )


def download_video(url: str, output_path: str, timeout: int = 180) -> str:
    """Video URL'inden dosyaya indir."""
    log.info(f"📥 İndiriliyor: {os.path.basename(output_path)}")
    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)

    r = requests.get(url, stream=True, timeout=timeout, verify=False)
    r.raise_for_status()

    total = 0
    with open(output_path, "wb") as f:
        for chunk in r.iter_content(chunk_size=1024 * 1024):
            if chunk:
                f.write(chunk)
                total += len(chunk)

    log.info(f"✅ İndirildi: {output_path} ({total / 1024 / 1024:.1f} MB)")
    return output_path


def list_voices_turkish_female() -> list:
    """Türkçe kadın sesleri listele (debugging için)."""
    r = requests.get(
        f"{API_BASE}/v2/voices",
        headers=_headers(json_content=False),
        timeout=30,
        verify=False,
    )
    r.raise_for_status()
    voices = r.json().get("data", {}).get("voices", [])
    return [
        {"id": v.get("voice_id"), "name": v.get("name")}
        for v in voices
        if (v.get("language", "") or "").lower() == "turkish"
        and (v.get("gender", "") or "").lower() == "female"
    ]


def list_avatar_group_looks(avatar_group_id: str) -> list:
    """Bir avatar grubundaki tüm look'ları listele (debugging için)."""
    r = requests.get(
        f"{API_BASE}/v2/avatar_group/{avatar_group_id}/avatars",
        headers=_headers(json_content=False),
        timeout=30,
        verify=False,
    )
    r.raise_for_status()
    looks = r.json().get("data", {}).get("avatar_list", [])
    return [
        {
            "id": l.get("avatar_id") or l.get("id"),
            "name": l.get("name"),
        }
        for l in looks
    ]
