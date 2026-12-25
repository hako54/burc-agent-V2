"""
Başlık tekrarı koruması
───────────────────────
Aynı ya da çok benzer başlık aynı kanalda tekrar yayınlanmasın diye son
başlıklarla karşılaştırır. Karşılaştırmada burç adı, sembol, emoji, tarih,
etiket ve dolgu kelimeler yok sayılır: "Yay ♐ Beklemediğin Bir Teklif" ile
"Yengeç ♋ Beklemediğin Bir Teklif" aynı başlık kabul edilir.
"""

import re

from services.tr_locale import tr_lower
from zodiac import ZODIAC_SIGNS

# Kanal tipi → karşılaştırılacak son başlık sayısı (listede olmayan tip kapalı)
WINDOW = {"zodiac": 60, "soz": 120}
MAX_TRIES = 3
THRESHOLD = 0.6
_PROMPT_TITLES = 25

_FILLER = {"bugün", "bir", "o", "bu", "şu", "sana", "seni", "senin", "sen",
           "ve", "ile", "için", "ne", "da", "de", "ki", "mi", "çok", "burcu",
           "günlük", "yorumu"}
_SIGNS = {tr_lower(s["name"]) for s in ZODIAC_SIGNS.values()}


def title_words(title: str) -> set:
    """Başlığın ayırt edici kelimeleri (Türkçe ekler için ilk 5 harf)."""
    text = re.sub(r"#\S+", " ", (title or "").split("|")[0])
    words = re.findall(r"[^\W\d_]+", tr_lower(text))
    kept = [w for w in words if w not in _SIGNS and w not in _FILLER]
    return {w[:5] for w in kept or words}


def similarity(a: str, b: str) -> float:
    wa, wb = title_words(a), title_words(b)
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / len(wa | wb)


def closest(title: str, recent: list) -> tuple:
    """(en yüksek benzerlik, o başlık)"""
    return max(((similarity(title, r), r) for r in recent),
               key=lambda x: x[0], default=(0.0, ""))


def recent_titles(history: list, type_id: str) -> list:
    n = WINDOW.get(type_id, 0)
    if not n:
        return []
    return [h["title"] for h in history if h.get("title")][-n:]


def prompt_block(recent: list) -> str:
    """Modele son başlıkları gösteren ek yönerge."""
    if not recent:
        return ""
    lines = "\n".join(f"- {t}" for t in recent[-_PROMPT_TITLES:])
    return ("\n\nSON YAYINLANAN BAŞLIKLAR — bunları ve benzerlerini KULLANMA; "
            "başlığın ana kelimeleri ve cümle kalıbı hepsinden farklı olsun:\n"
            + lines)


def generate_unique(generate, recent: list, log=None):
    """generate(ek_yönerge) → content. Başlık son başlıklara benziyorsa
    yeniden üretir. Hiçbiri yeterince farklı değilse en farklı olanı döndürür;
    yayın bu yüzden durmaz."""
    best, best_score, rejected = None, 2.0, []
    for attempt in range(MAX_TRIES if recent else 1):
        try:
            content = generate(prompt_block(recent + rejected))
        except Exception as e:
            # İptal isteği yutulmaz; diğer hatalarda eldeki içerikle devam
            if best is None or type(e).__name__ == "JobCancelled":
                raise
            break  # elde kullanılabilir içerik var, onunla devam et
        title = content.get("title", "")
        score, match = closest(title, recent)
        if score < best_score:
            best, best_score = content, score
        if score < THRESHOLD:
            break
        if log:
            log.warning(f"Başlık tekrarı ({attempt + 1}/{MAX_TRIES}): "
                        f"'{title}' ≈ '{match}'")
        rejected.append(title)
    return best
