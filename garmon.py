#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Гармонь: MIDI-файл -> цифры кнопок правой руки + аккорды левой руки.

Запуск:  python garmon.py
Нужен только Python 3.8+ (tkinter входит в установку Python для Windows).
Дополнительных библиотек ставить не нужно.
"""

import sys
import difflib
from collections import Counter

# ----------------------------------------------------------------------
# НАСТРОЙКИ ИНСТРУМЕНТА (при необходимости правятся здесь)
# ----------------------------------------------------------------------

# MIDI-номер ноты -> номер кнопки правой руки.
# 60 = до первой октавы (кнопка 3), 69 = ля (кнопка 17).
BUTTONS = {
    60: 3, 62: 15, 64: 4, 65: 16, 67: 5, 69: 17, 71: 6, 72: 18,
    74: 7, 76: 19, 77: 8, 79: 20, 81: 9, 83: 21, 84: 10, 86: 22,
    88: 11, 89: 23, 91: 12, 93: 24, 95: 13, 96: 25,
    # Чёрные кнопки. ПРОВЕРЬТЕ по своей схеме, в какой октаве они звучат:
    75: 1,    # ре# / ми-бемоль
    68: 2,    # соль# / ля-бемоль
    78: 14,   # фа# / соль-бемоль
}

# Аккорды левой руки: название -> ноты (0 = до, 1 = до#, 2 = ре ... 11 = си)
CHORDS = {
    "C":  {0, 4, 7},
    "F":  {5, 9, 0},
    "G":  {7, 11, 2},
    "Dm": {2, 5, 9},
    "Am": {9, 0, 4},
    "D7": {2, 6, 9, 0},
    "E7": {4, 8, 11, 2},
    "H7": {11, 3, 6, 9},
}
ROOTS = {"C": 0, "F": 5, "G": 7, "Dm": 2, "Am": 9, "D7": 2, "E7": 4, "H7": 11}

# Редкие аккорды выбираются неохотно (отрицательное число = штраф)
PRIOR = {"D7": -0.2, "H7": -0.35}

# Пары «аккорд -> следующий аккорд», которые звучат естественно
RESOLVE = {
    ("E7", "Am"), ("H7", "E7"), ("D7", "G"), ("G", "C"), ("Dm", "E7"),
    ("Dm", "G"), ("F", "G"), ("F", "C"), ("Am", "Dm"), ("C", "F"),
    ("Am", "E7"), ("C", "G"), ("G", "Am"),
}

# Левая рука: аккорд -> (кнопка баса, кнопка аккорда), как в записи [14-13].
# Нумерация пар: левая колонка снизу вверх (1-8), затем средняя (9-16).
# Выведена из вашего примера «Колхозный панк»: ПРОВЕРЬТЕ на инструменте!
LEFT_BUTTONS = {
    "D7": (2, 1), "G": (4, 3), "C": (6, 5), "F": (8, 7),
    "H7": (10, 9), "E7": (12, 11), "Am": (14, 13), "Dm": (16, 15),
}

LOW_NOTE, HIGH_NOTE = 60, 96   # диапазон правой руки (кнопки 3 ... 25)


# ----------------------------------------------------------------------
# ЧТЕНИЕ MIDI (без сторонних библиотек)
# ----------------------------------------------------------------------

def _varlen(data, pos):
    value = 0
    while True:
        b = data[pos]
        pos += 1
        value = (value << 7) | (b & 0x7F)
        if not b & 0x80:
            return value, pos


def _has_cyrillic(text):
    return any("\u0400" <= ch <= "\u04FF" for ch in text)


def _fix_mojibake(text):
    """Название «Êëàâèøè» превращает обратно в «Клавиши»."""
    if _has_cyrillic(text):
        return text
    for enc in ("cp1252", "latin-1"):
        try:
            fixed = text.encode(enc).decode("cp1251")
        except (UnicodeEncodeError, UnicodeDecodeError):
            continue
        if _has_cyrillic(fixed):
            return fixed
    return text


def _decode_name(raw):
    for enc in ("utf-8", "cp1251", "latin-1"):
        try:
            return _fix_mojibake(raw.decode(enc))
        except UnicodeDecodeError:
            continue
    return ""


def parse_midi(path):
    """Возвращает (тиков на четвертную, размер (числ., знам.), словарь дорожек).
    Ключ дорожки: (номер дорожки, канал), значение: {"name", "notes"},
    где notes = [(начало, конец, высота), ...]."""
    with open(path, "rb") as f:
        data = f.read()
    if data[:4] != b"MThd":
        raise ValueError("Это не MIDI-файл")
    hdr_len = int.from_bytes(data[4:8], "big")
    ntrks = int.from_bytes(data[10:12], "big")
    division = int.from_bytes(data[12:14], "big")
    tpb = 480 if division & 0x8000 else division
    pos = 8 + hdr_len

    timesig = (4, 4)
    got_sig = False
    parts = {}

    for ti in range(ntrks):
        if data[pos:pos + 4] != b"MTrk":
            break
        length = int.from_bytes(data[pos + 4:pos + 8], "big")
        p = pos + 8
        end = min(p + length, len(data))
        pos = p + length

        tick = 0
        status = 0
        name = ""
        active = {}
        by_channel = {}
        while p < end:
            delta, p = _varlen(data, p)
            tick += delta
            b = data[p]
            if b == 0xFF:                       # мета-событие
                mtype = data[p + 1]
                mlen, p2 = _varlen(data, p + 2)
                mdata = data[p2:p2 + mlen]
                p = p2 + mlen
                if mtype == 0x03 and not name:
                    name = _decode_name(mdata).strip()
                elif mtype == 0x58 and len(mdata) >= 2 and not got_sig:
                    timesig = (mdata[0], 2 ** mdata[1])
                    got_sig = True
                elif mtype == 0x2F:
                    break
                continue
            if b in (0xF0, 0xF7):               # sysex
                mlen, p = _varlen(data, p + 1)
                p += mlen
                continue
            if b & 0x80:
                status = b
                p += 1
            kind, ch = status & 0xF0, status & 0x0F
            if kind in (0xC0, 0xD0):
                p += 1
                continue
            d1, d2 = data[p], data[p + 1]
            p += 2
            if kind == 0x90 and d2 > 0:
                active[(ch, d1)] = tick
            elif kind == 0x80 or (kind == 0x90 and d2 == 0):
                start = active.pop((ch, d1), None)
                if start is not None:
                    by_channel.setdefault(ch, []).append((start, tick, d1))
        for (ch, n), start in active.items():
            by_channel.setdefault(ch, []).append((start, tick, n))
        for ch, notes in by_channel.items():
            if ch == 9:                         # ударные пропускаем
                continue
            parts[(ti, ch)] = {"name": name, "notes": notes}
    return tpb, timesig, parts


def make_melody(notes, tpb):
    """Делает мелодию одноголосной: из нот, начавшихся одновременно,
    берётся самая высокая. Возвращает [(начало, длительность, высота)]."""
    tol = max(1, tpb // 16)
    groups = []
    for st, en, n in sorted(notes):
        if groups and st - groups[-1][0] <= tol:
            if n > groups[-1][2]:
                groups[-1] = (groups[-1][0], en, n)
        else:
            groups.append((st, en, n))
    melody = []
    for i, (st, en, n) in enumerate(groups):
        if i + 1 < len(groups):
            en = min(en, groups[i + 1][0])
        melody.append((st, max(1, en - st), n))
    return melody


NAME_HINTS = ("vocal", "voice", "melod", "lead", "sing", "вокал", "мелод", "голос", "солист")
NAME_BAD = ("bass", "drum", "perc", "pad", "rhythm", "chord", "бас", "барабан", "ударн",
            "ритм", "аккорд", "клавиш", "струн", "орган")


def track_stats(notes, tpb):
    """(доля одновременных нот, доля повторов в мелодии, число разных нот)."""
    mel = make_melody(notes, tpb)
    if len(mel) < 2:
        return 0.0, 0.0, len(set(n for _, _, n in notes))
    poly = 1 - len(mel) / len(notes)
    ns = [n for _, _, n in mel]
    rep = sum(1 for x, y in zip(ns, ns[1:]) if x == y) / (len(ns) - 1)
    return poly, rep, len(set(n for _, _, n in notes))


def guess_melody_track(parts, tpb):
    """Выбирает дорожку, которая скорее всего несёт мелодию."""
    ok = {k: v for k, v in parts.items() if len(v["notes"]) >= 8}
    if not ok:
        ok = dict(parts)
    if not ok:
        return None
    for k in sorted(ok):                         # дорожка с говорящим названием
        low = ok[k]["name"].lower()
        if any(h in low for h in NAME_HINTS) and not any(h in low for h in NAME_BAD):
            return k
    stats = {k: track_stats(v["notes"], tpb) for k, v in ok.items()}
    for max_poly, max_rep in ((0.25, 0.5), (0.4, 0.6), (1.0, 1.0)):
        good = [k for k, (po, rp, _) in stats.items() if po <= max_poly and rp <= max_rep]
        if good:
            break
    named = [k for k in good if not any(h in ok[k]["name"].lower() for h in NAME_BAD)]
    good = named or good
    mean = lambda k: sum(n for _, _, n in ok[k]["notes"]) / len(ok[k]["notes"])
    return max(good, key=mean)


def merge_repeats(melody, tpb):
    """Склеивает подряд идущие одинаковые ноты (тремоло, повторы) в одну."""
    out = []
    gap = max(1, tpb // 8)
    for st, dur, n in melody:
        if out and out[-1][2] == n and st - (out[-1][0] + out[-1][1]) <= gap:
            ost, odur, _ = out[-1]
            out[-1] = (ost, st + dur - ost, n)
        else:
            out.append((st, dur, n))
    return out


# ----------------------------------------------------------------------
# ПОДБОР ТОНАЛЬНОСТИ, КНОПОК И АККОРДОВ
# ----------------------------------------------------------------------

def pick_shift(pitches):
    """Сдвиг в полутонах, при котором меньше всего нот не лежит на гармони."""
    best = None
    for t in sorted(range(-6, 6), key=abs):
        cost = 0.3 * abs(t)
        for p in pitches:
            pc = (p + t) % 12
            if pc in (1, 10):
                cost += 3.0        # такой ноты на гармони нет совсем
            elif pc in (3, 6, 8):
                cost += 0.6        # есть только на одной чёрной кнопке
        if best is None or cost < best[0] - 1e-9:
            best = (cost, t)
    return best[1]


def pick_octave(pitches, center=72):
    """Сдвиг на целое число октав: середина мелодии ближе к центру диапазона,
    несколько нот вне диапазона допустимы (они переносятся на октаву)."""
    srt = sorted(pitches)
    med = srt[len(srt) // 2]
    best = None
    for k in range(-48, 49, 12):
        out = sum(1 for p in pitches if p + k < LOW_NOTE or p + k > HIGH_NOTE)
        cost = abs(med + k - center) + 12.0 * out / len(pitches)
        if best is None or cost < best[0] - 1e-9:
            best = (cost, k)
    return best[1]


def find_button(p):
    """Кнопка для ноты p. Возвращает (кнопка, перенесена_на_октаву) или None."""
    for off in (0, -12, 12, -24, 24, -36, 36):
        if p + off in BUTTONS:
            return BUTTONS[p + off], off != 0
    return None


def to_button(p):
    """(текст кнопки, перенесена_ли_на_октаву, заменена_ли_на_соседнюю)."""
    r = find_button(p)
    if r:
        return str(r[0]), r[1], False
    for d in (-1, 1, -2, 2):                    # нет такой ноты: берём соседнюю
        r = find_button(p + d)
        if r:
            return str(r[0]) + "*", False, True
    return "?", False, True


def guess_tonic(hists, last_pc=None):
    """Am (ля минор) или C (до мажор): по тому, какие ноты звучат чаще,
    и по последней ноте мелодии."""
    w = [0.0] * 12
    for h in hists:
        for pc, x in h.items():
            w[pc] += x
    total = sum(w) or 1.0
    w = [x / total for x in w]
    minor = 2 * w[9] + w[4]
    major = 2 * w[0] + w[7]
    if last_pc in (9, 4):
        minor += 0.25
    elif last_pc in (0, 7):
        major += 0.25
    return "Am" if minor >= major else "C"


def harmonize(hists, first_pcs, tonic="Am", bass_pcs=None):
    """Подбор аккордов по сегментам (динамическое программирование)."""
    names = list(CHORDS)
    n = len(hists)
    if n == 0:
        return []
    local = []
    for i, h in enumerate(hists):
        total = sum(h.values()) or 1.0
        row = {}
        for c in names:
            inside = sum(w for pc, w in h.items() if pc in CHORDS[c])
            s = (inside - 0.8 * (total - inside)) / total
            s += PRIOR.get(c, 0.0)
            # D7 и H7 только если в мелодии есть их «чужие» ноты (фа#, ре#)
            if c == "D7" and not h.get(6):
                s -= 1.0
            if c == "H7" and not (h.get(3) or h.get(6)):
                s -= 1.0
            if first_pcs[i] == ROOTS[c]:
                s += 0.05
            if bass_pcs and bass_pcs[i] == ROOTS[c]:
                s += 0.3                        # бас играет основной тон аккорда
            if c == tonic:
                s += 0.1                        # главный аккорд песни
            if i == n - 1 and c in ("C", "Am"):
                s += 0.2                        # песня обычно кончается на тонике
            row[c] = s
        local.append(row)

    best = [dict(local[0])]
    back = [{}]
    for i in range(1, n):
        cur, bp = {}, {}
        for c in names:
            top = None
            for prev in names:
                s = best[i - 1][prev]
                if prev != c:
                    s -= 0.12
                    if (prev, c) in RESOLVE:
                        s += 0.05
                if top is None or s > top[0]:
                    top = (s, prev)
            cur[c] = top[0] + local[i][c]
            bp[c] = top[1]
        best.append(cur)
        back.append(bp)

    c = max(best[-1], key=best[-1].get)
    path = [c]
    for i in range(n - 1, 0, -1):
        c = back[i][c]
        path.append(c)
    return path[::-1]


def chord_label(chord, digits):
    """Аккорд левой руки: пара кнопок [14-13] или название (Am)."""
    if digits:
        b, c = LEFT_BUTTONS[chord]
        return "[%d-%d]" % (b, c)
    return chord


def split_phrases(melody, tpb, bar_ticks, bpl):
    """Делит мелодию на фразы (строки) по паузам. Возвращает списки номеров нот."""
    gaps = [max(0, melody[i + 1][0] - (melody[i][0] + melody[i][1]))
            for i in range(len(melody) - 1)]
    med = sorted(gaps)[len(gaps) // 2] if gaps else 0   # обычный зазор между нотами
    gap_min = med + max(1, tpb * 3 // 8)                # пауза не короче «почти восьмой»
    max_len = max(1, bpl) * bar_ticks                   # слишком длинную фразу режем
    phrases, cur, prev_end = [], [], None
    for i, (st, dur, _) in enumerate(melody):
        if cur and (st - prev_end >= gap_min or st - melody[cur[0]][0] >= max_len):
            phrases.append(cur)
            cur = []
        cur.append(i)
        prev_end = st + dur
    if cur:
        phrases.append(cur)
    return phrases


def render_phrases_two_hands(melody, items, chord_of, tpb, num, pickup, bar_ticks, seg_len,
                             show_bars, first_seg, last_seg, left_digits, phrases):
    """Каждая фраза: строка правой руки и под ней строка левой (по паре на долю)."""
    beats = {6: 2, 9: 3, 12: 4}.get(num, num)
    beat_ticks = max(1, bar_ticks // beats)
    lines = []
    for ph in phrases:
        st0 = melody[ph[0]][0]
        end = melody[ph[-1]][0] + melody[ph[-1]][1]
        right, prev_bar = "", None
        for i in ph:
            bar = (melody[i][0] - pickup) // bar_ticks
            if right:
                right += " | " if (show_bars and bar != prev_bar) else "-"
            right += items[i][0]
            prev_bar = bar
        n = max(1, int(round((end - st0) / beat_ticks)))
        pairs = []
        for k in range(n):
            sg = min(max((st0 + k * beat_ticks - pickup) // seg_len, first_seg), last_seg)
            pairs.append(chord_label(chord_of[sg], left_digits))
        left = " ".join("-".join(pairs[j:j + beats]) for j in range(0, n, beats))
        lines += ["Правая: " + right, "Левая:  " + left, ""]
    return lines


def render_phrases_chords_above(melody, items, chord_of, pickup, seg_len, left_digits,
                                phrases, first_seg, last_seg):
    """Каждая фраза: аккорды сверху, под ними номера кнопок."""
    lines = []
    for ph in phrases:
        chord_line = num_line = ""
        prev_chord = prev_seg = None
        for i in ph:
            seg = min(max((melody[i][0] - pickup) // seg_len, first_seg), last_seg)
            chord = chord_of[seg]
            label = chord_label(chord, left_digits) if chord != prev_chord else ""
            prev_chord = chord
            width = max(len(label), len(items[i][0])) + 1
            if prev_seg is not None and seg != prev_seg:
                width += 1
            chord_line += label.ljust(width)
            num_line += items[i][0].ljust(width)
            prev_seg = seg
        lines += [chord_line.rstrip(), num_line.rstrip(), ""]
    return lines


def auto_line_shift(melody, tpb, timesig, pickup=0):
    """На сколько восьмых сдвинуть начало строки, чтобы каждая строка начиналась
    с начала фразы (с затакта, если он есть). Фраза начинается после паузы."""
    bar_ticks = max(1, tpb * 4 * timesig[0] // timesig[1])
    step = max(1, tpb // 2)
    starts, prev_end = [], None
    for st, dur, _ in melody:
        if prev_end is None or st - prev_end >= tpb:   # пауза от четверти
            starts.append(st)
        prev_end = st + dur
    if len(starts) < 3:
        return 0
    tol = max(1, tpb // 8)

    def score(sh):
        n = 0
        for st in starts:
            r = (st - pickup - sh) % bar_ticks
            if r <= tol or bar_ticks - r <= tol:
                n += 1
        return n

    best = max(range(0, bar_ticks, step), key=lambda sh: (score(sh), -sh))
    if score(best) >= score(0) + max(2, 0.2 * len(starts)):
        return best // step
    return 0


def build_text(melody, tpb, timesig, shift, pickup_beats, bars_per_line, show_bars,
               mode=1, left_digits=True, sections=True, block_bars=0, swap=False, octave_adj=0,
               accomp=None, line_shift=0, by_phrases=False):
    """Собирает готовый текст.
    mode 0: аккорды над строкой цифр; mode 1: цифры для обеих рук."""
    if not melody:
        return "В этой дорожке нет нот.", ""

    num, den = timesig
    bar_ticks = max(1, tpb * 4 * num // den)
    seg_len = max(1, bar_ticks // 2 if num in (4, 6) else bar_ticks)
    pickup = pickup_beats * tpb
    disp = pickup + line_shift          # где начинаются строки (сдвиг по фразе)
    bpl = max(1, bars_per_line)

    shifted = [p + shift for _, _, p in melody]
    octave = pick_octave(shifted) + 12 * octave_adj
    pitches = [p + octave for p in shifted]
    items = [to_button(p) for p in pitches]
    folded = sum(1 for it in items if it[1])
    substituted = sum(1 for it in items if it[2])

    # --- аккорды: по каждому отрезку (полтакта или такт) ---
    hists, firsts = {}, {}
    for (st, dur, _), p in zip(melody, pitches):
        seg = (st - pickup) // seg_len
        seg_end = (seg + 1) * seg_len + pickup
        w = min(st + dur, seg_end) - st
        hists.setdefault(seg, {})
        hists[seg][p % 12] = hists[seg].get(p % 12, 0) + w
        firsts.setdefault(seg, p % 12)
    mel_hists = hists
    last_mel = max(mel_hists)

    # --- аккомпанемент (бас, гитара...), если он есть в файле ---
    acc, bass = {}, {}
    for st, en, p in (accomp or []):
        pc = (p + shift) % 12
        weight = 2.0 if p < 55 else 1.0           # басовые ноты важнее
        sg0 = (st - pickup) // seg_len
        sg1 = (max(en, st + 1) - 1 - pickup) // seg_len
        for sg in range(max(sg0, 0), min(sg1, last_mel, sg0 + 64) + 1):
            lo = max(st, sg * seg_len + pickup)
            hi = min(en, (sg + 1) * seg_len + pickup)
            if hi > lo:
                d = acc.setdefault(sg, {})
                d[pc] = d.get(pc, 0.0) + (hi - lo) * weight
                if p < 55:
                    bd = bass.setdefault(sg, {})
                    bd[pc] = bd.get(pc, 0.0) + (hi - lo)

    def norm(h, f):
        t = sum(h.values()) or 1.0
        return {pc: f * w / t for pc, w in h.items()}

    seg_ids = sorted(set(mel_hists) | set(acc))
    comb = {}
    for sg in seg_ids:
        h = {}
        for src, f in ((acc.get(sg), 1.0), (mel_hists.get(sg), 0.35 if acc else 1.0)):
            if src:
                for pc, w in norm(src, f).items():
                    h[pc] = h.get(pc, 0.0) + w
        comb[sg] = h
    tonic = guess_tonic([mel_hists[x] for x in sorted(mel_hists)], pitches[-1] % 12)
    path = harmonize([comb[x] for x in seg_ids],
                     [firsts.get(x, -1) for x in seg_ids], tonic,
                     [max(bass[x], key=bass[x].get) if x in bass else -1 for x in seg_ids])
    chord_of = dict(zip(seg_ids, path))
    first_seg, last_seg = seg_ids[0], seg_ids[-1]
    for sg in range(min(0, first_seg), first_seg):  # до первой ноты: главный аккорд
        chord_of[sg] = tonic
    first_seg = min(0, first_seg)
    for sg in range(first_seg, last_seg + 1):       # паузы: держим прошлый аккорд
        if sg not in chord_of:
            chord_of[sg] = chord_of[sg - 1]

    phr_all = split_phrases(melody, tpb, bar_ticks, bpl) if by_phrases else None

    def render(lo=0, hi=None):
        if by_phrases:
            sel = phr_all
            if hi is not None:                     # фраза относится к части по своей середине
                lo_t, hi_t = disp + lo * bar_ticks, disp + hi * bar_ticks
                sel = [ph for ph in phr_all
                       if lo_t <= (melody[ph[0]][0] + melody[ph[-1]][0] + melody[ph[-1]][1]) / 2 < hi_t]
            if mode == 1:
                return render_phrases_two_hands(melody, items, chord_of, tpb, num, pickup,
                                                bar_ticks, seg_len, show_bars, first_seg,
                                                last_seg, left_digits, sel)
            return render_phrases_chords_above(melody, items, chord_of, pickup, seg_len,
                                               left_digits, sel, first_seg, last_seg)
        if mode == 1:
            return render_two_hands(melody, items, chord_of, tpb, num, den, pickup,
                                    bar_ticks, seg_len, bpl, show_bars, first_seg,
                                    last_seg, left_digits, lo, hi, disp)
        return render_chords_above(melody, items, chord_of, pickup, bar_ticks,
                                   seg_len, bpl, show_bars, left_digits, lo, hi, disp)

    info = None
    if sections:
        info = analyze_sections(melody, pitches, bar_ticks, disp, block_bars, swap)
    if info:
        lines = ["Схема: " + info["scheme"], ""]
        for sec in info["sections"]:
            lines.append("== %s ==" % sec["title"])
            lines += render(sec["lo"], sec["hi"])
    else:
        lines = render()

    shift_text = "без транспонирования" if shift == 0 else "сдвиг %+d полутонов" % shift
    stats = "Нот: %d. %s. Перенесено на октаву: %d. Заменено на соседнюю (*): %d." % (
        len(melody), shift_text, folded, substituted)
    if info:
        stats += " Часть = %d тактов." % info["L"]
    elif sections:
        stats += " Повторяющихся частей не найдено."
    return "\n".join(lines).rstrip() + "\n", stats


def render_two_hands(melody, items, chord_of, tpb, num, den, pickup,
                     bar_ticks, seg_len, bpl, show_bars, first_seg, last_seg,
                     left_digits, bar_lo=0, bar_hi=None, disp=None):
    """Правая рука: 17-18-19...  Левая рука: [14-13]-[14-13]... (по паре на долю).
    bar_lo / bar_hi: выводить только такты от bar_lo до bar_hi (не включая)."""
    beats = {6: 2, 9: 3, 12: 4}.get(num, num)
    beat_ticks = max(1, bar_ticks // beats)
    if disp is None:
        disp = pickup

    right = {}                                   # группа строк -> бары -> кнопки
    last_bar = 0
    for (st, dur, _), it in zip(melody, items):
        bar = (st - disp) // bar_ticks
        eff = max(bar, 0)
        last_bar = max(last_bar, eff)
        if eff < bar_lo or (bar_hi is not None and eff >= bar_hi):
            continue
        g = (eff - bar_lo) // bpl
        right.setdefault(g, {}).setdefault(bar, []).append(it[0])

    hi = last_bar + 1 if bar_hi is None else min(bar_hi, last_bar + 1)
    left = {}
    for bar in range(bar_lo, hi):
        pairs = []
        for k in range(beats):
            t = disp + bar * bar_ticks + k * beat_ticks
            sg = min(max((t - pickup) // seg_len, first_seg), last_seg)
            pairs.append(chord_label(chord_of[sg], left_digits))
        left.setdefault((bar - bar_lo) // bpl, []).append("-".join(pairs))

    lines = []
    for g in sorted(set(right) | set(left)):
        if g in right:
            bars = [right[g][b_] for b_ in sorted(right[g])]
            sep = " | " if show_bars else "-"
            lines.append("Правая: " + sep.join("-".join(b_) for b_ in bars))
        if g in left:
            lines.append("Левая:  " + " ".join(left[g]))
        lines.append("")
    return lines


def render_chords_above(melody, items, chord_of, pickup, bar_ticks, seg_len, bpl, show_bars,
                        left_digits, bar_lo=0, bar_hi=None, disp=None):
    """Аккорды сверху, под ними номера кнопок."""
    if disp is None:
        disp = pickup
    lines = []
    chord_line = num_line = ""
    prev_group = prev_chord = prev_bar = prev_seg = None

    def flush():
        nonlocal chord_line, num_line
        if num_line.strip():
            lines.append(chord_line.rstrip())
            lines.append(num_line.rstrip())
            lines.append("")
        chord_line = num_line = ""

    for (st, dur, _), it in zip(melody, items):
        bar = (st - disp) // bar_ticks
        eff = max(bar, 0)
        if eff < bar_lo or (bar_hi is not None and eff >= bar_hi):
            continue
        group = (eff - bar_lo) // bpl
        seg = (st - pickup) // seg_len
        if prev_group is not None and group != prev_group:
            flush()
            prev_chord = prev_bar = prev_seg = None
        prev_group = group

        chord = chord_of[seg]
        label = chord_label(chord, left_digits) if chord != prev_chord else ""
        prev_chord = chord
        if show_bars and prev_bar is not None and bar != prev_bar:
            chord_line += "  "
            num_line += "| "
        width = max(len(label), len(it[0])) + 1
        if prev_seg is not None and seg != prev_seg:
            width += 1
        chord_line += label.ljust(width)
        num_line += it[0].ljust(width)
        prev_bar, prev_seg = bar, seg
    flush()
    return lines


# ----------------------------------------------------------------------
# ЧАСТИ ПЕСНИ: вступление, куплет, припев
# ----------------------------------------------------------------------

def analyze_sections(melody, pitches, bar_ticks, disp, block_bars=0, swap=False):
    """Ищет повторяющиеся части мелодии и даёт им названия.
    Возвращает {"L", "scheme", "sections"} или None, если повторов нет.
    Это догадка по повторам: первая повторяющаяся часть считается куплетом,
    вторая припевом, неповторяющееся в начале вступлением."""
    toks = {}
    for (st, dur, _), p in zip(melody, pitches):
        rel = st - disp
        bar = max(rel // bar_ticks, 0)
        off = 0 if rel < 0 else round((rel - bar * bar_ticks) * 8 / bar_ticks)
        toks.setdefault(bar, []).append((off, p))
    nbars = max(toks) + 1

    def label_blocks(L):
        nblocks = -(-nbars // L)
        reps, labels = [], []
        for b in range(nblocks):
            t = []
            for k in range(L):
                t += [(k * 8 + off, p) for off, p in toks.get(b * L + k, [])]
            if len(t) < 2:
                labels.append(-1)
                continue
            best, bi = 0.0, -1
            for i, r in enumerate(reps):
                ratio = difflib.SequenceMatcher(None, t, r, autojunk=False).ratio()
                if ratio > best:
                    best, bi = ratio, i
            if best >= 0.7:
                labels.append(bi)
            else:
                reps.append(t)
                labels.append(len(reps) - 1)
        return labels

    labels = None
    if block_bars:
        L = block_bars
        labels = label_blocks(L)
    else:
        for L in (8, 4, 2):
            cand = label_blocks(L)
            used = [x for x in cand if x >= 0]
            if len(cand) >= 3 and used and 1 - len(set(used)) / len(used) >= 0.34:
                labels = cand
                break
    if labels is None:
        return None
    used = [x for x in labels if x >= 0]
    if len(set(used)) == len(used):               # ничего не повторяется
        return None

    # --- пары частей, которые всегда идут подряд, склеиваем (куплет из двух фраз) ---
    items = [[(l,), i] for i, l in enumerate(labels) if l >= 0]   # [часть, номер блока]
    for _ in range(10):
        cnt = Counter(t for t, _ in items)
        pairs = Counter()
        for (t1, s1), (t2, s2) in zip(items, items[1:]):
            if t1 != t2 and s1 + len(t1) == s2:
                pairs[(t1, t2)] += 1
        best = None
        for (t1, t2), c in pairs.items():
            if c >= 2 and c >= 0.6 * cnt[t1] and c >= 0.6 * cnt[t2]:
                if best is None or c > best[1]:
                    best = ((t1, t2), c)
        if not best:
            break
        t1, t2 = best[0]
        merged, i = [], 0
        while i < len(items):
            if (i + 1 < len(items) and items[i][0] == t1 and items[i + 1][0] == t2
                    and items[i][1] + len(t1) == items[i + 1][1]):
                merged.append([t1 + t2, items[i][1]])
                i += 2
            else:
                merged.append(items[i])
                i += 1
        items = merged

    cnt = Counter(t for t, _ in items)
    first = {}
    for idx, (t, st) in enumerate(items):
        first.setdefault(t, idx)

    roles = {}
    i = 0                                         # вступление: уникальное в самом начале
    while i < len(items) and cnt[items[i][0]] == 1:
        roles[items[i][0]] = "Вступление"
        i += 1
    repeated = [t for t in sorted(cnt, key=first.get) if cnt[t] >= 2]
    verse = chorus = None
    if len(repeated) == 1:
        verse = repeated[0]
    elif repeated:
        top = max(cnt[t] for t in repeated)       # припев повторяется чаще всех
        chorus = [t for t in repeated if cnt[t] == top][-1]
        verse = next(t for t in repeated if t != chorus)
    if swap:
        verse, chorus = chorus, verse
    if verse is not None:
        roles[verse] = "Куплет"
    if chorus is not None:
        roles[chorus] = "Припев"
    extra = iter("CDEFGH")
    for t in repeated:
        if t not in roles:
            roles[t] = "Часть " + next(extra)
    for t in cnt:
        if t not in roles:
            roles[t] = "Концовка" if first[t] == len(items) - 1 else "Проигрыш"

    runs = []                                     # схема песни
    for t, st in items:
        if runs and runs[-1][0] == t:
            runs[-1][1] += 1
        else:
            runs.append([t, 1])
    scheme = " → ".join(roles[t] + (" ×%d" % c if c > 1 else "") for t, c in runs)

    secs = []
    for t in sorted(first, key=first.get):
        title = roles[t]
        if cnt[t] > 1:
            title += " (в песне ×%d)" % cnt[t]
        lo = items[first[t]][1] * L
        secs.append({"title": title, "lo": lo, "hi": min(lo + len(t) * L, nbars)})
    return {"L": L, "scheme": scheme, "sections": secs}


ICON_PNG_BASE64 = (
    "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"
    "ntqLR/t/KhoRiMVXVTIAAAAASUVORK5CYII="
)


# ----------------------------------------------------------------------
# ОКНО ПРИЛОЖЕНИЯ
# ----------------------------------------------------------------------

def run_gui():
    import os
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox

    class App(tk.Tk):
        def __init__(self):
            super().__init__()
            self.title("Гармонь: мелодия в цифры и аккорды")
            try:                                    # значок окна: гармонь
                self._icon = tk.PhotoImage(data=ICON_PNG_BASE64)
                self.iconphoto(True, self._icon)
            except tk.TclError:
                pass
            self.geometry("1100x800")
            self.parts = {}
            self.keys = []
            self.tpb = 480
            self.timesig = (4, 4)
            self.path = ""
            self._lock = False

            self.auto = tk.BooleanVar(value=True)
            self.shift = tk.IntVar(value=0)
            self.pickup = tk.IntVar(value=0)
            self.bars = tk.IntVar(value=2)
            self.show_bars = tk.BooleanVar(value=False)
            self.merge = tk.BooleanVar(value=False)
            self.octave = tk.IntVar(value=0)
            self.acc = tk.BooleanVar(value=True)
            self.lauto = tk.BooleanVar(value=True)
            self.phr = tk.BooleanVar(value=True)
            self.lshift = tk.IntVar(value=0)

            top = ttk.Frame(self, padding=8)
            top.pack(fill="x")
            ttk.Button(top, text="Открыть MIDI…", command=self.open_file).pack(side="left")
            self.file_label = ttk.Label(top, text="  файл не выбран")
            self.file_label.pack(side="left")

            row2 = ttk.Frame(self, padding=(8, 0))
            row2.pack(fill="x")
            ttk.Label(row2, text="Дорожка с мелодией:").pack(side="left")
            self.track_box = ttk.Combobox(row2, state="readonly", width=90)
            self.track_box.pack(side="left", padx=6)
            self.track_box.bind("<<ComboboxSelected>>", lambda e: self.refresh())

            row3 = ttk.Frame(self, padding=8)
            row3.pack(fill="x")
            ttk.Checkbutton(row3, text="Тональность подобрать самой",
                            variable=self.auto, command=self.on_auto).pack(side="left")
            ttk.Label(row3, text="  сдвиг (полутонов):").pack(side="left")
            self.shift_spin = ttk.Spinbox(row3, from_=-12, to=12, width=4,
                                          textvariable=self.shift, command=self.refresh,
                                          state="disabled")
            self.shift_spin.pack(side="left")
            ttk.Label(row3, text="   затакт (четвертей):").pack(side="left")
            ttk.Spinbox(row3, from_=0, to=7, width=3, textvariable=self.pickup,
                        command=self.refresh).pack(side="left")
            ttk.Label(row3, text="   тактов в строке:").pack(side="left")
            ttk.Spinbox(row3, from_=1, to=8, width=3, textvariable=self.bars,
                        command=self.refresh).pack(side="left")
            ttk.Checkbutton(row3, text="  черта такта", variable=self.show_bars,
                            command=self.refresh).pack(side="left")
            ttk.Checkbutton(row3, text="  склеить повторы", variable=self.merge,
                            command=self.refresh).pack(side="left")
            for var in (self.shift, self.pickup, self.bars, self.octave):
                var.trace_add("write", lambda *a: self.refresh())

            row4 = ttk.Frame(self, padding=(8, 0, 8, 6))
            row4.pack(fill="x")
            ttk.Label(row4, text="Формат записи:").pack(side="left")
            self.fmt = ttk.Combobox(row4, state="readonly", width=34, values=[
                "Аккорды над цифрами", "Цифры для обеих рук"])
            self.fmt.current(1)
            self.fmt.pack(side="left", padx=6)
            self.fmt.bind("<<ComboboxSelected>>", lambda e: self.refresh())
            ttk.Label(row4, text="   Октава:").pack(side="left")
            ttk.Spinbox(row4, from_=-2, to=2, width=3, textvariable=self.octave,
                        command=self.refresh).pack(side="left")
            ttk.Label(row4, text="   Левая рука:").pack(side="left")
            self.left = ttk.Combobox(row4, state="readonly", width=22, values=[
                "Цифры  [14-13]", "Аккорды  Am, Dm…"])
            self.left.current(0)
            self.left.pack(side="left", padx=6)
            self.left.bind("<<ComboboxSelected>>", lambda e: self.refresh())

            row5 = ttk.Frame(self, padding=(8, 0, 8, 6))
            row5.pack(fill="x")
            self.sec = ttk.Combobox(row5, state="readonly", width=30, values=[
                "Не делить на части", "Вступление, куплет, припев"])
            self.sec.current(1)
            self.sec.pack(side="left")
            self.sec.bind("<<ComboboxSelected>>", lambda e: self.refresh())
            ttk.Label(row5, text="   тактов в части:").pack(side="left")
            self.blk = ttk.Combobox(row5, state="readonly", width=6,
                                    values=["авто", "2", "4", "8", "16"])
            self.blk.current(0)
            self.blk.pack(side="left", padx=4)
            self.blk.bind("<<ComboboxSelected>>", lambda e: self.refresh())
            self.swap = tk.BooleanVar(value=False)
            ttk.Checkbutton(row5, text="  куплет и припев наоборот", variable=self.swap,
                            command=self.refresh).pack(side="left")
            ttk.Checkbutton(row5, text="  аккорды по аккомпанементу из файла", variable=self.acc,
                            command=self.refresh).pack(side="left")

            row6 = ttk.Frame(self, padding=(8, 0, 8, 6))
            row6.pack(fill="x")
            ttk.Checkbutton(row6, text="Строки по фразам (по паузам)", variable=self.phr,
                            command=self.refresh).pack(side="left")
            ttk.Checkbutton(row6, text="   сдвиг сетки тактов подобрать самой",
                            variable=self.lauto, command=self.on_lauto).pack(side="left")
            ttk.Label(row6, text="   сдвиг (восьмых):").pack(side="left")
            self.lshift_spin = ttk.Spinbox(row6, from_=0, to=15, width=3,
                                           textvariable=self.lshift, command=self.refresh,
                                           state="disabled")
            self.lshift_spin.pack(side="left")
            self.lshift.trace_add("write", lambda *a: self.refresh())

            mid = ttk.Frame(self, padding=(8, 0))
            mid.pack(fill="both", expand=True)
            self.out = tk.Text(mid, font=("Consolas", 16), wrap="none", undo=True)
            ys = ttk.Scrollbar(mid, orient="vertical", command=self.out.yview)
            xs = ttk.Scrollbar(mid, orient="horizontal", command=self.out.xview)
            self.out.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
            ys.pack(side="right", fill="y")
            xs.pack(side="bottom", fill="x")
            self.out.pack(side="left", fill="both", expand=True)

            bottom = ttk.Frame(self, padding=8)
            bottom.pack(fill="x")
            ttk.Button(bottom, text="Копировать", command=self.copy).pack(side="left")
            ttk.Button(bottom, text="Сохранить в .txt…", command=self.save).pack(side="left", padx=6)
            self.status = ttk.Label(bottom, text="Откройте MIDI-файл")
            self.status.pack(side="left", padx=10)

        def on_lauto(self):
            self.lshift_spin.config(state="disabled" if self.lauto.get() else "normal")
            self.refresh()

        def on_auto(self):
            self.shift_spin.config(state="disabled" if self.auto.get() else "normal")
            self.refresh()

        def open_file(self):
            path = filedialog.askopenfilename(
                title="Выберите MIDI-файл",
                filetypes=[("MIDI", "*.mid *.midi *.kar"), ("Все файлы", "*.*")])
            if not path:
                return
            try:
                self.tpb, self.timesig, parts = parse_midi(path)
            except Exception as e:
                messagebox.showerror("Ошибка", "Не удалось прочитать файл:\n%s" % e)
                return
            parts = {k: v for k, v in parts.items() if v["notes"]}
            if not parts:
                messagebox.showerror("Ошибка", "В файле не нашлось нот.")
                return
            self.parts = parts
            self.path = path
            self.file_label.config(text="  " + os.path.basename(path))
            self.keys = sorted(parts)
            labels = []
            for k in self.keys:
                p = parts[k]
                po, rp, diff = track_stats(p["notes"], self.tpb)
                labels.append("%d/%d  %s  (нот %d, разных %d, повторов %d%%, аккордов %d%%)" % (
                    k[0], k[1] + 1, p["name"] or "без названия", len(p["notes"]),
                    diff, round(100 * rp), round(100 * po)))
            self.track_box["values"] = labels
            guess = guess_melody_track(parts, self.tpb)
            self.track_box.current(self.keys.index(guess))
            self.refresh()

        def refresh(self):
            if self._lock or not self.parts:
                return
            try:
                pickup = self.pickup.get()
                octave_adj = self.octave.get()
                bars = self.bars.get()
                key = self.keys[self.track_box.current()]
                melody = make_melody(self.parts[key]["notes"], self.tpb)
                accomp = []
                if self.acc.get():
                    for k2, p2 in self.parts.items():
                        if k2 != key:
                            accomp += p2["notes"]
                if self.merge.get():
                    melody = merge_repeats(melody, self.tpb)
                if not melody:
                    return
                if self.auto.get():
                    shift = pick_shift([p for _, _, p in melody])
                    self._lock = True
                    self.shift.set(shift)
                    self._lock = False
                else:
                    shift = self.shift.get()
                if self.lauto.get():
                    ls = auto_line_shift(melody, self.tpb, self.timesig, pickup * self.tpb)
                    self._lock = True
                    self.lshift.set(ls)
                    self._lock = False
                else:
                    ls = self.lshift.get()
                text, stats = build_text(melody, self.tpb, self.timesig,
                                         shift, pickup, bars, self.show_bars.get(),
                                         self.fmt.current(), self.left.current() == 0,
                                         self.sec.current() == 1,
                                         0 if self.blk.current() == 0 else int(self.blk.get()),
                                         self.swap.get(), octave_adj, accomp,
                                         ls * (self.tpb // 2), self.phr.get())
            except (tk.TclError, ValueError):
                return                          # в поле сейчас что-то недописано
            self.out.delete("1.0", "end")
            self.out.insert("1.0", text)
            self.status.config(text=stats)

        def copy(self):
            self.clipboard_clear()
            self.clipboard_append(self.out.get("1.0", "end"))

        def save(self):
            path = filedialog.asksaveasfilename(
                defaultextension=".txt", filetypes=[("Текст", "*.txt")],
                initialfile=os.path.splitext(os.path.basename(self.path or "melody"))[0] + ".txt")
            if path:
                with open(path, "w", encoding="utf-8") as f:
                    f.write(self.out.get("1.0", "end"))

    App().mainloop()


if __name__ == "__main__":
    run_gui()
