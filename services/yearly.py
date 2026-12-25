"""
2027 Burç Yorumları serisi
──────────────────────────
Her burç için yıllık yorum videosu. Astrolog (HeyGen) videonun TAMAMINI
anlatır; stok video yoktur. Ekranda üstte "2027 · KOÇ ♈", altta bölüm
başlığı ve kısa özet yazar. Kırmızı-altın yılbaşı kapağı.

Akış: LLM metni → bölüm bölüm seslendirme → tek ses dosyası → tek HeyGen
klibi → üstüne yazılar → kapak ilk kare → YouTube + Instagram.

Takvim: YEARLY_START (varsayılan 2026-12-23) itibarıyla her gün
YEARLY_TIMES'ta (19:15 ve 21:30) sıradaki burç; önizleme/onay için /api/yearly/*.
"""

import os
import re
import json
import math
import random
import logging
import subprocess
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from services.content import call_llm_with_fallback, parse_llm_json
from services.tr_locale import tr_upper, tr_lower, now_local

log = logging.getLogger(__name__)

YEAR = int(os.environ.get("YEARLY_YEAR", "2027"))
OUTPUT_DIR = Path(os.environ.get("OUTPUT_DIR", "output"))
ORDER = ["koc", "boga", "ikizler", "yengec", "aslan", "basak",
         "terazi", "akrep", "yay", "oglak", "kova", "balik"]
DEFAULT_LOOK = "5c46448e5a82efacbe4b47aea64dffa2"  # geniş kadraj, masada oturan
W, H = 1080, 1920
RED, DARK, GOLD = (122, 14, 22), (40, 4, 10), (236, 196, 92)


def _data_dir() -> Path:
    d = Path(os.environ.get("DATA_DIR", "data")) / "yearly"
    d.mkdir(parents=True, exist_ok=True)
    return d


def look_id() -> str:
    return os.environ.get("YEARLY_LOOK", DEFAULT_LOOK)


def look_image() -> str:
    """Kapak için astrolog görseli (presenter_looks adayı)."""
    p = Path(os.environ.get("DATA_DIR", "data")) / "presenter_looks" / \
        os.environ.get("YEARLY_LOOK_IMAGE", "genis2.png")
    return str(p) if p.exists() else ""


# ── Metin ────────────────────────────────────────────────────────────

def _prompt(sign: dict) -> str:
    return f"""Sen sıcak, esprili ve güven veren bir Türk astroloğusun. {YEAR}
yılı için {sign['name']} burcunun YILLIK yorumunu, YouTube Shorts/Instagram
Reels videosunda kameraya konuşur gibi yaz ("sen" diliyle, akıcı, heyecan
veren, umut dolu; korkutma, kesin vaat yok). Burç: {sign['name']}
{sign['symbol']} ({sign['dates']}), element: {sign['element']}, yönetici:
{sign['ruler']}, özellikler: {sign['traits']}.

Video yaklaşık 40 saniye olacak. Bölümler (sırayla): giriş (merak
uyandıran tek kısa cümle), aşk, para ve kariyer, en şanslı dönem (yılın
hangi ayları). Her bölümün narration'ı TEK kısa cümle; TÜM
narration toplamı EN FAZLA 65 KELİME. Gezegen geçişlerini genel ve doğru ifadelerle kullan,
tarih uydurma. SAĞLIK, hastalık, beden ve tedavi konusuna HİÇ girme. Para
bölümünde yatırım, borç, kredi ya da alım satım tavsiyesi verme; yalnızca
genel bir kariyer ve bereket yorumu yap. TÜRKÇE İMLA: "de/da", "ki", "mi" ayrı. Sayıları yazıyla yaz.

Sadece JSON:
{{
  "title": "{sign['name']} Burcu {YEAR} Yorumu + merak uyandıran 2-4 kelime (emoji en fazla 1)",
  "segments": [
    {{"section": "giris", "label": "", "caption": "", "narration": "..."}},
    {{"section": "ask", "label": "AŞK", "caption": "en fazla 6 kelimelik özet", "narration": "..."}},
    {{"section": "para", "label": "PARA & KARİYER", "caption": "...", "narration": "..."}},
    {{"section": "sans", "label": "ŞANSLI DÖNEM", "caption": "...", "narration": "..."}}
  ],
  "caption": "Instagram/YouTube açıklaması (2-3 cümle, sonunda 'Burcunu yorumlara yaz, {YEAR} yorumunu arkadaşına gönder' çağrısı)",
  "hashtags": ["#{sign['name'].lower()}burcu", "#{YEAR}burcyorumlari", "... toplam 12-16 etiket"]
}}"""


TEASER = "tanitim"


