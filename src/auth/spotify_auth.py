"""Spotify OAuth 2.0 Authentication Module.

This module authenticates against the Spotify Web API using the
Authorization Code flow **with PKCE** (RFC 7636). PKCE is a public-client
flow: it needs only a Client ID, never a client secret, so the user can bring
their own Spotify app (CONTEXT_CONTRACT.md §4.2, Option A) without ever
handling a secret.

Redirect URI handling (CONTEXT_CONTRACT.md §4.2):
    The user registers the fixed loopback URI ``http://127.0.0.1:29317/callback``
    in the Spotify dashboard and the app always listens on that port. A
    port-less URI cannot be used: Spotify's docs allow it, but the dashboard
    refuses to save it ("not secure"). ``localhost`` is forbidden by Spotify
    (Nov 2025); only the IP literal is used.
"""

import os
import time
from typing import Optional

import spotipy
from spotipy.oauth2 import SpotifyPKCE
import requests.exceptions


LOOPBACK_HOST = "127.0.0.1"
# Below every OS ephemeral range (Windows/macOS 49152+, Linux 32768+), so another
# program is unlikely to hold it. Changing it means every user re-registers.
REDIRECT_PORT = 29317
REDIRECT_URI = f"http://{LOOPBACK_HOST}:{REDIRECT_PORT}/callback"


class SpotifyAuthenticator:
    """Handles Spotify Authorization Code + PKCE authentication and token caching.

    Attributes:
        client_id (str): Spotify application client ID (the only credential).
        client_secret (Optional[str]): Accepted for backward compatibility and
            ignored - PKCE never sends a secret.
        registered_redirect_uri (str): The URI registered in the dashboard;
            ``REDIRECT_URI`` (fixed port 29317) by default.
        redirect_uri (str): The URI handed to the OAuth manager (identical to
            ``registered_redirect_uri``).
        scope (str): Comma-separated list of Spotify API scopes.
        cache_path (str): Path to the plaintext token cache. TokenManager
            encrypts this file at rest immediately after authentication.
    """

    # spotipy splits a scope string on commas (normalize_scope); keep that form.
    # user-read-private is what makes /me include `product` (Premium check);
    # without it every paying user looks like a Free account.
    REQUIRED_SCOPES = ("playlist-read-private,playlist-read-collaborative,"
                       "user-library-read,user-read-private")
    DEFAULT_REDIRECT_URI = REDIRECT_URI
    MAX_RETRIES = 4

    def __init__(
        self,
        client_id: str,
        client_secret: Optional[str] = None,
        redirect_uri: Optional[str] = None,
    ):
        """Initialize the Spotify authenticator.

        Args:
            client_id (str): Spotify application client ID from the user's own
                app in the Spotify Developer Dashboard.
            client_secret (Optional[str]): Ignored. Kept so existing callers
                that still pass it keep working; PKCE does not use a secret.
            redirect_uri (Optional[str]): Registered redirect URI, which must
                include a port. Defaults to ``REDIRECT_URI``.

        Raises:
            ValueError: If client_id is empty or None.
        """
        if not client_id or not str(client_id).strip():
            raise ValueError("Spotify Client ID is required")

        self.client_id = str(client_id).strip()
        self.client_secret = client_secret  # unused with PKCE
        self.registered_redirect_uri = redirect_uri or self.DEFAULT_REDIRECT_URI
        self.redirect_uri: str = self.registered_redirect_uri
        self.scope = self.REQUIRED_SCOPES
        self.cache_path = os.path.expanduser("~/.spotify_cache")

        self._sp_oauth: Optional[SpotifyPKCE] = None

    def _get_oauth_manager(self) -> SpotifyPKCE:
        """Get or create the SpotifyPKCE manager instance.

        Returns:
            SpotifyPKCE: Configured PKCE auth manager.
        """
        if self._sp_oauth is None:
            self._sp_oauth = SpotifyPKCE(
                client_id=self.client_id,
                redirect_uri=self.redirect_uri,
                scope=self.scope,
                cache_path=self.cache_path,
                open_browser=True,
            )
        return self._sp_oauth

    def authenticate(self) -> spotipy.Spotify:
        """Authenticate with Spotify and return an authenticated client.

        Uses a cached token when one exists, otherwise opens the user's browser
        for the PKCE authorization flow and receives the code on the loopback
        callback server. Network failures are retried with exponential backoff
        (1s, 2s, 4s, 8s; max 4 attempts).

        Returns:
            spotipy.Spotify: An authenticated Spotify client instance.

        Raises:
            spotipy.SpotifyException: If the user denies authorization or the
                Client ID / redirect URI is rejected.
            RuntimeError: If authentication fails after maximum retry attempts
                or an unexpected error occurs.
        """
        retry_count = 0
        last_exception = None

        while retry_count < self.MAX_RETRIES:
            try:
                oauth_manager = self._get_oauth_manager()

                token_info = oauth_manager.get_cached_token()

                if not token_info:
                    # No cached token: run the PKCE flow. spotipy opens the
                    # browser and serves the loopback callback itself.
                    token_info = oauth_manager.get_access_token()

                if not token_info:
                    raise spotipy.SpotifyException(
                        http_status=401,
                        code=-1,
                        msg="User denied authorization or authentication failed"
                    )

                sp = spotipy.Spotify(auth_manager=oauth_manager)

                # Verify authentication by making a test API call
                sp.current_user()

                return sp

            except spotipy.SpotifyException as e:
                # Don't retry on authorization errors (user denied, bad client id)
                if e.http_status in [401, 403]:
                    raise spotipy.SpotifyException(
                        http_status=e.http_status,
                        code=e.code,
                        msg=f"Spotify authentication failed: {e.msg}. "
                            f"Check the Client ID and that {self.registered_redirect_uri} "
                            f"is registered as a redirect URI, then grant authorization."
                    ) from e

                last_exception = e
                retry_count += 1

            except requests.exceptions.RequestException as e:
                last_exception = e
                retry_count += 1

            except Exception as e:
                raise RuntimeError(f"Unexpected error during Spotify authentication: {str(e)}") from e

            if retry_count < self.MAX_RETRIES:
                delay = 2 ** (retry_count - 1)
                print(f"Authentication attempt {retry_count} failed. Retrying in {delay}s...")
                time.sleep(delay)

        raise RuntimeError(
            f"Spotify authentication failed after {self.MAX_RETRIES} attempts. "
            f"Last error: {str(last_exception)}"
        ) from last_exception

    def is_authenticated(self) -> bool:
        """Check if a valid cached authentication token exists.

        Returns:
            bool: True if a valid cached token exists, False otherwise.
        """
        try:
            oauth_manager = self._get_oauth_manager()
            token_info = oauth_manager.get_cached_token()

            if token_info is None:
                return False

            # validate_token refreshes an expired token when a refresh token
            # is available and returns None when it cannot.
            return oauth_manager.validate_token(token_info) is not None

        except Exception:
            return False

    def clear_cache(self) -> None:
        """Remove cached Spotify credentials from disk.

        Note:
            This method does not raise an error if the cache file doesn't exist.
        """
        try:
            if os.path.exists(self.cache_path):
                os.remove(self.cache_path)
                print(f"Spotify cache cleared: {self.cache_path}")
            else:
                print("No Spotify cache found to clear")
        except OSError as e:
            print(f"Warning: Failed to clear Spotify cache: {str(e)}")

        # Reset the auth manager so the next use re-resolves the port too
        self._sp_oauth = None
