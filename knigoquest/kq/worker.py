"""Фоновая обработка загруженных книг: по одной за раз, чтобы не грузить процессор."""
import logging
import queue
import threading

from . import storage
from .analysis import analyze
from .parsing import BookError, read_book

log = logging.getLogger(__name__)

_queue = queue.Queue()
_progress = {}
_started = False
_lock = threading.Lock()


def progress(book_id):
    return _progress.get(book_id, 0.0)


def enqueue(book_id):
    meta = storage.get_meta(book_id)
    meta.update(status="queued", error=None)
    storage.save_meta(meta)
    _progress[book_id] = 0.0
    _queue.put(book_id)


def start():
    """Запускает рабочий поток и дообрабатывает книги, прерванные перезапуском."""
    global _started
    with _lock:
        if _started:
            return
        _started = True
    threading.Thread(target=_run, daemon=True, name="book-worker").start()
    for meta in storage.list_books():
        if meta["status"] in ("queued", "parsing", "analyzing"):
            enqueue(meta["id"])


def _run():
    while True:
        book_id = _queue.get()
        try:
            _process(book_id)
        except Exception:
            log.exception("Ошибка при обработке книги %s", book_id)
            meta = storage.get_meta(book_id)
            if meta:
                meta.update(status="error", error="Не получилось обработать книгу. "
                                                  "Попробуй другой файл или формат.")
                storage.save_meta(meta)
        finally:
            _progress.pop(book_id, None)


def _process(book_id):
    meta = storage.get_meta(book_id)
    if meta is None:
        return  # книгу удалили, пока она ждала очереди

    meta["status"] = "parsing"
    storage.save_meta(meta)
    try:
        book = read_book(storage.book_dir(book_id) / meta["source"], meta["filename"])
    except BookError as exc:
        meta.update(status="error", error=str(exc))
        storage.save_meta(meta)
        return
    storage.save_book(book_id, book)

    meta.update(status="analyzing", title=book["title"], author=book["author"],
                chapters=len(book["chapters"]))
    storage.save_meta(meta)

    def report(share):
        _progress[book_id] = share

    analysis = analyze(book, report)
    storage.save_analysis(book_id, analysis)

    words = sum(len(p.split()) for ch in book["chapters"] for p in ch["paragraphs"])
    meta.update(status="ready", words=words,
                characters=len(analysis["characters"]),
                quotes=len(analysis["quotes"]))
    storage.save_meta(meta)
