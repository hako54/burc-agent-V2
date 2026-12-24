"""
Flask Web Uygulaması (Çoklu Kanal)

Sayfa yapısı:
- /                   → Giriş sayfası, kanal seçici
- /channel/<id>       → Belirli bir kanalın paneli
- /admin/channels     → Kanal yönetimi (ekle/sil/düzenle)

API endpoint'leri kanal bazında çalışır:
  /api/<channel_id>/signs
  /api/<channel_id>/produce/<sign>
  /api/<channel_id>/approve/<sign>
  /api/<channel_id>/history
  /api/<channel_id>/youtube/recent
"""

import os
import hmac
import json
import logging
import threading
from urllib.parse import quote
from pathlib import Path
from datetime import datetime
from flask import (
    Flask, render_template, jsonify, request,
    send_from_directory, abort, redirect, url_for, Response
)

import bootstrap
bootstrap.setup_all()

from zodiac import ZODIAC_SIGNS, normalize_sign, get_sign, all_sign_keys
from pipeline import produce_and_upload, produce_all_signs
from telegram_bot import start_background as start_telegram_bg
from scheduler import start_scheduler
import job_tracker as jt
import channel_registry as ch_registry
import channel_modules
import approval
from services.tr_locale import tr_date, now_local

log = logging.getLogger(__name__)

app = Flask(__name__)


# ── Erişim kontrolü ───────────────────────────────────────────────
# PANEL_PASSWORD set edilirse tüm sayfalar ve API'ler HTTP Basic Auth
# ister (kullanıcı adı: PANEL_USER, varsayılan "admin"). /health açık
# kalır ki Railway healthcheck çalışsın.
_PUBLIC_PATHS = {"/health", "/gizlilik", "/veri-silme", "/burclar"}


def _panel_auth_ok() -> bool:
    password = os.environ.get("PANEL_PASSWORD", "")
    if not password:
        return True
    auth = request.authorization
    if not auth:
        return False
    user = os.environ.get("PANEL_USER", "admin")
    return (hmac.compare_digest(auth.username or "", user)
            and hmac.compare_digest(auth.password or "", password))


def _admin_key_ok() -> bool:
    """Geçici admin endpoint'leri için ?key= kontrolü.
    ADMIN_KEY set edilmemişse bu endpoint'ler tamamen kapalıdır."""
    expected = os.environ.get("ADMIN_KEY", "")
    given = request.args.get("key", "")
    return bool(expected) and hmac.compare_digest(given, expected)


@app.before_request
def require_panel_auth():
    # /pub/<imza>/<dosya>: Instagram'ın videoyu indirebilmesi için
    # şifresiz ama imzalı bağlantı (imza route'ta doğrulanır)
    # /api/manychat/: ManyChat'in çağırdığı uç; kendi anahtarıyla korunur
    if (request.path in _PUBLIC_PATHS or request.path.startswith("/pub/")
            or request.path.startswith("/api/manychat/")
            or _panel_auth_ok()):
        return None
    return Response(
        "Giriş gerekli", 401,
        {"WWW-Authenticate": 'Basic realm="Burc Agent", charset="UTF-8"'},
    )


if not os.environ.get("PANEL_PASSWORD"):
    log.warning("⚠ PANEL_PASSWORD tanımlı değil — web paneli herkese açık!")

# Batch iş durumu — kanal bazlı
_batch_state = {}
_batch_lock = threading.Lock()

# Scheduler instance — yeniden yüklemeler için tutulur
_scheduler_instance = None


# ── Sayfalar ──────────────────────────────────────────────────────

@app.route("/")
def index():
    """Giriş sayfası — kanal seçici."""
    return render_template("landing.html")


@app.route("/channel/<channel_id>")
def channel_panel(channel_id):
    """Belirli bir kanalın paneli."""
    channel = ch_registry.get_channel(channel_id)
    if not channel:
        return redirect(url_for("index"))
    return render_template("dashboard.html", channel=channel)


@app.route("/admin/channels")
def admin_channels():
    """Kanal yönetim sayfası."""
    return render_template("channels_admin.html")


@app.route("/health")
def health():
    return jsonify({"status": "ok", "time": datetime.now().isoformat()})


# ── Kanal Yönetimi API ────────────────────────────────────────────

@app.route("/api/presenter")
def presenter_status():
    """AI astrolog sunucu durumu + HeyGen'deki fotoğraf avatarları
    (HEYGEN_PRESENTER_AVATAR_ID için id seçmek amacıyla)."""
    from services import presenter
    info = {
        "enabled": presenter.enabled(),
        "has_api_key": bool(os.environ.get("HEYGEN_API_KEY")),
        "avatar_id": presenter.avatar_id() or None,
        "switch_on": presenter._flag("ZODIAC_PRESENTER"),
        "avatar_iv": presenter._flag("HEYGEN_PRESENTER_AVATAR_IV"),
        "outro": presenter.outro_enabled(),
        "cached_clips": sorted(p.name for p in presenter._cache_dir().glob("*.mp4"))
        if presenter._cache_dir().exists() else [],
    }
    if info["has_api_key"]:
        try:
            info["talking_photos"] = presenter.list_talking_photos()
        except Exception as e:
            info["talking_photos_error"] = str(e)[:300]
        try:
            info["avatar_groups"] = presenter.list_avatar_groups()
        except Exception as e:
            info["avatar_groups_error"] = str(e)[:300]
    return jsonify(info)


@app.route("/api/channels")
def api_channels():
    """Tüm kanalları listele."""
    return jsonify({
        "channels": ch_registry.list_channels(),
        "types": ch_registry.CHANNEL_TYPES,
    })


@app.route("/api/channels", methods=["POST"])
def api_channel_create():
    """Yeni kanal ekle."""
    data = request.get_json() or {}
    try:
        channel = ch_registry.add_channel(
            channel_id=data.get("id", "").strip(),
            name=data.get("name", "").strip(),
            channel_type=data.get("type", "zodiac"),
            youtube_url=data.get("youtube_url", "").strip(),
            color=data.get("color", "#d4af37"),
            auto_schedule=bool(data.get("auto_schedule", False)),
        )
        return jsonify({"channel": channel, "status": "created"})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400


@app.route("/api/channels/<channel_id>", methods=["PUT"])
def api_channel_update(channel_id):
    """Kanal bilgilerini güncelle (name, youtube_url, color, voice_*, auto_schedule,
    schedule_times). Saat değişince /api/scheduler/reload çağrılmalı."""
    data = request.get_json() or {}
    try:
        channel = ch_registry.update_channel(
            channel_id,
            name=data.get("name"),
            youtube_url=data.get("youtube_url"),
            color=data.get("color"),
            voice_id=data.get("voice_id"),
            voice_stability=data.get("voice_stability"),
            voice_style=data.get("voice_style"),
            voice_speed=data.get("voice_speed"),
            auto_schedule=data.get("auto_schedule"),
            schedule_times=data.get("schedule_times"),
        )
        return jsonify({"channel": channel})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400


@app.route("/api/voices")
def api_voices():
    """Sesleri 3 kaynaktan toplar:
    1. Önerilen Türkçe-uyumlu ElevenLabs sesleri (hardcoded)
    2. Kullanıcının ElevenLabs hesabındaki özel sesler (API'den)
    3. Kullanıcının manuel eklediği sesler (data/custom_voices.json)
    """
    # 1) Hardcoded öneri listesi
    recommended = [
        {"id": "21m00Tcm4TlvDq8ikWAM", "name": "Rachel",
         "description": "Sıcak anlatımcı, kadın", "gender": "female",
         "source": "recommended"},
        {"id": "XB0fDUnXU5powFXDhCwa", "name": "Charlotte",
         "description": "Sakin, mistik, kadın", "gender": "female",
         "source": "recommended"},
        {"id": "EXAVITQu4vr4xnSDxMaL", "name": "Bella",
         "description": "Yumuşak, genç kadın", "gender": "female",
         "source": "recommended"},
        {"id": "9BWtsMINqrJLrRacOk9x", "name": "Aria",
         "description": "Duygusal, empatik", "gender": "female",
         "source": "recommended"},
        {"id": "XrExE9yKIg1WjnnlVkGX", "name": "Matilda",
         "description": "Tatlı, naif", "gender": "female",
         "source": "recommended"},
        {"id": "pFZP5JQG7iQjIQuC4Bku", "name": "Lily",
         "description": "Sıcak, genç", "gender": "female",
         "source": "recommended"},
        {"id": "AZnzlk1XvdvUeBnXmlld", "name": "Domi",
         "description": "Güçlü, kararlı", "gender": "female",
         "source": "recommended"},
        {"id": "ThT5KcBeYPX3keUQqHPh", "name": "Dorothy",
         "description": "Olgun, sakin", "gender": "female",
         "source": "recommended"},
        {"id": "pNInz6obpgDQGcFmaJgB", "name": "Adam",
         "description": "Derin, anlatımcı", "gender": "male",
         "source": "recommended"},
        {"id": "VR6AewLTigWG4xSOukaG", "name": "Arnold",
         "description": "Vurgulu, etkileyici", "gender": "male",
         "source": "recommended"},
        {"id": "yoZ06aMxZJJ28mfd3POQ", "name": "Sam",
         "description": "Genç, dinamik", "gender": "male",
         "source": "recommended"},
        {"id": "TxGEqnHWrfWFTfGW9XjX", "name": "Josh",
         "description": "Sıcak, anlatımcı erkek", "gender": "male",
         "source": "recommended"},
        {"id": "onwK4e9ZLuTAKqWW03F9", "name": "Daniel",
         "description": "Profesyonel, ciddi", "gender": "male",
         "source": "recommended"},
    ]

    # 2) ElevenLabs hesabından çek (API key ile)
    elevenlabs_voices = []
    api_key = os.environ.get("ELEVENLABS_API_KEY")
    if api_key:
        try:
            import requests
            r = requests.get(
                "https://api.elevenlabs.io/v1/voices",
                headers={"xi-api-key": api_key},
                timeout=10, verify=False,
            )
            if r.status_code == 200:
                voices_resp = r.json().get("voices", [])
                recommended_ids = {v["id"] for v in recommended}
                for v in voices_resp:
                    vid = v.get("voice_id")
                    if not vid or vid in recommended_ids:
                        continue
                    labels = v.get("labels", {}) or {}
                    elevenlabs_voices.append({
                        "id": vid,
                        "name": v.get("name", "(adsız)"),
                        "description": labels.get("description")
                                       or labels.get("description_short")
                                       or labels.get("accent", "")
                                       or "ElevenLabs hesabından",
                        "gender": labels.get("gender", "unknown"),
                        "source": "elevenlabs",
                        "category": v.get("category", ""),
                    })
        except Exception as e:
            log.warning(f"ElevenLabs voices fetch hata: {e}")

    # 3) Custom (kullanıcının manuel eklediği)
    custom_voices = _load_custom_voices()

    return jsonify({
        "voices": recommended + custom_voices + elevenlabs_voices,
        "recommended_count": len(recommended),
        "elevenlabs_count": len(elevenlabs_voices),
        "custom_count": len(custom_voices),
    })


