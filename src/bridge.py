"""Thread-safe bridge between GUI (main thread) and backend workers."""

from __future__ import annotations

import queue
from typing import Any


class Bridge:
    """Bidirectional queue bridge between GUI thread and worker threads.

    GUI → Worker: put requests via send_request(), workers read with poll_request().
    Worker → GUI: put responses via send_response(), GUI reads with poll_response().
    """

    def __init__(self, maxsize: int = 100) -> None:
        self._request_queue: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=maxsize)
        self._response_queue: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=maxsize)

    def send_request(self, request: dict[str, Any]) -> None:
        """GUI sends a request to a worker (non-blocking).

        Silently drops the request if the queue is full. This happens during
        shutdown or when the worker is temporarily blocked; raising would crash
        the GUI thread for what is effectively a transient back-pressure event.
        """
        try:
            self._request_queue.put_nowait(request)
        except queue.Full:
            pass

    def poll_request(self, timeout: float = 0.05) -> dict[str, Any] | None:
        """Worker polls for a new request. Returns None if queue is empty."""
        try:
            return self._request_queue.get(timeout=timeout)
        except queue.Empty:
            return None

    def send_response(self, response: dict[str, Any]) -> None:
        """Worker sends a response back to the GUI (non-blocking).

        Silently drops the response if the queue is full (shutdown/back-pressure).
        """
        try:
            self._response_queue.put_nowait(response)
        except queue.Full:
            pass

    def poll_response(self) -> dict[str, Any] | None:
        """GUI polls for a pending response. Returns None if queue is empty."""
        try:
            return self._response_queue.get_nowait()
        except queue.Empty:
            return None

    def drain_responses(self) -> list[dict[str, Any]]:
        """GUI drains all pending responses in one call."""
        results: list[dict[str, Any]] = []
        while True:
            item = self.poll_response()
            if item is None:
                break
            results.append(item)
        return results


# Global bridge instances (one per logical channel)
# Each window that needs async backend access gets its own bridge.
def make_bridge() -> Bridge:
    """Factory for creating a new Bridge instance."""
    return Bridge()
