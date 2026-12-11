"""
Structural validator for the three Mermaid diagram kinds Cofounder uses.

It is a fast regex/line-based check, not a full Mermaid parser: it catches
the mistakes LLMs actually make (wrong header, unbalanced brackets, broken
arrows, bad ERD cardinality, unclosed subgraph/loop blocks, stray prose)
so that invalid diagrams never reach the frontend. Each issue carries a
line number so it can be fed back to the Architect for a repair pass.
"""

import re
from dataclasses import dataclass

from services.architect.mermaid_parser import classifyDiagram, headerLine

# ── Data ───────────────────────────────────────────────────────


@dataclass
class ValidationIssue:
    line: int
    message: str

    def __str__(self) -> str:
        return f"line {self.line}: {self.message}" if self.line else self.message


# ── Patterns ───────────────────────────────────────────────────

FLOWCHART_HEADER_RE = re.compile(r"^(graph|flowchart)(\s+(TD|TB|BT|RL|LR))?\s*;?$", re.IGNORECASE)
FLOWCHART_KEYWORD_RE = re.compile(
    r"^(classDef|class|style|linkStyle|click|direction|subgraph|end)\b"
)
FLOWCHART_ARROW_RE = re.compile(
    r"(<?-{2,}>|<?-{2,}[ox]|-{3,}|<?={2,}>|={3,}|<?-\.+->|-\.+-|~~~|--\s.+?\s-->|--\s.+?\s---|==\s.+?\s==>)"
)
FLOWCHART_NODE_RE = re.compile(r"^[A-Za-z0-9_][\w\-]*\s*(\[|\(|\{|>|:::|$)")

ERD_ENTITY_NAME = r"[A-Za-z_][\w\-]*"
ERD_RELATION_RE = re.compile(
    rf"^({ERD_ENTITY_NAME}|\"[^\"]+\")\s+(\|o|\|\||\}}o|\}}\|)(--|\.\.)(o\||\|\||o\{{|\|\{{)\s+"
    rf"({ERD_ENTITY_NAME}|\"[^\"]+\")\s*:\s*(\S.*)$"
)
ERD_BLOCK_OPEN_RE = re.compile(rf"^({ERD_ENTITY_NAME})(\s*\[[^\]]*\])?\s*\{{$")
ERD_ENTITY_ALONE_RE = re.compile(rf"^{ERD_ENTITY_NAME}$")
ERD_ATTRIBUTE_RE = re.compile(
    r"^[A-Za-z][\w\-\(\)\[\],]*\s+[A-Za-z_\*][\w\-]*"
    r"(\s+(PK|FK|UK)(\s*,\s*(PK|FK|UK))*)?(\s+\"[^\"]*\")?$"
)

SEQ_PARTICIPANT_RE = re.compile(r"^(participant|actor)\s+\S+(\s+as\s+.+)?$")
SEQ_MESSAGE_RE = re.compile(
    r"^(?P<src>[^\s:+\-][^:]*?)\s*(?P<arrow>--?>>|--?>|--?x|--?\))\s*[+\-]?\s*(?P<dst>[^\s:+\-][^:]*?)\s*:\s*(?P<text>.*)$"
)
SEQ_NOTE_RE = re.compile(r"^note\s+(left of|right of|over)\s+[^:]+:\s*.*$", re.IGNORECASE)
SEQ_BLOCK_OPEN_RE = re.compile(r"^(loop|alt|opt|par|critical|break|rect|box)\b")
SEQ_BLOCK_MIDDLE_RE = re.compile(r"^(else|and|option)\b")
SEQ_SIMPLE_RE = re.compile(r"^(autonumber|title\b.*|activate\s+\S+|deactivate\s+\S+|destroy\s+\S+|create\s+.+)$")

BRACKET_PAIRS = {")": "(", "]": "[", "}": "{"}


# ── Public API ─────────────────────────────────────────────────

def validateMermaid(source: str, diagramType: str) -> list[ValidationIssue]:
    """Validate one diagram. An empty list means it passed."""
    if not source or not source.strip():
        return [ValidationIssue(0, "Diagram is empty.")]

    actualType = classifyDiagram(source)
    if actualType != diagramType:
        _, header = headerLine(source)
        return [ValidationIssue(0, f"Expected a {diagramType} diagram but the header is '{header[:40]}'.")]

    issues = _checkCommon(source, checkBrackets=(diagramType == "flowchart"))
    if diagramType == "flowchart":
        issues += _checkFlowchart(source)
    elif diagramType == "erd":
        issues += _checkErd(source)
    elif diagramType == "sequence":
        issues += _checkSequence(source)
    return issues


def validateArchitecture(diagrams: dict[str, str]) -> dict[str, list[ValidationIssue]]:
    """Validate every diagram; returns only the types that have issues."""
    report: dict[str, list[ValidationIssue]] = {}
    for diagramType, source in diagrams.items():
        issues = validateMermaid(source, diagramType)
        if issues:
            report[diagramType] = issues
    return report


# ── Shared Checks ──────────────────────────────────────────────

def _bodyLines(source: str):
    """Yield (lineNumber, strippedLine) after the header, skipping blanks and comments."""
    headerNumber, _ = headerLine(source)
    for index, raw in enumerate(source.splitlines(), start=1):
        line = raw.strip()
        if index <= headerNumber or not line or line.startswith("%%"):
            continue
        yield index, line