def _teaser_content() -> dict:
    start = os.environ.get("YEARLY_START_TEXT", "23 Aralık")
    sign = {"name": "Tüm Burçlar", "symbol": "✨", "dates": f"{start}'ta başlıyor"}
    segs = [
        {"section": "giris", "label": "", "caption": "",
         "narration": f"{YEAR} burç yorumları başlıyor! Yeni yılda seni neler "
                      f"bekliyor, merak ediyor musun?"},
        {"section": "plan", "label": "HER AKŞAM BİR BURÇ",
         "caption": f"{start}'tan itibaren saat 19.15'te",
         "narration": f"{start}'tan itibaren her akşam bir burcun {YEAR} "
                      f"yılını anlatıyorum: aşk, para ve en şanslı "
                      f"dönemler."},
        {"section": "sira", "label": "KOÇ'TAN BALIK'A",
         "caption": "On iki burç, on iki özel yorum",
         "narration": "Koç'tan başlayıp Balık'a kadar on iki burcun hepsi "
                      "sırayla geliyor."},
        {"section": "kapanis", "label": "", "caption": "",
         "narration": "Burcunu yorumlara yaz, takipte kal ve kendi yorumunu "
                      "sakın kaçırma!"},
    ]
    return {"sign_key": TEASER, "sign": sign,
            "title": f"{YEAR} Burç Yorumları Başlıyor! ✨",
            "segments": segs,
            "caption": (f"{YEAR} burç yorumları {start}'tan itibaren her akşam "
                        f"19.15'te burada! Koç'tan Balık'a her burç için aşk, "
                        f"para ve şanslı dönemler. Burcunu yorumlara "
                        f"yaz, arkadaşını etiketle!"),
            "hashtags": ["#burç", f"#{YEAR}burcyorumlari", "#burcyorumlari",
                         "#astroloji", "#yılbaşı", f"#{YEAR}", "#burçlar",
                         "#günlükburç", "#keşfet", "#reels"],
            "provider": "sabit"}


GENERAL = "genel"


def _general_content() -> dict:
    """Tüm burçları kapsayan tek video: 2027 burç sıralaması (12'den 1'e).
    İzleyici kendi burcunu görmek için sonuna kadar izler."""
    from zodiac import get_sign
    start = os.environ.get("YEARLY_START_TEXT", "23 Aralık")
    names = {k: get_sign(k)["name"] for k in ORDER}
    prompt = f"""Sen sıcak, esprili bir Türk astroloğusun. {YEAR} yılı için 12
burcu "yılı en parlak geçecek burçlar" sıralamasına koy (12. sıradan 1.
sıraya). Her burç için kameraya konuşur gibi EN FAZLA 9 kelimelik tek,
pozitif cümle yaz (sonlarda olanlar bile umutlu olsun: "yavaş başlar ama
güçlü biter" gibi; korkutma yok, kesin vaat yok; "sevgilim", "canım" gibi
hitaplar kullanma). Her burç listede TAM BİR KEZ geçsin. Gezegenleri genel ifadeyle
kullan, tarih uydurma. Burç anahtarları: {json.dumps(names, ensure_ascii=False)}
TÜRKÇE İMLA doğru olsun. Sayıları yazıyla yaz.
Sadece JSON:
{{"ranking": [{{"sign": "anahtar", "caption": "en fazla 5 kelime", "narration": "..."}}, ... 12 öğe, ilk öğe 12. sıra, son öğe 1. sıra],
 "caption": "2-3 cümlelik açıklama, sonunda 'Burcun kaçıncı sırada? Yorumlara yaz!'",
 "hashtags": ["#{YEAR}burcyorumlari", "... toplam 12-16 etiket"]}}"""
    rank, data, provider = [], {}, ""
    for attempt in range(4):
        try:
            raw, provider = call_llm_with_fallback(prompt, max_tokens=2000)
            data = parse_llm_json(raw)
        except Exception as e:
            log.warning(f"Sıralama metni okunamadı ({attempt + 1}): {e}")
            continue
        rank = [r for r in data.get("ranking", []) if r.get("sign") in names]
        if sorted(r["sign"] for r in rank) == sorted(ORDER):
            break
        log.warning(f"Sıralama eksik/tekrarlı geldi ({attempt + 1}), "
                    f"yeniden deneniyor")
    else:
        raise RuntimeError("Sıralama 12 burcu tam içermiyor")
    words = ["Birinci", "İkinci", "Üçüncü", "Dördüncü", "Beşinci", "Altıncı",
             "Yedinci", "Sekizinci", "Dokuzuncu", "Onuncu", "On birinci",
             "On ikinci"]
    try:
        from services.tr_spell import fix_turkish
        fixed = fix_turkish([r["narration"] for r in rank])
        for r, t in zip(rank, fixed):
            r["narration"] = t or r["narration"]
    except Exception as e:
        log.warning(f"İmla kontrolü atlandı: {e}")
    segs = [{"section": "giris", "label": "", "caption": "",
             "narration": f"{YEAR}'de yılı en parlak geçecek burçlar! "
                          f"Bakalım senin burcun kaçıncı sırada?"}]
    for i, r in enumerate(rank):
        n = 12 - i
        sg = get_sign(r["sign"])
        segs.append({"section": r["sign"],
                     "label": f"{n}. {tr_upper(sg['name'])} {sg['symbol']}",
                     "caption": r.get("caption", ""),
                     "narration": f"{words[n - 1]} sırada {sg['name']}! "
                                  f"{r['narration']}"})
    segs.append({"section": "kapanis", "label": "", "caption": "",
                 "narration": f"Burcun kaçıncı sırada? Yorumlara yaz! "
                              f"{start}'tan itibaren her akşam bir burcun "
                              f"detaylı {YEAR} yorumu burada."})
    sign = {"name": "Tüm Burçlar", "symbol": "✨",
            "dates": f"Detaylı yorumlar {start}'ta", "band": f"{YEAR} SIRALAMASI",
            "head": f"✨ {YEAR} BURÇ SIRALAMASI"}
    return {"sign_key": GENERAL, "sign": sign,
            "title": f"{YEAR}'de Yılı En Parlak Geçecek Burçlar ✨ 12'den 1'e",
            "segments": segs, "caption": _digits(data.get("caption", "")),
            "hashtags": data.get("hashtags", []), "provider": provider}


