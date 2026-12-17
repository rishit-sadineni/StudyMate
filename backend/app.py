"""StudyMate Flask application and JSON API."""

import json
import logging
import math
import os
import re
from datetime import date, datetime
from io import BytesIO
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask, jsonify, request, send_from_directory
from flask_cors import CORS
from werkzeug.utils import secure_filename

from database import connect, dashboard_state, init_db, now_iso, profile, row_dict
from memory import HindsightMemory, MemoryConfigurationError, MemoryOperationError
from tutor import GroqConfigurationError, GroqTutor
from whatsapp import parse_export

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env", override=False)

MAX_UPLOAD_BYTES = 10 * 1024 * 1024
ALLOWED_EVENT_TYPES = {"exam", "assignment", "study", "announcement", "other"}


def close_quietly(app, *services):
    for service in services:
        if service is None:
            continue
        try:
            service.close()
        except Exception as exc:
            app.logger.warning("Provider client cleanup failed (%s)", type(exc).__name__)


def remember(app, text: str, context: str):
    """Try to retain real context and return truthful status for the UI."""
    memory = None
    try:
        memory = HindsightMemory.from_env()
        memory.retain_learning_context(text, context)
        return {"stored": True}
    except (MemoryConfigurationError, MemoryOperationError) as exc:
        app.logger.warning("Hindsight context write unavailable (%s)", type(exc).__name__)
        return {"stored": False, "message": "Saved in this workspace, but Hindsight did not confirm the memory update."}
    except Exception as exc:
        app.logger.error("Hindsight context write failed (%s)", type(exc).__name__)
        return {"stored": False, "message": "Saved in this workspace, but Hindsight did not confirm the memory update."}
    finally:
        close_quietly(app, memory)


def read_json():
    return request.get_json(silent=True) if request.is_json else None


def require_text(value, label, maximum=300):
    value = str(value or "").strip()
    if not value:
        raise ValueError(f"{label} is required.")
    if len(value) > maximum:
        raise ValueError(f"{label} must be {maximum} characters or fewer.")
    return value


def parse_starts_at(value):
    value = require_text(value, "Date and time", 40)
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.isoformat(timespec="minutes")
    except ValueError:
        try:
            return datetime.combine(date.fromisoformat(value), datetime.min.time().replace(hour=9)).astimezone().isoformat(timespec="minutes")
        except ValueError as exc:
            raise ValueError("Use a valid date or date and time.") from exc


def integer_id(raw):
    try:
        return int(raw)
    except (TypeError, ValueError):
        raise ValueError("Invalid item ID.")


def context_snapshot(db, subject_id=None):
    p = profile(db)
    name = p.get("name") or "Student"
    parts = [f"Student profile for {name}."]
    if p.get("college"):
        parts.append(f"College: {p['college']}.")
    if p.get("branch") or p.get("year"):
        parts.append(f"Program: {p.get('branch') or 'unspecified branch'}, year {p.get('year') or 'unspecified'}.")
    if p.get("skills"):
        parts.append(f"Student-listed skills: {', '.join(p['skills'][:12])}.")
    rows = db.execute("SELECT s.id, s.name, t.title, t.chapter, t.status FROM subjects s LEFT JOIN topics t ON t.subject_id=s.id ORDER BY s.name,t.chapter,t.title").fetchall()
    selected = [r for r in rows if subject_id is None or r["id"] == subject_id]
    if selected:
        parts.append("Current learning topics: " + "; ".join(
            f"{r['name']}: {r['chapter'] + ' / ' if r['chapter'] else ''}{r['title'] or 'no topics yet'} ({r['status'] or 'subject only'})" for r in selected
        ))
    weak = db.execute("SELECT s.name, t.chapter, t.title FROM topics t JOIN subjects s ON s.id=t.subject_id WHERE t.status='pending' ORDER BY t.created_at LIMIT 12").fetchall()
    if weak:
        parts.append("Topics still pending (not necessarily weak): " + "; ".join(
            f"{r['name']}: {r['chapter'] + ' / ' if r['chapter'] else ''}{r['title']}" for r in weak
        ))
    recent_marks = db.execute("SELECT s.name, m.label, m.score, m.max_score FROM marks m JOIN subjects s ON s.id=m.subject_id ORDER BY m.id DESC LIMIT 8").fetchall()
    if recent_marks:
        parts.append("Recorded assessment results: " + "; ".join(f"{r['name']} {r['label']}: {r['score']}/{r['max_score']}" for r in recent_marks))
    goals = db.execute("SELECT title, cadence, target_date FROM goals WHERE completed=0 ORDER BY target_date LIMIT 8").fetchall()
    if goals:
        parts.append("Active study goals: " + "; ".join(f"{g['title']} ({g['cadence']}, due {g['target_date'] or 'not dated'})" for g in goals))
    return " ".join(parts)


