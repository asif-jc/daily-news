"""Order eligible events and reserves from their frozen primary attributions."""

from collections import Counter
from heapq import nsmallest
from math import floor

DEFAULT_POLICY = {
    "version": 1,
    "target": 50,
    "beats": {"ai": 12, "software": 10, "global": 8, "markets": 8, "nz": 6, "science": 3, "discovery": 3},
    "publisher_share": 0.15,
    "platform_share": 0.25,
}


def validate(policy: dict) -> None:
    if not isinstance(policy, dict) or policy.keys() != DEFAULT_POLICY.keys():
        raise ValueError("Expected selection version, target, beats, publisher_share and platform_share")
    if type(policy["version"]) is not int or policy["version"] != 1:
        raise ValueError("Unsupported selection policy version")
    if type(policy["target"]) is not int or policy["target"] < 1:
        raise ValueError("Selection target must be a positive integer")
    beats = policy["beats"]
    if not isinstance(beats, dict) or beats.keys() != DEFAULT_POLICY["beats"].keys():
        raise ValueError("Expected all seven selection beats")
    if any(type(weight) is not int or weight < 0 for weight in beats.values()) or not sum(beats.values()):
        raise ValueError("Beat weights must be nonnegative integers with a positive sum")
    for name in ("publisher_share", "platform_share"):
        if type(policy[name]) not in (int, float) or not 0 < policy[name] <= 1:
            raise ValueError(f"{name} must be greater than zero and at most one")


def rank(candidates: list[dict], policy: dict) -> list[dict]:
    """Keep the whole queue so a withheld story can be replaced without reranking on resume."""
    validate(policy)
    weights = policy["beats"]
    total = sum(weights.values())
    beats, publishers, platforms, media = Counter(), Counter(), Counter(), Counter()
    ordered, remaining = [], list(candidates)
    if len({item["event_id"] for item in remaining}) != len(remaining):
        raise ValueError("Selection requires unique event IDs")
    if any(item["beat"] not in weights for item in remaining):
        raise ValueError("Unknown primary beat")
    while remaining:
        position = len(ordered) + 1
        # Prefix budgets balance the first screen too. Each new source can appear at least once.
        publisher_limit = max(1, floor(position * policy["publisher_share"]))
        platform_limit = max(1, floor(position * policy["platform_share"]))
        pool = [item for item in remaining if item["protected"]] or remaining
        best = max(item["importance"] for item in pool)
        close = [item for item in pool if item["importance"] >= best - 1]

        def exceptions(item):
            exceeded = []
            if publishers[item["publisher"]] >= publisher_limit:
                exceeded.append("publisher_share")
            if item["platform"] and platforms[item["platform"]] >= platform_limit:
                exceeded.append("platform_share")
            return exceeded

        def priority(item):
            # Compare counts with each beat's proportional target at this position, without rounding.
            beat = item["beat"]
            deficit = weights[beat] * position - beats[beat] * total
            return (
                len(exceptions(item)), -deficit, publishers[item["publisher"]], media[item["medium"]],
                -item["importance"], item["event_id"],
            )

        chosen, *second = nsmallest(2, close, key=priority)
        over = exceptions(chosen)
        reason = "protected" if chosen["protected"] else "importance"
        if second:
            criteria = ("share limits", "beat deficit", "publisher diversity", "medium diversity", "importance", "event ID")
            tie_break = next(name for name, a, b in zip(criteria, priority(chosen), priority(second[0])) if a != b)
            reason = f"protected, {tie_break}" if chosen["protected"] else tie_break
        ordered.append({**chosen, "reason": reason, "exceptions": over})
        remaining.remove(chosen)
        beats[chosen["beat"]] += 1
        publishers[chosen["publisher"]] += 1
        media[chosen["medium"]] += 1
        if chosen["platform"]:
            platforms[chosen["platform"]] += 1
    return ordered