def _digits(text: str) -> str:
    """Seslendirme için yazıyla yazılan yılı açıklama/başlıkta rakama çevirir."""
    import re
    return re.sub(r"(?i)iki\s+bin\s+yirmi\s+yedi", str(YEAR), text or "")


# Yapay zekâ sunucusu sağlık konusunda konuşmaz (YouTube: hassas konularda
# uzman gibi konuşan yapay zekâ kişileri). "sağlıklı/sağlam" serbesttir.
_HEALTH = re.compile(r"sağlık(?!lı)|sağlığ|hastal|hastane|tedavi|doktor|"
                     r"\bilaç|\bilac|şifa")


def mentions_health(*texts) -> bool:
    return any(_HEALTH.search(tr_lower(t or "")) for t in texts)


def _segment_has_health(s: dict) -> bool:
    return s.get("section") == "saglik" or mentions_health(
        s.get("label"), s.get("caption"), s.get("narration"))


def _has_health(content: dict) -> bool:
    return (mentions_health(content.get("title"), content.get("caption"),
                            *content.get("hashtags", []))
            or any(_segment_has_health(s)
                   for s in content.get("segments", [])))


def _series_titles(skip: str) -> list:
    """Serinin üretilmiş diğer videolarının başlıkları."""
    out = []
    for k in ORDER:
        if k == skip:
            continue
        try:
            out.append(json.loads((_data_dir() / k / "meta.json")
                                  .read_text(encoding="utf-8"))["title"])
        except Exception:
            continue
    return out


def build_content(sign_key: str) -> dict:
    if sign_key == TEASER:
        return _teaser_content()
    if sign_key == GENERAL:
        return _general_content()
    from zodiac import get_sign
    from services.content import unwrap_text  # noqa: F401 (JSON zaten)
    sign = get_sign(sign_key)
    # Kısa video (~40 sn) = düşük HeyGen maliyeti: uzun gelirse yeniden iste
    limit = int(os.environ.get("YEARLY_MAX_WORDS", "80"))
    from services import title_guard
    others = _series_titles(sign_key)
    prompt = _prompt(sign) + title_guard.prompt_block(others)
    for _ in range(4):
        raw, provider = call_llm_with_fallback(prompt, max_tokens=1800)
        data = parse_llm_json(raw)
        segs = [s for s in data.get("segments", []) if s.get("narration")]
        words = sum(len(s["narration"].split()) for s in segs)
        health = _has_health(dict(data, segments=segs))
        repeat = title_guard.closest(data.get("title", ""), others)[0] \
            >= title_guard.THRESHOLD
        if len(segs) >= 4 and words <= limit and not health and not repeat:
            break
        log.warning(f"2027 {sign_key} metni uygun değil ({len(segs)} bölüm, "
                    f"{words} kelime, sağlık={health}, başlık tekrarı="
                    f"{repeat}), tekrar")
    # Denemeler bittiyse sağlık geçen parçalar yine de yayına girmez
    segs = [s for s in segs if not _segment_has_health(s)]
    if mentions_health(data.get("caption")):
        data["caption"] = (f"{sign['name']} burcu {YEAR} yorumu. Burcunu "
                           f"yorumlara yaz, arkadaşına gönder!")
    if mentions_health(data.get("title")):
        data["title"] = ""
    data["hashtags"] = [h for h in data.get("hashtags", [])
                        if not mentions_health(h)]
    if len(segs) < 4:
        raise RuntimeError("Yıllık yorum metni eksik geldi")
    try:
        from services.tr_spell import fix_turkish
        fixed = fix_turkish([s["narration"] for s in segs])
        for s, t in zip(segs, fixed):
            s["narration"] = t or s["narration"]
    except Exception as e:
        log.warning(f"İmla kontrolü atlandı: {e}")
    outro = (f"{sign['name']}, {YEAR} senin yılın olsun! Bu videoyu bir "
             f"{sign['name']} arkadaşına gönder.")
    segs.append({"section": "kapanis", "label": "", "caption": "",
                 "narration": outro})
    title = _digits((data.get("title") or f"{sign['name']} Burcu {YEAR} Yorumu").strip())
    if str(YEAR) not in title:
        title = f"{sign['name']} Burcu {YEAR} Yorumu ✨"
    return {"sign_key": sign_key, "sign": sign, "title": title,
            "segments": segs, "caption": _digits(data.get("caption", "")),
            "hashtags": data.get("hashtags", []), "provider": provider}


