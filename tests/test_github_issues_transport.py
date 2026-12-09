import io
import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from rdplatform import github_issues
from rdplatform.domain import PlatformError


class GithubIssuesTransportTests(unittest.TestCase):
    transport = github_issues
    source = {"workspace": "lab", "project": "P-ABCD1234", "repository": "demo/orders", "token_env": "ISSUES_TOKEN"}
    api_issue = "https://api.github.com/repos/demo/orders/issues/17"
    marker = "lab:orders:17"
    body = "状态：已进入需求核对\n需求：REQ-ABCD1234"
    timestamp = "2026-12-10T02:12:00Z"

    def setUp(self):
        patcher = patch.dict("os.environ", {"ISSUES_TOKEN": "fixture"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def issue(self, **overrides):
        return {"id": 1234, "number": 17, "url": self.api_issue,
                "repository_url": self.api_issue.removesuffix("/issues/17"),
                "html_url": "https://github.com/demo/orders/issues/17", "title": "库存核对",
                "body": "门店取消时保留有效权益。", "state": "open", "updated_at": self.timestamp, **overrides}

    def comment(self, author=42, *, identifier=281, body=None):
        return {"id": identifier, "issue_url": self.api_issue, "user": {"id": author},
                "body": body if body is not None else f"旧状态\n\n<!-- rdplatform-github-issue:{self.marker} -->",
                "updated_at": self.timestamp}

    def test_configuration_and_fingerprint_do_not_depend_on_secret_values(self):
        setting = "AI_RD_GITHUB_ISSUE_SOURCES_JSON"
        with patch.dict("os.environ", {setting: json.dumps({"incoming": self.source}), "ISSUES_TOKEN": "old"}):
            self.assertEqual(self.transport.configured_sources(), {"incoming": self.source})
            previous = self.transport.source_fingerprint(self.source)
            with patch.dict("os.environ", {"ISSUES_TOKEN": "rotated"}):
                self.assertEqual(self.transport.source_fingerprint(self.source), previous)
        with patch.dict("os.environ", {setting: json.dumps({"incoming": self.source | {"api_url": "https://else.invalid"}})}):
            with self.assertRaises(ValueError):
                self.transport.configured_sources()

    def test_issue_revision_tracks_business_content_without_timestamp_noise(self):
        with patch.object(self.transport, "_request", side_effect=[
            self.issue(), self.issue(updated_at="2026-12-10T02:18:00Z"), self.issue(state="closed"),
        ]) as request:
            first, touched, changed = [self.transport.fetch(self.source, 17) for _ in range(3)]
        self.assertEqual((first["repository"], first["number"], first["id"]), ("demo/orders", 17, 1234))
        self.assertEqual(first["revision"], touched["revision"])
        self.assertNotEqual(first["revision"], changed["revision"])
        self.assertEqual(first["url"], "https://github.com/demo/orders/issues/17")
        self.assertEqual(request.call_args.args[1], "/repos/demo/orders/issues/17")

    def test_issue_identity_and_pull_requests_are_rejected(self):
        rows = (
            self.issue(number=18), self.issue(id=True), self.issue(pull_request={}),
            self.issue(repository_url="https://api.github.com/repos/demo/unrelated"),
            self.issue(url="https://api.github.com/repos/demo/unrelated/issues/17"),
            self.issue(html_url="https://else.invalid/demo/orders/issues/17"),
        )
        for row in rows:
            with self.subTest(row=row), patch.object(self.transport, "_request", return_value=row), self.assertRaises(PlatformError):
                self.transport.fetch(self.source, 17)

    def stub(self, comments, write=None, *, latest=None):
        def request(source, path, *, method="GET", query=None, payload=None, credential=None):
            if method != "GET":
                if write:
                    return write(method, path, payload)
                self.fail("status operation unexpectedly writes to GitHub")
            if path == "/user":
                return {"id": 42}
            if path == "/repos/demo/orders/issues/17/comments":
                return comments
            self.assertEqual(path, "/repos/demo/orders/issues/17")
            return latest or self.issue()
        return patch.object(self.transport, "_request", side_effect=request)

    def fetched(self):
        with patch.object(self.transport, "_request", return_value=self.issue()):
            return self.transport.fetch(self.source, 17)

    def test_existing_owned_status_is_updated_once_then_retry_does_not_write(self):
        issue = self.fetched()
        writes = []
        comments = [self.comment()]

        def write(method, path, payload):
            writes.append((method, path, payload))
            comments[0] = self.comment(body=payload["body"])
            return comments[0]

        with self.stub(comments, write):
            updated = self.transport.upsert_status(self.source, issue, self.marker, self.body)
            retry = self.transport.upsert_status(self.source, issue, self.marker, self.body)
        written, = writes
        self.assertEqual(written, ("PATCH", "/repos/demo/orders/issues/comments/281",
                                   {"body": self.body + f"\n\n<!-- rdplatform-github-issue:{self.marker} -->"}))
        self.assertEqual((updated["id"], updated["author"], updated["changed"]), (281, 42, True))
        self.assertEqual((retry["id"], retry["author"], retry["changed"]), (281, 42, False))

    def test_status_comment_create_can_be_recovered_after_a_lost_response(self):
        issue = self.fetched()
        comments = []

        def write(method, path, payload):
            self.assertEqual((method, path), ("POST", "/repos/demo/orders/issues/17/comments"))
            comments.append(self.comment(body=payload["body"]))
            raise PlatformError("fixture: response lost", 502)

        with self.stub(comments, write):
            with self.assertRaises(PlatformError):
                self.transport.upsert_status(self.source, issue, self.marker, self.body)
        with self.stub(comments):
            retry = self.transport.upsert_status(self.source, issue, self.marker, self.body)
        self.assertEqual((retry["id"], retry["author"], retry["changed"]), (281, 42, False))

    def test_foreign_or_duplicate_marker_never_triggers_a_write(self):
        issue = self.fetched()
        inline = self.comment(body=f"Example: <!-- rdplatform-github-issue:{self.marker} -->")
        for comments in ([self.comment(111)], [self.comment(), self.comment(identifier=282)], [inline]):
            with self.subTest(comments=comments), self.stub(comments), self.assertRaises(PlatformError):
                self.transport.upsert_status(self.source, issue, self.marker, self.body)

    def test_replaced_or_edited_issue_never_triggers_a_write(self):
        issue = self.fetched()
        for current in (self.issue(id=1235), self.issue(body="取消规则已调整。")):
            with self.subTest(current=current), self.stub([], latest=current), self.assertRaises(PlatformError) as failure:
                self.transport.upsert_status(self.source, issue, self.marker, self.body)
            self.assertEqual(failure.exception.status, 409)

    def test_prepared_status_rechecks_source_and_credential_before_any_send(self):
        issue = self.fetched()
        with self.stub([]):
            prepared = self.transport.prepare_status(self.source, issue, self.marker, self.body)
        with patch.object(self.transport, "_request") as request:
            with self.assertRaises(PlatformError):
                self.transport.send_status(self.source | {"project": "P-DIFFERENT"}, prepared)
            with patch.dict("os.environ", {"ISSUES_TOKEN": "switched"}), self.assertRaises(PlatformError):
                self.transport.send_status(self.source, prepared)
            request.assert_not_called()

    def test_prepared_send_avoids_all_reads_and_does_not_write_an_exact_match(self):
        issue = self.fetched()
        existing = self.comment(body=self.body + f"\n\n<!-- rdplatform-github-issue:{self.marker} -->")
        with self.stub([existing]):
            unchanged = self.transport.prepare_status(self.source, issue, self.marker, self.body)
        with patch.object(self.transport, "_request") as request:
            result = self.transport.send_status(self.source, unchanged)
            request.assert_not_called()
        self.assertFalse(result["changed"])
        with self.stub([]):
            new = self.transport.prepare_status(self.source, issue, self.marker, self.body)
        with patch.object(self.transport, "_request", return_value=existing) as request:
            result = self.transport.send_status(self.source, new)
        request.assert_called_once_with(self.source, "/repos/demo/orders/issues/17/comments", method="POST",
                                        payload={"body": existing["body"]}, credential="fixture")
        self.assertTrue(result["changed"])

    def test_incomplete_comment_scan_never_assumes_marker_is_absent(self):
        issue = self.fetched()
        comments = [self.comment(identifier=281, body="unrelated"), self.comment(identifier=282, body="another note")]
        with (patch.object(self.transport, "COMMENTS_PER_PAGE", 2), patch.object(self.transport, "MAX_COMMENT_PAGES", 2),
              self.stub(comments) as request, self.assertRaises(PlatformError)):
            self.transport.upsert_status(self.source, issue, self.marker, self.body)
        pages = [call.kwargs["query"]["page"] for call in request.call_args_list if "query" in call.kwargs]
        self.assertEqual(pages, [1, 2])

    def test_official_origin_and_no_redirect_on_authenticated_request(self):
        error = HTTPError(self.api_issue, 302, "Moved", {"Location": "https://else.invalid/"}, io.BytesIO(b""))
        with (patch.dict("os.environ", {"ISSUES_TOKEN": "fixture"}),
              patch.object(self.transport, "build_opener") as opener):
            opener.return_value.open.side_effect = error
            with self.assertRaises(PlatformError):
                self.transport.fetch(self.source, 17)
        self.assertEqual(opener.call_args.args, (self.transport.NoRedirect,))
        request, = opener.return_value.open.call_args.args
        self.assertEqual(request.full_url, self.api_issue)
        self.assertEqual(request.get_header("Authorization"), "Bearer fixture")
        self.assertEqual(opener.return_value.open.call_count, 1)

    def test_oversized_response_is_rejected_at_the_transport_boundary(self):
        raw = io.BytesIO(b" " * 33)
        raw.headers = {}
        with (patch.dict("os.environ", {"ISSUES_TOKEN": "fixture"}),
              patch.object(self.transport, "MAX_RESPONSE_BYTES", 32),
              patch.object(self.transport, "build_opener") as opener, self.assertRaises(PlatformError)):
            opener.return_value.open.return_value = raw
            self.transport.fetch(self.source, 17)


if __name__ == "__main__":
    unittest.main()
