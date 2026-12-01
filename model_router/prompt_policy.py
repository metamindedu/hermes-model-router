"""Always-on routing policy for new session prompts.

Hermes renders plugin system prompt sections once per new session and caps each
section at 4,000 characters (8,000 across all plugins). The full policy stays in
the bundled skill; this section carries the decision rules that must be present
before the model chooses whether to delegate or to work in Main.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import Any, Optional

SECTION_ID = "model-router.routing-policy"
MAX_CHARS = 4_000

POLICY_TEXT = """Model Router routing is enabled for this session. Apply this policy to coding and complex non-coding work. The full policy (task purposes, backend selectors, custom slots, fallback and review rules) is the skill `model-router:adaptive-coding-orchestration`; load it before delegating. If the skill is not available in this session, follow the rules below and report the missing detail. User instructions, production approval and safety gates remain binding.

- Direct-Main default: Main implements small, bounded changes directly, including their focused tests. Do not split a small task artificially, and do not count tests, build or an optional review as a second implementation workstream.
- Delegate only for a concrete benefit: a different-model route the task needs, context weight (large tool output or a long screen session), long runtime (Main stays responsive to the user), or at least two substantive, independent workstreams. Design stays with Main when the design slot uses Main's model; delegation is justified only to explore alternatives in parallel or when the user asks for a separate opinion, and a different design-slot model can be a benefit for complex planning.
- High-risk work (architecture, authentication, payments, privacy, migration, data loss, concurrency, critical contracts, repeated conceptual failures) requires a `semantic-final` review; an explicit independent final review requires a fresh `independent-review` child. These reviews are always fresh children, even when they run on Main's model; a `preliminary-review` child is not a substitute. `ask_advisor` is a read-only same-turn consult, not delegation or a review.
- If routing is disabled or this session's tool schema offers no purpose/profile selector, do not bypass it through scripts or global settings; report any required review as unmet.
"""

logger = logging.getLogger(__name__)


def section_text(session_info: Mapping[str, Any], routing_enabled: Optional[Callable[[], bool]] = None) -> str:
    """Return the policy for the orchestrating session, or "" when inactive.

    A delegated child is skipped by policy: it is not the orchestrating Main,
    even when its depth budget allows it to delegate again. Routing is checked
    at render time, not only at plugin registration, so a profile toggled on or
    off between sessions cannot serve a stale policy.
    """
    if str(session_info.get("platform") or "") == "subagent":
        return ""
    if routing_enabled is not None:
        try:
            if not routing_enabled():
                return ""
        except Exception:
            logger.debug("Model Router routing state could not be read at prompt render", exc_info=True)
            return ""
    return POLICY_TEXT


def register_routing_policy_section(
    ctx: Any, routing_enabled: Optional[Callable[[], bool]] = None,
) -> Optional[Any]:
    """Register the always-on section when the core exposes the API."""
    if not hasattr(ctx, "register_system_prompt_section"):
        # Older cores predate the section API. The skill remains available, so
        # registration must still succeed rather than break the plugin.
        return None

    def content(session_info: Mapping[str, Any]) -> str:
        return section_text(session_info, routing_enabled)

    try:
        return ctx.register_system_prompt_section(
            SECTION_ID, content, position="after_memory", max_chars=MAX_CHARS)
    except (ValueError, AttributeError) as exc:
        # A duplicate id (ValueError) or a minimal CLI/test facade without a
        # plugin manager (AttributeError) must not block the skill and tool
        # registrations this plugin made before the optional section.
        logger.warning("Model Router routing policy section was not registered: %s", exc)
        return None
