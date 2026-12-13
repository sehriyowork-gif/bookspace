"""Книгоквест: загружаешь книгу — получаешь игры и вопросы по ней."""
import hashlib
import os
import random
import time
import warnings

from flask import (Flask, abort, flash, jsonify, redirect, render_template,
                   request, url_for)

from kq import storage, worker
from kq.games import GAMES, NotEnoughData, available_games, make_quiz
from kq.parsing import SUPPORTED, detect_ext

warnings.filterwarnings("ignore", message="pkg_resources is deprecated")

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 50 * 1024 * 1024
app.secret_key = os.environ.get("KQ_SECRET", os.urandom(16))

STATUS_TEXT = {
    "queued": "В очереди",
    "parsing": "Читаю файл",
    "analyzing": "Ищу героев и реплики",
    "ready": "Готово",
    "error": "Ошибка",
}


def _meta_or_404(book_id):
    meta = storage.get_meta(book_id)
    if not meta:
        abort(404)
    return meta


def _upto_arg(meta):
    last = meta.get("chapters", 1) - 1
    try:
        return max(0, min(int(request.args.get("upto", last)), last))
    except ValueError:
        return last


@app.get("/")
def index():
    return render_template("index.html", books=storage.list_books(),
                           formats=", ".join(e.lstrip(".").upper() for e in SUPPORTED),
                           status_text=STATUS_TEXT)


@app.post("/upload")
def upload():
    file = request.files.get("book")
    if not file or not file.filename:
        flash("Выбери файл с книгой.")
        return redirect(url_for("index"))
    ext = detect_ext(file.filename)
    if not ext:
        flash("Этот формат пока не поддерживается. Подойдут TXT, FB2, FB2.ZIP и EPUB.")
        return redirect(url_for("index"))

    data = file.read()
    if not data:
        flash("Файл пустой.")
        return redirect(url_for("index"))
    book_id = hashlib.sha1(data).hexdigest()[:12]

    meta = storage.get_meta(book_id)
    if meta and meta["status"] != "error":
        return redirect(url_for("book", book_id=book_id))

    folder = storage.book_dir(book_id)
    folder.mkdir(parents=True, exist_ok=True)
    source = "source" + ext
    (folder / source).write_bytes(data)
    storage.save_meta({
        "id": book_id,
        "filename": file.filename,
        "source": source,
        "title": file.filename,
        "author": "",
        "created": time.time(),
        "status": "queued",
        "error": None,
    })
    worker.enqueue(book_id)
    return redirect(url_for("book", book_id=book_id))


@app.get("/book/<book_id>")
def book(book_id):
    meta = _meta_or_404(book_id)
    if meta["status"] != "ready":
        return render_template("processing.html", meta=meta, status_text=STATUS_TEXT)
    book_data = storage.load_book(book_id)
    results = list(reversed(storage.get_results(book_id)))[:10]
    return render_template("book.html", meta=meta, games=GAMES,
                           chapters=[c["title"] for c in book_data["chapters"]],
                           results=results)


@app.get("/api/book/<book_id>/status")
def book_status(book_id):
    meta = _meta_or_404(book_id)
    return jsonify(status=meta["status"], text=STATUS_TEXT.get(meta["status"], ""),
                   progress=round(worker.progress(book_id), 3), error=meta.get("error"))


@app.get("/api/book/<book_id>/available")
def book_available(book_id):
    meta = _meta_or_404(book_id)
    if meta["status"] != "ready":
        abort(409)
    upto = _upto_arg(meta)
    book_data = storage.load_book(book_id)
    analysis = storage.load_analysis(book_id)
    characters = [{"name": c["name"],
                   "mentions": sum(n for ch, n in c["chapters"].items() if int(ch) <= upto)}
                  for c in analysis["characters"] if c["first_ch"] <= upto]
    characters.sort(key=lambda c: -c["mentions"])
    return jsonify(games=available_games(book_data, analysis, upto),
                   characters=characters[:15])


@app.get("/book/<book_id>/play")
def play(book_id):
    meta = _meta_or_404(book_id)
    if meta["status"] != "ready":
        return redirect(url_for("book", book_id=book_id))
    game = request.args.get("game", "mix")
    if game not in GAMES:
        abort(404)
    upto = _upto_arg(meta)
    try:
        count = max(3, min(int(request.args.get("count", 10)), 30))
    except ValueError:
        count = 10

    try:
        questions = make_quiz(storage.load_book(book_id), storage.load_analysis(book_id),
                              game, upto, count, seed=random.randrange(1 << 30))
    except NotEnoughData as exc:
        flash(str(exc))
        return redirect(url_for("book", book_id=book_id))
    return render_template("play.html", meta=meta, game=game, game_info=GAMES[game],
                           upto=upto, count=count, questions=questions)


@app.post("/api/book/<book_id>/results")
def save_result(book_id):
    _meta_or_404(book_id)
    data = request.get_json(silent=True) or {}
    try:
        if data.get("game") not in GAMES:
            abort(400)
        result = {
            "game": data["game"],
            "upto": int(data["upto"]),
            "score": int(data["score"]),
            "total": int(data["total"]),
            "time": time.time(),
        }
    except (KeyError, TypeError, ValueError):
        abort(400)
    if not 0 <= result["score"] <= result["total"] or result["total"] <= 0:
        abort(400)
    storage.add_result(book_id, result)
    return jsonify(ok=True)


@app.post("/book/<book_id>/delete")
def delete(book_id):
    _meta_or_404(book_id)
    storage.delete_book(book_id)
    flash("Книга удалена.")
    return redirect(url_for("index"))


@app.errorhandler(413)
def too_large(_):
    flash("Файл слишком большой (максимум 50 МБ).")
    return redirect(url_for("index"))


@app.template_filter("datetime")
def format_datetime(ts):
    return time.strftime("%d.%m.%Y %H:%M", time.localtime(ts))


@app.template_filter("plural")
def plural(n, forms):
    """{{ 5 | plural('глава,главы,глав') }} → «5 глав»."""
    one, few, many = forms.split(",")
    n = int(n)
    if n % 10 == 1 and n % 100 != 11:
        word = one
    elif 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        word = few
    else:
        word = many
    return f"{n} {word}"


@app.before_request
def start_worker():
    # Запуск при первом запросе, а не при импорте: с перезагрузчиком Flask
    # модуль загружается дважды, а рабочий поток нужен один.
    worker.start()


if __name__ == "__main__":
    app.run(debug=True, port=5000)
