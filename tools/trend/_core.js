
// ── Çekirdek: arka plan işçisinde (Web Worker), işçi açılamazsa sayfada çalışır ──
// Bu araç Merch_Rapor_Olusturucu'dan bağımsızdır (okuma kodu kopyadır)
const FIELDS = [["resim", "Ürün Görseli", "Ürün Resim Linki"], ["option_kod", "Option Kod", "Option Kod"], ["urun_ad", "Ürün Ad", "Ürün Ad"], ["renk", "Renk Tanım", "Renk Tanım"], ["durum", "Durum", "DURUM"], ["cluster", "Cluster", "Cluster"], ["kumas", "Kumaş", "KUMAŞ-MALZEME TİPİ"], ["bitim", "Bitim İşlemi", "KUMAŞ-ÜRÜN BİTİM İŞLEMİ"], ["paca", "Paça Detayı", "PAÇA DETAYI"], ["yaka", "Yaka Tipi", "YAKA TİPİ"], ["stok", "Gün Sonu Reyon Stok Ort.", "Gün Sonu Reyon Stok Ortalaması"], ["satis", "Satış Adet", "Satış Adet"], ["devir", "Devir Hızı", "Devir Hızı"], ["indirim", "İndirim Oranı", "İndirim Oranı"], ["merch_alt_grup", "Merch Alt Grup", "Merch Alt Grup"], ["klasman", "Gelecek Dönem Ürün Klasman", "Gelecek Dönem Ürün Klasman"], ["line", "Line", "Line"], ["tr", "TR Sipariş Miktar", "TR Sipariş Miktar"], ["yd", "YD Sipariş Miktar", "YD Sipariş Miktar"]];  // [key, etiket, Excel başlığı]
const BUYER_COL = "Gelecek Dönem Buyer Grup";
const RANGE_KEYS = ['kumas', 'bitim', 'paca', 'yaka'];
const COL = Object.fromEntries(FIELDS.map(([k, , c]) => [k, c]));
const LABEL = Object.fromEntries(FIELDS.map(([k, l]) => [k, l]));

// Türkçe harf duyarsız karşılaştırma (Python tarafındaki _norm ile aynı)
function norm(s) { return String(s ?? '').trim().replace(/İ/g, 'i').replace(/I/g, 'ı').toLowerCase().replace(/\s+/g, ' '); }
// Başlık eşleştirme: ayrıca boşluk/alt çizgi/nokta/tire yok sayılır (" OptionKod" = "Option Kod")
function hnorm(s) {
  // Türkçe harfler de yok sayılır: " UrunAd " = "Ürün Ad", "OZEL KOD 1" = "Özel Kod 1"
  return norm(s).replace(/ı/g, 'i').normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/[\s_.\-%]+/g, '');
}
function optKey(s) { return String(s ?? '').toUpperCase().replace(/[^0-9A-Z]/g, ''); }
function num(v) { return (v === null || v === '' || isNaN(+v)) ? null : +v; }
// Yüzde/oran hücresi: sayı ya da "%7,4" / "7,4%" / "7.4" gibi metin
function pct(v) {
  if (typeof v === 'number') return v;
  const t = str(v).replace('%', '').replace(/\s/g, '').replace(',', '.');
  return t === '' || isNaN(+t) ? null : +t;
}
function str(v) { return (v === null || v === undefined) ? '' : String(v).trim(); }

// Hızlı okuma: formül/biçim/stil bilgisi atlanır, haftalık dosyada sadece ilk sayfa
function readBook(buf, firstOnly, formulas) {
  return XLSX.read(buf, {type: 'array', dense: true, cellFormula: !!formulas, cellHTML: false, cellText: false,
                         cellStyles: false, cellNF: false, cellDates: false, sheetStubs: false,
                         ...(firstOnly ? {sheets: 0} : {})});
}
function sheetRows(ws) {
  return XLSX.utils.sheet_to_json(ws, {header: 1, raw: true, defval: null, blankrows: false});
}

// ── Option kod: tek sütunda (birleşik, tireli/tiresiz) ya da model + renk kodu ayrı sütunlarda ──
const OPT_NAMES = ['Option Kod', 'Option Kodu', 'Opsiyon Kod', 'Opsiyon Kodu', 'Option', 'Option Code'].map(hnorm);
const MODEL_NAMES = ['Özel Kod 1', 'Model Kod', 'Model Kodu', 'Model', 'Ürün Kod', 'Ürün Kodu', 'Özel Kod'].map(hnorm);
const RENK_NAMES = ['Renk Kod', 'Renk Kodu', 'Renk Code'].map(hnorm);
function optCols(h) {
  const f = names => { for (const n of names) { const i = h.indexOf(n); if (i >= 0) return i; } return -1; };
  const c = {o: f(OPT_NAMES), m: f(MODEL_NAMES), r: f(RENK_NAMES)};
  c.ok = c.o >= 0 || (c.m >= 0 && c.r >= 0);
  return c;
}
// Birleşik sütun doluysa onu, değilse model + "-" + renk kodunu kullanır
function optVal(row, c) {
  const o = c.o >= 0 ? str(row[c.o]) : '';
  if (o) return o;
  const m = c.m >= 0 ? str(row[c.m]) : '', r = c.r >= 0 ? str(row[c.r]) : '';
  return m && r ? `${m}-${r}` : '';
}