# ── Ses + astrolog klibi ─────────────────────────────────────────────

def _voice_config() -> dict:
    try:
        import channel_registry
        ch = channel_registry.get_channel("burc") or {}
    except Exception:
        ch = {}
    return {"voice_id": ch.get("voice_id"),
            "stability": float(os.environ.get("YEARLY_STABILITY", "0.38")),
            "style": float(os.environ.get("YEARLY_STYLE", "0.5")),
            "speed": float(os.environ.get("YEARLY_SPEED", "1.0"))}


def _duration(path: str) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                        "format=duration", "-of", "csv=p=0", path],
                       capture_output=True, text=True, timeout=60)
    return float(r.stdout.strip() or 0)


def make_audio(segments: list, prefix: str) -> tuple:
    """Bölümleri seslendirir, aralarına kısa nefes boşluğu koyup tek mp3
    yapar. (yol, [(başlangıç, bitiş), ...]) döner."""
    from services.tts import generate_tts
    vc = _voice_config()
    parts, times, t = [], [], 0.0
    gap = 0.25
    for i, s in enumerate(segments):
        p = f"{prefix}_s{i}.mp3"
        generate_tts(s["narration"], p, voice_config=vc)
        d = _duration(p)
        parts.append(p)
        times.append((t, t + d))
        t += d + gap
    lst = f"{prefix}_list.txt"
    silence = f"{prefix}_gap.mp3"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                    "anullsrc=r=44100:cl=mono", "-t", str(gap), "-q:a", "4",
                    silence], check=True, timeout=60)
    with open(lst, "w") as f:
        for p in parts:
            f.write(f"file '{os.path.abspath(p)}'\nfile '{os.path.abspath(silence)}'\n")
    full = f"{prefix}_full.mp3"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe",
                    "0", "-i", lst, "-ar", "44100", "-ac", "1", "-b:a",
                    "128k", full], check=True, timeout=120)
    for p in parts + [silence, lst]:
        try:
            os.remove(p)
        except OSError:
            pass
    return full, times


def make_presenter_clip(audio: str, title: str, dst: str) -> str:
    from services import presenter
    vid = presenter.start_clip(audio, title[:90], avatar=look_id())
    return presenter.fetch_clip(vid, dst)


# ── Görseller ────────────────────────────────────────────────────────

def _font(size):
    from services.video import _get_font
    return _get_font(size)


def _tw(d, text, f):
    from services.emoji_text import text_width
    return text_width(d, text, f)


def _draw(img, d, xy, text, f, fill):
    from services.emoji_text import draw_text
    draw_text(img, d, xy, text, f, fill)


def _red_bg() -> Image.Image:
    img = Image.new("RGB", (W, H))
    px = img.load()
    for y in range(H):
        for x in range(W):
            dd = min(1.0, math.hypot(x - W / 2, y - H * 0.55) / (H * 0.7))
            px[x, y] = tuple(int(RED[i] * (1 - dd) + DARK[i] * dd)
                             for i in range(3))
    d = ImageDraw.Draw(img, "RGBA")
    rnd = random.Random(7)
    for _ in range(160):
        x, y, r = rnd.randint(0, W), rnd.randint(0, H), rnd.choice([1, 2, 2, 3])
        d.ellipse([x - r, y - r, x + r, y + r],
                  fill=(255, 220, 150, rnd.randint(80, 220)))
    return img


