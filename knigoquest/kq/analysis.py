"""Разбор текста книги без ИИ: герои, их формы имени, предложения и реплики.

Natasha находит имена (NER) и определяет падеж/род, pymorphy2 приводит
имена к начальной форме и склоняет их. Всё остальное — правила.
"""
import re
import threading
from collections import Counter, defaultdict

MIN_MENTIONS = 3
SENT_MIN, SENT_MAX = 40, 300
QUOTE_MIN, QUOTE_MAX = 20, 350

UD_TO_PYMORPHY = {"Nom": "nomn", "Gen": "gent", "Dat": "datv",
                  "Acc": "accs", "Ins": "ablt", "Loc": "loct"}
NAME_TAGS = {"Name", "Surn", "Patr"}
# Окончания, которые точно не бывают у именительного падежа имени.
OBLIQUE_RE = re.compile(r"(у|ю|ой|ей|ою|ею|ом|ем)$")

SPEECH_VERB_RE = re.compile(
    r"\b(сказа|говор|спроси|спрашива|ответи|отвеча|крикн|крича|закрича|вскрича|"
    r"прошепта|шепн|шепта|воскликн|восклица|проговори|произн[её]с|произнос|замети|"
    r"замеча|возрази|возража|пробормота|бормота|продолжа|добави|добавля|прибави|"
    r"прибавля|перебил|перебива|прерва|прерыва|повтори|промолви|молви|отозва|"
    r"подхвати|проворча|ворча|буркн|выговори|поясни|объясни|начал|заговори|"
    r"обратил|окликн|позва|зарев|рявкн|пропе|пищал|простона|вздохн|усмехн|"
    r"засмея|улыбн|кивн)", re.I)
DASH_SEP_RE = re.compile(r"\s+[—–]\s+")
QUOTE_RE = re.compile(r"«([^«»]{5,600})»")

# Уменьшительные имена → полные. Нужны, чтобы «Маша» и «Марья Ивановна»
# не попали в варианты ответа одного вопроса.
DIMINUTIVES = {
    "маша": "марья", "машенька": "марья", "мария": "марья", "петруша": "петр",
    "петя": "петр", "петенька": "петр", "саша": "александр", "сашенька": "александр",
    "александра": "александр", "наташа": "наталья", "натали": "наталья",
    "наталия": "наталья", "коля": "николай", "николенька": "николай",
    "ваня": "иван", "ванюша": "иван", "ванька": "иван", "миша": "михаил",
    "мишенька": "михаил", "катя": "екатерина", "катенька": "екатерина",
    "аня": "анна", "анечка": "анна", "аннушка": "анна", "таня": "татьяна",
    "танечка": "татьяна", "оля": "ольга", "оленька": "ольга", "дуня": "авдотья",
    "дунечка": "авдотья", "евдокия": "авдотья", "соня": "софья", "софия": "софья",
    "лиза": "елизавета", "лизонька": "елизавета", "женя": "евгений",
    "евгения": "евгений", "володя": "владимир", "дима": "дмитрий",
    "митя": "дмитрий", "митенька": "дмитрий", "сережа": "сергей",
    "алеша": "алексей", "алешенька": "алексей", "федя": "федор",
    "гриша": "григорий", "паша": "павел", "павлуша": "павел", "палаша": "пелагея",
    "палашка": "пелагея", "вася": "василий",
    "костя": "константин", "родя": "родион", "дуняша": "авдотья",
    "андрюша": "андрей", "илюша": "илья", "лена": "елена", "леночка": "елена",
    "надя": "надежда", "люба": "любовь", "вера": "вера", "варя": "варвара",
    "глаша": "глафира", "тоня": "антонина", "нина": "нина", "шура": "александр",
    "степа": "степан", "сеня": "семен", "тема": "артем", "кира": "кирилл",
    "яша": "яков", "гаврила": "гавриил", "ганя": "гавриил", "лева": "лев",
    "левушка": "лев", "тимоша": "тимофей", "фома": "фома",
}

_nlp = None
_nlp_lock = threading.Lock()


