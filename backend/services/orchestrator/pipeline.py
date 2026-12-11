"""
Main orchestration pipeline — the state machine that drives the entire
Design-First, Code-Second flow.

Phase A: Technical Lead Cofounder (negotiation → architecture)
Phase B: Sandboxed Execution (architecture → execution)  [Phase 3]
Phase C: Feedback Loop (execution → evaluation)           [Phase 4]
Phase D: Deployment (evaluation → deployment)              [Phase 4]

This module implements Phase A: the negotiation (Phase 1 of the MVP) and,
once the Technical Lead finalizes, Mermaid architecture generation
(Phase 2 of the MVP).
The LLM now uses a "Pitch & Refine" conversational flow —
no Decision Cards, just natural markdown responses.
"""

import difflib
import logging
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.websocket.handler import manager
from core.models import ArchitectureSnapshot, Conversation, Message
from core.config import settings
from schemas.ws_events import EventType
from services.architect.architect import (
    ArchitectureResult,
    generateArchitecture,
    renderArchitectureMarkdown,
)
from services.llm.router import LlmRole, chatCompletion

logger = logging.getLogger(__name__)

# Load system prompts
_promptDir = Path(__file__).parent.parent / "llm" / "prompts"
COFOUNDER_SYSTEM_PROMPT = (_promptDir / "cofounder_system.txt").read_text(encoding="utf-8")
ARCHITECT_SYSTEM_PROMPT = (_promptDir / "architect_system.txt").read_text(encoding="utf-8")


# ── Finalize Detector ──────────────────────────────────────────

def detectFinalize(content: str) -> bool:
    """Check if the LLM wants to finalize the architecture."""
    triggers = [
        "finalize_architecture",
        "all constraints are locked",
        "generate the architecture diagrams",
        "I will now generate the architecture",
    ]
    lowerContent = content.lower()
    return any(t.lower() in lowerContent for t in triggers)


# ── Conversation History Builder ───────────────────────────────

async def buildMessageHistory(
    session: AsyncSession,
    conversationId: str,
) -> list[dict]:
    """
    Load all messages for a conversation and format them for the LLM.
    """
    result = await session.execute(
        select(Message)
        .where(Message.conversationId == conversationId)
        .order_by(Message.createdAt)
    )
    messages = result.scalars().all()

    history = [{"role": "system", "content": COFOUNDER_SYSTEM_PROMPT}]
    for msg in messages:
        role = msg.role
        if role in ("user", "assistant", "system"):
            history.append({"role": role, "content": msg.content})

    return history


# ── Main Chat Handler ──────────────────────────────────────────

async def handleUserMessage(
    session: AsyncSession,
    conversationId: str,
    userContent: str,
    clientId: str = "default",
) -> str:
    """
    Process a user message through the Technical Lead pipeline.
    1. Save user message to DB
    2. Build chat history
    3. Call the Cofounder LLM
    4. Detect finalize trigger
    5. Save assistant message to DB
    6. Emit WS events
    """
    # 1. Save user message
    userMsg = Message(
        conversationId=conversationId,
        role="user",
        content=userContent,
    )
    session.add(userMsg)
    await session.flush()

    # 2. Build history
    history = await buildMessageHistory(session, conversationId)

    # 3. Call Cofounder LLM
    assistantContent = await chatCompletion(
        role=LlmRole.COFOUNDER,
        messages=history,
        temperature=0.7,
        maxTokens=4096,
    )

    # 4. Check for finalize trigger
    shouldFinalize = detectFinalize(assistantContent)

    # 5. Save assistant message
    assistantMsg = Message(
        conversationId=conversationId,
        role="assistant",
        content=assistantContent,
    )
    session.add(assistantMsg)

    # 6. Emit events — send the raw markdown content to the frontend
    await manager.sendEvent(
        EventType.CHAT_MESSAGE,
        {
            "role": "assistant",
            "content": assistantContent,
        },
        clientId=clientId,
    )

    # Handle finalize
    if shouldFinalize:
        conversation = await session.get(Conversation, conversationId)
        if conversation:
            conversation.phase = "architecture"

        await manager.sendEvent(
            EventType.PHASE_CHANGE,
            {"from_phase": "negotiation", "to_phase": "architecture"},
            clientId=clientId,
        )

        logger.info(f"Architecture finalization triggered for {conversationId}")
        await session.flush()
        finalHistory = history + [{"role": "assistant", "content": assistantContent}]
        await runArchitecturePhase(session, conversationId, finalHistory, clientId)

    await session.commit()
    return assistantContent


