# Study Quiz Lab

An AI-assisted study companion. Students paste their own lecture notes (or name a topic), and
**Google Gemini** generates a structured multiple-choice quiz. The app grades the quiz on the server,
stores every answer, tracks accuracy **concept by concept**, and then uses Gemini again to write
**targeted review quizzes** and **personalised study notes** for the concepts the student keeps missing.

- **Live app:** `https://<your-app>.onrender.com` *(replace after deploying)*
- **Test account:** username `test`, password `test`

---

## Why this is more than an AI wrapper

A chatbot like ChatGPT can write a quiz, but it cannot:

| Capability | ChatGPT | Study Quiz Lab |
|---|---|---|
| Grade answers reliably and keep a permanent record | ✗ | ✓ (server-side grading, stored in DB) |
| Measure accuracy per concept across many quizzes | ✗ | ✓ (Concept Mastery table) |
| Decide *what* you should study next | ✗ | ✓ (weakest concepts ranked automatically) |
| Generate new questions aimed at past mistakes | Only if you manually copy them back in | ✓ one click ("Review weakest concepts") |
| Diagnose the misconception behind *your* wrong answer | ✗ | ✓ (study notes use the option you chose) |

Gemini output is also **validated** before use: malformed questions (wrong number of choices,
duplicate choices, out-of-range answer index, duplicates) are discarded rather than shown.

---

## Features

1. **Sign up / Sign in / Sign out**
   - Username + email + password registration with validation (unique username/email,
     valid email format, password ≥ 8 chars, confirmation match).
   - Sign in with username *or* email.
   - Passwords hashed with Werkzeug (`scrypt`/PBKDF2); plain-text passwords are never stored.
   - Signed, HTTP-only, SameSite=Lax session cookies (Secure on HTTPS); 7-day sessions;
     the session is regenerated at login to prevent session fixation.
   - CSRF token on every form.
   - All main pages require login (`@login_required`); every quiz/attempt query checks the owner,
     so users cannot view each other's data (returns 404).
2. **Quiz generator** – topic, optional study material (up to 12,000 chars), difficulty
   (introductory / intermediate / advanced, each with its own question style) and 3–15 questions.
3. **Quiz taking** – accessible radio-button choices, answered-count indicator, warning before
   submitting with unanswered questions.
4. **Results page** – score, per-concept breakdown, full answer key showing your answer vs the
   correct answer, and an explanation for each question (footnote style).
5. **Personalised study notes** – Gemini receives the questions you missed *and the wrong option you
   picked*, and writes notes correcting that specific misconception plus a mnemonic. Saved to the attempt.
6. **Dashboard** – totals, overall accuracy, *Concept Mastery* table (Mastered ≥ 85%,
   Developing ≥ 60%, Needs review), and recent attempts.
7. **Targeted review quiz** – builds a new quiz from your up-to-6 weakest concepts and your
   most recent wrong answers, without repeating the original questions.
8. **Archive** – every quiz with attempts and best score; retake, view last result, or delete
   (cascades to its questions, attempts and answers).
9. **Error handling** – friendly messages for missing API key, timeouts, rate limits (429), bad key
   (401/403), safety blocks, unparseable JSON, and automatic fallback to another Gemini model if the
   configured model returns 404. Custom 400/404/500 pages.
10. **Responsive academic design** – minimal dark black-and-white theme, Times serif text, plain links and rules;
    layouts collapse for phones.

---

## Tech stack

| Layer | Technology |
|---|---|
| Backend | Python 3, Flask 3 |
| Frontend | Server-rendered Jinja2 templates, hand-written CSS, a little vanilla JS |
| Database | PostgreSQL in production (`psycopg2`), SQLite locally |
| AI API | **Google Gemini API** (`generateContent` REST endpoint, model `gemini-3.5-flash` by default) with JSON-schema structured output |
| Server | Gunicorn |
| Hosting | Render (web service), Neon or Render PostgreSQL (database) |

### Project structure

