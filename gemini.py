"""
Google Gemini API client (REST, no SDK needed).

We ask Gemini for *structured JSON* (responseMimeType + responseSchema), then
validate every field ourselves before anything is saved to the database.
"""
import json
import os
import time

import requests

API_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
DEFAULT_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash")
# If the primary model is unavailable (404) we try these in order.
FALLBACK_MODELS = ["gemini-3.5-flash-lite", "gemini-3.6-flash", "gemini-2.5-flash", "gemini-2.5-flash-lite"]
TIMEOUT_SECONDS = 60


class GeminiError(Exception):
    """An error whose message is safe to show to the user."""


# ---------------------------------------------------------------- schemas
QUIZ_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "title": {"type": "STRING"},
        "questions": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "question": {"type": "STRING"},
                    "choices": {"type": "ARRAY", "items": {"type": "STRING"}},
                    "correct_index": {"type": "INTEGER"},
                    "explanation": {"type": "STRING"},
                    "concept": {"type": "STRING"},
                },
                "required": ["question", "choices", "correct_index", "explanation", "concept"],
            },
        },
    },
    "required": ["title", "questions"],
}

NOTES_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "overview": {"type": "STRING"},
        "notes": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "concept": {"type": "STRING"},
                    "explanation": {"type": "STRING"},
                    "memory_tip": {"type": "STRING"},
                },
                "required": ["concept", "explanation", "memory_tip"],
            },
        },
    },
    "required": ["overview", "notes"],
}


# ---------------------------------------------------------------- low level
def _call(prompt, schema, temperature=0.7):
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise GeminiError("The AI service is not configured (missing GEMINI_API_KEY).")

    body = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseSchema": schema,
            "temperature": temperature,
        },
    }
    headers = {"Content-Type": "application/json", "x-goog-api-key": api_key}

    models = [DEFAULT_MODEL] + [m for m in FALLBACK_MODELS if m != DEFAULT_MODEL]
    last_error = None
    for model in models:
        # Try each model up to twice; 5xx errors (e.g. 503 "overloaded") are usually temporary.
        for attempt in range(2):
            try:
                resp = requests.post(API_URL.format(model=model), headers=headers,
                                     json=body, timeout=TIMEOUT_SECONDS)
            except requests.Timeout:
                last_error = f"{model} timed out"
                break  # try the next model
            except requests.RequestException:
                raise GeminiError("Could not reach the AI service. Please try again shortly.")

            if resp.status_code == 200:
                return _extract_json(resp.json())
            if resp.status_code in (401, 403):
                raise GeminiError("The AI service rejected the API key.")
            if resp.status_code == 400:
                raise GeminiError("The AI service rejected the request (HTTP 400).")

            last_error = f"{model}: HTTP {resp.status_code}"
            print(f"[gemini] {last_error} - {resp.text[:300]}", flush=True)  # visible in server logs
            if resp.status_code >= 500 and attempt == 0:
                time.sleep(2)  # brief pause, then retry the same model once
                continue
            break  # 404 (model unavailable), 429 (quota) or repeated 5xx -> next model

    if last_error and "429" in last_error:
        raise GeminiError("The AI rate limit was reached. Please wait a minute and try again.")
    raise GeminiError("The AI service is busy right now (all models unavailable). "
                      "Please try again in a minute.")


def _extract_json(data):
    block = (data.get("promptFeedback") or {}).get("blockReason")
    if block:
        raise GeminiError("The request was blocked by the AI safety filter. Try different material.")
    candidates = data.get("candidates") or []
    if not candidates:
        raise GeminiError("The AI returned an empty response.")
    cand = candidates[0]
    if cand.get("finishReason") == "SAFETY":
        raise GeminiError("The response was blocked by the AI safety filter.")
    parts = (cand.get("content") or {}).get("parts") or []
    text = "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
    if text.startswith("```"):  # defensive: strip markdown fences if present
        text = text.strip("`")
        text = text[text.find("{"):]
    try:
        return json.loads(text)
    except (json.JSONDecodeError, ValueError):
        raise GeminiError("The AI response could not be parsed. Please try again.")


# ---------------------------------------------------------------- validation
def _clean(s, limit):
    return str(s or "").strip()[:limit]


