"""Run explicit live Groq and Hindsight checks using the configured credentials.

This sends one short request to Groq and writes a uniquely marked integration-check
memory to the configured Hindsight bank, then recalls it. It never prints secrets.
"""

import os
import sys
import time
import uuid
from importlib.metadata import version
from inspect import signature
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[1]
load_dotenv(PROJECT_ROOT / ".env", override=False)
sys.path.insert(0, str(Path(__file__).resolve().parent))

from memory import HindsightMemory  # noqa: E402
from tutor import GroqTutor  # noqa: E402
from hindsight_client import Hindsight  # noqa: E402


MAX_RECALL_ATTEMPTS = 6
RECALL_RETRY_BASE_SECONDS = 1
RECALL_RETRY_MAX_SECONDS = 8


def _fields(obj):
    """Return safe field names without dumping stored memory contents."""
    return list(getattr(type(obj), "model_fields", {})) or list(getattr(type(obj), "__annotations__", {}))


def main() -> int:
    missing = [key for key in ("GROQ_API_KEY", "HINDSIGHT_API_KEY", "HINDSIGHT_BANK_ID") if not os.getenv(key)]
    if missing:
        print("Missing required environment configuration: " + ", ".join(missing))
        return 2

    failed = False
    marker = f"studymate-check-{uuid.uuid4().hex}"
    distinctive_phrase = f"violet nebula {marker}"
    recall_query = (
        "In the new StudyMate integration verification memory about introductory astronomy, "
        "what distinctive phrase was recorded? Return the phrase containing the violet nebula."
    )
    memory = None
    try:
        print("hindsight-client version:", version("hindsight-client"))
        print("Hindsight.retain signature:", signature(Hindsight.retain))
        print("Hindsight.recall signature:", signature(Hindsight.recall))
        memory = HindsightMemory.from_env()
        bank_id = memory.bank_id
        print("Configured Hindsight bank ID:", bank_id)
        retain_result = memory.client.retain(
            bank_id=memory.bank_id,
            content=(
                "This is a StudyMate integration verification record about introductory astronomy. "
                "It exists to verify that a newly retained Hindsight memory can be recalled. "
                f"Its unique distinctive phrase is {distinctive_phrase}."
            ),
            context="StudyMate integration verification",
        )
        print(
            "Hindsight retain response:",
            type(retain_result).__name__,
            "fields=", _fields(retain_result),
            "success=", getattr(retain_result, "success", None),
            "items_count=", getattr(retain_result, "items_count", None),
            "var_async=", getattr(retain_result, "var_async", None),
            "returned_bank_matches=", getattr(retain_result, "bank_id", None) == bank_id,
        )
        if not getattr(retain_result, "success", False) or getattr(retain_result, "bank_id", None) != bank_id:
            print("Hindsight retain did not confirm storage in the configured bank.")
            failed = True
        else:
            print("Hindsight retain: succeeded")
            print("Recall uses the same bank ID:", bank_id)

            for attempt in range(1, MAX_RECALL_ATTEMPTS + 1):
                # Use the SDK's real RecallResponse directly so diagnostics can
                # inspect structure without flattening it in HindsightMemory.recall.
                response = memory.client.recall(
                    bank_id=bank_id,
                    query=recall_query,
                    budget="high",
                    trace=True,
                    include_chunks=True,
                    include_source_facts=True,
                )
                results = getattr(response, "results", None)
                if results is None:
                    print("Hindsight recall response has no results field.")
                    failed = True
                    break
                result_matches = [item for item in results if marker in getattr(item, "text", "")]
                chunks = getattr(response, "chunks", None) or {}
                chunk_matches = [item for item in chunks.values() if marker in getattr(item, "chunk_text", "")]
                source_facts = getattr(response, "source_facts", None) or {}
                source_matches = [item for item in source_facts.values() if marker in getattr(item, "text", "")]
                matches = result_matches + chunk_matches + source_matches
                print(
                    f"Recall attempt {attempt}/{MAX_RECALL_ATTEMPTS}: "
                    f"response={type(response).__name__}, fields={_fields(response)}, "
                    f"results={len(results)}, result_fields={_fields(results[0]) if results else []}, "
                    f"chunks={len(chunks)}, source_facts={len(source_facts)}, "
                    f"trace_fields={list(getattr(response, 'trace', {}).keys()) if isinstance(getattr(response, 'trace', None), dict) else None}, "
                    f"result_types={[getattr(item, 'type', None) for item in results[:5]]}, "
                    f"marker_in_results={bool(result_matches)}, marker_in_chunks={bool(chunk_matches)}, "
                    f"marker_in_source_facts={bool(source_matches)}"
                )
                if matches:
                    score_obj = getattr(matches[0], "scores", None)
                    score_dump = score_obj.model_dump() if score_obj is not None and hasattr(score_obj, "model_dump") else None
                    print("Hindsight recall: succeeded; unique marker returned")
                    if score_dump is not None:
                        print("Matched result score fields:", score_dump)
                    break
                if attempt < MAX_RECALL_ATTEMPTS:
                    delay = min(RECALL_RETRY_BASE_SECONDS * (2 ** (attempt - 1)), RECALL_RETRY_MAX_SECONDS)
                    print(f"Marker not present yet; retrying in {delay}s.")
                    time.sleep(delay)
            else:
                print("Hindsight recall: request completed, but the unique marker was absent after bounded retries.")
                failed = True
    except Exception as exc:
        print(f"Hindsight live check failed ({type(exc).__name__}); provider detail omitted to protect credentials.")
        failed = True
    finally:
        if memory is not None:
            try:
                memory.close()
            except Exception as exc:
                print(f"Hindsight cleanup failed ({type(exc).__name__}).")

    tutor = None
    try:
        tutor = GroqTutor.from_env()
        answer = tutor.answer(
            "In one short sentence, what is photosynthesis?",
            "2",
            recalled_context="",
        )
        print("Groq chat completion: succeeded")
        print("Groq response: " + answer.replace("\n", " ")[:240])
    except Exception as exc:
        print(f"Groq live check failed ({type(exc).__name__}); details omitted to protect credentials.")
        failed = True
    finally:
        if tutor is not None:
            try:
                tutor.close()
            except Exception as exc:
                print(f"Groq cleanup failed ({type(exc).__name__}).")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
