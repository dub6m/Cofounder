"""
Turns the system flowchart into a build order for the Executor.

Every edge A --> B is read as "A depends on B" (A calls / reads from B),
so B must be built before A. Components with no dependencies come first.
Cycles are reported and broken deterministically so a plan is always
produced.
"""

import re
from dataclasses import dataclass, field

from services.architect.mermaid_parser import headerLine

# ── Patterns ───────────────────────────────────────────────────

NODE_TOKEN_RE = re.compile(
    r"^\s*(?P<id>[A-Za-z0-9_][\w\-]*)"
    r"(?P<shape>\[\[.*?\]\]|\[\(.*?\)\]|\(\(.*?\)\)|\(\[.*?\]\)|\[/.*?/\]|\[\\.*?\\\]|\{\{.*?\}\}"
    r"|\[.*?\]|\(.*?\)|\{.*?\}|>.*?\])?"
)
ARROW_RE = re.compile(
    r"\s*(?:<?-{2,}>|<?-{2,}[ox]|-{3,}|<?={2,}>|={3,}|<?-\.+->|-\.+-|~~~"
    r"|--\s[^->]+?\s-->|==\s[^=>]+?\s==>)\s*(?:\|[^|]*\|)?\s*"
)
SKIP_RE = re.compile(r"^(classDef|class|style|linkStyle|click|direction|subgraph|end)\b")
LABEL_STRIP_RE = re.compile(r'^[\[\(\{>/\\]+|[\]\)\}/\\]+$')


# ── Data ───────────────────────────────────────────────────────

@dataclass
class BuildPlan:
    order: list[str] = field(default_factory=list)         # node ids, dependencies first
    labels: dict[str, str] = field(default_factory=dict)   # node id -> readable label
    layers: list[list[str]] = field(default_factory=list)  # nodes that can be built in parallel
    brokenEdges: list[tuple[str, str]] = field(default_factory=list)

    def describe(self) -> list[str]:
        return [f"{self.labels.get(nodeId, nodeId)} ({nodeId})" for nodeId in self.order]


# ── Graph Extraction ───────────────────────────────────────────

def _cleanLabel(shape: str) -> str:
    label = LABEL_STRIP_RE.sub("", shape or "").strip().strip('"').strip()
    return label


def _splitChain(line: str) -> list[str]:
    """Split 'A --> B -->|x| C' into ['A', 'B', 'C'] node fragments."""
    return [part for part in ARROW_RE.split(line) if part.strip()]


def parseFlowchartEdges(source: str) -> tuple[list[str], dict[str, str], list[tuple[str, str]]]:
    """Return (nodes in first-seen order, labels, edges as (from, to))."""
    nodes: list[str] = []
    labels: dict[str, str] = {}
    edges: list[tuple[str, str]] = []
    headerNumber, _ = headerLine(source)

    def addNode(fragment: str) -> str | None:
        groups = []
        for piece in fragment.split("&"):
            match = NODE_TOKEN_RE.match(piece)
            if not match:
                continue
            nodeId = match.group("id")
            if nodeId not in labels:
                nodes.append(nodeId)
                labels[nodeId] = nodeId
            if match.group("shape"):
                labels[nodeId] = _cleanLabel(match.group("shape")) or nodeId
            groups.append(nodeId)
        return groups

    for index, raw in enumerate(source.splitlines(), start=1):
        line = raw.strip().rstrip(";")
        if index <= headerNumber or not line or line.startswith("%%") or SKIP_RE.match(line):
            continue
        fragments = _splitChain(line)
        groups = [addNode(fragment) for fragment in fragments]
        for left, right in zip(groups, groups[1:]):
            for src in left or []:
                for dst in right or []:
                    if src != dst and (src, dst) not in edges:
                        edges.append((src, dst))
    return nodes, labels, edges


# ── Sorting ────────────────────────────────────────────────────

def buildOrder(source: str) -> BuildPlan:
    """
    Compute a dependency-first build order from a flowchart.

    Uses Kahn's algorithm on the reversed edges, keeping first-seen order
    for ties. When a cycle blocks progress, the edge into the earliest
    remaining node is dropped and recorded in brokenEdges.
    """
    nodes, labels, edges = parseFlowchartEdges(source)
    position = {nodeId: i for i, nodeId in enumerate(nodes)}
    # dependsOn[a] = set of b where a --> b
    dependsOn: dict[str, set[str]] = {nodeId: set() for nodeId in nodes}
    for src, dst in edges:
        dependsOn[src].add(dst)

    plan = BuildPlan(labels=labels)
    remaining = set(nodes)
    while remaining:
        ready = sorted(
            (n for n in remaining if not (dependsOn[n] & remaining)),
            key=position.get,
        )
        if not ready:
            # Cycle: release the earliest remaining node by dropping its pending deps
            victim = min(remaining, key=position.get)
            for dep in sorted(dependsOn[victim] & remaining, key=position.get):
                plan.brokenEdges.append((victim, dep))
            dependsOn[victim] -= remaining
            continue
        plan.layers.append(ready)
        plan.order.extend(ready)
        remaining -= set(ready)
    return plan
