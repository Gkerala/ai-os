"""Google API 클라이언트 흉내 (네트워크 없이 테스트). 실제 메일 데이터는 쓰지 않는다."""
from __future__ import annotations


class _Req:
    def __init__(self, fn):
        self.fn = fn

    def execute(self):
        return self.fn()


class HttpErr(Exception):
    def __init__(self, status):
        super().__init__(f"HTTP {status}")
        self.resp = type("R", (), {"status": status})()


def msg(i, thread=None, t=0, labels=("INBOX",), frm="보낸이 <a@example.com>", subject="제목", snippet="내용"):
    return {"id": i, "threadId": thread or f"t{i}", "internalDate": str(1_765_000_000_000 + t * 1000),
            "labelIds": list(labels), "snippet": snippet,
            "payload": {"headers": [{"name": "From", "value": frm}, {"name": "Subject", "value": subject}]}}


class FakeGmail:
    """messages: {id: msg}, history: [(history_id, [ids])], profile_history: 현재 historyId."""

    def __init__(self, messages=(), history=(), profile_history="100", history_gone=False, page=2):
        self.msgs = {m["id"]: m for m in messages}
        self.hist = list(history)
        self.profile_history = profile_history
        self.history_gone = history_gone
        self.page = page
        self.list_queries = []
        self.gets = []

    def users(self):
        return self

    # messages().list / get
    def messages(self):
        return _Messages(self)

    def history(self):
        return _History(self)

    def getProfile(self, userId):
        return _Req(lambda: {"historyId": self.profile_history, "emailAddress": "me@example.com"})


class _Messages:
    def __init__(self, g):
        self.g = g

    def list(self, userId, q=None, pageToken=None, maxResults=None):
        self.g.list_queries.append(q)
        ids = sorted(self.g.msgs)
        start = int(pageToken or 0)
        chunk = ids[start:start + self.g.page]
        nxt = start + self.g.page
        body = {"messages": [{"id": i} for i in chunk]}
        if nxt < len(ids):
            body["nextPageToken"] = str(nxt)
        return _Req(lambda: body)

    def get(self, userId, id, format=None, metadataHeaders=None):
        self.g.gets.append(id)

        def run():
            if id not in self.g.msgs:
                raise HttpErr(404)  # 실제 Gmail: 지워진 메일
            return self.g.msgs[id]
        return _Req(run)


class _History:
    def __init__(self, g):
        self.g = g

    def list(self, userId, startHistoryId, historyTypes=None, pageToken=None):
        def run():
            if self.g.history_gone:
                raise HttpErr(404)
            items = [(h, ids) for h, ids in self.g.hist if int(h) > int(startHistoryId)]
            start = int(pageToken or 0)
            chunk = items[start:start + 1]
            body = {"history": [{"messagesAdded": [{"message": {"id": i}} for i in ids]} for _, ids in chunk],
                    "historyId": self.g.profile_history}
            if start + 1 < len(items):
                body["nextPageToken"] = str(start + 1)
            return body
        return _Req(run)


class FakeCalendar:
    """calendars: {cal_id: (summary, [event dict])}"""

    def __init__(self, calendars):
        self.calendars = calendars
        self.queries = []

    def calendarList(self):
        outer = self

        class L:
            def list(self, pageToken=None):
                return _Req(lambda: {"items": [{"id": k, "summary": v[0], "selected": True}
                                               for k, v in outer.calendars.items()]})
        return L()

    def events(self):
        outer = self

        class E:
            def list(self, calendarId, timeMin, timeMax, singleEvents, orderBy, pageToken=None, maxResults=None):
                outer.queries.append((calendarId, timeMin, timeMax))
                return _Req(lambda: {"items": outer.calendars[calendarId][1]})
        return E()
