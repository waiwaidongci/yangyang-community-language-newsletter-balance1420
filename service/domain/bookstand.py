"""Bookstand print planning for a multilingual newsletter round.

A round lays out one two-column edition per topic. Each column names one
language and every topic is printed as two sets: an outright purchase set and
a consignment set. Purchase stock is guaranteed to sell out under *any* roster
because its size only assumes the language counts published in the plan, while
consignment stock sells the best it can after the purchase copies are gone.
"""
from . import feeds, operations, planning


REQUIRED = ("languages", "readers", "households", "layouts", "issue")
OPTIONAL = ()
FIELDS = ("id", "topic", "priority", "deadline", "urgent", "editions")
PURCHASE = "outright"
CONSIGN = "consignment"
FIRST_ISSUE_GUARANTEE = 2


def normalize(row):
    feeds.fields(row, FIELDS)
    raw = row["editions"]
    if not isinstance(raw, list) or not 1 <= len(raw) <= 5:
        raise ValueError("Message must have 1–5 written language editions")
    editions = {}
    for entry in raw:
        feeds.fields(entry, ("language", "words", "cleared", "reference"))
        language = feeds.token(entry["language"], "language").lower()
        if language in editions:
            raise ValueError("Duplicate language after case normalization")
        editions[language] = {"words": feeds.number(entry["words"], "words", 5, 700),
                              "cleared": feeds.boolean(entry["cleared"], "cleared"),
                              "reference": feeds.token(entry["reference"], "reference")}
    return {"id": feeds.token(row["id"], "id"), "topic": feeds.token(row["topic"], "topic").lower(),
            "priority": feeds.number(row["priority"], "priority", 0, 20),
            "urgent": feeds.boolean(row["urgent"], "urgent"),
            "deadline": feeds.timestamp(row["deadline"], "deadline"), "editions": editions}


def query(data):
    languages = feeds.tags(data["languages"], "languages", 5)
    households = feeds.number(data["households"], "households", 1, 12)
    readers = data["readers"]
    if not isinstance(readers, dict) or set(readers) != set(languages):
        raise ValueError("Reader counts must name every requested language exactly once")
    counts = {name: feeds.number(value, name, 0, households) for name, value in readers.items()}
    raw_layouts = data["layouts"]
    if not isinstance(raw_layouts, list) or not 1 <= len(raw_layouts) <= 6:
        raise ValueError("A round needs 1–6 topic layouts")
    layouts = []
    seen_topics = set()
    for entry in raw_layouts:
        feeds.fields(entry, ("topic", "columns"))
        topic = feeds.token(entry["topic"], "topic").lower()
        if topic in seen_topics:
            raise ValueError("Each topic appears on at most one bookstand edition")
        seen_topics.add(topic)
        columns = feeds.tags(entry["columns"], "columns", 2)
        if len(columns) != 2:
            raise ValueError("Each edition selects exactly one language for its two columns")
        unknown = sorted(set(columns) - set(languages))
        if unknown:
            raise ValueError(f"Columns name languages outside the round: {unknown}")
        layouts.append({"topic": topic, "columns": columns})
    return {"languages": languages, "readers": counts, "households": households,
            "layouts": layouts, "issue": feeds.token(data["issue"], "issue")}


def guaranteed_readers(households, readers, columns):
    """Worst-case households that can read every column of one edition.

    With |A| readers for the first language and |B| for the second, the overlap
    is at least |A| + |B| - households even when bilingual households are
    unknown, so that bound is the purchase floor that always sells out.
    """
    return max(0, min(readers[columns[0]], readers[columns[1]],
                      readers[columns[0]] + readers[columns[1]] - households))


def expected_readers(readers, columns):
    """Best-case full readers: both language populations overlap completely."""
    return min(readers[columns[0]], readers[columns[1]])


def edition_evidence(row, states, layout, request, release_at):
    """Pick the cleared two-column copy for one topic; references never price it."""
    if row is None:
        return None, "topic_not_in_feed"
    if row["deadline"] < release_at:
        return None, "notice_expired_before_issue"
    actual = states.get(row["id"])
    if actual and actual.state["withdrawn"]:
        return None, "notice_withdrawn"
    columns = []
    for language in layout["columns"]:
        version = row["editions"].get(language)
        if version is None:
            return None, "column_language_missing"
        cleared = language in actual.state["verified_languages"] if actual else version["cleared"]
        if not cleared:
            return None, "column_not_cleared"
        columns.append({"language": language, "reference": version["reference"], "words": version["words"]})
    return {"topic": layout["topic"], "notice": row["id"], "columns": columns,
            "readers": {language: request["readers"][language] for language in layout["columns"]}}, None


def print_runs(floors, ceilings):
    """Purchase first, then as many consignment copies as the best roster allows.

    The two modes share one best-case eligible-reader ceiling: selling one more
    purchase copy leaves one fewer household for consignment, and every one of
    the four sets keeps at least one printed copy. Purchase size stays at the
    one-household-per-edition floor so it sells out under any roster; the rest
    of the ceiling is printed as consignment.
    """
    runs = {}
    for topic in floors:
        outright = 1
        consignment = max(1, ceilings[topic] - outright)
        runs[topic] = {PURCHASE: outright, CONSIGN: consignment,
                       "printed": outright + consignment,
                       "guaranteed_households": floors[topic],
                       "eligible_households": ceilings[topic]}
    return runs


def propose(rows, request, states, start, end, booked):
    issue_claim = planning.claim(request["issue"], start, end)
    if planning.conflicts([issue_claim], booked):
        return [], {request["issue"]: "issue_already_assigned"}
    evidence, omitted, floors, ceilings = [], {}, {}, {}
    for layout in request["layouts"]:
        row = next((item for item in rows if item["topic"] == layout["topic"]), None)
        detail, failure = edition_evidence(row, states, layout, request, start)
        if failure:
            omitted[layout["topic"]] = failure
            continue
        floors[layout["topic"]] = guaranteed_readers(
            request["households"], request["readers"], layout["columns"])
        ceilings[layout["topic"]] = expected_readers(request["readers"], layout["columns"])
        evidence.append(detail)
    if omitted:
        return [], omitted
    if any(floor < 1 for floor in floors.values()):
        return [], {request["issue"]: "first_issue_guarantee_unmet"}
    runs = print_runs(floors, ceilings)
    guarantee = sum(runs[topic][PURCHASE] for topic in runs)
    if guarantee < FIRST_ISSUE_GUARANTEE:
        return [], {request["issue"]: "first_issue_guarantee_unmet"}
    identity = "+".join(
        f"{layout['topic']}:{'-'.join(layout['columns'])}" for layout in request["layouts"])
    if len(identity) > 300:
        from ..codec import payload_hash
        identity = payload_hash([request["issue"], identity])
    for detail in evidence:
        detail["runs"] = runs[detail["topic"]]
    summary = {topic: dict(run) for topic, run in sorted(runs.items())}
    option = planning.option(
        identity, -guarantee, [issue_claim],
        {"issue": request["issue"], "households": request["households"],
         "readers": request["readers"], "editions": evidence, "runs": summary,
         "purchase_guarantee": guarantee, "sets_printed": len(runs) * 2},
        operations.referenced(states, [detail["notice"] for detail in evidence]))
    return [option], omitted


ACTIONS = {}
