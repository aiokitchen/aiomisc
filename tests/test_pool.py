import asyncio

import pytest

import aiomisc

pytestmark = pytest.mark.catch_loop_exceptions


async def test_base_class(event_loop: asyncio.AbstractEventLoop):
    with pytest.raises(TypeError):
        aiomisc.PoolBase()  # type: ignore


class SimplePool(aiomisc.PoolBase):
    async def _create_instance(self) -> asyncio.Future:
        assert self._loop is not None
        return self._loop.create_future()

    async def _destroy_instance(self, instance):
        if instance.done():
            return

        instance.set_result(True)

    async def _check_instance(self, instance):
        return not instance.done()


async def test_simple_pool_no_reuse_context_manager(event_loop):
    size = 5
    recycle = 1

    pool = SimplePool(maxsize=size, recycle=recycle)

    cm = pool.acquire()

    async with cm as future:
        assert not future.done()

    with pytest.raises(RuntimeError):
        async with cm:
            pass

    await pool.close()


async def test_simple_pool_recycle(event_loop):
    size = 5
    recycle = 1

    pool = SimplePool(maxsize=size, recycle=recycle)

    futures = []

    def on_fail(future):
        if future.done():
            return

        future.set_exception(TimeoutError)

    async def run():
        async with pool.acquire() as future:
            assert not future.done()
            futures.append(future)
            event_loop.call_later(5 * recycle, on_fail, future)

    await asyncio.gather(*[run() for _ in range(size)])
    assert len(pool) == size

    await asyncio.sleep(2 * recycle)

    async def run_blank():
        async with pool.acquire():
            pass

    await asyncio.gather(*[run_blank() for _ in range(size)])

    await asyncio.gather(*futures)
    await pool.close()


@pytest.mark.parametrize("stage", ["create", "check"])
@pytest.mark.parametrize("cancel", [False, True])
async def test_failed_acquire_wakes_waiter(event_loop, stage, cancel):
    started = asyncio.Event()
    resume = asyncio.Event()
    failed: list[asyncio.Future] = []

    async def fail_once():
        if not started.is_set():
            started.set()
            await resume.wait()
            raise ConnectionError

    class Pool(SimplePool):
        async def _create_instance(self):
            if stage == "create":
                await fail_once()
            return await super()._create_instance()

        async def _check_instance(self, instance):
            if stage == "check" and not started.is_set():
                failed.append(instance)
                await fail_once()
            return True

    pool = Pool(maxsize=1)

    async def borrow():
        async with pool.acquire() as instance:
            assert not instance.done()
            return instance

    first = event_loop.create_task(borrow())
    await started.wait()
    waiter = event_loop.create_task(borrow())
    await asyncio.sleep(0)
    try:
        assert not waiter.done()
        if cancel:
            first.cancel()
        else:
            resume.set()

        with pytest.raises(
            asyncio.CancelledError if cancel else ConnectionError
        ):
            await first
        replacement = await asyncio.wait_for(waiter, timeout=1)
        assert len(pool) == 1
        if failed:
            assert replacement is not failed[0]
            await asyncio.wait_for(failed[0], timeout=1)
    finally:
        first.cancel()
        waiter.cancel()
        await asyncio.gather(first, waiter, return_exceptions=True)
        await pool.close()


async def test_simple_pool_check_before(event_loop):
    size = 5
    pool = SimplePool(maxsize=size, recycle=None)

    futures = set()

    for _ in range(size * 2):
        async with pool.acquire() as future:
            assert not future.done()
            futures.add(future)
            future.set_result(True)

    assert len(futures) == size * 2

    await asyncio.wait_for(asyncio.gather(*futures), timeout=1)

    await pool.close()


async def test_simple_pool_check_after(event_loop):
    size = 5
    pool = SimplePool(maxsize=size, recycle=None)

    futures = set()

    for _ in range(size * 2):
        # Switch context
        await asyncio.sleep(0)

        async with pool.acquire() as future:
            assert not future.done()
            futures.add(future)
            event_loop.call_soon(future.set_result, True)

    assert len(futures) == size * 2
    await asyncio.gather(*futures)
    await pool.close()


async def test_simple_pool_parallel(event_loop):
    size = 5
    pool = SimplePool(maxsize=size, recycle=None)

    async def run():
        async with pool.acquire() as future:
            assert not future.done()

    tasks = [event_loop.create_task(run()) for _ in range(1000)]

    await asyncio.gather(*tasks)

    assert len(pool) == size
    await pool.close()


