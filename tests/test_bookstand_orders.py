"""End-to-end bookstand fulfilment: late roster, signed run and concurrent claims."""
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

from service.application import Application
from service.domain import bookstand, orders
from service.domain.workflow import ACTIONS, REPLAY_ACTIONS, configure
from service.errors import ServiceError
from tests.test_domain_workflow import Workbench


START, END = 1796680600, 1796682400
ISSUE = "december-stand"

ROSTER = {
    "h1": ["en", "es", "so"],
    "h2": ["en", "es", "so"],
    "h3": ["en", "es", "so"],
    "h4": ["es"],
    "h5": ["en", "es"],
    "h6": ["en", "so"],
}


def feed_rows():
    def entry(identity, topic, languages):
        return {"id": identity, "topic": topic, "priority": 8, "deadline": 1796687200,
                "urgent": False,
                "editions": [{"language": language, "words": 20, "cleared": True,
                              "reference": f"{identity}-{language}"} for language in languages]}
    return [entry("bus-change", "transit", ["en", "es"]),
            entry("hall-reopen", "services", ["en", "so"])]


def plan_request():
    return {"plan_id": ISSUE, "known_at": START - 100, "start_at": START, "end_at": END,
            "languages": ["en", "es", "so"], "readers": {"en": 3, "es": 4, "so": 4},
            "households": 6,
            "layouts": [{"topic": "transit", "columns": ["en", "es"]},
                        {"topic": "services", "columns": ["en", "so"]}],
            "issue": ISSUE}


