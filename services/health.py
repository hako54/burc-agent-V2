"""
Haftalık sağlık kontrolü
────────────────────────
Her hafta (varsayılan Pazartesi 09:40 İstanbul) sistemi tarar ve Telegram'a
rapor gönderir. Sorun varsa başında ⚠️ olur.

Kontroller:
  • Yapay zekâ sağlayıcıları (Claude kredisi/anahtarı, Gemini, Groq)
  • ElevenLabs karakter kotası, HeyGen API kotası
  • YouTube ve Instagram bağlantıları (token)
  • Son 7 günün üretimi: burç (hafta içi 6/gün), Söz (2/gün), Instagram
    gönderi sayısı, Instagram kuyruğunda takılan öğe
  • Yorum cevaplarında bozuk metin (JSON, SKIP, NOT_A_NAME…)
  • Disk kullanımı (DATA_DIR)
"""

import os
import json
import shutil
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

log = logging.getLogger(__name__)

BAD_MARKERS = ('{', '"cevap"', "NOT_A_NAME", "SKIP", "```", "Error", "None")


def _data() -> Path:
    return Path(os.environ.get("DATA_DIR", "data"))


def _check(name, fn, out):
    try:
        ok, msg = fn()
    except Exception as e:
        ok, msg = False, f"kontrol hatası: {str(e)[:150]}"
    out.append((ok, name, msg))


def _claude():
    order = os.environ.get("LLM_ORDER", "gemini,groq,claude").lower()
    if not order.startswith("claude"):
        return True, ("kullanılmıyor — metinleri Gemini (ücretsiz) yazıyor, "
                      "Claude son yedek")
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not key:
        return False, "ANTHROPIC_API_KEY yok"
    from anthropic import Anthropic
    model = os.environ.get("CLAUDE_MODEL", "").strip() or "claude-haiku-4-5"
    try:
        Anthropic(api_key=key).messages.create(
            model=model, max_tokens=5,
            messages=[{"role": "user", "content": "ok"}])
        return True, "çalışıyor"
    except Exception as e:
        m = str(e)
        if "credit balance" in m:
            return False, ("KREDİ BİTTİ — içerikler yedek modelle (Gemini) "
                           "üretiliyor. console.anthropic.com → Billing")
        return False, m[:150]


def _gemini():
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        return False, "GEMINI_API_KEY yok"
    r = requests.get("https://generativelanguage.googleapis.com/v1beta/models",
                     params={"key": key}, timeout=20)
    return r.status_code == 200, ("çalışıyor" if r.status_code == 200
                                  else f"HTTP {r.status_code}")


def _tmp(name: str) -> str:
    d = _data() / "tmp"
    d.mkdir(parents=True, exist_ok=True)
    return str(d / name)


def _elevenlabs():
    key = os.environ.get("ELEVENLABS_API_KEY", "").strip()
    if not key:
        return False, "ELEVENLABS_API_KEY yok"
    r = requests.get("https://api.elevenlabs.io/v1/user/subscription",
                     headers={"xi-api-key": key}, timeout=20)
    if r.status_code == 200:
        d = r.json()
        used, lim = d.get("character_count", 0), d.get("character_limit", 0) or 1
        left = lim - used
        reset = d.get("next_character_count_reset_unix")
        when = (datetime.fromtimestamp(reset).strftime("%d.%m")
                if reset else "?")
        pct = left * 100 // lim
        return pct >= 15, f"kalan {left:,} karakter (%{pct}), yenilenme {when}"
    # Anahtarın kota okuma izni yoksa gerçek bir kısa seslendirme dene
    from services.tts import generate_tts
    path = _tmp("health_tts.mp3")
    generate_tts("Test.", path)
    ok = os.path.exists(path) and os.path.getsize(path) > 500
    return ok, ("seslendirme çalışıyor (kota bilgisi okunamadı)" if ok
                else "seslendirme üretilemedi")


def _heygen():
    """Astrolog klipleri için ses yüklemeyi gerçekten dener (28 Kasım'da
    HeyGen eski yükleme adresini kapatmıştı)."""
    import subprocess
    from services import presenter
    path = _tmp("health_silence.mp3")
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                    "anullsrc=r=22050:cl=mono", "-t", "1", path],
                   check=True, timeout=30)
    aid = presenter._upload_audio(path)
    return True, f"ses yükleme çalışıyor ({aid[:8]}…)"


def _youtube():
    from services.youtube import get_youtube_service
    names = []
    for ch in ("burc", "onelineadayy"):
        yt = get_youtube_service(channel_id=ch)
        it = yt.channels().list(part="snippet", mine=True).execute()["items"]
        names.append(it[0]["snippet"]["title"])
    return True, "bağlı: " + ", ".join(names)


def _instagram():
    from services import instagram
    me = instagram.account_info()
    return True, (f"@{me.get('username')} · {me.get('followers_count')} "
                  f"takipçi")


def _history(channel: str, days: int = 7) -> list:
    f = _data() / channel / "history.json"
    try:
        items = json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        return []
    since = (datetime.now() - timedelta(days=days)).isoformat()
    return [h for h in items if h.get("generated_at", "") >= since]