def _checkCommon(source: str, checkBrackets: bool) -> list[ValidationIssue]:
    """
    Checks shared by every diagram. Bracket balance only matters for
    flowchart node shapes; in sequence and ERD text, brackets are free text
    (and sequence arrows like '-)' use them), so only quotes are checked there.
    """
    issues = []
    for index, raw in enumerate(source.splitlines(), start=1):
        if "```" in raw:
            issues.append(ValidationIssue(index, "Stray code fence inside the diagram."))
        if checkBrackets:
            problem = _bracketProblem(raw)
        else:
            problem = "Unclosed double quote." if raw.count('"') % 2 else ""
        if problem:
            issues.append(ValidationIssue(index, problem))
    return issues


def _bracketProblem(line: str) -> str:
    """Report unbalanced (), [] or {} on one flowchart line, ignoring quoted text."""
    stripped = re.sub(r'"[^"]*"', '""', line)
    stripped = re.sub(r"(?<=[\w])>[^\]]*\]", "", stripped)  # asymmetric shape A>label]
    if stripped.count('"') % 2:
        return "Unclosed double quote."
    stack = []
    for ch in stripped:
        if ch in "([{":
            stack.append(ch)
        elif ch in BRACKET_PAIRS:
            if not stack or stack[-1] != BRACKET_PAIRS[ch]:
                return f"Unbalanced '{ch}'."
            stack.pop()
    return f"Unclosed '{stack[-1]}'." if stack else ""


# ── Flowchart ──────────────────────────────────────────────────

def _checkFlowchart(source: str) -> list[ValidationIssue]:
    issues = []
    headerNumber, header = headerLine(source)
    if not FLOWCHART_HEADER_RE.match(header):
        issues.append(ValidationIssue(headerNumber, f"Invalid flowchart header '{header}'. Use e.g. 'graph TD'."))

    openSubgraphs = []
    edgeCount = 0
    for index, line in _bodyLines(source):
        line = line.rstrip(";").strip()
        keyword = FLOWCHART_KEYWORD_RE.match(line)
        if keyword:
            if keyword.group(1) == "subgraph":
                openSubgraphs.append(index)
            elif keyword.group(1) == "end":
                if not openSubgraphs:
                    issues.append(ValidationIssue(index, "'end' without a matching 'subgraph'."))
                else:
                    openSubgraphs.pop()
            continue
        if FLOWCHART_ARROW_RE.search(line):
            edgeCount += 1
            if re.search(r"(-->|---|==>)\s*$", line):
                issues.append(ValidationIssue(index, "Edge has no target node."))
            elif re.match(r"^\s*(-->|---|==>|-\.->)", line):
                issues.append(ValidationIssue(index, "Edge has no source node."))
            continue
        if FLOWCHART_NODE_RE.match(line):
            continue
        issues.append(ValidationIssue(index, f"Unrecognised flowchart statement: '{line[:60]}'."))

    for index in openSubgraphs:
        issues.append(ValidationIssue(index, "'subgraph' is never closed with 'end'."))
    if edgeCount == 0:
        issues.append(ValidationIssue(0, "Flowchart has no edges between components."))
    return issues


# ── ERD ────────────────────────────────────────────────────────

def _checkErd(source: str) -> list[ValidationIssue]:
    issues = []
    openEntity = None  # (lineNumber, name)
    relationCount = 0
    entityCount = 0
    for index, line in _bodyLines(source):
        if openEntity:
            if line == "}":
                openEntity = None
            elif not ERD_ATTRIBUTE_RE.match(line):
                issues.append(ValidationIssue(index, f"Invalid attribute in {openEntity[1]}: '{line[:60]}'."))
            continue
        blockOpen = ERD_BLOCK_OPEN_RE.match(line)
        if blockOpen:
            openEntity = (index, blockOpen.group(1))
            entityCount += 1
            continue
        if ERD_RELATION_RE.match(line):
            relationCount += 1
            continue
        if ERD_ENTITY_ALONE_RE.match(line):
            continue
        if line == "}":
            issues.append(ValidationIssue(index, "'}' without an open entity block."))
            continue
        issues.append(ValidationIssue(
            index,
            f"Invalid ERD statement: '{line[:60]}'. Relationships look like 'USER ||--o{{ ORDER : places'.",
        ))

    if openEntity:
        issues.append(ValidationIssue(openEntity[0], f"Entity block {openEntity[1]} is never closed with '}}'."))
    if entityCount == 0:
        issues.append(ValidationIssue(0, "ERD defines no entity attributes; each entity needs a { ... } block."))
    if relationCount == 0 and entityCount > 1:
        issues.append(ValidationIssue(0, "ERD has several entities but no relationships."))
    return issues


# ── Sequence ───────────────────────────────────────────────────

def _checkSequence(source: str) -> list[ValidationIssue]:
    issues = []
    openBlocks = []
    messageCount = 0
    for index, line in _bodyLines(source):
        if line == "end":
            if not openBlocks:
                issues.append(ValidationIssue(index, "'end' without an open loop/alt/opt/par block."))
            else:
                openBlocks.pop()
            continue
        if SEQ_BLOCK_OPEN_RE.match(line):
            openBlocks.append(index)
            continue
        if SEQ_BLOCK_MIDDLE_RE.match(line):
            if not openBlocks:
                issues.append(ValidationIssue(index, f"'{line.split()[0]}' outside of a block."))
            continue
        if SEQ_MESSAGE_RE.match(line):
            messageCount += 1
            continue
        if SEQ_PARTICIPANT_RE.match(line) or SEQ_NOTE_RE.match(line) or SEQ_SIMPLE_RE.match(line):
            continue
        issues.append(ValidationIssue(
            index,
            f"Invalid sequence statement: '{line[:60]}'. Messages look like 'Client->>Server: Request'.",
        ))

    for index in openBlocks:
        issues.append(ValidationIssue(index, "Block is never closed with 'end'."))
    if messageCount == 0:
        issues.append(ValidationIssue(0, "Sequence diagram has no messages."))
    return issues
