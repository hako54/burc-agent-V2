"""HeyGen v3 hata nedeni okunuyor mu ve kredi hatası tanınıyor mu?"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from services import heygen, presenter  # noqa: E402


def _hata(info):
    with mock.patch.object(heygen, "get_video_status", return_value=info):
        try:
            heygen.wait_for_video("abc12345")
        except RuntimeError as e:
            return e
    raise AssertionError("hata bekleniyordu")


class HeygenHata(unittest.TestCase):
    def test_v3_kredi_mesaji(self):
        e = _hata({"status": "failed",
                   "failure_code": "MOVIO_PAYMENT_INSUFFICIENT_CREDIT",
                   "failure_message": "Insufficient credit. This operation "
                                      "requires 'api' credits."})
        self.assertIn("requires 'api' credits", str(e))
        self.assertTrue(presenter._is_credit_error(e))

    def test_yalniz_kod(self):
        e = _hata({"status": "failed",
                   "failure_code": "MOVIO_PAYMENT_INSUFFICIENT_CREDIT"})
        self.assertTrue(presenter._is_credit_error(e))

    def test_eski_v1_ve_diger_hatalar(self):
        e = _hata({"status": "failed", "error": {"message": "bad avatar"}})
        self.assertIn("bad avatar", str(e))
        self.assertFalse(presenter._is_credit_error(e))
        self.assertIn("metin", str(_hata({"status": "failed",
                                          "error": "metin"})))
        _hata({"status": "failed", "error": None})


if __name__ == "__main__":
    unittest.main()
