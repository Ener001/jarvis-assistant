"""Text as it's said, for the cloned voice (XTTS): it reads Turkish numbers, times, dates, prices, units and
symbols poorly on its own ("14:30da" -> "ondört:otuzda", "%65." -> "yüzde altmış beşinci", dates as garbage).

normalize(text, "tr") turns them into words the way people say them; for other languages it only removes what
shouldn't be read out (markdown, links, emoji). Pure Python, no dependencies.
"""
from __future__ import annotations

import re

ONES = ["", "bir", "iki", "üç", "dört", "beş", "altı", "yedi", "sekiz", "dokuz"]
TENS = ["", "on", "yirmi", "otuz", "kırk", "elli", "altmış", "yetmiş", "seksen", "doksan"]
BIG = [(10 ** 12, "trilyon"), (10 ** 9, "milyar"), (10 ** 6, "milyon"), (1000, "bin")]
MONTHS = ["", "Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran", "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım",
          "Aralık"]
LETTERS = {"A": "a", "B": "be", "C": "ce", "Ç": "çe", "D": "de", "E": "e", "F": "fe", "G": "ge", "Ğ": "yumuşak ge",
           "H": "he", "I": "ı", "İ": "i", "J": "je", "K": "ke", "L": "le", "M": "me", "N": "ne", "O": "o", "Ö": "ö",
           "P": "pe", "Q": "kü", "R": "re", "S": "se", "Ş": "şe", "T": "te", "U": "u", "Ü": "ü", "V": "ve",
           "W": "dabılyu", "X": "iks", "Y": "ye", "Z": "ze"}
UNITS = {"km/sa": "kilometre", "km/s": "kilometre", "km": "kilometre", "kg": "kilogram", "gr": "gram",
         "cm": "santimetre", "mm": "milimetre", "ml": "mililitre", "lt": "litre", "sn": "saniye", "dk": "dakika",
         "GB": "gigabayt", "MB": "megabayt", "TB": "terabayt", "KB": "kilobayt", "Hz": "hertz", "GHz": "gigahertz",
         "MHz": "megahertz", "kWh": "kilovat saat", "kW": "kilovat", "W": "vat", "mAh": "miliamper saat",
         "TL": "lira", "₺": "lira", "€": "euro", "EUR": "euro", "$": "dolar", "USD": "dolar", "£": "sterlin",
         "GBP": "sterlin", "m²": "metrekare", "m2": "metrekare", "m³": "metreküp"}
ABBR = {"vs.": "vesaire", "vb.": "ve benzeri", "örn.": "örneğin", "Dr.": "doktor", "Prof.": "profesör",
        "Doç.": "doçent", "No.": "numara", "no.": "numara", "tel.": "telefon", "Sn.": "sayın", "yy.": "yüzyıl",
        "Av.": "avukat", "St.": "sokak", "Cad.": "caddesi", "Mah.": "mahallesi", "sf.": "sayfa", "s.": "sayfa"}
VOWELS = set("aeıioöuüAEIİOÖUÜ")
ORD_END = {"bir": "birinci", "iki": "ikinci", "üç": "üçüncü", "dört": "dördüncü", "beş": "beşinci", "altı": "altıncı",
           "yedi": "yedinci", "sekiz": "sekizinci", "dokuz": "dokuzuncu", "on": "onuncu", "yirmi": "yirminci",
           "otuz": "otuzuncu", "kırk": "kırkıncı", "elli": "ellinci", "altmış": "altmışıncı", "yetmiş": "yetmişinci",
           "seksen": "sekseninci", "doksan": "doksanıncı", "yüz": "yüzüncü", "bin": "bininci", "milyon": "milyonuncu",
           "milyar": "milyarıncı", "sıfır": "sıfırıncı"}


