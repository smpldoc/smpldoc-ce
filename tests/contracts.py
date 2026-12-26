"""Shared contract tests. Every adapter for a port must pass the same class.

Each concrete test case mixes one of these into unittest.TestCase and supplies the factory
methods named at the top of the mixin.
"""
import hashlib

from smpldoc.domain.models import Condition, NewDocument, NewValue

RAW = b"From: a@b.test\r\n\r\nbody \x00\xff\xfe binary-safe\r\n"


def journaled(path=":memory:", data_dir=None, actor="test"):
    """A store that writes the only allowed way: through a journal (docs/ARCHITECTURE.md). In memory, or
    on a data folder exactly like the container (<data>/smpldoc.db and <data>/journal/)."""
    from smpldoc.adapters.fs_journal import FileJournal
    from smpldoc.adapters.memory import MemoryJournal
    from smpldoc.adapters.sqlite_store import SqliteStore
    from smpldoc.domain.journaled_store import JournaledStore
    return JournaledStore(SqliteStore(path), FileJournal(data_dir) if data_dir else MemoryJournal(), actor=actor,
                          scratch=lambda: SqliteStore(":memory:"))


class StoreContract:
    def make_store(self):
        raise NotImplementedError

    def setUp(self):
        self.store = self.make_store()
        self.addCleanup(self.store.close)
        self.a = self.store.add_company("acme", "Acme")
        self.b = self.store.add_company("globex", "Globex")

    def job(self, company, source="s1", status="received", docs=()):
        return self.store.create_job(company.id, source, "x@y.test", "Subject", "rawkey", status, list(docs))

    def test_company_lookup_and_unique_slug(self):
        self.assertEqual(self.store.find_company_by_slug("acme"), self.a)
        self.assertIsNone(self.store.find_company_by_slug("nope"))
        with self.assertRaises(ValueError):
            self.store.add_company("acme", "Again")

    def test_list_companies_by_slug(self):
        self.assertEqual(self.store.list_companies(), [self.a, self.b])

    def test_get_company_by_id(self):
        self.assertEqual(self.store.get_company(self.a.id), self.a)
        self.assertIsNone(self.store.get_company("nope"))

    def test_create_job_is_idempotent_per_company(self):
        job, created = self.job(self.a)
        again, created2 = self.job(self.a)
        self.assertTrue(created)
        self.assertFalse(created2)
        self.assertEqual(job.id, again.id)
        other, created3 = self.job(self.b)
        self.assertTrue(created3)
        self.assertNotEqual(job.id, other.id)

    def test_documents_are_saved_with_the_job(self):
        docs = [NewDocument("a.txt", "text/plain", "k1", 3), NewDocument("b.pdf", "application/pdf", "k2", 9)]
        job, _ = self.job(self.a, docs=docs)
        got = self.store.list_documents(self.a.id, job.id)
        self.assertEqual([d.filename for d in got], ["a.txt", "b.pdf"])
        self.assertEqual({d.company_id for d in got}, {self.a.id})

    def test_nothing_crosses_companies(self):
        job, _ = self.job(self.a, docs=[NewDocument("a.txt", "text/plain", "k1", 3)])
        self.store.add_event(self.a.id, job.id, "ingest", "ok")
        self.assertIsNone(self.store.get_job(self.b.id, job.id))
        self.assertEqual(self.store.list_jobs(self.b.id), [])
        self.assertEqual(self.store.list_documents(self.b.id, job.id), [])
        self.assertEqual(self.store.list_events(self.b.id, job.id), [])
        self.assertFalse(self.store.complete_job(self.b.id, job.id, []))
        self.assertEqual(self.store.get_job(self.a.id, job.id).status, "received")

    def test_event_times_list_one_companys_recent_jobs_steps_in_order(self):
        j1, _ = self.job(self.a, "s1")
        j2, _ = self.job(self.a, "s2")
        other, _ = self.job(self.b, "s3")
        for job, company in ((j1, self.a), (j2, self.a), (other, self.b)):
            self.store.add_event(company.id, job.id, "ingest", "ok")
            self.store.add_event(company.id, job.id, "extract", "ok", 1, "a note that is not listed")
        got = self.store.list_event_times(self.a.id, "2000-01-01T00:00:00+00:00")
        self.assertEqual([(g[0], g[1], g[2]) for g in got],
                         [(j1.id, "ingest", "ok"), (j1.id, "extract", "ok"), (j2.id, "ingest", "ok"), (j2.id, "extract", "ok")])
        self.assertTrue(all(len(g) == 4 and g[3][:2] == "20" for g in got))  # job, step, outcome, time: no detail
        self.assertEqual(self.store.list_event_times(self.a.id, "2999-01-01T00:00:00+00:00"), [])

    def test_list_jobs_filters_by_status(self):
        j1, _ = self.job(self.a, "s1")
        self.job(self.a, "s2", status="held")
        self.assertEqual([j.id for j in self.store.list_jobs(self.a.id, "received")], [j1.id])
        self.assertEqual(len(self.store.list_jobs(self.a.id)), 2)

    def test_complete_job_is_atomic_and_only_once(self):
        job, _ = self.job(self.a, docs=[NewDocument("a.txt", "text/plain", "k1", 3)])
        doc = self.store.list_documents(self.a.id, job.id)[0]
        values = [NewValue(doc.id, "invoice", "42"), NewValue(doc.id, "total", "9.50")]
        self.assertTrue(self.store.complete_job(self.a.id, job.id, values))
        self.assertFalse(self.store.complete_job(self.a.id, job.id, values))
        self.assertEqual(self.store.get_job(self.a.id, job.id).status, "ready")
        got = self.store.list_field_values(self.a.id, job.id)
        self.assertEqual([(v.name, v.value) for v in got], [("invoice", "42"), ("total", "9.50")])

    def test_search_finds_jobs_by_subject_sender_file_name_and_read_value(self):
        inv, _ = self.store.create_job(self.a.id, "s1", "billing@acme.test", "Invoice November", "r1", "received",
                                       [NewDocument("inv-1042.pdf", "application/pdf", "k1", 3)])
        doc = self.store.list_documents(self.a.id, inv.id)[0]
        self.store.complete_job(self.a.id, inv.id, [NewValue(doc.id, "total", "1,250.00")])
        note, _ = self.store.create_job(self.a.id, "s2", "dock@warehouse.test", "Delivery note", "r2", "held", [])
        other, _ = self.store.create_job(self.b.id, "s3", "billing@acme.test", "Invoice November", "r3", "received", [])
        ids = lambda jobs: sorted(j.id for j in jobs)
        self.assertEqual(ids(self.store.list_jobs(self.a.id, text="invoice")), [inv.id])  # any case
        self.assertEqual(ids(self.store.list_jobs(self.a.id, text="WAREHOUSE")), [note.id])  # sender
        self.assertEqual(ids(self.store.list_jobs(self.a.id, text="inv-1042")), [inv.id])  # file name
        self.assertEqual(ids(self.store.list_jobs(self.a.id, text="1,250")), [inv.id])  # a value read from it
        self.assertEqual(ids(self.store.list_jobs(self.a.id, text="invoice 1,250")), [inv.id])  # every word must match
        self.assertEqual(ids(self.store.list_jobs(self.a.id, text="invoice delivery")), [])
        self.assertEqual(ids(self.store.list_jobs(self.a.id, text="note", status="held")), [note.id])
        self.assertEqual(ids(self.store.list_jobs(self.a.id, text="note", status="ready")), [])
        self.assertEqual(ids(self.store.list_jobs(self.b.id, text="invoice")), [other.id])  # one mailbox at a time
        self.assertEqual(ids(self.store.list_jobs(self.a.id, text="   ")), ids([inv, note]))  # blank: no filter

    def test_search_treats_wildcards_as_plain_text(self):
        self.store.create_job(self.a.id, "s1", "x@y.test", "100% done", "r1", "received", [])
        self.store.create_job(self.a.id, "s2", "x@y.test", "1000 done", "r2", "received", [])
        self.assertEqual([j.subject for j in self.store.list_jobs(self.a.id, text="100%")], ["100% done"])
        self.assertEqual(self.store.list_jobs(self.a.id, text="_"), [])

    def test_completing_again_after_a_reprocess_replaces_the_values(self):
        job, _ = self.job(self.a, docs=[NewDocument("a.txt", "text/plain", "k1", 3)])
        doc = self.store.list_documents(self.a.id, job.id)[0]
        self.assertTrue(self.store.complete_job(self.a.id, job.id, [NewValue(doc.id, "total", "1")]))
        self.assertTrue(self.store.move_job(self.a.id, job.id, ["ready"], "extracting"))
        self.assertTrue(self.store.complete_job(self.a.id, job.id, [NewValue(doc.id, "total", "2"), NewValue(doc.id, "ref", "x")]))
        self.assertEqual([(v.name, v.value) for v in self.store.list_field_values(self.a.id, job.id)], [("total", "2"), ("ref", "x")])

    def test_complete_job_can_hold_close_flag_a_conflict_or_queue_a_forward(self):
        for i, (status, kw, check) in enumerate([
            ("held", {}, lambda j: j.status == "held"),
            ("closed", {}, lambda j: j.status == "closed"),
            ("ready", {"conflict": ("r1", "r2")}, lambda j: j.rule_conflict == ("r1", "r2")),
            ("ready", {"forward_target": "ap"}, lambda j: j.forward_target == "ap"),
        ]):
            job, _ = self.job(self.a, f"c{i}")
            self.assertTrue(self.store.complete_job(self.a.id, job.id, [], status=status, **kw))
            self.assertTrue(check(self.store.get_job(self.a.id, job.id)), status)
        job, _ = self.job(self.a, "bad")
        with self.assertRaises(ValueError):
            self.store.complete_job(self.a.id, job.id, [], status="done")

    def test_move_job_is_compare_and_set_and_clears_the_conflict(self):
        job, _ = self.job(self.a)
        self.store.complete_job(self.a.id, job.id, [], conflict=("r1",))
        self.assertFalse(self.store.move_job(self.a.id, job.id, ["held"], "closed"))
        self.assertFalse(self.store.move_job(self.b.id, job.id, ["ready"], "closed"))
        self.assertTrue(self.store.move_job(self.a.id, job.id, ["ready", "held"], "held"))
        got = self.store.get_job(self.a.id, job.id)
        self.assertEqual((got.status, got.rule_conflict), ("held", ()))

    def test_move_job_can_queue_a_forward_without_changing_status(self):
        job, _ = self.job(self.a)
        self.store.complete_job(self.a.id, job.id, [])
        self.assertTrue(self.store.move_job(self.a.id, job.id, ["ready"], "ready", forward_target="ap"))
        self.assertEqual(self.store.get_job(self.a.id, job.id).forward_target, "ap")
        self.assertEqual([j.id for j in self.store.list_to_deliver()], [job.id])

    def test_delivery_settles_to_done_or_records_the_failure(self):
        j1, _ = self.job(self.a, "d1")
        j2, _ = self.job(self.a, "d2")
        for j in (j1, j2):
            self.store.complete_job(self.a.id, j.id, [], forward_target="ap")
        self.assertTrue(self.store.settle_delivery(self.a.id, j1.id, True))
        self.assertTrue(self.store.settle_delivery(self.a.id, j2.id, False, "SendError"))
        d1, d2 = self.store.get_job(self.a.id, j1.id), self.store.get_job(self.a.id, j2.id)
        self.assertEqual((d1.status, d1.forward_target, d1.error), ("done", "", ""))
        self.assertEqual((d2.status, d2.forward_target, d2.error), ("ready", "", "SendError"))
        self.assertFalse(self.store.settle_delivery(self.a.id, j1.id, True), "nothing queued any more")
        self.assertEqual(self.store.list_to_deliver(), [])

    def test_a_job_remembers_who_it_was_sent_to(self):
        job, _ = self.store.create_job(self.a.id, "r", "x@y.test", "S", "rk", "received", [], recipient="acme@in.test")
        self.assertEqual(self.store.get_job(self.a.id, job.id).recipient, "acme@in.test")

    def test_documents_know_if_they_are_the_body(self):
        job, _ = self.job(self.a, docs=[NewDocument("body.txt", "text/plain", "k1", 3, "body"), NewDocument("a.pdf", "application/pdf", "k2", 9)])
        self.assertEqual([d.kind for d in self.store.list_documents(self.a.id, job.id)], ["body", "attachment"])

    def test_rules_are_stored_per_company_and_limited(self):
        r = self.store.add_rule(self.a.id, "Big", "forward", "ap", [Condition("subject", "x"), Condition("format", "pdf")])
        self.store.add_rule(self.a.id, "Off", "hold", "", [Condition("from", "y")], enabled=False)
        self.assertEqual([x.name for x in self.store.list_rules(self.a.id)], ["Big", "Off"])
        self.assertEqual([x.name for x in self.store.list_rules(self.a.id, enabled_only=True)], ["Big"])
        got = self.store.get_rule(self.a.id, r.id)
        self.assertEqual((got.action, got.target, got.conditions), ("forward", "ap", (Condition("subject", "x"), Condition("format", "pdf"))))
        self.assertEqual(self.store.list_rules(self.b.id), [])
        self.assertIsNone(self.store.get_rule(self.b.id, r.id))
        self.assertFalse(self.store.set_rule_enabled(self.b.id, r.id, False))
        self.assertFalse(self.store.delete_rule(self.b.id, r.id))
        self.assertTrue(self.store.set_rule_enabled(self.a.id, r.id, False))
        self.assertFalse(self.store.get_rule(self.a.id, r.id).enabled)
        self.assertTrue(self.store.delete_rule(self.a.id, r.id))
        self.assertIsNone(self.store.get_rule(self.a.id, r.id))

    def test_a_company_can_have_at_most_fifty_rules(self):
        for i in range(50):
            self.store.add_rule(self.a.id, f"r{i}", "hold", "", [Condition("subject", "x")])
        with self.assertRaises(ValueError):
            self.store.add_rule(self.a.id, "one too many", "hold", "", [Condition("subject", "x")])
        self.store.add_rule(self.b.id, "other company is unaffected", "hold", "", [Condition("subject", "x")])

    def test_forward_targets_are_named_and_scoped(self):
        t = self.store.add_target(self.a.id, "accounts", "ap@example.com")
        self.assertEqual((t.name, t.address), ("accounts", "ap@example.com"))
        self.assertEqual(self.store.get_target(self.a.id, "accounts").address, "ap@example.com")
        self.assertIsNone(self.store.get_target(self.b.id, "accounts"))
        self.assertEqual([x.name for x in self.store.list_targets(self.a.id)], ["accounts"])
        self.assertEqual(self.store.list_targets(self.b.id), [])
        with self.assertRaises(ValueError):
            self.store.add_target(self.a.id, "accounts", "other@example.com")
        for name, addr in (("Bad Name", "a@b.test"), ("ok", "not-an-address"), ("ok", "a@b.test\r\nBcc: x@y.test")):
            with self.assertRaises(ValueError, msg=f"{name} {addr!r}"):
                self.store.add_target(self.a.id, name, addr)
        self.assertFalse(self.store.delete_target(self.b.id, "accounts"))
        self.assertTrue(self.store.delete_target(self.a.id, "accounts"))

    # ---- webhooks (docs/INTEGRATIONS.md)
    def test_webhooks_are_named_scoped_and_checked(self):
        h = self.store.add_hook(self.a.id, "approvals", "https://hooks.example.test/in", fields=["total"],
                                keep=["status"], wait="1m", on_fail="carry-on")
        self.assertEqual((h.name, h.url, h.fields, h.keep, h.wait, h.on_fail),
                         ("approvals", "https://hooks.example.test/in", ("total",), ("status",), "1m", "carry-on"))
        self.assertEqual(self.store.get_hook(self.a.id, "approvals"), h)
        self.assertIsNone(self.store.get_hook(self.b.id, "approvals"))
        self.store.add_hook(self.a.id, "audit", "https://audit.example.test/", wait="none")
        self.assertEqual([x.name for x in self.store.list_hooks(self.a.id)], ["approvals", "audit"])
        self.assertEqual(self.store.list_hooks(self.b.id), [])
        with self.assertRaises(ValueError):
            self.store.add_hook(self.a.id, "approvals", "https://other.example.test/")
        for name, url in (("Bad Name", "https://x.test/"), ("ok", "http://x.test/"), ("ok", "https://x.test/\r\nX: y")):
            with self.assertRaises(ValueError, msg=f"{name} {url!r}"):
                self.store.add_hook(self.a.id, name, url)
        self.assertFalse(self.store.delete_hook(self.b.id, "approvals"))
        self.assertTrue(self.store.delete_hook(self.a.id, "approvals"))
        self.assertIsNone(self.store.get_hook(self.a.id, "approvals"))

    def test_a_send_is_queued_by_a_rule_or_a_person(self):
        j1, _ = self.job(self.a, "q1")
        self.assertTrue(self.store.complete_job(self.a.id, j1.id, [], send_hook="approvals"))
        j2, _ = self.job(self.a, "q2")
        self.store.complete_job(self.a.id, j2.id, [])
        self.assertTrue(self.store.move_job(self.a.id, j2.id, ["ready"], "ready", send_hook="approvals"))
        self.assertEqual({(j.id, j.send_hook) for j in self.store.list_to_send()}, {(j1.id, "approvals"), (j2.id, "approvals")})
        self.assertEqual(self.store.list_to_deliver(), [], "a send is not a forward")

    def test_a_settled_send_keeps_the_answer_and_replaces_an_earlier_one(self):
        job, _ = self.job(self.a, docs=[NewDocument("a.txt", "text/plain", "k1", 3)])
        doc = self.store.list_documents(self.a.id, job.id)[0]
        self.store.complete_job(self.a.id, job.id, [NewValue(doc.id, "total", "9")], send_hook="approvals")
        self.assertTrue(self.store.settle_send(self.a.id, job.id, True, [NewValue("", "approvals.status", "pending")]))
        got = self.store.get_job(self.a.id, job.id)
        self.assertEqual((got.status, got.send_hook, got.error), ("ready", "", ""))
        self.assertFalse(self.store.settle_send(self.a.id, job.id, True, []), "nothing queued any more")
        self.store.move_job(self.a.id, job.id, ["ready"], "ready", send_hook="approvals")
        self.store.settle_send(self.a.id, job.id, True, [NewValue("", "approvals.status", "approved")])
        self.assertEqual([(v.name, v.value) for v in self.store.list_field_values(self.a.id, job.id)],
                         [("total", "9"), ("approvals.status", "approved")])
        self.assertEqual(self.store.list_to_send(), [])

    def test_a_failed_send_holds_the_job_or_lets_it_carry_on(self):
        j1, _ = self.job(self.a, "f1")
        j2, _ = self.job(self.a, "f2")
        for j in (j1, j2):
            self.store.complete_job(self.a.id, j.id, [], send_hook="approvals")
        self.assertTrue(self.store.settle_send(self.a.id, j1.id, False, status="held", error="HookRefused"))
        self.assertTrue(self.store.settle_send(self.a.id, j2.id, False, status="ready", error="HookUnreachable"))
        g1, g2 = self.store.get_job(self.a.id, j1.id), self.store.get_job(self.a.id, j2.id)
        self.assertEqual((g1.status, g1.send_hook, g1.error), ("held", "", "HookRefused"))
        self.assertEqual((g2.status, g2.send_hook, g2.error), ("ready", "", "HookUnreachable"))
        j3, _ = self.job(self.a, "f3")
        self.store.complete_job(self.a.id, j3.id, [], send_hook="approvals")
        with self.assertRaises(ValueError):
            self.store.settle_send(self.a.id, j3.id, False, status="done")
        with self.assertRaises(ValueError):
            self.store.settle_send(self.a.id, j3.id, False, status="closed")  # only an answer's rules may close

    def test_a_send_can_wait_on_a_status_address_until_settled(self):
        job, _ = self.job(self.a, "w1")
        self.store.complete_job(self.a.id, job.id, [], send_hook="approvals")
        self.assertTrue(self.store.wait_send(self.a.id, job.id, "https://hooks.example.test/s/1", 1700086400))
        got = self.store.get_job(self.a.id, job.id)
        self.assertEqual((got.send_hook, got.send_poll, got.send_deadline), ("approvals", "https://hooks.example.test/s/1", 1700086400))
        self.assertEqual([j.id for j in self.store.list_to_send()], [job.id], "still to be checked")
        self.assertFalse(self.store.wait_send(self.b.id, job.id, "https://x.test/", 1), "scoped by company")
        self.store.settle_send(self.a.id, job.id, True, [])
        got = self.store.get_job(self.a.id, job.id)
        self.assertEqual((got.send_hook, got.send_poll, got.send_deadline), ("", "", 0))
        self.assertFalse(self.store.wait_send(self.a.id, job.id, "https://hooks.example.test/s/1", 1), "nothing queued")

    def test_an_answer_can_settle_straight_into_the_move_its_rules_chose(self):
        jobs = []
        for i in range(4):
            j, _ = self.job(self.a, f"m{i}")
            self.store.complete_job(self.a.id, j.id, [], send_hook="approvals")
            jobs.append(j)
        self.store.settle_send(self.a.id, jobs[0].id, True, [], status="closed")
        self.store.settle_send(self.a.id, jobs[1].id, True, [], forward_target="ap")
        self.store.settle_send(self.a.id, jobs[2].id, True, [], send_hook="audit")
        self.store.settle_send(self.a.id, jobs[3].id, True, [], conflict=("r1", "r2"))
        g = [self.store.get_job(self.a.id, j.id) for j in jobs]
        self.assertEqual(g[0].status, "closed")
        self.assertEqual((g[1].status, g[1].forward_target), ("ready", "ap"))
        self.assertEqual((g[2].status, g[2].send_hook), ("ready", "audit"))
        self.assertEqual((g[3].status, g[3].rule_conflict), ("ready", ("r1", "r2")))

    def test_held_jobs_cannot_be_completed(self):
        job, _ = self.job(self.a, status="held")
        self.assertFalse(self.store.complete_job(self.a.id, job.id, []))
        self.assertEqual(self.store.get_job(self.a.id, job.id).status, "held")

    def test_events_keep_order_and_are_append_only(self):
        job, _ = self.job(self.a)
        for step, outcome, attempt in [("ingest", "ok", 1), ("extract", "retry", 1), ("extract", "ok", 2)]:
            self.store.add_event(self.a.id, job.id, step, outcome, attempt)
        got = self.store.list_events(self.a.id, job.id)
        self.assertEqual([(e.step, e.outcome, e.attempt) for e in got],
                         [("ingest", "ok", 1), ("extract", "retry", 1), ("extract", "ok", 2)])

    def test_pending_lists_unfinished_jobs_across_companies(self):
        j1, _ = self.job(self.a, "s1")
        j2, _ = self.job(self.b, "s2")
        self.job(self.a, "s3", status="held")
        done, _ = self.job(self.a, "s4")
        self.store.complete_job(self.a.id, done.id, [])
        self.assertEqual({j.id for j in self.store.list_pending()}, {j1.id, j2.id})

    def test_set_status_records_error(self):
        job, _ = self.job(self.a)
        self.store.set_status(self.a.id, job.id, "failed", "ExtractError")
        got = self.store.get_job(self.a.id, job.id)
        self.assertEqual((got.status, got.error), ("failed", "ExtractError"))


