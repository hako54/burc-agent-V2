"""
Hafta sonu burç listesi videosu
───────────────────────────────
Cumartesi/pazar günlük burç yerine: "En kıskanç 3 burç" gibi bir liste.
Hafta içi videolarındaki astrolog (HeyGen) açılışta konuyu söyler, her
burç kendi stok videosu (Pexels, hareketli) üzerinde astrologun sesiyle
anlatılır, kapanışta astrolog yorum çağrısı yapar. Video hem YouTube
Shorts'a hem Instagram Reels'e gider.

Bu yol başarısız olursa ig_content'teki yazılı liste Reels'ine düşülür.
"""

import os
import logging
from pathlib import Path

from services.content import call_llm_with_fallback, parse_llm_json
from services.tr_locale import tr_date, tr_upper, now_local

log = logging.getLogger(__name__)

OUTPUT_DIR = Path(os.environ.get("OUTPUT_DIR", "output"))
# Özel videolarda astrolog farklı bir ortamda (aynı kişi, farklı arka
# plan). Her video için bu sahnelerden biri, Pexels'ten dikey görsel.
# Astrolog arka planları: içinde insan, yiyecek-içecek ya da masa olmayan
# sade, mistik sahneler (bulanık/bokeh arka planlar sunucunun arkasında
# doğal derinlik hissi verir)
SCENES = [
    "starry night sky", "full moon night clouds", "milky way mountains",
    "purple nebula space", "aurora borealis night sky",
    "night city lights bokeh", "candle light bokeh dark", "empty library interior",
]
# Pexels açıklamasında bunlardan biri geçen görseller elenir
SCENE_BLOCK = (
    "person", "people", "woman", "man ", "men ", "girl", "boy", "child", "hand",
    "couple", "face", "portrait", "food", "drink", "juice", "coffee", "tea",
    "cup", "glass", "bottle", "wine", "fruit", "orange", "snack", "cookie",
    "plate", "table", "breakfast", "dinner", "meal", "cake", "laptop", "phone",
    "book on", "text", "sign", "logo", "dog", "cat")

# Sabit kapanış: HeyGen klibi bir kez üretilip önbellekten kullanılır
# Her burcun sembolünü gösteren stok video aramaları (İngilizce)
SIGN_VISUALS = {
    "koc": "ram mountain", "boga": "bull field", "ikizler": "twins sisters",
    "yengec": "crab beach", "aslan": "lion", "basak": "wheat field woman",
    "terazi": "balance scales", "akrep": "scorpion", "yay": "archer bow arrow",
    "oglak": "mountain goat", "kova": "water pouring", "balik": "fish underwater",
}
OUTRO_LINE = ("Senin burcun listede mi? Yorumlara yaz, arkadaşını etiketle "
              "ve takipte kal!")


_NUM_RE = None


def _no_numbers(topic: str) -> bool:
    import re as _re
    t = topic.lower()
    return bool(_re.search(r"loto|piyango|şans oyun|sans oyun|iddaa", t)) \
        and not _re.search(r"sayı(?!sal)|sayi(?!sal)|rakam", t)


def _has_number(text: str) -> bool:
    import re as _re
    return bool(_re.search(
        r"\d|\b(iki|dört|beş|altı|yedi|sekiz|dokuz|on|yirmi|otuz|kırk|elli|"
        r"altmış|yetmiş|seksen|doksan|yüz|rakam|numara)\b\w*"
        r"|\bsayı(?!sal)\w*", (text or "").lower()))


def _drop_number_sentences(text: str) -> str:
    import re as _re
    parts = _re.split(r"(?<=[.!?…])\s+", (text or "").strip())
    kept = []
    for p in parts:
        if not _has_number(p):
            kept.append(p)
            continue
        # Cümlenin sayı geçmeyen yan cümlelerini koru
        bits = [b.strip() for b in _re.split(r"[,;]", p)
                if b.strip() and not _has_number(b)]
        if bits:
            t = ", ".join(bits).rstrip(".!") + "!"
            kept.append(t[0].upper() + t[1:])
    return " ".join(kept) if kept else "Bu akşam şans senden yana!"


def _context_block(context: str) -> str:
    if not context:
        return ""
    return ("\n\nEK BİLGİ (gerçek veri; gerekçelerde ve açılışta bu bilgileri "
            "doğru kullan, uydurma):\n" + context.strip())


