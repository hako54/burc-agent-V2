import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from services import title_guard as tg  # noqa: E402
from services import yearly  # noqa: E402


class Similarity(unittest.TestCase):
    def same(self, a, b):
        self.assertGreaterEqual(tg.similarity(a, b), tg.THRESHOLD, (a, b))

    def differ(self, a, b):
        self.assertLess(tg.similarity(a, b), tg.THRESHOLD, (a, b))

    def test_published_repeats_are_caught(self):
        self.same("Zamanın İzi ve Hatıraların Ağırlığı #Shorts #söz",
                  "Zamanın İzi ve Hatıraların Ağırlığı")
        self.same("Yengeç ♋ Bugün Beklemediğin Bir Teklif Alacaksın 🎁 | 25 Aralık",
                  "Yay ♐ Bugün Beklemediğin Bir Teklif Alacaksın 🚀 | 24 Aralık")
        self.same("İkizler ♊ Cüzdanını Dolduracak O Para Kapısı Aralanıyor 💰 | 23 Aralık",
                  "Balık ♓ Cüzdanını Dolduracak O Para Kapısı Aralanıyor 💰 | 24 Aralık")
        self.same("Gölgenle Barışmadan Işığa Varamazsın",
                  "Gölgenle Yüzleşmeden Işığa Varamazsın")
        self.same("Koç Burcu 2027 Yorumu ♈ Tahtına Kurul",
                  "Aslan Burcu 2027 Yorumu ♌ Tahtına Kurul")

    def test_different_titles_pass(self):
        self.differ("Vazgeçme sanatı: Hafifleşmenin sırrı",
                    "Zamanın İzi ve Hatıraların Ağırlığı")
        self.differ("Aslan ♌ Gizli Bir El Sana Uzanıyor 🤝 | 25 Aralık",
                    "Başak ♍ Eski Bir Bağlantı Kapını Çalıyor 💌 | 23 Aralık")
        self.assertEqual(tg.similarity("", "Umut"), 0.0)


class Generate(unittest.TestCase):
    OLD = ["Zamanın İzi ve Hatıraların Ağırlığı"]

    def run_with(self, titles, recent=None):
        calls = []

        def gen(extra):
            t = titles[len(calls)]
            calls.append(extra)
            if isinstance(t, Exception):
                raise t
            return {"title": t}
        return tg.generate_unique(gen, self.OLD if recent is None else recent), calls

    def test_retries_until_unique(self):
        out, calls = self.run_with([self.OLD[0], "Umut Beklemek Değil"])
        self.assertEqual(out["title"], "Umut Beklemek Değil")
        self.assertEqual(len(calls), 2)
        self.assertIn(self.OLD[0], calls[0])

    def test_never_blocks_publishing(self):
        out, calls = self.run_with([self.OLD[0]] * 3)
        self.assertEqual(out["title"], self.OLD[0])
        self.assertEqual(len(calls), tg.MAX_TRIES)

    def test_error_on_retry_keeps_first(self):
        out, _ = self.run_with([self.OLD[0], ValueError("json")])
        self.assertEqual(out["title"], self.OLD[0])
        with self.assertRaises(ValueError):
            self.run_with([ValueError("json")])

    def test_cancel_is_not_swallowed(self):
        from cancel_manager import JobCancelled
        with self.assertRaises(JobCancelled):
            self.run_with([self.OLD[0], JobCancelled("x")])

    def test_no_history_single_call(self):
        _, calls = self.run_with(["A"], recent=[])
        self.assertEqual(calls, [""])

    def test_motivation_channel_untouched(self):
        self.assertEqual(tg.recent_titles([{"title": "a"}], "motivation"), [])


def _data(extra=None, title="Terazi Burcu 2027 Yorumu ♎ Denge Kuruluyor"):
    segs = [{"section": s, "label": s, "caption": "", "narration": f"{s} güzel."}
            for s in ("giris", "ask", "para", "sans")]
    return json.dumps({"title": title, "segments": segs + (extra or []),
                       "caption": "Harika bir yıl.", "hashtags": ["#terazi"]})


HEALTH = [{"section": "saglik", "label": "SAĞLIK", "caption": "",
           "narration": "Sağlığına dikkat et."}]


class YearlyHealth(unittest.TestCase):
    def build(self, replies, others=()):
        it = iter(replies)
        with mock.patch.object(yearly, "call_llm_with_fallback",
                               side_effect=lambda *a, **k: (next(it), "t")), \
             mock.patch.object(yearly, "_series_titles",
                               return_value=list(others)), \
             mock.patch("services.tr_spell.fix_turkish",
                        side_effect=lambda x: x):
            return yearly.build_content("terazi")

    def test_retry_then_clean(self):
        c = self.build([_data(HEALTH), _data()])
        self.assertFalse(yearly._has_health(c))

    def test_stubborn_model_is_stripped(self):
        c = self.build([_data(HEALTH)] * 4)
        self.assertFalse(yearly._has_health(c))
        self.assertEqual(len(c["segments"]), 5)

    def test_repeated_series_title_retried(self):
        c = self.build([_data(title="Terazi Burcu 2027 Yorumu Tahtına Kurul"),
                        _data()], ["Koç Burcu 2027 Yorumu ♈ Tahtına Kurul"])
        self.assertIn("Denge", c["title"])

    def test_word_filter(self):
        for t in ("SAĞLIK", "sağlığın", "hastalık", "#sağlık", "Doktor"):
            self.assertTrue(yearly.mentions_health(t), t)
        for t in ("sağlıklı bir ilişki", "sağlam adım", "", None):
            self.assertFalse(yearly.mentions_health(t), t)

    def test_prompt_and_teaser(self):
        from zodiac import get_sign
        self.assertNotIn('"saglik"', yearly._prompt(get_sign("terazi")))
        self.assertFalse(yearly._has_health(yearly._teaser_content()))

    def test_old_ready_video_is_rebuilt(self):
        import tempfile
        with tempfile.TemporaryDirectory() as t:
            d = Path(t) / "terazi"
            d.mkdir()
            (d / "video.mp4").write_bytes(b"x")
            (d / "meta.json").write_text(_data(HEALTH), encoding="utf-8")
            st = {"approved": True, "published": {
                k: 1 for k in yearly.ORDER[:yearly.ORDER.index("terazi")]}}
            with mock.patch.object(yearly, "_data_dir", return_value=Path(t)), \
                 mock.patch.object(yearly, "_state", return_value=st), \
                 mock.patch.object(yearly, "produce") as p, \
                 mock.patch.object(yearly, "publish"), \
                 mock.patch.dict("os.environ", {"YEARLY_START": "2020-01-01"}):
                yearly.daily_job()
                p.assert_called_once_with("terazi")
                p.reset_mock()
                (d / "meta.json").write_text(_data(), encoding="utf-8")
                yearly.daily_job()
                p.assert_not_called()


if __name__ == "__main__":
    unittest.main()
