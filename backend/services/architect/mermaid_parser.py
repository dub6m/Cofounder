"""
Extracts Mermaid diagrams from the Mermaid Architect's response and
classifies each one as a flowchart, ERD or sequence diagram.
"""

import re

# ── Constants ──────────────────────────────────────────────────

DIAGRAM_TYPES = ("flowchart", "erd", "sequence")

MERMAID_BLOCK_RE = re.compile(r"```mermaid[ \t]*\r?\n(.*?)```", re.DOTALL | re.IGNORECASE)
HEADER_TYPES = (
    (re.compile(r"^(graph|flowchart)\b", re.IGNORECASE), "flowchart"),
    (re.compile(r"^erDiagram\b"), "erd"),
    (re.compile(r"^sequenceDiagram\b"), "sequence"),
)


# ── Extraction ─────────────────────────────────────────────────

def extractMermaidBlocks(text: str) -> list[str]:
    """Return the body of every ```mermaid fenced block, in order."""
    return [block.strip("\n") for block in MERMAID_BLOCK_RE.findall(text or "")]


def headerLine(source: str) -> tuple[int, str]:
    """Return (1-based line number, text) of the first meaningful line."""
    inFrontmatter = False
    for index, raw in enumerate(source.splitlines(), start=1):
        line = raw.strip()
        if line == "---":
            inFrontmatter = not inFrontmatter
            continue
        if inFrontmatter or not line or line.startswith("%%"):
            continue
        return index, line
    return 0, ""


def classifyDiagram(source: str) -> str | None:
    """Map a Mermaid source to 'flowchart', 'erd' or 'sequence' by its header."""
    _, header = headerLine(source)
    for pattern, diagramType in HEADER_TYPES:
        if pattern.match(header):
            return diagramType
    return None


def parseArchitectureResponse(text: str) -> tuple[dict[str, str], list[str]]:
    """
    Split the Architect's response into one diagram per type.

    Returns (diagrams, problems). Problems cover missing blocks, unknown
    diagram kinds and duplicates; the first block of each type wins.
    """
    diagrams: dict[str, str] = {}
    problems: list[str] = []
    blocks = extractMermaidBlocks(text)
    if not blocks:
        problems.append("No ```mermaid blocks were found in the response.")

    for position, block in enumerate(blocks, start=1):
        diagramType = classifyDiagram(block)
        if diagramType is None:
            _, header = headerLine(block)
            problems.append(f"Block {position} has an unsupported header: '{header[:40]}'.")
        elif diagramType in diagrams:
            problems.append(f"Block {position} is a second {diagramType} diagram; only one is allowed.")
        else:
            diagrams[diagramType] = block

    for diagramType in DIAGRAM_TYPES:
        if diagramType not in diagrams:
            problems.append(f"The {diagramType} diagram is missing.")
    return diagrams, problems
