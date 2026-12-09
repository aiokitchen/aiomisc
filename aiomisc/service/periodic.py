import logging
from abc import abstractmethod
from random import uniform
from typing import Any, Union

from aiomisc import PeriodicCallback, Service
from aiomisc.periodic import _with_initial_delay

log = logging.getLogger(__name__)


class PeriodicService(Service):
    __required__ = ("interval",)

    interval: int | float
    delay: int | float = 0
    _interval_jitter: int | float

    def __init__(
        self,
        *,
        name: str | None = None,
        interval_jitter: int | float = 0,
        **kwargs: Any,
    ):
        super().__init__(**kwargs)
        self._interval_jitter = interval_jitter
        self.periodic = PeriodicCallback(self.callback, name=name)

    async def start(self) -> None:
        interval = self.interval
        assert interval, f"Interval illegal interval {interval!r}"
        assert interval > 0, f"Interval must be positive not {interval!r}"

        interval_jitter = self._interval_jitter
        if not 0 <= interval_jitter < 1:
            raise ValueError(
                "interval_jitter must satisfy 0 <= interval_jitter < 1, "
                f"got {interval_jitter!r}"
            )

        if interval_jitter:

            def next_delay() -> float:
                return uniform(
                    interval * (1 - interval_jitter),
                    interval * (1 + interval_jitter),
                )

            PeriodicCallback._start_with_strategy(
                self.periodic,
                _with_initial_delay(self.delay, next_delay),
                loop=self.loop,
            )
        else:
            self.periodic.start(interval, delay=self.delay, loop=self.loop)
        log.info("Periodic service %s started", self)

    async def stop(self, err: Exception | None = None) -> None:
        await self.periodic.stop(return_exceptions=True)
        log.info("Periodic service %s is stopped", self)

    @abstractmethod
    async def callback(self) -> Any:
        raise NotImplementedError

    def __str__(self) -> str:
        return f"{self.__class__.__name__}(interval={self.interval},delay={self.delay})"
