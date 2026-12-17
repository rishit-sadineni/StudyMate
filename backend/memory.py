"""Adapter for the official Hindsight Cloud Python client."""

import os


class MemoryConfigurationError(RuntimeError):
    """Hindsight credentials or bank configuration are missing."""


class MemoryOperationError(RuntimeError):
    """A Hindsight operation failed, without retaining the provider message."""

    def __init__(self, operation: str, error_type: str):
        super().__init__(f"Hindsight {operation} failed")
        self.operation = operation
        self.error_type = error_type


class HindsightMemory:
    def __init__(self, client, bank_id: str):
        self.client = client
        self.bank_id = bank_id

    @classmethod
    def from_env(cls):
        api_key = os.getenv("HINDSIGHT_API_KEY")
        bank_id = os.getenv("HINDSIGHT_BANK_ID")
        if not api_key or not bank_id:
            raise MemoryConfigurationError(
                "Hindsight is not configured. Set HINDSIGHT_API_KEY and HINDSIGHT_BANK_ID."
            )
        try:
            from hindsight_client import Hindsight
            client = Hindsight(
                base_url=os.getenv("HINDSIGHT_BASE_URL", "https://api.hindsight.ai"),
                api_key=api_key,
                timeout=float(os.getenv("HINDSIGHT_TIMEOUT", "30")),
            )
        except ImportError as exc:
            raise MemoryConfigurationError("Install hindsight-client to use learning memory.") from exc
        except (TypeError, ValueError) as exc:
            raise MemoryConfigurationError("Hindsight configuration is invalid.") from exc
        return cls(client, bank_id)

    def recall(self, query: str) -> str:
        """Return only text returned by a successful SDK recall call."""
        try:
            result = self.client.recall(bank_id=self.bank_id, query=query)
            memories = getattr(result, "results", None)
            if memories is None:
                raise ValueError("Recall response did not contain results")
            return "\n".join(
                text for item in memories
                if isinstance((text := getattr(item, "text", None)), str) and text.strip()
            )
        except Exception as exc:
            raise MemoryOperationError("recall", type(exc).__name__) from None

    def retain_student_question(self, question: str) -> None:
        self._retain(
            content=f"Student asked an academic question: {question}",
            context="StudyMate student learning interaction",
            operation="retain_student_question",
        )

    def retain_learning_context(self, content: str, context: str = "StudyMate student workspace update") -> None:
        """Persist a profile, subject, goal, or progress change to Hindsight."""
        self._retain(content=content, context=context, operation="retain_learning_context")

    def retain_tutor_answer(self, question: str, answer: str) -> None:
        self._retain(
            content=f"For the student's question '{question}', StudyMate explained: {answer}",
            context="StudyMate tutor response",
            operation="retain_tutor_answer",
        )

    def retain_feedback(self, question: str, feedback: str) -> None:
        feedback_text = {
            "understood": "The student said they understood the explanation.",
            "simpler": "The student requested a simpler explanation and may benefit from lower-complexity wording.",
        }.get(feedback)
        if feedback_text is None:
            raise ValueError("Unsupported feedback value")
        self._retain(
            content=f"{feedback_text} The related question was: {question}",
            context="StudyMate learning feedback",
            operation="retain_feedback",
        )

    def _retain(self, *, content: str, context: str, operation: str) -> None:
        try:
            self.client.retain(
                bank_id=self.bank_id,
                content=content,
                context=context,
            )
        except Exception as exc:
            raise MemoryOperationError(operation, type(exc).__name__) from None

    def close(self) -> None:
        self.client.close()