// ── Haftalık Excel: tüm satırlar (filtreleme raporda) ──
// Alternatif başlık adları (ilk bulunan kullanılır; boşluk/harf farkı zaten yok sayılır)
const ALIASES = {
  resim: ['Ürün Resim Linki', 'Resim Linki', 'Ürün Görsel Linki', 'Görsel Linki', 'Resim URL', 'Görsel URL', 'Image URL', 'Görsel', 'Resim'],
  urun_ad: ['Ürün Ad', 'Ürün Adı', 'Ürün İsmi', 'Ürün Tanım', 'Ürün Tanımı', 'Model Adı', 'Model Ad'],
  renk: ['Renk Tanım', 'Renk Tanımı', 'Renk Adı', 'Renk Ad', 'Ana Renk Tanım', 'Renk'],
  stok: ['Gün Sonu Reyon Stok Ortalaması', 'Gün Sonu Reyon Stok Ortalaması2', 'Reyon Stok Ortalaması', 'Stok Ortalaması', 'Reyon Stok'],
  satis: ['Satış Adet', 'Satış Adet2', 'Satış Adedi', 'Satış'],
  devir: ['Devir Hızı', 'Devir'],
  indirim: ['İndirim Oranı', 'Ortalama İndirim Oranı', 'İndirim Oran', 'İndirim %', 'İndirim'],
  merch_alt_grup: ['Merch Alt Grup', 'Gelecek Dönem Merch Alt Grup', 'Merch Alt Grubu'],
  klasman: ['Gelecek Dönem Ürün Klasman', 'Ürün Klasman', 'Klasman'],
  line: ['Line', 'Line Adı', 'Line Tanım', 'Line Kod'],
  tr: ['TR Sipariş Miktar', 'TR Sipariş Miktarı', 'TR Sipariş Adet', 'TR Sipariş Adedi', 'TR Sipariş', 'Yurtiçi Sipariş Miktar', 'Yurtiçi Sipariş Miktarı'],
  yd: ['YD Sipariş Miktar', 'YD Sipariş Miktarı', 'YD Sipariş Adet', 'YD Sipariş Adedi', 'YD Sipariş', 'Yurtdışı Sipariş Miktar', 'Yurtdışı Sipariş Miktarı'],
};
const IMG_RE = /^https?:\/\/[^\s"']*(?:mncdn\.com|lcw\.com|lcwaikiki)[^\s"']*$/i;

function readWeekly(wb) {
  // Başlık satırı: herhangi bir sayfada, ilk 30 satır içinde "Option Kod" + "DURUM" olan satır
  let ws = null, rows = null, hi = -1;
  for (const name of wb.SheetNames) {
    const r = XLSX.utils.sheet_to_json(wb.Sheets[name], {header: 1, raw: true, defval: null, blankrows: true});
    const i = r.slice(0, 30).findIndex(x => x && optCols(x.map(hnorm)).ok && x.map(hnorm).includes(hnorm(COL.durum)));
    if (i >= 0) { ws = wb.Sheets[name]; rows = r; hi = i; break; }
  }
  if (!rows) { ws = wb.Sheets[wb.SheetNames[0]]; rows = XLSX.utils.sheet_to_json(ws, {header: 1, raw: true, defval: null, blankrows: true}); hi = 0; }
  const rng = XLSX.utils.decode_range(ws['!ref'] || 'A1');
  const header = (rows[hi] || []).map(hnorm);
  const find = (k, col) => {
    const names = ALIASES[k] || [col];
    for (const n of names) { const i = header.indexOf(hnorm(n)); if (i >= 0) return i; }
    // Tam eşleşme yoksa: uzun adı içeren başlık ("Ortalama İndirim Oranı" ⊃ "İndirim Oranı")
    for (const n of names) {
      const h = hnorm(n);
      if (h.length < 8) continue;
      // birden fazla başlık içeriyorsa en kısası (en az ek kelime) seçilir
      let best = -1;
      header.forEach((x, i) => { if (x && x.includes(h) && (best < 0 || x.length < header[best].length)) best = i; });
      if (best >= 0) return best;
    }
    return null;
  };
  const idx = {};
  for (const [k, , col] of FIELDS) idx[k] = find(k, col);
  const oc = optCols(header);
  const missing = [...(oc.ok ? [] : ['Option Kod (ya da Model Kod + Renk Kod)']), ...(idx.durum === null ? [COL.durum] : [])];
  if (missing.length) throw new Error(`Haftalık Excel'de "${missing.join('", "')}" başlığı bulunamadı. ` +
    'Doğru dosyayı (haftalık option listesi) seçtiğinizden emin olun.');
  const bi = header.indexOf(hnorm(BUYER_COL));
  // Hücre nesnesi (köprü / formül için): dense sayfada ws[satır][sütun]
  const cellAt = (R, C) => Array.isArray(ws) ? (ws[R] || [])[C] : ws[XLSX.utils.encode_cell({r: R, c: C})];
  const valAt = ref => { const a = XLSX.utils.decode_cell(ref.replace(/\$/g, '')); const c = cellAt(a.r, a.c); return c ? str(c.v) : ''; };
  function imgOf(r, R) {
    // 1) görsel sütununun değeri  2) o hücredeki köprü  3) HYPERLINK formülü  4) satırdaki herhangi bir lcw görsel linki
    const ic = idx.resim;
    if (ic !== null) {
      const v = str(r[ic]);
      if (/^https?:\/\//i.test(v)) return v;
      const c = cellAt(R, rng.s.c + ic);
      if (c && c.l && /^https?:\/\//i.test(c.l.Target || '')) return c.l.Target;
      const m = c && c.f && /HYPERLINK\(\s*(?:"([^"]+)"|(\$?[A-Z]{1,3}\$?\d+))/i.exec(c.f);
      if (m) { const u = m[1] || valAt(m[2]); if (/^https?:\/\//i.test(u)) return u; }
    }
    for (let j = 0; j < r.length; j++) {
      const v = typeof r[j] === 'string' ? r[j].trim() : '';
      if (IMG_RE.test(v)) return v;
      const c = cellAt(R, rng.s.c + j);
      if (c && c.l && IMG_RE.test(c.l.Target || '')) return c.l.Target;
    }
    return '';
  }
  const items = [];
  let noImg = 0;
  for (let i = hi + 1; i < rows.length; i++) {
    const r = rows[i];
    if (!r) continue;
    const g = k => idx[k] === null ? null : r[idx[k]];
    const kod = optVal(r, oc);
    if (!kod) continue;
    const img = imgOf(r, rng.s.r + i);
    if (!img) noImg++;
    items.push({
      img, option_kod: kod, urun_ad: str(g('urun_ad')),
      renk: str(g('renk')), durum: str(g('durum')), cluster: str(g('cluster')),
      buyer: bi < 0 ? '' : str(r[bi]),
      stok: num(g('stok')), satis: num(g('satis')), devir: num(g('devir')), indirim: pct(g('indirim')),
      merch_alt_grup: str(g('merch_alt_grup')) || '-', klasman: str(g('klasman')) || '-',
      line: str(g('line')), tr: num(g('tr')), yd: num(g('yd')),
    });
  }
  if (!items.length) throw new Error('Haftalık Excel\'de opsiyon satırı bulunamadı');
  // İndirim sütunu oran (0,074) ya da yüzde (7,4) olabilir: ortanca 1'den büyükse yüzde → orana çevir
  const ind = items.map(i => i.indirim).filter(v => v != null).sort((a, b) => a - b);
  if (ind.length && ind[ind.length >> 1] > 1) items.forEach(i => { if (i.indirim != null) i.indirim /= 100; });
  // Teşhis: bulunamayan sütunlar ve görsel linki çıkmayan satır sayısı
  const LBL = Object.fromEntries(FIELDS.map(([k, l]) => [k, l]));
  const eksik = ['resim', 'urun_ad', 'renk', 'stok', 'satis', 'devir', 'indirim', 'cluster', 'merch_alt_grup', 'klasman', 'line', 'tr', 'yd']
    .filter(k => idx[k] === null).map(k => LBL[k]).concat(bi < 0 ? [BUYER_COL] : []);
  items.diag = {eksik, noImg, basliklar: (rows[hi] || []).filter(Boolean).map(String)};
  return items;
}

// ── RANGE kontrol dosyası (pivot; başlık satırı aranır) ──
function readRange(wb) {
  const out = {};
  let found = false;
  for (const name of wb.SheetNames) {
    const rows = sheetRows(wb.Sheets[name]);
    const hi = rows.slice(0, 40).findIndex(r => r && optCols(r.map(hnorm)).ok && r.map(hnorm).includes(hnorm(COL.kumas)));
    if (hi < 0) continue;
    found = true;
    const h = rows[hi].map(hnorm), oc = optCols(h);
    const cols = Object.fromEntries(RANGE_KEYS.map(k => [k, h.indexOf(hnorm(COL[k]))]));
    for (const r of rows.slice(hi + 1)) {
      const key = optKey(optVal(r, oc));
      if (!key) continue;  // pivot ara toplam / boş satır
      out[key] = Object.fromEntries(RANGE_KEYS.map(k => [k, cols[k] < 0 ? '' : str(r[cols[k]])]));
    }
  }
  if (!found) throw new Error("RANGE dosyasında 'Option Kod' (ya da Model Kod + Renk Kod) ve 'KUMAŞ-MALZEME TİPİ' başlıkları bulunamadı");
  return out;
}

function rangeRequired(klasman) {
  const k = norm(klasman), keys = ['kumas', 'bitim'];
  if (k.includes('pantolon')) keys.push('paca');
  if (k.includes('hırka') || k.includes('hirka')) keys.push('yaka');
  return keys;
}

function applyRange(items, rng) {
  const warnings = [], seen = new Set();
  for (const it of items) {
    const rec = rng[optKey(it.option_kod)];
    const need = rangeRequired(it.klasman);
    RANGE_KEYS.forEach(k => it[k] = rec ? rec[k] : '');
    it.range_need = need;
    let sorun;
    if (!rec) { it.range_eksik = need; sorun = 'RANGE dosyasında yok'; }
    else {
      it.range_eksik = need.filter(k => !it[k]);
      sorun = it.range_eksik.length ? 'Boş: ' + it.range_eksik.map(k => LABEL[k]).join(', ') : '';
    }
    if (sorun && !seen.has(it.option_kod)) {
      seen.add(it.option_kod);
      warnings.push({option_kod: it.option_kod, urun_ad: it.urun_ad, klasman: it.klasman, sorun});
    }
  }
  return warnings;
}

// ── Çok haftalı durum: her haftalık dosya ayrı okunur ve saklanır; biri eklenip çıkınca diğerleri tekrar okunmaz ──
const STATE = {weeks: new Map(), rng: null};
function weekInfo(name, order) {
  const m = /(\d{1,2})\s*\.?\s*hafta/i.exec(name);
  return m ? {no: +m[1], label: `${+m[1]}. Hafta`, kisa: `H${+m[1]}`} : {no: 1000 + order, label: name.replace(/\.[^.]+$/, ''), kisa: `D${order + 1}`};
}
function compile() {
  const weeks = [...STATE.weeks.values()].sort((a, b) => a.info.no - b.info.no || a.order - b.order);
  const map = new Map();
  weeks.forEach((wk, wi) => {
    for (const it of wk.items) {
      const key = optKey(it.option_kod) + '|' + (it.cluster || '');
      let o = map.get(key);
      if (!o) { o = {w: new Array(weeks.length).fill(null)}; map.set(key, o); }
      // Sabit bilgiler en son haftadan (sıralı olduğu için üzerine yazılır)
      for (const k of ['img', 'option_kod', 'urun_ad', 'renk', 'cluster', 'buyer', 'merch_alt_grup', 'klasman', 'line'])
        if (it[k]) o[k] = it[k];
      const x = {d: it.durum, s: it.stok, a: it.satis, v: it.devir, i: it.indirim, tr: it.tr, yd: it.yd};
      for (const k of Object.keys(x)) if (x[k] === null || x[k] === '') delete x[k];
      o.w[wi] = x;
    }
  });
  const data = [...map.values()];
  data.forEach(o => { o.merch_alt_grup = o.merch_alt_grup || '-'; o.klasman = o.klasman || '-'; });
  const warnings = STATE.rng ? applyRange(data, STATE.rng) : [];
  data.forEach(d => { for (const k of Object.keys(d)) if (d[k] === null || d[k] === '' || (Array.isArray(d[k]) && !d[k].length)) delete d[k]; });
  return {weeks: weeks.map(w => ({id: w.id, name: w.name, label: w.info.label, kisa: w.info.kisa, count: w.items.length, diag: w.diag})),
          data, warnings, hasRange: !!STATE.rng};
}
let ORDER = 0;
function handle(msg) {
  const t0 = Date.now();
  if (msg.type === 'weekly') {
    const items = readWeekly(readBook(msg.buf, false, true));
    const old = STATE.weeks.get(msg.id);
    STATE.weeks.set(msg.id, {id: msg.id, name: msg.name, items, diag: items.diag, order: old ? old.order : ORDER++, info: weekInfo(msg.name, ORDER)});
  }
  if (msg.type === 'remove') STATE.weeks.delete(msg.id);
  if (msg.type === 'range') STATE.rng = readRange(readBook(msg.buf, false));
  if (msg.type === 'norange') STATE.rng = null;
  const sure = (Date.now() - t0) / 1000;
  return {kind: msg.type, id: msg.id, sure, ...compile()};
}
