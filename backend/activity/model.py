from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
from typing import Any
from uuid import uuid4


@dataclass(frozen=True)
class Activity:
    source: str
    event_type: str
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    id: str = field(default_factory=lambda: str(uuid4()))
    application: str | None = None
    title: str | None = None
    url: str | None = None
    path: str | None = None
    payload: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.id or not self.source or not self.event_type or self.timestamp.tzinfo is None:
            raise ValueError('Activity requires an ID, source, event type and timezone-aware timestamp')
        object.__setattr__(self, 'payload', json.loads(json.dumps(self.payload, allow_nan=False)))

    def classification_text(self) -> str:
        fields = {'source': self.source, 'event_type': self.event_type, 'application': self.application,
                  'title': self.title, 'url': self.url, 'path': self.path, 'observed': self.payload}
        return json.dumps({k: v for k, v in fields.items() if v is not None}, ensure_ascii=False)

    def record(self) -> dict[str, Any]:
        return {'id': self.id, 'timestamp': self.timestamp.isoformat(), 'source': self.source,
                'event_type': self.event_type, 'application': self.application, 'title': self.title,
                'url': self.url, 'path': self.path, 'payload': self.payload}

    @classmethod
    def from_record(cls, record: dict[str, Any]) -> 'Activity':
        data = dict(record)
        if isinstance(data.get('timestamp'), str):
            data['timestamp'] = datetime.fromisoformat(data['timestamp'].replace('Z', '+00:00'))
        return cls(**data)
