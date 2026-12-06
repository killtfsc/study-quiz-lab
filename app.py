"""
Study Quiz Lab - an AI-assisted study companion.

Flask application: routes for authentication, quiz generation (Google Gemini),
quiz taking and grading, mastery analytics, and personalised review.
"""
import json
import os
import re
import secrets
from datetime import timedelta
from functools import wraps

from flask import (Flask, abort, flash, g, redirect, render_template, request,
                   session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

import db
import gemini

app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.environ.get("SECRET_KEY") or secrets.token_hex(32),
    PERMANENT_SESSION_LIFETIME=timedelta(days=7),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    # Only send the cookie over HTTPS when deployed (Render sets RENDER=true).
    SESSION_COOKIE_SECURE=bool(os.environ.get("RENDER")),
    MAX_CONTENT_LENGTH=200 * 1024,
)
app.teardown_appcontext(db.close_db)

with app.app_context():
    db.init_db()

LETTERS = "ABCD"
MAX_NOTES_CHARS = 12000
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,40}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


# ------------------------------------------------------------------ helpers
@app.before_request
def load_user_and_check_csrf():
    g.user = None
    uid = session.get("user_id")
    if uid:
        g.user = db.query("SELECT id, username, email FROM users WHERE id = ?", (uid,), one=True)
        if g.user is None:
            session.clear()
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    if request.method == "POST":
        token = request.form.get("csrf_token", "")
        if not secrets.compare_digest(token, session.get("csrf", "")):
            abort(400, description="Your form expired. Please go back, refresh and try again.")


@app.context_processor
def inject_globals():
    return {"csrf_token": session.get("csrf", ""), "LETTERS": LETTERS}


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.user is None:
            flash("Please sign in to continue.")
            return redirect(url_for("signin", next=request.path))
        return view(*args, **kwargs)
    return wrapped


def owned_quiz(quiz_id):
    quiz = db.query("SELECT * FROM quizzes WHERE id = ? AND user_id = ?",
                    (quiz_id, g.user["id"]), one=True)
    if quiz is None:
        abort(404)
    return quiz


def quiz_questions(quiz_id):
    rows = db.query("SELECT * FROM questions WHERE quiz_id = ? ORDER BY position", (quiz_id,))
    for r in rows:
        r["choices"] = [r["choice_a"], r["choice_b"], r["choice_c"], r["choice_d"]]
    return rows


def save_quiz(title, topic, source_text, difficulty, kind, questions):
    quiz_id = db.execute(
        "INSERT INTO quizzes (user_id, title, topic, source_text, difficulty, kind, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (g.user["id"], title, topic, source_text, difficulty, kind, db.now_iso()),
        returning_id=True,
    )
    for pos, q in enumerate(questions, start=1):
        a, b, c, d = q["choices"]
        db.execute(
            "INSERT INTO questions (quiz_id, position, prompt, choice_a, choice_b, choice_c, "
            "choice_d, correct_index, explanation, concept) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (quiz_id, pos, q["prompt"], a, b, c, d, q["correct_index"], q["explanation"], q["concept"]),
        )
    return quiz_id


def concept_mastery(user_id):
    rows = db.query(
        "SELECT q.concept AS concept, COUNT(*) AS total, SUM(a.is_correct) AS correct "
        "FROM answers a JOIN questions q ON a.question_id = q.id "
        "JOIN attempts t ON a.attempt_id = t.id WHERE t.user_id = ? GROUP BY q.concept",
        (user_id,),
    )
    for r in rows:
        r["correct"] = int(r["correct"] or 0)
        r["total"] = int(r["total"])
        r["pct"] = round(100 * r["correct"] / r["total"]) if r["total"] else 0
        r["level"] = "Mastered" if r["pct"] >= 85 else "Developing" if r["pct"] >= 60 else "Needs review"
    rows.sort(key=lambda r: (r["pct"], -r["total"]))
    return rows


# ------------------------------------------------------------------ public pages
@app.route("/")
def index():
    if g.user:
        return redirect(url_for("dashboard"))
    return render_template("index.html")


