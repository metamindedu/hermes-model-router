---
name: adaptive-coding-orchestration
description: Use for coding or complex non-coding judgment.
version: 2.0.0
---

# Adaptive Coding Orchestration

Main implements small, bounded changes directly, including focused tests. Delegation must save more than startup, context transfer and coordination cost. When the slot runs on Main's model, delegate only for context weight (large tool output or long screen sessions), long runtime (keep Main responsive) or at least two substantive, independent workstreams; design stays with Main. A different model counts only when the task needs that slot's work. Do not split a small task artificially or count its tests/build/optional review as another implementation workstream. Do not discover/query coding_route for direct local work or substitute native delegate_task. Preserve a required `semantic-final` / `independent-review` review and high-risk safety gates even when only one reviewer is needed; explicit user delegation remains allowed. Visual/motion design stays Main-owned. `ask_advisor` is a read-only, same-turn consultation of the `advise` slot at a decision point; it is not delegation and never replaces a required review.

This compatibility entry covers coding and complex non-coding judgment (ambiguous evidence, consequential content errors or repeated conceptual failure), not routine writing/extraction. It preserves the existing slash name. The canonical policy and executable routing are owned by the **model-router** plugin.

1. Load `skill_view(name="model-router:adaptive-coding-orchestration")`.
2. Only for justified delegation or a required review, query `coding_route(action="config")` (discover the tool if deferred).
3. Follow the bundled policy. Model IDs, task slots and their runtime limits, fallback consent and routing-enabled profiles come from the plugin, not this file or a BAT.

NEW work uses the native `delegate_task` with an explicitly selected `model-router` purpose backend or `model-router-profiles` allowlist backend. The live tool schema must expose the relevant task selector; config alone does not prove activation. `coding_route` is a read-only slot lookup. Profile routing does not run a purpose, and model-only consent must never become native continuation consent.

If the profile's routing is disabled or the plugin is unavailable, do not invoke legacy scripts or change global settings to bypass it. Continue only safe local work; report any required review unmet. Plugin Python tools may require a new session after activation.

High-risk semantic final review and explicit independent final review require a fresh `semantic-final` / `independent-review` child; a `preliminary-review` child is never a substitute, and Main's own opinion is not independent. Native delegate_task does not change its model because its prompt says "review". A `NO-GO` final review is not completion: fix every required P1/P2, add a regression test for each, and dispatch a fresh final review with the prior findings and the new evidence; never ask the same child to bless its own fix, and never substitute a later partial pass or Main's own checks for the required final GO. Repeatedly finding new issues means the implementation is not ready yet, not that the review loop can be closed early.

When independent reviews reject the same design premise twice (rather than a fixable implementation defect), stop local code churn and present the user with accept-residual / redesign-or-host-boundary / disable options. Repeated plugin-level patches cannot create a missing host authorization or execution-proof boundary.

After editing source that contains literal backslash escapes, run the language's syntax check immediately. If a patch transport turned a sequence such as `\r` into a real control character, re-read the file and use a named constant or a controlled programmatic replacement instead of repeatedly re-escaping; never leave the tree uncompiled.
