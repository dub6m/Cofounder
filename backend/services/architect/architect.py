"""
Mermaid Architect service.

Asks the Architect LLM for the three diagrams, validates them, and feeds
any problems back for a repair pass. Only a fully valid set is returned
as valid, so invalid Mermaid never reaches the frontend.

The LLM call is injected (callLlm) so this module has no SDK dependencies
and can be tested with a fake.
"""

import logging
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from services.architect.mermaid_parser import DIAGRAM_TYPES, parseArchitectureResponse
from services.architect.mermaid_validator import validateArchitecture
from services.architect.topo_sorter import BuildPlan, buildOrder

logger = logging.getLogger(__name__)

LlmCall = Callable[[list[dict]], Awaitable[str]]

DIAGRAM_TITLES = {
    "flowchart": "System Flowchart",
    "erd": "Entity Relationship Diagram",
    "sequence": "Sequence Diagram",
}


# ── Result ─────────────────────────────────────────────────────

@dataclass
class ArchitectureResult:
    diagrams: dict[str, str] = field(default_factory=dict)  # only valid diagrams
    problems: list[str] = field(default_factory=list)       # from the last attempt
    attempts: int = 0
    buildPlan: BuildPlan | None = None

    @property
    def isValid(self) -> bool:
        return not self.problems and all(t in self.diagrams for t in DIAGRAM_TYPES)


# ── Prompt Building ────────────────────────────────────────────

def buildArchitectMessages(systemPrompt: str, conversation: list[dict]) -> list[dict]:
    """Condense the negotiation into one brief for the Architect."""
    transcript = []
    for msg in conversation:
        if msg.get("role") in ("user", "assistant"):
            speaker = "Founder" if msg["role"] == "user" else "Technical Lead"
            transcript.append(f"{speaker}: {msg['content'].strip()}")
    brief = (
        "Here is the full negotiation between the founder and the Technical Lead. "
        "Every constraint in it is locked. Produce the three diagrams now.\n\n"
        + "\n\n".join(transcript)
    )
    return [
        {"role": "system", "content": systemPrompt},
        {"role": "user", "content": brief},
    ]


def buildRepairMessage(problems: list[str]) -> dict:
    listed = "\n".join(f"- {p}" for p in problems)
    return {
        "role": "user",
        "content": (
            "Those diagrams failed validation:\n"
            f"{listed}\n\n"
            "Return all three diagrams again, corrected, as three ```mermaid blocks "
            "(graph TD, erDiagram, sequenceDiagram) and nothing else."
        ),
    }


# ── Generation ─────────────────────────────────────────────────

def checkResponse(text: str) -> tuple[dict[str, str], list[str]]:
    """Parse and validate one Architect response. Returns (valid diagrams, problems)."""
    diagrams, problems = parseArchitectureResponse(text)
    report = validateArchitecture(diagrams)
    for diagramType, issues in report.items():
        for issue in issues:
            problems.append(f"{diagramType}: {issue}")
    validDiagrams = {t: s for t, s in diagrams.items() if t not in report}
    return validDiagrams, problems


async def generateArchitecture(
    systemPrompt: str,
    conversation: list[dict],
    callLlm: LlmCall,
    maxAttempts: int = 3,
) -> ArchitectureResult:
    """Generate, validate and repair the architecture diagrams."""
    messages = buildArchitectMessages(systemPrompt, conversation)
    result = ArchitectureResult()

    for attempt in range(1, maxAttempts + 1):
        result.attempts = attempt
        response = await callLlm(messages)
        validDiagrams, problems = checkResponse(response)
        # Keep the best valid version of each diagram seen so far
        result.diagrams.update(validDiagrams)
        result.problems = [p for p in problems if p.split(":")[0] not in result.diagrams]

        if result.isValid:
            break
        logger.warning(f"Architect attempt {attempt} failed validation: {problems}")
        messages = messages + [
            {"role": "assistant", "content": response},
            buildRepairMessage(problems),
        ]

    if "flowchart" in result.diagrams:
        result.buildPlan = buildOrder(result.diagrams["flowchart"])
    return result


# ── Markdown Output ────────────────────────────────────────────

def renderArchitectureMarkdown(result: ArchitectureResult, title: str = "Target Architecture") -> str:
    """Render TARGET_ARCHITECTURE.md, the file the Executor (Aider) reads."""
    lines = [f"# {title}", ""]
    for diagramType in DIAGRAM_TYPES:
        if diagramType in result.diagrams:
            lines += [f"## {DIAGRAM_TITLES[diagramType]}", "", "```mermaid", result.diagrams[diagramType], "```", ""]
    plan = result.buildPlan
    if plan and plan.order:
        lines += ["## Build Order", "", "Build dependencies first. Each step only needs the steps above it.", ""]
        for step, name in enumerate(plan.describe(), start=1):
            lines.append(f"{step}. {name}")
        if plan.brokenEdges:
            lines += ["", "Circular dependencies were found; these links were deferred:"]
            lines += [f"- {a} -> {b}" for a, b in plan.brokenEdges]
        lines.append("")
    return "\n".join(lines)
