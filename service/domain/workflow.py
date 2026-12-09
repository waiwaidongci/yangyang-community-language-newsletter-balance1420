"""Bind the online feed, facts, planning and review operations."""
from . import bookstand, feeds, handoffs, operations, orders, planning
from . import language_balance as rules


def configure(db):
    feeds.configure(db)
    operations.configure(db)
    planning.configure(db)
    handoffs.configure(db)
    orders.configure(db)


def stage(db, data):
    return feeds.stage(db, data, rules.normalize)


def submit(db, data):
    return operations.submit(db, data, rules.fact)


def recommend(db, data):
    return planning.make(db, data, rules, handoffs.occupied)


def recheck(db, data):
    return planning.compare(db, data, rules, handoffs.occupied)


def print_plan(db, data):
    return planning.make(db, data, bookstand, handoffs.occupied)


def transition(db, data):
    return handoffs.transition(db, data, rules)


ACTIONS = {
    "stage-community-news": stage,
    "publish-newsletter-input": feeds.publish,
    "record-translation-clearance": submit,
    "balance-newsletter-editions": recommend,
    "plan-bookstand-printing": print_plan,
    "record-bookstand-roster": orders.record_roster,
    "open-bookstand-fulfilment": orders.open_fulfilment,
    "claim-bookstand-copy": orders.claim_copy,
    "inspect-bookstand-fulfilment": orders.fulfilment_detail,
    "inspect-bookstand-roster": orders.roster_status,
    "open-newsletter-layout": handoffs.open_review,
    "review-newsletter-layout": transition,
    "inspect-proposal": planning.inspect,
    "recheck-proposal": recheck,
    "list-proposals": planning.review_queue,
    "inspect-handoff": handoffs.detail,
    "list-pending-handoffs": handoffs.inbox,
    "inspect-claimed-slots": handoffs.conflicts,
    "feed-publications": feeds.history,
    "fact-history": operations.timeline,
    "facts-at": operations.by_subject,
    "feed-fact-changes": operations.changes,
    "compare-live-facts": operations.reconcile,
    **rules.ACTIONS,
    **bookstand.ACTIONS,
}

REPLAY_ACTIONS = {
    "record-bookstand-roster",
    "open-bookstand-fulfilment",
    "claim-bookstand-copy",
}