def validate_quiz(data, max_questions):
    """Return (title, [question dicts]) keeping only well-formed questions."""
    if not isinstance(data, dict) or not isinstance(data.get("questions"), list):
        raise GeminiError("The AI response was missing the list of questions.")
    cleaned = []
    seen = set()
    for q in data["questions"]:
        if not isinstance(q, dict):
            continue
        prompt = _clean(q.get("question"), 1000)
        choices = q.get("choices")
        if not prompt or not isinstance(choices, list) or len(choices) != 4:
            continue
        choices = [_clean(c, 400) for c in choices]
        if any(not c for c in choices) or len(set(c.lower() for c in choices)) != 4:
            continue
        try:
            idx = int(q.get("correct_index"))
        except (TypeError, ValueError):
            continue
        if idx not in range(4):
            continue
        key = prompt.lower()
        if key in seen:
            continue
        seen.add(key)
        cleaned.append({
            "prompt": prompt,
            "choices": choices,
            "correct_index": idx,
            "explanation": _clean(q.get("explanation"), 1500) or "No explanation provided.",
            "concept": _clean(q.get("concept"), 120).title() or "General",
        })
        if len(cleaned) >= max_questions:
            break
    if not cleaned:
        raise GeminiError("The AI did not return any valid questions. Please try again.")
    title = _clean(data.get("title"), 200) or "Untitled quiz"
    return title, cleaned


def validate_notes(data):
    if not isinstance(data, dict) or not isinstance(data.get("notes"), list):
        raise GeminiError("The AI response for study notes was malformed.")
    notes = []
    for n in data["notes"][:10]:
        if not isinstance(n, dict):
            continue
        concept = _clean(n.get("concept"), 120)
        expl = _clean(n.get("explanation"), 2000)
        if concept and expl:
            notes.append({"concept": concept, "explanation": expl,
                          "memory_tip": _clean(n.get("memory_tip"), 500)})
    if not notes:
        raise GeminiError("The AI did not return usable study notes.")
    return {"overview": _clean(data.get("overview"), 1500), "notes": notes}


# ---------------------------------------------------------------- high level
DIFFICULTY_GUIDE = {
    "introductory": "recall and basic understanding of definitions and key facts",
    "intermediate": "application of ideas to new examples and comparison of concepts",
    "advanced": "analysis, multi-step reasoning, edge cases and common misconceptions",
}


def generate_quiz(topic, notes, difficulty, count):
    source = (
        f"Base every question strictly on the following study material:\n\"\"\"\n{notes}\n\"\"\"\n"
        if notes else
        f"No notes were supplied; use well-established, textbook-level knowledge of: {topic}.\n"
    )
    prompt = f"""You are an experienced university instructor writing an assessment.
Topic: {topic}
Difficulty: {difficulty} - focus on {DIFFICULTY_GUIDE[difficulty]}.
{source}
Write exactly {count} multiple-choice questions.
Rules:
- Each question has exactly 4 distinct answer choices and exactly one correct answer.
- correct_index is the 0-based index (0-3) of the correct choice. Vary its position.
- Distractors must be plausible and reflect real misconceptions.
- explanation: 1-3 sentences on why the answer is correct (and why a tempting distractor is wrong).
- concept: a short 1-4 word label naming the concept tested (reuse labels for related questions).
- Do not write "all of the above" or "none of the above".
- title: a concise academic title for the quiz."""
    data = _call(prompt, QUIZ_SCHEMA)
    return validate_quiz(data, count)


def generate_review_quiz(weak_concepts, missed_examples, count):
    concepts = "\n".join(f"- {c['concept']} (accuracy {c['pct']}%)" for c in weak_concepts)
    examples = "\n".join(f"- {m['prompt']} (correct answer: {m['correct']})" for m in missed_examples)
    prompt = f"""You are a tutor building a targeted review quiz for a student.
The student is weakest on these concepts:
{concepts}

Questions the student previously answered incorrectly:
{examples}

Write exactly {count} NEW multiple-choice questions that re-test these concepts from different angles.
Do NOT repeat the questions above word for word. Prioritise the lowest-accuracy concepts.
Rules:
- Exactly 4 distinct choices, exactly one correct; correct_index is 0-based (0-3); vary its position.
- explanation: 1-3 sentences that directly address the likely misconception.
- concept: reuse the exact concept label from the list above that the question tests.
- No "all of the above"/"none of the above".
- title: "Review: " followed by a short description."""
    data = _call(prompt, QUIZ_SCHEMA)
    return validate_quiz(data, count)


def generate_study_notes(topic, missed):
    items = "\n".join(
        f"- Concept: {m['concept']}\n  Question: {m['prompt']}\n  Student answered: {m['selected']}\n"
        f"  Correct answer: {m['correct']}"
        for m in missed
    )
    prompt = f"""A student just took a quiz on "{topic}" and missed these questions:
{items}

Write concise, personalised study notes.
- overview: 2-3 sentences diagnosing the pattern in the student's mistakes.
- notes: one entry per distinct concept: a clear explanation (3-5 sentences) that corrects the
  specific misconception shown by the student's wrong answer, plus a short memory_tip."""
    data = _call(prompt, NOTES_SCHEMA, temperature=0.4)
    return validate_notes(data)