def _load_nlp():
    global _nlp
    with _nlp_lock:
        if _nlp is None:
            # natasha импортируется раньше pymorphy2: она чинит его
            # совместимость с новыми версиями Python.
            from natasha import (MorphVocab, NewsEmbedding, NewsMorphTagger,
                                 NewsNERTagger, Segmenter)
            from pymorphy2 import MorphAnalyzer
            emb = NewsEmbedding()
            _nlp = {
                "segmenter": Segmenter(),
                "morph_vocab": MorphVocab(),
                "morph": NewsMorphTagger(emb),
                "ner": NewsNERTagger(emb),
                "pymorphy": MorphAnalyzer(),
            }
    return _nlp


def analyze(book, progress=lambda share: None):
    nlp = _load_nlp()
    from natasha import Doc

    total_chars = sum(len(p) for ch in book["chapters"] for p in ch["paragraphs"]) or 1
    done_chars = 0

    mentions = []    # {ch, start, stop, key, surface, case, gender, words}
    sentences = []   # (глава, начало, конец)
    paragraphs = []  # (глава, начало, конец)
    texts = []

    for ch_i, chapter in enumerate(book["chapters"]):
        offset = 0
        for p in chapter["paragraphs"]:
            paragraphs.append((ch_i, offset, offset + len(p)))
            offset += len(p) + 1
        text = "\n".join(chapter["paragraphs"])
        texts.append(text)

        doc = Doc(text)
        doc.segment(nlp["segmenter"])
        doc.tag_morph(nlp["morph"])
        doc.tag_ner(nlp["ner"])
        for sent in doc.sents:
            sentences.append((ch_i, sent.start, sent.stop))
        for span in doc.spans:
            if span.type == "PER":
                m = _mention(span, ch_i, nlp)
                if m:
                    mentions.append(m)

        done_chars += len(text)
        progress(done_chars / total_chars)

    key_to_char, characters = _group_names(mentions, nlp["pymorphy"])
    _add_inflections(characters, mentions, key_to_char, nlp["pymorphy"])

    by_chapter = defaultdict(list)
    for m in mentions:
        cid = key_to_char.get(m["key"])
        if cid is not None:
            by_chapter[m["ch"]].append((m["start"], m["stop"], cid, m["case"], m["words"]))
            chapters = characters[cid]["chapters"]
            chapters[m["ch"]] = chapters.get(m["ch"], 0) + 1

    sent_out = []
    for ch_i, start, stop in sentences:
        if not SENT_MIN <= stop - start <= SENT_MAX:
            continue
        text = texts[ch_i][start:stop]
        if "\n" in text:
            continue
        ents = [[s - start, e - start, cid, case, n]
                for s, e, cid, case, n in by_chapter[ch_i] if s >= start and e <= stop]
        sent_out.append({"ch": ch_i, "text": text, "ents": ents})

    quotes = []
    for ch_i, start, stop in paragraphs:
        para = texts[ch_i][start:stop]
        ents = [(s - start, e - start, cid) for s, e, cid, _, _ in by_chapter[ch_i]
                if s >= start and e <= stop]
        for quote in _extract_quotes(para, ents):
            quote["ch"] = ch_i
            quotes.append(quote)
            characters[quote["speaker"]]["speaks"] += 1

    for c in characters:
        c["first_ch"] = min(c["chapters"]) if c["chapters"] else 0
        c["chapters"] = {str(k): v for k, v in sorted(c["chapters"].items())}

    return {"characters": characters, "sentences": sent_out, "quotes": quotes}


# ---------- имена ----------

def _keep_yo(word, inflected):
    return inflected if "ё" in word.lower() else inflected.replace("ё", "е").replace("Ё", "Е")


def _title(word):
    return "-".join(part[:1].upper() + part[1:] for part in word.split("-"))