def _gamble_rule(topic: str) -> str:
    import re as _re
    if not _re.search(r"loto|piyango|şans oyun|sans oyun|iddaa", topic.lower()):
        return ""
    return """
ŞANS OYUNU KURALI: Asla kesin kazanç vaat etme ("ikramiyeyi kazanacaksın",
"köşeyi döneceksin", "zengin olacaksın" YOK). "Şansın açık", "bu sayı sana
iyi gelebilir", "denemek için keyifli bir gün" gibi yumuşak, eğlenceli dil
kullan.""" + ("" if _re.search(r"sayı(?!sal)|sayi(?!sal)|rakam",
                                topic.lower()) else """
SAYI KURALI: Hiçbir sayı ya da rakam verme (şanslı sayı, rakam, numara YOK);
şansı renk, an, his ve davranışla anlat.""")


def _prompt(topic: str, context: str = "") -> str:
    return f"""Hafta sonu için eğlenceli BURÇ LİSTESİ videosu yaz. Konu: "{topic}".
Bir kadın astrolog seslendirecek; "sen" diliyle, sıcak, esprili, kimseyi
kırmayan bir dil. Gerçekten o özelliğiyle bilinen 3 farklı burç seç.
Konu "bu hafta" ya da "bugün" diyorsa o zamana özel, somut ve olumlu yaz.
Konu şanslı sayı ya da renk diyorsa her burcun gerekçesinde bir şanslı
sayı ya da renk söyle.
Bugün: {tr_date()}.{_gamble_rule(topic)}{_context_block(context)}

TÜRKÇE İMLA: "de/da", "ki", "mi" ayrı; yanlış yazım yok. NORMAL yazımla yaz.
Sadece JSON döndür:
{{
  "title": "{topic} (emoji ile, en fazla 6 kelime)",
  "hook": "Astrologun açılış cümlesi, en fazla 18 kelime (ör. 'Bugün sana en kıskanç üç burcu söylüyorum, birincisi seni şaşırtacak!')",
  "items": [
    {{"sign": "Burç adı (ör. Akrep)",
      "reason": "Seslendirilecek 1-2 kısa cümle, en fazla 24 kelime, 'Bir numara: Akrep.' gibi başlamasın",
      "short": "Kapakta burç adının altında yazacak 2-5 kelimelik komik, vurucu özet (ör. 'Gülümser ama içten yanar')",
      "video_query": "Bu burcu ve gerekçeyi anlatan İngilizce stok video arama sorgusu (ör. 'woman mysterious glance night city')"}}
  ],
  "caption": "Instagram/YouTube açıklaması (2-3 cümle; 'Burcunu yorumlara yaz, arkadaşını etiketle' çağrısı)",
  "hashtags": ["#burç", "... toplam 12-18 etiket, listedeki burçların etiketleri dahil"],
  "accent_color": "#hex (konuya uygun parlak renk)"
}}"""


def _scene_url() -> str:
    """Bu videonun astrolog ortamı: sırayla dönen sahnelerden dikey bir
    Pexels görseli; insan, yiyecek-içecek ya da masa içerenler elenir."""
    import random
    n = now_local().toordinal()
    for k in range(len(SCENES)):
        urls = _clean_scenes(SCENES[(n + k) % len(SCENES)])
        if urls:
            return random.choice(urls)
    return ""


def _clean_scenes(query: str) -> list:
    import requests
    key = os.environ.get("PEXELS_API_KEY")
    if not key:
        return []
    try:
        r = requests.get("https://api.pexels.com/v1/search",
                         headers={"Authorization": key},
                         params={"query": query, "per_page": 30,
                                 "orientation": "portrait"}, timeout=15)
        r.raise_for_status()
        photos = r.json().get("photos", [])
    except Exception as e:
        log.warning(f"Sahne araması başarısız ({query}): {e}")
        return []
    ok = []
    for p in photos:
        alt = f" {(p.get('alt') or '').lower()} "
        if not alt.strip() or any(b in alt for b in SCENE_BLOCK):
            continue
        url = (p.get("src") or {}).get("large2x")
        if url:
            ok.append(url)
    return ok[:8]


def _voice_config() -> dict:
    try:
        import channel_registry
        ch = channel_registry.get_channel("burc") or {}
    except Exception:
        ch = {}
    return {"voice_id": ch.get("voice_id"),
            "stability": ch.get("voice_stability", 0.50),
            "style": ch.get("voice_style", 0.35),
            "speed": ch.get("voice_speed", 0.95)}


