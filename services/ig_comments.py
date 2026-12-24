"""
Instagram yorumlarına otomatik cevap
────────────────────────────────────
Son 7 günün gönderilerindeki yeni yorumları birkaç dakikada bir okur:
  • Yorum bir BURÇ adıysa ("Koç", "akrep ♏") → o burca bugüne özel kısa
    mesaj (burç başına günde bir kez üretilir, önbellekten)
  • Yorum bir İSİMse ("Ayşe", "benim adım ışıl") → isim analizi
  • Diğer yorumlar ("harika video") → cevap yok
Cevap yorumun altına "@kullanıcı ..." diye yazılır. IG_COMMENT_DM=1 ise
(Meta onayından sonra) analiz DM olarak gider, yoruma "DM'ine gönderdim
💌" yazılır.

IG_COMMENT_REPLY=0 ise kapalı. Her çalışmada en fazla 10 cevap.
"""

import os
import json
import time
import logging
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

log = logging.getLogger(__name__)

MAX_PER_RUN = 10
LOOKBACK_DAYS = 7
_lock = threading.Lock()


def enabled() -> bool:
    from services import instagram
    return (instagram.enabled()
            and os.environ.get("IG_COMMENT_REPLY", "1") not in ("0", "false"))


def _dm_enabled() -> bool:
    """IG_COMMENT_DM=1: cevap DM olarak gider (Meta onayından sonra açılır).
    DM başarısız olursa cevap yine yorumun altına yazılır."""
    return os.environ.get("IG_COMMENT_DM", "0") in ("1", "true", "on")


def _state_file() -> Path:
    return Path(os.environ.get("DATA_DIR", "data")) / "ig_comments_state.json"


def _load_state() -> dict:
    try:
        return json.loads(_state_file().read_text())
    except Exception:
        return {"done": [], "sign_msgs": {}, "last_alert": 0}


def _save_state(st: dict) -> None:
    st["done"] = st["done"][-5000:]
    _state_file().parent.mkdir(parents=True, exist_ok=True)
    tmp = _state_file().with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False))
    os.replace(tmp, _state_file())


_ASCII = str.maketrans("çğıöşüâîû", "cgiosuaiu")
# Burç kökleri (ünsüz yumuşaması dahil: akrebim, balığım, oğlağım)
_STEMS = {
    "koc": "koc", "boga": "boga", "ikizler": "ikizler", "yengec": "yengec",
    "aslan": "aslan", "basak": "basak", "terazi": "terazi", "akrep": "akrep",
    "akreb": "akrep", "yay": "yay", "oglak": "oglak", "oglag": "oglak",
    "kova": "kova", "balik": "balik", "balig": "balik",
}
_SUFFIXES = ("", "im", "um", "yim", "yum", "iz", "uz", "yiz", "yuz", "in",
             "un", "yin", "yun", "dir", "tir", "dur", "tur", "burcu",
             "burcuyum", "burcum", "burcuyuz", "luyum", "liyim", "cuyum",
             "ciyim", "cum", "cim", "yimdir", "yumdur")


def _sign_word(w: str):
    """'Kovayım', 'akrebim', 'koçum', 'balığız', "terazi'yim" → burç."""
    from zodiac import normalize_sign
    from services.tr_locale import tr_lower
    key = normalize_sign(w)
    if key:
        return key
    a = tr_lower(w).replace("'", "").replace("’", "").translate(_ASCII)
    for stem, k in _STEMS.items():
        if a.startswith(stem) and a[len(stem):] in _SUFFIXES:
            return k
    return None


_EMOJI = {"♈": "koc", "♉": "boga", "♊": "ikizler", "♋": "yengec",
          "♌": "aslan", "♍": "basak", "♎": "terazi", "♏": "akrep",
          "♐": "yay", "♑": "oglak", "♒": "kova", "♓": "balik"}
# Günlük dilde başka anlamı da olan burç adları (koç, boğa, aslan, yay,
# balık): uzun yorumda yalnızca "burç" ya da ek ile birlikte sayılır
_AMBIGUOUS = {"koc", "boga", "aslan", "yay", "balik"}