def number(n: int) -> str:
    """12 -> 'on iki', 1299 -> 'bin iki yüz doksan dokuz' (spaced: read more clearly than 'onikii')."""
    if n == 0:
        return "sıfır"
    if n < 0:
        return "eksi " + number(-n)
    out = []
    for size, word in BIG:
        if n >= size:
            k, n = divmod(n, size)
            out.append(word if (size == 1000 and k == 1) else f"{number(k)} {word}")
    if n >= 100:
        h, n = divmod(n, 100)
        out.append("yüz" if h == 1 else f"{ONES[h]} yüz")
    if n >= 10:
        out.append(TENS[n // 10])
        n %= 10
    if n:
        out.append(ONES[n])
    return " ".join(out)


def ordinal(n: int) -> str:
    words = number(n).split()
    words[-1] = ORD_END.get(words[-1], words[-1] + "inci")
    return " ".join(words)


def _int(s: str) -> int:
    return int(s.replace(".", "").replace(" ", ""))


def _decimal(whole: str, frac: str) -> str:
    frac = frac.rstrip("0") or "0"
    lead = len(frac) - len(frac.lstrip("0"))
    return f"{number(_int(whole))} virgül " + " ".join(["sıfır"] * lead + ([number(int(frac))] if frac.strip("0") else []))


def _clean_markup(t: str) -> str:
    t = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", t)                         # [label](url) -> label
    t = re.sub(r"https?://\S+|www\.\S+", "", t)                              # bare links: not read out
    t = re.sub(r"`{1,3}([^`]*)`{1,3}", r"\1", t)
    t = re.sub(r"^\s*([-•*]|\d+[.)])\s+", "", t, flags=re.M)                 # list bullets / numbering
    t = re.sub(r"[*_#>|~]+", " ", t)
    t = re.sub(r"[\U0001F000-\U0001FAFF☀-➿️‍]", "", t)   # emoji
    return t


def normalize(text: str, lang: str = "tr", words: bool = True) -> str:
    """words=False: plain numbers stay digits (the voice model reads those well itself, tested); only what it gets
    wrong is rewritten: dates, times, %, currency signs, units, abbreviations, a number before a sentence's final
    period (it would read "%65." as "altmış beşinci"), markup."""
    t = _clean_markup(text)
    n = number if words else str
    if lang != "tr":
        return re.sub(r"\s+", " ", t).strip()
    for k, v in ABBR.items():
        t = re.sub(r"(?<!\w)" + re.escape(k) + r"(?=\s|$)", v, t)
    # dates: 13.12.2026 / 13/12/2026 -> on üç Aralık iki bin yirmi altı
    t = re.sub(r"\b(\d{1,2})[./](\d{1,2})[./](\d{4})\b",
               lambda m: f"{n(int(m[1]))} {MONTHS[int(m[2])] if 1 <= int(m[2]) <= 12 else n(int(m[2]))} "
                         f"{n(int(m[3]))}", t)
    # times: 14:30 -> on dört otuz, 09:05 -> dokuz sıfır beş, 14:00 -> on dört; a suffix stays on ("14:30'da")
    def hhmm(m):
        h, mi = int(m[1]), int(m[2])
        said = n(h) + ("" if mi == 0 else (" sıfır " + n(mi) if mi < 10 else " " + n(mi)))
        return said + (m[3] or "")
    if words:                         # the voice model reads "14:30'da" well itself (tested); words: for others
        t = re.sub(r"\b(\d{1,2})[:.](\d{2})(?!\d)(?:'?([a-zçğıöşü]+))?", lambda m: hhmm(m)
                   if int(m[1]) < 24 and int(m[2]) < 60 and (":" in m[0] or m[3] or re.match(r"\d{1,2}\.\d{2}$", m[0]))
                   else m[0], t)
    # percent: %65 / % 65 -> yüzde altmış beş
    t = re.sub(r"%\s?(\d+)(?:,(\d+))?", lambda m: "yüzde " + ((_decimal(m[1], m[2]) if words else f"{m[1]},{m[2]}") if m[2] else n(int(m[1]))), t)
    # temperature: 12°C / 12 °C / 12° -> on iki derece
    t = re.sub(r"(-?\d+)\s?°(?:\s?[CF]\b)?", lambda m: n(int(m[1])) + " derece", t)
    # money: €149,99 / 149,99 € / $5 / 5 TL
    cur = r"(€|\$|£|₺|TL|EUR|USD|GBP)"
    t = re.sub(cur + r"\s?(\d[\d.]*)(?:,(\d{1,2}))?", lambda m: f"{m[2]}{',' + m[3] if m[3] else ''} {UNITS[m[1]]}", t)
    t = re.sub(r"(\d[\d.]*)(?:,(\d{1,2}))?\s?" + cur + r"(?![A-Za-z])",
               lambda m: f"{m[1]}{',' + m[2] if m[2] else ''} {UNITS[m[3]]}", t)
    # units after a number
    for u in sorted(UNITS, key=len, reverse=True):
        if u in ("€", "$", "£", "₺", "TL", "EUR", "USD", "GBP"):
            continue
        t = re.sub(r"(\d)\s?" + re.escape(u) + r"(?![\wçğıöşü])", r"\1 " + UNITS[u], t)
    # ordinals: "3. kat", "21. yüzyıl" (a number, a dot, then a lowercase word)
    t = re.sub(r"\b(\d+)\.(?=\s+[a-zçğıöşü])", lambda m: ordinal(int(m[1])), t)
    if not words:
        # digits stay, except: a number right before a sentence's last period (read as an ordinal otherwise),
        # and Turkish thousands dots (1.299), which the model reads oddly
        t = re.sub(r"\b\d{1,3}(?:\.\d{3})+\b", lambda m: m[0].replace(".", ""), t)
        t = re.sub(r"\b(\d+)(?=\.(?:\s|$))", lambda m: number(int(m[1])), t)
        t = t.replace("&", " ve ").replace("+", " artı ").replace("=", " eşittir ")
        t = re.sub(r"\s+([,.!?;:])", r"\1", t)
        return re.sub(r"\s+", " ", t).strip()
    # decimals and thousands: 2,5 -> iki virgül beş; 1.299 -> bin iki yüz doksan dokuz
    t = re.sub(r"\b(\d{1,3}(?:\.\d{3})+|\d+),(\d+)\b", lambda m: _decimal(m[1], m[2]), t)
    t = re.sub(r"\b\d{1,3}(?:\.\d{3})+\b", lambda m: number(_int(m[0])), t)
    # ranges: 3-4 -> üç dört
    t = re.sub(r"\b(\d+)\s?[-–]\s?(\d+)\b", lambda m: f"{number(int(m[1]))} {number(int(m[2]))}", t)
    # a number with a suffix: 3'te -> üçte, 2'si -> ikisi
    t = re.sub(r"\b(\d+)'([a-zçğıöşü]+)", lambda m: number(int(m[1])) + m[2], t)
    t = re.sub(r"\b\d+\b", lambda m: number(int(m[0])), t)
    # short all-caps abbreviations with (almost) no vowels are spelled: PDF -> pe de fe
    t = re.sub(r"\b[A-ZÇĞİÖŞÜ]{2,4}\b", lambda m: " ".join(LETTERS.get(c, c) for c in m[0])
               if sum(c in VOWELS for c in m[0]) <= 1 else m[0], t)
    t = t.replace("&", " ve ").replace("+", " artı ").replace("=", " eşittir ").replace("/", " ")
    t = re.sub(r"\s+([,.!?;:])", r"\1", t)
    return re.sub(r"\s+", " ", t).strip()
