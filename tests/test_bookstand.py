"""Verify bookstand purchase floors, zero-sum runs and reference-free pricing."""
from service.domain import bookstand
from service.errors import ServiceError
from tests.test_domain_workflow import Workbench


REQUEST = {
    "languages": ["en", "es", "so"],
    "readers": {"en": 3, "es": 4, "so": 4},
    "households": 6,
    "layouts": [
        {"topic": "transit", "columns": ["en", "es"]},
        {"topic": "services", "columns": ["en", "so"]},
    ],
    "issue": "december-stand",
}


def row(identity, topic, languages):
    return bookstand.normalize({
        "id": identity, "topic": topic, "priority": 8, "deadline": 1796687200,
        "urgent": False,
        "editions": [{"language": language, "words": 20, "cleared": True,
                      "reference": f"draft-{language}"} for language in languages],
    })


class GuaranteeTests(Workbench):
    def setUp(self):
        super().setUp()
        self.query = bookstand.query(REQUEST)
        self.rows = [row("bus-change", "transit", ["en", "es"]),
                     row("hall-reopen", "services", ["en", "so"])]
        self.start, self.end = 1796680600, 1796682400

    def test_worst_case_overlap_floor_with_unknown_bilinguals(self):
        # |en|=3, |es|=4 across 6 households: overlap cannot fall below one.
        self.assertEqual(bookstand.guaranteed_readers(6, self.query["readers"], ["en", "es"]), 1)
        self.assertEqual(bookstand.guaranteed_readers(6, self.query["readers"], ["en", "so"]), 1)
        # Disjoint language populations can have no guaranteed reader at all.
        readers = {"en": 3, "es": 3, "so": 4}
        self.assertEqual(bookstand.guaranteed_readers(6, readers, ["en", "es"]), 0)

    def test_first_issue_guarantees_two_households_across_two_editions(self):
        options, omissions = bookstand.propose(self.rows, self.query, {}, self.start, self.end, [])
        self.assertEqual(omissions, {})
        self.assertEqual(len(options), 1)
        evidence = options[0]["evidence"]
        self.assertEqual(evidence["purchase_guarantee"], 2)
        self.assertEqual(evidence["sets_printed"], 4)
        for topic in ("transit", "services"):
            runs = evidence["runs"][topic]
            # Worst-case overlap (1) protects the purchase copy; best-case
            # eligible households (3) set the ceiling shared with consignment.
            self.assertEqual(runs[bookstand.PURCHASE], 1)
            self.assertEqual(runs[bookstand.CONSIGN], 2)
            self.assertEqual(runs["printed"], 3)
            self.assertEqual(runs["guaranteed_households"], 1)
            self.assertEqual(runs["eligible_households"], 3)

    def test_each_of_four_sets_prints_at_least_one_copy(self):
        # One full reader per edition: floor and ceiling both equal one, yet the
        # four sets (two topics × two modes) each still get a printed copy.
        sparse = self.query | {"readers": {"en": 1, "es": 6, "so": 6}}
        options, omissions = bookstand.propose(self.rows, sparse, {}, self.start, self.end, [])
        runs = options[0]["evidence"]["runs"]
        for topic in runs:
            self.assertGreaterEqual(runs[topic][bookstand.PURCHASE], 1)
            self.assertGreaterEqual(runs[topic][bookstand.CONSIGN], 1)
            self.assertEqual(runs[topic]["printed"], 2)

    def test_purchase_and_consignment_share_one_roster_ceiling(self):
        options, _ = bookstand.propose(self.rows, self.query, {}, self.start, self.end, [])
        for runs in options[0]["evidence"]["runs"].values():
            # Selling one more outright copy removes one consignment opportunity.
            self.assertEqual(runs[bookstand.PURCHASE] + runs[bookstand.CONSIGN], runs["printed"])
            self.assertEqual(runs["printed"], runs["eligible_households"])
            self.assertLessEqual(runs["printed"], self.query["households"])

    def test_guarantee_failure_reports_structured_omission(self):
        # English and Spanish can be fully disjoint, so no guaranteed full reader.
        sparse = self.query | {"readers": {"en": 3, "es": 3, "so": 4}}
        options, omissions = bookstand.propose(self.rows, sparse, {}, self.start, self.end, [])
        self.assertEqual(options, [])
        self.assertEqual(omissions[self.query["issue"]], "first_issue_guarantee_unmet")

    def test_replacing_only_the_reference_keeps_the_quote(self):
        options_before, _ = bookstand.propose(self.rows, self.query, {}, self.start, self.end, [])
        re_referenced = [
            row("new-bus-number", "transit", ["en", "es"]),
            row("new-hall-number", "services", ["en", "so"]),
        ]
        options_after, _ = bookstand.propose(re_referenced, self.query, {}, self.start, self.end, [])
        before, after = options_before[0], options_after[0]
        self.assertEqual(before["id"], after["id"])
        self.assertEqual(before["claims"], after["claims"])
        self.assertEqual(before["evidence"]["runs"], after["evidence"]["runs"])
        self.assertEqual(before["evidence"]["purchase_guarantee"],
                         after["evidence"]["purchase_guarantee"])
        self.assertNotEqual(
            [item["notice"] for item in before["evidence"]["editions"]],
            [item["notice"] for item in after["evidence"]["editions"]])

    def test_missing_or_uncleared_column_omits_the_topic(self):
        broken = [row("bus-change", "transit", ["en", "es"]),
                  row("hall-reopen", "services", ["so"])]
        options, omissions = bookstand.propose(broken, self.query, {}, self.start, self.end, [])
        self.assertEqual(options, [])
        self.assertEqual(omissions["services"], "column_language_missing")

    def test_issue_claim_blocks_a_competing_bookstand_plan(self):
        busy = [{"subject": self.query["issue"], "start_at": self.start, "end_at": self.end}]
        options, omissions = bookstand.propose(self.rows, self.query, {}, self.start, self.end, busy)
        self.assertEqual(options, [])
        self.assertEqual(omissions[self.query["issue"]], "issue_already_assigned")

    def test_query_rejects_layout_without_two_columns(self):
        bad = REQUEST | {"layouts": [{"topic": "transit", "columns": ["en"]},
                                     {"topic": "services", "columns": ["en", "so"]}]}
        with self.assertRaises(ValueError):
            bookstand.query(bad)

    def test_query_rejects_unknown_language_and_reader_mismatch(self):
        with self.assertRaises(ValueError):
            bookstand.query(REQUEST | {"readers": {"en": 3, "es": 4}})
        bad = REQUEST | {"layouts": [{"topic": "transit", "columns": ["en", "fr"]},
                                     {"topic": "services", "columns": ["en", "so"]}]}
        with self.assertRaises(ValueError):
            bookstand.query(bad)

    def test_duplicate_topic_layout_is_rejected(self):
        bad = REQUEST | {"layouts": [{"topic": "transit", "columns": ["en", "es"]},
                                     {"topic": "transit", "columns": ["en", "es"]}]}
        with self.assertRaisesRegex(ValueError, "at most one bookstand edition"):
            bookstand.query(bad)

    def test_withdrawn_or_expired_notice_is_omitted(self):
        from service.domain.operations import Fact
        states = {"bus-change": Fact(1, "bus-change", self.start - 5, self.start - 5,
                                     {"verified_languages": ["en", "es"], "withdrawn": True})}
        options, omissions = bookstand.propose(self.rows, self.query, states, self.start, self.end, [])
        self.assertEqual(options, [])
        self.assertEqual(omissions["transit"], "notice_withdrawn")
        expired = [dict(item, deadline=self.start - 1) for item in self.rows]
        options, omissions = bookstand.propose(expired, self.query, {}, self.start, self.end, [])
        self.assertEqual(omissions["transit"], "notice_expired_before_issue")
        self.assertEqual(omissions["services"], "notice_expired_before_issue")

    def test_planning_request_validation_through_application(self):
        with self.assertRaises(ServiceError) as failure:
            self.app.dispatch("plan-bookstand-printing", {"plan_id": "x", "known_at": self.start - 10,
                                                          "start_at": self.start, "end_at": self.end})
        self.assertEqual(failure.exception.status, 422)
