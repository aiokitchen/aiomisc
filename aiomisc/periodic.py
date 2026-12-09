import asyncio
import logging
from collections.abc import Callable
from typing import Any, Union

from .compat import EventLoopMixin
from .recurring import (
    CallbackType,
    ExceptionsType,
    RecurringCallback,
    RecurringCallbackStrategy,
)

log = logging.getLogger(__name__)


def _with_initial_delay(
    delay: int | float, next_delay: Callable[[], int | float]
) -> RecurringCallbackStrategy:
    first = True

    def strategy(_: RecurringCallback) -> int | float:
        nonlocal first
        if first:
            first = False
            return delay
        return next_delay()

    return strategy


class PeriodicCallback(EventLoopMixin):
    """
    .. note::

        When the periodic function executes longer then execution interval a
        next call would be skipped and warning would be logged.

    """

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
        shield: bool = False,
        suppress_exceptions: ExceptionsType = (),
    ) -> None:
        assert interval
        # This is not a subclass hook.
        PeriodicCallback._start_with_strategy(
            self,
            _with_initial_delay(delay, lambda: interval),
            loop=loop,
            shield=shield,
            suppress_exceptions=suppress_exceptions,
        )

    def _start_with_strategy(
        self,
        strategy: RecurringCallbackStrategy,
        *,
        loop: asyncio.AbstractEventLoop | None = None,
        shield: bool = False,
        suppress_exceptions: ExceptionsType = (),
    ) -> None:
        if self._task and not self._task.done():
            raise asyncio.InvalidStateError

        self._task = self._recurring_callback.start(
            strategy=strategy,
            shield=shield,
            loop=loop,
            suppress_exceptions=suppress_exceptions,
        )

        def clean_task(_: Any) -> None:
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
