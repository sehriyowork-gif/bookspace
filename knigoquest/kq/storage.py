"""Хранение книг на диске: data/books/<id>/{meta,book,analysis,results}.json."""
import json
import os
import shutil
import time
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data" / "books"

_cache = {}


def book_dir(book_id):
    return DATA_DIR / book_id


def _read(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def _write(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    for attempt in range(5):
        try:
            os.replace(tmp, path)
            break
        except PermissionError:  # Windows: файл в этот момент читают
            if attempt == 4:
                raise
            time.sleep(0.05)
    _cache.pop(path, None)


def _read_cached(path):
    try:
        mtime = path.stat().st_mtime
    except FileNotFoundError:
        return None
    hit = _cache.get(path)
    if hit and hit[0] == mtime:
        return hit[1]
    data = _read(path)
    _cache[path] = (mtime, data)
    return data


def get_meta(book_id):
    return _read(book_dir(book_id) / "meta.json")


def save_meta(meta):
    _write(book_dir(meta["id"]) / "meta.json", meta)


def list_books():
    if not DATA_DIR.exists():
        return []
    metas = [get_meta(p.name) for p in DATA_DIR.iterdir() if p.is_dir()]
    return sorted((m for m in metas if m), key=lambda m: m["created"], reverse=True)


def save_book(book_id, book):
    _write(book_dir(book_id) / "book.json", book)


def load_book(book_id):
    return _read_cached(book_dir(book_id) / "book.json")


def save_analysis(book_id, analysis):
    _write(book_dir(book_id) / "analysis.json", analysis)


def load_analysis(book_id):
    return _read_cached(book_dir(book_id) / "analysis.json")


def get_results(book_id):
    return _read(book_dir(book_id) / "results.json", [])


def add_result(book_id, result):
    results = get_results(book_id)
    results.append(result)
    _write(book_dir(book_id) / "results.json", results[-200:])


def delete_book(book_id):
    shutil.rmtree(book_dir(book_id), ignore_errors=True)
