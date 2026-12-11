"""ClipForge's side of the wire to a shared vault (server.py is the other end)."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterator
from pathlib import Path
from urllib.parse import urlsplit

import httpx

CHUNK = 256 * 1024
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


class VaultError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class VaultUnreachable(VaultError):
    """Network trouble or the vault restarting: try again later."""


class VaultAuthError(VaultError):
    """The key was refused."""


class VaultGone(VaultError):
    """The clip was deleted from the vault."""


def normalize_url(url: str) -> str:
    """The vault's address as scheme://host[:port]. https only, except on this computer, so a key
    never crosses the internet unprotected."""
    raw = (url or "").strip()
    if raw and "://" not in raw:
        raw = "https://" + raw
    try:
        u = urlsplit(raw)
        scheme, host, port = u.scheme.lower(), (u.hostname or "").lower(), u.port
    except ValueError:  # e.g. a port that isn't a number
        scheme, host, port = "", "", None
    if scheme not in ("http", "https") or not host:
        raise ValueError("Paste the vault's address, like https://clipforge-vault.onrender.com")
    if scheme == "http" and host not in LOCAL_HOSTS:
        raise ValueError("The vault's address has to start with https:// so your key travels encrypted.")
    shown = f"[{host}]" if ":" in host else host
    return f"{scheme}://{shown}{f':{port}' if port else ''}"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while block := f.read(1024 * 1024):
            h.update(block)
    return h.hexdigest()


def _detail(r: httpx.Response) -> str:
    try:
        d = r.json().get("detail")
    except Exception:  # not JSON (a proxy's error page)
        d = None
    if isinstance(d, str):
        return d
    if isinstance(d, list):
        return "; ".join(str(x.get("msg", x)) for x in d if isinstance(x, dict)) or f"HTTP {r.status_code}"
    return f"The vault answered HTTP {r.status_code}."


class VaultClient:
    def __init__(self, url: str, key: str, http: httpx.Client | None = None):
        self.base = url.rstrip("/")
        self._own = http is None
        self.http = http or httpx.Client(
            timeout=httpx.Timeout(30.0, read=180.0, write=180.0), follow_redirects=False
        )
        self.headers = {
            "Authorization": f"Bearer {key.strip()}",
            "X-Vault": "1",
            "User-Agent": "ClipForge vault sync",
        }

    def close(self) -> None:
        if self._own:
            self.http.close()

    def _call(self, method: str, path: str, **kw) -> httpx.Response:
        headers = self.headers | kw.pop("headers", {})
        try:
            r = self.http.request(method, self.base + path, headers=headers, **kw)
        except httpx.TimeoutException as e:
            raise VaultUnreachable("The vault took too long to answer. ClipForge will try again.") from e
        except httpx.HTTPError as e:
            raise VaultUnreachable(
                f"Can't reach the vault ({type(e).__name__}). ClipForge will try again."
            ) from e
        if r.status_code == 401:
            raise VaultAuthError("The vault didn't accept your key. Check it on the Vault page.", 401)
        if r.status_code == 410:
            raise VaultGone(_detail(r), 410)
        if r.status_code >= 500 and r.status_code != 507:  # 507 = the vault's disk is full: say so
            raise VaultUnreachable(
                f"The vault had a problem (HTTP {r.status_code}). ClipForge will try again.", r.status_code
            )
        if 300 <= r.status_code < 400:
            raise VaultError(
                "That address redirects somewhere else. Paste the vault's own https:// address.",
                r.status_code,
            )
        if r.status_code >= 400:
            raise VaultError(_detail(r), r.status_code)
        return r

    def me(self) -> dict:
        return self._call("GET", "/api/me").json()

    def team(self) -> dict:
        return self._call("GET", "/api/team").json()

    def upsert_clip(self, payload: dict) -> dict:
        return self._call("POST", "/api/clips", json=payload).json()

    def upload(
        self,
        remote_id: str,
        kind: str,
        path: Path,
        sha: str,
        progress: Callable[[int, int], None] | None = None,
    ) -> None:
        size = path.stat().st_size

        def chunks() -> Iterator[bytes]:
            sent = 0
            with path.open("rb") as f:
                while block := f.read(CHUNK):
                    sent += len(block)
                    yield block
                    if progress:
                        progress(sent, size)

        mime = "video/mp4" if kind == "video" else "image/jpeg"
        self._call(
            "PUT", f"/api/clips/{remote_id}/{kind}", content=chunks(),
            headers={"Content-Type": mime, "Content-Length": str(size), "X-Content-SHA256": sha},
        )  # fmt: skip

    def upsert_post(self, remote_clip_id: str, payload: dict) -> dict:
        return self._call("POST", f"/api/clips/{remote_clip_id}/posts", json=payload).json()

    def delete_post(self, remote_post_id: str) -> None:
        try:
            self._call("DELETE", f"/api/posts/{remote_post_id}")
        except VaultError as e:
            if e.status != 404:
                raise

    def my_posts(self) -> list[dict]:
        return self._call("GET", "/api/me/posts").json()
