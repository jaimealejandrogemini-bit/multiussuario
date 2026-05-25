"""Tests for the Bridge communication class."""

import threading
import time

from src.bridge import Bridge, make_bridge


def test_make_bridge_returns_bridge():
    b = make_bridge()
    assert isinstance(b, Bridge)


def test_send_and_poll_request():
    b = make_bridge()
    b.send_request({"action": "ping"})
    req = b.poll_request(timeout=0.1)
    assert req == {"action": "ping"}


def test_send_and_poll_response():
    b = make_bridge()
    b.send_response({"action": "pong", "value": 42})
    resp = b.poll_response()
    assert resp == {"action": "pong", "value": 42}


def test_poll_request_returns_none_on_empty():
    b = make_bridge()
    req = b.poll_request(timeout=0.05)
    assert req is None


def test_poll_response_returns_none_on_empty():
    b = make_bridge()
    resp = b.poll_response()
    assert resp is None


def test_drain_responses_empty():
    b = make_bridge()
    results = list(b.drain_responses())
    assert results == []


def test_drain_responses_multiple():
    b = make_bridge()
    b.send_response({"n": 1})
    b.send_response({"n": 2})
    b.send_response({"n": 3})
    results = list(b.drain_responses())
    assert results == [{"n": 1}, {"n": 2}, {"n": 3}]


def test_drain_responses_clears_queue():
    b = make_bridge()
    b.send_response({"n": 1})
    list(b.drain_responses())
    assert list(b.drain_responses()) == []


def test_request_fifo_order():
    b = make_bridge()
    for i in range(5):
        b.send_request({"seq": i})
    results = [b.poll_request(timeout=0.05) for _ in range(5)]
    assert [r["seq"] for r in results] == list(range(5))


def test_cross_thread_communication():
    b = make_bridge()

    def worker():
        req = b.poll_request(timeout=1.0)
        if req:
            b.send_response({"echo": req.get("msg")})

    t = threading.Thread(target=worker)
    t.start()
    time.sleep(0.05)
    b.send_request({"msg": "hello"})
    t.join(timeout=2)

    resp = b.poll_response()
    assert resp == {"echo": "hello"}


def test_independent_bridges_dont_interfere():
    b1 = make_bridge()
    b2 = make_bridge()
    b1.send_request({"for": "b1"})
    b2.send_request({"for": "b2"})
    assert b1.poll_request(timeout=0.05) == {"for": "b1"}
    assert b2.poll_request(timeout=0.05) == {"for": "b2"}
    assert b1.poll_request(timeout=0.05) is None
    assert b2.poll_request(timeout=0.05) is None