def _sign_in(text: str):
    """Yorumdaki burç. Kısa yorumlarda (1-4 kelime) her burç adı; uzun
    yorumlarda ("Amin inşallah ben de kova burcuyum ♒") burç emojisi,
    "burç" kelimesi ya da tek anlamlı burç adı (kova, akrep, başak...)."""
    import re
    from services.tr_locale import tr_lower
    t = text or ""
    words = re.findall(r"[A-Za-zÇĞİÖŞÜçğıöşüÂâÎîÛû'’]+", t)
    if 1 <= len(words) <= 4:
        for w in words:
            key = _sign_word(w)
            if key:
                return key
    for ch, key in _EMOJI.items():
        if ch in t:
            return key
    if not 5 <= len(words) <= 25:
        return None
    low = [tr_lower(w).replace("'", "").replace("’", "").translate(_ASCII)
           for w in words]
    has_burc = any(w.startswith("burc") for w in low)
    # "Koç. Aldım kabul ettim..." — yoruma çıplak burç adıyla başlamak
    # (ekli "koçum" değil) burcunu yazmak demek
    first = _sign_word(words[0])
    if first and low[0] == first:
        return first
    for w, a in zip(words, low):
        key = _sign_word(w)
        if not key:
            continue
        # "koçum", "aslanım" hitap da olabilir: çok anlamlılarda "burç" şart
        if key not in _AMBIGUOUS or has_burc:
            return key
    return None


def _sign_message(key: str, st: dict) -> str:
    """Burca bugüne özel 2-3 cümlelik mesaj (günde bir kez üretilir)."""
    from zodiac import get_sign
    from services.tr_locale import tr_date, now_local
    today = now_local().strftime("%Y-%m-%d")
    cache = st.setdefault("sign_msgs", {})
    if (cache.get(key, {}).get("date") == today
            and cache[key].get("v") == 5):
        return cache[key]["text"]
    info = get_sign(key)
    from services.content import llm_text
    text = llm_text(
        f"""Sen "Günlük Burç" Instagram hesabının astroloğusun. Bir takipçin
bir videonun altına sadece burcunu yazdı: {info['name']}. Ona yorumun altında
cevap olarak {tr_date()} günü için {info['name']} burcuna özel EN FAZLA 2 kısa
cümlelik (toplam 25 kelimeyi geçmesin), net, NEŞELİ ve MOTİVE EDİCİ bir
astroloji yorumu yaz: bugün onu bekleyen güzel bir şeyi ve içindeki gücü
hatırlat; okuyan gülümsesin, kendini iyi hissetsin. Uyarı, korkutma ya da
olumsuzluk yok. 1-2 emoji kullan.
Kurallar: takipçiye "sen" diye hitap et; teşekkür etme; kendinden, hesaptan
ya da yapay zekâdan bahsetme; takipçinin ağzından yazma. Sonuna "Günlük
yorumun için takipte kal 💫" ekle. Sadece cevap metnini yaz.""",
        max_tokens=300)
    text = text.strip().strip('"')
    try:
        from services.tr_spell import fix_turkish
        text = fix_turkish([text])[0] or text
    except Exception as e:
        log.warning(f"İmla kontrolü yapılamadı: {e}")
    cache[key] = {"date": today, "text": text, "v": 5}
    return text


_NOT_NAMES = {"ya", "allah", "allahım", "allahim", "amin", "amen",
              "elhamdulillah", "maşallah", "masallah", "inşallah", "insallah",
              "rabbim", "şükür", "sukur", "harika", "süper", "super", "teşekkürler",
              "tesekkurler", "çok", "cok", "güzel", "guzel", "bravo", "evet"}


def _looks_like_name(comment: str) -> bool:
    """İsim yorumu kısa olur: 'Hakan', 'benim adım Ayşe'. Uzun ya da dua/övgü
    içeren yorumlara isim analizi yazılmaz."""
    import re
    from services.tr_locale import tr_lower
    t = re.sub(r"(?i)\b(benim|adım|adim|ismim|ben)\b", " ", comment or "")
    words = re.findall(r"[A-Za-zÇĞİÖŞÜçğıöşüÂâÎîÛû]{2,20}", t)
    if not 1 <= len(words) <= 2:
        return False
    return not any(tr_lower(w) in _NOT_NAMES or _is_wish_word(w)
                   for w in words)


