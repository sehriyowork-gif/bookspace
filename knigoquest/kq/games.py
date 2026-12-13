"""Генерация вопросов из результатов разбора книги.

Каждый вопрос — словарь:
  kind     — тип игры
  prompt   — что спрашиваем
  body     — текст из книги (может быть None)
  options  — варианты ответа
  answer   — номер правильного варианта
  reveal   — фрагмент книги для показа после ответа: [[текст, выделить?], ...]
  note     — пояснение к ответу
  where    — название главы
Все вопросы строятся только по главам до `upto` включительно, и в варианты
попадают только герои, которые уже появились к этому месту, — без спойлеров.
"""
import math
import random

GAMES = {
    "fill": {
        "title": "Кто пропущен?",
        "desc": "Из предложения убрали имя героя. Вспомни, о ком речь.",
    },
    "who_said": {
        "title": "Кто это сказал?",
        "desc": "Реплика из книги — угадай, чья она.",
    },
    "which_chapter": {
        "title": "Из какой главы?",
        "desc": "Определи, в какой главе встречается это предложение.",
    },
    "find_lie": {
        "title": "Найди подделку",
        "desc": "В одном из трёх предложений подменили героя. Найди его.",
    },
    "mix": {
        "title": "Всё вперемешку",
        "desc": "Вопросы из всех игр сразу.",
    },
}

MIN_OPTIONS = 4


class NotEnoughData(Exception):
    pass


class _Context:
    def __init__(self, book, analysis, upto, rng):
        self.rng = rng
        self.upto = upto
        self.titles = [ch["title"] for ch in book["chapters"]]
        self.chars = analysis["characters"]
        self.visible = [c for c in self.chars if c["first_ch"] <= upto]
        self.speakers = [c for c in self.visible if c["speaks"] > 0]
        self.sentences = [s for s in analysis["sentences"] if s["ch"] <= upto]
        self.with_ents = [s for s in self.sentences
                          if any(self.chars[e[2]]["first_ch"] <= upto for e in s["ents"])]
        self.quotes = [q for q in analysis["quotes"]
                       if q["ch"] <= upto and self.chars[q["speaker"]]["first_ch"] <= upto]
        self.used = set()

    def conflicts(self, a, b):
        """Один и тот же человек под разными именами («Маша» и «Марья Ивановна»)."""
        return a["id"] == b["id"] or bool(set(a["base"]) & set(b["base"]))

    def distractors(self, answer_id, k=3, chapter=None, pool=None, exclude=()):
        answer = self.chars[answer_id]
        blocked = [answer] + [self.chars[i] for i in exclude]
        cands = [c for c in (pool if pool is not None else self.visible)
                 if not any(self.conflicts(c, b) for b in blocked)]
        if answer["gender"]:
            same = [c for c in cands if c["gender"] == answer["gender"]]
            if len(same) >= k:
                cands = same

        chosen = []
        while cands and len(chosen) < k:
            weights = [1 + math.log(c["mentions"])
                       + (4 if chapter is not None and str(chapter) in c["chapters"] else 0)
                       for c in cands]
            pick = self.rng.choices(cands, weights=weights)[0]
            chosen.append(pick)
            cands = [c for c in cands if not self.conflicts(c, pick)]
        return chosen if len(chosen) == k else None


def _mark_parts(text, spans):
    parts, pos = [], 0
    for s, e in sorted(spans):
        if s < pos:
            continue
        if s > pos:
            parts.append([text[pos:s], False])
        parts.append([text[s:e], True])
        pos = e
    if pos < len(text):
        parts.append([text[pos:], False])
    return parts


def _crop(text, start, end, around=280):
    """Длинный абзац обрезается вокруг выделенного места."""
    left = max(0, start - around)
    right = min(len(text), end + around)
    if left > 0:
        left = text.rfind(" ", 0, left) + 1
    if right < len(text):
        right = text.find(" ", right) if text.find(" ", right) != -1 else len(text)
    prefix = "… " if left > 0 else ""
    suffix = " …" if right < len(text) else ""
    shift = len(prefix) - left
    return prefix + text[left:right] + suffix, start + shift, end + shift


def _options(rng, correct, wrong):
    options = [correct] + wrong
    rng.shuffle(options)
    return options, options.index(correct)


# ---------- игры ----------

def _q_fill(ctx):
    pool = [s for s in ctx.with_ents if s["text"] not in ctx.used]
    ctx.rng.shuffle(pool)
    for s in pool:
        cids = [e[2] for e in s["ents"] if ctx.chars[e[2]]["first_ch"] <= ctx.upto]
        cid = ctx.rng.choice(cids)
        wrong = ctx.distractors(cid, chapter=s["ch"])
        if not wrong:
            continue
        spans = [(e[0], e[1]) for e in s["ents"] if e[2] == cid]
        body = s["text"]
        for start, end in sorted(spans, reverse=True):
            body = body[:start] + "___" + body[end:]
        options, answer = _options(ctx.rng, ctx.chars[cid]["name"], [c["name"] for c in wrong])
        ctx.used.add(s["text"])
        return {
            "kind": "fill",
            "prompt": "Кто пропущен в этом предложении?",
            "body": body,
            "options": options,
            "answer": answer,
            "reveal": _mark_parts(s["text"], spans),
            "note": "",
            "where": ctx.titles[s["ch"]],
        }
    return None