@app.route("/signup", methods=["GET", "POST"])
def signup():
    if g.user:
        return redirect(url_for("dashboard"))
    form = {"username": "", "email": ""}
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        confirm = request.form.get("confirm", "")
        form = {"username": username, "email": email}
        errors = []
        if not USERNAME_RE.match(username):
            errors.append("Username must be 3-40 characters: letters, numbers, . _ -")
        if not EMAIL_RE.match(email) or len(email) > 255:
            errors.append("Please enter a valid email address.")
        if len(password) < 8:
            errors.append("Password must be at least 8 characters.")
        if password != confirm:
            errors.append("Passwords do not match.")
        if not errors:
            if db.query("SELECT id FROM users WHERE LOWER(username) = LOWER(?)", (username,), one=True):
                errors.append("That username is already taken.")
            if db.query("SELECT id FROM users WHERE email = ?", (email,), one=True):
                errors.append("An account with that email already exists.")
        if errors:
            for e in errors:
                flash(e, "error")
        else:
            uid = db.execute(
                "INSERT INTO users (username, email, password_hash, created_at) VALUES (?, ?, ?, ?)",
                (username, email, generate_password_hash(password), db.now_iso()),
                returning_id=True,
            )
            session.clear()
            session.permanent = True
            session["user_id"] = uid
            flash(f"Welcome, {username}. Your account has been created.")
            return redirect(url_for("dashboard"))
    return render_template("signup.html", form=form)


@app.route("/signin", methods=["GET", "POST"])
def signin():
    if g.user:
        return redirect(url_for("dashboard"))
    identifier = ""
    if request.method == "POST":
        identifier = request.form.get("identifier", "").strip()
        password = request.form.get("password", "")
        user = db.query(
            "SELECT * FROM users WHERE LOWER(username) = LOWER(?) OR email = LOWER(?)",
            (identifier, identifier), one=True,
        )
        if user and check_password_hash(user["password_hash"], password):
            session.clear()  # prevent session fixation
            session.permanent = True
            session["user_id"] = user["id"]
            nxt = request.args.get("next", "")
            if not nxt.startswith("/") or nxt.startswith("//"):
                nxt = url_for("dashboard")
            return redirect(nxt)
        flash("Incorrect username/email or password.", "error")
    return render_template("signin.html", identifier=identifier)


@app.route("/signout", methods=["POST"])
def signout():
    session.clear()
    flash("You have been signed out.")
    return redirect(url_for("index"))


@app.route("/healthz")
def healthz():
    return {"status": "ok"}


# ------------------------------------------------------------------ main app
@app.route("/dashboard")
@login_required
def dashboard():
    uid = g.user["id"]
    stats = db.query(
        "SELECT COUNT(*) AS attempts, COALESCE(SUM(score), 0) AS correct, "
        "COALESCE(SUM(total), 0) AS answered FROM attempts WHERE user_id = ?", (uid,), one=True)
    stats = {k: int(v or 0) for k, v in stats.items()}
    stats["quizzes"] = int(db.query("SELECT COUNT(*) AS n FROM quizzes WHERE user_id = ?",
                                    (uid,), one=True)["n"])
    stats["accuracy"] = round(100 * stats["correct"] / stats["answered"]) if stats["answered"] else None
    recent = db.query(
        "SELECT t.id, t.score, t.total, t.created_at, q.title, q.kind FROM attempts t "
        "JOIN quizzes q ON t.quiz_id = q.id WHERE t.user_id = ? ORDER BY t.id DESC LIMIT 8", (uid,))
    for r in recent:
        r["pct"] = round(100 * r["score"] / r["total"]) if r["total"] else 0
    mastery = concept_mastery(uid)
    weak = [m for m in mastery if m["pct"] < 85]
    return render_template("dashboard.html", stats=stats, recent=recent,
                           mastery=mastery, weak=weak)


