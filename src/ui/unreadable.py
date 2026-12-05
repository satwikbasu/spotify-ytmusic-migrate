"""Plain words for playlists Spotify won't hand over (see
SpotifyFetcher.last_unreadable). Shared by Choose, Move and Done."""

from typing import Dict, List

NOT_SHARED = "not_shared"
GONE = "gone"


def why(reason: str) -> str:
    """What happened and what the user can do about it."""
    if reason == GONE:
        return "It no longer exists on Spotify."
    return ("Spotify only lets apps like this one read playlists you own. To move it, "
            "add its songs to a playlist of your own in Spotify, then move that one.")


def row_note(reason: str) -> str:
    """The short line under a playlist on Choose."""
    if reason == GONE:
        return "This playlist no longer exists on Spotify."
    return "Spotify won't share this playlist's songs (it isn't yours)."


def summary(items: List[Dict[str, str]]) -> str:
    names = [f"“{i.get('name') or 'a playlist'}”" for i in items]
    if len(names) == 1:
        return f"Spotify won't share the songs in {names[0]}."
    shown = ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")
    return f"Spotify won't share the songs in {len(names)} of the playlists you picked: {shown}."


def full(items: List[Dict[str, str]]) -> str:
    reasons = {i.get('reason') for i in items}
    return summary(items) + " " + why(GONE if reasons == {GONE} else NOT_SHARED)
