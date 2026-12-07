"""The store's smaller doors: a session that comes back keeps its number, a number is
looked up without being given, and recent events are read for one project. Each store
lives in the test's own temporary folder."""

from claude_voice.store import Store


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_a_session_that_comes_back_before_its_number_rests_keeps_it(tmp_path):
    clock = Clock()
    store = Store(tmp_path / "bridge.db", clock=clock)
    assert store.number_sessions(["a", "b"]) == {"a": 1, "b": 2}
    assert store.number_sessions(["b"]) == {"b": 2}
    assert store.number_sessions_peek("a") is None
    clock.now += 60
    assert store.number_sessions(["a", "b", "c"]) == {"a": 1, "b": 2, "c": 3}
    assert store.number_sessions_peek("a") == 1 and store.session_by_number(1) == "a"


def test_a_number_is_only_looked_up_never_given_by_a_peek(tmp_path):
    store = Store(tmp_path / "bridge.db")
    assert store.number_sessions_peek("a") is None
    store.number_sessions(["a"])
    assert store.number_sessions_peek("a") == 1
    assert store.number_sessions_peek("b") is None
    assert store.number_sessions(["a", "b"]) == {"a": 1, "b": 2}


def test_recent_events_can_be_read_for_one_project(tmp_path):
    clock = Clock()
    store = Store(tmp_path / "bridge.db", clock=clock)
    billing = store.create_session("/work/billing", "fix")
    export = store.create_session("/work/export", "report")
    store.add_event(billing["id"], "said", {"text": "old"})
    clock.now += 10
    store.add_event(billing["id"], "said", {"text": "one"})
    store.add_event(export["id"], "said", {"text": "two"})
    store.add_event(billing["id"], "said", {"text": "three"})
    events = store.recent_events(since=1005.0, project_path="/work/billing")
    assert [(e["payload"]["text"], e["label"]) for e in events] == [("one", "fix"), ("three", "fix")]
    assert [e["payload"]["text"] for e in store.recent_events(since=1005.0)] == ["one", "two", "three"]
