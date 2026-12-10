import asyncio
from contextlib import AsyncExitStack
from dataclasses import dataclass
from itertools import chain, repeat

import pytest
from croniter import croniter
from freezegun import freeze_time

import aiomisc
from aiomisc import recurring
from aiomisc.cron import CronCallback
from aiomisc.service.cron import CronService
from aiomisc.service.periodic import PeriodicService

pytestmark = pytest.mark.catch_loop_exceptions


Trace = list[str | tuple[str, float]]


class IdleService(PeriodicService):
    async def callback(self):
        pass


def trace_sleeps(monkeypatch, trace: Trace):
    # Replace the recurring module's reference, not the shared asyncio module.
    class LocalAsyncio:
        def __getattr__(self, name):
            return getattr(asyncio, name)

        async def sleep(self, delay):
            trace.append(("sleep", delay))
            await asyncio.sleep(0)

    monkeypatch.setattr(recurring, "asyncio", LocalAsyncio())


def sequence(*steps):
    values = chain(steps, repeat(aiomisc.StrategyStop()))

    def strategy(callback):
        value = next(values)
        if isinstance(value, Exception):
            raise value
        return value

    return strategy


def async_strategy(func):
    async def strategy(callback):
        await asyncio.sleep(0)
        return func(callback)

    return strategy


@pytest.mark.parametrize(
    "wrap", [lambda f: f, async_strategy], ids=["sync", "async"]
)
async def test_periodic_transforms_initial_and_repeat_delays_on_each_start(
    event_loop, monkeypatch, wrap
):
    trace: Trace = []
    trace_sleeps(monkeypatch, trace)

    def transform(delay):
        trace.append(("jitter", delay))
        return delay + 5

    async def callback():
        trace.append("start")
        await asyncio.sleep(0)
        trace.append("finish")

    periodic = aiomisc.PeriodicCallback(callback)
    strategy = wrap(sequence(7, 7, aiomisc.StrategyStop(), 7, 7))
    for _ in range(2):
        periodic.start(
            10, event_loop, delay=3, jitter=transform, strategy=strategy
        )
        assert periodic._task is not None
        await asyncio.wait_for(periodic._task, timeout=2)

    assert trace == [
        entry
        for delay in (3, 7, 7) * 2
        for entry in (
            ("jitter", delay),
            ("sleep", delay + 5),
            "start",
            "finish",
        )
    ]


async def test_skip_and_stop_bypass_jitter(event_loop, monkeypatch):
    trace: Trace = []
    trace_sleeps(monkeypatch, trace)
    cb = aiomisc.RecurringCallback(trace.append, "callback")

    def transform(delay):
        trace.append(("jitter", delay))
        return delay - 5

    await cb.start(
        sequence(aiomisc.StrategySkip(0), 7), event_loop, jitter=transform
    )

    assert trace == [("sleep", 0), ("jitter", 7), ("sleep", 2), "callback"]


@pytest.mark.parametrize(
    ("result", "expected"), [(-1, [("sleep", 0), "callback"]), ("bad", [])]
)
async def test_recurring_validates_transformed_delay(
    event_loop, monkeypatch, result, expected
):
    trace: Trace = []
    trace_sleeps(monkeypatch, trace)
    cb = aiomisc.RecurringCallback(trace.append, "callback")

    await cb.start(sequence(4), event_loop, jitter=lambda delay: result)

    assert trace == expected


async def test_periodic_service_forwards_both_hooks(event_loop, monkeypatch):
    calls = []
    transform = abs
    strategy = sequence(7)

    def start(self, interval, *, loop, delay, jitter=None, strategy=None):
        calls.append((interval, loop, delay, jitter, strategy))

    monkeypatch.setattr(aiomisc.PeriodicCallback, "start", start)
    svc = IdleService(interval=10, delay=3, jitter=transform, strategy=strategy)
    svc.set_loop(event_loop)
    await svc.start()

    assert calls == [(10, event_loop, 3, transform, strategy)]


async def test_cron_service_forwards_registration_jitter(
    event_loop, monkeypatch
):
    calls = []

    def start(self, spec, *, loop, shield, suppress_exceptions, jitter=None):
        calls.append((spec, loop, shield, suppress_exceptions, jitter))

    monkeypatch.setattr(CronCallback, "start", start)
    svc = CronService()
    svc.set_loop(event_loop)

    @dataclass
    class OffsetJitter:
        offset: float

        def __call__(self, delay: float) -> float:
            return delay + self.offset

    jitter = OffsetJitter(2)
    svc.register(svc.start, "* * * * *", True, (ValueError,), jitter=jitter)
    await svc.start()

    assert calls == [("* * * * *", event_loop, True, (ValueError,), jitter)]


def test_early_cron_callback_advances_to_next_occurrence():
    with freeze_time("2024-01-01 12:00:00") as clock:
        schedule = croniter("* * * * *")
        cb = aiomisc.RecurringCallback(lambda: None)
        assert CronCallback.get_next(schedule, cb) == 60
        # A jitter of -5s fires at 12:00:55. Target 12:02 next, not 12:01 again.
        clock.tick(55)
        assert CronCallback.get_next(schedule, cb) == 65


async def test_cron_callback_transforms_scheduled_wait(event_loop, monkeypatch):
    trace: Trace = []
    trace_sleeps(monkeypatch, trace)
    next_delay = sequence(9)
    monkeypatch.setattr(
        CronCallback, "get_next", lambda *args: next_delay(args[-1])
    )
    cb = CronCallback(trace.append, "callback")
    cb.start("* * * * *", event_loop, jitter=lambda delay: delay - 5)
    assert cb._task is not None
    await cb._task

    assert trace == [("sleep", 4), "callback"]


async def test_periodic_service_without_hooks_calls_legacy_start(
    event_loop, monkeypatch
):
    calls = []

    def periodic_start(self, interval, *, loop, delay):
        calls.append((interval, loop, delay))

    monkeypatch.setattr(aiomisc.PeriodicCallback, "start", periodic_start)
    periodic = IdleService(interval=10, delay=3)
    periodic.set_loop(event_loop)
    await periodic.start()

    assert calls == [(10, event_loop, 3)]


@pytest.mark.parametrize(
    "name", ["RecurringCallbackStrategy", "JitterStrategy"]
)
def test_public_hook_alias(name):
    assert (name in aiomisc.__all__, getattr(aiomisc, name, None)) == (
        True,
        getattr(recurring, name),
    )


async def test_stop_cancels_pending_transformed_wait(event_loop):
    waiting = asyncio.Event()
    trace = []

    def transform(delay):
        trace.append(delay)
        waiting.set()
        return 3600

    periodic = aiomisc.PeriodicCallback(trace.append, "callback")
    periodic.start(10, event_loop, delay=3, jitter=transform)
    async with AsyncExitStack() as cleanup:
        cleanup.push_async_callback(periodic.stop, return_exceptions=True)
        await asyncio.wait_for(waiting.wait(), timeout=2)

    assert trace == [3]
