"""Tests for the Phase 2 Mermaid Architect (parser, validator, build order, repair loop)."""

import asyncio

from services.architect.architect import (
    generateArchitecture,
    renderArchitectureMarkdown,
)
from services.architect.mermaid_parser import classifyDiagram, parseArchitectureResponse
from services.architect.mermaid_validator import validateMermaid
from services.architect.topo_sorter import buildOrder

FLOWCHART = """graph TD
    WebApp[Next.js Frontend] -->|REST| APIGateway[FastAPI Gateway]
    APIGateway --> AuthService[Auth Service]
    APIGateway --> TaskService[Task Service]
    AuthService --> UserDB[(Postgres)]
    TaskService --> UserDB
    TaskService -.-> Cache[(Redis)]
"""

ERD = """erDiagram
    USER ||--o{ TASK : owns
    USER {
        uuid id PK
        string email UK
        datetime created_at
    }
    TASK {
        uuid id PK
        uuid user_id FK
        string title "short summary"
        boolean done
    }
"""

SEQUENCE = """sequenceDiagram
    actor User
    participant Web as WebApp
    User->>Web: Create task
    Web->>+APIGateway: POST /tasks
    alt not signed in
        APIGateway-->>Web: 401
    else signed in
        APIGateway->>TaskService: create(task)
        TaskService-->>-APIGateway: 201
    end
    Note over Web,APIGateway: JWT in header
"""


def fence(source: str) -> str:
    return f"```mermaid\n{source}```\n"


GOOD_RESPONSE = fence(FLOWCHART) + "\n" + fence(ERD) + "\n" + fence(SEQUENCE)


# ── Parser ─────────────────────────────────────────────────────

def testClassifiesAllThreeKinds():
    assert classifyDiagram(FLOWCHART) == "flowchart"
    assert classifyDiagram(ERD) == "erd"
    assert classifyDiagram(SEQUENCE) == "sequence"
    assert classifyDiagram("pie\n  \"a\": 1") is None


def testParsesGoodResponse():
    diagrams, problems = parseArchitectureResponse(GOOD_RESPONSE)
    assert problems == []
    assert set(diagrams) == {"flowchart", "erd", "sequence"}


def testReportsMissingDiagram():
    diagrams, problems = parseArchitectureResponse(fence(FLOWCHART))
    assert "flowchart" in diagrams
    assert any("erd diagram is missing" in p for p in problems)
    assert any("sequence diagram is missing" in p for p in problems)


# ── Validator ──────────────────────────────────────────────────

def testGoodDiagramsPass():
    assert validateMermaid(FLOWCHART, "flowchart") == []
    assert validateMermaid(ERD, "erd") == []
    assert validateMermaid(SEQUENCE, "sequence") == []


def testFlowchartErrorsHaveLineNumbers():
    bad = "graph TD\n    A[Start --> B\n    B -->\n    subgraph Core\n"
    issues = validateMermaid(bad, "flowchart")
    lines = {i.line for i in issues}
    assert 2 in lines  # unclosed bracket
    assert 3 in lines  # edge without target
    assert 4 in lines  # subgraph never closed


def testFlowchartRejectsProse():
    bad = "graph TD\n    A --> B\n    This connects the services together.\n"
    issues = validateMermaid(bad, "flowchart")
    assert any(i.line == 3 for i in issues)


def testErdRejectsBadCardinality():
    bad = "erDiagram\n    USER ||--<> ORDER : places\n    USER {\n        int id PK\n    }\n"
    issues = validateMermaid(bad, "erd")
    assert any(i.line == 2 for i in issues)


def testErdUnclosedEntity():
    bad = "erDiagram\n    USER {\n        int id PK\n"
    issues = validateMermaid(bad, "erd")
    assert any("never closed" in i.message for i in issues)


def testSequenceUnclosedBlockAndBadMessage():
    bad = "sequenceDiagram\n    A->>B: hi\n    loop every second\n    A => B hello\n"
    issues = validateMermaid(bad, "sequence")
    messages = " ".join(i.message for i in issues)
    assert "never closed" in messages
    assert any(i.line == 4 for i in issues)


def testWrongKindForSlot():
    issues = validateMermaid(ERD, "flowchart")
    assert issues and "Expected a flowchart" in issues[0].message


# ── Build Order ────────────────────────────────────────────────

def testBuildOrderPutsDependenciesFirst():
    plan = buildOrder(FLOWCHART)
    order = plan.order
    assert order.index("UserDB") < order.index("AuthService") < order.index("APIGateway")
    assert order.index("Cache") < order.index("TaskService") < order.index("APIGateway")
    assert order[-1] == "WebApp"
    assert plan.labels["UserDB"] == "Postgres"
    assert plan.labels["APIGateway"] == "FastAPI Gateway"
    assert plan.brokenEdges == []


def testBuildOrderHandlesChainsAndAmpersands():
    plan = buildOrder("graph LR\n    A --> B & C --> D\n")
    assert plan.order.index("D") < plan.order.index("B") < plan.order.index("A")
    assert plan.order.index("C") < plan.order.index("A")


def testBuildOrderBreaksCycles():
    plan = buildOrder("graph TD\n    A --> B\n    B --> C\n    C --> A\n    D --> A\n")
    assert sorted(plan.order) == ["A", "B", "C", "D"]
    assert plan.brokenEdges == [("A", "B")]
    assert plan.order[0] == "A"
    assert plan.order.index("D") > plan.order.index("A")


# ── Repair Loop ────────────────────────────────────────────────

class FakeLlm:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def __call__(self, messages):
        self.calls.append(messages)
        return self.responses.pop(0)


def run(coro):
    return asyncio.run(coro)


def testValidFirstTry():
    llm = FakeLlm([GOOD_RESPONSE])
    result = run(generateArchitecture("SYS", [{"role": "user", "content": "todo app"}], llm))
    assert result.isValid
    assert result.attempts == 1
    assert result.buildPlan.order[-1] == "WebApp"


def testRepairLoopFeedsBackIssues():
    broken = fence(FLOWCHART) + fence("erDiagram\n    USER ||--<> TASK : owns\n") + fence(SEQUENCE)
    llm = FakeLlm([broken, GOOD_RESPONSE])
    result = run(generateArchitecture("SYS", [{"role": "user", "content": "todo app"}], llm))
    assert result.isValid
    assert result.attempts == 2
    repairPrompt = llm.calls[1][-1]["content"]
    assert "erd:" in repairPrompt and "failed validation" in repairPrompt


def testInvalidNeverReturnedAsValid():
    broken = fence(FLOWCHART) + fence("erDiagram\n    nonsense here\n") + fence(SEQUENCE)
    llm = FakeLlm([broken, broken, broken])
    result = run(generateArchitecture("SYS", [], llm, maxAttempts=3))
    assert not result.isValid
    assert result.attempts == 3
    assert "erd" not in result.diagrams
    assert set(result.diagrams) == {"flowchart", "sequence"}


def testMarkdownIncludesDiagramsAndBuildOrder():
    llm = FakeLlm([GOOD_RESPONSE])
    result = run(generateArchitecture("SYS", [], llm))
    md = renderArchitectureMarkdown(result)
    assert md.count("```mermaid") == 3
    assert "## Build Order" in md
    assert "1. Postgres (UserDB)" in md
