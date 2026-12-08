"""Minimal Telegram Bot API client (only the calls we use).

The bot token is part of every URL, so we never let a URL reach a log or an
error message (see also: the httpx logger is silenced in app.build_services).
"""

import httpx

from udhaar.jobs import PermanentError


class TelegramClient:
    def __init__(self, token: str, timeout_s: float = 20):
        self._api = f"https://api.telegram.org/bot{token}"
        self._files = f"https://api.telegram.org/file/bot{token}"
        self._http = httpx.Client(timeout=timeout_s)
        self._username: str | None = None

    def _call(self, method: str, **params) -> dict:
        response = self._http.post(f"{self._api}/{method}", json=params)
        if response.status_code == 403:
            # Bot was removed from the chat or blocked: retrying will not help.
            raise PermanentError(f"telegram {method}: 403 forbidden")
        if response.status_code >= 400:
            # 429 (rate limit) and 5xx: raise, so the job is retried with backoff.
            # (We never put the token in the message: it is part of the URL.)
            raise RuntimeError(f"telegram {method}: HTTP {response.status_code} {response.text}")
        return response.json()["result"]

    @property
    def bot_username(self) -> str:
        if self._username is None:
            self._username = self._call("getMe")["username"]
        return self._username

    def send_message(self, chat_id: int, text: str, reply_to: int | None = None) -> None:
        params: dict = {"chat_id": chat_id, "text": text[:4096]}
        if reply_to is not None:
            params["reply_parameters"] = {
                "message_id": reply_to,
                "allow_sending_without_reply": True,
            }
        self._call("sendMessage", **params)

    def download_file(self, file_id: str) -> bytes:
        path = self._call("getFile", file_id=file_id)["file_path"]
        response = self._http.get(f"{self._files}/{path}")
        if response.status_code != 200:  # not raise_for_status(): its message has the token
            raise RuntimeError(f"telegram file download: HTTP {response.status_code}")
        return response.content

    def set_webhook(self, url: str, secret: str) -> dict:
        return self._call(
            "setWebhook",
            url=url,
            secret_token=secret,
            allowed_updates=["message"],
            drop_pending_updates=False,
        )
