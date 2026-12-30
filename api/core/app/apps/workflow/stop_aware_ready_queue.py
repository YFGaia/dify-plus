"""Ready-queue wrapper that honors stop before the next node is scheduled."""

from __future__ import annotations

import logging
from collections.abc import Callable
from queue import Empty
from typing import final

from core.app.apps.execution_coordinator import is_app_task_stop_flag_set
from graphon.engine.ready_queue import ReadyTask
from graphon.runtime import RuntimeState
from graphon.runtime.execution import GraphExecution
from graphon.runtime.ready_queue import ReadyQueue

logger = logging.getLogger(__name__)


@final
class StopAwareReadyQueue:
    """Reject newly ready nodes once the run has been stopped.

    Graph execution still enqueues successors after abort. Drop those puts so
    later nodes do not start; the in-flight node can finish.
    """

    def __init__(
        self,
        inner: ReadyQueue,
        *,
        task_id: str,
        graph_execution: GraphExecution,
        check_access: Callable[[], bool] | None = None,
    ) -> None:
        self._inner = inner
        self._task_id = task_id
        self._graph_execution = graph_execution
        self._check_access = check_access

    def _should_reject(self) -> bool:
        return self._graph_execution.aborted or is_app_task_stop_flag_set(self._task_id)

    def put(self, item: ReadyTask) -> None:
        if self._should_reject():
            return
        self._inner.put(item)

    def get(self, timeout: float | None = None) -> ReadyTask:
        """Check acquired work only. A rejected task must never reach the worker's node invocation."""
        task = self._inner.get(timeout=timeout)
        if self._check_access is None:
            return task
        # Graphon logs and suppresses layer exceptions. Stop the execution here,
        # before handing even an already queued branch or container resume to a worker.
        if not self._graph_execution.aborted:
            try:
                if self._check_access():
                    return task
            except Exception as error:
                logger.warning("Workflow authorization failed: %s", type(error).__name__)
            self._graph_execution.abort("Application access denied.")
        self._inner.task_done()
        raise Empty

    def task_done(self) -> None:
        self._inner.task_done()

    def qsize(self) -> int:
        return self._inner.qsize()

    def take_all(self) -> list[ReadyTask]:
        return self._inner.take_all()

    def dumps(self) -> str:
        return self._inner.dumps()

    def loads(self, data: str) -> None:
        self._inner.loads(data)


def attach_stop_aware_ready_queue(
    graph_runtime_state: RuntimeState, *, task_id: str, check_access: Callable[[], bool] | None = None
) -> None:
    """Install stop-aware enqueue policy on an existing runtime state."""
    current = graph_runtime_state.ready_queue
    if isinstance(current, StopAwareReadyQueue):
        if check_access is not None:
            current._check_access = check_access
        return
    graph_runtime_state._ready_queue = StopAwareReadyQueue(
        current,
        task_id=task_id,
        graph_execution=graph_runtime_state.graph_execution,
        check_access=check_access,
    )