def _custom_voices_file():
    return Path(os.environ.get("DATA_DIR", "data")) / "custom_voices.json"


def _load_custom_voices() -> list:
    p = _custom_voices_file()
    if not p.exists():
        return []
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return []


def _save_custom_voices(voices: list):
    p = _custom_voices_file()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(voices, ensure_ascii=False, indent=2),
                 encoding="utf-8")


@app.route("/api/voices/custom", methods=["POST"])
def api_voice_add_custom():
    """Manuel ses ekle.
    Body: {"id": "voice_id", "name": "...", "description": "...", "gender": "..."}
    """
    data = request.get_json() or {}
    vid = (data.get("id") or "").strip()
    name = (data.get("name") or "").strip()
    if not vid or not name:
        return jsonify({"error": "id ve name zorunlu"}), 400

    voices = _load_custom_voices()
    if any(v["id"] == vid for v in voices):
        return jsonify({"error": "Bu Voice ID zaten ekli"}), 400

    new_voice = {
        "id": vid,
        "name": name,
        "description": (data.get("description") or "Özel").strip(),
        "gender": data.get("gender", "unknown"),
        "source": "custom",
    }
    voices.append(new_voice)
    _save_custom_voices(voices)
    return jsonify({"voice": new_voice, "status": "added"})


@app.route("/api/voices/custom/<voice_id>", methods=["DELETE"])
def api_voice_delete_custom(voice_id):
    voices = _load_custom_voices()
    new_voices = [v for v in voices if v["id"] != voice_id]
    if len(new_voices) == len(voices):
        return jsonify({"error": "Ses bulunamadı"}), 404
    _save_custom_voices(new_voices)
    return jsonify({"status": "deleted"})


@app.route("/api/scheduler/reload", methods=["POST"])
def api_scheduler_reload():
    """Scheduler'ı yeniden yükler — kanal saatleri değiştiğinde çağrılır."""
    try:
        from scheduler import start_scheduler
        global _scheduler_instance
        # Mevcut scheduler'ı durdur
        if _scheduler_instance is not None:
            try:
                _scheduler_instance.shutdown(wait=False)
            except Exception:
                pass
        # Yeniden başlat
        _scheduler_instance = start_scheduler()
        return jsonify({"status": "reloaded"})
    except Exception as e:
        log.exception("Scheduler reload hata")
        return jsonify({"error": str(e)}), 500


@app.route("/api/<channel_id>/smart-produce", methods=["POST"])
def api_channel_smart_produce(channel_id):
    """Motivasyon kanalı için yaratıcı konu önerisi + üretim.
    Body: {"time_of_day": "sabah" | "akşam"}
    """
    channel = ch_registry.get_channel(channel_id)
    if not channel:
        return jsonify({"error": "Kanal bulunamadı"}), 404

    if channel.get("type") != "motivation":
        return jsonify({
            "error": "Smart üretim sadece motivasyon kanallarında çalışır"
        }), 400

    data = request.get_json(silent=True) or {}
    time_of_day = data.get("time_of_day", "sabah")
    if time_of_day not in ("sabah", "akşam"):
        time_of_day = "sabah"

    def run():
        try:
            from services.topic_suggester import suggest_topic_for_motivation
            from pipeline import produce_content

            suggestion = suggest_topic_for_motivation(
                channel_id=channel_id, time_of_day=time_of_day,
            )
            log.info(f"Smart suggestion ({channel_id}, {time_of_day}): "
                     f"{suggestion['topic']}")
            produce_content(
                channel_id=channel_id,
                topic_key=suggestion["slug"],
                custom_topic=suggestion["topic"],
                upload=True,
                source="web",
                require_approval=True,  # Manuel tetikleme = onay iste
            )
        except Exception as e:
            log.exception(f"Smart produce {channel_id} hata")

    threading.Thread(target=run, daemon=True).start()
    return jsonify({
        "channel_id": channel_id,
        "time_of_day": time_of_day,
        "status": "running",
    })


@app.route("/api/<channel_id>/batch", methods=["POST"])
def api_channel_batch(channel_id):
    """Manuel batch üretimi başlatır.
    Body: {
      "group": "today" | "tomorrow" | "all",
      "require_approval": false (varsayılan)
    }
    """
    channel = ch_registry.get_channel(channel_id)
    if not channel:
        return jsonify({"error": "Kanal bulunamadı"}), 404

    if channel.get("type") != "zodiac":
        return jsonify({
            "error": "Batch sadece zodiac (burç) kanallarında çalışır"
        }), 400

    data = request.get_json(silent=True) or {}
    group_type = data.get("group", "today")
    require_approval = bool(data.get("require_approval", False))

    from zodiac import get_todays_group, group_for_date, all_sign_keys
    from datetime import timedelta

    if group_type == "today":
        topic_keys = get_todays_group()
        label = "Bugünün 6 burcu"
    elif group_type == "tomorrow":
        topic_keys = group_for_date(now_local() + timedelta(days=1))
        label = "Yarının 6 burcu"
    elif group_type == "all":
        topic_keys = all_sign_keys()
        label = "12 burç"
    else:
        return jsonify({"error": "Geçersiz grup"}), 400

    def run():
        try:
            from pipeline import produce_topics
            log.info(f"Manuel batch başladı: {label} ({channel_id})")
            results = produce_topics(
                channel_id=channel_id,
                topic_keys=topic_keys,
                upload=True,
                source="web",
                scheduled_publish_at=None,
            )
            try:
                from telegram_bot import send as tg_send
                s = len(results["success"])
                f = len(results["failed"])
                tg_send(
                    f"🌐 <b>Manuel batch tamamlandı</b>\n"
                    f"📺 {channel.get('name')}\n"
                    f"✅ {s}/{len(topic_keys)} başarılı"
                    + (f"\n❌ {f} başarısız" if f else "")
                )
            except Exception:
                pass
        except Exception as e:
            log.exception(f"Manuel batch {channel_id} hata")

    threading.Thread(target=run, daemon=True).start()
    return jsonify({
        "channel_id": channel_id,
        "group": group_type,
        "topics": topic_keys,
        "label": label,
        "status": "running",
    })


@app.route("/api/<channel_id>/group-info")
def api_channel_group_info(channel_id):
    """Bugün/yarın hangi grup üretiliyor öğren."""
    from zodiac import group_for_date, group_label, get_sign
    from datetime import timedelta

    today = now_local()
    tomorrow = today + timedelta(days=1)

    today_group = group_for_date(today)
    tomorrow_keys = group_for_date(tomorrow)

    def keys_to_meta(keys):
        return [
            {"key": k, "name": get_sign(k)["name"],
             "symbol": get_sign(k)["symbol"]}
            for k in keys
        ]

    return jsonify({
        "today": {
            "date": tr_date(today),
            "day_type": group_label(today),
            "keys": today_group,
            "topics": keys_to_meta(today_group),
        },
        "tomorrow": {
            "date": tr_date(tomorrow),
            "day_type": group_label(tomorrow),
            "keys": tomorrow_keys,
            "topics": keys_to_meta(tomorrow_keys),
        },
    })