def _ornaments(img: Image.Image) -> None:
    """Köşelerde ipe asılı altın yılbaşı topları."""
    d = ImageDraw.Draw(img, "RGBA")
    for x, ln, r in ((90, 430, 56), (185, 290, 40), (W - 90, 430, 56),
                     (W - 185, 290, 40)):
        d.line([(x, 0), (x, ln)], fill=GOLD + (220,), width=3)
        cy = ln + r
        for k in range(r, 0, -2):
            c = tuple(min(255, int(GOLD[i] * (0.55 + 0.45 * (1 - k / r)))) for i in range(3))
            d.ellipse([x - k, cy - k, x + k, cy + k], fill=c + (255,))
        d.ellipse([x - r // 3, cy - r // 2, x, cy - r // 6],
                  fill=(255, 245, 210, 160))
        d.rectangle([x - 10, ln - 6, x + 10, ln + 6], fill=GOLD + (255,))


def _wheel(img: Image.Image, cx: int, cy: int, R: int) -> None:
    """Parlayan altın burç çarkı."""
    glow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    g = ImageDraw.Draw(glow)
    g.ellipse([cx - R - 40, cy - R - 40, cx + R + 40, cy + R + 40],
              fill=(255, 170, 60, 110))
    glow = glow.filter(ImageFilter.GaussianBlur(50))
    img.paste(glow, (0, 0), glow)
    d = ImageDraw.Draw(img, "RGBA")
    d.ellipse([cx - R, cy - R, cx + R, cy + R], outline=GOLD + (255,), width=8)
    d.ellipse([cx - R + 70, cy - R + 70, cx + R - 70, cy + R - 70],
              outline=GOLD + (200,), width=3)
    f = _font(58)
    syms = "♈♉♊♋♌♍♎♏♐♑♒♓"
    for i, s in enumerate(syms):
        a = math.radians(-90 + i * 30 + 15)
        x = cx + (R - 36) * math.cos(a)
        y = cy + (R - 36) * math.sin(a)
        _draw(img, d, (int(x - 22), int(y - 34)), s, f, GOLD + (255,))
        a2 = math.radians(-90 + i * 30)
        d.line([(cx + (R - 70) * math.cos(a2), cy + (R - 70) * math.sin(a2)),
                (cx + R * math.cos(a2), cy + R * math.sin(a2))],
               fill=GOLD + (180,), width=3)


def _cutout(path: str) -> Image.Image:
    """Astrolog görselini yuvarlak çerçeveye kırpar (yüz ve gövde üstü)."""
    im = Image.open(path).convert("RGB")
    w, h = im.size
    # Boydan kadraj: yüz ve omuzlar dar bir kareye alınır
    # Kırpma oranları görünüme göre ayarlanabilir (masa görünümü: yüz
    # görselin üst-orta kısmında)
    side = int(min(w, h) * float(os.environ.get("YEARLY_CUT_SIDE", "0.6")))
    top = int(h * float(os.environ.get("YEARLY_CUT_TOP", "0.10")))
    cx = int(w * float(os.environ.get("YEARLY_CUT_CX", "0.5")))
    cx = max(side // 2, min(w - side // 2, cx))
    im = im.crop((cx - side // 2, top, cx + side // 2, top + side))
    return im


def make_cover(sign: dict, dst: str, frame: str = "") -> str:
    """Kırmızı-altın 2027 kapağı: üstte dev yıl, ortada burç çarkı içinde
    astrolog, altta burç adı."""
    img = _red_bg()
    _ornaments(img)
    d = ImageDraw.Draw(img, "RGBA")
    f1 = _font(56)
    t1 = "BURÇ YORUMLARI"
    _draw(img, d, ((W - _tw(d, t1, f1)) // 2, 210), t1, f1, (255, 235, 200, 255))
    f2 = _font(250)
    t2 = str(YEAR)
    _draw(img, d, ((W - _tw(d, t2, f2)) // 2, 270), t2, f2, GOLD + (255,))
    cx, cy, R = W // 2, 1040, 380
    _wheel(img, cx, cy, R)
    src = frame or look_image()
    if src and os.path.exists(src):
        face = _cutout(src).resize((2 * (R - 80), 2 * (R - 80)))
        mask = Image.new("L", face.size, 0)
        ImageDraw.Draw(mask).ellipse([0, 0, face.size[0], face.size[1]], fill=255)
        img.paste(face, (cx - R + 80, cy - R + 80), mask)
    # Burç adı bandı
    name = sign.get("band") or (
        f"{sign['symbol']} {tr_upper(sign['name'])} BURCU"
        if sign.get("name") != "Tüm Burçlar" else "HER AKŞAM BİR BURÇ")
    fs = 92
    f3 = _font(fs)
    while _tw(d, name, f3) > W - 180 and fs > 56:
        fs -= 4
        f3 = _font(fs)
    nw = _tw(d, name, f3)
    d.rounded_rectangle([(W - nw) // 2 - 50, 1480, (W + nw) // 2 + 50, 1610],
                        radius=30, fill=(60, 6, 14, 235), outline=GOLD + (255,),
                        width=5)
    _draw(img, d, ((W - nw) // 2, 1545 - fs // 2), name, f3,
          (255, 245, 225, 255))
    f4 = _font(48)
    t4 = f"{sign['dates']}".upper() if sign.get("name") == "Tüm Burçlar" \
        else f"{sign['dates']}"
    _draw(img, d, ((W - _tw(d, t4, f4)) // 2, 1640), t4, f4, GOLD + (255,))
    Path(dst).parent.mkdir(parents=True, exist_ok=True)
    img.save(dst, "JPEG", quality=92)
    return dst


def _overlay_layers(sign: dict, segments: list) -> list:
    """Her bölüm için RGBA katman (üst başlık + alt bölüm kartı)."""
    from services.video import _wrap_lines
    layers = []
    head = sign.get("head") or (
        f"✨ {YEAR} · {tr_upper(sign['name'])} {sign['symbol']}"
        if sign.get("name") != "Tüm Burçlar"
        else f"✨ {YEAR} BURÇ YORUMLARI")
    for s in segments:
        L = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        d = ImageDraw.Draw(L)
        fh = _font(60)
        hw = _tw(d, head, fh)
        d.rounded_rectangle([(W - hw) // 2 - 40, 120, (W + hw) // 2 + 40, 228],
                            radius=34, fill=(60, 6, 14, 225),
                            outline=GOLD + (255,), width=4)
        _draw(L, d, ((W - hw) // 2, 138), head, fh, GOLD + (255,))
        if s.get("label"):
            fl = _font(58)
            lab = s["label"]
            lw = _tw(d, lab, fl)
            y0 = int(H * 0.70)
            d.rounded_rectangle([(W - lw) // 2 - 36, y0, (W + lw) // 2 + 36,
                                 y0 + 96], radius=28, fill=GOLD + (245,))
            _draw(L, d, ((W - lw) // 2, y0 + 16), lab, fl, (40, 6, 10, 255))
            cap = s.get("caption") or ""
            if cap:
                fc = _font(54)
                lines = _wrap_lines(d, cap, fc, W - 160)[:2]
                y = y0 + 120
                box_h = 70 * len(lines) + 30
                d.rounded_rectangle([60, y, W - 60, y + box_h], radius=26,
                                    fill=(20, 4, 8, 200))
                y += 16
                for ln in lines:
                    _draw(L, d, ((W - _tw(d, ln, fc)) // 2, y), ln, fc,
                          (255, 255, 255, 255))
                    y += 70
        layers.append(np.asarray(L).astype(np.float32) / 255.0)
    return layers


def _still_frames(path: str, duration: float):
    """Astrolog fotoğrafından yavaş yakınlaşan (Ken Burns) kare üretici +
    süzülen altın ışıltılar."""
    base = Image.open(path).convert("RGB")
    bw, bh = base.size
    s0 = max(W / bw, H / bh)
    base = base.resize((max(W, round(bw * s0 * 1.15)),
                        max(H, round(bh * s0 * 1.15))), Image.LANCZOS)
    BW, BH = base.size
    arr = np.asarray(base)
    rnd = random.Random(11)
    dots = [(rnd.uniform(0, W), rnd.uniform(0, H), rnd.uniform(2, 5),
             rnd.uniform(0, 6.28), rnd.uniform(15, 45)) for _ in range(45)]

    def frame(t):
        z = 1.0 + 0.15 * min(1.0, t / max(duration, 1))
        cw, ch = int(BW / z), int(BH / z)
        x0 = (BW - cw) // 2
        y0 = int((BH - ch) * 0.25)       # yüze doğru (üst kısım)
        crop = arr[y0:y0 + ch, x0:x0 + cw]
        img = Image.fromarray(crop).resize((W, H), Image.BILINEAR)
        d = ImageDraw.Draw(img, "RGBA")
        for x, y, r, ph, sp in dots:
            yy = (y - sp * t) % H
            a = int(120 + 120 * math.sin(ph + t * 2.2))
            d.ellipse([x - r, yy - r, x + r, yy + r], fill=(255, 215, 120, max(0, a)))
        return np.asarray(img)
    return frame


IDLE_MOTION = ("She sits at the table listening warmly with a gentle smile, "
               "mouth closed, not speaking. Natural breathing, blinking, "
               "small relaxed head nods and tilts, slight hand movements on "
               "the table, as if enjoying the conversation.")


def _video_ok(path: str) -> bool:
    """Dosya baştan sona çözülebiliyor mu (yarım kalmış kopyaları yakalar)."""
    try:
        r = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-f", "null",
                            "-"], capture_output=True, text=True, timeout=180)
        return r.returncode == 0 and not r.stderr.strip() \
            and _duration(path) > 1.0
    except Exception:
        return False


def _pingpong(src: str, dst: str) -> str:
    """Kesintisiz döngü: klibin son saniyesi başına yumuşakça karıştırılır
    (bellek dostu; ters çevirme yok)."""
    d = _duration(src)
    if d < 3:
        raise RuntimeError("klip çok kısa")
    f = 1.0
    flt = (f"[0:v]split[x][y];[x]trim=start={d - f:.3f},setpts=PTS-STARTPTS[t];"
           f"[y]trim=end={d - f:.3f},setpts=PTS-STARTPTS[b];"
           f"[t][b]xfade=transition=fade:duration={f}:offset=0[v]")
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", src, "-filter_complex",
                    flt, "-map", "[v]", "-an", "-c:v", "libx264", "-preset",
                    "veryfast", "-crf", "24", "-pix_fmt", "yuv420p", dst],
                   check=True, timeout=600)
    return dst


def idle_clip() -> str:
    """Konuşmayan, doğal hareket eden astrolog klibi (sessiz ses ile).
    Görünüm başına bir kez üretilir, tüm videolarda döngüyle kullanılır."""
    import requests
    from services import presenter, heygen
    d = _data_dir()
    d.mkdir(parents=True, exist_ok=True)
    dst = d / f"idle_{look_id()}.mp4"
    if dst.exists() and dst.stat().st_size > 10_000:
        ok = _video_ok(str(dst))
        if ok:
            return str(dst)
        log.warning("Bekleme klibi bozuk, yeniden üretiliyor")
        dst.unlink(missing_ok=True)
    secs = int(os.environ.get("YEARLY_IDLE_SECONDS", "12"))
    silent = str(OUTPUT_DIR / "yearly_idle_silence.mp3")
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                    "anullsrc=r=44100:cl=mono", "-t", str(secs), "-q:a", "4",
                    silent], check=True, timeout=60)
    asset = presenter._upload_audio(silent)
    payload = {"type": "avatar", "avatar_id": look_id(),
               "audio_asset_id": asset, "title": "2027 idle",
               "resolution": "1080p", "aspect_ratio": "9:16",
               "motion_prompt": IDLE_MOTION}
    r = requests.post(f"{heygen.API_BASE}/v3/videos", headers=heygen._headers(),
                      json=payload, timeout=60)
    if r.status_code not in (200, 201, 202):
        raise RuntimeError(f"Bekleme klibi HTTP {r.status_code}: {r.text[:300]}")
    data = r.json()
    dd = data.get("data") or data
    vid = dd.get("video_id") or dd.get("id")
    tmp = str(OUTPUT_DIR / f"idle_{look_id()}.mp4")
    presenter.fetch_clip(vid, tmp)
    pp = tmp.replace(".mp4", "_pp.mp4")
    try:
        _pingpong(tmp, pp)
    except Exception as e:
        log.warning(f"İleri-geri birleştirme yapılamadı: {e}")
        pp = tmp
    import shutil
    shutil.copyfile(pp, str(dst) + ".part")
    os.replace(str(dst) + ".part", dst)
    if not _video_ok(str(dst)):
        dst.unlink(missing_ok=True)
        raise RuntimeError("Bekleme klibi kaydedilemedi (disk?)")
    log.info(f"🎄 Bekleme klibi hazır: {dst}")
    return str(dst)


def _idle_frames(path: str):
    """Bekleme klibinden (ileri+geri birleştirilmiş) döngülü kare üretici."""
    from moviepy.editor import VideoFileClip
    from services.video import _fit_cover
    src = VideoFileClip(path, audio=False)
    src.get_frame(0)            # bozuksa burada hata verir (yedek: fotoğraf)
    dur = max(0.5, src.duration - 0.1)

    def frame(t):
        return _fit_cover(src.get_frame(t % dur))
    return frame, src


def render_hybrid(content: dict, intro_clip: str, audio: str, times: list,
                  out: str) -> str:
    """Girişte konuşan astrolog (HeyGen), sonrası astrolog fotoğrafı +
    ses + bölüm kartları. Maliyet yalnızca giriş saniyeleri kadar."""
    from moviepy.editor import VideoFileClip, VideoClip, AudioFileClip
    from services.video import _fit_cover
    src = VideoFileClip(intro_clip) if intro_clip else None
    aud = AudioFileClip(audio)
    idle_src = None
    try:
        layers = _overlay_layers(content["sign"], content["segments"])
        total = aud.duration
        cut = min(src.duration, times[0][1] + 0.3) if src else 0.0
        try:
            still, idle_src = _idle_frames(idle_clip())
        except Exception as e:
            log.warning(f"Bekleme klibi yok, fotoğraf kullanılıyor: {e}")
            still = _still_frames(look_image(), total)
        fade = 0.4

        def frame(t):
            if src and t < cut:
                fr = _fit_cover(src.get_frame(min(t, src.duration - 0.05)))
            else:
                fr = still(t - cut)
                if src and t < cut + fade:
                    a = (t - cut) / fade
                    pv = _fit_cover(src.get_frame(max(0, cut - 0.06)))
                    fr = (pv * (1 - a) + fr * a).astype(np.uint8)
            fr = fr.astype(np.float32)
            idx = 0
            for i, (a, b) in enumerate(times):
                if t >= a:
                    idx = i
            L = layers[min(idx, len(layers) - 1)]
            rgb, al = L[..., :3] * 255.0, L[..., 3:4]
            return (fr * (1 - al) + rgb * al).astype(np.uint8)

        clip = VideoClip(frame, duration=total).set_audio(aud)
        clip.write_videofile(out, fps=30, codec="libx264", audio_codec="aac",
                             logger=None, threads=4, preset="veryfast",
                             ffmpeg_params=["-crf", "24", "-pix_fmt", "yuv420p",
                                            "-movflags", "+faststart"])
    finally:
        if src:
            src.close()
        if idle_src:
            idle_src.close()
        aud.close()
    return out


def render(content: dict, clip_path: str, times: list, out: str) -> str:
    from moviepy.editor import VideoFileClip, VideoClip
    from services.video import _fit_cover
    src = VideoFileClip(clip_path)
    try:
        layers = _overlay_layers(content["sign"], content["segments"])
        last = max(0.0, src.duration - 0.05)

        def frame(t):
            fr = _fit_cover(src.get_frame(min(t, last))).astype(np.float32)
            idx = 0
            for i, (a, b) in enumerate(times):
                if t >= a:
                    idx = i
            L = layers[min(idx, len(layers) - 1)]
            rgb, al = L[..., :3] * 255.0, L[..., 3:4]
            return (fr * (1 - al) + rgb * al).astype(np.uint8)

        clip = VideoClip(frame, duration=src.duration).set_audio(src.audio)
        clip.write_videofile(out, fps=30, codec="libx264", audio_codec="aac",
                             logger=None, threads=4, preset="veryfast",
                             ffmpeg_params=["-crf", "24", "-pix_fmt", "yuv420p",
                                            "-movflags", "+faststart"])
    finally:
        src.close()
    return out


# ── Üretim / yayın ───────────────────────────────────────────────────

def produce(sign_key: str) -> dict:
    """Videoyu üretir ve DATA_DIR/yearly/<burç>/ altına kaydeder
    (yayınlamaz). Telegram'a önizleme gönderir."""
    import shutil
    content = build_content(sign_key)
    stamp = now_local().strftime("%Y%m%d_%H%M%S")
    prefix = str(OUTPUT_DIR / f"yearly_{sign_key}_{stamp}")
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    audio, times = make_audio(content["segments"], prefix)
    out = f"{prefix}.mp4"
    if os.environ.get("YEARLY_MODE", "full") == "full":
        clip = make_presenter_clip(audio, content["title"],
                                   f"{prefix}_presenter.mp4")
        render(content, clip, times, out)
    else:
        # Yalnızca giriş cümlesi konuşan astrolog (HeyGen maliyeti düşük)
        intro_audio = f"{prefix}_intro.mp3"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", audio, "-t",
                        f"{times[0][1] + 0.3:.2f}", intro_audio],
                       check=True, timeout=60)
        clip = make_presenter_clip(intro_audio, content["title"],
                                   f"{prefix}_presenter.mp4")
        render_hybrid(content, clip, audio, times, out)
        try:
            os.remove(intro_audio)
        except OSError:
            pass
    cover = make_cover(content["sign"], f"{prefix}_cover.jpg")
    try:
        from services.ig_reels import prepend_cover
        prepend_cover(out, cover)
    except Exception as e:
        log.warning(f"Kapak ilk kareye eklenemedi: {e}")
    d = _data_dir() / sign_key
    d.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(out, d / "video.mp4")
    shutil.copyfile(cover, d / "cover.jpg")
    meta = {k: content[k] for k in ("title", "caption", "hashtags",
                                     "sign_key")}
    meta["segments"] = content["segments"]
    (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False),
                                 encoding="utf-8")
    for p in (audio, clip):
        try:
            os.remove(p)
        except OSError:
            pass
    try:
        from telegram_bot import send_video
        send_video(out, f"👀 2027 önizleme: {content['title']}")
    except Exception as e:
        log.warning(f"Telegram önizleme gönderilemedi: {e}")
    log.info(f"🎄 2027 yorumu hazır: {sign_key}")
    return {"sign": sign_key, "title": content["title"], "video": out,
            "cover": cover}


def publish(sign_key: str) -> dict:
    """Kayıtlı videoyu YouTube + Instagram'da yayınlar."""
    import shutil
    from services import instagram
    from services.ig_content import _upload_youtube
    d = _data_dir() / sign_key
    meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    meta["title"], meta["caption"] = _digits(meta["title"]), _digits(meta["caption"])
    stamp = now_local().strftime("%Y%m%d_%H%M%S")
    out = str(OUTPUT_DIR / f"yearly_pub_{sign_key}_{stamp}.mp4")
    cover = out.replace(".mp4", "_cover.jpg")
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(d / "video.mp4", out)
    shutil.copyfile(d / "cover.jpg", cover)
    data = {"title": meta["title"], "caption": meta["caption"],
            "hashtags": meta["hashtags"]}
    yt = _upload_youtube(out, data, thumbnail_path=cover)
    cap = instagram.build_caption(meta["title"], meta["caption"],
                                  meta["hashtags"], youtube_url=yt or None)
    item = instagram.enqueue("ig", f"yearly_{sign_key}", out, cap,
                             cover_path=cover)
    instagram.process_queue()
    st = _state()
    st.setdefault("published", {})[sign_key] = {"at": stamp, "youtube": yt}
    _save_state(st)
    log.info(f"🎄 2027 yorumu yayında: {sign_key} | {yt}")
    return {"sign": sign_key, "youtube": yt, "queue_id": item["id"]}


def _state() -> dict:
    try:
        return json.loads((_data_dir() / "state.json").read_text())
    except Exception:
        return {}


def _save_state(st: dict) -> None:
    (_data_dir() / "state.json").write_text(json.dumps(st, ensure_ascii=False))


def status() -> dict:
    st = _state()
    out = {"approved": st.get("approved", False), "published": st.get("published", {}),
           "ready": [k for k in ORDER if (_data_dir() / k / "video.mp4").exists()]}
    return out


def _stale(sign_key: str) -> bool:
    """Eski metinle (sağlık bölümlü) hazırlanmış video yayınlanmaz."""
    try:
        return _has_health(json.loads((_data_dir() / sign_key / "meta.json")
                                      .read_text(encoding="utf-8")))
    except Exception:
        return False


def daily_job() -> None:
    """Onaylandıysa (state.approved) sıradaki yayınlanmamış burcu üretip
    yayınlar. Her gün YEARLY_TIME'da, YEARLY_START'tan itibaren."""
    st = _state()
    if not st.get("approved"):
        return
    start = os.environ.get("YEARLY_START", "2026-12-23")
    if now_local().strftime("%Y-%m-%d") < start:
        return
    pub = st.get("published", {})
    nxt = next((k for k in ORDER if k not in pub), None)
    if not nxt:
        return
    try:
        if not (_data_dir() / nxt / "video.mp4").exists() or _stale(nxt):
            produce(nxt)
        publish(nxt)
    except Exception as e:
        log.exception("2027 yorumu yayınlanamadı")
        try:
            from telegram_bot import send as tg_send
            tg_send(f"⚠️ 2027 {nxt} yorumu yayınlanamadı: {str(e)[:200]}")
        except Exception:
            pass
