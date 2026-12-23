"""The firmware's side of its contract with the Pivot integration.

The firmware and the integration only meet through Home Assistant: the
firmware reads and writes Pivot's entities by entity ID, and the integration
calls the firmware's actions by name with a fixed list of arguments. Neither
side's tests can see the other, so a renamed entity or a changed argument
breaks Pivot with every test green.

This script reads home-assistant-voice.yaml and lists, with `{suffix}` for
the device suffix:

- every Pivot entity the firmware reads (homeassistant sensors),
- every Pivot entity it writes, and with which action,
- every action it offers Home Assistant, with its arguments and their types,
- the event types of its button event entity,
- the name of its device suffix sensor.

`--check` (CI) fails when that differs from ci/contract.json, so a change to
any of it is made on purpose. The integration keeps a copy of contract.json
(tests/firmware_contract.json) and its tests check it creates and calls
exactly that. Change both together: `python ci/contract.py --write`, then
copy the file across.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
FIRMWARE = ROOT / "home-assistant-voice.yaml"
CONTRACT = ROOT / "ci" / "contract.json"
SUFFIX = "${device_suffix}"


class _Loader(yaml.SafeLoader):
    """Reads ESPHome's tags (!lambda, !secret, ...) as their plain value."""


def _any_tag(loader, _suffix, node):
    if isinstance(node, yaml.ScalarNode):
        return loader.construct_scalar(node)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node)
    return loader.construct_mapping(node)


_Loader.add_multi_constructor("!", _any_tag)


def _walk(node):
    """Every mapping in the document, depth first."""
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, list):
        for item in node:
            yield from _walk(item)


def _pivot_entity(entity_id) -> str | None:
    if isinstance(entity_id, str) and SUFFIX in entity_id:
        return entity_id.replace(SUFFIX, "{suffix}")
    return None


def extract(text: str) -> dict:
    doc = yaml.load(text, Loader=_Loader)  # noqa: S506 — SafeLoader subclass

    reads = sorted({
        entity
        for section in ("sensor", "binary_sensor", "text_sensor")
        for item in doc.get(section, []) or []
        if item.get("platform") == "homeassistant"
        and (entity := _pivot_entity(item.get("entity_id")))
    })

    writes: set[tuple[str, str]] = set()
    for mapping in _walk(doc):
        call = mapping.get("homeassistant.action")
        if isinstance(call, dict):
            data = call.get("data") or {}
            entity = _pivot_entity(data.get("entity_id"))
            if entity:
                writes.add((call["action"], entity))

    actions = {
        action["action"]: dict(action.get("variables") or {})
        for action in doc["api"].get("actions", [])
    }

    events = next(
        item["event_types"] for item in doc.get("event", [])
        if item.get("id") == "button_press_event"
    )

    suffix_sensor = next(
        (item["name"] for item in doc.get("text_sensor", [])
         if item.get("id") == "pivot_device_suffix"),
        None,
    )

    return {
        "version": doc["esphome"]["project"]["version"],
        "reads": reads,
        "writes": [{"action": a, "entity_id": e} for a, e in sorted(writes)],
        "actions": actions,
        "button_event_types": list(events),
        "suffix_sensor": suffix_sensor,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="fail if ci/contract.json is out of date")
    mode.add_argument("--write", action="store_true", help="rewrite ci/contract.json")
    args = parser.parse_args()

    current = extract(FIRMWARE.read_text())
    # The version moves with every release and is not part of the contract
    # the integration checks; it is recorded so the copy shows its origin.
    rendered = json.dumps(current, indent=2, sort_keys=True) + "\n"
    if args.write:
        CONTRACT.write_text(rendered)
        print(f"wrote {CONTRACT.relative_to(ROOT)}")
        return 0
    recorded = json.loads(CONTRACT.read_text()) if CONTRACT.exists() else {}
    strip = lambda c: {k: v for k, v in c.items() if k != "version"}  # noqa: E731
    if strip(recorded) != strip(current):
        print(
            "home-assistant-voice.yaml no longer matches ci/contract.json: the "
            "entities the firmware reads or writes, its actions or its button "
            "events changed.\nIf that is intended, run `python ci/contract.py "
            "--write`, commit it, and copy it to the integration's "
            "tests/firmware_contract.json in the same release.",
            file=sys.stderr,
        )
        for key in sorted(set(recorded) | set(current)):
            if key != "version" and recorded.get(key) != current.get(key):
                print(f"  changed: {key}", file=sys.stderr)
        return 1
    print("ci/contract.json matches home-assistant-voice.yaml")
    return 0


if __name__ == "__main__":
    sys.exit(main())