class BookstandFlowTests(Workbench):
    def setUp(self):
        super().setUp()
        self.app.dispatch("stage-community-news", {"feed": "stand-feed", "rows": feed_rows()})
        self.app.dispatch("publish-newsletter-input",
                          {"feed": "stand-feed", "expected_version": 0, "reason": "书摊来源"})
        self.plan = self.app.dispatch("plan-bookstand-printing", plan_request())[0]
        self.runs = self.plan["options"][0]["evidence"]["runs"]

    def record_roster(self):
        for household, languages in ROSTER.items():
            self.app.dispatch("record-bookstand-roster",
                              {"issue": ISSUE, "household": household, "languages": languages,
                               "recorded_at": START - 40}, f"roster:{household}")

    def open_run(self):
        return self.app.dispatch("open-bookstand-fulfilment",
                                 {"issue": ISSUE, "plan_id": ISSUE, "actor": "op-lin",
                                  "at": START - 10})[0]

    def test_plan_holds_four_sets_with_two_household_purchase_guarantee(self):
        self.assertEqual(self.plan["status"], "recommendations")
        self.assertEqual(self.plan["options"][0]["evidence"]["sets_printed"], 4)
        self.assertEqual(self.plan["options"][0]["evidence"]["purchase_guarantee"], 2)
        for topic in ("transit", "services"):
            self.assertEqual(self.runs[topic][bookstand.PURCHASE], 1)
            self.assertEqual(self.runs[topic][bookstand.CONSIGN], 2)

    def test_fulfilment_waits_for_the_complete_real_name_roster(self):
        self.app.dispatch("record-bookstand-roster",
                          {"issue": ISSUE, "household": "h1", "languages": ROSTER["h1"],
                           "recorded_at": START - 40})
        with self.assertRaises(ServiceError) as failure:
            self.open_run()
        self.assertEqual(failure.exception.code, "roster_incomplete")
        self.record_roster()
        run = self.open_run()
        self.assertEqual(run["state"], "open")
        self.assertEqual(run["households"], 6)

    def test_roster_record_is_idempotent_but_rejects_a_changed_payload(self):
        self.record_roster()
        again = self.app.dispatch("record-bookstand-roster",
                                  {"issue": ISSUE, "household": "h1", "languages": ROSTER["h1"],
                                   "recorded_at": START - 40}, "roster:h1")
        self.assertTrue(again[1])
        with self.assertRaises(ServiceError) as failure:
            self.app.dispatch("record-bookstand-roster",
                              {"issue": ISSUE, "household": "h1", "languages": ["en"],
                               "recorded_at": START - 40}, "roster:h1")
        self.assertEqual(failure.exception.code, "request_conflict")

    def test_claims_sell_out_purchase_then_max_out_consignment(self):
        self.record_roster()
        self.open_run()
        # h1..h3 read every column; they consume outright then both consignment copies.
        for household in ("h1", "h2", "h3"):
            result = self.app.dispatch(
                "claim-bookstand-copy",
                {"issue": ISSUE, "household": household, "at": START + 5},
                f"claim:{household}")[0]
            self.assertEqual(len(result["issued"]), 2)
        detail = self.app.dispatch("inspect-bookstand-fulfilment", {"issue": ISSUE})[0]
        for topic in ("transit", "services"):
            readback = detail["readback"][topic]
            self.assertEqual(readback[bookstand.PURCHASE],
                             {"printed": 1, "taken": 1, "remaining": 0, "sold_out": True})
            self.assertEqual(readback[bookstand.CONSIGN],
                             {"printed": 2, "taken": 2, "remaining": 0, "sold_out": True})

    def test_household_without_full_columns_gets_no_copy(self):
        self.record_roster()
        self.open_run()
        # h4 reads only Spanish: both two-column editions need English too.
        result = self.app.dispatch(
            "claim-bookstand-copy",
            {"issue": ISSUE, "household": "h4", "at": START + 5}, "claim:h4")[0]
        self.assertIsNone(result["claims"]["transit"]["mode"])
        self.assertEqual(result["claims"]["transit"]["reason"], "cannot_read_full_edition")
        self.assertIsNone(result["claims"]["services"]["mode"])
        self.assertEqual(result["issued"], [])
        # h5 reads English + Spanish: transit (en + es) fits, services (en + so) does not.
        result = self.app.dispatch(
            "claim-bookstand-copy",
            {"issue": ISSUE, "household": "h5", "at": START + 6}, "claim:h5")[0]
        self.assertEqual(result["claims"]["transit"]["mode"], bookstand.PURCHASE)
        self.assertIsNone(result["claims"]["services"]["mode"])
        self.assertEqual(result["claims"]["services"]["reason"], "cannot_read_full_edition")
        # h6 reads only Somali: transit (en + es) is unreadable, services fits.
        result = self.app.dispatch(
            "claim-bookstand-copy",
            {"issue": ISSUE, "household": "h6", "at": START + 7}, "claim:h6")[0]
        self.assertIsNone(result["claims"]["transit"]["mode"])
        self.assertEqual(result["claims"]["services"]["mode"], bookstand.PURCHASE)

    def test_unknown_household_and_unopened_run_are_rejected(self):
        self.record_roster()
        with self.assertRaises(ServiceError) as failure:
            self.app.dispatch("claim-bookstand-copy",
                              {"issue": ISSUE, "household": "ghost", "at": START + 5})
        self.assertEqual(failure.exception.code, "run_not_open")
        self.open_run()
        with self.assertRaises(ServiceError) as failure:
            self.app.dispatch("claim-bookstand-copy",
                              {"issue": ISSUE, "household": "ghost", "at": START + 5})
        self.assertEqual(failure.exception.code, "household_unknown")

    def test_retry_never_issues_a_second_copy(self):
        self.record_roster()
        self.open_run()
        payload = {"issue": ISSUE, "household": "h1", "at": START + 5}
        first, replayed = self.app.dispatch("claim-bookstand-copy", payload, "claim:h1")
        self.assertFalse(replayed)
        second, replayed = self.app.dispatch("claim-bookstand-copy", payload, "claim:h1")
        self.assertTrue(replayed)
        self.assertEqual(second, first)
        with self.app.storage.connection() as db:
            count = db.execute(
                "SELECT count(*) FROM bookstand_claims WHERE issue=? AND household=?",
                (ISSUE, "h1")).fetchone()[0]
        self.assertEqual(count, 2)  # one copy per topic, nothing duplicated

    def test_sixteen_concurrent_connections_issue_each_copy_once_under_p95(self):
        self.record_roster()
        self.open_run()
        households = list(ROSTER)
        # 16 concurrent calls: every household retries, some two or three times.
        calls = [(households[index % 6], f"claim:{households[index % 6]}") for index in range(16)]
        latencies = []

        def fire(call):
            household, request_id = call
            payload = {"issue": ISSUE, "household": household, "at": START + 7}
            begin = time.perf_counter()
            result, _ = self.app.dispatch("claim-bookstand-copy", payload, request_id)
            latencies.append(time.perf_counter() - begin)
            return household, result

        with ThreadPoolExecutor(max_workers=16) as pool:
            outcomes = list(pool.map(fire, calls))
        latencies.sort()
        p95 = latencies[min(int(len(latencies) * 0.95), len(latencies) - 1)]
        self.assertLess(p95, 1.0)
        detail = self.app.dispatch("inspect-bookstand-fulfilment", {"issue": ISSUE})[0]
        # Each household owns at most one row per topic regardless of retries.
        with self.app.storage.connection() as db:
            rows = db.execute(
                "SELECT household, topic, count(*) AS n FROM bookstand_claims "
                "WHERE issue=? GROUP BY household, topic HAVING n > 1", (ISSUE,)).fetchall()
        self.assertEqual(rows, [])
        # The three full readers clear outright plus both consignment copies per topic.
        for topic in ("transit", "services"):
            self.assertTrue(detail["readback"][topic][bookstand.PURCHASE]["sold_out"])
            self.assertTrue(detail["readback"][topic][bookstand.CONSIGN]["sold_out"])
        self.assertEqual(len(detail["claims"]), 6)
        self.assertTrue(all(household in {item[0] for item in outcomes} for household in households))

    def test_open_fulfilment_is_idempotent_and_pins_the_plan(self):
        self.record_roster()
        first = self.open_run()
        second = self.app.dispatch("open-bookstand-fulfilment",
                                   {"issue": ISSUE, "plan_id": ISSUE, "actor": "op-lin",
                                    "at": START - 10}, "open:run")
        self.assertEqual(second[0], first)
        with self.assertRaises(ServiceError) as failure:
            self.app.dispatch("open-bookstand-fulfilment",
                              {"issue": ISSUE, "plan_id": "other-plan", "actor": "op-lin",
                               "at": START - 10})
        self.assertEqual(failure.exception.code, "plan_unknown")

    def test_roster_status_reports_late_records(self):
        self.record_roster()
        status = self.app.dispatch("inspect-bookstand-roster", {"issue": ISSUE})[0]
        self.assertEqual(status["recorded"], 6)
        self.assertEqual([item["household"] for item in status["roster"]], sorted(ROSTER))

    def test_replay_actions_are_declared(self):
        for action in ("record-bookstand-roster", "open-bookstand-fulfilment", "claim-bookstand-copy"):
            self.assertIn(action, REPLAY_ACTIONS)
            self.assertIn(action, ACTIONS)