def _burc_production():
    from services.tr_locale import now_local
    h = _history("burc")
    per_day = {}
    for x in h:
        if x.get("youtube_url"):
            d = x["generated_at"][:10]
            per_day[d] = per_day.get(d, 0) + 1
    missing = []
    today = now_local().date()
    for i in range(1, 8):
        d = today - timedelta(days=i)
        if d.weekday() < 5 and per_day.get(d.isoformat(), 0) < 6:
            missing.append(f"{d.strftime('%d.%m')}: {per_day.get(d.isoformat(), 0)}/6")
    total = sum(per_day.values())
    if missing:
        return False, f"{total} video; eksik günler: " + ", ".join(missing)
    return True, f"{total} video, hafta içi her gün 6/6"


def _soz_production():
    h = [x for x in _history("onelineadayy") if x.get("youtube_url")]
    return len(h) >= 12, f"{len(h)} video (beklenen ~14)"


def _ig_posts():
    from services import instagram
    uid = instagram._user_id()
    since = datetime.now(timezone.utc) - timedelta(days=7)
    media = instagram._api("GET", f"{uid}/media", fields="timestamp",
                           limit=100).get("data", [])
    n = sum(1 for m in media if datetime.strptime(
        m["timestamp"], "%Y-%m-%dT%H:%M:%S%z") >= since)
    q = instagram._load_queue()
    stuck = [i for i in q if i.get("attempts", 0) > 0]
    msg = f"son 7 günde {n} gönderi; kuyrukta {len(q)} öğe"
    if stuck:
        msg += f", {len(stuck)} tanesi hata almış: {stuck[0].get('last_error', '')[:80]}"
    return n >= 30 and not stuck, msg


def _bad_replies():
    from services import ig_comments
    bad = [c for c in ig_comments.overview(days=7)
           if c.get("mine") and any(b in (c.get("text") or "")
                                    for b in BAD_MARKERS)]
    if bad:
        return False, (f"{len(bad)} bozuk görünen cevap, ör: "
                       f"{bad[0]['text'][:80]!r} — /api/instagram/comments/repair")
    return True, "bozuk cevap yok"


def _disk():
    total = 0
    for p in _data().rglob("*"):
        try:
            if p.is_file():
                total += p.stat().st_size
        except Exception:
            pass
    import shutil
    try:
        u = shutil.disk_usage(_data())
        free = u.free
        cap = f" / {u.total / 1e9:.2f} GB, boş {free / 1e9:.2f} GB"
    except Exception:
        free, cap = 1e12, ""
    return (free > 80_000_000,
            f"veri klasörü {total / 1e9:.2f} GB{cap}")


def _processes():
    """Kapatılmayan ffmpeg süreçleri birikince render'lar düşüyordu."""
    n = 0
    for pid in os.listdir("/proc"):
        if pid.isdigit():
            try:
                with open(f"/proc/{pid}/cmdline", "rb") as f:
                    if b"ffmpeg" in f.read():
                        n += 1
            except Exception:
                pass
    return n < 15, f"açık ffmpeg süreci: {n}"


CHECKS = [
    ("Gemini (birincil yapay zekâ)", _gemini), ("Claude (son yedek)", _claude),
    ("ElevenLabs (ses)", _elevenlabs), ("HeyGen (astrolog)", _heygen),
    ("YouTube", _youtube), ("Instagram", _instagram),
    ("Burç videoları", _burc_production), ("Söz videoları", _soz_production),
    ("Instagram gönderileri", _ig_posts), ("Yorum cevapları", _bad_replies),
    ("Disk", _disk), ("Süreçler", _processes),
]


def run() -> dict:
    out = []
    for name, fn in CHECKS:
        _check(name, fn, out)
    problems = [x for x in out if not x[0]]
    lines = [f"{'✅' if ok else '⚠️'} <b>{n}</b>: {m}" for ok, n, m in out]
    head = (f"🩺 <b>Sistem kontrolü</b> — "
            + ("her şey yolunda ✅" if not problems
               else f"{len(problems)} sorun var ⚠️"))
    text = head + "\n\n" + "\n".join(lines)
    return {"ok": not problems, "text": text,
            "checks": [{"ok": ok, "name": n, "msg": m} for ok, n, m in out]}


def scheduled_job() -> None:
    """Her sabah çalışır. Sorun yoksa tek satır; sorun varsa ya da
    pazartesiyse tam rapor gönderir."""
    try:
        res = run()
        from telegram_bot import send as tg_send
        from services.tr_locale import now_local
        full = (not res["ok"]) or now_local().weekday() == 0
        if full:
            tg_send(res["text"])
        else:
            n = len(res["checks"])
            tg_send(f"🩺 Sistem kontrolü: her şey yolunda ✅ ({n}/{n})")
        log.info(f"🩺 Sağlık kontrolü gönderildi (sorunsuz={res['ok']})")
    except Exception:
        log.exception("Sağlık kontrolü başarısız")