@app.route("/quiz/new", methods=["GET", "POST"])
@login_required
def new_quiz():
    form = {"topic": "", "notes": "", "difficulty": "intermediate", "count": 8}
    if request.method == "POST":
        form["topic"] = request.form.get("topic", "").strip()[:200]
        form["notes"] = request.form.get("notes", "").strip()
        form["difficulty"] = request.form.get("difficulty", "intermediate")
        try:
            form["count"] = int(request.form.get("count", 8))
        except ValueError:
            form["count"] = 8
        errors = []
        if len(form["topic"]) < 2:
            errors.append("Please enter a topic.")
        if len(form["notes"]) > MAX_NOTES_CHARS:
            errors.append(f"Notes are limited to {MAX_NOTES_CHARS:,} characters.")
        if form["difficulty"] not in gemini.DIFFICULTY_GUIDE:
            errors.append("Please choose a valid difficulty.")
        if not 3 <= form["count"] <= 15:
            errors.append("Number of questions must be between 3 and 15.")
        if errors:
            for e in errors:
                flash(e, "error")
        else:
            try:
                title, questions = gemini.generate_quiz(form["topic"], form["notes"],
                                                        form["difficulty"], form["count"])
            except gemini.GeminiError as exc:
                flash(str(exc), "error")
            else:
                quiz_id = save_quiz(title, form["topic"], form["notes"] or None,
                                    form["difficulty"], "standard", questions)
                if len(questions) < form["count"]:
                    flash(f"{form['count'] - len(questions)} malformed question(s) were discarded.")
                return redirect(url_for("take_quiz", quiz_id=quiz_id))
    return render_template("new_quiz.html", form=form, max_chars=MAX_NOTES_CHARS)


@app.route("/quiz/review", methods=["POST"])
@login_required
def review_quiz():
    uid = g.user["id"]
    weak = [m for m in concept_mastery(uid) if m["pct"] < 85][:6]
    if not weak:
        flash("No weak concepts yet. Take a quiz first, or you have mastered everything!")
        return redirect(url_for("dashboard"))
    missed_rows = db.query(
        "SELECT q.prompt, q.choice_a, q.choice_b, q.choice_c, q.choice_d, q.correct_index "
        "FROM answers a JOIN questions q ON a.question_id = q.id JOIN attempts t ON a.attempt_id = t.id "
        "WHERE t.user_id = ? AND a.is_correct = 0 ORDER BY a.id DESC LIMIT 8", (uid,))
    missed = [{"prompt": r["prompt"],
               "correct": [r["choice_a"], r["choice_b"], r["choice_c"], r["choice_d"]][r["correct_index"]]}
              for r in missed_rows]
    try:
        title, questions = gemini.generate_review_quiz(weak, missed, 8)
    except gemini.GeminiError as exc:
        flash(str(exc), "error")
        return redirect(url_for("dashboard"))
    topic = ", ".join(w["concept"] for w in weak[:3])
    quiz_id = save_quiz(title, f"Review: {topic}"[:200], None, "intermediate", "review", questions)
    return redirect(url_for("take_quiz", quiz_id=quiz_id))


@app.route("/quiz/<int:quiz_id>")
@login_required
def take_quiz(quiz_id):
    quiz = owned_quiz(quiz_id)
    return render_template("quiz.html", quiz=quiz, questions=quiz_questions(quiz_id))


@app.route("/quiz/<int:quiz_id>/submit", methods=["POST"])
@login_required
def submit_quiz(quiz_id):
    quiz = owned_quiz(quiz_id)
    questions = quiz_questions(quiz_id)
    graded = []
    for q in questions:
        raw = request.form.get(f"q{q['id']}")
        selected = int(raw) if raw in ("0", "1", "2", "3") else None
        graded.append((q["id"], selected, int(selected == q["correct_index"])))
    score = sum(c for _, _, c in graded)
    attempt_id = db.execute(
        "INSERT INTO attempts (quiz_id, user_id, score, total, created_at) VALUES (?, ?, ?, ?, ?)",
        (quiz["id"], g.user["id"], score, len(questions), db.now_iso()), returning_id=True)
    for qid, selected, correct in graded:
        db.execute("INSERT INTO answers (attempt_id, question_id, selected_index, is_correct) "
                   "VALUES (?, ?, ?, ?)", (attempt_id, qid, selected, correct))
    return redirect(url_for("attempt_results", attempt_id=attempt_id))


