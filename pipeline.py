"""
Pipeline Orchestrator (Çoklu Kanal + Çoklu İçerik Tipi)
Kanal bazında, içerik tipi bazında üretim yönetir.

Genel akış:
1. Kanaldan content_type belirle (zodiac, motivation, ...)
2. module.build_prompt() → LLM'e gönder
3. LLM JSON → post-process (imla)
4. render_video (görsel + TTS + montaj)
5. YouTube'a yükle (veya onay kuyruğuna al)
"""

import os
import json
import logging
import re
from pathlib import Path
from datetime import datetime

from services.content import call_llm_with_fallback, parse_llm_json
from services.video import render_video
from services.youtube import upload_video
from services.text_cleaner import clean_content
import job_tracker as jt
import approval
import channel_registry as ch_registry
import channel_modules
import cancel_manager as cancel_mgr

log = logging.getLogger(__name__)


def _tg_notify(text: str):
    try:
        from telegram_bot import send as tg_send
        tg_send(text)
    except Exception as e:
        log.warning(f"Telegram notify hata: {e}")


def _tg_send_video(video_path: str, caption: str = ""):
    """Üretilen videoyu (mp4) doğrudan Telegram'a yükler."""
    try:
        from telegram_bot import send_video as tg_send_video
        tg_send_video(video_path, caption)
    except Exception as e:
        log.warning(f"Telegram video gönderme hata: {e}")


def _public_url(file_path: str) -> str:
    """Output dosyası için Railway public URL'i. Yoksa boş."""
    if not file_path:
        return ""
    domain = os.environ.get("RAILWAY_PUBLIC_DOMAIN", "")
    if not domain:
        return ""
    filename = os.path.basename(file_path)
    return f"https://{domain}/output/{filename}"


def _make_sign_cover(content: dict, video_path: str) -> str:
    """Burca özel dikey kapak (astrolog karesi + burç adı + hook); hem
    Instagram hem YouTube'da kullanılır."""
    from services.ig_reels import make_sign_cover
    from services.tr_locale import tr_date
    return make_sign_cover(
        content.get("presenter_frame") or "",
        content["sign_name"], content.get("sign_symbol", ""),
        content.get("hook_text", ""), tr_date(),
        content.get("accent_color") or "#d4af37",
        str(Path(video_path).with_name(Path(video_path).stem + "_cover.jpg")))


def _queue_instagram(channel_id: str, topic_key: str, video_path: str,
                     content: dict, title: str, publish_after: str = None,
                     youtube_url: str = None):
    """YouTube'dan sonra Reels olarak Instagram kuyruğuna ekler. Hata
    olursa YouTube yayınını etkilemez. Açıklamaya videonun YouTube linki
    (yoksa kanal linki) eklenir."""
    try:
        from services import instagram
        if not instagram.channel_enabled(channel_id):
            return
        # Hafta sonu Instagram'a günlük burç gitmez (yerine burç listesi)
        if content.get("sign_name") and os.environ.get(
                "IG_BURC_WEEKEND", "0") not in ("1", "true"):
            from services.tr_locale import now_local
            when = now_local()
            if publish_after:
                try:
                    when = datetime.fromisoformat(publish_after)
                except Exception:
                    pass
            if when.weekday() >= 5:
                log.info(f"📸 Hafta sonu: {topic_key} Instagram'a gönderilmedi")
                return
        caption = instagram.build_caption(
            title, content.get("description", ""),
            content.get("hashtags", []), youtube_url=youtube_url,
            sign_name=content.get("sign_name", ""))
        caption = caption.replace(
            "▶️ YouTube:",
            "▶️ Tam yorum için profildeki linke dokun 👆\nYouTube:", 1)
        short = os.environ.get("IG_BURC_SHORT", "1") not in ("0", "false")
        cover = content.get("sign_cover")
        if not (cover and os.path.exists(cover)) and content.get("sign_name"):
            cover = _make_sign_cover(content, video_path)
        instagram.enqueue(channel_id, topic_key, video_path, caption,
                          publish_after=publish_after,
                          cut_at=content.get("ig_cut_at") if short else None,
                          cover_path=cover)
    except Exception as e:
        log.warning(f"Instagram kuyruğuna eklenemedi: {e}")
        _tg_notify(f"⚠️ Instagram kuyruğuna eklenemedi ({topic_key}): "
                   f"{str(e)[:200]}")