# Manifest/dua yorumlarının yazım hatalı ya da Türkmence/Azerice hâlleri
# ("Aldym", "Aldm", "Aaldımm", "Kabull", "Aminn") isim sanılmasın
_WISH_WORDS = {"aldim", "aldik", "aldm", "alldim", "aldimm", "kabul",
               "kabulettim", "ettim", "edildi", "amin", "amen", "amiin",
               "insallah", "insalah", "inshallah", "muhurledim", "muhurlendi",
               "sukur", "sukurler", "tesekkur", "tesekkurler", "tamam",
               "geliyor", "gelsin", "olsun", "bereket", "bereketli", "inanyorum",
               "inaniyorum", "aldimkabulettim", "aldikabulettim"}


def _is_wish_word(word: str) -> bool:
    import re
    from services.tr_locale import tr_lower
    w = tr_lower(word).translate(_ASCII).replace("y", "i")
    w = re.sub(r"(.)\1+", r"\1", w)            # "aminnn" → "amin"
    if w in _WISH_WORDS or re.sub(r"(.)\1+", r"\1", w) in {
            re.sub(r"(.)\1+", r"\1", x) for x in _WISH_WORDS}:
        return True
    # tek harf hatası ("aldum", "aldmi"); amin/kabul hariç: Amine, Kabil isim
    for x in ("aldim", "insallah", "muhurledim"):
        if len(w) >= 4 and _edit1(w, x):
            return True
    return False


def _edit1(a: str, b: str) -> bool:
    """En fazla bir harf farkı (ekleme/silme/değiştirme)."""
    if abs(len(a) - len(b)) > 1:
        return False
    i = 0
    while i < min(len(a), len(b)) and a[i] == b[i]:
        i += 1
    return (a[i + 1:] == b[i + 1:] or a[i:] == b[i + 1:]
            or a[i + 1:] == b[i:])


def _general_reply(comment: str) -> str:
    """Burç/isim dışındaki yorumlara kısa, samimi teşekkür (yorumun
    içeriğine uygun). Spam, reklam, link ya da kaba yorumlara cevap yok."""
    if os.environ.get("IG_COMMENT_THANKS", "1") in ("0", "false"):
        return None
    text = (comment or "").strip()
    if not text or "http" in text.lower() or "www." in text.lower():
        return None
    from services.content import llm_text
    try:
        out = llm_text(
            f"""Bir burç/astroloji Instagram hesabının videosuna şu yorum
yapıldı: "{text[:300]}"
Hesap adına yorumun altına yazılacak KISA bir cevap yaz: en fazla 8 kelime,
çok sıcak, neşeli ve içten, yoruma uygun (emoji/övgü → teşekkür; dua → "Amin 🤲" tarzı;
soru → kısa, nazik cevap). 1 emoji kullanabilirsin. Kendinden ya da yapay
zekâdan bahsetme. Yorum spam, reklam, hakaret, kaba ya da alakasızsa
sadece SKIP yaz. Sadece cevap metnini yaz.""", max_tokens=60)
    except Exception as e:
        log.warning(f"Teşekkür cevabı üretilemedi: {e}")
        return None
    out = out.strip().strip('"')
    if not out or "SKIP" in out.upper() or len(out) > 120:
        return None
    return out


def _reply_text(comment: str, st: dict):
    """(metin, tür) döner; tür: "analiz" (DM'e gider) ya da "tesekkur"
    (yalnızca yorumun altına)."""
    key = _sign_in(comment)
    if key:
        return _sign_message(key, st), "analiz"
    if not _looks_like_name(comment):
        return _general_reply(comment), "tesekkur"
    from services.name_analysis import analyze, NOT_A_NAME
    text = analyze(comment, strict=True)
    if text == NOT_A_NAME:
        return _general_reply(comment), "tesekkur"
    return text, "analiz"


def _card_text(text: str) -> str:
    """Kart için takip çağrısı cümlesini çıkarır."""
    import re
    out = re.sub(r"\s*(Günlük\s+(burç\s+)?yorum\w*\s+için\s+)?takipte\s+"
                 r"kal\w*[\s.!💫✨]*$", "", text, flags=re.I).strip()
    return out or text


def _card_title(comment: str) -> str:
    from zodiac import get_sign
    key = _sign_in(comment)
    if key:
        info = get_sign(key)
        return f"{info['symbol']} {info['name']}"
    from services.name_analysis import extract_name
    return extract_name(comment) or "Sana Özel"