@app.route("/api/voice-test", methods=["POST"])
def api_voice_test():
    """Verilen voice config ile kısa bir test sesi üretir.
    Body: {"voice_id": "...", "stability": 0.5, "style": 0.4, "speed": 1.0,
           "text": "test metni" (opsiyonel)}
    Dönüş: dosya URL'si"""
    data = request.get_json() or {}
    voice_id = data.get("voice_id", "21m00Tcm4TlvDq8ikWAM")
    text = data.get("text") or (
        "Merhaba, bu bir ses testidir. "
        "Bugün kendine iyi davranmayı unutma."
    )

    voice_config = {
        "voice_id": voice_id,
        "stability": float(data.get("stability", 0.50)),
        "style": float(data.get("style", 0.35)),
        "speed": float(data.get("speed", 0.95)),
        "similarity_boost": 0.75,
    }

    try:
        from services.tts import generate_tts
        # Output dizinine geçici dosya
        ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:18]
        filename = f"voice_test_{ts}.mp3"
        out_path = str(Path(os.environ.get("OUTPUT_DIR", "output")) / filename)
        generate_tts(text, out_path, voice_config=voice_config)
        return jsonify({
            "ok": True,
            "url": f"/output/{filename}",
            "filename": filename,
        })
    except Exception as e:
        log.exception("Voice test hata")
        return jsonify({"error": str(e)[:200]}), 500


@app.route("/api/channels/<channel_id>", methods=["DELETE"])
def api_channel_delete(channel_id):
    try:
        channel = ch_registry.remove_channel(channel_id)
        return jsonify({"channel": channel, "status": "deleted"})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400


# ── Kanal Bazlı Üretim API ────────────────────────────────────────

@app.route("/api/<channel_id>/signs")
def api_channel_signs(channel_id):
    """Kanal detayı + konu listesi (content_type'a göre)."""
    channel = ch_registry.get_channel(channel_id)
    if not channel:
        return jsonify({"error": "Kanal bulunamadı"}), 404

    module = channel_modules.load_module(channel["id"],
                                         channel.get("type", "zodiac"))
    topics = module.get_topics()
    meta = module.CHANNEL_META

    signs = [
        {
            "key": t["key"],
            "name": t["name"],
            "symbol": t.get("icon", t.get("emoji", "✨")),
            "emoji": t.get("emoji", t.get("icon", "✨")),
            "element": t.get("meta", ""),
            "dates": t.get("subtitle", ""),
            "color": t.get("color", "#d4af37"),
        }
        for t in topics
    ]
    return jsonify({
        "channel": channel,
        "signs": signs,
        "topics": topics,
        "content_type": {
            "id": meta["type_id"],
            "name": meta["type_name"],
            "icon": meta["icon"],
            "supports_manual": meta.get("supports_manual", True),
            "supports_auto": meta.get("supports_auto", False),
        },
    })


@app.route("/api/<channel_id>/produce/<sign_key>", methods=["POST"])
def api_channel_produce(channel_id, sign_key):
    """Belirli kanala bir konu video üretimi başlat.
    Body: {"upload": bool, "require_approval": bool, "custom_topic": str}
    """
    channel = ch_registry.get_channel(channel_id)
    if not channel:
        return jsonify({"error": "Kanal bulunamadı"}), 404

    key = (sign_key or "").lower().strip()
    if not key:
        return jsonify({"error": "Konu anahtarı eksik"}), 400

    data = request.get_json(silent=True) or {}
    upload = bool(data.get("upload", True))
    require_approval = bool(data.get("require_approval", True))
    custom_topic = (data.get("custom_topic") or "").strip() or None

    job_key = f"{channel_id}:{key}"
    if jt.is_running(job_key):
        return jsonify({
            "error": "Bu kanal + konu için işlem zaten çalışıyor",
            "job": jt.get_job(job_key),
        }), 409

    jt.start_job(job_key, source="web")

    def run():
        try:
            from pipeline import produce_content
            produce_content(
                channel_id=channel_id, topic_key=key,
                custom_topic=custom_topic,
                upload=upload, source="web",
                require_approval=require_approval,
            )
        except Exception as e:
            log.exception(f"Web job {channel_id}/{key} hata")

    threading.Thread(target=run, daemon=True).start()
    return jsonify({
        "channel_id": channel_id,
        "sign_key": key,
        "status": "running",
        "require_approval": require_approval,
    })


@app.route("/api/<channel_id>/cancel/<sign_key>", methods=["POST"])
def api_channel_cancel(channel_id, sign_key):
    """Çalışan bir üretimi iptal eder."""
    import cancel_manager
    key = (sign_key or "").lower().strip()
    job_key = f"{channel_id}:{key}"
    cancelled = cancel_manager.cancel_job(job_key)
    report = cancel_manager.get_resource_report(job_key)
    return jsonify({
        "cancelled": cancelled,
        "sign_key": key,
        "channel_id": channel_id,
        "report": report,
    })


@app.route("/api/<channel_id>/resources/<sign_key>")
def api_channel_resources(channel_id, sign_key):
    """O an harcanan kaynakların özeti."""
    import cancel_manager
    key = (sign_key or "").lower().strip()
    job_key = f"{channel_id}:{key}"
    return jsonify({"report": cancel_manager.get_resource_report(job_key)})


@app.route("/api/<channel_id>/approve/<sign_key>", methods=["POST"])
def api_channel_approve(channel_id, sign_key):
    from pipeline import approve_and_upload
    key = (sign_key or "").lower().strip()
    if not key:
        return jsonify({"error": "Konu eksik"}), 400

    def run():
        try:
            approve_and_upload(topic_key=key, channel_id=channel_id,
                               source="web")
        except Exception as e:
            log.exception(f"Approve {channel_id}/{key} hata")

    threading.Thread(target=run, daemon=True).start()
    return jsonify({"sign_key": key, "channel_id": channel_id,
                    "status": "uploading"})


@app.route("/api/<channel_id>/reject/<sign_key>", methods=["POST"])
def api_channel_reject(channel_id, sign_key):
    from pipeline import reject_pending
    key = (sign_key or "").lower().strip()
    if not key:
        return jsonify({"error": "Konu eksik"}), 400
    try:
        reject_pending(topic_key=key, channel_id=channel_id, source="web")
        return jsonify({"sign_key": key, "status": "rejected"})
    except Exception as e:
        return jsonify({"error": str(e)}), 400


@app.route("/api/<channel_id>/pending")
def api_channel_pending(channel_id):
    return jsonify({"pending": approval.list_pending(channel_id=channel_id)})


@app.route("/api/<channel_id>/jobs")
def api_channel_jobs(channel_id):
    """O kanala ait aktif işleri filtrele."""
    prefix = f"{channel_id}:"
    all_jobs = jt.all_jobs()
    channel_jobs = {}
    for key, job in all_jobs.items():
        if key.startswith(prefix):
            sign_only = key[len(prefix):]
            channel_jobs[sign_only] = job
    return jsonify({"jobs": channel_jobs, "batch": _batch_state.get(channel_id, {})})


@app.route("/api/<channel_id>/history")
def api_channel_history(channel_id):
    """Kanal bazlı history."""
    history_file = (Path(os.environ.get("DATA_DIR", "data"))
                    / channel_id / "history.json")
    if not history_file.exists():
        return jsonify({"history": []})
    try:
        data = json.loads(history_file.read_text(encoding="utf-8"))
        data = sorted(data, key=lambda e: e.get("generated_at", ""),
                      reverse=True)
        return jsonify({"history": data[:50]})
    except Exception as e:
        return jsonify({"history": [], "error": str(e)})


@app.route("/api/<channel_id>/youtube/recent")
def api_channel_youtube_recent(channel_id):
    """O kanalın YouTube'dan son videolarını çeker."""
    try:
        from services.youtube import get_youtube_service
        yt = get_youtube_service(channel_id=channel_id)

        ch_resp = yt.channels().list(part="snippet,contentDetails",
                                     mine=True).execute()
        if not ch_resp.get("items"):
            return jsonify({"videos": []})

        channel = ch_resp["items"][0]
        uploads_playlist = channel["contentDetails"]["relatedPlaylists"]["uploads"]

        pl_resp = yt.playlistItems().list(
            part="snippet,contentDetails",
            playlistId=uploads_playlist,
            maxResults=50,
        ).execute()

        videos = []
        for item in pl_resp.get("items", []):
            vid_id = item["contentDetails"]["videoId"]
            snip = item["snippet"]
            videos.append({
                "youtube_id": vid_id,
                "youtube_url": f"https://youtube.com/shorts/{vid_id}",
                "short_url": f"https://youtu.be/{vid_id}",
                "title": snip.get("title", ""),
                "published_at": snip.get("publishedAt", ""),
                "thumbnail": snip.get("thumbnails", {}).get("medium", {}).get("url", ""),
            })
        videos.sort(key=lambda v: v.get("published_at", ""), reverse=True)
        return jsonify({
            "videos": videos,
            "channel_title": channel["snippet"].get("title", ""),
            "channel_url": f"https://youtube.com/channel/{channel['id']}",
        })
    except Exception as e:
        log.exception(f"YouTube recent fetch hata ({channel_id})")
        return jsonify({"videos": [], "error": str(e)[:200]}), 500


