"""Route failed background workers to the app instead of crashing it."""

from __future__ import annotations

from textual.worker import Worker, WorkerState


class WorkerErrorMixin:
    """Mix into any widget/screen that starts ``@work(exit_on_error=False)`` workers.

    Worker.StateChanged does not bubble, so each widget owning workers must
    forward failures to the app itself.
    """

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        if event.state == WorkerState.ERROR:
            report = getattr(self.app, "report_worker_error", None)  # type: ignore[attr-defined]
            if report:
                report(event.worker)
