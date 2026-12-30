from __future__ import annotations

from queue import Empty
from unittest.mock import Mock

import pytest

from core.app.apps.workflow.stop_aware_ready_queue import (
    StopAwareReadyQueue,
    attach_stop_aware_ready_queue,
)
from graphon.engine.ready_queue import StartTask
from graphon.runtime import RuntimeState, VariablePool
from graphon.runtime.execution import GraphExecution


def _start_task(node_id: str = "next-node") -> StartTask:
    return StartTask(frame_id="root", node_id=node_id)


def _graph_execution(*, aborted: bool = False) -> GraphExecution:
    return GraphExecution(workflow_id="workflow-1", aborted=aborted)


def test_attach_stop_aware_ready_queue_wraps_once() -> None:
    inner = Mock()
    runtime_state = RuntimeState(
        variable_pool=VariablePool(),
        start_at=0,
        ready_queue=inner,
        graph_execution=_graph_execution(),
    )

    attach_stop_aware_ready_queue(runtime_state, task_id="task-1")
    first = runtime_state.ready_queue
    attach_stop_aware_ready_queue(runtime_state, task_id="task-1")

    assert isinstance(first, StopAwareReadyQueue)
    assert runtime_state.ready_queue is first


@pytest.mark.parametrize("denial", [False, RuntimeError("sensitive cause")])
def test_authorize_real_work_only_and_discard_enqueued_branches_on_denial(denial: bool | RuntimeError) -> None:
    execution = _graph_execution()
    state = RuntimeState(variable_pool=VariablePool(), start_at=0, graph_execution=execution)
    inner = state.ready_queue
    check = Mock(side_effect=[True, denial])
    attach_stop_aware_ready_queue(state, task_id="task-1", check_access=check)
    queue = state.ready_queue
    with pytest.raises(Empty):
        queue.get(timeout=0)
    check.assert_not_called()

    for node_id in ("first", "second", "third"):
        inner.put(_start_task(node_id))
    assert queue.get(timeout=0) == _start_task("first")
    queue.task_done()
    with pytest.raises(Empty):
        queue.get(timeout=0)
    assert execution.aborted
    assert str(execution.error) == "Aborted: Application access denied."
    with pytest.raises(Empty):
        queue.get(timeout=0)
    assert queue.qsize() == 0
    assert check.call_count == 2
