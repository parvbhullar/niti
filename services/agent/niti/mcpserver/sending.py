"""The one irreversible step Niti exposes: sending an outbox email.

Two guards keep a send from happening twice:

* The outbox state machine. Only a message that has not been sent can be sent,
  and ``mark_sent`` moves it out of reach.
* An idempotency ledger. The caller passes a key (Geneffic's broker forwards its
  approval id as ``_meta.idempotency_key``). A repeated key returns the first
  result and sends nothing, so a retry after a dropped connection is harmless.

A send without a key is refused: the key is how the caller proves the call went
through its approval gate once.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from sqlmodel import Field, Session, SQLModel

from niti.tools.outbox import OutboxMessage, OutboxStore
from niti.tools.outbox_sender import SmtpSender


class SendRecord(SQLModel, table=True):
    """One completed send, keyed by the caller's idempotency key."""

    idempotency_key: str = Field(primary_key=True)
    message_pk: int
    result_json: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class SendRefused(Exception):
    """The send was not attempted; nothing left the machine."""


class FileSink:
    """Writes each email as an .eml file instead of sending it.

    The pilot uses this so no real email leaves the machine while the approval
    path is exercised end to end.
    """

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    async def send(self, message: OutboxMessage) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        email = EmailMessage()
        email["From"] = "niti@localhost"
        email["To"] = message.to_addr
        email["Subject"] = message.subject
        email["Message-ID"] = f"<{message.message_id}@niti.local>"
        email.set_content(message.body)
        path = self.directory / f"{message.message_id}.eml"
        path.write_bytes(bytes(email))


class OutboxSender:
    def __init__(self, engine: Any, outbox: OutboxStore, sender: SmtpSender) -> None:
        self.engine = engine
        self.outbox = outbox
        self.sender = sender
        SQLModel.metadata.create_all(engine, tables=[SendRecord.__table__])  # type: ignore[attr-defined]

    def previous(self, key: str) -> dict[str, Any] | None:
        with Session(self.engine) as session:
            record = session.get(SendRecord, key)
            if record is None:
                return None
            result: dict[str, Any] = json.loads(record.result_json)
            return {**result, "replayed": True}

    async def send(self, message_pk: int, idempotency_key: str | None) -> dict[str, Any]:
        if not idempotency_key:
            raise SendRefused(
                "send_email needs an idempotency key (_meta.idempotency_key); "
                "call it through an approval gate"
            )
        earlier = self.previous(idempotency_key)
        if earlier is not None:
            return earlier

        message = self.outbox.get(message_pk)
        if message is None:
            raise SendRefused(f"no outbox message with id {message_pk}")
        if message.status == "sent":
            raise SendRefused(f"message {message_pk} was already sent; it is not sent again")
        if message.status == "rejected":
            raise SendRefused(f"message {message_pk} was rejected")

        self.outbox.approve(message_pk)
        approved = self.outbox.get(message_pk)
        assert approved is not None
        await self.sender.send(approved)
        sent = self.outbox.mark_sent(message_pk)
        assert sent is not None and sent.sent_at is not None

        result = {
            "id": sent.id,
            "message_id": sent.message_id,
            "to": sent.to_addr,
            "status": sent.status,
            "sent_at": sent.sent_at.isoformat(),
        }
        with Session(self.engine) as session:
            session.add(
                SendRecord(
                    idempotency_key=idempotency_key,
                    message_pk=message_pk,
                    result_json=json.dumps(result),
                )
            )
            session.commit()
        return {**result, "replayed": False}