# ── Videoları sun ──────────────────────────────────────────────────

@app.route("/pub/<sig>/<filename>")
def serve_public(sig, filename):
    """Instagram'ın Reels videosunu/kapağını indirdiği imzalı bağlantı."""
    from services import instagram
    if not instagram.verify(sig, filename):
        abort(404)
    path = instagram.public_file_path(filename)
    if not path:
        abort(404)
    return send_from_directory(path.parent, path.name, conditional=True)


@app.route("/api/instagram")
def instagram_status():
    """Instagram bağlantı durumu ve yayın kuyruğu."""
    from services import instagram
    info = {"enabled": instagram.enabled(),
            "channels": os.environ.get("INSTAGRAM_CHANNELS", "burc"),
            "queue": [{k: i.get(k) for k in ("id", "topic_key",
                                             "publish_after", "attempts",
                                             "last_error")}
                      for i in instagram.queue_status()]}
    if info["enabled"]:
        try:
            info["account"] = instagram.account_info()
        except Exception as e:
            info["account_error"] = str(e)[:300]
    return jsonify(info)


@app.route("/api/instagram/stats")
def instagram_stats():
    """Son gönderilerin beğeni/yorum/izlenme istatistikleri."""
    from services import instagram
    try:
        return jsonify(instagram.media_stats(
            int(request.args.get("limit", 100)),
            int(request.args.get("offset", 0))))
    except Exception as e:
        return jsonify({"error": str(e)[:300]}), 500


@app.route("/api/instagram/produce/<kind>", methods=["POST"])
def instagram_produce(kind):
    """Instagram'a özel Reels üretip hemen paylaşır (manifest/numeroloji).
    Gövde: {"theme": "bolluk ve bereket"} (opsiyonel)."""
    from services import instagram, ig_content
    if kind not in ("manifest", "numeroloji", "gokolayi", "liste"):
        return jsonify({"error": "kind: manifest | numeroloji | gokolayi | liste"}), 400
    if not instagram.enabled():
        return jsonify({"error": "Instagram bağlı değil"}), 400
    theme = (request.get_json(silent=True) or {}).get("theme")

    def run():
        try:
            ig_content.produce(kind, theme=theme)
        except Exception as e:
            log.exception("Instagram üretim hatası")
            try:
                from telegram_bot import send as tg_send
                tg_send(f"⚠️ Instagram {kind} üretilemedi: {str(e)[:200]}")
            except Exception:
                pass

    threading.Thread(target=run, daemon=True).start()
    return jsonify({"status": "running", "kind": kind, "theme": theme})


@app.route("/api/instagram/burc/today", methods=["POST"])
def instagram_burc_today():
    """Bugünün burçlarını YouTube'a dokunmadan yeniden üretip Instagram'a
    ayrı Reels olarak (burca özel kapakla) gönderir. Gövde:
    {"signs": ["koc", ...]} (opsiyonel; yoksa bugün YouTube'a gidenler)."""
    from services import instagram
    from services.tr_locale import now_local
    import pipeline
    if not instagram.channel_enabled("burc"):
        return jsonify({"error": "Instagram burç kanalı kapalı "
                                 "(INSTAGRAM_CHANNELS)"}), 400
    signs = (request.get_json(silent=True) or {}).get("signs")
    if not signs:
        today = now_local().strftime("%Y-%m-%d")
        hist = Path(os.environ.get("DATA_DIR", "data")) / "burc" / "history.json"
        try:
            data = json.loads(hist.read_text(encoding="utf-8"))
        except Exception:
            data = []
        signs = []
        for e in sorted(data, key=lambda e: e.get("generated_at", "")):
            k = e.get("topic_key")
            if (e.get("youtube_id") and k and k not in signs
                    and e.get("generated_at", "").startswith(today)):
                signs.append(k)
    if not signs:
        return jsonify({"error": "Bugün üretilmiş burç yok"}), 400

    def run():
        for k in signs:
            try:
                pipeline.produce_content("burc", k, upload=False,
                                         source="instagram", ig_only=True)
            except Exception as e:
                log.exception(f"Instagram burç üretimi başarısız: {k}")
                try:
                    from telegram_bot import send as tg_send
                    tg_send(f"⚠️ Instagram {k} Reels üretilemedi: "
                            f"{str(e)[:200]}")
                except Exception:
                    pass

    threading.Thread(target=run, daemon=True).start()
    return jsonify({"status": "running", "signs": signs})


@app.route("/api/backup/run", methods=["POST"])
def backup_run():
    """Şifreli yedeği hemen alıp Telegram'a gönderir."""
    from services import backup
    try:
        return jsonify(backup.send_backup())
    except Exception as e:
        return jsonify({"error": str(e)[:300]}), 500


@app.route("/api/music", methods=["GET", "POST"])
def music_library():
    """GET: kütüphanedeki parçalar. POST: 6 yeni ElevenLabs parçası üretir
    (arka planda)."""
    from services import music_lib
    if request.method == "POST":
        threading.Thread(target=music_lib.generate_batch,
                         daemon=True).start()
        return jsonify({"status": "running"})
    return jsonify({"tracks": [f.name for f in music_lib.tracks()]})


@app.route("/api/music/replace/<name>", methods=["POST"])
def music_replace(name):
    """Bir parçayı çıkarıp yerine yenisini üretir (arka planda)."""
    from services import music_lib
    if "/" in name or not name.endswith(".mp3"):
        abort(400)
    save_as = request.args.get("as", "")
    if save_as and ("/" in save_as or not save_as.endswith(".mp3")):
        abort(400)
    threading.Thread(target=music_lib.replace, args=(name, save_as),
                     daemon=True).start()
    return jsonify({"status": "running"})


@app.route("/api/music/starts")
def music_starts():
    """Her parçanın videoda başlatılacağı saniye (giriş atlanır)."""
    from services import music_lib
    return jsonify({f.name: music_lib.best_start(str(f))
                    for f in music_lib.tracks()})


@app.route("/api/music/telegram", methods=["POST"])
def music_to_telegram():
    """Kütüphanedeki parçaları Telegram'a gönderir."""
    from services import music_lib
    return jsonify({"sent": music_lib.send_to_telegram(
        request.args.get("name", ""))})


@app.route("/api/music/<name>")
def music_file(name):
    """Kütüphanedeki bir parçayı indirir (dinleyip kontrol için)."""
    from services import music_lib
    if "/" in name or not name.endswith(".mp3"):
        abort(400)
    return send_from_directory(music_lib.music_dir(), name)


_list_preview = {}


@app.route("/api/weekend-list/slot", methods=["POST"])
def weekend_list_slot():
    """POST {slot}: son önizlemeyi adlandırılmış yuvaya kaydeder."""
    from services import weekend_list
    b = request.get_json(silent=True) or {}
    try:
        return jsonify({"slot": weekend_list.save_slot(b.get("slot", ""))})
    except Exception as e:
        return jsonify({"error": str(e)[:300]}), 400


@app.route("/api/weekend-list/fix-cover", methods=["POST"])
def weekend_list_fix_cover():
    """multipart: file (kapak jpg), slot, youtube_id, repost_ig (1/0)."""
    from services import weekend_list
    f = request.files.get("file")
    if not f:
        return jsonify({"error": "Kapak dosyası yok"}), 400
    path = str(weekend_list.OUTPUT_DIR / "fix_cover.jpg")
    weekend_list.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    f.save(path)
    try:
        return jsonify(weekend_list.fix_cover(
            request.form.get("slot", ""), path,
            request.form.get("youtube_id", ""),
            request.form.get("repost_ig", "1") == "1"))
    except Exception as e:
        log.exception("Kapak düzeltme")
        return jsonify({"error": str(e)[:400]}), 400


_yearly_jobs = {}


@app.route("/api/yearly/status")
def yearly_status():
    from services import yearly
    st = yearly.status()
    st["jobs"] = _yearly_jobs
    return jsonify(st)


@app.route("/api/yearly/preview", methods=["POST"])
def yearly_preview():
    """POST {sign}: 2027 videosunu üretir (yayınlamaz), Telegram'a gönderir.
    sign='tanitim' tanıtım videosu."""
    from services import yearly
    sign = (request.get_json(silent=True) or {}).get("sign", "")
    if sign not in yearly.ORDER + [yearly.TEASER, yearly.GENERAL]:
        return jsonify({"error": "Geçersiz burç"}), 400

    def run():
        _yearly_jobs[sign] = {"status": "running"}
        try:
            _yearly_jobs[sign] = dict(yearly.produce(sign), status="done")
        except Exception as e:
            log.exception("2027 önizleme hatası")
            _yearly_jobs[sign] = {"status": "error", "error": str(e)[:300]}
    threading.Thread(target=run, daemon=True).start()
    return jsonify({"status": "running"})


