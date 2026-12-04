"""What each tool does, free of MCP: one operation per tool, over the host fleet."""

from mcp_gateway.fleet import Refusal
from mcp_gateway.operations.agent_details import AgentDetails
from mcp_gateway.operations.answer_agent import AnswerAgent
from mcp_gateway.operations.emergency_broadcast import EmergencyBroadcast
from mcp_gateway.operations.list_agents import ListAgents
from mcp_gateway.operations.operation import (
    Effect,
    Operation,
    Outcome,
    Reply,
    Unconfirmed,
)
from mcp_gateway.operations.read_output import ReadOutput
from mcp_gateway.operations.send_prompt import SendPrompt
from mcp_gateway.operations.wait_for_agent import WaitForAgent

__all__ = [
    "AgentDetails",
    "AnswerAgent",
    "Effect",
    "EmergencyBroadcast",
    "ListAgents",
    "Operation",
    "Outcome",
    "ReadOutput",
    "Refusal",
    "Reply",
    "SendPrompt",
    "Unconfirmed",
    "WaitForAgent",
]
