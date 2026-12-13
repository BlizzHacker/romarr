"""Shared HTTP fakes for offline download-client tests."""

from __future__ import annotations

import json

import requests


class Reply:
    """A canned response, in the shapes `requests` hands back."""

    def __init__(self, body=None, *, status=200, text=None, content=b"", headers=None):
        self._body = body
        self.status_code = status
        self.headers = headers or {}
        self.content = content
        self.text = ("" if body is None else json.dumps(body)) if text is None else text

    def json(self):
        if self._body is None:
            raise ValueError("not json")
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(response=self)

    def iter_content(self, chunk_size=None):
        yield self.content

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class Router:
    """A session that answers from one function and remembers every call."""

    def __init__(self, handler, *, default_url: str | None = None):
        self._handler = handler
        self._default_url = default_url
        self.calls = []

    def _do(self, method, url, **kw):
        self.calls.append({"method": method, "url": url, **kw})
        return self._handler(method, url, kw) or Reply({})

    def get(self, url, **kw):
        return self._do("get", url, **kw)

    def post(self, url, **kw):
        return self._do("post", url, **kw)

    def to(self, suffix):
        return [c for c in self.calls if c["url"].endswith(suffix)]

    def actions(self):
        return [(c.get("params") or {}).get("action") for c in self.calls
                if self._default_url is None or c["url"] == self._default_url]
