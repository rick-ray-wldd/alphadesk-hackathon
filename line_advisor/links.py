from datetime import datetime
import hmac
import time
from typing import Literal
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

Scope = Literal["report", "audit", "audit-retention", "retention", "customer", "deep-research", "compliance", "scorecard",
                "research-history", "handoff", "tsmc-brief", "tsmc-customer"]


def display_time(value: datetime) -> str:
    return value.astimezone(ZoneInfo("Asia/Taipei")).strftime("%Y/%m/%d %H:%M:%S 台北")


class VisitLinks:
    def __init__(self, origin: str, key: bytes):
        self.origin = origin
        self.key = hmac.digest(key, b"line-advisor/html-link/v1", "sha256")

    def sign(self, scope: Scope, case_id: str, expires: str) -> str:
        return hmac.digest(self.key, f"{scope}/{case_id}/{expires}".encode(), "sha256").hex()

    def issue(self, scope: Scope, case_id: str, *, expires_at: datetime | None = None) -> str:
        expires = str(int(expires_at.timestamp()) if expires_at is not None else int(time.time()) + 900)
        query = urlencode({"until": expires, "proof": self.sign(scope, case_id, expires)})
        path = "audit" if scope == "audit-retention" else scope
        return f"{self.origin}/{path}/{case_id}?{query}"

    def allowed(self, scope: Scope, case_id: str, expires: str, proof: str) -> bool:
        if len(expires) != 10 or not expires.isascii() or not expires.isdecimal():
            return False
        if len(proof) != 64 or not proof.isascii() or int(expires) <= int(time.time()):
            return False
        return hmac.compare_digest(self.sign(scope, case_id, expires), proof)
