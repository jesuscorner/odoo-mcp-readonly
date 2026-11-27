"""In-memory stand-in for OdooReadClient; records every request."""


class FakeClient:
    def __init__(self, rows=None):
        self.calls = []
        self.rows = rows if rows is not None else [{"id": 1, "name": "Example"}]

    def search_read(self, model, domain, fields, limit, offset=0, order="id desc"):
        self.calls.append(("search_read", model, domain, fields, limit, offset, order))
        return self.rows[:limit]

    def read(self, model, ids, fields):
        self.calls.append(("read", model, ids, fields))
        return self.rows[: len(ids)]
