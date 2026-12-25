import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from uuid import uuid4


@dataclass
class AgentResult:
    answer: str = ""
    steps: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    duration: float = 0.0
    stop_reason: str = ""
    trace: list[dict[str, Any]] = field(default_factory=list)

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


def save_trace(result: AgentResult) -> Path:
    """Сохраняет результат запуска агента в JSON."""

    directory = Path(__file__).resolve().parents[1] / "traces"
    directory.mkdir(exist_ok=True)

    path = directory / f"{uuid4().hex}.json"

    data = asdict(result)
    data["total_tokens"] = result.total_tokens

    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    return path