class StandaloneStorageTests(Workbench):
    def test_claims_survive_application_restart(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "restart.sqlite3"
        app = Application(path, configure, ACTIONS, REPLAY_ACTIONS)
        app.dispatch("stage-community-news", {"feed": "stand-feed", "rows": feed_rows()})
        app.dispatch("publish-newsletter-input",
                     {"feed": "stand-feed", "expected_version": 0, "reason": "书摊来源"})
        app.dispatch("plan-bookstand-printing", plan_request())
        for household, languages in ROSTER.items():
            app.dispatch("record-bookstand-roster",
                         {"issue": ISSUE, "household": household, "languages": languages,
                          "recorded_at": START - 40}, f"roster:{household}")
        app.dispatch("open-bookstand-fulfilment",
                     {"issue": ISSUE, "plan_id": ISSUE, "actor": "op-lin", "at": START - 10})
        app.dispatch("claim-bookstand-copy",
                     {"issue": ISSUE, "household": "h1", "at": START + 5}, "claim:h1")
        revived = Application(path, configure, ACTIONS, REPLAY_ACTIONS)
        detail = revived.dispatch("inspect-bookstand-fulfilment", {"issue": ISSUE})[0]
        self.assertEqual(detail["readback"]["transit"][bookstand.PURCHASE]["taken"], 1)
        self.assertEqual(detail["readback"]["services"][bookstand.PURCHASE]["taken"], 1)