class BlobContract:
    def make_blob(self):
        raise NotImplementedError

    def setUp(self):
        self.blob = self.make_blob()

    def test_round_trip_and_content_addressed_key(self):
        key = self.blob.put("acme", RAW)
        self.assertEqual(key, hashlib.sha256(RAW).hexdigest())
        self.assertEqual(self.blob.get("acme", key), RAW)
        self.assertEqual(self.blob.put("acme", RAW), key)

    def test_other_company_cannot_read(self):
        key = self.blob.put("acme", RAW)
        with self.assertRaises(KeyError):
            self.blob.get("globex", key)

    def test_unknown_and_hostile_keys_are_not_found(self):
        for key in ("0" * 64, "../x", "..\\x", "/etc/passwd", "", "a" * 65):
            with self.assertRaises(KeyError, msg=key):
                self.blob.get("acme", key)


class BundleStoreContract:
    """A bundle is a set of files under relative paths, kept per company. put replaces the whole
    bundle at once: a reader sees the old files or the new ones, never a mix."""
    ID = "019ac8f0c4000000000000000000b001"
    FILES = {"manifest.json": b"{}", "original/a.txt": b"hello", "text.json": b"[]"}

    def make_bundles(self):
        raise NotImplementedError

    def setUp(self):
        self.bundles = self.make_bundles()

    def test_round_trip(self):
        self.bundles.put("acme", self.ID, self.FILES)
        self.assertEqual(self.bundles.get("acme", self.ID), self.FILES)
        self.assertEqual(self.bundles.list_ids("acme"), [self.ID])

    def test_put_replaces_the_whole_bundle(self):
        self.bundles.put("acme", self.ID, self.FILES)
        newer = {"manifest.json": b"{\"v\":2}", "card.json": b"{}"}
        self.bundles.put("acme", self.ID, newer)
        self.assertEqual(self.bundles.get("acme", self.ID), newer)

    def test_bytes_are_kept_exactly(self):
        files = {"manifest.json": RAW, "original/a b.bin": bytes(range(256))}
        self.bundles.put("acme", self.ID, files)
        self.assertEqual(self.bundles.get("acme", self.ID), files)

    def test_other_company_cannot_read(self):
        self.bundles.put("acme", self.ID, self.FILES)
        with self.assertRaises(KeyError):
            self.bundles.get("globex", self.ID)
        self.assertEqual(self.bundles.list_ids("globex"), [])

    def test_unknown_and_hostile_names_are_not_found(self):
        for company, bundle_id in (("acme", "0" * 32), ("acme", "../x"), ("acme", ""), ("acme", "A" * 32), ("../x", self.ID), ("", self.ID), ("a/b", self.ID)):
            with self.assertRaises(KeyError, msg=(company, bundle_id)):
                self.bundles.get(company, bundle_id)
        self.assertEqual(self.bundles.list_ids("../x"), [])

    def test_a_refused_put_leaves_nothing_behind(self):
        bad = ({"manifest.json": b"{}", "../x": b"1"}, {"manifest.json": b"{}", "/abs": b"1"}, {"manifest.json": b"{}", "a/../b": b"1"},
               {"manifest.json": b"{}", "a//b": b"1"}, {"manifest.json": b"{}", "": b"1"}, {"original/a.txt": b"1"}, {})
        for files in bad:
            with self.assertRaises(ValueError, msg=list(files)):
                self.bundles.put("acme", self.ID, files)
        for company, bundle_id in (("../x", self.ID), ("", self.ID), ("Acme", self.ID), ("acme", "../x"), ("acme", "short")):
            with self.assertRaises(ValueError, msg=(company, bundle_id)):
                self.bundles.put(company, bundle_id, self.FILES)
        self.assertEqual(self.bundles.list_ids("acme"), [])

    def test_a_refused_replacement_keeps_the_old_bundle(self):
        self.bundles.put("acme", self.ID, self.FILES)
        with self.assertRaises(ValueError):
            self.bundles.put("acme", self.ID, {"manifest.json": b"{}", "../x": b"1"})
        self.assertEqual(self.bundles.get("acme", self.ID), self.FILES)

    def test_list_ids_is_sorted_and_per_company(self):
        ids = ["019ac8f0c4000000000000000000b003", "019ac8f0c4000000000000000000b001", "019ac8f0c4000000000000000000b002"]
        for i in ids:
            self.bundles.put("acme", i, self.FILES)
        self.bundles.put("globex", "019ac8f0c4000000000000000000b009", self.FILES)
        self.assertEqual(self.bundles.list_ids("acme"), sorted(ids))


