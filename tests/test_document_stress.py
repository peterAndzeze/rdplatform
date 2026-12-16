"""Real concurrent SQLite saves with simulated members and a disposable workspace."""
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

from rdplatform import maintenance
from rdplatform.domain import Actor, PlatformError, REPOS
from rdplatform.platform import Platform


class ConcurrentEdits(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.platform = Platform(directory.name, tracked_repos={})
        self.users = [Actor(f"参与者{i}", "store-demo", "editor" if i else "owner", f"member-{i}")
                      for i in range(8)]
        maintenance.register_bootstrap(self.platform.store, self.users)
        for actor in self.users[1:]:
            self.platform.apply(self.users[0], "set_access_grant", dict(
                project="P-01", kind="member", subject=actor.identity, repos=list(REPOS)))
        self.doc = self.platform.apply(self.users[0], "save_document", dict(
            project="P-01", title="并发编辑", expected_version=0, blocks=[
                dict(type="paragraph", text="开始"),
                dict(type="table", text="", rows=[["事项", "结果"], ["交付", "待定"]]),
            ]))

    def read(self, actor, **options):
        return self.platform.apply(actor, "get_document", dict(document=self.doc["id"], **options))

    def draft(self, actor):
        base = self.read(actor)
        return dict(document=base["id"], project=base["project"], title=base["title"], coedit=True,
                    expected_version=base["version"], edit_token=base["edit_token"], mutation_id=str(uuid4()),
                    blocks=base["blocks"], block_ids=base["block_ids"])

    def race(self, jobs):
        start = Barrier(len(jobs), timeout=10)

        def save(job):
            actor, draft = job
            start.wait()
            try:
                return self.platform.apply(actor, "save_document", draft)
            except PlatformError as error:
                if error.status != 409:
                    raise
                return None

        with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
            return list(pool.map(save, jobs))

    def test_same_paragraph_simultaneous_insert_and_duplicate_retry(self):
        # All participants append to the same gap. The simulated client retries
        # each pending operation before it has received the first response.
        history = [self.doc["blocks"][0]["text"]]
        for turn in range(4):
            suffix = {user.identity: f"【{turn}·{user.name}🧾】" for user in self.users}
            jobs = [(user, self.draft(user)) for user in self.users]
            for user, draft in jobs:
                self.assertEqual(draft["expected_version"], len(history))
                draft["blocks"][0]["text"] += suffix[user.identity]
            replies = self.race(jobs + jobs)
            self.assertNotIn(None, replies)
            for (user, _), first, retry in zip(jobs, replies, replies[len(jobs):]):
                self.assertEqual(first["author_id"], user.identity)
                self.assertEqual(first["version"], retry["version"])
                self.assertEqual(first["blocks"], retry["blocks"])
                self.assertNotEqual(bool(first.get("replayed")), bool(retry.get("replayed")))
            for item in sorted(replies[:len(jobs)], key=lambda row: row["version"]):
                history.append(history[-1] + suffix[item["author_id"]])
                self.assertEqual(item["version"], len(history))
                self.assertEqual(item["blocks"][0]["text"], history[-1])
        for actor in self.users:
            head = self.read(actor)
            self.assertEqual((head["version"], head["blocks"][0]["text"]), (len(history), history[-1]))
        for version, expected in enumerate(history, 1):
            saved = self.read(self.users[0], version=version)
            self.assertEqual(saved["blocks"][0]["text"], expected)
            self.assertEqual(saved["block_ids"], self.doc["block_ids"])

    def test_same_cell_conflict_is_atomic(self):
        jobs = [(user, self.draft(user)) for user in self.users]
        for user, draft in jobs:
            draft["blocks"][0]["text"] += user.identity
            draft["blocks"][1]["rows"][1][1] = user.name
        replies = self.race(jobs)
        self.assertEqual(replies.count(None), len(jobs) - 1)
        winner = next(i for i, reply in enumerate(replies) if reply)
        head = self.read(self.users[0])
        self.assertEqual(head["version"], 2)
        self.assertEqual(head["author_id"], self.users[winner].identity)
        # The losing submissions cannot partially change the shared paragraph.
        self.assertEqual(head["blocks"], jobs[winner][1]["blocks"])
        self.assertEqual(self.read(self.users[0], version=1)["blocks"], self.doc["blocks"])