def _send_dm(instagram, uid: str, cid: str, text: str, comment: str,
             handle: str) -> bool:
    """Önce hikâyede paylaşılabilir görsel kart, olmazsa yazı gönderir.
    IG_COMMENT_CARD=0 ise yalnızca yazı."""
    if os.environ.get("IG_COMMENT_CARD", "1") not in ("0", "false"):
        try:
            from services.story_card import make_card
            qd = instagram._queue_dir()
            for old in qd.glob("card_*.jpg"):
                if time.time() - old.stat().st_mtime > 3 * 86400:
                    old.unlink(missing_ok=True)
            name = f"card_{cid}.jpg"
            make_card(_card_title(comment), _card_text(text),
                      str(qd / name), handle=handle)
            url = instagram._public_url(name)
            for attempt in range(3):
                try:
                    instagram.send_private_reply(uid, cid, image_url=url)
                    log.info(f"🖼️ Hikâye kartı DM ile gönderildi: {cid}")
                    return True
                except Exception as e:
                    if attempt == 2:
                        raise
                    log.info(f"Kart DM denemesi {attempt + 1} başarısız "
                             f"({e}); tekrar deneniyor")
                    time.sleep(8)
        except Exception as e:
            log.warning(f"Kart DM gönderilemedi, yazı deneniyor: {e}")
    try:
        instagram.send_private_reply(uid, cid, text)
        return True
    except Exception as e:
        log.warning(f"DM gönderilemedi, yoruma yazılıyor: {e}")
        return False


_THANKS = [
    "Teşekkürler 💜 Sana özel kartın DM'inde, hikâyende paylaşmayı unutma ✨",
    "Yorumun için teşekkürler 🌙 Sana özel mesajın DM kutunda 💌",
    "Çok teşekkürler 💫 DM'ine güzel bir sürpriz bıraktım ✨",
]


def _thanks() -> str:
    import random
    return random.choice(_THANKS)


def _short(text: str, max_sentences: int = 2) -> str:
    """Herkese açık cevap kısa olsun: ilk 2 cümle (+ takip çağrısı)."""
    import re
    parts = re.split(r"(?<=[.!?…])\s+", text.strip())
    out = " ".join(parts[:max_sentences]).strip()
    if "takipte" not in out.lower():
        out += " 💫"
    return out


def _alert_once(st: dict, msg: str) -> None:
    if time.time() - st.get("last_alert", 0) < 6 * 3600:
        return
    st["last_alert"] = time.time()
    try:
        from telegram_bot import send as tg_send
        tg_send(msg)
    except Exception:
        pass


def _all_comments(instagram, media_id: str, fields: str) -> list:
    """Bir gönderinin tüm yorumları (50'şerlik sayfaları takip eder)."""
    out, after = [], None
    for _ in range(20):
        params = {"fields": fields, "limit": 50}
        if after:
            params["after"] = after
        r = instagram._api("GET", f"{media_id}/comments", **params)
        out += r.get("data", [])
        after = ((r.get("paging") or {}).get("cursors") or {}).get("after")
        if not after or not (r.get("paging") or {}).get("next"):
            break
    return out


def process_comments() -> dict:
    """Yeni yorumları cevaplar; {'replied': n, 'skipped': m} döner."""
    if not enabled():
        return {"replied": 0, "skipped": 0}
    from services import instagram
    if not _lock.acquire(blocking=False):
        return {"replied": 0, "skipped": 0}
    st = _load_state()
    replied = skipped = 0
    try:
        me = instagram.account_info()
        uid, my_name = str(me.get("user_id")), me.get("username", "")
        since = datetime.now(timezone.utc) - timedelta(days=LOOKBACK_DAYS)
        # Son 7 günün tüm gönderileri (günde ~8 gönderi); yalnızca yorum
        # sayısı değişenlerin yorumları okunur (API çağrısı tasarrufu)
        media = instagram._api("GET", f"{uid}/media",
                               fields="id,timestamp,comments_count",
                               limit=80).get("data", [])
        done = set(st["done"])
        counts = st.setdefault("counts", {})
        for m in media:
            ts = datetime.strptime(m["timestamp"], "%Y-%m-%dT%H:%M:%S%z")
            if ts < since:
                continue
            n = m.get("comments_count", 0)
            if not n or counts.get(m["id"]) == n:
                continue
            comments = _all_comments(instagram, m["id"], "id,text,username,timestamp")
            for c in comments:
                if replied >= MAX_PER_RUN:
                    break
                cid = c["id"]
                if cid in done or c.get("username") == my_name:
                    continue
                text, kind = _reply_text(c.get("text", ""), st)
                if text:
                    who = c.get("username")
                    sent_dm = False
                    if kind == "analiz" and _dm_enabled():
                        sent_dm = _send_dm(instagram, uid, cid, text,
                                           c.get("text", ""), my_name)
                    public = (_thanks() if sent_dm
                              else text if kind == "tesekkur" else _short(text))
                    msg = f"@{who} {public}" if who else public
                    instagram._api("POST", f"{cid}/replies",
                                   message=msg[:1000])
                    replied += 1
                    log.info(f"💬 Yoruma cevap verildi ({'DM' if sent_dm else 'yorum'}): {cid}")
                else:
                    skipped += 1
                st["done"].append(cid)
                done.add(cid)
                _save_state(st)
            if replied < MAX_PER_RUN:
                counts[m["id"]] = n
                _save_state(st)
    except Exception as e:
        log.warning(f"Yorum cevaplama hatası: {e}")
        _alert_once(st, f"⚠️ Instagram yorumlarına cevap verilemedi: "
                        f"{str(e)[:250]}")
        _save_state(st)
    finally:
        _lock.release()
    return {"replied": replied, "skipped": skipped}


