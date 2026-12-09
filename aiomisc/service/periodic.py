import logging
from abc import abstractmethod
from typing import Any, TypedDict

from aiomisc import PeriodicCallback, Service
from aiomisc.recurring import JitterStrategy, RecurringCallbackStrategy

log = logging.getLogger(__name__)


class _StartOptions(TypedDict, total=False):
    strategy: RecurringCallbackStrategy
    jitter: JitterStrategy


class PeriodicService(Service):
    __required__ = ("interval",)

    interval: int | float
    delay: int | float = 0
    strategy: RecurringCallbackStrategy | None = None
    jitter: JitterStrategy | None = None

    def __init__(self, *, name: str | None = None, **kwargs: Any):
        super().__init__(**kwargs)
        self.periodic = PeriodicCallback(self.callback, name=name)

    async def start(self) -> None:
        assert self.interval, f"Interval illegal interval {self.interval!r}"
        assert self.interval > 0, (
            f"Interval must be positive not {self.interval!r}"
        )

        options: _StartOptions = {}
        if self.strategy is not None:
            options["strategy"] = self.strategy
        if self.jitter is not None:
            options["jitter"] = self.jitter
        self.periodic.start(
            self.interval, delay=self.delay, loop=self.loop, **options
        )
        log.info("Periodic service %s started", self)

    async def stop(self, err: Exception | None = None) -> None:
        await self.periodic.stop(return_exceptions=True)
        log.info("Periodic service %s is stopped", self)

    @abstractmethod
    async def callback(self) -> Any:
        raise NotImplementedError

    def __str__(self) -> str:
        return f"{self.__class__.__name__}(interval={self.interval},delay={self.delay})"