class ExtractorContract:
    def make_extractor(self):
        raise NotImplementedError

    def setUp(self):
        self.extractor = self.make_extractor()

    def test_returns_pairs_of_text_and_is_deterministic(self):
        data = b"Invoice: 42\nTotal: 9.50\n"
        first = self.extractor.extract("a.txt", "text/plain", data)
        self.assertEqual(first, self.extractor.extract("a.txt", "text/plain", data))
        for pair in first:
            self.assertEqual(len(pair), 2)
            self.assertTrue(all(isinstance(p, str) for p in pair))

    def test_empty_and_binary_input_do_not_crash(self):
        self.assertEqual(self.extractor.extract("a.txt", "text/plain", b""), [])
        self.assertIsInstance(self.extractor.extract("a.bin", "application/octet-stream", RAW), list)


class MailInContract:
    """Needs self.mail and self.deliver(raw, sender, recipient, verdict), which returns the exact
    bytes the source will hand out (a source may add its own headers, as SES does)."""

    def deliver(self, raw=RAW, sender="s@x.test", recipient="acme@in.test", verdict="pass"):
        raise NotImplementedError

    def test_empty_queue(self):
        self.assertEqual(self.mail.poll(10), [])

    def test_poll_fetch_returns_exact_bytes_and_fields(self):
        stored = self.deliver(RAW, "s@x.test", "acme@in.test", "pass")
        got = self.mail.poll(10)
        self.assertEqual(len(got), 1)
        m = got[0]
        self.assertEqual((m.sender, m.recipient, m.verdict), ("s@x.test", "acme@in.test", "pass"))
        self.assertEqual(self.mail.fetch(m), stored)
        self.assertEqual(m.size, len(stored))

    def test_in_flight_messages_are_not_delivered_twice(self):
        self.deliver()
        self.assertEqual(len(self.mail.poll(10)), 1)
        self.assertEqual(self.mail.poll(10), [])

    def test_nack_makes_a_message_available_again(self):
        self.deliver()
        m = self.mail.poll(10)[0]
        self.mail.nack(m)
        self.assertEqual(len(self.mail.poll(10)), 1)

    def test_ack_removes_for_good(self):
        self.deliver()
        m = self.mail.poll(10)[0]
        self.mail.ack(m)
        self.assertEqual(self.mail.poll(10), [])

    def test_limit_is_respected(self):
        for _ in range(3):
            self.deliver()
        self.assertEqual(len(self.mail.poll(2)), 2)
        self.assertEqual(len(self.mail.poll(2)), 1)

    def test_verdict_is_always_normalised(self):
        for v in ("pass", "fail", "unknown"):
            self.deliver(verdict=v)
        self.assertEqual(sorted(m.verdict for m in self.mail.poll(10)), ["fail", "pass", "unknown"])