def _my_replies(cs: list, my_name: str) -> dict:
    """{yorum_id: [bizim cevap metinleri]}. Instagram artık yorum yapanın
    kullanıcı adını çoğu zaman boş döndürüyor ve cevapları düz listede
    veriyor; cevaplar parent_id ile de eşlenir."""
    out = {}
    for c in cs:
        if c.get("username") == my_name and c.get("parent_id"):
            out.setdefault(c["parent_id"], []).append(c.get("text", ""))
        for r in (c.get("replies") or {}).get("data", []):
            if r.get("username") == my_name:
                out.setdefault(c["id"], []).append(r.get("text", ""))
    return out


def overview(days: int = 3) -> list:
    """Son gönderilerdeki yorumlar ve cevap durumu (kontrol için)."""
    from services import instagram
    st = _load_state()
    done = set(st["done"])
    me = instagram.account_info()
    uid, my_name = str(me.get("user_id")), me.get("username", "")
    since = datetime.now(timezone.utc) - timedelta(days=days)
    out = []
    media = instagram._api("GET", f"{uid}/media", fields="id,timestamp,caption",
                           limit=25).get("data", [])
    for m in media:
        ts = datetime.strptime(m["timestamp"], "%Y-%m-%dT%H:%M:%S%z")
        if ts < since:
            continue
        cs = _all_comments(instagram, m["id"], "id,text,username,timestamp,"
                           "parent_id,replies{id,username,text}")
        mine = _my_replies(cs, my_name)
        for c in cs:
            if c.get("username") == my_name and c.get("parent_id"):
                continue  # cevaplarımız ayrı satır olmasın
            reps = mine.get(c["id"], [])
            out.append({
                "id": c["id"], "media_id": m["id"],
                "post": (m.get("caption") or "")[:40],
                "time": c.get("timestamp"),
                "user": c.get("username"), "text": (c.get("text") or "")[:120],
                "mine": c.get("username") == my_name,
                "processed": c["id"] in done,
                "my_reply": " || ".join(t[:160] for t in reps) or None,
                "dm": any("DM" in t for t in reps),
                "type": ("burç" if _sign_in(c.get("text", "")) else "?")})
    return out