async def test_simple_pool_parallel_broken_instances(event_loop):
    size = 5
    pool = SimplePool(maxsize=size, recycle=None)

    async def run():
        async with pool.acquire() as future:
            assert not future.done()
            future.set_result(True)

    tasks = [event_loop.create_task(run()) for _ in range(1000)]

    await asyncio.gather(*tasks)

    assert len(pool) == size
    await pool.close()


@pytest.mark.parametrize("used", [False, True])
async def test_pool_close_rejects_acquisition(event_loop, used):
    pool = SimplePool(maxsize=1)
    checkout = pool.acquire()
    if used:
        async with pool.acquire() as instance:
            pass
    await pool.close()
    assert len(pool) == 0
    for context in (checkout, pool.acquire()):
        with pytest.raises(RuntimeError, match="closed"):
            async with context:
                pytest.fail("Acquired from a closed pool")


async def test_pool_close_wakes_waiters_and_ignores_late_return(event_loop):
    destroyed: list[asyncio.Future] = []

    class Pool(SimplePool):
        async def _destroy_instance(self, instance):
            destroyed.append(instance)

    pool = Pool(maxsize=1)

    async def borrow():
        async with pool.acquire():
            pytest.fail("Acquired a destroyed resource")

    async with pool.acquire() as instance:
        waiters = [event_loop.create_task(borrow()) for _ in range(3)]
        await asyncio.sleep(0)
        await pool.close()
        assert destroyed == [instance]
        for waiter in waiters:
            with pytest.raises(RuntimeError, match="closed"):
                await asyncio.wait_for(waiter, timeout=1)

    await pool.close()
    assert destroyed == [instance]


@pytest.mark.parametrize("stage", ["create", "check"])
async def test_pool_close_during_checkout(event_loop, stage):
    started = asyncio.Event()
    resume = asyncio.Event()
    created = []

    class Pool(SimplePool):
        async def _create_instance(self):
            instance = await super()._create_instance()
            created.append(instance)
            if stage == "create":
                started.set()
                await resume.wait()
            return instance

        async def _check_instance(self, instance):
            if stage == "check":
                started.set()
                await resume.wait()
            return True

    pool = Pool(maxsize=1)

    async def borrow():
        async with pool.acquire():
            pytest.fail("Checkout completed after close")

    borrower = event_loop.create_task(borrow())
    await started.wait()
    await pool.close()
    resume.set()
    with pytest.raises(RuntimeError, match="closed"):
        await borrower
    assert created[0].result() is True
    assert len(pool) == 0


async def test_concurrent_pool_close_waits_for_cleanup(event_loop):
    started = asyncio.Event()
    resume = asyncio.Event()

    class Pool(SimplePool):
        async def _destroy_instance(self, instance):
            started.set()
            await resume.wait()
            instance.set_result(True)

    pool = Pool()
    async with pool.acquire() as instance:
        pass
    first = event_loop.create_task(pool.close())
    await started.wait()
    second = event_loop.create_task(pool.close())
    await asyncio.sleep(0)
    assert not second.done()
    resume.set()
    await asyncio.gather(first, second)
    assert instance.result() is True


async def test_pool_close_timeout_can_retry_unfinished_cleanup(event_loop):
    resume = asyncio.Event()
    destroyed: list[asyncio.Future] = []

    class Pool(SimplePool):
        async def _destroy_instance(self, instance):
            if instance is slow:
                await resume.wait()
            destroyed.append(instance)

    pool = Pool(maxsize=2)
    async with pool.acquire() as slow, pool.acquire() as fast:
        pass
    with pytest.raises(TimeoutError):
        await pool.close(timeout=0.05)
    assert destroyed == [fast]
    assert not pool._tasks
    resume.set()
    await pool.close()
    assert destroyed == [fast, slow]


async def test_pool_close_waits_for_recycling(event_loop):
    started = asyncio.Event()
    resume = asyncio.Event()
    created: list[asyncio.Future] = []

    class Pool(SimplePool):
        async def _create_instance(self):
            instance = await super()._create_instance()
            created.append(instance)
            return instance

        async def _check_instance(self, instance):
            return len(created) == 3

        async def _destroy_instance(self, instance):
            started.set()
            await resume.wait()
            instance.set_result(True)

    pool = Pool(maxsize=1)
    async with pool.acquire():
        pass
    await started.wait()
    closing = event_loop.create_task(pool.close())
    await asyncio.sleep(0)
    resume.set()
    await closing
    assert all(instance.result() for instance in created)