@app.route("/api/yearly/publish", methods=["POST"])
def yearly_publish():
    from services import yearly
    sign = (request.get_json(silent=True) or {}).get("sign", "")
    try:
        return jsonify(yearly.publish(sign))
    except Exception as e:
        return jsonify({"error": str(e)[:300]}), 400


@app.route("/api/yearly/approve", methods=["POST"])
def yearly_approve():
    """POST {approved: true}: seri her akşam otomatik yayınlansın."""
    from services import yearly
    st = yearly._state()
    st["approved"] = bool((request.get_json(silent=True) or {}).get("approved"))
    yearly._save_state(st)
    return jsonify({"approved": st["approved"]})


@app.route("/api/yearly/file/<sign>/<name>")
def yearly_file(sign, name):
    from services import yearly
    from flask import send_file
    p = yearly._data_dir() / os.path.basename(sign) / os.path.basename(name)
    if not p.exists():
        return jsonify({"error": "Bulunamadı"}), 404
    return send_file(str(p))


@app.route("/api/weekend-list/publish", methods=["POST"])
def weekend_list_publish():
    """Hafta sonu liste videosunu yayınlar (YouTube + Instagram).
    {"preview": true}: son önizlemeyi aynen yayınlar; yoksa {"topic": ..}
    ile yeni üretip yayınlar. Arka planda çalışır."""
    from services import weekend_list
    body = request.get_json(silent=True) or {}

    def run():
        _list_preview.clear()
        _list_preview["status"] = "publishing"
        try:
            res = (weekend_list.publish_preview(body.get("slot", ""))
                   if body.get("preview")
                   else weekend_list.produce(topic=body.get("topic") or None))
            _list_preview.update(res, status="published")
        except Exception as e:
            log.exception("Liste yayınlama hatası")
            _list_preview.update(status="error", error=str(e)[:300])

    threading.Thread(target=run, daemon=True).start()
    return jsonify({"status": "publishing"})


@app.route("/api/sign-art", methods=["GET"])
def sign_art_list():
    from services import sign_art
    return jsonify({k: [os.path.basename(p) for p in sign_art.list_art(k)]
                    for k in sign_art.SUBJECTS})


@app.route("/api/sign-art/<sign>/<name>")
def sign_art_file(sign, name):
    from services import sign_art
    if sign not in sign_art.SUBJECTS:
        return jsonify({"error": "Geçersiz burç"}), 404
    p = sign_art.art_dir(sign) / os.path.basename(name)
    if not p.exists():
        return jsonify({"error": "Bulunamadı"}), 404
    from flask import send_file
    return send_file(str(p), mimetype="image/png")


@app.route("/api/sign-art/import", methods=["POST"])
def sign_art_import():
    """POST {sign, url, name?}: dışarıda üretilmiş görseli ekler."""
    from services import sign_art
    b = request.get_json(silent=True) or {}
    if b.get("sign") not in sign_art.SUBJECTS:
        return jsonify({"error": "Geçersiz burç"}), 400
    try:
        p = sign_art.import_url(b["sign"], b.get("url", ""), b.get("name", ""))
        return jsonify({"saved": os.path.basename(p)})
    except Exception as e:
        return jsonify({"error": str(e)[:300]}), 400


@app.route("/api/sign-art/<sign>/<name>", methods=["DELETE"])
def sign_art_delete(sign, name):
    from services import sign_art
    return jsonify({"deleted": sign_art.remove(sign, name)})


@app.route("/api/sign-art/generate", methods=["POST"])
def sign_art_generate():
    """POST {sign, indexes?}: burç görsellerini üretir (Telegram'a gelir).
    sign='all' ise 12 burcun tamamı arka planda üretilir."""
    from services import sign_art
    b = request.get_json(silent=True) or {}
    sign = b.get("sign", "")
    if sign == "all":
        def run():
            for k in sign_art.SUBJECTS:
                try:
                    sign_art.generate(k)
                except Exception:
                    log.exception(f"Burç görseli üretilemedi: {k}")
        threading.Thread(target=run, daemon=True).start()
        return jsonify({"status": "running"})
    if sign not in sign_art.SUBJECTS:
        return jsonify({"error": "Geçersiz burç"}), 400
    try:
        files = sign_art.generate(sign, b.get("indexes"))
        return jsonify({"files": [os.path.basename(f) for f in files]})
    except Exception as e:
        return jsonify({"error": str(e)[:500]}), 400


@app.route("/presenter-klipler")
def presenter_klipler_page():
    """HeyGen web uygulamasında üretilen astrolog kliplerini yükleme sayfası."""
    return render_template("presenter_klipler.html")


@app.route("/api/presenter/library")
def presenter_library_list():
    from services import presenter
    if not presenter.library_list("outro"):
        presenter.library_clip("outro")  # eski kapanışları kopyalar
    return jsonify({k: [p.name for p in presenter.library_list(k)]
                    for k in presenter.LIBRARY_KINDS})


@app.route("/api/presenter/library/<kind>", methods=["POST"])
def presenter_library_upload(kind):
    """Klip yükler (multipart 'file'); 9:16'ya uymasa da sistem kırpar."""
    import re as _re
    import time as _time
    from services import presenter
    if kind not in presenter.LIBRARY_KINDS:
        return jsonify({"error": "Geçersiz tür"}), 400
    f = request.files.get("file")
    if not f:
        return jsonify({"error": "Dosya yok"}), 400
    base = _re.sub(r"[^A-Za-z0-9_-]", "_", os.path.splitext(f.filename or "klip")[0])[:40]
    d = presenter.library_dir(kind)
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / f".{base}.upload"
    f.save(str(tmp))
    dst = d / f"{int(_time.time())}_{base}.mp4"
    # Her biçimi (mov vb.) mp4'e çevir; ses korunur
    import subprocess
    r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(tmp),
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
                        "-c:a", "aac", "-movflags", "+faststart", str(dst)],
                       capture_output=True, timeout=600)
    tmp.unlink(missing_ok=True)
    if r.returncode != 0 or not dst.exists():
        return jsonify({"error": "Video okunamadı: "
                        + r.stderr.decode(errors="ignore")[:200]}), 400
    return jsonify({"saved": dst.name})


@app.route("/api/presenter/library/<kind>/<name>", methods=["DELETE"])
def presenter_library_delete(kind, name):
    from services import presenter
    p = presenter.library_dir(kind) / os.path.basename(name)
    if kind in presenter.LIBRARY_KINDS and p.exists():
        p.unlink()
        return jsonify({"deleted": name})
    return jsonify({"error": "Bulunamadı"}), 404


@app.route("/api/presenter/looks", methods=["GET", "POST"])
def presenter_looks():
    """GET: kayıtlı ortamlar. POST {url, name, caption}: adayı kaydedip
    Telegram'a gönderir."""
    from services import presenter_looks as pl
    if request.method == "GET":
        return jsonify(pl.status())
    body = request.get_json(silent=True) or {}
    try:
        return jsonify(pl.add_candidate(body.get("url", ""), body.get("name", ""),
                                        body.get("caption", "")))
    except Exception as e:
        return jsonify({"error": str(e)[:300]}), 400


@app.route("/api/presenter/looks/train", methods=["GET", "POST"])
def presenter_looks_train():
    """POST: Astrolog grubunu eğit. GET: eğitim durumu."""
    from services import presenter_looks as pl
    try:
        return jsonify(pl.train_group() if request.method == "POST"
                       else pl.train_status())
    except Exception as e:
        return jsonify({"error": str(e)[:400]}), 400


@app.route("/api/presenter/looks/generate/<name>", methods=["GET", "POST"])
def presenter_look_generate(name):
    """POST {prompt, pose}: HeyGen görünüm üreticisiyle aday üretir
    (Telegram'a gelir). GET: üretim durumu."""
    from services import presenter_looks as pl
    try:
        if request.method == "GET":
            return jsonify(pl.generation_status(name))
        b = request.get_json(silent=True) or {}
        return jsonify(pl.generate_with_heygen(name, b.get("prompt", ""),
                                               b.get("pose", "half_body")))
    except Exception as e:
        return jsonify({"error": str(e)[:400]}), 400


@app.route("/api/presenter/looks/remix/<name>", methods=["GET", "POST"])
def presenter_look_remix(name):
    """POST {prompt, identity_urls, num, reference_url}: HeyGen v3 ile aynı
    kişiden yeni görünüm adayları. GET: durum."""
    from services import presenter_looks as pl
    try:
        if request.method == "GET":
            gid = request.args.get("gid")
            if gid:
                return jsonify(pl.fetch_v3_generation(name, gid))
            return jsonify(pl.generation_status(name))
        b = request.get_json(silent=True) or {}
        return jsonify(pl.remix_v3(name, b.get("prompt", ""),
                                   b.get("identity_urls") or [],
                                   int(b.get("num", 3)),
                                   b.get("reference_url", "")))
    except Exception as e:
        return jsonify({"error": str(e)[:400]}), 400


