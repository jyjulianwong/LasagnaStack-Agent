"""Human approval of the cut, between the critic's review and the stylist.

The workflow pauses here, renders a fresh preview, and asks an `ApprovalHook`: the
terminal (`lasagnastack-agent make --review`) or the web app's A2UI review card.
"Approve" moves on to styling; "revise" sends the human's notes back to the critic,
which treats them as its top priority. With no hook, the cut is approved as-is.

This replaces v1's between-stage "continue? [y/n]" prompts with one decision at the
point where a human adds the most: after the edit exists and before polishing it.
"""

from collections.abc import Awaitable, Callable
from typing import Literal

from pydantic import BaseModel


class ApprovalRequest(BaseModel):
    draft_id: str
    preview_path: str
    duration_s: float
    clip_count: int
    review_rounds: int
    # Every issue the critic fixed, round by round.
    issues_fixed: list[list[str]]
    timeline: dict[str, object]


class ApprovalDecision(BaseModel):
    decision: Literal["approve", "revise"]
    feedback: str = ""


ApprovalHook = Callable[[ApprovalRequest], Awaitable[ApprovalDecision]]