def build_content(topic: str, label: str = "Hafta Sonu Özel",
                  context: str = "", broll: list = None,
                  no_numbers: bool = False) -> dict:
    from zodiac import normalize_sign, get_sign
    from services.images import fetch_video_file
    no_num = no_numbers or _no_numbers(topic)
    for attempt in range(3):
        raw, provider = call_llm_with_fallback(_prompt(topic, context),
                                               max_tokens=1500)
        data = parse_llm_json(raw)
        items = []
        for it in data.get("items", []):
            key = normalize_sign(it.get("sign", ""))
            if key and it.get("reason") and key not in [k for k, _ in items]:
                items.append((key, it))
        if len(items) < 3:
            continue
        items = items[:3]
        texts = [data.get("hook", "")] + [it.get("reason", "") + " "
                                          + it.get("short", "")
                                          for _, it in items]
        if not no_num or not any(_has_number(t) for t in texts):
            break
        log.info(f"Sayı içeren metin geldi, yeniden yazdırılıyor ({attempt + 1})")
    if len(items) < 3:
        raise RuntimeError("LLM 3 geçerli burç üretmedi")
    if no_num:
        # Son çare: sayı geçen cümleleri çıkar
        data["hook"] = _drop_number_sentences(data.get("hook", ""))
        for _, it in items:
            it["reason"] = _drop_number_sentences(it.get("reason", ""))
            if _has_number(it.get("short", "")):
                it["short"] = ""

    from services.tr_spell import fix_turkish
    fixed = fix_turkish([data.get("title", topic), data.get("hook", "")]
                        + [it["reason"] for _, it in items])
    title, hook, reasons = fixed[0], fixed[1], fixed[2:]
    shorts = []
    for (_, it), reason in zip(items, reasons):
        sh = (it.get("short") or "").strip().strip(".")
        if not sh or len(sh.split()) > 7:
            sh = " ".join(reason.split()[:5]).rstrip(",.;") + "…"
        shorts.append(sh)

    stamp = now_local().strftime("%Y%m%d_%H%M%S")
    used, segments, videos, queries = set(), [], [], []
    for n, ((key, it), reason) in enumerate(zip(items, reasons), 1):
        sign = get_sign(key)
        segments.append({"section": "liste",
                         "text": f"{n}. {sign['name']} {sign['symbol']}",
                         "narration": reason})
        # Önce burcun sembolü (Boğa → boğa), olmazsa LLM'in önerdiği sahne
        dst = str(OUTPUT_DIR / f"liste_{stamp}_b{n}.mp4")
        path = ""
        first = (broll[(n - 1) % len(broll)] if broll
                 else SIGN_VISUALS.get(key))
        for q in (first, it.get("video_query")):
            if q and not path:
                queries.append(q)
                path = fetch_video_file(q, dst, used)
        videos.append(path)

    content = {
        "title": title, "hook_text": title, "intro_text": hook,
        # Liste başlığı her bölümde üstte (Shorts küçük resmi için)
        "segment_header": tr_upper(title),
        # 'Hafta Sonu Özel' yerine listedeki burçlar
        "main_label": " · ".join(get_sign(k)["name"] for k, _ in items),
        "main_icon": "🔮",
        "intro_subtitle": "Burç listesi", "outro_subtitle": "Takipte kal 🔮",
        "accent_color": data.get("accent_color") or "#d4af37",
        "background_color": "#120a1f",
        "segments": segments, "segment_videos": videos,
        "crossfade": 0.5,
        "pexels_queries": queries,
        "caption": data.get("caption", ""),
        "hashtags": data.get("hashtags", []),
        "signs": [get_sign(k) for k, _ in items],
        "list_items": [(get_sign(k)["symbol"], get_sign(k)["name"], sh)
                       for (k, _), sh in zip(items, shorts)],
        "topic": topic, "provider": provider,
    }
    from services import presenter
    if presenter.enabled():
        content["presenter"] = True
        content["presenter_outro_text"] = OUTRO_LINE
        looks = []
        try:
            from services.presenter_looks import active_ids
            looks = active_ids()
        except Exception as e:
            log.warning(f"Ortam listesi okunamadı: {e}")
        if looks:
            # Onaylı ortam fotoğrafları sırayla (her videoda farklı ortam)
            content["presenter_avatar"] = looks[
                now_local().toordinal() % len(looks)]
        elif os.environ.get("PRESENTER_SCENES", "1") not in ("0", "false"):
            content["presenter_background"] = _scene_url()
    return content


def _first_broll_frame(content: dict, dst: str) -> str:
    """İlk stok videodan bir kare (kapak/ilk ekran zemini)."""
    for v in content.get("segment_videos") or []:
        if v and os.path.exists(v):
            try:
                import subprocess
                subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", "1",
                                "-i", v, "-frames:v", "1", dst],
                               check=True, timeout=60)
                return dst
            except Exception as e:
                log.warning(f"Stok video karesi alınamadı: {e}")
    return ""