def _q_who_said(ctx):
    pool = [q for q in ctx.quotes if q["text"] not in ctx.used]
    ctx.rng.shuffle(pool)
    for q in pool:
        cid = q["speaker"]
        wrong = ctx.distractors(cid, chapter=q["ch"], pool=ctx.speakers)
        if not wrong:
            wrong = ctx.distractors(cid, chapter=q["ch"])
        if not wrong:
            continue
        options, answer = _options(ctx.rng, ctx.chars[cid]["name"], [c["name"] for c in wrong])
        ctx.used.add(q["text"])
        para, start, end = _crop(q["para"], *q["mark"])
        return {
            "kind": "who_said",
            "prompt": "Кто это сказал?",
            "body": f"«{q['text']}»",
            "options": options,
            "answer": answer,
            "reveal": _mark_parts(para, [(start, end)]),
            "note": "",
            "where": ctx.titles[q["ch"]],
        }
    return None


def _q_which_chapter(ctx):
    chapters = list(range(ctx.upto + 1))
    if len(chapters) < MIN_OPTIONS:
        return None
    pool = [s for s in ctx.sentences if s["text"] not in ctx.used and 60 <= len(s["text"]) <= 250]
    # Предложения с героями запоминаются лучше — берём их чаще.
    pool.sort(key=lambda s: (not s["ents"], ctx.rng.random()))
    pool = pool[:max(1, len(pool) // 2)]
    if not pool:
        return None
    s = ctx.rng.choice(pool)
    others = [c for c in chapters if c != s["ch"]]
    weights = [1 / (abs(c - s["ch"]) ** 0.7) for c in others]
    wrong = set()
    while len(wrong) < MIN_OPTIONS - 1:
        wrong.add(ctx.rng.choices(others, weights=weights)[0])
    picked = sorted(wrong | {s["ch"]})
    ctx.used.add(s["text"])
    return {
        "kind": "which_chapter",
        "prompt": "Из какой главы это предложение?",
        "body": s["text"],
        "options": [ctx.titles[c] for c in picked],
        "answer": picked.index(s["ch"]),
        "reveal": [[s["text"], False]],
        "note": "",
        "where": ctx.titles[s["ch"]],
    }


def _forge(ctx, s):
    """Подменяет одного героя в предложении другим того же рода,
    сохраняя падеж. Возвращает (поддельный текст, настоящий, поддельный герой)."""
    present = {e[2] for e in s["ents"]}
    targets = [cid for cid in present if ctx.chars[cid]["first_ch"] <= ctx.upto]
    ctx.rng.shuffle(targets)
    for cid in targets:
        ents = sorted((e for e in s["ents"] if e[2] == cid), reverse=True)
        original = ctx.chars[cid]
        cands = [c for c in ctx.visible
                 if c["gender"] and c["gender"] == original["gender"]
                 and not any(ctx.conflicts(c, ctx.chars[p]) for p in present)]
        ctx.rng.shuffle(cands)
        for repl in cands[:10]:
            text = s["text"]
            ok = True
            for start, end, _, case, words in ents:
                table = repl["cases"]["short" if words == 1 else "name"]
                form = table.get(case or "Nom")
                if not form:
                    ok = False
                    break
                if text[start:end].isupper():
                    form = form.upper()
                text = text[:start] + form + text[end:]
            if ok and text != s["text"]:
                return text, original, repl
    return None


def _q_find_lie(ctx):
    pool = [s for s in ctx.with_ents if s["text"] not in ctx.used and len(s["text"]) <= 220]
    if len(pool) < 3:
        return None
    ctx.rng.shuffle(pool)
    for fake_src in pool[:30]:
        forged = _forge(ctx, fake_src)
        if not forged:
            continue
        fake_text, original, repl = forged
        same_ch = [s for s in pool if s is not fake_src and s["ch"] == fake_src["ch"]]
        others = same_ch if len(same_ch) >= 2 else [s for s in pool if s is not fake_src]
        real = ctx.rng.sample(others, 2)
        options, answer = _options(ctx.rng, fake_text, [r["text"] for r in real])
        for s in real + [fake_src]:
            ctx.used.add(s["text"])
        spans = [(e[0], e[1]) for e in fake_src["ents"] if e[2] == original["id"]]
        return {
            "kind": "find_lie",
            "prompt": "В одном предложении подменили героя. Какое из них — подделка?",
            "body": None,
            "options": options,
            "answer": answer,
            "reveal": _mark_parts(fake_src["text"], spans),
            "note": f"На самом деле там был не {repl['name']}, а {original['name']}."
                    if original["gender"] == "m" else
                    f"На самом деле там была не {repl['name']}, а {original['name']}.",
            "where": ctx.titles[fake_src["ch"]],
        }
    return None


MAKERS = {
    "fill": _q_fill,
    "who_said": _q_who_said,
    "which_chapter": _q_which_chapter,
    "find_lie": _q_find_lie,
}


def make_quiz(book, analysis, game, upto, count=10, seed=None):
    upto = max(0, min(upto, len(book["chapters"]) - 1))
    rng = random.Random(seed)
    ctx = _Context(book, analysis, upto, rng)
    kinds = list(MAKERS) if game == "mix" else [game]
    if game not in GAMES:
        raise ValueError(game)

    questions = []
    failed = set()
    i = 0
    while len(questions) < count and len(failed) < len(kinds):
        kind = kinds[i % len(kinds)] if game != "mix" else rng.choice([k for k in kinds if k not in failed])
        i += 1
        if kind in failed:
            continue
        q = MAKERS[kind](ctx)
        if q is None:
            failed.add(kind)
        else:
            questions.append(q)
    if not questions:
        raise NotEnoughData("В выбранных главах слишком мало материала для этой игры. "
                            "Попробуй другую игру или открой больше глав.")
    return questions


def available_games(book, analysis, upto):
    """Какие игры можно запустить при таком ограничении глав."""
    ctx = _Context(book, analysis, upto, random.Random(0))
    result = {}
    for kind, maker in MAKERS.items():
        result[kind] = maker(ctx) is not None
        ctx.used.clear()
    result["mix"] = any(result.values())
    return result
