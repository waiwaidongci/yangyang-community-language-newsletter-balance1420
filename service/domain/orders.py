"""Roster intake and bookstand fulfilment once the print plan is signed off.

Late real-name roster facts arrive subject by subject. Only after the whole
roster is present can the signed print plan open for fulfilment. Each household
then claims at most one copy per topic: outright stock sells out first and
consignment stock sells as much as the recorded languages allow. Every claim
is idempotent so concurrent retries never issue a second copy.
"""
import json

from ..codec import encode
from ..errors import ServiceError
from . import bookstand, feeds


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS bookstand_roster (
            issue TEXT NOT NULL, household TEXT NOT NULL, languages TEXT NOT NULL,
            recorded_at INTEGER NOT NULL, request_id TEXT,
            PRIMARY KEY(issue, household)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS bookstand_runs (
            issue TEXT PRIMARY KEY, plan_id TEXT NOT NULL, opened_by TEXT NOT NULL,
            opened_at INTEGER NOT NULL, households INTEGER NOT NULL, stock TEXT NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS bookstand_claims (
            issue TEXT NOT NULL, household TEXT NOT NULL, topic TEXT NOT NULL,
            mode TEXT NOT NULL, claimed_at INTEGER NOT NULL, request_id TEXT,
            PRIMARY KEY(issue, household, topic)
        )
    """)


def _plan_for_issue(db, issue):
    row = db.execute("SELECT * FROM business_plans WHERE plan_id=?", (issue,)).fetchone()
    if not row:
        raise ServiceError(404, "plan_unknown", "No saved print plan with this identifier")
    return row


def _option(plan):
    options = json.loads(plan["options"])
    if not options:
        raise ServiceError(409, "plan_has_no_option", "The print plan produced no feasible run")
    return options[0]


def record_roster(db, data):
    feeds.fields(data, ("issue", "household", "languages", "recorded_at"), ("request_id"))
    issue = feeds.token(data["issue"], "issue")
    household = feeds.token(data["household"], "household")
    languages = feeds.tags(data["languages"], "languages", 5)
    recorded = feeds.timestamp(data["recorded_at"], "recorded_at")
    request_id = feeds.token(data["request_id"], "request_id") if data.get("request_id") else None
    previous = db.execute("SELECT * FROM bookstand_roster WHERE issue=? AND household=?",
                          (issue, household)).fetchone()
    if previous:
        if (previous["languages"], previous["recorded_at"]) != (encode(languages), recorded):
            raise ServiceError(409, "roster_conflict", "Household already names a different roster record")
        return _roster_view(db, issue, household)
    db.execute("INSERT INTO bookstand_roster VALUES (?, ?, ?, ?, ?)",
               (issue, household, encode(languages), recorded, request_id))
    return _roster_view(db, issue, household)


def _roster_view(db, issue, household):
    row = db.execute("SELECT * FROM bookstand_roster WHERE issue=? AND household=?",
                     (issue, household)).fetchone()
    return {"issue": issue, "household": household, "languages": json.loads(row["languages"]),
            "recorded_at": row["recorded_at"]}


def _load_roster(db, issue, households):
    rows = db.execute("SELECT household, languages FROM bookstand_roster WHERE issue=? ORDER BY household",
                      (issue,)).fetchall()
    if len(rows) != households:
        raise ServiceError(409, "roster_incomplete", "Wait for every real-name roster record before opening")
    return {row["household"]: set(json.loads(row["languages"])) for row in rows}


def open_fulfilment(db, data):
    feeds.fields(data, ("issue", "plan_id", "actor", "at"))
    issue = feeds.token(data["issue"], "issue")
    plan_id = feeds.token(data["plan_id"], "plan_id")
    actor = feeds.token(data["actor"], "actor")
    at = feeds.timestamp(data["at"], "at")
    plan = _plan_for_issue(db, plan_id)
    if plan["plan_id"] != issue:
        raise ServiceError(409, "plan_issue_mismatch", "Open the run under the issue named on the plan")
    option = _option(plan)
    roster = _load_roster(db, issue, option["evidence"]["households"])
    existing = db.execute("SELECT * FROM bookstand_runs WHERE issue=?", (issue,)).fetchone()
    if existing:
        if (existing["plan_id"], existing["opened_by"]) != (plan_id, actor):
            raise ServiceError(409, "run_conflict", "The run was opened under a different plan or operator")
        return _run_view(db, existing)
    stock = _build_stock(option["evidence"], roster)
    db.execute("INSERT INTO bookstand_runs VALUES (?, ?, ?, ?, ?, ?)",
               (issue, plan_id, actor, at, len(roster), encode(stock)))
    return _run_view(db, db.execute("SELECT * FROM bookstand_runs WHERE issue=?", (issue,)).fetchone())


def _build_stock(evidence, roster):
    stock = {}
    for edition in evidence["editions"]:
        columns = {column["language"] for column in edition["columns"]}
        eligible = sorted(household for household, languages in roster.items() if columns <= languages)
        runs = edition["runs"]
        stock[edition["topic"]] = {
            "columns": sorted(columns),
            "eligible": eligible,
            bookstand.PURCHASE: {"printed": runs[bookstand.PURCHASE], "remaining": runs[bookstand.PURCHASE]},
            bookstand.CONSIGN: {"printed": runs[bookstand.CONSIGN], "remaining": runs[bookstand.CONSIGN]},
        }
    return stock


def _run_view(db, row):
    return {"issue": row["issue"], "plan_id": row["plan_id"], "opened_by": row["opened_by"],
            "opened_at": row["opened_at"], "households": row["households"],
            "stock": json.loads(row["stock"]), "state": "open"}


def claim_copy(db, data):
    feeds.fields(data, ("issue", "household", "at"), ("request_id"))
    issue = feeds.token(data["issue"], "issue")
    household = feeds.token(data["household"], "household")
    at = feeds.timestamp(data["at"], "at")
    request_id = feeds.token(data["request_id"], "request_id") if data.get("request_id") else None
    run = db.execute("SELECT * FROM bookstand_runs WHERE issue=?", (issue,)).fetchone()
    if not run:
        raise ServiceError(409, "run_not_open", "Open the signed print run before claiming copies")
    stock = json.loads(run["stock"])
    known = db.execute("SELECT 1 FROM bookstand_roster WHERE issue=? AND household=?",
                       (issue, household)).fetchone()
    if not known:
        raise ServiceError(404, "household_unknown", "This household is not on the recorded roster")
    issued, results = [], {}
    for topic, item in stock.items():
        already = db.execute("SELECT mode FROM bookstand_claims WHERE issue=? AND household=? AND topic=?",
                             (issue, household, topic)).fetchone()
        if already:
            results[topic] = {"mode": already["mode"], "replayed": True}
            issued.append((topic, already["mode"]))
            continue
        if household not in item["eligible"]:
            results[topic] = {"mode": None, "replayed": False, "reason": "cannot_read_full_edition"}
            continue
        if item[bookstand.PURCHASE]["remaining"]:
            mode = bookstand.PURCHASE
        elif item[bookstand.CONSIGN]["remaining"]:
            mode = bookstand.CONSIGN
        else:
            results[topic] = {"mode": None, "replayed": False, "reason": "run_sold_out"}
            continue
        db.execute("INSERT INTO bookstand_claims VALUES (?, ?, ?, ?, ?, ?)",
                   (issue, household, topic, mode, at, request_id))
        item[mode]["remaining"] -= 1
        results[topic] = {"mode": mode, "replayed": False}
        issued.append((topic, mode))
    db.execute("UPDATE bookstand_runs SET stock=? WHERE issue=?", (encode(stock), issue))
    return {"issue": issue, "household": household, "claims": results,
            "issued": [{"topic": topic, "mode": mode} for topic, mode in issued]}


def fulfilment_detail(db, data):
    feeds.fields(data, ("issue",))
    issue = feeds.token(data["issue"], "issue")
    run = db.execute("SELECT * FROM bookstand_runs WHERE issue=?", (issue,)).fetchone()
    if not run:
        raise ServiceError(404, "run_unknown", "No open bookstand run with this identifier")
    stock = json.loads(run["stock"])
    claims = db.execute("SELECT household, topic, mode, claimed_at FROM bookstand_claims WHERE issue=? "
                        "ORDER BY household, topic", (issue,)).fetchall()
    readback = {}
    for topic, item in stock.items():
        outright = sum(1 for claim in claims if claim["topic"] == topic
                       and claim["mode"] == bookstand.PURCHASE)
        consignment = sum(1 for claim in claims if claim["topic"] == topic
                          and claim["mode"] == bookstand.CONSIGN)
        readback[topic] = {
            "columns": item["columns"],
            bookstand.PURCHASE: {"printed": item[bookstand.PURCHASE]["printed"], "taken": outright,
                                 "remaining": item[bookstand.PURCHASE]["remaining"],
                                 "sold_out": item[bookstand.PURCHASE]["remaining"] == 0},
            bookstand.CONSIGN: {"printed": item[bookstand.CONSIGN]["printed"], "taken": consignment,
                                "remaining": item[bookstand.CONSIGN]["remaining"],
                                "sold_out": item[bookstand.CONSIGN]["remaining"] == 0},
        }
    return {"issue": issue, "plan_id": run["plan_id"], "households": run["households"],
            "readback": readback,
            "claims": [dict(claim) for claim in claims]}


def roster_status(db, data):
    feeds.fields(data, ("issue",))
    issue = feeds.token(data["issue"], "issue")
    rows = db.execute("SELECT household, languages, recorded_at FROM bookstand_roster WHERE issue=? "
                      "ORDER BY household", (issue,)).fetchall()
    return {"issue": issue, "recorded": len(rows),
            "roster": [{"household": row["household"], "languages": json.loads(row["languages"]),
                        "recorded_at": row["recorded_at"]} for row in rows]}