def resend_missed_dms(days: int = 7, dry_run: bool = False) -> list:
    """Burç yazıp DM almamış yorumlara (eski tanıma uzun yorumları
    kaçırıyordu) geriye dönük DM gönderir. Instagram özel cevabı yorumdan
    sonraki 7 gün içinde ve yorum başına bir kez mümkün."""
    from services import instagram
    st = _load_state()
    sent_set = set(st.setdefault("late_dm", []))
    me = instagram.account_info()
    uid, my_name = str(me.get("user_id")), me.get("username", "")
    since = datetime.now(timezone.utc) - timedelta(days=min(days, 7))
    media = instagram._api("GET", f"{uid}/media", fields="id,timestamp",
                           limit=80).get("data", [])
    out = []
    for m in media:
        if datetime.strptime(m["timestamp"], "%Y-%m-%dT%H:%M:%S%z") < since:
            continue
        cs = _all_comments(instagram, m["id"],
                           "id,text,username,timestamp,parent_id,"
                           "replies{id,username,text}")
        my_reps = _my_replies(cs, my_name)
        for c in cs:
            cid, ctext = c["id"], c.get("text", "")
            if c.get("username") == my_name or cid in sent_set:
                continue
            try:
                cts = datetime.strptime(c["timestamp"], "%Y-%m-%dT%H:%M:%S%z")
                if cts < datetime.now(timezone.utc) - timedelta(days=6, hours=20):
                    continue
            except Exception:
                pass
            key = _sign_in(ctext)
            if not key:
                continue
            mine = my_reps.get(cid, [])
            if any("DM" in r for r in mine):
                continue  # DM zaten gitmiş
            item = {"id": cid, "user": c.get("username"), "text": ctext[:80],
                    "sign": key}
            if not dry_run:
                text = _sign_message(key, st)
                ok = _send_dm(instagram, uid, cid, text, ctext, my_name)
                item["dm"] = ok
                if ok:
                    from zodiac import get_sign
                    who = c.get("username")
                    note = (f"Sana özel {get_sign(key)['name']} kartın "
                            f"DM kutunda 💌")
                    try:
                        instagram._api("POST", f"{cid}/replies",
                                       message=f"@{who} {note}" if who else note)
                    except Exception as e:
                        log.warning(f"DM notu yazılamadı: {e}")
                    st["late_dm"].append(cid)
                    if cid not in st["done"]:
                        st["done"].append(cid)
                    _save_state(st)
                time.sleep(3)
            out.append(item)
    return out


def forget(comment_id: str) -> bool:
    """Yorumu 'işlendi' listesinden çıkarır (bir sonraki turda yeniden
    cevaplanır)."""
    st = _load_state()
    had = comment_id in st["done"]
    st["done"] = [c for c in st["done"] if c != comment_id]
    st["counts"] = {}  # gönderiler yeniden taransın
    _save_state(st)
    return had


def _old_sign_in(text: str):
    """Eski (ekleri tanımayan) burç tanıma — yanlış cevaplananları bulmak
    için."""
    from zodiac import normalize_sign
    words = [w.strip(".,!?♈♉♊♋♌♍♎♏♐♑♒♓✨💫❤️ ") for w in text.split()]
    if not 1 <= len(words) <= 4:
        return None
    for w in words:
        if normalize_sign(w):
            return normalize_sign(w)
    return None


def fix_misread_signs(dry_run: bool = False) -> list:
    """Burcunu ekli yazdığı için ('Kovayım') isim sanılıp isim analizi
    gönderilen yorumlara yorumun altından özür + doğru burç mesajı yazar.
    (Aynı yoruma ikinci DM gönderilemez; Instagram tek DM'e izin verir.)"""
    from services import instagram
    from zodiac import get_sign
    st = _load_state()
    fixed = set(st.setdefault("fixed", []))
    done = set(st["done"])
    me = instagram.account_info()
    uid, my_name = str(me.get("user_id")), me.get("username", "")
    since = datetime.now(timezone.utc) - timedelta(days=LOOKBACK_DAYS)
    media = instagram._api("GET", f"{uid}/media",
                           fields="id,timestamp,comments_count",
                           limit=80).get("data", [])
    out = []
    for m in media:
        ts = datetime.strptime(m["timestamp"], "%Y-%m-%dT%H:%M:%S%z")
        if ts < since or not m.get("comments_count"):
            continue
        cs = _all_comments(instagram, m["id"], "id,text,username")
        for c in cs:
            cid, text = c["id"], c.get("text", "")
            if (c.get("username") == my_name or cid in fixed
                    or cid not in done):
                continue
            key = _sign_in(text)
            # Yalnızca eskiden isim analizine giden yorumlar
            if not key or _old_sign_in(text) or not _looks_like_name(text):
                continue
            name = get_sign(key)["name"]
            msg = (f"Özür dileriz 🙏 Burcunu yanlışlıkla isim sandık, DM'deki "
                   f"mesajı dikkate alma! {name} için bugünün mesajı: "
                   f"{_sign_message(key, st)}")
            out.append({"comment": text, "reply": msg})
            if dry_run:
                continue
            instagram._api("POST", f"{cid}/replies", message=msg[:1000])
            st["fixed"].append(cid)
            _save_state(st)
            log.info(f"🙏 Yanlış cevap düzeltildi: {cid} ({text[:30]})")
    return out


