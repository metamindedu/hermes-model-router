"""Pure validation and consent primitives for native delegation settings.

No filesystem access, provider calls, configuration writes, or legacy fallback
consent. Callers must separately prove profile inventory and plugin readiness.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from typing import Any

from .slots import BUILTIN_SLOTS, CUSTOM_SLOT_LIMIT, is_custom_slot, require_builtin_keys, validate_custom_slots

AUTO_ROUTING_SUPPORTED = True
# Schema of the profile allow-list block and of the settings DTO.
SCHEMA = 1
# Built-in entries keep their v2 consent even inside a v3 block.
SLOT_SCHEMA = 2
CUSTOM_BLOCK_SCHEMA = 3
_OMITTED = object()
CUSTOM_SLOT_POLICY_SCHEMA = 1  # sparse-patch wire feature, not the stored schema
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_DEFINITION_REF = re.compile(r"(?:snapshot|slot):[0-9a-f]{64}\Z")
BACKENDS = frozenset({"default", "model-router", "model-router-profiles", "model-router-auto"})
KEY_BACKEND = "delegation.backend"
KEY_POLICY = "delegation.backends.model-router"
KEY_PROFILES = "delegation.backends.model-router-profiles"
KEY_AUTO_POLICY = "delegation.backends.model-router-auto"
KEYS = (KEY_BACKEND, KEY_POLICY, KEY_PROFILES, KEY_AUTO_POLICY)
_PROFILE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}\Z")
_PROVIDER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\Z")
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]*(?:\[[A-Za-z0-9._-]{1,32}\])?\Z")


def _literal(value: Any, pattern: re.Pattern, label: str) -> str:
    if not isinstance(value, str) or pattern.fullmatch(value) is None or value.casefold() == "keep":
        raise ValueError(f"invalid {label}")
    return value


def _policy_entry(item: Any, *, custom_slot: bool = False) -> dict[str, Any]:
    if not isinstance(item, dict) or set(item) != {"mode", "chain"}:
        raise ValueError("invalid slot policy")
    mode, chain = item["mode"], item["chain"]
    if mode not in ("off", "custom") or not isinstance(chain, list):
        raise ValueError("invalid fallback mode or chain")
    if (mode == "off" and chain) or (mode == "custom" and not 1 <= len(chain) <= 5):
        raise ValueError("invalid fallback chain length")
    parsed = []
    identities = set()
    for route in chain:
        if not isinstance(route, dict) or set(route) != {"provider", "model"}:
            raise ValueError("invalid fallback route")
        provider = _literal(route["provider"], _PROVIDER, "provider")
        model = _literal(route["model"], _MODEL, "model")
        if "://" in model:
            raise ValueError("invalid model")
        identity = (provider.casefold(), model.casefold()) if custom_slot else (provider, model)
        if identity in identities:
            raise ValueError("duplicate fallback route")
        identities.add(identity)
        parsed.append({"provider": provider, "model": model})
    return {"mode": mode, "chain": parsed}


def validate_policy(value: Any) -> dict[str, Any]:
    """Validate the client built-in policy (which must never include consent)."""
    if not isinstance(value, dict) or set(value) != set(BUILTIN_SLOTS):
        raise ValueError("policy must contain every task slot")
    return {slot: _policy_entry(value[slot]) for slot in BUILTIN_SLOTS}


def validate_profiles(value: Any, inventory: set[str] | list[str]) -> dict[str, Any]:
    """Validate exact profile names against a caller-proven, unlinked inventory."""
    if not isinstance(value, dict) or set(value) != {"profiles", "default"} or not isinstance(value["profiles"], list):
        raise ValueError("invalid profile routes")
    available = set(inventory)
    names = set()
    result = []
    for item in value["profiles"]:
        if not isinstance(item, dict) or set(item) != {"name", "description"}:
            raise ValueError("invalid profile route")
        name = _literal(item["name"], _PROFILE, "profile")
        description = item["description"]
        if name not in available or name in names:
            raise ValueError("profile is missing or duplicated")
        if not isinstance(description, str) or len(description) > 512 or any(ord(c) < 32 or ord(c) == 127 for c in description):
            raise ValueError("invalid profile description")
        names.add(name)
        result.append({"name": name, "description": description})
    default = value["default"]
    if default is not None and (not isinstance(default, str) or default not in names):
        raise ValueError("default must be an allowlisted profile")
    return {"profiles": result, "default": default}


def make_slot_consent(profile: str, backend: str, slot: str, chain: list[dict[str, str]]) -> dict[str, Any]:
    """Slot-bound approval: bound to the slot, backend, origin profile and exact chain."""
    _literal(profile, _PROFILE, "profile")
    if backend not in ("model-router", "model-router-auto") or slot not in BUILTIN_SLOTS:
        raise ValueError("invalid consent scope")
    policy = {s: {"mode": "custom" if s == slot else "off", "chain": chain if s == slot else []} for s in BUILTIN_SLOTS}
    chain = validate_policy(policy)[slot]["chain"]
    binding = {"schema": SLOT_SCHEMA, "backend": backend, "origin_profile": profile, "slot": slot,
               "mode": "custom", "chain": chain, "execution": "continue_conversation",
               "trigger": "hermes_runtime", "additional_cost": True}
    encoded = json.dumps(binding, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return {"schema": SLOT_SCHEMA, "digest": hashlib.sha256(encoded).hexdigest(),
            "execution": "continue_conversation", "additional_cost": True}


def slot_consent_matches(profile: str, backend: str, slot: str, chain: list[dict[str, str]], consent: Any) -> bool:
    try:
        return (isinstance(consent, dict) and type(consent.get("schema")) is int
                and consent.get("additional_cost") is True
                and consent == make_slot_consent(profile, backend, slot, chain))
    except (ValueError, TypeError):
        return False


def _canonical_digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def custom_definition_refs(revision: int, store_sha256: str, definitions: Any) -> dict[str, str]:
    """Use definitions and the SHA of the *same exact store bytes*, not the normalized store."""
    if type(revision) is not int or revision < 0 or not isinstance(store_sha256, str) or not _SHA256.fullmatch(store_sha256):
        raise ValueError("invalid custom slot definition snapshot")
    return {item["id"]: "snapshot:" + _canonical_digest({"revision": revision, "store_sha256": store_sha256, "definition": item})
            for item in validate_custom_slots(definitions)}


def slot_generation_refs(generations: dict[str, str]) -> dict[str, str]:
    """Stable save receipts for slots created with an incarnation ID."""
    return {slot: "slot:" + _canonical_digest(["custom-slot-generation", slot, generation])
            for slot, generation in generations.items()}


def custom_spare_matches_generation(ref: str, generation_ref: str | None) -> bool:
    """Only legacy rows belong to definitions that predate the generation field."""
    return ref.startswith("snapshot:") if generation_ref is None else ref == generation_ref


def make_custom_slot_consent(profile: str, backend: str, slot: str, definition_ref: str, chain: Any) -> dict[str, Any]:
    _literal(profile, _PROFILE, "profile")
    if (backend not in ("model-router", "model-router-auto") or not is_custom_slot(slot)
            or not isinstance(definition_ref, str) or not _DEFINITION_REF.fullmatch(definition_ref)):
        raise ValueError("invalid custom slot consent scope or definition reference")
    item = _policy_entry({"mode": "custom", "chain": chain}, custom_slot=True)
    binding = {"schema": CUSTOM_BLOCK_SCHEMA, "backend": backend, "origin_profile": profile, "slot": slot,
               "definition_ref": definition_ref, **item, "execution": "continue_conversation",
               "trigger": "hermes_runtime", "additional_cost": True}
    return {"schema": CUSTOM_BLOCK_SCHEMA, "digest": _canonical_digest(binding),
            "execution": "continue_conversation", "additional_cost": True}


def validate_custom_fallbacks(profile: str, backend: str, entries: Any) -> None:
    """Validate the exact saved selection against its original save receipt."""
    if not isinstance(entries, dict) or not 1 <= len(entries) <= CUSTOM_SLOT_LIMIT:
        raise ValueError("invalid sparse custom fallback map")
    for slot, row in entries.items():
        if (not isinstance(row, dict) or set(row) != {"mode", "chain", "definition_ref", "consent"}
                or row["mode"] != "custom"):
            raise ValueError("invalid custom slot spare entry")
        expected = make_custom_slot_consent(profile, backend, slot, row["definition_ref"], row["chain"])
        consent = row["consent"]
        if not (isinstance(consent, dict) and type(consent.get("schema")) is int
                and consent.get("additional_cost") is True and consent == expected):
            raise ValueError("invalid custom slot continuation consent")


def default_slot_policy() -> dict[str, Any]:
    return {slot: {"mode": "off", "chain": []} for slot in BUILTIN_SLOTS}


def build_slot_policy_block(profile: str, policy: Any, allow_additional_cost: bool, *, backend: str = "model-router") -> dict[str, Any]:
    """Construct a whole owned per-slot block; a custom slot always requires fresh consent."""
    if not isinstance(allow_additional_cost, bool):
        raise ValueError("cost confirmation must be boolean")
    parsed = validate_policy(policy)
    entries = {}
    for slot, item in parsed.items():
        if item["mode"] == "custom" and not allow_additional_cost:
            raise ValueError("custom continuation requires explicit additional-cost confirmation")
        entries[slot] = {**copy.deepcopy(item), "consent": make_slot_consent(profile, backend, slot, item["chain"]) if item["mode"] == "custom" else None}
    return {"schema": SLOT_SCHEMA, "fallbacks": entries}


def validate_slot_policy_block(profile: str, block: Any, *, backend: str = "model-router") -> dict[str, Any]:
    """Validate a persisted per-slot block and its slot-bound consent."""
    schema = block_schema(block)
    keys = {"schema", "fallbacks", "custom_fallbacks"} if schema == CUSTOM_BLOCK_SCHEMA else {"schema", "fallbacks"}
    if not isinstance(block, dict) or set(block) != keys:
        raise ValueError("invalid native policy block")
    try:
        fallbacks = require_builtin_keys(block["fallbacks"])
    except ValueError:
        raise ValueError("invalid native policy block") from None
    plain = {}
    for slot in BUILTIN_SLOTS:
        item = fallbacks[slot]
        if not isinstance(item, dict) or set(item) != {"mode", "chain", "consent"}:
            raise ValueError("invalid native policy entry")
        plain[slot] = {"mode": item["mode"], "chain": item["chain"]}
    parsed = validate_policy(plain)
    for slot in BUILTIN_SLOTS:
        item = fallbacks[slot]
        if parsed[slot]["mode"] == "off":
            if item["consent"] is not None:
                raise ValueError("off policy cannot carry consent")
        elif not slot_consent_matches(profile, backend, slot, parsed[slot]["chain"], item["consent"]):
            raise ValueError("invalid native continuation consent")
    if schema == CUSTOM_BLOCK_SCHEMA:
        validate_custom_fallbacks(profile, backend, block["custom_fallbacks"])
    return parsed


def patch_slot_policy_block(profile: str, stored: Any, patch: Any, allow_additional_cost: bool, *,
                            backend: str = "model-router", custom_patch: Any = _OMITTED,
                            definition_refs: dict[str, str] | None = None,
                            generation_refs: dict[str, str] | None = None,
                            clear_inactive: Any = _OMITTED) -> dict[str, Any]:
    """Apply only the named built-in/custom rows. A single cost grant covers only submitted ON rows.

    A missing custom entry means OFF; never materialize an OFF entry or renew omitted consent.
    The original definition reference records the save baseline, not an expiry date.
    """
    if type(allow_additional_cost) is not bool:
        raise ValueError("cost confirmation must be boolean")
    if patch is None and custom_patch is not _OMITTED:
        builtins = {}
    elif not isinstance(patch, dict) or not patch or set(patch) - set(BUILTIN_SLOTS):
        raise ValueError("slot policy patch must name one or more known task slots")
    else:
        builtins = {slot: _policy_entry(item) for slot, item in patch.items()}
    customs = {}
    refs = definition_refs or {}
    if custom_patch is not _OMITTED:
        if (not isinstance(custom_patch, dict) or not custom_patch or not isinstance(definition_refs, dict)
                or any(not is_custom_slot(slot) for slot in custom_patch)):
            raise ValueError("custom slot policy patch must name custom slot IDs")
        customs = {slot: _policy_entry(item, custom_slot=True) for slot, item in custom_patch.items()}
        previous = (stored or {}).get("custom_fallbacks", {}) if isinstance(stored, dict) else {}
        if any(slot not in refs and (item["mode"] != "off" or slot not in previous) for slot, item in customs.items()):
            raise ValueError("undefined custom slots permit OFF only for their exact stored rows")
    adds_spares = any(item["mode"] == "custom" for item in (*builtins.values(), *customs.values()))
    if adds_spares and not allow_additional_cost:
        raise ValueError("custom continuation requires explicit additional-cost confirmation")
    if allow_additional_cost and not adds_spares:
        raise ValueError("cost confirmation applies only to submitted slots that continue on spare models")
    if stored is None:
        block = build_slot_policy_block(profile, default_slot_policy(), False, backend=backend)
    else:
        validate_slot_policy_block(profile, stored, backend=backend)
        block = copy.deepcopy(stored)
    for slot, item in builtins.items():
        block["fallbacks"][slot] = {**item, "consent": make_slot_consent(profile, backend, slot, item["chain"])
                                    if item["mode"] == "custom" else None}
    entries = block.get("custom_fallbacks", {})
    generations = generation_refs or {}
    if clear_inactive is _OMITTED:
        cleared = set()
    elif (not isinstance(clear_inactive, list) or not 1 <= len(clear_inactive) <= CUSTOM_SLOT_LIMIT
          or any(not is_custom_slot(slot) for slot in clear_inactive) or len(set(clear_inactive)) != len(clear_inactive)):
        raise ValueError("invalid explicit inactive spare cleanup")
    else:
        cleared = set(clear_inactive)
    required_cleanup = {slot for slot, item in customs.items() if item['mode'] == 'off' and slot in entries
                        and (slot not in refs or not custom_spare_matches_generation(entries[slot]['definition_ref'], generations.get(slot)))}
    if cleared != required_cleanup:
        raise ValueError("inactive spare cleanup must explicitly name exactly the removed inactive lists")
    for slot, item in customs.items():
        if item["mode"] == "off":
            entries.pop(slot, None)
        elif slot in entries and not custom_spare_matches_generation(entries[slot]["definition_ref"], generations.get(slot)):
            raise ValueError(f"{slot}: clear the inactive spare list before selecting models for the current slot")
        elif slot not in entries or entries[slot]["chain"] != item["chain"]:
            ref = generations.get(slot, refs[slot])
            entries[slot] = {**item, "definition_ref": ref, "consent": make_custom_slot_consent(profile, backend, slot, ref, item["chain"])}
    if entries:
        if len(entries) > CUSTOM_SLOT_LIMIT and entries.keys() - refs.keys():
            raise ValueError("remove unused custom slot spare rows before adding more: " + ", ".join(sorted(entries.keys() - refs.keys())))
        block.update(schema=CUSTOM_BLOCK_SCHEMA, custom_fallbacks=entries)
    else:
        block["schema"] = SLOT_SCHEMA
        block.pop("custom_fallbacks", None)
    validate_slot_policy_block(profile, block, backend=backend)
    return block


def merge_profile_routes(stored: dict[str, Any], patch: Any) -> dict[str, Any]:
    """Apply a partial save's allow-list patch to one target's stored routes (unvalidated result).

    Order: remove, then add (a name already present keeps its entry), then descriptions for names
    present after the merge (others ignored), then `default` when submitted. Without a submitted
    default the stored one is kept while it stays in the list. Callers validate the result exactly
    like a submitted full list (validate_profiles) and decide consent on it.
    """
    if not isinstance(patch, dict) or not patch or set(patch) - {"add", "remove", "descriptions", "default"}:
        raise ValueError("invalid profile routes patch")
    add, remove, descriptions = patch.get("add", []), patch.get("remove", []), patch.get("descriptions", {})
    if (not isinstance(add, list) or len(add) > 64 or
            any(not isinstance(item, dict) or set(item) != {"name", "description"} or not isinstance(item["name"], str)
                or not isinstance(item["description"], str) for item in add)):
        raise ValueError("invalid profile routes patch")
    if not isinstance(remove, list) or len(remove) > 64 or any(not isinstance(name, str) for name in remove):
        raise ValueError("invalid profile routes patch")
    if (not isinstance(descriptions, dict) or len(descriptions) > 64 or
            any(not isinstance(name, str) or not isinstance(text, str) for name, text in descriptions.items())):
        raise ValueError("invalid profile routes patch")
    added = [item["name"] for item in add]
    if len(set(added)) != len(added) or len(set(remove)) != len(remove):
        raise ValueError("profile routes patch names a profile twice")
    if "default" in patch and patch["default"] is not None and not isinstance(patch["default"], str):
        raise ValueError("invalid profile routes patch")
    if not add and not remove and not descriptions and "default" not in patch:
        raise ValueError("profile routes patch changes nothing")
    removed = set(remove)
    rows = [dict(row) for row in stored["profiles"] if row["name"] not in removed]
    present = {row["name"] for row in rows}
    for item in add:
        if item["name"] not in present:
            rows.append({"name": item["name"], "description": item["description"]})
            present.add(item["name"])
    for row in rows:
        if row["name"] in descriptions:
            row["description"] = descriptions[row["name"]]
    if "default" in patch:
        default = patch["default"]
    else:
        default = stored["default"] if stored["default"] in present else None
    return {"profiles": rows, "default": default}


def block_schema(block: Any) -> int:
    """0 when nothing is stored; otherwise the stored block's own schema (unvalidated)."""
    if block is None:
        return 0
    schema = block.get("schema") if isinstance(block, dict) else None
    if type(schema) is not int or schema not in (SLOT_SCHEMA, CUSTOM_BLOCK_SCHEMA):
        raise ValueError("invalid native policy block")
    return schema


def read_policy(profile: str, block: Any, *, backend: str = "model-router",
                definition_refs: dict[str, str] | None = None) -> dict[str, Any]:
    """Project saved selections, including orphan rows that must remain visible for cleanup."""
    schema = block_schema(block)
    if schema == 0:
        return {"schema": 0, "slot_policy": default_slot_policy()}
    result = {"schema": schema, "slot_policy": validate_slot_policy_block(profile, block, backend=backend)}
    if schema == CUSTOM_BLOCK_SCHEMA:
        result["custom_slot_policy"] = {
            slot: {"mode": "custom", "chain": copy.deepcopy(row["chain"])}
            for slot, row in block["custom_fallbacks"].items()
        }
    return result


def validate_profiles_block(block: Any, inventory: set[str] | list[str]) -> dict[str, Any]:
    if not isinstance(block, dict) or set(block) != {"schema", "profiles", "default"} or type(block["schema"]) is not int or block["schema"] != SCHEMA:
        raise ValueError("invalid native profiles block")
    return validate_profiles({"profiles": block["profiles"], "default": block["default"]}, inventory)