@app.route("/api/presenter/looks/gemini/<name>", methods=["GET", "POST"])
def presenter_look_gemini(name):
    """POST {prompt, sources:[dosya], num}: Gemini ile görünüm adayları.
    GET: durum."""
    from services import presenter_looks as pl
    try:
        if request.method == "GET":
            return jsonify(pl.gemini_status(name))
        b = request.get_json(silent=True) or {}
        return jsonify(pl.gemini_edit(name, b.get("prompt", ""),
                                      b.get("sources") or [],
                                      int(b.get("num", 3))))
    except Exception as e:
        return jsonify({"error": str(e)[:400]}), 400


@app.route("/api/admin/disk")
def admin_disk():
    """Kalıcı diskin doluluğu: klasör boyutları ve en büyük dosyalar."""
    import shutil
    root = Path(os.environ.get("DATA_DIR", "data"))
    dirs, files = {}, []
    for p in root.rglob("*"):
        try:
            if p.is_file():
                sz = p.stat().st_size
                top = p.relative_to(root).parts[0]
                dirs[top] = dirs.get(top, 0) + sz
                files.append((sz, str(p.relative_to(root))))
        except OSError:
            pass
    files.sort(reverse=True)
    u = shutil.disk_usage(root)
    return jsonify({"total_gb": round(u.total / 1e9, 2),
                    "used_gb": round(u.used / 1e9, 2),
                    "free_gb": round(u.free / 1e9, 2),
                    "dirs_mb": {k: round(v / 1e6, 1) for k, v in
                                sorted(dirs.items(), key=lambda x: -x[1])},
                    "largest": [{"mb": round(a / 1e6, 1), "path": b}
                                for a, b in files[:40]]})


@app.route("/api/presenter/cache/compress", methods=["POST"])
def presenter_cache_compress():
    from services import presenter
    return jsonify(presenter.compress_cache())


@app.route("/api/presenter/looks/cleanup", methods=["POST"])
def presenter_looks_cleanup():
    """POST {keep:[dosya]}: görünüm adayı görsellerini siler (keep hariç)."""
    from services import presenter_looks as pl
    keep = set((request.get_json(silent=True) or {}).get("keep") or [])
    freed, removed = 0, []
    for p in pl._dir().glob("*"):
        if p.is_file() and p.suffix.lower() in (".png", ".jpg", ".jpeg",
                                                 ".webp") and p.name not in keep:
            freed += p.stat().st_size
            p.unlink(missing_ok=True)
            removed.append(p.name)
    return jsonify({"removed": len(removed), "freed_mb": round(freed / 1e6, 1),
                    "kept": sorted(keep)})


@app.route("/api/presenter/looks/file/<name>")
def presenter_look_file(name):
    from services import presenter_looks as pl
    from flask import send_file
    p = pl._dir() / os.path.basename(name)
    if not p.exists():
        return jsonify({"error": "Bulunamadı"}), 404
    return send_file(str(p), mimetype="image/png")


@app.route("/api/presenter/looks/<name>", methods=["POST", "DELETE"])
def presenter_look(name):
    """POST: adayı HeyGen'e yükler. DELETE: ortamı listeden çıkarır."""
    from services import presenter_looks as pl
    try:
        if request.method == "DELETE":
            pl.remove(name)
            return jsonify({"removed": name})
        return jsonify(pl.upload_to_heygen(name))
    except Exception as e:
        return jsonify({"error": str(e)[:300]}), 400


@app.route("/api/weekend-list/scenes")
def weekend_list_scenes():
    """Astrolog arka planı adayları (kontrol için): sahne → görsel URL'leri."""
    from services import weekend_list
    return jsonify({q: weekend_list._clean_scenes(q)[:3]
                    for q in weekend_list.SCENES})


@app.route("/api/weekend-list/preview", methods=["GET", "POST"])
def weekend_list_preview():
    """POST: hafta sonu liste videosunun önizlemesini arka planda üretir
    (yayınlamaz, Telegram'a gönderir). GET: son önizlemenin durumu."""
    if request.method == "GET":
        return jsonify(_list_preview)

    def run():
        from services import weekend_list
        _list_preview.clear()
        _list_preview["status"] = "running"
        try:
            res = weekend_list.produce(
                topic=(request_topic or None), publish=False,
                pool=request_pool, context=request_context,
                options=request_options)
            _list_preview.update(res, status="done",
                                 video_name=os.path.basename(res["video"]),
                                 cover_name=os.path.basename(res["cover"]))
        except Exception as e:
            log.exception("Liste önizleme hatası")
            _list_preview.update(status="error", error=str(e)[:300])

    request_topic = (request.get_json(silent=True) or {}).get("topic")
    request_pool = (request.get_json(silent=True) or {}).get("pool", "")
    request_context = (request.get_json(silent=True) or {}).get("context", "")
    request_options = (request.get_json(silent=True) or {}).get("options") or {}
    threading.Thread(target=run, daemon=True).start()
    return jsonify({"status": "running"})


@app.route("/api/instagram/comments/audit", methods=["POST"])
def instagram_comments_audit():
    """Gece yorum denetimini hemen arka planda çalıştırır (Telegram'a rapor)."""
    import threading
    from services import ig_comments
    threading.Thread(target=ig_comments.nightly_audit, daemon=True).start()
    return jsonify({"status": "running"})


@app.route("/api/instagram/comments")
def instagram_comments_overview():
    """Son günlerin yorumları ve otomatik cevap durumu."""
    from services import ig_comments
    try:
        return jsonify(ig_comments.overview(int(request.args.get("days", 3))))
    except Exception as e:
        return jsonify({"error": str(e)[:300]}), 500


@app.route("/api/instagram/object/<obj_id>", methods=["DELETE"])
def instagram_delete_object(obj_id):
    """Instagram gönderisini ya da yorumu siler (geri alınamaz)."""
    from services import instagram
    try:
        return jsonify(instagram._api("DELETE", obj_id))
    except Exception as e:
        return jsonify({"error": str(e)[:400]}), 400


@app.route("/api/instagram/comments/forget/<comment_id>", methods=["POST"])
def instagram_comment_forget(comment_id):
    """Yorumu yeniden cevaplanmak üzere işlenmemiş say."""
    from services import ig_comments
    return jsonify({"forgotten": ig_comments.forget(comment_id)})


@app.route("/api/instagram/comments/fix-signs", methods=["GET", "POST"])
def instagram_comments_fix_signs():
    """GET: isim sanılan burç yorumlarını listeler; POST: özür + doğru
    burç mesajıyla cevaplar."""
    from services import ig_comments
    try:
        return jsonify(ig_comments.fix_misread_signs(
            dry_run=request.method == "GET"))
    except Exception as e:
        return jsonify({"error": str(e)[:400]}), 500


@app.route("/api/instagram/dms")
def instagram_dms():
    """Son DM konuşmaları (kontrol için)."""
    from services import instagram
    try:
        return jsonify(instagram.list_dms(int(request.args.get("limit", 50))))
    except Exception as e:
        return jsonify({"error": str(e)[:400]}), 500


@app.route("/api/instagram/dm", methods=["POST"])
def instagram_dm_send():
    """POST {recipient_id, text}: konuşmadaki kişiye DM (24 saat kuralı)."""
    from services import instagram
    b = request.get_json(silent=True) or {}
    try:
        return jsonify(instagram.send_dm(b.get("recipient_id", ""),
                                         b.get("text", "")))
    except Exception as e:
        return jsonify({"error": str(e)[:400]}), 400


@app.route("/api/instagram/comments/resend-dms", methods=["POST"])
def ig_comments_resend_dms():
    """POST {dry_run?, days?}: burç yazıp DM almamış yorumlara DM gönderir."""
    from services import ig_comments
    b = request.get_json(silent=True) or {}
    try:
        return jsonify(ig_comments.resend_missed_dms(
            int(b.get("days", 7)), bool(b.get("dry_run", False))))
    except Exception as e:
        return jsonify({"error": str(e)[:400]}), 400


@app.route("/api/instagram/comments/repair", methods=["GET", "POST"])
def instagram_comments_repair():
    """GET: JSON olarak bozuk giden cevapları listeler; POST: düzeltir."""
    from services import ig_comments
    try:
        return jsonify(ig_comments.repair_replies(
            dry_run=request.method == "GET"))
    except Exception as e:
        return jsonify({"error": str(e)[:400]}), 500


@app.route("/api/health/report", methods=["GET", "POST"])
def health_report():
    """GET: sağlık kontrolünü çalıştırıp sonucu döner; POST: Telegram'a da
    gönderir."""
    from services import health
    res = health.run()
    if request.method == "POST":
        from telegram_bot import send as tg_send
        tg_send(res["text"])
    return jsonify(res)


@app.route("/api/instagram/comments/run", methods=["POST"])
def instagram_comments_run():
    """Yorum cevaplamayı hemen bir kez çalıştırır (test için)."""
    from services import ig_comments
    return jsonify(ig_comments.process_comments())