def repair_replies(dry_run: bool = False) -> list:
    """Yedek modelin JSON biçiminde döndürdüğü için bozuk giden cevapları
    ({"cevap": "..."}) siler ve düz metin hâliyle yeniden yazar."""
    from services import instagram
    from services.content import unwrap_text
    me = instagram.account_info()
    uid, my_name = str(me.get("user_id")), me.get("username", "")
    since = datetime.now(timezone.utc) - timedelta(days=LOOKBACK_DAYS)
    media = instagram._api("GET", f"{uid}/media",
                           fields="id,timestamp,comments_count",
                           limit=80).get("data", [])
    out = []
    for m in media:
        ts = datetime.strptime(m["timestamp"], "%Y-%m-%dT%H:%M:%S%z")
        if ts < since or not m.get("comments_count"):
            continue
        cs = _all_comments(instagram, m["id"],
                           "id,text,username,parent_id,"
                           "replies{id,username,text}")
        mine = []
        for c in cs:
            if c.get("username") == my_name:
                mine.append((c, c.get("parent_id")))
            for r in (c.get("replies") or {}).get("data", []):
                if r.get("username") == my_name:
                    mine.append((r, c["id"]))
        seen = set()
        for r, parent in mine:
            if r["id"] in seen:
                continue
            seen.add(r["id"])
            t = r.get("text") or ""
            if not (t.lstrip().startswith(("{", "```")) or '"cevap"' in t
                    or "NOT_A_NAME" in t):
                continue
            if not parent:
                try:
                    parent = instagram._api("GET", r["id"],
                                            fields="parent_id").get("parent_id")
                except Exception:
                    parent = None
            fixed = unwrap_text(t)
            out.append({"old": t[:120], "new": fixed, "parent": parent})
            if dry_run:
                continue
            try:
                instagram._api("DELETE", r["id"])
            except Exception as e:
                log.warning(f"Bozuk cevap silinemedi: {e}")
                continue
            if parent and fixed and "NOT_A_NAME" not in fixed \
                    and fixed != "SKIP":
                instagram._api("POST", f"{parent}/replies",
                               message=fixed[:1000])
            log.info(f"🛠️ Bozuk cevap düzeltildi: {r['id']}")
    return out


def nightly_audit(days: int = 2) -> dict:
    """Her gece: burç yazıp DM almayanlara DM'i tamamlar, isim sanılmaması
    gereken yorumlara giden kartları ve cevapsız yorumları Telegram'a
    raporlar. Instagram aynı yoruma ikinci özel mesaja izin vermediği için
    daha önce DM almış kimseye tekrar gitmez."""
    rows = [c for c in overview(days) if not c["mine"]]
    wrong = [c for c in rows if c.get("dm") and not _sign_in(c["text"])
             and not _looks_like_name(c["text"])]
    unreplied = [c for c in rows if not c.get("my_reply")]
    missing = [c for c in rows if _sign_in(c["text"]) and not c.get("dm")]
    sent = []
    if missing:
        try:
            sent = [x for x in resend_missed_dms(days=days) if x.get("dm")]
        except Exception as e:
            log.warning(f"Eksik DM'ler tamamlanamadı: {e}")
    res = {"comments": len(rows), "dm": sum(1 for c in rows if c.get("dm")),
           "missing": len(missing), "fixed": len(sent),
           "wrong": [c["text"][:40] for c in wrong],
           "unreplied": len(unreplied)}
    ok = not wrong and len(sent) == len(missing)
    lines = [f"💬 <b>Gece yorum denetimi</b> (son {days * 24} saat) — "
             + ("sorun yok ✅" if ok else "kontrol gerekli ⚠️"),
             f"Yorum: {res['comments']} · DM giden: {res['dm']} · "
             f"cevapsız: {res['unreplied']}"]
    if missing:
        lines.append(f"Burç yazıp DM almayan: {len(missing)}, tamamlanan: "
                     f"{len(sent)} (kalanlar büyük ihtimalle zaten DM almış)")
    if wrong:
        lines.append("Yanlış kart gitmiş olabilir: "
                     + ", ".join(f"“{t}”" for t in res["wrong"][:5]))
    try:
        from telegram_bot import send as tg_send
        tg_send("\n".join(lines))
    except Exception:
        pass
    log.info(f"💬 Gece yorum denetimi: {res}")
    return res
