from base64 import b64encode
from dataclasses import dataclass, field
import hmac
from http.client import HTTPException
import json
from pathlib import Path
import re
import subprocess
from threading import Lock
from time import monotonic
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .local_whisper import MAX_AUDIO_BYTES

LINE_API = "https://api.line.me"
LINE_DATA_API = "https://api-data.line.me"
MESSAGE_ID = re.compile(r"[0-9]{1,64}\Z")


def signature(body: bytes, key: bytes) -> str:
    return b64encode(hmac.digest(key, body, "sha256")).decode("ascii")


def valid_signature(body: bytes, key: bytes, presented: str) -> bool:
    return presented.isascii() and hmac.compare_digest(signature(body, key), presented)


class GatewayError(Exception):
    def __init__(self, message: str = "", *, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


def send_line_request(url: str, token: bytes, body: bytes, *, content_type: str = "application/json",
                      retry_key: str | None = None) -> bytes:
    if not token.isascii():
        raise GatewayError("LINE token 格式無法辨識。")
    headers = {"Authorization": f"Bearer {token.decode('ascii')}", "Content-Type": content_type}
    if retry_key:
        headers["X-Line-Retry-Key"] = retry_key
    request = Request(url, data=body, headers=headers, method="POST")
    opener = build_opener(ProxyHandler({}), NoRedirect())
    try:
        with opener.open(request, timeout=5) as response:
            if response.status != 200:
                raise GatewayError("LINE 傳輸未被接受。", status_code=response.status)
            return response.read()
    except HTTPError as error:
        with error:
            if retry_key and error.code == 409 and error.headers.get("X-Line-Accepted-Request-Id"):
                return b""
        raise GatewayError("LINE 傳輸未被接受。", status_code=error.code) from None
    except (URLError, OSError, HTTPException, ValueError):
        raise GatewayError("LINE 傳輸失敗。") from None


def read_keychain(service: str) -> bytes:
    try:
        result = subprocess.run(
            ["/usr/bin/security", "find-generic-password", "-s", service, "-w"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False, timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise GatewayError(f"macOS 鑰匙圈項目 {service}：未讀到。") from None
    value = result.stdout.rstrip(b"\r\n")
    if result.returncode or not value:
        raise GatewayError(f"macOS 鑰匙圈項目 {service}：未讀到。")
    return value


class Gateway(Protocol):
    push_enabled: bool

    def reply(self, reply_token: str, message: dict, *additional: dict) -> None: ...

    def push_to_ray(self, message: dict, retry_key: str) -> None: ...


@dataclass(repr=False)
class RecordedGateway:
    push_enabled: bool = True
    replies: list[dict] = field(default_factory=list)
    pushes: list[dict] = field(default_factory=list)
    retry_keys: set[str] = field(default_factory=set)
    lock: Lock = field(default_factory=Lock)

    def reply(self, reply_token: str, message: dict, *additional: dict) -> None:
        with self.lock:
            self.replies.extend((message, *additional))

    def push_to_ray(self, message: dict, retry_key: str) -> None:
        if not self.push_enabled:
            raise GatewayError("推播未開放。")
        with self.lock:
            if retry_key not in self.retry_keys:
                self.retry_keys.add(retry_key)
                self.pushes.append(message)

    def transcript(self) -> dict:
        with self.lock:
            return {"replies": self.replies.copy(), "pushes": self.pushes.copy()}


class LineGateway:
    def __init__(self, token: bytes, ray_user_id: str, *, push_enabled: bool):
        self._token, self._ray_user_id, self.push_enabled = token, ray_user_id, push_enabled

    def reply(self, reply_token: str, message: dict, *additional: dict) -> None:
        self._send("reply", {"replyToken": reply_token, "messages": [message, *additional]})

    def push_to_ray(self, message: dict, retry_key: str) -> None:
        if not self.push_enabled:
            raise GatewayError("推播未開放。")
        self._send("push", {"to": self._ray_user_id, "messages": [message]}, retry_key=retry_key)

    def download_audio(self, message_id: str, target: Path) -> None:
        if not MESSAGE_ID.fullmatch(message_id) or not self._token.isascii():
            raise GatewayError("LINE 音檔識別碼無效。")
        url = f"{LINE_DATA_API}/v2/bot/message/{message_id}/content"
        request = Request(url, headers={"Authorization": f"Bearer {self._token.decode('ascii')}"}, method="GET")
        opener = build_opener(ProxyHandler({}), NoRedirect())
        deadline = monotonic() + 20
        try:
            with opener.open(request, timeout=5) as response, target.open("xb") as saved:
                if response.status != 200:
                    raise GatewayError("LINE 音檔尚未就緒或已過期，請重新傳送。")
                length = response.headers.get("Content-Length")
                if length and int(length) > MAX_AUDIO_BYTES:
                    raise GatewayError("音檔超過 32 MB，請分段傳送。")
                remaining = MAX_AUDIO_BYTES
                while chunk := response.read(min(65536, remaining + 1)):
                    if len(chunk) > remaining:
                        raise GatewayError("音檔超過 32 MB，請分段傳送。")
                    if monotonic() > deadline:
                        raise GatewayError("LINE 音檔下載超時，請重新傳送。")
                    saved.write(chunk)
                    remaining -= len(chunk)
        except (URLError, OSError, HTTPException, ValueError):
            raise GatewayError("LINE 音檔目前無法讀取，請重新傳送。") from None

    def _send(self, endpoint: str, payload: dict, *, retry_key: str | None = None) -> None:
        send_line_request(f"{LINE_API}/v2/bot/message/{endpoint}", self._token,
                          json.dumps(payload).encode(), retry_key=retry_key)