class JournalContract:
    """docs/ARCHITECTURE.md: append-only, gap-free, hash-chained, durable before append returns."""

    def make_journal(self):
        raise NotImplementedError

    def setUp(self):
        self.journal = self.make_journal()
        self.addCleanup(self.journal.close)

    def test_append_numbers_events_without_gaps_and_chains_them(self):
        a = self.journal.append("company.added", "c1", "cli", {"slug": "acme", "name": "Acme"})
        b = self.journal.append("job.created", "c1", "runner", {"job": "j1"})
        self.assertEqual((a["seq"], b["seq"]), (1, 2))
        self.assertEqual(a["prev"], "0" * 64)
        self.assertEqual(b["prev"], a["hash"])
        self.assertNotEqual(a["id"], b["id"])
        self.assertRegex(a["id"], r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
        self.assertRegex(a["at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$")

    def test_read_returns_events_in_order_from_a_point(self):
        for i in range(5):
            self.journal.append("job.event", "c1", "runner", {"i": i})
        self.assertEqual([e["seq"] for e in self.journal.read()], [1, 2, 3, 4, 5])
        self.assertEqual([e["data"]["i"] for e in self.journal.read(after=3)], [3, 4])
        self.assertEqual(self.journal.last()["seq"], 5)

    def test_data_round_trips_exactly(self):
        data = {"subject": "Invoice \u00e9\u4e2d \U0001f4c4", "n": 3, "ok": True, "none": None, "list": [1, "x"]}
        self.journal.append("job.created", "c1", "runner", data)
        self.assertEqual(next(self.journal.read())["data"], data)

    def test_an_empty_journal_has_no_last_event(self):
        self.assertIsNone(self.journal.last())
        self.assertEqual(list(self.journal.read()), [])

    def test_bad_events_are_refused_and_nothing_is_written(self):
        for bad_type in ("", "Job.Created", "job", "job.created; drop", "x" * 100):
            with self.assertRaises(ValueError, msg=bad_type):
                self.journal.append(bad_type, "c1", "runner", {})
        with self.assertRaises(ValueError):
            self.journal.append("job.created", "c1", "runner", {"x": float("nan")})
        with self.assertRaises(ValueError):
            self.journal.append("job.created", "c1", "", {})
        self.assertIsNone(self.journal.last())

    def test_writing_holds_the_lock_across_several_appends(self):
        with self.journal.writing():
            with self.journal.writing():
                a = self.journal.append("job.event", "c1", "runner", {})
            b = self.journal.append("job.event", "c1", "runner", {})
        self.assertEqual((a["seq"], b["seq"]), (1, 2))

    def test_a_written_journal_verifies(self):
        from smpldoc.domain.journal import verify
        for i in range(3):
            self.journal.append("job.event", "c1", "runner", {"i": i})
        self.assertEqual(verify(self.journal.read()), (True, 3, None, ""))


def read_values(store, company_id, job_id):
    """The values read from a job's documents or kept from an answer, without the ones smpldoc adds itself (its type, folder...)."""
    return [v for v in store.list_field_values(company_id, job_id) if not v.name.startswith("smpldoc.")]
