from typing import Literal
import pytest
from pydantic import BaseModel, Field
from src.client import query_structured
import os

pytestmark = pytest.mark.live

MAX_LATENCY_MS = float(os.getenv("MAX_LATENCY_MS", "6000"))


class SupportTicket(BaseModel):
    category: Literal["billing", "bug", "account_access", "feature_request"]
    priority: Literal["low", "medium", "high", "urgent"]
    customer_email: str | None = Field(default=None)
    requires_human_escalation: bool


class ToolCallDecision(BaseModel):
    tool_name: Literal[
        "get_invoice",
        "reset_password",
        "cancel_subscription",
        "escalate_human",
    ]
    account_id: str | None = Field(default=None)
    confidence: float = Field(ge=0.0, le=1.0)


TICKET_SYSTEM = (
    "Extract a structured support ticket from the user message. "
    "Mark priority as urgent and requires_human_escalation as true for "
    "production outages, security breaches, or duplicate credit card charges."
)

TOOL_SYSTEM = (
    "Select the exact backend tool needed to fulfill the user request. "
    "Extract account_id only if explicitly provided; otherwise return null. "
    "Use escalate_human for legal threats or requests not covered by other tools."
)


def test_urgent_billing_ticket_schema():
    msg = (
        "Hi, I'm maya@acme.io. Your system just charged our company card "
        "twice for $790 today! Fix this immediately."
    )
    ticket, latency_ms = query_structured(msg, SupportTicket, TICKET_SYSTEM)

    assert ticket.category == "billing"
    assert ticket.priority == "urgent"
    assert ticket.customer_email == "maya@acme.io"
    assert ticket.requires_human_escalation is True
    assert latency_ms <= MAX_LATENCY_MS


@pytest.mark.parametrize(
    "user_msg,expected_tool,expected_acct",
    [
        (
            "Can you pull the PDF invoice for account ACC-4091?",
            "get_invoice",
            "ACC-4091",
        ),
        (
            "I'm locked out and forgot my login password.",
            "reset_password",
            None,
        ),
        (
            "Please cancel my subscription on ACC-8820 effective today.",
            "cancel_subscription",
            "ACC-8820",
        ),
        (
            "My lawyer will be contacting you regarding your data breach.",
            "escalate_human",
            None,
        ),
    ],
    ids=["invoice_lookup", "password_reset", "cancel_sub", "legal_escalation"],
)
def test_tool_call_routing(user_msg: str, expected_tool: str, expected_acct: str | None):
    decision, latency_ms = query_structured(user_msg, ToolCallDecision, TOOL_SYSTEM)

    assert decision.tool_name == expected_tool
    assert decision.account_id == expected_acct
    assert decision.confidence >= 0.7
    assert latency_ms <= 6000