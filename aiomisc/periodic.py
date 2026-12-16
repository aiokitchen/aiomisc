import asyncio
import logging
from collections.abc import Awaitable
from typing import Any

from .compat import EventLoopMixin
from .recurring import (
    CallbackType,
    ExceptionsType,
    JitterStrategy,
    RecurringCallback,
    RecurringCallbackStrategy,
)

log = logging.getLogger(__name__)


class PeriodicCallback(EventLoopMixin):
    """Schedule the next wait after the running callback finishes."""

    __slots__ = ("_recurring_callback", "_task") + EventLoopMixin.__slots__

    _task: asyncio.Future | None

    def __init__(self, coroutine_func: CallbackType, *args: Any, **kwargs: Any):
        self._recurring_callback: RecurringCallback = RecurringCallback(
            coroutine_func, *args, **kwargs
        )
        self._task: asyncio.Task | None = None

    def start(
        self,
        interval: int | float,
        loop: asyncio.AbstractEventLoop | None = None,
        *,
        delay: int | float = 0,
        strategy: RecurringCallbackStrategy | None = None,
        jitter: JitterStrategy | None = None,
        shield: bool = False,
        suppress_exceptions: ExceptionsType = (),
    ) -> None:
        assert interval

        if self._task and not self._task.done():
            raise asyncio.InvalidStateError

        delayed = False

        def next_delay(
            callback: RecurringCallback,
        ) -> int | float | Awaitable[int] | Awaitable[float]:
            nonlocal delayed
            if not delayed:
                delayed = True
                return delay
            if strategy is not None:
                return strategy(callback)
            return interval

        self._task = self._recurring_callback.start(
            strategy=next_delay,
            jitter=jitter,
            shield=shield,
            loop=loop,
            suppress_exceptions=suppress_exceptions,
        )

        def clean_task(task: asyncio.Future) -> None:
            if self._task is task:
                self._task = None

        self._task.add_done_callback(clean_task)

    def stop(self, return_exceptions: bool = False) -> asyncio.Future:
        if self._task is None:
            self._task = self.loop.create_future()
            self._task.set_exception(RuntimeError("Callback not started"))
        elif not self._task.done():
            self._task.cancel()
        task, self._task = self._task, None
        # Avoid cancelling the callback while it is stopping itself.
        return asyncio.shield(
            asyncio.gather(task, return_exceptions=return_exceptions)
        )

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({self._recurring_callback.name})"