DATA_DIR = Path(os.environ.get("DATA_DIR", "data"))
OUTPUT_DIR = Path(os.environ.get("OUTPUT_DIR", "output"))


def _channel_dir(channel_id: str) -> Path:
    path = DATA_DIR / channel_id
    path.mkdir(parents=True, exist_ok=True)
    return path


def _history_file(channel_id: str) -> Path:
    return _channel_dir(channel_id) / "history.json"


def _themes_file(channel_id: str) -> Path:
    return _channel_dir(channel_id) / "used_themes.json"


def _load_json(path: Path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _save_json(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                    encoding="utf-8")


def _get_used_themes(topic_key: str, channel_id: str) -> list:
    all_themes = _load_json(_themes_file(channel_id), {})
    return [t["theme"] for t in all_themes.get(topic_key, [])][-20:]


def _save_used_theme(topic_key: str, theme: str, channel_id: str):
    path = _themes_file(channel_id)
    all_themes = _load_json(path, {})
    all_themes.setdefault(topic_key, []).append({
        "theme": theme,
        "date": datetime.now().isoformat(),
    })
    all_themes[topic_key] = all_themes[topic_key][-50:]
    _save_json(path, all_themes)


def _save_to_history(entry: dict, channel_id: str):
    path = _history_file(channel_id)
    history = _load_json(path, [])
    history.append(entry)
    history = history[-500:]
    _save_json(path, history)


def _job_key(channel_id: str, topic_key: str) -> str:
    """Job tracker için kanal bazlı anahtar."""
    return f"{channel_id}:{topic_key}"


# ── Ana Üretim Fonksiyonu ────────────────────────────────────────

def produce_content(
    channel_id: str,
    topic_key: str,
    custom_topic: str = None,
    upload: bool = True,
    source: str = "web",
    scheduled_publish_at: str = None,
    require_approval: bool = False,
    ig_only: bool = False,
) -> dict:
    """Bir kanala bir içerik üretir.

    Args:
        channel_id: Hangi kanala
        topic_key: Hangi konu/kategori (burç adı, motivasyon kategorisi vs.)
        custom_topic: Serbest metin konu (manuel mod)
        upload: YouTube'a yüklensin mi
        source: 'web', 'telegram', 'scheduler'
        scheduled_publish_at: YouTube planlı yayın
        require_approval: Onay kuyruğuna alsın mı
        ig_only: YouTube'a yüklemeden sadece Instagram kuyruğuna ekle
    """
    channel = ch_registry.get_channel(channel_id)
    if not channel:
        raise ValueError(f"Kanal bulunamadı: {channel_id}")

    module = channel_modules.load_module(channel["id"], channel.get("type", "zodiac"))
    topic_key = (topic_key or "").lower().strip()

    log.info("=" * 60)
    log.info(f"🎬 {channel['name']} ({channel['type']}) üretim başlıyor")
    log.info(f"   Konu: {topic_key}" + (f" ({custom_topic})" if custom_topic else ""))
    log.info(f"   Kaynak: {source}")

    jkey = _job_key(channel_id, topic_key)

    if source == "web":
        _tg_notify(
            f"🌐 <b>Panelden üretim başladı</b>\n"
            f"{channel.get('icon', '📺')} <b>{channel['name']}</b> · {topic_key}"
        )

    if not jt.get_job(jkey) or not jt.is_running(jkey):
        jt.start_job(jkey, source=source)

    # Cancel event kaydet
    cancel_mgr.register_job(jkey)

    # Voice config'ı kanaldan al
    voice_config = {
        "voice_id": channel.get("voice_id"),
        "stability": channel.get("voice_stability", 0.50),
        "style": channel.get("voice_style", 0.35),
        "speed": channel.get("voice_speed", 0.95),
    }

    try:
        # 1) Prompt hazırla ve LLM çağır
        cancel_mgr.check_is_cancelled(jkey)
        jt.update_stage(jkey, jt.STAGE_CONTENT)
        used_themes = _get_used_themes(topic_key, channel_id)
        prompt = module.build_prompt(
            topic_key=topic_key,
            custom_topic=custom_topic,
            used_themes=used_themes,
        )
        from services import title_guard
        from services.content_validator import ensure_valid_content
        provider = ""

        def _generate(extra: str) -> dict:
            nonlocal provider
            cancel_mgr.check_is_cancelled(jkey)
            raw, provider = call_llm_with_fallback(prompt + extra)
            cancel_mgr.record_llm_call(jkey, chars_in=len(prompt + extra),
                                       chars_out=len(raw))
            return clean_content(ensure_valid_content(
                parse_llm_json(raw), topic_key=topic_key))

        # Son başlıklara benzeyen başlıkta içerik yeniden üretilir
        recent = title_guard.recent_titles(
            _load_json(_history_file(channel_id), []),
            getattr(module, "CHANNEL_META", {}).get("type_id", "zodiac"))
        content = title_guard.generate_unique(_generate, recent, log)

        # Başlık ve ekrandaki merak cümlesi için son imla kontrolü
        if content.get("hook_text") or content.get("title"):
            from services.tr_spell import fix_turkish
            content["title"], content["hook_text"] = fix_turkish(
                [content.get("title", ""), content.get("hook_text", "")])

        jt.set_provider(jkey, provider)
        jt.set_title(jkey, content.get("title", ""))

        _save_used_theme(
            topic_key,
            content.get("theme", content.get("title", "")),
            channel_id,
        )

        # Content_type'a özgü meta bilgileri zenginleştir
        theme_colors = module.get_theme_colors(topic_key, content)
        content["accent_color"] = theme_colors["accent_color"]
        content["background_color"] = theme_colors["background_color"]
        content["pexels_queries"] = module.get_visual_queries(topic_key, content)
        content["topic_key"] = topic_key
        content["topic_label"] = _topic_label(module, topic_key)
        content["intro_text"] = module.get_intro_text(topic_key, content)
        content["outro_text"] = module.get_outro_text(topic_key, content)
        content["lucky_card"] = module.get_lucky_card(topic_key, content)

        # Video template meta bilgileri — video.py bunları okur
        # Motivasyon: kategori adı ve icon, Burç: sign_name + sembol
        meta = getattr(module, "CHANNEL_META", {})
        type_id = meta.get("type_id", "zodiac")

        if type_id == "zodiac":
            # Burç adı/sembolü LLM şemasında yok — sabit burç verisinden doldur
            from zodiac import ZODIAC_SIGNS
            sign = ZODIAC_SIGNS.get(topic_key)
            if sign:
                content["sign_name"] = sign["name"]
                content["sign_symbol"] = sign["symbol"]
                # Burca özel kalıcı görseller (varsa)
                if os.environ.get("SIGN_ART_IN_VIDEO", "1") != "0":
                    try:
                        import random as _r
                        from services import sign_art
                        arts = sign_art.list_art(topic_key)
                        if arts:
                            _r.shuffle(arts)
                            content["local_images"] = arts
                    except Exception as e:
                        log.warning(f"Burç görselleri okunamadı: {e}")
            content["intro_subtitle"] = "Günlük Burç Yorumu"
            content["outro_subtitle"] = "Her gün yeni burç yorumu"
            # AI astrolog sunucu (HeyGen) — ayarlıysa açılış/kapanışı
            # sunucu konuşur; hata olursa video klasik sürümle üretilir
            from services import presenter
            if sign and presenter.enabled():
                content["presenter"] = True
                content["intro_text"] = presenter.intro_line(sign["name"])
                if presenter.outro_enabled():
                    content["presenter_outro_text"] = presenter.outro_line()
        elif type_id == "motivation":
            # Motivasyon için topic meta bilgilerini intro'ya yerleştir
            topics = module.get_topics()
            topic = next((t for t in topics if t["key"] == topic_key), None)
            if topic:
                # Hazır kategori
                content["main_label"] = topic["name"]
                content["main_icon"] = topic.get("emoji",
                                                 topic.get("icon", "✨"))
                # Kadın yüzü thumbnail için face_queries
                from channel_modules.motivasyon.config import CATEGORIES
                cat = CATEGORIES.get(topic_key, {})
                content["face_queries"] = cat.get("face_queries", [])
            elif custom_topic:
                # Kullanıcı yazdığı özel konu — başlığı normalize et
                ct = custom_topic.strip()
                if len(ct) > 30:
                    ct = ct[:30].rsplit(" ", 1)[0] + "..."
                content["main_label"] = ct.title()
                content["main_icon"] = "✨"
                # Custom için generic kadın yüzü
                content["face_queries"] = [
                    "woman portrait emotional close up",
                    "woman face thoughtful soft light",
                    "woman portrait expressive",
                ]
            else:
                content["main_label"] = topic_key.title()
                content["main_icon"] = "✨"
                content["face_queries"] = ["woman portrait expressive"]
            content["intro_subtitle"] = "Bugün İçin"
            content["outro_subtitle"] = "Her gün dünyaya farklı bak"
            content["sign_name"] = ""
            content["sign_symbol"] = ""
            content["lucky_number"] = ""
            content["lucky_color"] = ""
            content["compatible_sign"] = ""
        elif type_id == "soz":
            # Söz: HeyGen avatarı söz okur, ek meta minimal
            content["intro_subtitle"] = "Günün Sözü"
            content["outro_subtitle"] = "Her gün yeni söz"
            content["main_label"] = (content.get("theme") or "Söz")[:30]
            content["main_icon"] = "💭"
            content["face_queries"] = []
            # Hareketli arka plan: her bölüme sinematik stok video
            if (hasattr(module, "get_segment_videos")
                    and os.environ.get("SOZ_VIDEO_BROLL", "1") != "0"):
                try:
                    pre = str(OUTPUT_DIR / f"soz_{datetime.now():%Y%m%d_%H%M%S}")
                    vids = module.get_segment_videos(topic_key, content, pre)
                    if any(vids):
                        content["segment_videos"] = vids
                        content["crossfade"] = 0.5
                    log.info(f"🎞️ Söz stok videoları: "
                             f"{sum(1 for v in vids if v)}/{len(vids)}")
                except Exception as e:
                    log.warning(f"Söz stok videoları alınamadı: {e}")
            content["sign_name"] = ""
            content["sign_symbol"] = ""
            content["lucky_number"] = ""
            content["lucky_color"] = ""
            content["compatible_sign"] = ""
        else:
            content["intro_subtitle"] = meta.get("type_name", "Günlük İçerik")
            content["outro_subtitle"] = "Her gün yeni içerik"

        content["provider"] = provider
        content["generated_at"] = datetime.now().isoformat()

        # 2a) Thumbnail üret (önce — render'da intro için kullanılabilsin)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        safe_topic = re.sub(r"[^a-z0-9\-]", "-", topic_key.lower())[:20] or "content"
        video_path = str(OUTPUT_DIR / f"{channel_id}_{safe_topic}_{ts}.mp4")
        thumbnail_path = video_path.replace(".mp4", "_thumb.jpg")
        intro_face_path = video_path.replace(".mp4", "_intro.jpg")

        try:
            from services.thumbnail import generate_thumbnail
            # YouTube için yatay thumbnail
            generate_thumbnail(content, thumbnail_path,
                               channel_type=type_id, vertical=False)
            # Motivasyon ve söz için dikey kadın yüzü intro'da kullanılır
            if type_id in ("motivation", "soz"):
                generate_thumbnail(content, intro_face_path,
                                   channel_type=type_id, vertical=True)
                if os.path.exists(intro_face_path):
                    content["intro_face_image"] = intro_face_path
        except Exception as e:
            log.warning(f"Thumbnail üretilemedi: {e}")
            thumbnail_path = None

        # 2b) Video render — söz tipi de motivation gibi
        # (HeyGen branch eskiden burada idi, C seçeneği için kaldırıldı)
        cancel_mgr.check_is_cancelled(jkey)
        cancel_mgr.mark_render_started(jkey)
        render_video(content, video_path, sign_key=jkey,
                     voice_config=voice_config)

        # Sunucu klibinden alınan kareyle astrologlu kapak (burç)
        if content.get("presenter_frame"):
            try:
                from services.thumbnail import generate_thumbnail
                thumbnail_path = (generate_thumbnail(
                    content, video_path.replace(".mp4", "_thumb.jpg"),
                    channel_type=type_id, vertical=False)
                    or thumbnail_path)
            except Exception as e:
                log.warning(f"Astrologlu kapak üretilemedi: {e}")

        # Burç: Instagram'daki dikey kapak YouTube'da da kullanılır
        if content.get("sign_name"):
            try:
                content["sign_cover"] = _make_sign_cover(content, video_path)
                thumbnail_path = content["sign_cover"]
                # Shorts akışında da kapak görünsün: videonun ilk karesi
                if os.environ.get("COVER_FIRST_FRAME", "1") not in ("0", "false"):
                    from services.ig_reels import prepend_cover
                    pad = 0.5
                    prepend_cover(video_path, thumbnail_path, pad)
                    for k in ("ig_cut_at", "ig_hook_cut_at"):
                        if content.get(k):
                            content[k] += pad
            except Exception as e:
                log.warning(f"Burç kapağı üretilemedi: {e}")

        result = {
            "channel_id": channel_id,
            "channel_name": channel["name"],
            "topic_key": topic_key,
            "topic_label": content.get("topic_label", topic_key),
            "title": content.get("title", ""),
            "video_path": video_path,
            "thumbnail_path": thumbnail_path,
            "provider": provider,
            "generated_at": datetime.now().isoformat(),
            "source": source,
            "sign_key": topic_key,  # geriye uyumluluk
            # Instagram günlük derlemesi için
            "ig_hook_cut_at": content.get("ig_hook_cut_at"),
            "presenter_frame": content.get("presenter_frame"),
            "sign_name": content.get("sign_name", ""),
            "sign_symbol": content.get("sign_symbol", ""),
            "accent_color": content.get("accent_color", ""),
        }

        # Sadece Instagram (YouTube'a dokunmaz, history'e yazılmaz)
        if ig_only:
            _queue_instagram(channel_id, topic_key, video_path, content,
                             module.format_title(topic_key, content))
            result["status"] = "instagram_queued"
            jt.finish_job(jkey, result=result)
            cancel_mgr.cleanup_job(jkey)
            log.info(f"📸 {channel['name']}/{topic_key} Instagram kuyruğunda")
            return result

        # 3a) Onay gerekliyse kuyruğa al
        if require_approval and upload:
            # Thumbnail path'i content'e de ekle ki approval saklasın
            content["_thumbnail_path"] = thumbnail_path
            approval.add_pending(topic_key, video_path, content, source=source,
                                 channel_id=channel_id)
            result["status"] = "pending_approval"
            result["awaiting_approval"] = True
            _save_to_history(result, channel_id=channel_id)
            jt.finish_job(jkey, result=result)
            cancel_mgr.cleanup_job(jkey)
            log.info(f"⏸ {channel['name']}/{topic_key} onay bekliyor")

            if source == "web":
                video_url = _public_url(video_path)
                msg = (
                    f"🌐 <b>Panelden üretildi — onay bekliyor</b>\n"
                    f"{channel.get('icon', '📺')} <b>{channel['name']}</b>\n"
                    f"📝 {content.get('title', '')[:80]}\n"
                    f"🤖 {provider}"
                )
                if video_url:
                    msg += f"\n🔗 <a href=\"{video_url}\">Web'de izle</a>"
                msg += "\n\nPanelden yayınla/iptal."
                _tg_notify(msg)
                # Video'yu Telegram'a da gönder (önizleme)
                _tg_send_video(
                    video_path,
                    f"{channel.get('icon', '📺')} {channel['name']} — önizleme"
                )
            return result

        # 3b) YouTube upload
        if upload:
            cancel_mgr.check_is_cancelled(jkey)
            cancel_mgr.mark_upload_started(jkey)
            jt.update_stage(jkey, jt.STAGE_UPLOAD)

            title = module.format_title(topic_key, content)
            description = module.format_description(topic_key, content)
            tags = module.get_tags(topic_key, content)

            upload_result = upload_video(
                video_path=video_path,
                title=title,
                description=description,
                tags=tags,
                category_id="22",
                privacy="public",
                scheduled_time=scheduled_publish_at,
                channel_id=channel_id,
                thumbnail_path=thumbnail_path,
            )
            result["youtube_id"] = upload_result["id"]
            result["youtube_url"] = upload_result["url"]
            _queue_instagram(channel_id, topic_key, video_path, content,
                             title, publish_after=scheduled_publish_at,
                             youtube_url=upload_result["url"])

            if source == "web":
                _tg_notify(
                    f"🌐 <b>Panelden yayınlandı</b>\n"
                    f"{channel.get('icon', '📺')} <b>{channel['name']}</b>\n"
                    f"📝 {content.get('title', '')[:80]}\n"
                    f"🔗 {upload_result['url']}"
                )
                # Video'yu Telegram'a da gönder (önizleme)
                _tg_send_video(
                    video_path,
                    f"✅ {channel.get('icon', '📺')} {channel['name']} — yayında"
                )
            elif source == "scheduler":
                # Scheduler'dan gelen otomatik üretimde de video atalım
                _tg_send_video(
                    video_path,
                    f"⏰ {channel.get('icon', '📺')} {channel['name']} — yayında"
                )

        _save_to_history(result, channel_id=channel_id)
        jt.finish_job(jkey, result=result)
        cancel_mgr.cleanup_job(jkey)
        log.info(f"🎉 {channel['name']}/{topic_key} tamamlandı\n")
        return result

    except cancel_mgr.JobCancelled:
        log.info(f"⛔ {channel['name']}/{topic_key} iptal edildi")
        report = cancel_mgr.get_resource_report(jkey)
        jt.finish_job(jkey, error="İptal edildi")
        cancel_mgr.cleanup_job(jkey)

        # Kullanıcıya bildir
        if source in ("web", "telegram"):
            summary = "\n".join(report.get("summary_lines", []))
            cost = report.get("estimated_cost_usd", 0) if report else 0
            _tg_notify(
                f"⛔ <b>İptal edildi</b>\n"
                f"{channel.get('icon', '📺')} {channel['name']} / {topic_key}\n"
                f"💸 Harcanan: ~${cost:.3f}\n"
                f"{summary}"
            )
        raise

    except Exception as e:
        log.exception(f"❌ {channel['name']}/{topic_key} başarısız")
        jt.finish_job(jkey, error=str(e))
        cancel_mgr.cleanup_job(jkey)
        if source == "web":
            _tg_notify(
                f"🌐 <b>Panelden üretim hatası</b>\n"
                f"{channel.get('icon', '📺')} {channel['name']}: {str(e)[:150]}"
            )
        raise


def _topic_label(module, topic_key: str) -> str:
    for t in module.get_topics():
        if t["key"] == topic_key:
            return t["name"]
    return topic_key


# ── Onay akışı ────────────────────────────────────────────────────

def approve_and_upload(topic_key: str, channel_id: str = "burc",
                       source: str = "telegram") -> dict:
    """Onay bekleyen videoyu YouTube'a yükler."""
    channel = ch_registry.get_channel(channel_id)
    if not channel:
        raise ValueError(f"Kanal bulunamadı: {channel_id}")

    module = channel_modules.load_module(channel["id"], channel.get("type", "zodiac"))
    topic_key = (topic_key or "").lower().strip()

    pending = approval.get_pending(topic_key, channel_id=channel_id)
    if not pending:
        raise ValueError(f"{topic_key} için onay bekleyen video yok.")

    video_path = pending["video_path"]
    if not os.path.exists(video_path):
        approval.remove_pending(topic_key, channel_id=channel_id)
        raise FileNotFoundError(f"Video dosyası bulunamadı: {video_path}")

    jkey = _job_key(channel_id, topic_key)
    jt.start_job(jkey, source=source)
    jt.update_stage(jkey, jt.STAGE_UPLOAD)

    try:
        # Pending kaydından gerekli bilgileri al
        fake_content = {
            "title": pending.get("title", ""),
            "description": pending.get("description", ""),
            "tags": pending.get("tags", []),
            "hashtags": pending.get("hashtags", []),
        }
        title = module.format_title(topic_key, fake_content)
        description = module.format_description(topic_key, fake_content)
        tags = module.get_tags(topic_key, fake_content)

        upload_result = upload_video(
            video_path=video_path, title=title, description=description,
            tags=tags, category_id="22", privacy="public",
            channel_id=channel_id,
            thumbnail_path=pending.get("thumbnail_path") or None,
        )

        result = {
            "channel_id": channel_id,
            "channel_name": channel["name"],
            "topic_key": topic_key,
            "title": pending.get("title", ""),
            "video_path": video_path,
            "provider": pending.get("provider", "?"),
            "youtube_id": upload_result["id"],
            "youtube_url": upload_result["url"],
            "generated_at": datetime.now().isoformat(),
            "source": source,
            "approved": True,
            "sign_key": topic_key,
        }

        _queue_instagram(channel_id, topic_key, video_path, fake_content,
                         title, youtube_url=upload_result["url"])
        approval.remove_pending(topic_key, delete_file=False,
                                channel_id=channel_id)
        _save_to_history(result, channel_id=channel_id)
        jt.finish_job(jkey, result=result)
        log.info(f"✅ {channel['name']}/{topic_key} yayında: {upload_result['url']}")

        if source == "web":
            _tg_notify(
                f"🌐 <b>Panelden yayınlandı</b>\n"
                f"{channel.get('icon', '📺')} <b>{channel['name']}</b>\n"
                f"🔗 {upload_result['url']}"
            )
            # Video'yu Telegram'a da gönder
            _tg_send_video(
                video_path,
                f"✅ {channel.get('icon', '📺')} {channel['name']} — yayında!"
            )
        return result

    except Exception as e:
        log.exception(f"approve_and_upload {channel_id}/{topic_key} hata")
        jt.finish_job(jkey, error=str(e))
        raise


def reject_pending(topic_key: str, channel_id: str = "burc",
                   source: str = "telegram") -> dict:
    topic_key = (topic_key or "").lower().strip()
    item = approval.remove_pending(topic_key, delete_file=True,
                                   channel_id=channel_id)
    if not item:
        raise ValueError(f"{topic_key} için onay bekleyen video yok.")

    if source == "web":
        channel = ch_registry.get_channel(channel_id) or {}
        _tg_notify(
            f"🌐 <b>Panelden iptal</b>\n"
            f"{channel.get('icon', '📺')} {channel.get('name', channel_id)} / {topic_key} silindi."
        )
    return item


# ── Batch üretim ──────────────────────────────────────────────────

DEFAULT_BURC_SLOTS = "07:00,08:30,10:30,12:00,14:30,16:00"


def _slot_times(base_iso: str, n: int) -> list:
    """base_iso tarihinde BURC_SLOTS saatleri (ISO, aynı saat dilimi).
    BURC_SLOTS boşsa yayma yapılmaz."""
    raw = os.environ.get("BURC_SLOTS", DEFAULT_BURC_SLOTS).strip()
    if not base_iso or not raw:
        return []
    try:
        base = datetime.fromisoformat(base_iso)
        out = []
        for hm in raw.split(",")[:n]:
            h, m = map(int, hm.strip().split(":"))
            out.append(base.replace(hour=h, minute=m, second=0,
                                    microsecond=0).isoformat())
        return out
    except Exception as e:
        log.warning(f"BURC_SLOTS okunamadı ({raw}): {e}")
        return []

def produce_topics(channel_id: str, topic_keys: list,
                   upload: bool = True, source: str = "web",
                   scheduled_publish_at: str = None) -> dict:
    """Bir kanal için birden fazla konu üretir. Zamanlanmış (scheduler)
    üretimde videolar BURC_SLOTS saatlerine yayılır: art arda 5 dk arayla
    atılan 6 video birbirini yiyordu (ortadakiler neredeyse hiç yayılmıyordu).
    """
    success, failed = [], []
    slots = _slot_times(scheduled_publish_at, len(topic_keys)) \
        if source == "scheduler" else []
    for i, topic_key in enumerate(topic_keys):
        try:
            result = produce_content(
                channel_id=channel_id, topic_key=topic_key,
                upload=upload, source=source,
                scheduled_publish_at=(slots[i] if i < len(slots)
                                      else scheduled_publish_at),
                require_approval=False,
            )
            success.append(result)
        except Exception as e:
            log.exception(f"❌ {channel_id}/{topic_key} başarısız")
            failed.append({"topic_key": topic_key, "error": str(e)})
    log.info(f"🏁 Batch bitti: {len(success)}/{len(topic_keys)} başarılı "
             f"({channel_id})")
    return {"success": success, "failed": failed}


# ── Geriye uyumluluk (eski kod çağırmaya devam ederse) ─────────────

def produce_and_upload(sign_input: str, upload: bool = True,
                       source: str = "web",
                       scheduled_publish_at: str = None,
                       require_approval: bool = False,
                       channel_id: str = "burc") -> dict:
    """Eski burç fonksiyonu — zodiac kanalı için."""
    from zodiac import normalize_sign
    normalized = normalize_sign(sign_input)
    if not normalized:
        raise ValueError(f"Geçersiz burç: '{sign_input}'")
    return produce_content(
        channel_id=channel_id, topic_key=normalized,
        upload=upload, source=source,
        scheduled_publish_at=scheduled_publish_at,
        require_approval=require_approval,
    )


def produce_signs(sign_keys: list, upload: bool = True,
                  source: str = "web",
                  scheduled_publish_at: str = None,
                  channel_id: str = "burc") -> dict:
    """Eski batch fonksiyonu — zodiac için."""
    return produce_topics(
        channel_id=channel_id, topic_keys=sign_keys,
        upload=upload, source=source,
        scheduled_publish_at=scheduled_publish_at,
    )


def produce_all_signs(upload: bool = True, source: str = "web",
                      scheduled_publish_at: str = None,
                      channel_id: str = "burc") -> dict:
    from zodiac import all_sign_keys
    return produce_signs(all_sign_keys(), upload=upload, source=source,
                         scheduled_publish_at=scheduled_publish_at,
                         channel_id=channel_id)
