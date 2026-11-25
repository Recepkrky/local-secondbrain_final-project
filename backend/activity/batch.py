from time import monotonic
from .model import Activity


class Batch:
    def __init__(self, max_count: int = 20, max_wait: float = 5.0) -> None:
        if max_count < 1 or max_wait <= 0:
            raise ValueError('Batch limits must be positive')
        self.max_count, self.max_wait = max_count, max_wait
        self._activities: list[Activity] = []
        self._started: float | None = None

    def add(self, activity: Activity) -> None:
        if len(self._activities) >= self.max_count:
            raise ValueError('Drain the full batch before adding another activity')
        self._started = monotonic() if self._started is None else self._started
        self._activities.append(Activity.from_record(activity.record()))

    @property
    def ready(self) -> bool:
        return bool(self._activities) and (len(self._activities) >= self.max_count or
               monotonic() - self._started >= self.max_wait)

    def drain(self) -> tuple[Activity, ...]:
        snapshot = tuple(self._activities)
        self._activities = []
        self._started = None
        return snapshot