LABELS = {"": "Hafta Sonu Özel", "pazartesi": "Bu Hafta Özel",
          "carsamba": "Hafta Ortası Özel"}


def produce(topic: str = None, publish: bool = True, pool: str = "",
            context: str = "", options: dict = None) -> dict:
    """options: {"voice": {stability, style, speed}, "broll": [arama...],
    "tone": "ek üslup talimatı"} — tek seferlik özel videolar için."""
    options = options or {}
    if options.get("tone"):
        context = (context + "\n\nÜSLUP: " + options["tone"]).strip()
    """Üret → render → YouTube Shorts + Instagram Reels. publish=False:
    sadece önizleme (Telegram'a gönderilir, hiçbir yerde yayınlanmaz)."""
    from services import instagram
    from services.ig_content import _list_topic, _upload_youtube
    from services.video import render_video
    from services.ig_reels import make_list_cover

    topic = topic or _list_topic(pool)
    label = LABELS.get(pool, LABELS[""])
    content = build_content(topic, label, context,
                            broll=options.get("broll"),
                            no_numbers=bool(options.get("no_numbers")))
    if options.get("broll_dim"):
        content["broll_dim"] = float(options["broll_dim"])
    if options.get("avatar"):
        # Tek seferlik özel görünüm (ör. yılbaşı temalı astrolog)
        content["presenter_avatar"] = options["avatar"]
        content.pop("presenter_background", None)
    stamp = now_local().strftime("%Y%m%d_%H%M%S")
    out = str(OUTPUT_DIR / f"burc_liste_{stamp}.mp4")
    # İlk ekran kartı (astrolog klibi yoksa videonun açılışı): ilk stok
    # videonun karesi üzerinde başlık + 3 burç ve kısa bilgileri
    bg_frame = _first_broll_frame(content, out.replace(".mp4", "_bg.jpg"))
    content["list_cover_image"] = make_list_cover(
        bg_frame, content["title"], content["list_items"],
        content["accent_color"], out.replace(".mp4", "_intro_card.jpg"))
    vc = _voice_config()
    vc.update({k: v for k, v in (options.get("voice") or {}).items()
               if k in ("stability", "style", "speed")})
    render_video(content, out, voice_config=vc)

    cover = make_list_cover(
        content.get("presenter_frame") or bg_frame, content["title"],
        content["list_items"], content["accent_color"],
        out.replace(".mp4", "_cover.jpg"),
        hero=bool(content.get("presenter_frame")))

    data = {"title": content["title"], "caption": content["caption"],
            "hashtags": content["hashtags"], "topic": topic, "pool": pool}
    if not publish:
        # Önizleme volume'e kaydedilir: yeniden başlatmada silinmez ve
        # beğenilirse aynen yayınlanabilir (publish_preview)
        import json
        import shutil
        pdir = _preview_dir()
        pdir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(out, pdir / "preview.mp4")
        shutil.copyfile(cover, pdir / "preview_cover.jpg")
        (pdir / "preview.json").write_text(
            json.dumps(data, ensure_ascii=False), encoding="utf-8")
        try:
            from telegram_bot import send_video
            send_video(out, f"👀 Önizleme (yayınlanmadı): {content['title']}")
        except Exception as e:
            log.warning(f"Önizleme Telegram'a gönderilemedi: {e}")
        log.info(f"👀 Hafta sonu listesi önizleme: {out}")
        return {"video": out, "cover": cover, "topic": topic,
                "title": content["title"]}
    return _publish(out, cover, data)


def _preview_dir() -> Path:
    return Path(os.environ.get("DATA_DIR", "data")) / "weekend_preview"


def save_slot(slot: str) -> str:
    """Son önizlemeyi adlandırılmış bir yuvaya kopyalar (birden fazla
    önizleme onay beklerken karışmasın)."""
    import re as _re
    import shutil
    slot = _re.sub(r"[^a-z0-9_-]", "", slot.lower()) or "slot"
    src = _preview_dir()
    dst = src / "slots" / slot
    dst.mkdir(parents=True, exist_ok=True)
    for n in ("preview.mp4", "preview_cover.jpg", "preview.json"):
        shutil.copyfile(src / n, dst / n)
    return slot


