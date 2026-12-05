import pytest

from lgagent.events import TASK_DELTA, TASK_LIFECYCLE, task_event


def test_task_event_carries_the_event_name_and_the_subagent_id():
    assert task_event(TASK_DELTA, "t1", text="hi") == {"event": "task.delta", "id": "t1", "text": "hi"}


@pytest.mark.parametrize("event", ["task.started", "task.finished", "task.failed", "task.stopped"])
def test_lifecycle_events_are_the_ones_shown_by_default(event):
    assert event in TASK_LIFECYCLE
