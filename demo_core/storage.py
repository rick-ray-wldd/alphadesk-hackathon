from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
import sqlite3
from typing import ContextManager, Generic, Protocol, TypeVar

from .models import DemoLedger, Receipt, ReceiptEvent

State = TypeVar("State", bound=DemoLedger)


@dataclass
class LedgerChange(Generic[State]):
    ledger: State
    events: list[ReceiptEvent] = field(default_factory=list)


class LedgerStore(Protocol[State]):
    def read(self) -> tuple[State, list[Receipt]]: ...

    def reset(self) -> State:
        """Start a fresh demo run while retaining prior receipts."""

    def change(self) -> ContextManager[LedgerChange[State]]:
        """Commit the resulting ledger and new receipts together on normal exit."""


class SQLiteDemoStore(Generic[State]):
    def __init__(self, path: Path, state_model: type[State]):
        self.path = path
        self.state_model = state_model
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as connection, connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS ledger (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    data TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS receipts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event TEXT NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS receipts_no_update
                    BEFORE UPDATE ON receipts BEGIN
                        SELECT RAISE(ABORT, 'receipts are append-only');
                    END;
                CREATE TRIGGER IF NOT EXISTS receipts_no_delete
                    BEFORE DELETE ON receipts BEGIN
                        SELECT RAISE(ABORT, 'receipts are append-only');
                    END;
                """
            )

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=10)
        connection.execute("PRAGMA recursive_triggers = ON")
        return connection

    def load_ledger(self, connection: sqlite3.Connection) -> State:
        row = connection.execute("SELECT data FROM ledger WHERE id = 1").fetchone()
        return self.state_model.model_validate_json(row[0]) if row else self.state_model()

    @staticmethod
    def save_ledger(connection: sqlite3.Connection, data: str) -> None:
        connection.execute(
            "INSERT INTO ledger (id, data) VALUES (1, ?) "
            "ON CONFLICT (id) DO UPDATE SET data = excluded.data",
            (data,),
        )

    def read(self) -> tuple[State, list[Receipt]]:
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN")
            ledger = self.load_ledger(connection)
            receipts = [
                Receipt(id=receipt_id, **ReceiptEvent.model_validate_json(event).model_dump())
                for receipt_id, event in connection.execute(
                    "SELECT id, event FROM receipts WHERE id > ? ORDER BY id",
                    (ledger.receipt_floor,),
                )
            ]
        return ledger, receipts

    @contextmanager
    def change(self) -> Iterator[LedgerChange[State]]:
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            change = LedgerChange(ledger=self.load_ledger(connection))
            before = change.ledger.model_dump_json()
            yield change
            after = change.ledger.model_dump_json()
            if after != before:
                self.save_ledger(connection, after)
            connection.executemany(
                "INSERT INTO receipts (event) VALUES (?)",
                [(event.model_dump_json(),) for event in change.events],
            )

    def reset(self) -> State:
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            previous = self.load_ledger(connection)
            receipt_floor = connection.execute("SELECT COALESCE(MAX(id), 0) FROM receipts").fetchone()[0]
            ledger = self.state_model(run_number=previous.run_number + 1, receipt_floor=receipt_floor)
            self.save_ledger(connection, ledger.model_dump_json())
        return ledger
