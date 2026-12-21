"""
Merch Trend Raporu (tek dosyalık, bilgisayarda çalışan araç) üretir.

    python tools/trend/build_trend.py      → tools/Merch_Trend_Raporu.html

4-5 haftalık dosya bırakılınca her ürünün (option + cluster) haftalar içindeki
performansı yan yana raporlanır. Merch_Rapor_Olusturucu'dan bağımsızdır: kendi
okuma kodu (_core.js) ve rapor şablonu vardır; sadece üçüncü taraf kütüphaneler
(tools/vendor) ortaktır.
"""

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parent


def js(v):
    # </script> içeren metinler script bloğunu kapatmasın
    return json.dumps(v, ensure_ascii=False).replace("</", "<\\/")


def build(out_path=TOOLS / "Merch_Trend_Raporu.html"):
    tpl = (HERE / "trend_tool_template.html").read_text(encoding="utf-8")
    report = (HERE / "trend_report_template.html").read_text(encoding="utf-8")
    core = (HERE / "_core.js").read_text(encoding="utf-8")
    xlsx_js = (TOOLS / "vendor" / "xlsx.full.min.js").read_text(encoding="utf-8")
    fflate_js = (TOOLS / "vendor" / "fflate.min.js").read_text(encoding="utf-8")
    parts = {
        "@@TOOL_CORE@@": core.replace("</script", "<\\/script"),
        "@@TOOL_REPORT_TEMPLATE@@": js(report.replace("__FFLATE__", fflate_js)),
        "@@TOOL_FFLATE@@": fflate_js,
        "@@TOOL_XLSX_JS@@": xlsx_js.replace("</script", "<\\/script"),
    }
    for key, val in parts.items():
        assert tpl.count(key) == 1, key
        tpl = tpl.replace(key, val, 1)
    Path(out_path).write_text(tpl, encoding="utf-8")
    return Path(out_path)


if __name__ == "__main__":
    p = build(sys.argv[1] if len(sys.argv) > 1 else TOOLS / "Merch_Trend_Raporu.html")
    print(f"✓ {p} ({p.stat().st_size / 1e6:.1f} MB)")
