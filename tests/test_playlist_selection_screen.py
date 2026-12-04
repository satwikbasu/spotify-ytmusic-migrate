"""Behavioural tests for S2 Choose (PlaylistSelectionScreen).

Rewritten for the redesigned screen. The old tests poked at widget internals
(header_text, PlaylistCard lists, "Found N public playlists"); these drive the
same behaviours through the screen's state and the controls it renders.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import Mock, patch

import flet as ft
import pytest

from src.ui.screens import playlist_selection_screen as mod
from src.ui.screens.playlist_selection_screen import (
    PlaylistSelectionScreen, estimate_text, split_count)


def pl(pid, name, n=50, **kw):
    d = {'id': pid, 'name': name, 'tracks_count': n, 'image_url': None, 'public': True,
         'collaborative': False, 'synthetic': False}
    d.update(kw)
    return d


LIKED = pl('liked_songs', 'Liked Songs', 120, public=False, synthetic=True)


@pytest.fixture
def sample():
    return [pl('playlist1', 'Rock Classics', 50), pl('playlist2', 'Jazz Favorites', 30),
            pl('playlist3', 'Electronic Beats', 75, image_url='http://example.com/t.jpg')]


@pytest.fixture
def page():
    p = Mock(spec=ft.Page)
    p.overlay = []
    p.run_task = Mock(return_value=None)
    return p


@pytest.fixture
def screen(page, tmp_path, monkeypatch):
    from config import app_config
    monkeypatch.setattr(app_config, "APP_DATA_DIR", tmp_path)  # isolate user_config
    # Most tests here describe a user who has switched Everything on (the
    # switch now starts OFF; see TestFirstArrival). That state is set
    # explicitly instead of relying on a default.
    s = PlaylistSelectionScreen(page, {'spotify_client': Mock(), 'youtube_client': Mock(),
                                       mod.EVERYTHING_KEY: True})
    s.build()
    return s


@pytest.fixture
def fresh(page, tmp_path, monkeypatch):
    """S2 as a user first sees it in a session."""
    from config import app_config
    monkeypatch.setattr(app_config, "APP_DATA_DIR", tmp_path)
    s = PlaylistSelectionScreen(page, {'spotify_client': Mock(), 'youtube_client': Mock()})
    s.build()
    return s


def walk(control):
    """Yield a control and all its descendants."""
    yield control
    for attr in ("controls", "content", "actions", "title"):
        child = getattr(control, attr, None)
        if child is None:
            continue
        for c in (child if isinstance(child, list) else [child]):
            if isinstance(c, ft.Control):
                yield from walk(c)


def find(control, data):
    return [c for c in walk(control) if getattr(c, "data", None) == data]


def texts(control):
    out = []
    for c in walk(control):
        if isinstance(c, ft.Text):
            out.append(c.value)
        elif getattr(c, "text", None) and isinstance(c.text, str):  # buttons
            out.append(c.text)
    return out


def row_ids(s):
    return [r.data for r in s.playlist_list.controls]


def load(s, items, moved=None):
    s.set_playlists(items, moved)


def search(s, value):
    s.search_field.value = value
    s.on_search_change(SimpleNamespace(control=SimpleNamespace(value=value)))


# ---------------------------------------------------------------- init / build

class TestInitAndBuild:
    def test_init_state(self, page):
        s = PlaylistSelectionScreen(page, {})
        assert s.playlists == [] and s.filtered_playlists == []
        assert s.selected_playlists == set()
        assert s.fetcher is None and s.search_query == ""
        assert s.everything is False         # first-run default: off, nothing picked
        assert s.FULL_SCREEN is True

    def test_ui_references_none_before_build(self, page):
        s = PlaylistSelectionScreen(page, {})
        assert s.search_field is None and s.playlist_list is None
        assert s.selection_summary is None and s.start_button is None

    def test_build_returns_control_and_creates_components(self, screen):
        assert screen.search_field is not None
        assert isinstance(screen.playlist_list, ft.Column)
        assert screen.selection_summary is not None and screen.start_button is not None

    def test_build_starts_loading_and_schedules_fetch(self, screen):
        assert screen.lib_state == mod.LOADING
        screen.page.run_task.assert_called_with(screen.load_playlists)

    def test_search_field_copy(self, screen):
        assert screen.search_field.hint_text == "Search playlists"

    def test_title_and_stepper_present(self, page, tmp_path, monkeypatch):
        from config import app_config
        monkeypatch.setattr(app_config, "APP_DATA_DIR", tmp_path)
        s = PlaylistSelectionScreen(page, {})
        tree = s.build()
        assert "What should we move?" in texts(tree)
        assert find(tree, "stepper") and find(tree, "settings")

    def test_loading_shows_skeleton_and_copy(self, screen):
        t = texts(ft.Column(screen._status_host.controls))
        assert "Reading your Spotify library…" in t
        assert screen.start_button.disabled is True


# ---------------------------------------------------------------- loading

class TestLoadPlaylists:
    def _run(self, s, fetcher):
        s.fetcher = fetcher
        real = asyncio.sleep
        with patch("asyncio.sleep", new=lambda *_: real(0)):
            asyncio.run(s.load_playlists())

    def test_load_populates_playlists_and_ready(self, screen, sample):
        f = Mock()
        f.get_user_playlists.return_value = sample
        self._run(screen, f)
        assert screen.lib_state == mod.READY
        assert len(screen.playlists) == 3
        f.get_user_playlists.assert_called_with(use_cache=True, include_liked_songs=True)

    def test_missing_spotify_client_is_error_state(self, page):
        s = PlaylistSelectionScreen(page, {})
        s.build()
        real = asyncio.sleep
        with patch("asyncio.sleep", new=lambda *_: real(0)):
            asyncio.run(s.load_playlists())
        assert s.lib_state == mod.ERROR

    def test_network_error_is_e18(self, screen):
        f = Mock()
        f.get_user_playlists.side_effect = ConnectionError("Max retries exceeded")
        self._run(screen, f)
        assert screen.lib_state == mod.NETWORK
        t = texts(ft.Column(screen._status_host.controls))
        assert "Can't reach the internet right now. We'll keep trying, and nothing is lost." in t
        assert "Try again" in t
        assert screen.start_button.disabled is True

    def test_other_failure_is_not_blamed_on_the_network(self, screen):
        f = Mock()
        f.get_user_playlists.side_effect = RuntimeError("boom")
        self._run(screen, f)
        assert screen.lib_state == mod.ERROR

    def test_empty_library_is_e15(self, screen):
        load(screen, [])
        assert screen.lib_state == mod.EMPTY_LIBRARY
        t = texts(ft.Column(screen._status_host.controls))
        assert ("Your Spotify library looks empty: no playlists or liked songs. "
                "Add some music on Spotify, then come back.") in t
        assert "Refresh" in t and "Open Spotify" in t
        assert screen.start_button.disabled is True

    def test_all_playlists_empty_is_e16(self, screen):
        load(screen, [pl('a', 'A', 0), pl('b', 'B', 0)])
        assert screen.lib_state == mod.ALL_EMPTY
        t = texts(ft.Column(screen._status_host.controls))
        assert "All your playlists are empty, so there's nothing to move yet." in t
        assert "Open Spotify" not in t

    def test_refresh_reloads_without_cache(self, screen):
        screen.on_refresh()
        task = screen.page.run_task.call_args[0][0]
        assert task == screen._reload_fresh

    def test_liked_songs_not_duplicated_and_pinned_first(self, screen, sample):
        load(screen, [sample[0], LIKED, sample[1], dict(LIKED)])
        ids = [p['id'] for p in screen.playlists]
        assert ids.count('liked_songs') == 1
        assert ids[0] == 'liked_songs'
        assert row_ids(screen).count('row:liked_songs') == 1


# ---------------------------------------------------------------- Everything switch

class TestFirstArrival:
    """Owner decision: Everything starts OFF and nothing is picked; once the
    user turns Everything on it stays on for the session (never persisted)."""

    def test_everything_is_off_and_nothing_is_picked(self, fresh, sample):
        load(fresh, sample)
        assert fresh.everything is False
        assert fresh.chosen_playlists() == []
        assert fresh.start_button.disabled is True
        assert fresh._toolbar.visible is True

    def test_turning_everything_on_is_remembered_for_the_session(self, fresh, sample, page):
        load(fresh, sample)
        fresh.on_everything_toggle()
        again = PlaylistSelectionScreen(page, fresh.app_state)
        again.build()
        assert again.everything is True

    def test_it_is_never_saved_across_restarts(self, fresh, sample, page):
        load(fresh, sample)
        fresh.on_everything_toggle()
        restarted = PlaylistSelectionScreen(page, {'spotify_client': Mock()})
        restarted.build()
        assert restarted.everything is False

    def test_turning_it_back_off_is_remembered_too(self, fresh, sample, page):
        load(fresh, sample)
        fresh.on_everything_toggle()
        fresh.on_everything_toggle()
        again = PlaylistSelectionScreen(page, fresh.app_state)
        again.build()
        assert again.everything is False


class TestEverything:
    def test_everything_on_selects_all_selectable_including_private_and_liked(self, screen, sample):
        private = pl('priv', 'Secret', 10, public=False)
        load(screen, [LIKED, private] + sample + [pl('empty', 'Empty one', 0)])
        assert screen.everything is True
        ids = {p['id'] for p in screen.chosen_playlists()}
        assert ids == {'liked_songs', 'priv', 'playlist1', 'playlist2', 'playlist3'}  # empty excluded

    def test_everything_on_locks_and_dims_the_list(self, screen, sample):
        load(screen, sample)
        assert screen._list_host.opacity == pytest.approx(0.64)
        assert screen._list_host.ignore_interactions is True
        assert all(r.on_click is None for r in screen.playlist_list.controls)
        assert screen._toolbar.visible is False

    def test_everything_off_unlocks_and_shows_search(self, screen, sample):
        load(screen, sample)
        screen.on_everything_toggle()
        assert screen.everything is False
        assert screen._list_host.opacity == 1.0
        assert screen._list_host.ignore_interactions is False
        assert screen._toolbar.visible is True
        assert all(r.on_click is not None for r in screen.playlist_list.controls)

    def test_turning_off_leaves_nothing_picked(self, screen, sample):
        """Was: turning off ticked everything. Now nothing is picked until the
        user picks (owner decision: 0 selected by default)."""
        load(screen, sample)
        screen.on_everything_toggle()
        assert screen.selected_playlists == set()
        assert screen.start_button.disabled is True

    def test_turning_back_on_selects_everything_again(self, screen, sample):
        load(screen, sample)
        screen.on_everything_toggle()
        screen.on_deselect_all_click()
        assert screen.chosen_playlists() == []
        screen.on_everything_toggle()
        assert len(screen.chosen_playlists()) == 3

    def test_subtitle_copy(self, screen):
        load(screen, [LIKED, pl('a', 'A', 10, public=False), pl('b', 'B', 20)])
        sub = " ".join(texts(screen._everything_host))
        assert ("All 2 playlists, including private ones, plus your Liked Songs "
                "(120 songs). Total: 150 songs.") in sub

    def test_toggle_ignored_until_library_ready(self, screen):
        screen.on_everything_toggle()
        assert screen.everything is True

    def test_start_label_when_everything(self, screen, sample):
        load(screen, sample)
        assert screen.start_button.text == "Start moving everything"
        assert screen.start_button.disabled is False


# ---------------------------------------------------------------- selection & Start state

class TestSelectionAndStart:
    def _manual(self, s, items):
        load(s, items)
        s.on_everything_toggle()
        s.on_deselect_all_click()

    def test_start_disabled_with_helper_when_nothing_selected(self, screen, sample):
        self._manual(screen, sample)
        assert screen.start_button.disabled is True
        assert screen.start_helper.visible is True
        assert screen.start_helper.value == "Pick at least one playlist"
        assert screen.selection_summary.visible is False

    def test_start_enabled_after_pick_and_label_pluralises(self, screen, sample):
        self._manual(screen, sample)
        screen.on_playlist_toggle('playlist1')
        assert screen.start_button.disabled is False
        assert screen.start_button.text == "Start moving 1 playlist"
        assert screen.start_helper.visible is False
        screen.on_playlist_toggle('playlist2')
        assert screen.start_button.text == "Start moving 2 playlists"

    def test_toggle_select_and_deselect(self, screen, sample):
        self._manual(screen, sample)
        screen.on_playlist_toggle('playlist1')
        assert 'playlist1' in screen.selected_playlists
        screen.on_playlist_toggle('playlist1')
        assert 'playlist1' not in screen.selected_playlists

    def test_toggle_nonexistent_id_does_not_raise(self, screen, sample):
        self._manual(screen, sample)
        screen.on_playlist_toggle('nonexistent')
        assert screen.chosen_playlists() == []  # unknown ids never reach Start

    def test_footer_summary_counts_and_estimate(self, screen, sample):
        self._manual(screen, sample)
        screen.on_playlist_toggle('playlist1')
        screen.on_playlist_toggle('playlist3')
        assert screen.selection_summary.value == "2 playlists · 125 songs · about 4 minutes"
        assert screen.summary_note.value == "You can close the window; we'll keep going."

    def test_summary_singular(self, screen):
        self._manual(screen, [pl('a', 'A', 1)])
        screen.on_playlist_toggle('a')
        # Was also accepting "1 songs" (the bug a release test reported).
        assert screen.selection_summary.value.startswith("1 playlist · 1 song · ")

    def test_select_all_selects_whole_filtered_view_only(self, screen, sample):
        self._manual(screen, sample)
        search(screen, "rock")
        screen.on_select_all_click()
        assert screen.selected_playlists == {'playlist1'}

    def test_select_all_skips_empty_playlists(self, screen, sample):
        self._manual(screen, sample + [pl('e', 'Empty', 0)])
        screen.on_select_all_click()
        assert 'e' not in screen.selected_playlists

    def test_select_none_clears_only_filtered_view(self, screen, sample):
        load(screen, sample)
        screen.on_everything_toggle()           # manual picking, nothing picked
        screen.on_select_all_click()            # all three picked
        search(screen, "jazz")
        screen.on_deselect_all_click()
        assert screen.selected_playlists == {'playlist1', 'playlist3'}

    def test_empty_playlist_row_is_disabled(self, screen):
        load(screen, [pl('e', 'Empty', 0), pl('a', 'A', 5)])
        screen.on_everything_toggle()
        row = screen.playlist_list.controls[0]
        assert row.data == 'row:e' and row.on_click is None

    def test_start_click_with_nothing_selected_shows_error_and_does_not_navigate(self, screen, sample):
        self._manual(screen, sample)
        with patch.object(screen, 'show_error') as err, patch.object(screen, '_start_migration') as go:
            screen.on_start_migration_click(None)
        err.assert_called_once()
        assert "at least one playlist" in err.call_args[0][0].lower()
        go.assert_not_called()


# ---------------------------------------------------------------- search

class TestSearch:
    def test_filters_as_you_type(self, screen, sample):
        load(screen, sample)
        screen.on_everything_toggle()
        search(screen, "ec")
        assert row_ids(screen) == ["row:playlist3"]   # "Electronic" only; "Rock" has no "ec"
        search(screen, "roc")
        assert row_ids(screen) == ['row:playlist1']

    def test_case_insensitive_and_trimmed(self, screen, sample):
        load(screen, sample)
        screen.on_everything_toggle()
        search(screen, "  JAZZ ")
        assert [p['id'] for p in screen.filtered_playlists] == ['playlist2']

    def test_empty_query_shows_all(self, screen, sample):
        load(screen, sample)
        screen.on_everything_toggle()
        search(screen, "rock")
        search(screen, "")
        assert len(screen.filtered_playlists) == 3 and len(row_ids(screen)) == 3

    def test_no_match_shows_e17_and_clear_restores(self, screen, sample):
        load(screen, sample)
        screen.on_everything_toggle()
        search(screen, "zzz")
        assert row_ids(screen) == []
        t = texts(screen._nomatch_host)
        assert "No playlists match 'zzz'." in t and "Clear search" in t
        screen.on_clear_search()
        assert screen.search_field.value == ""
        assert len(row_ids(screen)) == 3 and screen._nomatch_host.controls == []

    def test_search_keeps_selection(self, screen, sample):
        load(screen, sample)
        screen.on_everything_toggle()
        screen.on_deselect_all_click()
        search(screen, "rock")
        screen.on_select_all_click()
        search(screen, "")
        assert screen.selected_playlists == {'playlist1'}

    def test_none_name_does_not_crash(self, screen):
        load(screen, [pl('a', None, 5), pl('b', 'Beta', 5)])
        screen.on_everything_toggle()
        search(screen, "be")
        assert [p['id'] for p in screen.filtered_playlists] == ['b']


# ---------------------------------------------------------------- badges / rows

def badge_kinds(row):
    return {c.data for c in walk(row) if isinstance(getattr(c, "data", None), str)
            and c.data.startswith("badge:")}


class TestRowsAndBadges:
    def test_liked_songs_row_has_heart_and_copy(self, screen):
        load(screen, [LIKED, pl('a', 'A', 5)])
        row = screen.playlist_list.controls[0]
        assert find(row, "cover:liked")
        assert ("120 songs · becomes a playlist called 'Liked Songs' on YouTube Music"
                in texts(row))

    def test_private_and_collaborative_badges(self, screen):
        load(screen, [pl('p', 'P', 5, public=False), pl('c', 'C', 5, collaborative=True),
                      pl('n', 'N', 5)])
        rows = {r.data: r for r in screen.playlist_list.controls}
        assert badge_kinds(rows['row:p']) == {'badge:private'}
        assert badge_kinds(rows['row:c']) == {'badge:collaborative'}
        assert badge_kinds(rows['row:n']) == set()

    def test_liked_songs_gets_no_private_badge(self, screen):
        load(screen, [LIKED])
        assert badge_kinds(screen.playlist_list.controls[0]) == set()

    @pytest.mark.parametrize("n,k", [(5000, 0), (5001, 2), (10000, 2), (10001, 3), (50000, 10), (0, 0)])
    def test_split_count(self, n, k):
        assert split_count(n) == k

    def test_split_badge_text_and_tooltip(self, screen):
        load(screen, [pl('big', 'Lo-fi', 6340)])
        badge = find(screen.playlist_list.controls[0], "badge:split")[0]
        assert "Will be split into 2 playlists" in texts(badge)
        assert badge.tooltip == ("YouTube Music playlists hold at most 5,000 songs, so this one "
                                 "becomes 'Lo-fi (1)', 'Lo-fi (2)', …")

    def test_no_split_badge_at_exactly_5000(self, screen):
        load(screen, [pl('x', 'X', 5000)])
        assert "badge:split" not in badge_kinds(screen.playlist_list.controls[0])

    def test_empty_badge_and_unselectable(self, screen):
        load(screen, [pl('e', 'E', 0), pl('a', 'A', 3)])
        row = next(r for r in screen.playlist_list.controls if r.data == 'row:e')
        assert badge_kinds(row) == {'badge:empty'}

    def test_already_moved_badge_with_tooltip_and_still_selectable(self, screen):
        load(screen, [pl('w', 'Wedding', 10), pl('o', 'Other', 10)],
             {'w': {'completed': True}})
        rows = {r.data: r for r in screen.playlist_list.controls}
        badge = find(rows['row:w'], "badge:already-moved")[0]
        assert "Already moved" in texts(badge)
        assert badge.tooltip == "Moved before. Starting it again lets you top it up with any missing songs."
        assert "badge:already-moved" not in badge_kinds(rows['row:o'])
        screen.on_everything_toggle()
        assert any(r.data == 'row:w' and r.on_click is not None for r in screen.playlist_list.controls)
        screen.on_playlist_toggle('w')
        assert 'w' in {p['id'] for p in screen.chosen_playlists()}  # still selectable

    def test_unreadable_playlist_is_skipped_with_line(self, screen):
        load(screen, [pl('u', 'Editorial', 0, unreadable=True), pl('a', 'A', 5)])
        row = next(r for r in screen.playlist_list.controls if r.data == 'row:u')
        assert "Spotify won't let us read this playlist. Skipped." in texts(row)
        assert 'u' not in {p['id'] for p in screen.chosen_playlists()}

    def test_cover_uses_image_url_when_present_else_placeholder(self, screen, sample):
        load(screen, sample)
        rows = {r.data: r for r in screen.playlist_list.controls}
        img = find(rows['row:playlist3'], "cover:image")[0]
        assert isinstance(img, ft.Image) and img.src == 'http://example.com/t.jpg'
        assert img.error_content is not None
        assert find(rows['row:playlist1'], "cover:placeholder")
        # Release test: covers were blank squares while loading. The image now
        # sits on the placeholder, so the note shows until it arrives.
        stack = find(rows['row:playlist3'], "cover:image-stack")[0]
        assert [c.data for c in stack.controls] == ["cover:placeholder", "cover:image"]

    def test_song_count_singular(self, screen):
        load(screen, [pl('a', 'A', 1)])
        assert "1 song" in texts(screen.playlist_list.controls[0])

    def test_playlist_without_id_does_not_crash(self, screen):
        load(screen, [{'name': 'No ID Playlist', 'tracks_count': 10}, pl('a', 'A', 5)])
        assert len(screen.playlist_list.controls) == 2
        assert [p['id'] for p in screen.chosen_playlists()] == ['a']  # id-less never selectable


class TestAlreadyMovedLookup:
    def test_uses_migration_manager_when_present(self, screen):
        mgr = Mock()
        mgr.get_already_migrated.return_value = {
            'a': {'completed': True, 'completed_at': 't', 'youtube_playlist_ids': ['y']},
            'b': {'completed': False}}
        screen.app_state['migration_manager'] = mgr
        out = screen._lookup_already_moved([pl('a', 'A'), pl('b', 'B')])
        mgr.get_already_migrated.assert_called_once_with(['a', 'b'])
        assert list(out) == ['a']

    def test_falls_back_to_background_worker(self, screen):
        worker = Mock()
        worker.get_completed_migrations.return_value = {'a': {'completed': True}}
        screen.app_state['background_worker'] = worker
        assert 'a' in screen._lookup_already_moved([pl('a', 'A')])

    def test_lookup_failure_never_blocks_the_list(self, screen):
        mgr = Mock()
        mgr.get_already_migrated.side_effect = RuntimeError("db locked")
        screen.app_state['migration_manager'] = mgr
        assert screen._lookup_already_moved([pl('a', 'A')]) == {}


# ---------------------------------------------------------------- estimate

class TestEstimate:
    @pytest.mark.parametrize("songs,expected", [
        (0, "1 minute"), (1, "1 minute"), (30, "1 minute"), (150, "5 minutes"),
        (1799, "60 minutes"),
        (1800, "1 hour"), (9637, "5 hours"), (43199, "24 hours"),
        (43200, "1 day. It runs in the background and resumes if interrupted"),
        (100000, "2 days. It runs in the background and resumes if interrupted"),
    ])
    def test_formats(self, songs, expected):
        assert estimate_text(songs) == expected


# ---------------------------------------------------------------- big-library confirm

class TestBigLibraryConfirm:
    def _ready(self, s, items):
        load(s, items)

    def test_under_threshold_starts_directly(self, screen):
        self._ready(screen, [pl('a', 'A', 10000)])
        with patch.object(screen, '_start_migration') as go:
            screen.on_start_migration_click(None)
        go.assert_called_once()
        assert screen.big_run_dialog is None

    def test_more_than_10000_songs_asks_first(self, screen):
        self._ready(screen, [pl('a', 'A', 10001)])
        with patch.object(screen, '_start_migration') as go:
            screen.on_start_migration_click(None)
        go.assert_not_called()
        d = screen.big_run_dialog
        assert d is not None
        screen.page.open.assert_called_once_with(d)
        t = texts(ft.Column([d.title, d.content]))
        assert "This is a big library: roughly 6 hours." in t
        assert ("The app keeps working in the background and picks up where it left off if your "
                "computer restarts. Ready?") in t
        assert [a.text for a in d.actions] == ["Not yet", "Start"]

    def test_more_than_50_playlists_asks_first(self, screen):
        self._ready(screen, [pl(f'p{i}', f'P{i}', 1) for i in range(51)])
        with patch.object(screen, '_start_migration') as go:
            screen.on_start_migration_click(None)
        go.assert_not_called()
        assert screen.big_run_dialog is not None

    def test_exactly_50_playlists_does_not_ask(self, screen):
        self._ready(screen, [pl(f'p{i}', f'P{i}', 1) for i in range(50)])
        with patch.object(screen, '_start_migration') as go:
            screen.on_start_migration_click(None)
        go.assert_called_once()

    def test_not_yet_closes_without_starting(self, screen):
        self._ready(screen, [pl('a', 'A', 20000)])
        with patch.object(screen, '_start_migration') as go:
            screen.on_start_migration_click(None)
            screen.big_run_dialog.actions[0].on_click(None)
        go.assert_not_called()
        assert screen.big_run_dialog.open is False

    def test_confirm_start_proceeds(self, screen):
        self._ready(screen, [pl('a', 'A', 20000)])
        with patch.object(screen, '_start_migration') as go:
            screen.on_start_migration_click(None)
            screen.big_run_dialog.actions[1].on_click(None)
        go.assert_called_once()


# ---------------------------------------------------------------- app_state handoff to S3

class TestHandoffToS3:
    def test_start_stores_selected_playlist_dicts_and_navigates(self, screen, sample):
        load(screen, sample)
        screen.on_everything_toggle()
        screen.on_deselect_all_click()
        screen.on_playlist_toggle('playlist1')
        screen.on_playlist_toggle('playlist2')
        from src.ui.screens.migration_progress_screen import MigrationProgressScreen
        with patch.object(screen, 'navigate_to') as nav:
            screen.on_start_migration_click(None)
        chosen = screen.app_state['selected_playlists']
        assert [p['id'] for p in chosen] == ['playlist1', 'playlist2']
        assert all(isinstance(p, dict) and 'tracks_count' in p and 'name' in p for p in chosen)
        assert nav.call_args[0][0] is MigrationProgressScreen

    def test_everything_hands_over_every_selectable_playlist(self, screen, sample):
        load(screen, [LIKED] + sample + [pl('e', 'Empty', 0)])
        with patch.object(screen, 'navigate_to'):
            screen.on_start_migration_click(None)
        ids = [p['id'] for p in screen.app_state['selected_playlists']]
        assert ids == ['liked_songs', 'playlist1', 'playlist2', 'playlist3']

    def test_confirmed_big_run_hands_off(self, screen):
        load(screen, [pl('a', 'A', 20000)])
        with patch.object(screen, 'navigate_to') as nav:
            screen.on_start_migration_click(None)
            assert 'selected_playlists' not in screen.app_state
            screen.big_run_dialog.actions[1].on_click(None)
        assert [p['id'] for p in screen.app_state['selected_playlists']] == ['a']
        nav.assert_called_once()


# ---------------------------------------------------------------- navigation

class TestNavigation:
    def test_back_clears_selection_and_goes_to_welcome(self, screen):
        screen.selected_playlists = {'playlist1', 'playlist2'}
        from src.ui.screens.welcome_screen import WelcomeScreen
        with patch.object(screen, 'navigate_to') as nav:
            screen._handle_back(None)
        assert screen.selected_playlists == set()
        assert nav.call_args[0][0] is WelcomeScreen

    def test_settings_gear_opens_settings(self, screen):
        from src.ui.screens.settings_screen import SettingsScreen
        with patch.object(screen, 'navigate_to') as nav:
            screen._open_settings()
        assert nav.call_args[0][0] is SettingsScreen

    def test_open_spotify_uses_launch_url(self, screen):
        screen.on_open_spotify()
        screen.page.launch_url.assert_called_once_with("https://open.spotify.com")


# ---------------------------------------------------------------- misc / theme discipline

class TestEdgeCases:
    def test_empty_list_rendering_does_not_crash(self, screen):
        load(screen, [])
        assert screen.playlist_list.controls == []

    def test_no_literal_colours_in_source(self):
        import re
        from pathlib import Path
        src = Path(mod.__file__).read_text(encoding="utf-8")
        assert not re.search(r"#[0-9A-Fa-f]{6}\b", src)
        assert "app_config.TEXT_COLOR" not in src and "ft.Colors.WHITE" not in src


# ---------------------------------------------------------------- keyboard access

class TestKeyboardControls:
    """Tab/Space must reach the Everything switch and every selectable row."""

    def test_everything_is_a_real_switch_wired_to_the_toggle(self, screen, sample):
        load(screen, sample)
        sw = find(screen._everything_host, "everything_switch")
        assert len(sw) == 1 and isinstance(sw[0], ft.Switch)
        assert sw[0].value is True and sw[0].on_change == screen.on_everything_toggle
        sw[0].on_change(None)
        assert screen.everything is False
        assert find(screen._everything_host, "everything_switch")[0].value is False

    def test_each_selectable_row_has_a_checkbox_that_toggles(self, screen, sample):
        load(screen, sample)
        screen.on_everything_toggle()
        for row in screen.playlist_list.controls:
            boxes = [c for c in walk(row) if isinstance(c, ft.Checkbox)]
            assert len(boxes) == 1 and not boxes[0].disabled
        first = next(c for c in walk(screen.playlist_list.controls[0]) if isinstance(c, ft.Checkbox))
        first.on_change(SimpleNamespace(control=first))
        assert 'playlist1' in screen.selected_playlists
        again = next(c for c in walk(screen.playlist_list.controls[0]) if isinstance(c, ft.Checkbox))
        assert again.value is True

    def test_disabled_rows_and_locked_list_have_inert_checkboxes(self, screen):
        load(screen, [pl('e', 'Empty', 0), pl('a', 'A', 5)])
        screen.on_everything_toggle()
        empty = next(c for c in walk(screen.playlist_list.controls[0]) if isinstance(c, ft.Checkbox))
        assert empty.disabled and empty.on_change is None
        screen.on_everything_toggle()           # Everything ON again locks the whole list
        for row in screen.playlist_list.controls:
            box = next(c for c in walk(row) if isinstance(c, ft.Checkbox))
            assert box.disabled

    def test_cover_controls_are_reused_across_screen_rebuilds(self, page, tmp_path, monkeypatch):
        from config import app_config
        monkeypatch.setattr(app_config, "APP_DATA_DIR", tmp_path)
        state = {'spotify_client': Mock(), 'youtube_client': Mock()}
        items = [pl('x', 'X', 5, image_url='http://example.com/x.jpg')]
        covers = []
        for _ in range(2):
            s = PlaylistSelectionScreen(page, state)
            s.build()
            load(s, items)
            covers.append(find(s.playlist_list.controls[0], "cover:image-stack")[0])
        assert covers[0] is covers[1]