def _mention(span, ch_i, nlp):
    """Упоминание героя в начальной форме. Обычные слова, прилипшие к имени
    по краям («Тут Василиса Егоровна», «Капитан Миронов»), отбрасываются."""
    morph = nlp["pymorphy"]
    tokens = list(span.tokens)
    feats = tokens[0].feats or {}
    case = feats.get("Case")
    gender = feats.get("Gender")

    def is_plain_word(tok):
        parses = morph.parse(tok.text)
        return bool(parses) and parses[0].is_known and not any(NAME_TAGS & p.tag.grammemes for p in parses)

    while len(tokens) > 1 and is_plain_word(tokens[0]):
        tokens.pop(0)
    while len(tokens) > 1 and is_plain_word(tokens[-1]):
        tokens.pop()
    if len(tokens) == 1 and is_plain_word(tokens[0]):
        return None  # «Матушка», «Батюшка» — не имя

    span.normalize(nlp["morph_vocab"])
    natasha_words = (span.normal or "").split()
    natasha_by_text = dict(zip((t.text for t in span.tokens), natasha_words)) \
        if len(natasha_words) == len(span.tokens) else {}

    words = []
    for tok in tokens:
        word = tok.text
        tok_case = UD_TO_PYMORPHY.get((tok.feats or {}).get("Case") or case)
        named = [p for p in morph.parse(word) if NAME_TAGS & p.tag.grammemes]
        if gender:
            g = "masc" if gender == "Masc" else "femn"
            named = [p for p in named if g in p.tag.grammemes] or named
        if tok_case:
            named = [p for p in named if tok_case in p.tag.grammemes] or named
        normal = None
        if named:
            nominative = named[0].inflect({"nomn"})
            if nominative:
                normal = _keep_yo(word, _title(nominative.word))
        elif tok_case and tok_case != "nomn" and OBLIQUE_RE.search(word) \
                and natasha_by_text.get(word, word) == word:
            # Незнакомое словарю имя в косвенном падеже («Палашку»), которое
            # Natasha не смогла нормализовать: ставим в именительный сами.
            for p in morph.parse(word):
                if tok_case in p.tag.grammemes and p.inflect({"nomn"}):
                    normal = _keep_yo(word, _title(p.inflect({"nomn"}).word))
                    break
        words.append(normal or natasha_by_text.get(word) or word)

    key = _name_key(" ".join(words))
    if not key:
        return None
    return {"ch": ch_i, "start": tokens[0].start, "stop": tokens[-1].stop,
            "key": key, "surface": span.text[tokens[0].start - span.start:tokens[-1].stop - span.start],
            "case": case, "gender": gender, "words": len(tokens)}


def _name_key(normal):
    words = [w for w in normal.replace("ё", "е").replace("Ё", "Е").split() if w]
    if not words or any(not re.fullmatch(r"[А-ЯA-Zа-яa-z][а-яa-zА-ЯA-Z\-']*\.?", w) for w in words):
        return None
    words = [_title(w) for w in words]
    if any(len(w.rstrip(".")) < 2 for w in words):
        return None
    return " ".join(words)


def _base_token(word):
    """«Миронова» → «миронов», «Маша» → «марья», «Ивановна» → «иванович»."""
    w = word.lower().rstrip(".")
    w = DIMINUTIVES.get(w, w)
    for fem, masc in (("овна", "ович"), ("евна", "евич"), ("ична", "ич"),
                      ("ская", "ский"), ("цкая", "цкий"), ("ова", "ов"),
                      ("ева", "ев"), ("ина", "ин"), ("ына", "ын")):
        if w.endswith(fem) and len(w) > len(fem) + 2:
            return w[:-len(fem)] + masc
    return w


PATRONYMIC_RE = re.compile(r"(вна|ична|вич|ич)$")


def _dictionary_gender(name, morph):
    """Род по словарю: «Акулина Памфиловна» — женский, даже если NER ошибся."""
    votes = Counter()
    for word in name.split():
        if PATRONYMIC_RE.search(word.lower()):
            votes["f" if word.lower().endswith(("вна", "ична")) else "m"] += 2
            continue
        genders = {("m" if "masc" in p.tag.grammemes else "f")
                   for p in morph.parse(word)
                   if "Name" in p.tag.grammemes and p.is_known
                   and ({"masc", "femn"} & p.tag.grammemes)}
        if len(genders) == 1:
            votes[genders.pop()] += 1
    if len(votes) == 1:
        return next(iter(votes))
    return None


