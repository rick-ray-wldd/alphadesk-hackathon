from pathlib import Path

from demo_core.storage import SQLiteDemoStore

from .models import Ledger


class SQLiteLedgerStore(SQLiteDemoStore[Ledger]):
    def __init__(self, path: Path):
        super().__init__(path, Ledger)
