"""Small SQLite persistence layer for the single-student StudyMate workspace."""

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def database_path() -> Path:
    raw = os.getenv("STUDYMATE_DB", "instance/studymate.sqlite3")
    path = Path(raw)
    return path if path.is_absolute() else ROOT / path


@contextmanager
def connect():
    path = database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    db.execute("PRAGMA journal_mode = WAL")
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def init_db() -> None:
    with connect() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS profile (
            id INTEGER PRIMARY KEY CHECK(id = 1), name TEXT NOT NULL DEFAULT '', college TEXT NOT NULL DEFAULT '',
            branch TEXT NOT NULL DEFAULT '', year TEXT NOT NULL DEFAULT '', roll_number TEXT NOT NULL DEFAULT '',
            cgpa REAL, skills TEXT NOT NULL DEFAULT '[]', achievements TEXT NOT NULL DEFAULT '[]',
            resume_filename TEXT, resume_text TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL
        );
        INSERT OR IGNORE INTO profile(id, updated_at) VALUES(1, CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS subjects (
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS topics (
            id INTEGER PRIMARY KEY AUTOINCREMENT, subject_id INTEGER NOT NULL REFERENCES subjects(id) ON DELETE CASCADE,
            chapter TEXT NOT NULL DEFAULT '', title TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending'
              CHECK(status IN ('pending','completed')), completed_at TEXT, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS marks (
            id INTEGER PRIMARY KEY AUTOINCREMENT, subject_id INTEGER NOT NULL REFERENCES subjects(id) ON DELETE CASCADE,
            label TEXT NOT NULL, score REAL NOT NULL, max_score REAL NOT NULL, held_on TEXT
        );
        CREATE TABLE IF NOT EXISTS goals (
            id INTEGER PRIMARY KEY AUTOINCREMENT, subject_id INTEGER REFERENCES subjects(id) ON DELETE SET NULL,
            title TEXT NOT NULL, target_date TEXT, cadence TEXT NOT NULL DEFAULT 'daily'
              CHECK(cadence IN ('daily','weekly')), completed INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS study_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT, subject_id INTEGER REFERENCES subjects(id) ON DELETE SET NULL,
            minutes INTEGER NOT NULL CHECK(minutes BETWEEN 1 AND 1440), studied_at TEXT NOT NULL, note TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, event_type TEXT NOT NULL,
            subject_id INTEGER REFERENCES subjects(id) ON DELETE SET NULL,
            starts_at TEXT NOT NULL, notes TEXT NOT NULL DEFAULT '', source_message TEXT NOT NULL DEFAULT '',
            confirmed INTEGER NOT NULL DEFAULT 1 CHECK(confirmed IN (0,1)), created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS conversations (
            id INTEGER PRIMARY KEY AUTOINCREMENT, subject TEXT NOT NULL DEFAULT '', question TEXT NOT NULL,
            answer TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS coding_profiles (
            id INTEGER PRIMARY KEY AUTOINCREMENT, platform TEXT NOT NULL, url TEXT NOT NULL,
            rating REAL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS announcement_imports (
            id INTEGER PRIMARY KEY AUTOINCREMENT, filename TEXT NOT NULL, imported_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS announcements (
            id INTEGER PRIMARY KEY AUTOINCREMENT, import_id INTEGER NOT NULL REFERENCES announcement_imports(id) ON DELETE CASCADE,
            sender TEXT NOT NULL DEFAULT '', message TEXT NOT NULL, category TEXT NOT NULL,
            source_at TEXT, candidate_date TEXT, status TEXT NOT NULL DEFAULT 'pending'
              CHECK(status IN ('pending','confirmed','ignored')), event_id INTEGER REFERENCES events(id) ON DELETE SET NULL,
            created_at TEXT NOT NULL
        );
        """)
        event_columns = {row[1] for row in db.execute("PRAGMA table_info(events)")}
        if "subject_id" not in event_columns:
            db.execute("ALTER TABLE events ADD COLUMN subject_id INTEGER REFERENCES subjects(id) ON DELETE SET NULL")


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def json_list(raw: str):
    try:
        value = json.loads(raw or "[]")
        return value if isinstance(value, list) else []
    except (ValueError, TypeError):
        return []


def row_dict(row):
    return dict(row) if row else None


def profile(db):
    result = row_dict(db.execute("SELECT * FROM profile WHERE id=1").fetchone()) or {}
    result["skills"] = json_list(result.get("skills"))
    result["achievements"] = json_list(result.get("achievements"))
    result.pop("resume_text", None)
    return result


def subject_list(db):
    subjects = [row_dict(row) for row in db.execute("SELECT * FROM subjects ORDER BY name COLLATE NOCASE")]
    for subject in subjects:
        subject["topics"] = [row_dict(row) for row in db.execute(
            "SELECT * FROM topics WHERE subject_id=? ORDER BY chapter, title", (subject["id"],)
        )]
        subject["marks"] = [row_dict(row) for row in db.execute(
            "SELECT * FROM marks WHERE subject_id=? ORDER BY held_on DESC, id DESC", (subject["id"],)
        )]
        total = len(subject["topics"])
        done = sum(topic["status"] == "completed" for topic in subject["topics"])
        subject["completed_topics"] = done
        subject["total_topics"] = total
        subject["progress"] = round(100 * done / total) if total else 0
        subject["upcoming_tests"] = [row_dict(row) for row in db.execute(
            "SELECT * FROM events WHERE event_type='exam' AND confirmed=1 AND starts_at>=? AND subject_id=? ORDER BY starts_at LIMIT 3",
            (datetime.now().astimezone().isoformat(timespec="minutes"), subject["id"]),
        )]
    return subjects


def dashboard_state(db):
    today = date.today().isoformat()
    week_start = date.fromordinal(date.today().toordinal() - date.today().weekday()).isoformat()
    return {
        "profile": profile(db),
        "subjects": subject_list(db),
        "events": [row_dict(row) for row in db.execute(
            "SELECT e.*, s.name AS subject_name FROM events e LEFT JOIN subjects s ON s.id=e.subject_id ORDER BY e.starts_at LIMIT 150"
        )],
        "goals": [row_dict(row) for row in db.execute(
            "SELECT g.*, s.name AS subject_name FROM goals g LEFT JOIN subjects s ON s.id=g.subject_id ORDER BY g.completed, g.target_date, g.id"
        )],
        "today_sessions": [row_dict(row) for row in db.execute(
            "SELECT ss.*, s.name AS subject_name FROM study_sessions ss LEFT JOIN subjects s ON s.id=ss.subject_id WHERE substr(studied_at,1,10)=? ORDER BY studied_at DESC", (today,)
        )],
        "today_minutes": db.execute("SELECT COALESCE(SUM(minutes),0) FROM study_sessions WHERE substr(studied_at,1,10)=?", (today,)).fetchone()[0],
        "week_minutes": db.execute("SELECT COALESCE(SUM(minutes),0) FROM study_sessions WHERE substr(studied_at,1,10)>=?", (week_start,)).fetchone()[0],
        "conversations": [row_dict(row) for row in db.execute(
            "SELECT id, subject, question, answer, created_at FROM conversations ORDER BY id DESC LIMIT 5"
        )],
        "coding_profiles": [row_dict(row) for row in db.execute("SELECT * FROM coding_profiles ORDER BY platform")],
        "announcements": [row_dict(row) for row in db.execute(
            "SELECT * FROM announcements WHERE status='pending' ORDER BY source_at, id LIMIT 100"
        )],
    }
