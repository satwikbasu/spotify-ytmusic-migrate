"""Encrypted storage for the Spotify token, plugged straight into spotipy.

spotipy reads the token through its cache handler on EVERY API call and writes
through it on login and on every refresh. Earlier builds pointed spotipy at a
plaintext file and then encrypted-and-deleted it (or decrypted it to a temp file
and deleted that), so the client lost its token moments after login. Keeping the
handler itself encrypted means the token is never on disk in plaintext, refreshes
persist automatically, and a client keeps working for its whole lifetime.

File format is unchanged from earlier builds (a Fernet token of the JSON), so
tokens saved before this change remain readable.
"""

import json
import logging
import os
from typing import Any, Dict, Optional

from spotipy.cache_handler import CacheHandler

from src.utils.encryption import decrypt_json_file, encrypt_data

logger = logging.getLogger(__name__)


class EncryptedTokenCache(CacheHandler):
    """spotipy cache handler that keeps the token only in encrypted form."""

    def __init__(self, path: str, key: bytes):
        self.path = path
        self._key = key

    def get_cached_token(self) -> Optional[Dict[str, Any]]:
        if not os.path.exists(self.path):
            return None
        try:
            return decrypt_json_file(self.path, self._key)
        except Exception as e:  # corrupt file or a different key: just log in again
            logger.warning("Saved Spotify login could not be read (%s); treating as signed out",
                           type(e).__name__)
            return None

    def save_token_to_cache(self, token_info: Dict[str, Any]) -> None:
        data = encrypt_data(json.dumps(token_info, indent=2), self._key)
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = f"{self.path}.tmp"
        # Owner-only from the moment it exists, then swap in atomically so a
        # crash mid-write can never leave a truncated token behind.
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, self.path)

    def clear(self) -> None:
        if os.path.exists(self.path):
            os.remove(self.path)
