import asyncio
from contextlib import AsyncExitStack
from itertools import cycle
from typing import Any

import pytest

import aiomisc
import aiomisc.service.periodic
from aiomisc.service.periodic import PeriodicService

pytestmark = pytest.mark.catch_loop_exceptions


def test_str_representation():
    class FooPeriodicService(PeriodicService):
        async def callback(self) -> Any:
            pass

    svc = FooPeriodicService(interval=42, delay=4815162342)
    assert str(svc) == "FooPeriodicService(interval=42,delay=4815162342)"


def test_periodic(event_loop):
    counter = 0
    condition = asyncio.Condition()

    class CountPeriodicService(PeriodicService):
        async def callback(self):
            nonlocal counter
            nonlocal condition

            async with condition:
                counter += 1
                condition.notify_all()

    svc = CountPeriodicService(interval=0.1)

    async def assert_counter():
        nonlocal counter, svc

        counter = 0

        for i in (5, 10):
            async with condition:
                await asyncio.wait_for(
                    condition.wait_for(lambda: counter >= i), timeout=10
                )
            assert counter == i

    with aiomisc.entrypoint(svc, loop=event_loop) as loop:
        loop.run_until_complete(asyncio.wait_for(assert_counter(), timeout=10))


def test_delay(event_loop):
    counter = 0
    condition = asyncio.Condition()

    class CountPeriodicService(PeriodicService):
        async def callback(self):
            nonlocal counter

            async with condition:
                counter += 1
                condition.notify_all()

    svc = CountPeriodicService(interval=0.1, delay=0.5)

    async def assert_counter():
        nonlocal counter, svc

        counter = 0
        await asyncio.sleep(0.25)
        assert not counter

        async with condition:
            await asyncio.wait_for(
                condition.wait_for(lambda: counter == 5), timeout=5
            )

        await svc.stop(None)

    with aiomisc.entrypoint(svc, loop=event_loop) as loop:
        loop.run_until_complete(asyncio.wait_for(assert_counter(), timeout=10))


def test_stop_from_callback(event_loop):
    # Regression test for https://github.com/aiokitchen/aiomisc/issues/250
    class SelfStopping(PeriodicService):
        calls = 0

        async def callback(self) -> None:
            self.calls += 1
            if self.calls == 2:
                await self.stop()

    svc = SelfStopping(interval=0.05)

    with aiomisc.entrypoint(svc, loop=event_loop) as loop:
        loop.call_later(1.0, loop.stop)
        loop.run_forever()

    assert svc.calls == 2, "no callbacks must run after the service stopped"


@pytest.mark.parametrize(
    ("kwargs", "delays", "sample"),
    [
        pytest.param({}, (0, 30, 30), [], id="legacy-jitter-helper"),
        pytest.param(
            {"interval_jitter": 0, "delay": 7.5},
            (7.5, 30, 30),
            [],
            id="zero-jitter",
        ),
        pytest.param(
            {"interval_jitter": 0.1},
            (0, 28, 32),
            [(27, 33)],
            id="default-delay",
        ),
        pytest.param(
            {"interval_jitter": 0.1, "delay": 7.5},
            (7.5, 28, 32),
            [(27, 33)],
            id="explicit-delay",
        ),
        pytest.param({"jitter": 1}, (0, 30, 30), [], id="legacy-jitter-kwarg"),
    ],
)
@aiomisc.timeout(5)
async def test_jitter_waits_and_stop(
    event_loop, monkeypatch, kwargs, delays, sample
):
    timeline: list[float | str | tuple[float, float]] = []
    samples = cycle((28, 32))
    waits: asyncio.Queue[asyncio.Future[None]] = asyncio.Queue()
    yield_to_loop = asyncio.sleep

    def uniform(lower, upper):
        timeline.append((lower, upper))
        return next(samples)

    async def controlled_sleep(delay):
        timeline.append(delay)
        permit = event_loop.create_future()
        waits.put_nowait(permit)
        await permit

    class RecordingService(PeriodicService):
        # An application helper with this name must not affect the scheduler.
        def jitter(self) -> int:
            return 1

        async def callback(self):
            timeline.append("start")
            await yield_to_loop(0)
            timeline.append("finish")

    service = RecordingService(interval=30, **kwargs)
    service.set_loop(event_loop)

    with monkeypatch.context() as patch:
        patch.setattr(aiomisc.service.periodic, "uniform", uniform)
        patch.setattr(asyncio, "sleep", controlled_sleep)
        async with AsyncExitStack() as cleanup:
            await service.start()
            cleanup.push_async_callback(service.stop)
            # Run two callbacks; stop while the third is still waiting.
            (await waits.get()).set_result(None)
            (await waits.get()).set_result(None)
            pending_wait = await waits.get()

    first, second, third = delays
    callback_and_sample = ["start", "finish", *sample]
    assert (timeline, pending_wait.cancelled()) == (
        [first, *callback_and_sample, second, *callback_and_sample, third],
        True,
    )


@pytest.mark.parametrize(
    "interval_jitter", [-0.1, 1, 1.1, float("nan"), float("inf"), -float("inf")]
)
async def test_invalid_jitter_is_rejected_before_scheduling(
    event_loop, interval_jitter
):
    class IdleService(PeriodicService):
        async def callback(self):
            pass

    service = IdleService(interval=30, interval_jitter=interval_jitter)
    service.set_loop(event_loop)
    original_tasks = asyncio.all_tasks(event_loop)

    async def cancel_new_tasks():
        await aiomisc.cancel_tasks(
            asyncio.all_tasks(event_loop) - original_tasks
        )

    async with AsyncExitStack() as cleanup:
        cleanup.push_async_callback(cancel_new_tasks)
        with pytest.raises(ValueError):
            await service.start()
        assert asyncio.all_tasks(event_loop) == original_tasks