def _legal(page: str):
    email = os.environ.get("CONTACT_EMAIL", "").strip()
    return render_template(
        "legal.html", page=page,
        title="Gizlilik Politikası" if page == "privacy" else "Veri Silme",
        brand=os.environ.get("BRAND_NAME", "Günlük Burç Yorumu"),
        handle=os.environ.get("IG_HANDLE", "gunlukburc.yorum"),
        updated="20 Ekim 2026",
        contact=f"E-posta: {email}" if email else "")


@app.route("/burclar")
def burclar_page():
    """Instagram profilindeki bağlantı: her burcun en son (yayında olan)
    YouTube videosu. Açıklamadaki linkler tıklanmadığı için buradan."""
    from datetime import timezone
    from services.tr_locale import now_local, tr_date
    from services.instagram import youtube_channel_url
    now = now_local()
    h, m = map(int, os.environ.get("BURC_PUBLISH_TIME", "10:00").split(":"))
    published_until = now.replace(hour=h, minute=m, second=0, microsecond=0)
    hist = Path(os.environ.get("DATA_DIR", "data")) / "burc" / "history.json"
    try:
        data = json.loads(hist.read_text(encoding="utf-8"))
    except Exception:
        data = []
    latest = {}
    for e in sorted(data, key=lambda e: e.get("generated_at", "")):
        key, url = e.get("topic_key"), e.get("youtube_url")
        if not (key and url) or key not in ZODIAC_SIGNS:
            continue
        try:
            made = datetime.fromisoformat(e["generated_at"]).replace(
                tzinfo=timezone.utc).astimezone(now.tzinfo)
        except Exception:
            continue
        # Planlı (henüz gizli) videoları gösterme
        if made.date() == now.date() and now < published_until:
            continue
        latest[key] = (made.date(), e)
    newest = max((d for d, _ in latest.values()), default=None)
    groups = {"today": [], "other": []}
    for key in all_sign_keys():
        if key not in latest:
            continue
        day, e = latest[key]
        sign = get_sign(key)
        # "Koç ♈ Bugün ... ✨ | 24 Ekim" → "Bugün ... ✨"
        title = e.get("title", "").split("|")[0].strip()
        for prefix in (sign["name"], sign.get("symbol", "")):
            if prefix and title.startswith(prefix):
                title = title[len(prefix):].strip()
        groups["today" if day == newest else "other"].append({
            "url": e["youtube_url"], "name": sign["name"],
            "symbol": sign.get("symbol", ""), "title": title,
            "color": e.get("accent_color") or "#d4af37"})
    sections = [s for s in (
        {"label": "Bugünün burçları", "items": groups["today"]},
        {"label": "Diğer burçlar", "items": groups["other"]}) if s["items"]]
    return render_template("burclar.html", sections=sections,
                           today=tr_date(now),
                           channel_url=youtube_channel_url())


@app.route("/gizlilik")
def privacy_policy():
    """Meta uygulama incelemesi için herkese açık gizlilik politikası."""
    return _legal("privacy")


@app.route("/veri-silme")
def data_deletion():
    """Meta uygulama incelemesi için veri silme talimatları."""
    return _legal("deletion")


@app.route("/api/astro/events")
def astro_events_list():
    """Önümüzdeki gök olayları (Instagram içerik takvimi)."""
    from services import astro_events
    from services.tr_locale import now_local
    tz = now_local().tzinfo
    days = min(int(request.args.get("days", 60)), 365)
    return jsonify([{**{k: v for k, v in e.items() if k != "when"},
                     "when": e["when"].astimezone(tz).strftime(
                         "%Y-%m-%d %H:%M")}
                    for e in astro_events.upcoming(days=days)])


@app.route("/api/manychat/isim", methods=["POST"])
def manychat_name_analysis():
    """ManyChat External Request: yorumdan isim analizi DM metni döner.
    Başlık: X-Api-Key: <MANYCHAT_SECRET>. Gövde: {"comment": "..."}
    (ManyChat'te Last Text Input / yorum metni). Cevap ManyChat
    Dynamic Block v2 biçiminde."""
    secret = os.environ.get("MANYCHAT_SECRET", "")
    given = request.headers.get("X-Api-Key", "")
    if not secret or not hmac.compare_digest(given, secret):
        return jsonify({"error": "unauthorized"}), 401
    body = request.get_json(silent=True) or {}
    comment = (body.get("comment") or body.get("text")
               or body.get("name") or "")
    from services.name_analysis import analyze
    text = analyze(str(comment)[:200])
    return jsonify({"version": "v2", "content": {
        "type": "instagram",
        "messages": [{"type": "text", "text": text[:1000]}],
    }})


@app.route("/output/<path:filename>")
def serve_output(filename):
    """Video dosyasını Range header destekli olarak servis eder.
    HTML5 <video> elementi seek/oynatma için Range request gönderir."""
    output_dir = Path(os.environ.get("OUTPUT_DIR", "output")).resolve()
    file_path = (output_dir / filename).resolve()
    if not str(file_path).startswith(str(output_dir)):
        abort(403)
    if not file_path.exists():
        abort(404)

    file_size = file_path.stat().st_size
    range_header = request.headers.get("Range", None)

    # MIME type
    if filename.endswith(".mp4"):
        mime = "video/mp4"
    elif filename.endswith(".mp3"):
        mime = "audio/mpeg"
    elif filename.endswith(".webm"):
        mime = "video/webm"
    else:
        mime = "application/octet-stream"

    # Range yoksa tüm dosyayı dön
    if not range_header:
        from flask import Response
        with open(file_path, "rb") as f:
            data = f.read()
        resp = Response(data, mimetype=mime)
        resp.headers["Accept-Ranges"] = "bytes"
        resp.headers["Content-Length"] = str(file_size)
        return resp

    # Range parse et: "bytes=START-END"
    import re as _re
    m = _re.match(r"bytes=(\d+)-(\d*)", range_header)
    if not m:
        abort(416)
    start = int(m.group(1))
    end = int(m.group(2)) if m.group(2) else file_size - 1
    end = min(end, file_size - 1)
    if start > end:
        abort(416)

    chunk_size = end - start + 1

    def generate():
        with open(file_path, "rb") as f:
            f.seek(start)
            remaining = chunk_size
            while remaining > 0:
                read_size = min(8192, remaining)
                chunk = f.read(read_size)
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk

    from flask import Response
    resp = Response(generate(), status=206, mimetype=mime,
                    direct_passthrough=True)
    resp.headers["Content-Range"] = f"bytes {start}-{end}/{file_size}"
    resp.headers["Accept-Ranges"] = "bytes"
    resp.headers["Content-Length"] = str(chunk_size)
    return resp


# ── Arka plan servisleri ──────────────────────────────────────────

_bg_started = False
_bg_lock = threading.Lock()


def _start_background_services():
    global _bg_started
    with _bg_lock:
        if _bg_started:
            return
        _bg_started = True

    if os.environ.get("START_TELEGRAM", "1") == "1":
        try:
            start_telegram_bg()
            log.info("Telegram bot thread başlatıldı")
        except Exception as e:
            log.warning(f"Telegram başlatılamadı: {e}")

    if os.environ.get("START_SCHEDULER", "1") == "1":
        try:
            global _scheduler_instance
            _scheduler_instance = start_scheduler()
            log.info("Scheduler başlatıldı")
        except Exception as e:
            log.warning(f"Scheduler başlatılamadı: {e}")


@app.before_request
def ensure_bg_started():
    _start_background_services()

@app.route("/yardim/token")
def token_help():
    return render_template("token_kilavuz.html")

# ──────────────────────────────────────────────────────────────────
# SÖZ KANALI TEST ENDPOINTS (geçici — pipeline entegrasyonu öncesi)
# ──────────────────────────────────────────────────────────────────
# Bu blok app.py'ye eklendiğinde, HeyGen entegrasyonu test edilebilir.
# Pipeline entegrasyonu tamamlanınca bu endpoint'ler kaldırılır.


@app.route("/api/admin/soz/test-start")
def soz_test_start():
    """HeyGen video üretimini başlatır, video_id döner.

    Parametreler:
      key       — admin secret
      text      — söz metni (boşsa varsayılan kullanılır)
      theme     — tema ID'si (boşsa 'sonbahar_gol')
      style     — 'stable' (varsayılan) veya 'expressive'
    """
    if not _admin_key_ok():
        return jsonify({"error": "unauthorized"}), 401

    try:
        from services import heygen
        from channel_modules.soz.config import HEYGEN_CONFIG, THEMES
        from channel_modules.soz.content import pick_look_id

        text = (request.args.get("text", "").strip()
                or "Mutluluk, sahip olduklarımızla yetinmektir. "
                   "Gerçek huzur, içinde sakladığın küçük şükürlerde gizlidir.")

        theme_id = request.args.get("theme", "sonbahar_gol")
        if theme_id not in THEMES:
            return jsonify({
                "error": f"Bilinmeyen tema: {theme_id}",
                "available": list(THEMES.keys()),
            }), 400

        look_id = pick_look_id(theme_id)
        voice_id = HEYGEN_CONFIG["voice_id"]
        style = request.args.get("style", "stable")

        log.info(f"📹 Söz test video başlatılıyor: tema={theme_id}, "
                 f"look={look_id[:8]}..., text_len={len(text)}")

        video_id = heygen.generate_video(
            avatar_id=look_id,
            voice_id=voice_id,
            text=text,
            title=f"söz test — {theme_id}",
            talking_photo_style=style,
            width=HEYGEN_CONFIG["width"],
            height=HEYGEN_CONFIG["height"],
        )

        return jsonify({
            "ok": True,
            "video_id": video_id,
            "theme": theme_id,
            "theme_name": THEMES[theme_id]["name"],
            "look_id": look_id,
            "voice_id": voice_id,
            "text_preview": text[:120],
            "next": (
                f"/api/admin/soz/test-status?id={video_id}"
                f"&key={quote(request.args.get('key', ''))}"
            ),
        })

    except Exception as e:
        log.exception("Söz test start hatası")
        return jsonify({"error": str(e), "type": type(e).__name__}), 500


