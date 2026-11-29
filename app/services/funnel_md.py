"""A funnel as one .md file: settings and behaviour rules in a YAML header, the steps for the model below it.

    ---
    key: restaurant
    name: Restaurant
    label: order
    triggers: [save_order, website_post]
    fields: [{key: name, label: name, required: true, max: 100}, ...]
    tools:                                (optional; each runs when its condition holds: TOOL_WHEN)
    - {name: returning_customer_check, when: chat_start}
    checks: [{type: opening_hours, message: "..."}]
    rules:
      - name: Don't ask delivery or pickup again
        when: customer_said_fulfilment
        ...                               (services/rules.py says what a rule can hold)
    ---
    RESTAURANT ORDERS ...                 (the steps: what the model reads)

Rules and tools are stored with the funnel's checks ({"type": "rule", ...}, {"type": "tool", "name": ...}), so the file round-trips: to_md(from_md(x)) == x.
Keep the files in the repo (funnels/*.md) for history; the super admin imports one to make it a new version.
"""
import yaml

_ORDER = ("key", "name", "label", "triggers", "fields", "tools", "checks", "rules")
# Every tool a file may list, and the one condition the code runs it on. website_post is stored as a trigger.
TOOL_WHEN = {
    "returning_customer_check": "chat_start",  # before replies, until this chat confirms something
    "website_post": "order_confirmed",
    "notify_superadmin": "website_post_succeeded",  # also told when the website did not take the order
}


class FunnelFileError(ValueError):
    pass


def from_md(text: str) -> dict:
    """{key, name, label, steps, fields, triggers, checks} (FunnelIn's shape) from a funnel .md file.
    Raises FunnelFileError with a message for the super admin."""
    text = text.replace("\r\n", "\n").lstrip("﻿")
    if not text.startswith("---\n"):
        raise FunnelFileError('The file must start with a "---" line, then the settings, then another "---" line.')
    head, sep, steps = text[4:].partition("\n---\n")
    if not sep:
        raise FunnelFileError('The settings must end with a "---" line before the steps.')
    try:
        meta = yaml.safe_load(head) or {}
    except yaml.YAMLError as exc:
        raise FunnelFileError(f"The settings are not valid YAML: {exc}") from None
    if not isinstance(meta, dict):
        raise FunnelFileError("The settings must be 'name: value' lines.")
    rules = meta.pop("rules", None) or []
    checks = meta.pop("checks", None) or []
    tools = meta.pop("tools", None) or []
    if not isinstance(tools, list) or not all(isinstance(t, dict) and set(t) == {"name", "when"} for t in tools):
        raise FunnelFileError("tools must be a list of lines like - {name: returning_customer_check, when: chat_start}.")
    for t in tools:
        if t["name"] not in list(TOOL_WHEN):
            raise FunnelFileError(f"Unknown tool {t['name']!r}: use one of {', '.join(TOOL_WHEN)}.")
        if t["when"] != TOOL_WHEN[t["name"]]:
            raise FunnelFileError(f"{t['name']} runs only when: {TOOL_WHEN[t['name']]}.")
    if not isinstance(rules, list) or not all(isinstance(r, dict) for r in rules):
        raise FunnelFileError("rules must be a list, each starting with '- name:'.")
    if not isinstance(checks, list) or not all(isinstance(c, dict) for c in checks):
        raise FunnelFileError("checks must be a list.")
    checks = ([c for c in checks if c.get("type") not in ("rule", "tool")] + [{"type": "rule", **r} for r in rules]
              + [{"type": "tool", **t} for t in tools if t["name"] != "website_post"])
    triggers = meta.get("triggers") or []
    if any(t["name"] == "website_post" for t in tools) and isinstance(triggers, list) and "website_post" not in triggers:
        meta["triggers"] = [*triggers, "website_post"]
    names = [t["name"] for t in tools]
    if "notify_superadmin" in names and "website_post" not in (meta.get("triggers") or []):
        raise FunnelFileError("notify_superadmin reports the website send: add website_post too.")
    return {**meta, "steps": steps.strip("\n"), "checks": checks}


def to_md(funnel: dict) -> str:
    """The .md file for a funnel ({key, name, label, steps, fields, triggers, checks})."""
    checks = funnel.get("checks") or []
    triggers = funnel.get("triggers") or []
    tools = [{"name": c.get("name"), "when": TOOL_WHEN.get(c.get("name"))} for c in checks if c.get("type") == "tool"]
    if "website_post" in triggers:  # shown with the tools, after the lookup: the order things happen in
        at = next((i for i, t in enumerate(tools) if t["name"] == "notify_superadmin"), len(tools))
        tools.insert(at, {"name": "website_post", "when": TOOL_WHEN["website_post"]})
    meta = {
        "key": funnel.get("key"), "name": funnel.get("name"), "label": funnel.get("label"),
        "triggers": [t for t in triggers if t != "website_post"], "fields": funnel.get("fields") or [],
        "tools": tools,
        "checks": [c for c in checks if c.get("type") not in ("rule", "tool")],
        "rules": [{k: v for k, v in c.items() if k != "type"} for c in checks if c.get("type") == "rule"],
    }
    head = yaml.safe_dump({k: meta[k] for k in _ORDER if k != "tools" or meta[k]}, sort_keys=False, allow_unicode=True, width=110,
                          default_flow_style=None)  # word lists on one line each
    return f"---\n{head}---\n{(funnel.get('steps') or '').strip()}\n"