def create_app(test_config=None):
    app = Flask(__name__, static_folder=None)
    app.config.update(MAX_CONTENT_LENGTH=MAX_UPLOAD_BYTES, JSON_SORT_KEYS=False)
    if test_config:
        app.config.update(test_config)
    app.logger.setLevel(logging.INFO)
    init_db()

    origins = ["http://127.0.0.1:5500", "http://localhost:5500"]
    origins.extend(part.strip() for part in os.getenv("FRONTEND_ORIGIN", "").split(",") if part.strip())
    CORS(app, resources={r"/api/*": {"origins": origins}})

    @app.get("/")
    def home():
        return send_from_directory(ROOT / "frontend", "index.html")

    @app.get("/style.css")
    def style():
        return send_from_directory(ROOT / "frontend", "style.css")

    @app.get("/script.js")
    def script():
        return send_from_directory(ROOT / "frontend", "script.js")

    @app.get("/api/health")
    def health():
        try:
            with connect() as db:
                db.execute("SELECT 1")
            db_ok = True
        except Exception as exc:
            app.logger.error("Database health check failed (%s)", type(exc).__name__)
            db_ok = False
        return jsonify({
            "status": "ok" if db_ok else "degraded",
            **({} if db_ok else {"error": "StudyMate is reachable, but the local database is unavailable."}),
            "database": db_ok,
            "integrations": {
                "groq": bool(os.getenv("GROQ_API_KEY")),
                "hindsight": bool(os.getenv("HINDSIGHT_API_KEY") and os.getenv("HINDSIGHT_BANK_ID")),
            },
        }), (200 if db_ok else 503)

    @app.get("/api/state")
    def state():
        with connect() as db:
            return jsonify(dashboard_state(db))

    @app.get("/api/profile")
    def get_profile():
        with connect() as db:
            return jsonify(profile(db))

    @app.put("/api/profile")
    def save_profile():
        payload = read_json()
        if not isinstance(payload, dict):
            return jsonify(error="Send profile data as JSON."), 400
        try:
            name = str(payload.get("name", "")).strip()[:120]
            college = str(payload.get("college", "")).strip()[:180]
            branch = str(payload.get("branch", "")).strip()[:120]
            year = str(payload.get("year", "")).strip()[:40]
            roll_number = str(payload.get("roll_number", "")).strip()[:80]
            cgpa = payload.get("cgpa")
            cgpa = None if cgpa in (None, "") else float(cgpa)
            if cgpa is not None and (not math.isfinite(cgpa) or not 0 <= cgpa <= 10):
                raise ValueError("CGPA must be between 0 and 10.")
            skills = payload.get("skills", [])
            achievements = payload.get("achievements", [])
            if not isinstance(skills, list) or not isinstance(achievements, list):
                raise ValueError("Skills and achievements must be lists.")
            skills = [require_text(x, "Skill", 80) for x in skills[:40] if str(x).strip()]
            achievements = [require_text(x, "Achievement", 180) for x in achievements[:40] if str(x).strip()]
        except (TypeError, ValueError) as exc:
            return jsonify(error=str(exc)), 400
        with connect() as db:
            db.execute("UPDATE profile SET name=?,college=?,branch=?,year=?,roll_number=?,cgpa=?,skills=?,achievements=?,updated_at=? WHERE id=1",
                       (name, college, branch, year, roll_number, cgpa, json.dumps(skills), json.dumps(achievements), now_iso()))
            result = profile(db)
        memory = remember(app, f"Student profile updated. Name: {name or 'not provided'}. College: {college or 'not provided'}. Branch: {branch or 'not provided'}. Year: {year or 'not provided'}. Skills: {', '.join(skills) or 'not provided'}.", "StudyMate student profile")
        return jsonify(profile=result, memory=memory)

    @app.post("/api/profile/resume")
    def upload_resume():
        file = request.files.get("resume")
        if not file or not file.filename:
            return jsonify(error="Choose a PDF resume to upload."), 400
        filename = secure_filename(file.filename)
        if not filename.lower().endswith(".pdf"):
            return jsonify(error="Resume uploads must be PDF files."), 400
        raw = file.read(MAX_UPLOAD_BYTES + 1)
        if len(raw) > MAX_UPLOAD_BYTES:
            return jsonify(error="The PDF must be 10 MB or smaller."), 413
        if not raw.startswith(b"%PDF-"):
            return jsonify(error="The uploaded file does not appear to be a valid PDF."), 400
        try:
            from pypdf import PdfReader
            reader = PdfReader(BytesIO(raw), strict=False)
            if len(reader.pages) > 40:
                return jsonify(error="Resume PDFs are limited to 40 pages."), 400
            extracted = "\n".join((page.extract_text() or "") for page in reader.pages)[:50000].strip()
        except ImportError:
            return jsonify(error="PDF text extraction is not installed. Install backend/requirements.txt and restart StudyMate."), 503
        except Exception as exc:
            app.logger.warning("Resume parsing failed (%s)", type(exc).__name__)
            return jsonify(error="The PDF could not be read. Try exporting it again as a text-based PDF."), 400
        if not extracted:
            return jsonify(error="No selectable text was found in this PDF."), 400
        with connect() as db:
            db.execute("UPDATE profile SET resume_filename=?,resume_text=?,updated_at=? WHERE id=1", (filename, extracted, now_iso()))
        memory = remember(app, f"Student resume text (extract): {extracted[:6000]}", "StudyMate resume context")
        return jsonify(filename=filename, extracted_characters=len(extracted), memory=memory)

    @app.post("/api/subjects")
    def create_subject():
        payload = read_json() or {}
        try:
            name = require_text(payload.get("name"), "Subject name", 100)
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        with connect() as db:
            cursor = db.execute("INSERT INTO subjects(name,created_at) VALUES(?,?)", (name, now_iso()))
            subject_id = cursor.lastrowid
        memory = remember(app, f"Student added {name} as a current study subject.", "StudyMate subject update")
        return jsonify(id=subject_id, name=name, memory=memory), 201

    @app.put("/api/subjects/<int:subject_id>")
    def update_subject(subject_id):
        payload = read_json() or {}
        try:
            name = require_text(payload.get("name"), "Subject name", 100)
            with connect() as db:
                cursor = db.execute("UPDATE subjects SET name=? WHERE id=?", (name, subject_id))
                if not cursor.rowcount:
                    return jsonify(error="Subject not found."), 404
            return jsonify(id=subject_id, name=name, memory=remember(app, f"Student's current subject name is {name}.", "StudyMate subject update"))
        except ValueError as exc:
            return jsonify(error=str(exc)), 400

    @app.delete("/api/subjects/<int:subject_id>")
    def delete_subject(subject_id):
        with connect() as db:
            row = db.execute("SELECT name FROM subjects WHERE id=?", (subject_id,)).fetchone()
            if not row:
                return jsonify(error="Subject not found."), 404
            db.execute("DELETE FROM subjects WHERE id=?", (subject_id,))
        memory = remember(app, f"Student removed {row['name']} from current subjects; older progress is no longer current.", "StudyMate subject update")
        return jsonify(deleted=True, memory=memory)

    @app.post("/api/subjects/<int:subject_id>/topics")
    def create_topic(subject_id):
        payload = read_json() or {}
        try:
            title = require_text(payload.get("title"), "Topic", 160)
            chapter = str(payload.get("chapter", "")).strip()[:160]
            status = payload.get("status", "pending")
            if status not in {"pending", "completed"}:
                raise ValueError("Topic status must be pending or completed.")
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        with connect() as db:
            if not db.execute("SELECT 1 FROM subjects WHERE id=?", (subject_id,)).fetchone():
                return jsonify(error="Subject not found."), 404
            cursor = db.execute("INSERT INTO topics(subject_id,chapter,title,status,completed_at,created_at) VALUES(?,?,?,?,?,?)",
                                (subject_id, chapter, title, status, now_iso() if status == "completed" else None, now_iso()))
        mem = remember(app, f"Student added topic {title} in {chapter or 'the syllabus'} under subject ID {subject_id} with status {status}.", "StudyMate learning progress")
        return jsonify(id=cursor.lastrowid, subject_id=subject_id, title=title, chapter=chapter, status=status, memory=mem), 201

    @app.patch("/api/topics/<int:topic_id>")
    def update_topic(topic_id):
        payload = read_json() or {}
        with connect() as db:
            topic = db.execute("SELECT * FROM topics WHERE id=?", (topic_id,)).fetchone()
            if not topic:
                return jsonify(error="Topic not found."), 404
            title = str(payload.get("title", topic["title"])).strip()[:160]
            chapter = str(payload.get("chapter", topic["chapter"])).strip()[:160]
            status = payload.get("status", topic["status"])
            if not title or status not in {"pending", "completed"}:
                return jsonify(error="A topic title and valid status are required."), 400
            completed_at = now_iso() if status == "completed" and topic["status"] != "completed" else (None if status == "pending" else topic["completed_at"])
            db.execute("UPDATE topics SET title=?,chapter=?,status=?,completed_at=? WHERE id=?", (title, chapter, status, completed_at, topic_id))
            subject_id = topic["subject_id"]
        mem = remember(app, f"Student marked {title} in {chapter or 'the syllabus'} as {status}.", "StudyMate learning progress")
        return jsonify(id=topic_id, title=title, chapter=chapter, status=status, memory=mem)

    @app.delete("/api/topics/<int:topic_id>")
    def delete_topic(topic_id):
        with connect() as db:
            row = db.execute("SELECT t.title,t.chapter,s.name AS subject_name FROM topics t JOIN subjects s ON s.id=t.subject_id WHERE t.id=?", (topic_id,)).fetchone()
            if not row:
                return jsonify(error="Topic not found."), 404
            db.execute("DELETE FROM topics WHERE id=?", (topic_id,))
        memory = remember(app, f"Student removed topic {row['title']} from {row['subject_name']}; any earlier completion status is no longer current.", "StudyMate learning progress correction")
        return jsonify(deleted=True, memory=memory)

    @app.post("/api/subjects/<int:subject_id>/marks")
    def add_mark(subject_id):
        payload = read_json() or {}
        try:
            label = require_text(payload.get("label"), "Assessment name", 120)
            score, maximum = float(payload.get("score")), float(payload.get("max_score"))
            if not math.isfinite(score) or not math.isfinite(maximum) or maximum <= 0 or score < 0 or score > maximum:
                raise ValueError("Marks must be between zero and the maximum score.")
            held_on = payload.get("held_on") or None
            if held_on:
                date.fromisoformat(held_on)
        except (TypeError, ValueError) as exc:
            return jsonify(error=str(exc) or "Enter valid marks."), 400
        with connect() as db:
            if not db.execute("SELECT 1 FROM subjects WHERE id=?", (subject_id,)).fetchone():
                return jsonify(error="Subject not found."), 404
            cursor = db.execute("INSERT INTO marks(subject_id,label,score,max_score,held_on) VALUES(?,?,?,?,?)",
                                (subject_id, label, score, maximum, held_on))
        memory = remember(app, f"Student scored {score} out of {maximum} in {label} for subject ID {subject_id}.", "StudyMate academic performance")
        return jsonify(id=cursor.lastrowid, memory=memory), 201

    @app.delete("/api/marks/<int:mark_id>")
    def delete_mark(mark_id):
        with connect() as db:
            row = db.execute("SELECT m.label,m.score,m.max_score,s.name AS subject_name FROM marks m JOIN subjects s ON s.id=m.subject_id WHERE m.id=?", (mark_id,)).fetchone()
            if not row:
                return jsonify(error="Mark not found."), 404
            cursor = db.execute("DELETE FROM marks WHERE id=?", (mark_id,))
        memory = remember(app, f"Student removed the recorded {row['label']} result ({row['score']}/{row['max_score']}) from {row['subject_name']}; do not treat it as a current mark.", "StudyMate academic performance correction")
        return jsonify(deleted=True, memory=memory)

    @app.post("/api/goals")
    def create_goal():
        payload = read_json() or {}
        try:
            title = require_text(payload.get("title"), "Study goal", 180)
            cadence = payload.get("cadence", "daily")
            if cadence not in {"daily", "weekly"}:
                raise ValueError("Goal cadence must be daily or weekly.")
            target = payload.get("target_date") or None
            if target:
                date.fromisoformat(target)
            subject_id = payload.get("subject_id") or None
            with connect() as db:
                if subject_id and not db.execute("SELECT 1 FROM subjects WHERE id=?", (subject_id,)).fetchone():
                    raise ValueError("Choose an existing subject.")
                cursor = db.execute("INSERT INTO goals(subject_id,title,target_date,cadence,created_at) VALUES(?,?,?,?,?)",
                                    (subject_id, title, target, cadence, now_iso()))
            memory = remember(app, f"Student set a {cadence} study goal: {title}. Target date: {target or 'not set'}.", "StudyMate study goals")
            return jsonify(id=cursor.lastrowid, memory=memory), 201
        except (ValueError, TypeError) as exc:
            return jsonify(error=str(exc)), 400

    @app.patch("/api/goals/<int:goal_id>")
    def complete_goal(goal_id):
        payload = read_json() or {}
        completed = payload.get("completed")
        if not isinstance(completed, bool):
            return jsonify(error="Goal completion must be true or false."), 400
        with connect() as db:
            goal = db.execute("SELECT title FROM goals WHERE id=?", (goal_id,)).fetchone()
            if not goal:
                return jsonify(error="Study goal not found."), 404
            cursor = db.execute("UPDATE goals SET completed=? WHERE id=?", (int(completed), goal_id))
        if not cursor.rowcount:
            return jsonify(error="Study goal not found."), 404
        memory = remember(app, f"Student marked the study goal '{goal['title']}' as {'completed' if completed else 'active'}.", "StudyMate study goal progress")
        return jsonify(updated=True, memory=memory)

    @app.delete("/api/goals/<int:goal_id>")
    def delete_goal(goal_id):
        with connect() as db:
            goal = db.execute("SELECT title FROM goals WHERE id=?", (goal_id,)).fetchone()
            if not goal:
                return jsonify(error="Study goal not found."), 404
            cursor = db.execute("DELETE FROM goals WHERE id=?", (goal_id,))
        memory = remember(app, f"Student removed the study goal '{goal['title']}'. It is no longer active.", "StudyMate study goal correction")
        return jsonify(deleted=True, memory=memory)

    @app.post("/api/study/sessions")
    def add_study_session():
        payload = read_json() or {}
        try:
            minutes = int(payload.get("minutes"))
            if not 1 <= minutes <= 1440:
                raise ValueError("Study time must be between 1 and 1,440 minutes.")
            note = str(payload.get("note", "")).strip()[:300]
            subject_id = payload.get("subject_id") or None
        except (TypeError, ValueError) as exc:
            return jsonify(error=str(exc)), 400
        with connect() as db:
            if subject_id and not db.execute("SELECT 1 FROM subjects WHERE id=?", (subject_id,)).fetchone():
                return jsonify(error="Choose an existing subject."), 400
            cursor = db.execute("INSERT INTO study_sessions(subject_id,minutes,studied_at,note) VALUES(?,?,?,?)",
                                (subject_id, minutes, now_iso(), note))
        memory = remember(app, f"Student completed a {minutes}-minute focused study session" + (f" on {note}." if note else "."), "StudyMate study progress")
        return jsonify(id=cursor.lastrowid, memory=memory), 201

    @app.post("/api/events")
    def create_event():
        payload = read_json() or {}
        try:
            title = require_text(payload.get("title"), "Event title", 180)
            event_type = payload.get("event_type", "other")
            if event_type not in ALLOWED_EVENT_TYPES:
                raise ValueError("Choose a valid event type.")
            starts_at = parse_starts_at(payload.get("starts_at"))
            notes = str(payload.get("notes", "")).strip()[:3000]
            subject_id = payload.get("subject_id") or None
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        with connect() as db:
            if subject_id and not db.execute("SELECT 1 FROM subjects WHERE id=?", (subject_id,)).fetchone():
                return jsonify(error="Choose an existing subject."), 400
            cursor = db.execute("INSERT INTO events(title,event_type,subject_id,starts_at,notes,confirmed,created_at) VALUES(?,?,?,?,?,1,?)",
                                (title, event_type, subject_id, starts_at, notes, now_iso()))
        memory = remember(app, f"Student added a {event_type} event: {title} at {starts_at}. {notes}", "StudyMate timetable event")
        return jsonify(id=cursor.lastrowid, memory=memory), 201

    @app.put("/api/events/<int:event_id>")
    def update_event(event_id):
        payload = read_json() or {}
        try:
            title = require_text(payload.get("title"), "Event title", 180)
            event_type = payload.get("event_type", "other")
            if event_type not in ALLOWED_EVENT_TYPES:
                raise ValueError("Choose a valid event type.")
            starts_at = parse_starts_at(payload.get("starts_at"))
            notes = str(payload.get("notes", "")).strip()[:3000]
            subject_id = payload.get("subject_id") or None
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        with connect() as db:
            old = db.execute("SELECT title,event_type,starts_at FROM events WHERE id=?", (event_id,)).fetchone()
            if not old:
                return jsonify(error="Event not found."), 404
            if subject_id and not db.execute("SELECT 1 FROM subjects WHERE id=?", (subject_id,)).fetchone():
                return jsonify(error="Choose an existing subject."), 400
            cursor = db.execute("UPDATE events SET title=?,event_type=?,subject_id=?,starts_at=?,notes=? WHERE id=?", (title, event_type, subject_id, starts_at, notes, event_id))
        if not cursor.rowcount:
            return jsonify(error="Event not found."), 404
        memory = remember(app, f"Student updated event '{old['title']}' ({old['event_type']}, {old['starts_at']}) to '{title}' ({event_type}, {starts_at}).", "StudyMate timetable update")
        return jsonify(updated=True, memory=memory)

    @app.delete("/api/events/<int:event_id>")
    def delete_event(event_id):
        with connect() as db:
            event = db.execute("SELECT title,event_type,starts_at FROM events WHERE id=?", (event_id,)).fetchone()
            if not event:
                return jsonify(error="Event not found."), 404
            cursor = db.execute("DELETE FROM events WHERE id=?", (event_id,))
        memory = remember(app, f"Student deleted event '{event['title']}' ({event['event_type']}, {event['starts_at']}); it is no longer scheduled.", "StudyMate timetable correction")
        return jsonify(deleted=True, memory=memory)

    @app.post("/api/coding-profiles")
    def add_coding_profile():
        payload = read_json() or {}
        try:
            platform = require_text(payload.get("platform"), "Platform", 60)
            url = require_text(payload.get("url"), "Profile URL", 500)
            if not re.match(r"^https?://", url, re.I):
                raise ValueError("Profile links must start with http:// or https://.")
            rating = payload.get("rating")
            rating = None if rating in (None, "") else float(rating)
            if rating is not None and (not math.isfinite(rating) or rating < 0):
                raise ValueError("Rating cannot be negative.")
        except (TypeError, ValueError) as exc:
            return jsonify(error=str(exc)), 400
        with connect() as db:
            cursor = db.execute("INSERT INTO coding_profiles(platform,url,rating,created_at) VALUES(?,?,?,?)", (platform, url, rating, now_iso()))
        memory = remember(app, f"Student coding profile: {platform}, URL {url}, manually entered rating {rating if rating is not None else 'not supplied'}.", "StudyMate coding profiles")
        return jsonify(id=cursor.lastrowid, memory=memory), 201

    @app.delete("/api/coding-profiles/<int:profile_id>")
    def delete_coding_profile(profile_id):
        with connect() as db:
            row = db.execute("SELECT platform,url,rating FROM coding_profiles WHERE id=?", (profile_id,)).fetchone()
            if not row:
                return jsonify(error="Coding profile not found."), 404
            cursor = db.execute("DELETE FROM coding_profiles WHERE id=?", (profile_id,))
        memory = remember(app, f"Student removed their {row['platform']} coding profile {row['url']} and its manually entered rating.", "StudyMate coding profile correction")
        return jsonify(deleted=True, memory=memory)

    @app.post("/api/whatsapp/import")
    def import_whatsapp():
        file = request.files.get("chat")
        if not file or not file.filename:
            return jsonify(error="Choose an exported WhatsApp .txt file."), 400
        filename = secure_filename(file.filename)
        if not filename.lower().endswith(".txt"):
            return jsonify(error="Only exported WhatsApp .txt files are supported."), 400
        raw = file.read(2 * 1024 * 1024 + 1)
        if len(raw) > 2 * 1024 * 1024:
            return jsonify(error="Chat exports must be 2 MB or smaller."), 413
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            return jsonify(error="The chat export must use UTF-8 text encoding."), 400
        parsed = parse_export(text)
        if not parsed:
            return jsonify(error="No likely exam, assignment, deadline, class, or instruction messages were found."), 422
        with connect() as db:
            cursor = db.execute("INSERT INTO announcement_imports(filename,imported_at) VALUES(?,?)", (filename, now_iso()))
            import_id = cursor.lastrowid
            candidates = []
            for item in parsed:
                announcement = db.execute("INSERT INTO announcements(import_id,sender,message,category,source_at,candidate_date,created_at) VALUES(?,?,?,?,?,?,?)",
                           (import_id, item["sender"], item["message"], item["category"], item["source_at"], item["candidate_date"], now_iso()))
                candidates.append({**item, "id": announcement.lastrowid, "import_id": import_id, "status": "pending"})
        summary = "; ".join(f"{item['category']} message: {item['message'][:250]}" for item in parsed[:30])
        memory = remember(app, f"Student imported WhatsApp announcements from {filename}. These are unconfirmed candidates: {summary}", "StudyMate imported class announcements")
        return jsonify(import_id=import_id, candidates=len(parsed), announcements=candidates, memory=memory), 201

    @app.post("/api/announcements/<int:announcement_id>/confirm")
    def confirm_announcement(announcement_id):
        payload = read_json() or {}
        try:
            title = require_text(payload.get("title"), "Event title", 180)
            event_type = payload.get("event_type", "announcement")
            if event_type not in ALLOWED_EVENT_TYPES:
                raise ValueError("Choose a valid event type.")
            starts_at = parse_starts_at(payload.get("starts_at"))
            subject_id = payload.get("subject_id") or None
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        with connect() as db:
            item = db.execute("SELECT * FROM announcements WHERE id=?", (announcement_id,)).fetchone()
            if not item:
                return jsonify(error="Announcement not found."), 404
            cursor = db.execute("INSERT INTO events(title,event_type,subject_id,starts_at,notes,source_message,confirmed,created_at) VALUES(?,?,?,?,?,?,1,?)",
                                (title, event_type, subject_id, starts_at, "Confirmed from imported group update.", item["message"], now_iso()))
            db.execute("UPDATE announcements SET status='confirmed',event_id=? WHERE id=?", (cursor.lastrowid, announcement_id))
        memory = remember(app, f"Student confirmed a {event_type} event: {title} at {starts_at}. Original announcement: {item['message']}", "StudyMate confirmed announcement")
        return jsonify(event_id=cursor.lastrowid, memory=memory), 201

    @app.post("/api/announcements/<int:announcement_id>/ignore")
    def ignore_announcement(announcement_id):
        with connect() as db:
            item = db.execute("SELECT message FROM announcements WHERE id=?", (announcement_id,)).fetchone()
            if not item:
                return jsonify(error="Announcement not found."), 404
            cursor = db.execute("UPDATE announcements SET status='ignored' WHERE id=?", (announcement_id,))
        memory = remember(app, f"Student reviewed and ignored this extracted class update; it should not be treated as a confirmed deadline or exam: {item['message']}", "StudyMate announcement review")
        return jsonify(updated=True, memory=memory)

    @app.post("/api/chat")
    def chat():
        payload = read_json()
        if not isinstance(payload, dict):
            return jsonify(error="Send the study question as JSON."), 400
        question = str(payload.get("message", "")).strip()
        subject_id = payload.get("subject_id")
        answer_length = str(payload.get("answer_length", "5"))
        if not question:
            return jsonify(error="Enter a question to get started."), 400
        if len(question) > 8000:
            return jsonify(error="Questions must be 8,000 characters or fewer."), 413
        if answer_length not in {"2", "5", "10"}:
            return jsonify(error="Choose an answer length of 2, 5, or 10 marks."), 400
        memory = tutor = None
        try:
            with connect() as db:
                if subject_id:
                    try:
                        subject_id = int(subject_id)
                    except (TypeError, ValueError):
                        return jsonify(error="Selected subject is invalid."), 400
                    subject = db.execute("SELECT name FROM subjects WHERE id=?", (subject_id,)).fetchone()
                    if not subject:
                        return jsonify(error="Selected subject no longer exists."), 400
                    subject_name = subject["name"]
                else:
                    subject_name = ""
                student_context = context_snapshot(db, subject_id)
            memory_query = f"Student context: {student_context}\nCurrent subject: {subject_name or 'not specified'}\nQuestion: {question}"
            memory = HindsightMemory.from_env()
            recalled = memory.recall(memory_query)
            memory.retain_student_question(memory_query)
            tutor = GroqTutor.from_env()
            answer = tutor.answer(question, answer_length, recalled)
            memory.retain_tutor_answer(question, answer)
            with connect() as db:
                cursor = db.execute("INSERT INTO conversations(subject,question,answer,created_at) VALUES(?,?,?,?)",
                                    (subject_name, question, answer, now_iso()))
            return jsonify(answer=answer, answer_length=answer_length, conversation_id=cursor.lastrowid,
                           memory={"recalled": bool(recalled), "stored": True})
        except (MemoryConfigurationError, GroqConfigurationError) as exc:
            return jsonify(error=str(exc)), 503
        except MemoryOperationError as exc:
            app.logger.error("Hindsight %s failed (%s)", exc.operation, exc.error_type)
            return jsonify(error="StudyMate could not read or save learning memory, so it stopped before returning an answer. Try again when Hindsight is reachable.", code="memory_unavailable"), 502
        except Exception as exc:
            app.logger.error("Study assistant request failed (%s)", type(exc).__name__)
            return jsonify(error="StudyMate could not complete the request. Check the backend connection and provider status, then try again.", code="study_request_failed"), 502
        finally:
            close_quietly(app, tutor, memory)

    @app.post("/api/feedback")
    def feedback():
        payload = read_json() or {}
        question = str(payload.get("message", "")).strip()
        kind = payload.get("feedback")
        if not question or kind not in {"understood", "simpler"}:
            return jsonify(error="A question and valid feedback are required."), 400
        memory = None
        try:
            memory = HindsightMemory.from_env()
            memory.retain_feedback(question, kind)
            return jsonify(saved=True, memory={"stored": True})
        except MemoryConfigurationError as exc:
            return jsonify(error=str(exc), saved=False), 503
        except MemoryOperationError as exc:
            app.logger.warning("Feedback memory write unavailable (%s)", type(exc).__name__)
            return jsonify(error="Feedback was not saved to Hindsight. Please retry when memory is available.", saved=False), 502
        finally:
            close_quietly(app, memory)

    @app.errorhandler(413)
    def too_large(_error):
        return jsonify(error="The upload is too large. Check the file size limit and try again."), 413

    return app


app = create_app()

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.getenv("PORT", "5000")), debug=os.getenv("FLASK_DEBUG") == "1")