@app.route("/api/admin/soz/test-status")
def soz_test_status():
    """Bir HeyGen video'sunun durumunu döner.

    Parametreler:
      key — admin secret
      id  — video_id (test-start'tan dönen)
    """
    if not _admin_key_ok():
        return jsonify({"error": "unauthorized"}), 401

    video_id = request.args.get("id", "").strip()
    if not video_id:
        return jsonify({"error": "id parametresi gerekli"}), 400

    try:
        from services import heygen
        info = heygen.get_video_status(video_id)
        return jsonify({
            "ok": True,
            "video_id": video_id,
            "status": info.get("status"),
            "video_url": info.get("video_url"),
            "thumbnail_url": info.get("thumbnail_url"),
            "duration": info.get("duration"),
            "error": info.get("error"),
            "raw": info,
        })
    except Exception as e:
        log.exception("Söz test status hatası")
        return jsonify({"error": str(e)}), 500


@app.route("/api/admin/soz/test-llm")
def soz_test_llm():
    """LLM ile söz üretimini test eder (HeyGen çağırmadan).

    Parametreler:
      key — admin secret
    """
    if not _admin_key_ok():
        return jsonify({"error": "unauthorized"}), 401

    try:
        from services.content import call_llm_with_fallback, parse_llm_json
        from channel_modules.soz.content import (
            build_prompt, match_theme, pick_look_id, get_theme_info,
        )

        prompt = build_prompt(topic_key="auto", used_themes=[])
        raw, provider = call_llm_with_fallback(prompt)
        content = parse_llm_json(raw)

        # Tema eşle
        moods = content.get("moods", [])
        theme_id, score = match_theme(moods)
        theme_info = get_theme_info(theme_id) if theme_id else None
        look_id = pick_look_id(theme_id) if theme_id else None

        return jsonify({
            "ok": True,
            "provider": provider,
            "content": content,
            "matched_theme": {
                "id": theme_id,
                "name": theme_info["name"] if theme_info else None,
                "icon": theme_info["icon"] if theme_info else None,
                "score": score,
                "look_id": look_id,
            },
        })
    except Exception as e:
        log.exception("Söz LLM test hatası")
        return jsonify({"error": str(e), "type": type(e).__name__}), 500


@app.route("/api/admin/soz/watch")
def soz_watch():
    """HeyGen video'sunu güzel bir HTML player ile gösterir.

    Parametreler:
      key — admin secret
      id  — video_id (test-start'tan dönen)
    """
    if not _admin_key_ok():
        return "unauthorized", 401

    video_id = request.args.get("id", "").strip()
    if not video_id:
        return "id parametresi gerekli", 400

    try:
        from services import heygen
        info = heygen.get_video_status(video_id)
        status = info.get("status")
        url = info.get("video_url")

        if status != "completed" or not url:
            return f"""<!DOCTYPE html>
<html><head><meta charset="UTF-8"><title>Söz Video</title>
<style>body{{font-family:sans-serif;text-align:center;padding:60px;
background:#15081f;color:#c084fc;}}h1{{font-weight:300;}}</style>
</head><body><h1>⏳ Video henüz hazır değil</h1>
<p>Durum: <b>{status}</b></p>
<p>20-30 saniye sonra sayfayı yenile (F5).</p>
<p style="font-size:12px;opacity:0.5">video_id: {video_id}</p>
</body></html>""", 200

        duration = info.get("duration", "?")
        thumb = info.get("thumbnail_url", "")

        return f"""<!DOCTYPE html>
<html lang="tr">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Söz Video Önizleme</title>
<style>
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; padding: 20px;
    background: linear-gradient(135deg, #15081f 0%, #1f0a2b 100%);
    color: #e0d4f0;
    font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
    min-height: 100vh;
    display: flex; flex-direction: column;
    align-items: center; justify-content: center;
  }}
  h1 {{ font-weight: 300; margin: 0 0 8px; color: #c084fc; }}
  .subtitle {{ opacity: 0.6; font-size: 14px; margin-bottom: 30px; }}
  video {{
    max-width: 100%; max-height: 70vh;
    border-radius: 12px;
    box-shadow: 0 20px 60px rgba(192,132,252,0.25);
  }}
  .meta {{
    margin-top: 24px; font-size: 13px; opacity: 0.7;
    text-align: center; line-height: 1.6;
  }}
  .meta code {{
    background: rgba(192,132,252,0.15); padding: 2px 6px;
    border-radius: 4px; font-size: 11px;
  }}
  .links {{ margin-top: 16px; }}
  .links a {{
    color: #c084fc; text-decoration: none;
    margin: 0 8px; padding: 8px 16px;
    border: 1px solid rgba(192,132,252,0.3);
    border-radius: 6px; display: inline-block;
    transition: all 0.2s;
  }}
  .links a:hover {{
    background: rgba(192,132,252,0.1);
    border-color: rgba(192,132,252,0.6);
  }}
</style>
</head>
<body>
  <h1>💭 Söz · Video Önizleme</h1>
  <div class="subtitle">Lina · Charming Ceyda</div>
  <video controls autoplay playsinline>
    <source src="{url}" type="video/mp4">
    Tarayıcınız video oynatmıyı desteklemiyor.
  </video>
  <div class="meta">
    <div>Süre: <b>{duration}sn</b></div>
    <div>video_id: <code>{video_id}</code></div>
  </div>
  <div class="links">
    <a href="{url}" download>İndir</a>
    <a href="/api/admin/soz/test-status?id={video_id}&key={quote(request.args.get('key', ''))}">JSON</a>
  </div>
</body>
</html>"""
    except Exception as e:
        log.exception("Söz watch hatası")
        return f"Hata: {e}", 500


@app.route("/api/admin/migrate/onelineadayy-to-soz")
def migrate_onelineadayy_to_soz():
    """Geçici migration: onelineadayy kanalını motivation -> soz tipine çevirir.

    Bir kez çalıştırılır:
      type "motivation" -> "soz"
      icon "💪" -> "💭"
      schedule_times -> ["10:00", "20:00"]
    Diğer alanlar (voice, name, token_env, vs.) dokunulmaz.

    Bu endpoint kullanıldıktan sonra silinmeli.
    """
    if not _admin_key_ok():
        return jsonify({"error": "unauthorized"}), 401

    try:
        from pathlib import Path
        import json as _json

        data_dir = Path(os.environ.get("DATA_DIR", "data"))
        ch_file = data_dir / "channels.json"

        if not ch_file.exists():
            return jsonify({
                "error": "channels.json yok",
                "data_dir": str(data_dir),
            }), 404

        channels = _json.loads(ch_file.read_text(encoding="utf-8"))

        found = None
        for ch in channels:
            if ch.get("id") == "onelineadayy":
                found = ch
                break

        if not found:
            return jsonify({
                "error": "onelineadayy kanalı bulunamadı",
                "available_channels": [c.get("id") for c in channels],
            }), 404

        old_type = found.get("type")
        old_icon = found.get("icon")
        old_sched = found.get("schedule_times")

        if old_type == "soz":
            return jsonify({
                "ok": True,
                "message": "Zaten soz tipinde, değişiklik yok",
                "channel": found,
            })

        # Migration
        found["type"] = "soz"
        found["icon"] = "💭"
        found["schedule_times"] = ["10:00", "20:00"]

        ch_file.write_text(
            _json.dumps(channels, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        # Modül cache'ini sıfırla ki yeni tip yüklensin
        try:
            import channel_modules
            channel_modules.reset_cache()
        except Exception as e:
            log.warning(f"Module cache reset hata: {e}")

        return jsonify({
            "ok": True,
            "migration": {
                "channel_id": "onelineadayy",
                "old_type": old_type,
                "new_type": "soz",
                "old_icon": old_icon,
                "new_icon": "💭",
                "old_schedule": old_sched,
                "new_schedule": ["10:00", "20:00"],
            },
            "channel": found,
            "warning": "Migration tamam. Bu endpoint'i app.py'den silebilirsin.",
            "next_step": "Railway redeploy gerekebilir (scheduler yeni tipi okusun)",
        })
    except Exception as e:
        log.exception("Söz migration hatası")
        return jsonify({"error": str(e), "type": type(e).__name__}), 500


if __name__ == "__main__":
    _start_background_services()
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)