# ── Phase 2: Architecture Generation ───────────────────────────

async def _callArchitect(messages: list[dict]) -> str:
    return await chatCompletion(
        role=LlmRole.ARCHITECT,
        messages=messages,
        temperature=0.2,
        maxTokens=4096,
    )


def _diagramDiff(previous: str | None, current: str) -> str | None:
    """Unified diff against the previous snapshot's version of a diagram."""
    if not previous or previous == current:
        return None
    lines = difflib.unified_diff(
        previous.splitlines(), current.splitlines(),
        fromfile="previous", tofile="current", lineterm="",
    )
    return "\n".join(lines)


def writeArchitectureFile(conversationId: str, result: ArchitectureResult) -> Path:
    """Write TARGET_ARCHITECTURE.md into the conversation's workspace for the Executor."""
    workspace = Path(settings.architecture_output_dir) / conversationId
    workspace.mkdir(parents=True, exist_ok=True)
    path = workspace / settings.aider_architecture_file
    path.write_text(renderArchitectureMarkdown(result), encoding="utf-8")
    return path


async def runArchitecturePhase(
    session: AsyncSession,
    conversationId: str,
    history: list[dict],
    clientId: str = "default",
    callLlm=_callArchitect,
) -> ArchitectureResult:
    """
    Generate the three diagrams, validate them (with repair passes), save a
    new snapshot version, write TARGET_ARCHITECTURE.md and push only the
    valid diagrams to the frontend.
    """
    try:
        result = await generateArchitecture(ARCHITECT_SYSTEM_PROMPT, history, callLlm)
    except Exception as exc:  # LLM/network failure
        logger.exception(f"Architect generation failed for {conversationId}")
        await manager.sendEvent(
            EventType.ERROR,
            {"message": f"Architecture generation failed: {exc}"},
            clientId=clientId,
        )
        return ArchitectureResult(problems=[str(exc)])

    previous = (await session.execute(
        select(ArchitectureSnapshot)
        .where(ArchitectureSnapshot.conversationId == conversationId)
        .order_by(ArchitectureSnapshot.version.desc())
        .limit(1)
    )).scalar_one_or_none()
    nextVersion = (previous.version + 1) if previous else 1

    if result.diagrams:
        session.add(ArchitectureSnapshot(
            conversationId=conversationId,
            version=nextVersion,
            flowchart=result.diagrams.get("flowchart"),
            erd=result.diagrams.get("erd"),
            sequence=result.diagrams.get("sequence"),
            isFinalized=result.isValid,
        ))

    # Only validated diagrams reach the frontend
    for diagramType, source in result.diagrams.items():
        previousSource = getattr(previous, diagramType, None) if previous else None
        await manager.sendEvent(
            EventType.GRAPH_UPDATE,
            {
                "diagram_type": diagramType,
                "mermaid_source": source,
                "diff": _diagramDiff(previousSource, source),
                "version": nextVersion,
            },
            clientId=clientId,
        )

    if result.isValid:
        path = writeArchitectureFile(conversationId, result)
        logger.info(f"Architecture v{nextVersion} for {conversationId} written to {path}")
    else:
        failed = sorted({p.split(":")[0] for p in result.problems})
        await manager.sendEvent(
            EventType.ERROR,
            {
                "message": (
                    f"The architect could not produce valid diagrams after "
                    f"{result.attempts} attempts ({', '.join(failed)})."
                ),
                "problems": result.problems,
            },
            clientId=clientId,
        )
    return result