def publish_preview(slot: str = "") -> dict:
    """Kaydedilen önizlemeyi (ya da adlandırılmış yuvayı) aynen YouTube +
    Instagram'da yayınlar."""
    import json
    import shutil
    pdir = _preview_dir() / "slots" / slot if slot else _preview_dir()
    data = json.loads((pdir / "preview.json").read_text(encoding="utf-8"))
    stamp = now_local().strftime("%Y%m%d_%H%M%S")
    out = str(OUTPUT_DIR / f"burc_liste_{stamp}.mp4")
    cover = out.replace(".mp4", "_cover.jpg")
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(pdir / "preview.mp4", out)
    shutil.copyfile(pdir / "preview_cover.jpg", cover)
    res = _publish(out, cover, data)
    (pdir / "preview.json").rename(pdir / f"published_{stamp}.json")
    return res


def _publish(out: str, cover: str, data: dict) -> dict:
    from services import instagram
    from services.ig_content import _upload_youtube, mark_topic_used
    if data.get("topic"):
        # Elle verilen/önizlemeden yayınlanan konu da geçmişe girsin
        mark_topic_used(data["topic"], data.get("pool", ""))
    import re as _re
    if _re.search(r"loto|piyango|şans oyun|sans oyun|iddaa",
                  (data.get("topic") or "").lower()):
        # Şans oyunu içeriği: eğlence notu (platform kuralları)
        data["caption"] = (data.get("caption", "").rstrip() +
                           "\n\n⚠️ Eğlence amaçlıdır. Şans oyunlarını "
                           "sorumlulukla ve 18 yaş üstüysen oyna.")
    yt_url = _upload_youtube(out, data, thumbnail_path=cover)
    caption = instagram.build_caption(
        data["title"], data["caption"], data["hashtags"],
        youtube_url=yt_url or None)
    item = instagram.enqueue("ig", "liste", out, caption, cover_path=cover)
    instagram.process_queue()
    log.info(f"🔮 Hafta sonu listesi yayında: {data.get('topic')} | "
             f"YouTube: {yt_url}")
    return {"video": out, "topic": data.get("topic"), "youtube_url": yt_url,
            "queue_id": item["id"]}


def weekday_job(pool: str) -> None:
    """Pazartesi/Çarşamba ek liste videosu (günlük burçlara ek)."""
    from services import instagram
    if not instagram.enabled() or os.environ.get(
            "WEEKDAY_LIST", "1") in ("0", "false"):
        return
    try:
        produce(pool=pool)
    except Exception as e:
        log.exception(f"Hafta içi liste videosu başarısız ({pool})")
        try:
            from telegram_bot import send as tg_send
            tg_send(f"⚠️ {LABELS.get(pool, pool)} liste videosu "
                    f"üretilemedi: {str(e)[:200]}")
        except Exception:
            pass


def fix_cover(slot: str, cover_path: str, youtube_id: str = "",
              repost_ig: bool = True) -> dict:
    """Yayınlanmış bir liste videosunun kapağını düzeltir: YouTube kapağı
    değiştirilir; Instagram kapağı API ile değişmediği için video yeni
    kapakla yeniden paylaşılır (eskisini elle silmek gerekir)."""
    import json
    import shutil
    from services import instagram
    pdir = _preview_dir() / "slots" / slot
    meta = pdir / "preview.json"
    if not meta.exists():  # yayınlandıysa adı published_<zaman>.json olur
        pub = sorted(pdir.glob("published_*.json"))
        if not pub:
            raise FileNotFoundError(f"Önizleme bilgisi yok: {slot}")
        meta = pub[-1]
    data = json.loads(meta.read_text(encoding="utf-8"))
    shutil.copyfile(cover_path, pdir / "preview_cover.jpg")
    out = {}
    if youtube_id:
        from services.youtube import get_youtube_service
        from googleapiclient.http import MediaFileUpload
        yt = get_youtube_service(channel_id="burc")
        yt.thumbnails().set(videoId=youtube_id, media_body=MediaFileUpload(
            cover_path, mimetype="image/jpeg")).execute()
        out["youtube_thumbnail"] = "ok"
    if repost_ig:
        stamp = now_local().strftime("%Y%m%d_%H%M%S")
        video = str(OUTPUT_DIR / f"burc_liste_{stamp}.mp4")
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(pdir / "preview.mp4", video)
        yt_url = f"https://youtube.com/shorts/{youtube_id}" if youtube_id else None
        caption = instagram.build_caption(
            data["title"], data["caption"], data["hashtags"],
            youtube_url=yt_url)
        item = instagram.enqueue("ig", "liste", video, caption,
                                 cover_path=cover_path)
        instagram.process_queue()
        out["instagram_queue"] = item["id"]
    return out
