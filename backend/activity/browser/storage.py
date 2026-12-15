from datetime import datetime, timezone
from hashlib import sha256
import json

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from backend.database.main import BrowserCaptureRecord, BrowserResource, session, utcnow
from .schema import BrowserCapture


class DeliveryConflict(ValueError):
    pass


def save_capture(capture: BrowserCapture, sessions: sessionmaker[Session] = session) -> dict[str, object]:
    payload = capture.model_dump()
    digest = sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"),
                               ensure_ascii=False, allow_nan=False).encode()).hexdigest()
    key = f"item:{capture.itemId}" if capture.mainType == "item" else f"event:{capture.id}"
    occurred_at = datetime.fromisoformat(capture.occurredAt.replace("Z", "+00:00"))

    with sessions() as database:
        # Serialize SQLite writers before checking delivery IDs or item state.
        database.connection().exec_driver_sql("BEGIN IMMEDIATE")
        try:
            # A capture's ID is its delivery ID: a retried delivery finds the stored capture.
            receipt = database.get(BrowserCaptureRecord, capture.id)
            if receipt is not None:
                if receipt.payload_hash != digest:
                    raise DeliveryConflict("This delivery ID already has different content")
                result = {"ok": True, "id": capture.id, "resourceId": receipt.resource_id,
                          "duplicate": True, "updated": False}
            else:
                resource = database.scalar(select(BrowserResource).where(BrowserResource.identity_key == key))
                if resource is not None and resource.adapter != capture.adapter:
                    raise DeliveryConflict("An item identity cannot change adapters")
                updated = resource is None or occurred_at >= resource.occurred_at.replace(tzinfo=timezone.utc)
                if resource is None:
                    resource = BrowserResource(identity_key=key)
                    database.add(resource)
                if updated:
                    resource.event_id = capture.id
                    resource.item_id = capture.itemId
                    resource.schema_version = capture.schemaVersion
                    resource.main_type = capture.mainType
                    resource.adapter = capture.adapter
                    resource.type = capture.type
                    resource.occurred_at = occurred_at
                    resource.url = capture.url
                    resource.title = capture.title
                    resource.data = capture.data
                    resource.updated_at = utcnow()
                database.flush()
                database.add(BrowserCaptureRecord(id=capture.id, resource_id=resource.id,
                    occurred_at=occurred_at.astimezone(timezone.utc), payload_hash=digest, data=payload))
                result = {"ok": True, "id": capture.id, "resourceId": resource.id,
                          "duplicate": False, "updated": updated}
            database.commit()
            return result
        except Exception:
            database.rollback()
            raise
