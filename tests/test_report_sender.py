import report_sender


class FakeResp:
    def __init__(self, status, data=None):
        self.status_code = status
        self._data = data
        self.text = ""

    def json(self):
        return self._data


def test_upsert_updates_existing_issue(monkeypatch):
    calls = []

    def fake_get(url, **kw):
        calls.append(("GET", url))
        return FakeResp(200, [
            {"number": 3, "title": "SEO Audit: https://a.com/", "pull_request": {}, "html_url": "pr"},
            {"number": 7, "title": "SEO Audit: https://a.com/", "html_url": "https://gh/issues/7"},
        ])

    def fake_post(url, **kw):
        calls.append(("POST", url))
        return FakeResp(201, {})

    def fake_patch(url, **kw):
        calls.append(("PATCH", url, kw["json"]["body"]))
        return FakeResp(200, {})

    monkeypatch.setattr(report_sender.requests, "get", fake_get)
    monkeypatch.setattr(report_sender.requests, "post", fake_post)
    monkeypatch.setattr(report_sender.requests, "patch", fake_patch)

    url = report_sender.upsert_github_issue("SEO Audit: https://a.com/", "body", "tok", "o/r", comment_md="delta")
    assert url == "https://gh/issues/7"
    assert ("PATCH", "https://api.github.com/repos/o/r/issues/7", "body") in calls
    assert ("POST", "https://api.github.com/repos/o/r/issues/7/comments") in calls
    assert ("POST", "https://api.github.com/repos/o/r/issues") not in calls


def test_upsert_creates_when_missing(monkeypatch):
    created = {}

    monkeypatch.setattr(report_sender.requests, "get", lambda url, **kw: FakeResp(200, []))

    def fake_post(url, **kw):
        if url.endswith("/issues"):
            created.update(kw["json"])
            return FakeResp(201, {"html_url": "https://gh/issues/1"})
        return FakeResp(422, {})

    monkeypatch.setattr(report_sender.requests, "post", fake_post)
    assert report_sender.upsert_github_issue("T", "x" * 70000, "tok", "o/r") == "https://gh/issues/1"
    assert created["labels"] == ["seo-audit"]
    assert len(created["body"]) <= report_sender.MAX_ISSUE_BODY


def test_upsert_noop_without_token():
    assert report_sender.upsert_github_issue("T", "b", "", "o/r") is None
