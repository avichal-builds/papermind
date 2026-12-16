#!/usr/bin/env python3
"""Web app: accounts, PDF upload and chat with the PDF agent.

Run: python app.py   then open http://127.0.0.1:5000
"""

import os
import re
import secrets
import shutil
import sqlite3
import threading
import time
from functools import wraps
from pathlib import Path

from flask import Flask, g, jsonify, request, send_from_directory, session
from werkzeug.security import check_password_hash, generate_password_hash

import pdf_agent

BASE = Path(__file__).parent
DATA = Path(os.environ.get("PDF_APP_DATA", BASE / "data"))
MAX_UPLOAD_MB = 50
QUESTIONS_PER_DAY = int(os.environ.get("QUESTIONS_PER_DAY", "50"))
UPLOADS_PER_DAY = int(os.environ.get("UPLOADS_PER_DAY", "10"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, password TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS docs(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY, doc_id INTEGER NOT NULL, role TEXT NOT NULL,
    text TEXT NOT NULL DEFAULT '', activity TEXT, working INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS usage(user_id INTEGER NOT NULL, kind TEXT NOT NULL, at REAL NOT NULL);
"""


def connect():
    db = sqlite3.connect(DATA / "app.db", timeout=30)
    db.row_factory = sqlite3.Row
    return db


def execute(sql, *args):
    """One short write on its own connection (safe from worker threads)."""
    db = connect()
    try:
        with db:
            return db.execute(sql, args).lastrowid
    finally:
        db.close()


def init_storage():
    DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
    key_file = DATA / "secret_key"
    if not key_file.exists():
        key_file.write_text(secrets.token_hex(32))
        key_file.chmod(0o600)
    db = connect()
    with db:
        db.executescript(SCHEMA)
        # Answers cut off by a restart will never finish.
        db.execute("UPDATE messages SET working=0, activity=NULL, "
                   "text=text || ' (The server restarted. Please ask again.)' WHERE working=1")
    db.close()
    return key_file.read_text()


app = Flask(__name__, static_folder="static")
app.config.update(
    SECRET_KEY=init_storage(),
    MAX_CONTENT_LENGTH=MAX_UPLOAD_MB * 1024 * 1024,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Strict",
    SESSION_COOKIE_SECURE=os.environ.get("HTTPS") == "1",
)
ask_lock = threading.Lock()  # one running answer per PDF, and exact daily limits
failed_logins = {}


def db():
    if "db" not in g:
        g.db = connect()
    return g.db


@app.teardown_appcontext
def close_db(_):
    if "db" in g:
        g.pop("db").close()


def error(message, status=400):
    return jsonify(error=message), status


@app.before_request
def block_cross_site():
    # A custom header can't be sent by another website's form, so this stops CSRF.
    if request.method not in ("GET", "HEAD") and request.headers.get("X-App") != "pdf":
        return error("Request not allowed.", 403)


@app.errorhandler(413)
def too_large(_):
    return error(f"The file is larger than {MAX_UPLOAD_MB} MB.", 413)


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        user = db().execute("SELECT id, username FROM users WHERE id=?", (session.get("user_id"),)).fetchone()
        if not user:
            return error("Please log in first.", 401)
        g.user = user
        return view(*args, **kwargs)
    return wrapped


def own_doc(doc_id):
    """Every PDF lookup goes through here, so users only reach their own."""
    return db().execute("SELECT * FROM docs WHERE id=? AND user_id=?", (doc_id, g.user["id"])).fetchone()


def over_limit(kind, limit):
    count = db().execute("SELECT COUNT(*) FROM usage WHERE user_id=? AND kind=? AND at>?",
                         (g.user["id"], kind, time.time() - 86400)).fetchone()[0]
    return count >= limit


@app.get("/")
def index():
    return app.send_static_file("index.html")


def credentials():
    body = request.get_json(silent=True) or {}
    return str(body.get("username", "")).strip().lower(), str(body.get("password", ""))


@app.post("/api/register")
def register():
    username, password = credentials()
    if not re.fullmatch(r"[a-z0-9_.-]{3,30}", username):
        return error("Username must be 3-30 characters: a-z, 0-9, _ . -")
    if not 8 <= len(password) <= 128:
        return error("Password must be 8 to 128 characters.")
    try:
        user_id = execute("INSERT INTO users(username, password) VALUES(?,?)",
                          username, generate_password_hash(password))
    except sqlite3.IntegrityError:
        return error("That username is already taken.")
    session.clear()
    session["user_id"] = user_id
    return jsonify(username=username)


@app.post("/api/login")
def login():
    username, password = credentials()
    key = (request.remote_addr, username)
    recent = [t for t in failed_logins.get(key, []) if t > time.time() - 300]
    if len(recent) >= 5:
        return error("Too many failed attempts. Try again in 5 minutes.", 429)
    user = db().execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    if not user or not check_password_hash(user["password"], password):
        failed_logins[key] = recent + [time.time()]
        return error("Wrong username or password.", 401)
    failed_logins.pop(key, None)
    session.clear()
    session["user_id"] = user["id"]
    return jsonify(username=username)


@app.post("/api/logout")
def logout():
    session.clear()
    return jsonify(ok=True)


@app.get("/api/me")
@login_required
def me():
    return jsonify(username=g.user["username"])


@app.get("/api/docs")
@login_required
def list_docs():
    rows = db().execute("SELECT id, name FROM docs WHERE user_id=? ORDER BY id DESC", (g.user["id"],))
    return jsonify([dict(r) for r in rows])


def doc_folder(doc_id):
    return DATA / "uploads" / str(doc_id)


@app.post("/api/docs")
@login_required
def upload():
    file = request.files.get("file")
    if not file or not file.filename:
        return error("Choose a PDF.")
    if file.stream.read(1024).lstrip()[:4] != b"%PDF":
        return error("This does not look like a PDF.")
    file.stream.seek(0)
    # Keep Hindi and other letters; drop path separators and control characters.
    stem = re.sub(r'[\x00-\x1f/\\:*?"<>|]', "_", Path(file.filename).stem).strip(". ")
    name = stem.encode()[:150].decode(errors="ignore") or "document"
    name += ".pdf"
    with ask_lock:
        if over_limit("upload", UPLOADS_PER_DAY):
            return error("You have reached today's upload limit.", 429)
        execute("INSERT INTO usage VALUES(?,?,?)", g.user["id"], "upload", time.time())
    doc_id = execute("INSERT INTO docs(user_id, name) VALUES(?,?)", g.user["id"], name)
    doc_folder(doc_id).mkdir(parents=True, exist_ok=True)
    file.save(doc_folder(doc_id) / name)
    return jsonify(id=doc_id, name=name)


@app.delete("/api/docs/<int:doc_id>")
@login_required
def delete_doc(doc_id):
    with ask_lock:
        doc = own_doc(doc_id)
        if not doc:
            return error("PDF not found.", 404)
        if db().execute("SELECT 1 FROM messages WHERE doc_id=? AND working=1", (doc_id,)).fetchone():
            return error("Wait for the answer before deleting.", 409)
        for table, column in (("messages", "doc_id"), ("docs", "id")):
            execute(f"DELETE FROM {table} WHERE {column}=?", doc_id)
    shutil.rmtree(doc_folder(doc_id), ignore_errors=True)
    return jsonify(ok=True)


@app.get("/api/docs/<int:doc_id>/pdf")
@login_required
def view_pdf(doc_id):
    doc = own_doc(doc_id)
    if not doc:
        return error("PDF not found.", 404)
    return send_from_directory(doc_folder(doc_id).resolve(), doc["name"], mimetype="application/pdf")


@app.get("/api/docs/<int:doc_id>/messages")
@login_required
def messages(doc_id):
    if not own_doc(doc_id):
        return error("PDF not found.", 404)
    rows = db().execute("SELECT role, text, activity, working FROM messages WHERE doc_id=? ORDER BY id", (doc_id,))
    return jsonify(messages=[dict(r) for r in rows])


@app.post("/api/docs/<int:doc_id>/messages")
@login_required
def ask(doc_id):
    question = str((request.get_json(silent=True) or {}).get("text", "")).strip()
    if not question or len(question) > 8000:
        return error("A question must be 1 to 8000 characters.")
    with ask_lock:
        if not own_doc(doc_id):
            return error("PDF not found.", 404)
        if db().execute("SELECT 1 FROM messages WHERE doc_id=? AND working=1", (doc_id,)).fetchone():
            return error("The previous answer is still being written.", 409)
        if over_limit("question", QUESTIONS_PER_DAY):
            return error("You have reached today's question limit.", 429)
        execute("INSERT INTO usage VALUES(?,?,?)", g.user["id"], "question", time.time())
        execute("INSERT INTO messages(doc_id, role, text) VALUES(?,?,?)", doc_id, "user", question)
        answer_id = execute("INSERT INTO messages(doc_id, role, working) VALUES(?,?,1)", doc_id, "assistant")
    threading.Thread(target=answer, args=(doc_id, answer_id, question), daemon=True).start()
    return jsonify(ok=True), 202


def answer(doc_id, answer_id, question):
    """Background worker: get one answer from the agent and store it."""
    try:
        conn = connect()
        doc = conn.execute("SELECT * FROM docs WHERE id=?", (doc_id,)).fetchone()
        rows = conn.execute("SELECT role, text FROM messages WHERE doc_id=? AND id<? ORDER BY id",
                            (doc_id, answer_id - 1)).fetchall()  # everything before this question
        conn.close()
        execute("UPDATE messages SET activity=? WHERE id=?", "Reading the PDF", answer_id)
        text = pdf_agent.answer([doc_folder(doc_id) / doc["name"]], [(r["role"], r["text"]) for r in rows], question)
    except pdf_agent.AgentError as problem:
        app.logger.warning("Answer failed: %s", problem)
        text = str(problem)
    except Exception:
        app.logger.exception("Answer failed")
        text = "Could not get an answer. Try again shortly (app owner: check the server log)."
    execute("UPDATE messages SET text=?, working=0, activity=NULL WHERE id=?", text, answer_id)


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "5000")), threaded=True)