def _group_names(mentions, morph):
    """Склеивает формы одного героя: «Анна Павловна» → «Анна Павловна Шерер»,
    «Пьер» → «Пьер Безухов». Неоднозначные одиночные имена (например,
    фамилия, которую носят двое) отбрасываются."""
    counts = Counter(m["key"] for m in mentions)
    genders = defaultdict(Counter)
    for m in mentions:
        if m["gender"]:
            genders[m["key"]][m["gender"]] += 1

    multi = [k for k in counts if " " in k]
    root = {}
    for form in sorted(multi, key=lambda k: (-len(k.split()), -counts[k])):
        words = set(form.split())
        supersets = [g for g in multi if len(g.split()) > len(words) and words <= set(g.split())]
        if supersets:
            best = max(supersets, key=lambda g: counts[g])
            root[form] = root.get(best, best)
        else:
            root[form] = form

    for form in counts:
        if " " in form:
            continue
        holders = Counter()
        for m_form in multi:
            if form in m_form.split():
                holders[root[m_form]] += counts[m_form]
        if not holders:
            root[form] = form
            continue
        ranked = holders.most_common(2)
        if len(ranked) == 1 or ranked[0][1] >= 2 * ranked[1][1]:
            root[form] = ranked[0][0]
        else:
            root[form] = None

    # Остатки ошибок склонения: «Швабрина» (м. р.) сливается со «Швабрин».
    def majority_gender(form):
        g = genders[form].most_common(1)
        return g[0][0] if g else None

    lone = [f for f in counts if " " not in f and root.get(f) == f]
    for form in sorted(lone, key=lambda f: counts[f]):
        twins = [t for t in lone if t != form and root.get(t) == t
                 and _base_token(t) == _base_token(form)
                 and majority_gender(t) == majority_gender(form)
                 and counts[t] > counts[form]]
        if twins:
            root[form] = max(twins, key=lambda t: counts[t])

    groups = defaultdict(list)
    for form, r in root.items():
        if r is not None:
            groups[r].append(form)

    candidates = []
    for r, forms in groups.items():
        total = sum(counts[f] for f in forms)
        if total < MIN_MENTIONS:
            continue
        gender = _dictionary_gender(r, morph)
        g = Counter()
        for f in forms:
            g.update(genders[f])
        if g and not gender:
            top, n = g.most_common(1)[0]
            if n >= 0.7 * sum(g.values()):
                gender = {"Masc": "m", "Fem": "f"}.get(top)
        # Короткое имя — лучше имя или фамилия, а не отчество.
        singles = sorted((f for f in forms if " " not in f),
                         key=lambda f: (bool(PATRONYMIC_RE.search(f.lower())), -counts[f]))
        candidates.append({
            "name": r,
            "short": singles[0] if singles else r,
            "gender": gender,
            "forms": {f: counts[f] for f in sorted(forms, key=lambda f: -counts[f])},
            "base": sorted({_base_token(w) for f in forms for w in f.split()}),
            "mentions": total,
        })

    candidates.sort(key=lambda c: -c["mentions"])
    key_to_char = {}
    for cid, c in enumerate(candidates):
        c.update(id=cid, chapters={}, speaks=0)
        for f in c["forms"]:
            key_to_char[f] = cid
    return key_to_char, candidates


def _declinable_by_dictionary(name, morph):
    return all(word.endswith(".") or any(NAME_TAGS & p.tag.grammemes for p in morph.parse(word))
               for word in name.split())


def _inflect_name(name, case, gender, morph):
    out = []
    for word in name.split():
        if word.endswith("."):
            out.append(word)
            continue
        parses = [p for p in morph.parse(word) if NAME_TAGS & p.tag.grammemes]
        if gender:
            g = "masc" if gender == "m" else "femn"
            parses = [p for p in parses if g in p.tag.grammemes] or parses
        form = parses[0].inflect({case, "sing"}) if parses else None
        if not form:
            if case == "nomn":
                out.append(word)
                continue
            return None
        out.append(_keep_yo(word, _title(form.word)))
    return " ".join(out)