def load_attempt(attempt_id):
    attempt = db.query("SELECT * FROM attempts WHERE id = ? AND user_id = ?",
                       (attempt_id, g.user["id"]), one=True)
    if attempt is None:
        abort(404)
    quiz = owned_quiz(attempt["quiz_id"])
    rows = db.query(
        "SELECT q.*, a.selected_index, a.is_correct FROM answers a "
        "JOIN questions q ON a.question_id = q.id WHERE a.attempt_id = ? ORDER BY q.position",
        (attempt_id,))
    for r in rows:
        r["choices"] = [r["choice_a"], r["choice_b"], r["choice_c"], r["choice_d"]]
    return attempt, quiz, rows


@app.route("/attempt/<int:attempt_id>")
@login_required
def attempt_results(attempt_id):
    attempt, quiz, rows = load_attempt(attempt_id)
    pct = round(100 * attempt["score"] / attempt["total"]) if attempt["total"] else 0
    notes = json.loads(attempt["study_notes"]) if attempt["study_notes"] else None
    concepts = {}
    for r in rows:
        c = concepts.setdefault(r["concept"], [0, 0])
        c[0] += r["is_correct"]
        c[1] += 1
    return render_template("results.html", attempt=attempt, quiz=quiz, rows=rows, pct=pct,
                           notes=notes, concepts=concepts,
                           missed=sum(1 for r in rows if not r["is_correct"]))


@app.route("/attempt/<int:attempt_id>/notes", methods=["POST"])
@login_required
def attempt_notes(attempt_id):
    attempt, quiz, rows = load_attempt(attempt_id)
    missed = [{
        "concept": r["concept"], "prompt": r["prompt"],
        "selected": r["choices"][r["selected_index"]] if r["selected_index"] is not None else "(no answer)",
        "correct": r["choices"][r["correct_index"]],
    } for r in rows if not r["is_correct"]]
    if not missed:
        flash("You answered every question correctly - no notes needed.")
    else:
        try:
            notes = gemini.generate_study_notes(quiz["topic"], missed)
        except gemini.GeminiError as exc:
            flash(str(exc), "error")
        else:
            db.execute("UPDATE attempts SET study_notes = ? WHERE id = ?",
                       (json.dumps(notes), attempt_id))
    return redirect(url_for("attempt_results", attempt_id=attempt_id) + "#notes")


@app.route("/history")
@login_required
def history():
    quizzes = db.query(
        "SELECT q.id, q.title, q.topic, q.difficulty, q.kind, q.created_at, "
        "(SELECT COUNT(*) FROM questions WHERE quiz_id = q.id) AS n_questions, "
        "(SELECT COUNT(*) FROM attempts WHERE quiz_id = q.id) AS n_attempts, "
        "(SELECT MAX(score) FROM attempts WHERE quiz_id = q.id) AS best, "
        "(SELECT MAX(id) FROM attempts WHERE quiz_id = q.id) AS last_attempt "
        "FROM quizzes q WHERE q.user_id = ? ORDER BY q.id DESC", (g.user["id"],))
    return render_template("history.html", quizzes=quizzes)


@app.route("/quiz/<int:quiz_id>/delete", methods=["POST"])
@login_required
def delete_quiz(quiz_id):
    owned_quiz(quiz_id)
    db.execute("DELETE FROM quizzes WHERE id = ?", (quiz_id,))
    flash("Quiz deleted.")
    return redirect(url_for("history"))


# ------------------------------------------------------------------ errors
@app.errorhandler(400)
@app.errorhandler(404)
@app.errorhandler(500)
def handle_error(err):
    code = getattr(err, "code", 500)
    messages = {404: "The page you requested could not be found.",
                400: getattr(err, "description", "Bad request."),
                500: "Something went wrong on our end."}
    return render_template("error.html", code=code, message=messages.get(code, "Error")), code


if __name__ == "__main__":
    app.run(debug=True, port=int(os.environ.get("PORT", 5000)))