```
app.py            Flask routes: auth, quizzes, grading, analytics
db.py             Database connection, schema, helpers, test-account seeding
gemini.py         Gemini API client, prompts, JSON schemas, response validation
templates/        Jinja2 HTML templates
static/style.css  Academic black & white stylesheet
requirements.txt  Python dependencies
render.yaml       Render deployment blueprint
```

---

## Database schema

```
users
  id             SERIAL / INTEGER  PRIMARY KEY
  username       VARCHAR(40)  UNIQUE NOT NULL
  email          VARCHAR(255) UNIQUE NOT NULL
  password_hash  VARCHAR(255) NOT NULL        -- hashed, never plain text
  created_at     VARCHAR(40)

quizzes
  id, user_id -> users.id (ON DELETE CASCADE)
  title, topic, source_text (the pasted notes), difficulty,
  kind ('standard' | 'review'), created_at

questions
  id, quiz_id -> quizzes.id (ON DELETE CASCADE)
  position, prompt, choice_a, choice_b, choice_c, choice_d,
  correct_index (0-3), explanation, concept

attempts
  id, quiz_id -> quizzes.id, user_id -> users.id
  score, total, study_notes (JSON text, nullable), created_at

answers
  id, attempt_id -> attempts.id, question_id -> questions.id
  selected_index (nullable = unanswered), is_correct (0/1)
```

Relationships: a **user** has many **quizzes**; a quiz has many **questions** and many **attempts**;
an attempt has one **answer** per question. Concept mastery is computed by joining
`answers → questions → attempts` and grouping by `questions.concept`.

Tables are created automatically on startup (`db.init_db()`), which also seeds the
`test` / `test` account if it doesn't exist.

---

## Running locally

```bash
git clone https://github.com/<you>/study-quiz-lab.git
cd study-quiz-lab
python -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate
pip install -r requirements.txt

export GEMINI_API_KEY="your-key"   # Windows PowerShell: $env:GEMINI_API_KEY="your-key"
export SECRET_KEY="any-long-random-string"
python app.py                      # http://localhost:5000
```

Without `DATABASE_URL` the app uses a local SQLite file, `studyquiz.db`.
Get a free Gemini key at <https://aistudio.google.com/apikey>.

---

## Deployment (Render, free tier — no card required)

1. **Create a free PostgreSQL database.** Use [Neon](https://neon.tech) (free, does not expire):
   create a project and copy its connection string (`postgresql://...?...sslmode=require`).
   *(Render's own free Postgres also works, but free Render databases expire after a limited time.)*
2. Push this repository to GitHub.
3. On [render.com](https://render.com): **New → Web Service** → connect the repo.
   - Runtime: Python · Build: `pip install -r requirements.txt`
   - Start: `gunicorn app:app --workers 1 --threads 8 --timeout 120`
   - Instance type: **Free**
   *(Or use **New → Blueprint** and Render reads `render.yaml`.)*
4. Environment variables:
   - `DATABASE_URL` – the Postgres connection string
   - `GEMINI_API_KEY` – your Gemini key
   - `SECRET_KEY` – a long random string (Blueprint generates one)
   - `GEMINI_MODEL` – optional, defaults to `gemini-3.5-flash`
5. Deploy. Visit the URL and sign in with `test` / `test`.

Note: free Render services sleep after inactivity, so the first request can take ~30–60 seconds.

---

## API usage details

Endpoint: `POST https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent`
(API key sent in the `x-goog-api-key` header).

Each request sets `generationConfig.responseMimeType = "application/json"` and a
`responseSchema`, so Gemini returns machine-readable JSON:

```json
{ "title": "...",
  "questions": [ { "question": "...", "choices": ["A","B","C","D"],
                   "correct_index": 2, "explanation": "...", "concept": "..." } ] }
```

`gemini.validate_quiz()` then checks every question, and only valid ones are saved. Three prompts are used:
`generate_quiz` (from notes/topic), `generate_review_quiz` (from weakest concepts and missed
questions) and `generate_study_notes` (from the wrong answers in one attempt).