def _add_inflections(characters, mentions, key_to_char, morph):
    """Имя героя во всех падежах — чтобы в «Найди ложь» подставлять чужое
    имя грамматически правильно. Имена, которые знает словарь, склоняет
    pymorphy2. Для остальных («Бопре», «Юлай») берём формы, которые
    встретились в книге хотя бы дважды: так несклоняемые имена не портятся."""
    seen = defaultdict(Counter)
    for m in mentions:
        cid = key_to_char.get(m["key"])
        if cid is None or not m["case"]:
            continue
        c = characters[cid]
        for kind in ("short", "name"):
            if m["key"] == c[kind]:
                seen[(cid, kind, m["case"])][m["surface"]] += 1

    for c in characters:
        c["cases"] = {}
        for kind in ("short", "name"):
            table = {}
            by_dictionary = _declinable_by_dictionary(c[kind], morph)
            for ud, pm in UD_TO_PYMORPHY.items():
                if by_dictionary:
                    form = _inflect_name(c[kind], pm, c["gender"], morph)
                    if form:
                        table[ud] = form
                    continue
                observed = seen.get((c["id"], kind, ud))
                if observed:
                    surface, n = observed.most_common(1)[0]
                    if n >= 2:
                        table[ud] = surface
            c["cases"][kind] = table


# ---------- реплики ----------

def _speaker_in(segment_start, segment_end, ents):
    for s, e, cid in sorted(ents):
        if s >= segment_start and e <= segment_end:
            return cid, s, e
    return None


def _split_speech(text, base, ents):
    """«Речь, — сказал Пьер, — ещё речь.» → (речь, говорящий)."""
    bounds = [0]
    for m in DASH_SEP_RE.finditer(text):
        bounds += [m.start(), m.end()]
    bounds.append(len(text))
    segments = [(bounds[i], bounds[i + 1]) for i in range(0, len(bounds), 2)]
    if len(segments) < 2:
        return None
    a_start, a_end = segments[1]
    author = text[a_start:a_end]
    if len(author) > 150 or not SPEECH_VERB_RE.search(author):
        return None
    found = _speaker_in(base + a_start, base + a_end, ents)
    if not found:
        return None
    speech = ""
    for s, e in segments[::2]:
        piece = text[s:e].strip()
        if not piece:
            continue
        if speech:
            # «Со мною, — отвечал он. — Я обещался» → «Со мною. Я обещался»
            if piece[0].isupper() and speech.endswith(","):
                speech = speech[:-1] + "."
            speech += " "
        speech += piece
    return speech.strip(" ,"), found


def _extract_quotes(para, ents):
    results = []

    def add(speech, found):
        if speech and QUOTE_MIN <= len(speech) <= QUOTE_MAX:
            cid, s, e = found
            results.append({"text": speech, "speaker": cid,
                            "para": para, "mark": [s, e]})

    if para[:1] in "—–":
        body_start = len(para) - len(para[1:].lstrip(" —–"))
        res = _split_speech(para[body_start:], body_start, ents)
        if res:
            add(*res)
        return results

    for m in QUOTE_RE.finditer(para):
        inner, inner_start = m.group(1), m.start(1)
        res = _split_speech(inner, inner_start, ents)
        if res:
            add(*res)
            continue
        after = re.match(r"\s*,?\s*[—–]\s*([^—–«»]{3,150}?)(?=[.!?]|,\s*[—–]|$)", para[m.end():])
        if after and SPEECH_VERB_RE.search(after.group(1)):
            a_start = m.end() + after.start(1)
            found = _speaker_in(a_start, a_start + len(after.group(1)), ents)
            if found:
                add(inner.strip(" ,"), found)
                continue
        before = re.search(r"([^.!?»]{3,150}):\s*$", para[:m.start()])
        if before and SPEECH_VERB_RE.search(before.group(1)):
            found = _speaker_in(before.start(1), before.end(1), ents)
            if found:
                add(inner.strip(" ,"), found)
    return results
