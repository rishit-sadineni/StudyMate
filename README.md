# StudyMate

**Your studies, organized in one place.** StudyMate is a local-first academic dashboard and AI study assistant. It includes persistent student, subject, progress, timetable, assignment, coding-profile, resume, and imported class-announcement data. The study assistant uses Groq for answers and Hindsight Cloud for recall and learning memory; it does not return a chat answer if Hindsight cannot recall or retain the interaction.

## Requirements

- Python 3.10+
- Groq API key
- Hindsight Cloud API key and an existing bank ID

## Install

From the project root on macOS/Linux:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r backend/requirements.txt
cp .env.example .env
```

Edit `.env` and configure `GROQ_API_KEY`, `HINDSIGHT_API_KEY`, and `HINDSIGHT_BANK_ID`. The Hindsight bank must already exist. Keys are used only by Flask and never sent to browser JavaScript.

## Start

From the project root:

```bash
source .venv/bin/activate
python backend/app.py
```

Open <http://127.0.0.1:5000>. Flask serves both the frontend and `/api` from the same origin, so the UI does not depend on a separate static server or cross-origin configuration. For frontend-only development, serve `frontend/` on port 5500; the client then targets Flask on port 5000, with local origins allowed by CORS.

The local SQLite database is created at `instance/studymate.sqlite3` by default. Change it with `STUDYMATE_DB`. `python-dotenv` loads the root `.env` regardless of the current working directory.

## Main sections

- **Overview** — real upcoming exams/deadlines, goals, subject progress, logged study time, recent AI conversations, coding links, and recorded assessment summaries. Missing data stays in an empty state.
- **My Subjects** — subject CRUD, chapters/topics, completion tracking, marks, and subject-linked exam dates.
- **Study Room** — daily/weekly goals, syllabus checklist, and manually logged focus sessions.
- **AI Study Assistant** — Groq exam-length answers personalized with Hindsight recalls. Questions, answers, and feedback are retained in the configured Hindsight bank.
- **Timetable & Exams** — add/edit/delete events with day, week, month, and all-upcoming views.
- **Assignments & Tasks** — confirmed assignment deadlines.
- **Coding Profiles** — manually entered profile URLs and optional ratings; StudyMate does not imply live platform statistics.
- **My Resume** — PDF upload and selectable-text extraction for assistant memory. Scanned image-only PDFs need OCR and are reported as having no selectable text.
- **Academic Performance** — recorded CGPA and assessment scores only.
- **WhatsApp Updates** — upload an exported UTF-8 `.txt` file. Candidate announcements preserve the original message and remain unconfirmed until you edit/confirm the date. StudyMate does not access WhatsApp or scrape groups.

The application is designed for one student on a trusted local machine. SQLite holds the workspace data; do not expose this development server publicly without adding authentication and per-student bank isolation.

## API

- `GET /api/health` — database and integration configuration status (keys are never returned)
- `GET /api/state` — dashboard data
- `GET, PUT /api/profile`; `POST /api/profile/resume`
- `POST /api/subjects`; `PUT, DELETE /api/subjects/<id>`; subject topic and mark routes
- `/api/goals`, `/api/study/sessions`, `/api/events`, `/api/coding-profiles`
- `POST /api/whatsapp/import`; confirm or ignore extracted announcement routes
- `POST /api/chat`; `POST /api/feedback`

When the backend cannot be reached, the UI shows the API URL and the command to start Flask. Provider failures appear as explicit errors. Profile and workspace edits may still be stored in SQLite if Hindsight is unavailable, but the response and UI report that Hindsight did not confirm the memory write; chat never falls back to local or mock memory.

## Verify providers

With valid credentials and outbound network access:

```bash
source .venv/bin/activate
python backend/verify_integrations.py
```

This performs real Groq and Hindsight calls. It writes a uniquely marked check memory to the selected bank and uses a distinctive natural-language recall query with bounded retries.
