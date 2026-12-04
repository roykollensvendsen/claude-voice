"""#286 point 1, ported from kelno's fork (d1a3cdd): a step of the bridge's housekeeping that
fails is logged once, and again only when the failure changes or comes back after it worked."""

import asyncio
import logging

import pytest

from claude_voice.server import background_step, log_failure


def warnings(caplog):
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]


def fail(name, failures, error):
    with background_step(name, failures):
        raise error


def test_a_failed_background_step_is_logged_once_until_it_changes(caplog):
    failures = {}
    with caplog.at_level(logging.WARNING, logger="claude_voice"):
        fail("look", failures, OSError("disk gone"))
        fail("look", failures, OSError("disk gone"))
        assert warnings(caplog) == ["background step look failed: OSError: disk gone"]
        fail("look", failures, ValueError("bad row"))
        assert warnings(caplog)[-1] == "background step look failed: ValueError: bad row"
        assert len(warnings(caplog)) == 2


def test_a_background_step_that_failed_again_after_working_is_logged_again(caplog):
    failures = {}
    with caplog.at_level(logging.WARNING, logger="claude_voice"):
        fail("look", failures, OSError("disk gone"))
        with background_step("look", failures):
            pass
        assert failures == {}
        fail("look", failures, OSError("disk gone"))
    assert len(warnings(caplog)) == 2


def test_each_background_step_keeps_its_own_failure(caplog):
    failures = {}
    with caplog.at_level(logging.WARNING, logger="claude_voice"):
        fail("look", failures, OSError("disk gone"))
        fail("work board", failures, OSError("disk gone"))
    assert len(warnings(caplog)) == 2


def test_a_cancelled_background_step_is_not_swallowed():
    with pytest.raises(asyncio.CancelledError), background_step("look", {}):
        raise asyncio.CancelledError


async def test_a_background_task_that_fails_is_logged(caplog):
    async def broken():
        raise RuntimeError("reader would not start")

    async def fine():
        return None

    with caplog.at_level(logging.WARNING, logger="claude_voice"):
        for job in (broken, fine):
            task = asyncio.create_task(job())
            task.add_done_callback(log_failure("the reader warm-up"))
            await asyncio.wait([task])
            await asyncio.sleep(0)
    assert warnings(caplog) == ["the reader warm-up failed: RuntimeError: reader would not start"]
