"""Behavioural tests for S3 Move (MigrationProgressScreen), the redesigned screen.

The screen is driven the way the app drives it: build(), then refresh_from_manager()
against a mocked MigrationManager whose batch dict looks like the real
get_batch_progress() output. Assertions read what the user would see (control text
and visibility), not private layout.
"""

import asyncio
import time
from datetime import datetime
from unittest.mock import Mock, patch

import flet as ft
import pytest

from src.ui import theme
from src.ui.screens.migration_progress_screen import (
    BANNER_AUTH, BANNER_PAUSED, BANNER_RECONNECTED, BANNER_THROTTLE,
    MODE_COMPLETE, MODE_PAUSED, MODE_PAUSING, MODE_RUNNING, MODE_STARTING,
    MigrationProgressScreen,
)

OFF = {'throttled': False, 'reason': None, 'until': None, 'message': ''}


# ----------------------------------------------------------------------------
# helpers
# ----------------------------------------------------------------------------

def walk(control):
    """Yield every control under ``control`` (children, content, dialog bits)."""
    stack = [control]
    while stack:
        c = stack.pop()
        if c is None:
            continue
        yield c
        stack.extend(getattr(c, 'controls', None) or [])
        for attr in ('content', 'title'):
            inner = getattr(c, attr, None)
            if isinstance(inner, ft.Control):
                stack.append(inner)
        stack.extend(getattr(c, 'actions', None) or [])


def texts(control):
    """All visible-ish text under a control, including rich-text spans."""
    out = []
    for c in walk(control):
        if isinstance(c, ft.Text):
            out.append((c.value or "") + "".join(s.text for s in (c.spans or [])))
        for attr in ('text',):
            v = getattr(c, attr, None)
            if isinstance(v, str):
                out.append(v)
    return " ".join(out)


def find(control, data):
    return next((c for c in walk(control) if getattr(c, 'data', None) == data), None)


def banner_kinds(s):
    return [c.data for c in walk(s.banner_holder) if str(getattr(c, 'data', '')).startswith('banner:')]


def hhmm(ts):
    return datetime.fromtimestamp(ts).strftime('%H:%M')


def _job(name, status, processed, total, matched, failed, ids=None, error=None):
    return {
        'job_id': f'job-{name}', 'playlist_name': name, 'status': status,
        'processed_tracks': processed, 'total_tracks': total,
        'matched_tracks': matched, 'failed_tracks': failed,
        'youtube_playlist_ids': list(ids or []), 'error_message': error,
    }


def _batch(jobs, throttle=None):
    completed = sum(1 for j in jobs if j['status'] == 'completed')
    failed = sum(1 for j in jobs if j['status'] == 'failed')
    paused = sum(1 for j in jobs if j['status'] == 'paused_auth')
    return {
        'total_jobs': len(jobs), 'completed_jobs': completed, 'failed_jobs': failed,
        'in_progress_jobs': sum(1 for j in jobs if j['status'] == 'in_progress'),
        'queued_jobs': sum(1 for j in jobs if j['status'] == 'queued'),
        'paused_auth_jobs': paused,
        'processed_tracks': sum(j['total_tracks'] if j['status'] == 'completed' else j['processed_tracks']
                                for j in jobs),
        'total_tracks': sum(j['total_tracks'] for j in jobs),
        'matched_tracks': sum(j['matched_tracks'] for j in jobs),
        'failed_tracks': sum(j['failed_tracks'] for j in jobs),
        'playlists_created': sum(len(j['youtube_playlist_ids']) for j in jobs),
        'all_done': bool(jobs) and completed + failed == len(jobs),
        'auth_required': paused > 0,
        'throttle': throttle or dict(OFF),
        'jobs': jobs,
    }


def _status(auth_required=False, throttle=None, is_paused=False):
    return {
        'total_jobs': 2, 'completed_jobs': 0, 'failed_jobs': 0, 'queued_jobs': 0,
        'in_progress_jobs': 1, 'current_job': None, 'queue_size': 0,
        'is_paused': is_paused, 'error_count': 0, 'is_running': True,
        'throttle': throttle or dict(OFF),
        'paused_auth_jobs': 1 if auth_required else 0, 'auth_required': auth_required,
    }


RUNNING = [_job('Rock Classics', 'completed', 50, 50, 48, 2, ids=['yt1']),
           _job('Pop Hits', 'in_progress', 10, 30, 9, 1, ids=['yt2'])]


@pytest.fixture
def mock_page():
    page = Mock(spec=ft.Page)
    page.controls = Mock()
    page.overlay = []
    page.update = Mock()
    page.add = Mock()
    page.run_task = Mock(return_value=None)
    return page


@pytest.fixture
def app_state():
    return {
        'spotify_client': Mock(), 'youtube_client': Mock(), 'cache_manager': Mock(),
        'selected_playlists': [
            {'id': 'playlist1', 'name': 'Rock Classics', 'track_count': 50},
            {'id': 'playlist2', 'name': 'Pop Hits', 'track_count': 30},
        ],
    }


@pytest.fixture
def screen(mock_page, app_state):
    return MigrationProgressScreen(mock_page, app_state)


@pytest.fixture
def live(screen):
    """A built screen wired to a mocked engine with two jobs; timers never fire."""
    screen.build()
    screen.page.update = Mock()
    screen.migration_manager = Mock()
    screen.migration_manager.get_migration_status.return_value = _status()
    screen.job_ids = ['job-Rock Classics', 'job-Pop Hits']
    screen.start_time = time.time() - 60
    screen.total_playlists = 2
    screen._schedule_poll = Mock()
    return screen


def refresh(s, jobs, status=None, throttle=None):
    s.migration_manager.get_batch_progress.return_value = _batch(jobs, throttle=throttle)
    if status is not None:
        s.migration_manager.get_migration_status.return_value = status
    return s.refresh_from_manager()


# ----------------------------------------------------------------------------
# initialisation and build (replaces the old "UI references / sync icon" tests)
# ----------------------------------------------------------------------------

class TestBuild:

    def test_init_sets_default_state(self, screen, mock_page, app_state):
        assert screen.page is mock_page and screen.app_state is app_state
        assert screen.migration_manager is None
        assert (screen.total_playlists, screen.total_tracks) == (0, 0)
        assert (screen.matched_count, screen.failed_count) == (0, 0)
        assert screen.start_time is None
        assert screen.is_paused is False and screen.is_cancelled is False and screen.is_complete is False
        assert screen.mode == MODE_STARTING

    def test_is_a_full_screen_redesign_screen(self, screen):
        assert screen.FULL_SCREEN is True
        tree = screen.build()
        assert isinstance(tree, ft.Column)
        for part in ('header', 'body', 'footer'):
            assert find(tree, part) is not None
        assert find(tree, 'stepper') is not None

    def test_title(self, screen):
        screen.build()
        assert screen.title_text.value == "Moving your music"

    def test_resumed_title_and_eta_line(self, mock_page, app_state):
        app_state['resume_job_ids'] = ['j1', 'j2']
        s = MigrationProgressScreen(mock_page, app_state)
        s.build()
        assert s.title_text.value == "Welcome back. Picking up where you left off"

    def test_starting_state_before_any_poll(self, screen):
        """'starting': totals come from the selection, ETA is not guessed yet."""
        screen.build()
        assert screen.bar_label.value == "0 of 80 songs · 0%"
        assert screen.progress_bar.value == 0.0
        assert screen.time_text.value == "Working out how long this will take…"
        assert screen.matched_text.value == "Matched 0"
        assert screen.failed_text.value == "Couldn't find 0"

    def test_build_starts_migration_via_run_task(self, screen):
        screen.build()
        screen.page.run_task.assert_called_once_with(screen.start_migration)

    def test_settings_gear_is_disabled_with_tooltip_while_running(self, screen):
        tree = screen.build()
        gear = find(tree, 'settings')
        assert gear.disabled is True
        assert gear.tooltip == "Finish or stop the migration first"
        assert gear.on_click is None

    def test_background_note_is_always_in_the_footer(self, screen):
        tree = screen.build()
        note = texts(find(tree, 'footer'))
        assert "You can close this window. The migration keeps running in the background" in note
        assert "we'll notify you when it's done." in note

    def test_footer_offers_stop_and_pause_while_running(self, screen):
        screen.build()
        assert find(screen.actions_row, 'stop') is not None
        assert find(screen.actions_row, 'pause') is not None
        assert find(screen.actions_row, 'resume') is None

    def test_no_literal_colours_are_used(self, screen):
        """Every colour on the screen is a token hex or a theme role name, never a literal."""
        tree = screen.build()
        allowed = set(theme.TOKENS['color']['light'].values()) | set(theme.TOKENS['color']['dark'].values())
        for c in walk(tree):
            for attr in ('bgcolor', 'color', 'icon_color'):
                v = getattr(c, attr, None)
                if isinstance(v, str) and v.startswith('#'):
                    assert v in allowed, f"{type(c).__name__}.{attr}={v} is not a token"


# ----------------------------------------------------------------------------
# per-track progress callback ("Right now")
# ----------------------------------------------------------------------------

class TestProgressCallback:

    def test_callback_updates_state(self, screen):
        screen.build()
        screen.on_progress_update("Rock Classics", 5, 50, "Song 5", matched=4, failed=1)
        assert screen.current_playlist_name == "Rock Classics"
        assert (screen.current_track_index, screen.current_playlist_total) == (5, 50)
        assert screen.current_track_name == "Song 5"
        # Before the first poll the per-playlist numbers are all we have
        assert (screen.matched_count, screen.failed_count) == (4, 1)

    def test_right_now_line_shows_playlist_and_italic_track(self, screen):
        screen.build()
        screen.last_update_time = 0
        screen.on_progress_update("Rock Classics", 5, 50, "Jolene")
        assert screen.now_block.visible is True
        assert screen.now_line.value == "Rock Classics"
        assert [s.text for s in screen.now_line.spans] == [": ", "Jolene"]
        assert screen.now_line.spans[1].style.italic is True

    def test_callback_updates_are_throttled_to_one_per_second(self, screen):
        screen.build()
        screen._update_ui = Mock()
        screen.last_update_time = 0
        screen.on_progress_update("A", 1, 10, "t1")
        screen.on_progress_update("A", 2, 10, "t2")
        assert screen._update_ui.call_count == 1

    def test_callback_never_completes_the_batch(self, live):
        live.total_tracks = 80
        live.last_update_time = 0
        with patch.object(live, 'on_migration_complete') as complete, patch.object(live, '_finish') as finish:
            live.on_progress_update("Rock Classics", 80, 80, "Last song")
            complete.assert_not_called()
            finish.assert_not_called()

    def test_batch_owns_counters_once_it_has_arrived(self, live):
        refresh(live, RUNNING)
        live.on_progress_update("Pop Hits", 3, 30, "x", matched=99, failed=99)
        assert (live.matched_count, live.failed_count) == (57, 3)

    def test_zero_total_tracks_does_not_divide_by_zero(self, screen):
        screen.build()
        screen.last_update_time = 0
        screen.on_progress_update("Empty", 0, 0, "")
        assert screen.progress_bar.value == 0.0

    def test_update_ui_without_a_page_is_a_noop(self, screen):
        screen.page = None
        screen._update_ui()   # must not raise


# ----------------------------------------------------------------------------
# counters, bar, list
# ----------------------------------------------------------------------------

class TestLiveCounters:

    def test_matched_counter_renders_the_live_engine_count(self, live):
        """Regression for the audit: 'Matched: 0' throughout. The batch carries
        live matched/failed counts and the screen must show them."""
        refresh(live, RUNNING)
        assert live.matched_text.value == "Matched 57"
        assert live.failed_text.value == "Couldn't find 3"

    def test_counters_use_thousands_separators(self, live):
        big = [_job('Big', 'in_progress', 2000, 6000, 1960, 40)]
        refresh(live, big)
        assert live.matched_text.value == "Matched 1,960"

    def test_couldnt_find_is_muted_not_red(self, live):
        live.build()
        err = {theme.TOKENS['color'][m][k] for m in ('light', 'dark') for k in ('error', 'errorContainer')}
        assert live.failed_text.color not in err and live.failed_text.color != ft.Colors.ERROR
        assert live.failed_text.color == ft.Colors.ON_SURFACE_VARIANT

    def test_overall_bar_is_across_all_playlists(self, live):
        done = refresh(live, RUNNING)
        assert done is False
        assert (live.total_tracks, live.processed_tracks) == (80, 60)
        assert live.progress_bar.value == 0.75
        assert live.bar_label.value == "60 of 80 songs · 75%"
        assert live.jobs_label.value == "1 of 2 playlists finished"
        assert "Pop Hits" in live.now_line.value or live.current_playlist_name == "Pop Hits"
        assert live.now_index.value == "Playlist 2 of 2"
        live.migration_manager.get_batch_progress.assert_called_once_with(live.job_ids)

    def test_playlist_list_rows_show_status_name_and_counts(self, live):
        refresh(live, RUNNING)
        rows = sorted((c for c in walk(live.list_rows) if str(getattr(c, 'data', '')).startswith('job:')),
                      key=lambda c: c.data)
        assert len(rows) == 2
        assert "Done" in texts(rows[0]) and "Rock Classics" in texts(rows[0]) and "48/50" in texts(rows[0])
        # A moving playlist shows progress (10 processed), like the headline;
        # a finished one shows songs moved (48/50). Was 9/30 (matched) here,
        # which read 23/30 under a headline of 24 of 30 in a release test.
        assert "Moving" in texts(rows[1]) and "10/30" in texts(rows[1])

    def test_waiting_job_has_a_waiting_chip(self, live):
        refresh(live, [_job('A', 'in_progress', 1, 10, 1, 0), _job('B', 'queued', 0, 10, 0, 0)])
        assert find(live.list_rows, 'chip:waiting') is not None

    def test_paused_auth_job_shows_needs_reconnect(self, live):
        refresh(live, [_job('A', 'paused_auth', 1, 10, 1, 0)], _status(auth_required=True))
        assert "Needs reconnect" in texts(live.list_rows)

    def test_failed_job_shows_stopped_chip_and_plain_note(self, live):
        refresh(live, [_job('A', 'completed', 5, 5, 5, 0), _job('B', 'failed', 3, 9, 3, 0, error='HTTP 500 boom')])
        text = texts(live.list_rows)
        assert "Stopped" in text
        assert "Stopped early: YouTube Music wouldn't finish this playlist. You can retry it from the results page." in text
        assert "HTTP 500" not in text and "boom" not in text   # raw detail stays in app.log

    def test_split_playlist_note(self, live):
        refresh(live, [_job('Lo-fi', 'in_progress', 6000, 10000, 5900, 100, ids=['a', 'b'])])
        assert "split into 2" in texts(live.list_rows)

    def test_list_open_for_ten_or_fewer_playlists(self, live):
        refresh(live, RUNNING)
        assert live.list_rows.visible is True
        assert live.list_chevron.name == ft.Icons.EXPAND_LESS_ROUNDED

    def test_list_collapsed_above_ten_playlists_and_toggles(self, live):
        jobs = [_job(f'P{i}', 'queued', 0, 10, 0, 0) for i in range(11)]
        refresh(live, jobs)
        assert live.list_rows.visible is False
        assert live.list_chevron.name == ft.Icons.EXPAND_MORE_ROUNDED
        assert live.list_header_count.value == "0 of 11 finished"
        live._toggle_list()
        assert live.list_rows.visible is True and len(live.list_rows.controls) == 11
        live._toggle_list()
        assert live.list_rows.visible is False

    def test_single_playlist_hides_the_playlist_index(self, live):
        live.job_ids = ['job-Only']
        refresh(live, [_job('Only', 'in_progress', 5, 14, 5, 0)])
        assert live.now_index.visible is False


# ----------------------------------------------------------------------------
# ETA (UX_FLOW §4.1)
# ----------------------------------------------------------------------------

class TestEta:

    @pytest.mark.parametrize("seconds,expected", [
        (20, "About 1 minute left"),
        (600, "About 10 minutes left"),
        (3 * 3600, "About 3 hours left"),
        (12 * 3600, "About 12 hours left"),
        (13 * 3600, "About 13 hours. It keeps running overnight and resumes if interrupted."),
        (48 * 3600, "About 48 hours. It keeps running overnight and resumes if interrupted."),
        (3 * 86400, "About 3 days. It's safe to leave this running or restart your computer; it resumes by itself."),
    ])
    def test_format_thresholds(self, seconds, expected):
        assert MigrationProgressScreen.format_eta(seconds) == expected

    def test_before_fifty_songs_it_is_still_working_it_out(self, live):
        live._baseline_processed = 0
        live.processed_tracks = 49
        live.total_tracks = 1000
        live._active_seconds = 100
        assert live.calculate_estimated_time() == "Working out how long this will take…"

    def test_at_fifty_songs_it_uses_the_measured_rate(self, live):
        live._baseline_processed = 0
        live.processed_tracks = 50
        live.total_tracks = 1050
        live._active_seconds = 100           # 0.5 songs/s -> 1000 left = 2000 s
        assert live.calculate_estimated_time() == "About 33 minutes left"

    def test_a_small_run_gets_an_estimate_after_a_few_songs(self, live):
        """Release test: a 25-song playlist showed 'Working out…' until the end."""
        live._baseline_processed = 0
        live.total_tracks = 25
        live._active_seconds = 30
        live.processed_tracks = 4
        assert live.calculate_estimated_time() == "Working out how long this will take…"
        live.processed_tracks = 5                # 15% of 25 rounds up to 4; floor is 5
        assert live.calculate_estimated_time() != "Working out how long this will take…"

    def test_never_before_twenty_seconds_of_measured_work(self, live):
        live._baseline_processed = 0
        live.total_tracks = 25
        live.processed_tracks = 10
        live._active_seconds = 10
        assert live.calculate_estimated_time() == "Working out how long this will take…"

    def test_rate_ignores_songs_moved_in_earlier_sessions(self, live):
        live._baseline_processed = 1000      # resumed with 1000 already done
        live.processed_tracks = 1020
        live.total_tracks = 2000
        live._active_seconds = 100
        assert live.calculate_estimated_time() == "Working out how long this will take…"

    def test_no_measured_time_no_estimate(self, live):
        live._baseline_processed = 0
        live.processed_tracks = 500
        live.total_tracks = 1000
        live._active_seconds = 0
        assert live.calculate_estimated_time() == "Working out how long this will take…"

    def test_only_time_spent_moving_counts_towards_the_rate(self, live):
        t = 1000.0
        with patch('src.ui.screens.migration_progress_screen.time.time', side_effect=[t, t + 1, t + 2, t + 3]):
            live.mode = MODE_RUNNING
            live._track_rate(_batch(RUNNING))                  # first tick, nothing to add
            live._track_rate(_batch(RUNNING))                  # +1 s moving
            live.mode = MODE_PAUSED
            live._track_rate(_batch(RUNNING))                  # paused: not counted
            live.mode = MODE_RUNNING
            live._track_rate(_batch(RUNNING, throttle={'throttled': True, 'reason': 'rate',
                                                       'until': None, 'message': ''}))  # throttled: not counted
        assert live._active_seconds == 1.0

    def test_eta_line_while_paused_auth_throttled_and_complete(self, live):
        refresh(live, [_job('A', 'paused_auth', 1, 10, 1, 0)], _status(auth_required=True))
        assert live.time_text.value == "Waiting for you to reconnect"

        until = time.time() + 900
        thr = {'throttled': True, 'reason': 'rate', 'until': until, 'message': ''}
        refresh(live, [_job('A', 'in_progress', 1, 10, 1, 0)], _status(throttle=thr), throttle=thr)
        assert live.time_text.value == f"Resuming at {hhmm(until)}"

        refresh(live, [_job('A', 'queued', 1, 10, 1, 0)], _status(is_paused=True))
        assert live.time_text.value == "Paused"

        refresh(live, [_job('A', 'completed', 10, 10, 10, 0)], _status())
        assert live.time_text.value == "All done. Opening your results…"

    def test_resumed_eta_line_mentions_songs_already_moved(self, mock_page, app_state):
        app_state['resume_job_ids'] = ['job-A']
        s = MigrationProgressScreen(mock_page, app_state)
        s.build()
        s.migration_manager = Mock()
        s.migration_manager.get_migration_status.return_value = _status()
        s.job_ids = ['job-A']
        s._schedule_poll = Mock()
        refresh(s, [_job('A', 'in_progress', 1467, 3000, 1440, 27)])
        assert s.time_text.value.startswith("Resumed: 1,467 songs were already moved · ")


# ----------------------------------------------------------------------------
# wait banners: copy, kinds, priority
# ----------------------------------------------------------------------------

class TestBanners:

    def test_youtube_auth_banner_and_reconnect_button(self, live):
        done = refresh(live, [_job('A', 'completed', 5, 5, 5, 0), _job('B', 'paused_auth', 1, 10, 1, 0)],
                       _status(auth_required=True))
        assert done is False and live.is_complete is False
        assert live.banner_holder.visible is True
        assert banner_kinds(live) == ['banner:error']
        text = texts(live.banner_holder)
        assert "YouTube Music signed you out. Click Reconnect to continue. Nothing is lost." in text
        assert live.reconnect_button.text == "Reconnect YouTube Music"
        for word in ("401", "403", "token", "cookie", "SAPISID", "header", "json"):
            assert word.lower() not in text.lower()
        assert "Pop Hits" not in live.now_line.value   # current playlist is B, not A
        assert live.now_line.value == "B"

    def test_spotify_auth_banner(self, live):
        batch = _batch([_job('A', 'paused_auth', 1, 10, 1, 0)])
        batch['auth_service'] = 'spotify'
        live.migration_manager.get_batch_progress.return_value = batch
        live.refresh_from_manager()
        assert "Spotify signed you out. Click Reconnect to continue. Nothing is lost." in texts(live.banner_holder)
        assert live.reconnect_button.text == "Reconnect Spotify"

    def test_rate_throttle_banner_has_the_time(self, live):
        until = time.time() + 900
        thr = {'throttled': True, 'reason': 'rate', 'until': until, 'message': ''}
        done = refresh(live, [_job('A', 'in_progress', 20, 50, 19, 1), _job('B', 'queued', 0, 30, 0, 0)],
                       _status(throttle=thr), throttle=thr)
        assert done is False
        assert banner_kinds(live) == ['banner:warning']
        assert (f"Taking a short break until {hhmm(until)}. YouTube Music asked us to slow down. "
                "This is normal.") in texts(live.banner_holder)
        bold = [s for c in walk(live.banner_holder) if isinstance(c, ft.Text) for s in c.spans
                if s.text == hhmm(until)]
        assert bold and bold[0].style.weight == ft.FontWeight.W_700

    def test_quota_throttle_banner(self, live):
        until = time.time() + 3600
        thr = {'throttled': True, 'reason': 'quota', 'until': until, 'message': ''}
        refresh(live, RUNNING, _status(throttle=thr), throttle=thr)
        assert (f"Daily limit reached. Continuing at {hhmm(until)}. You don't need to do anything."
                in texts(live.banner_holder))

    def test_throttle_text_without_a_time(self):
        assert MigrationProgressScreen._throttle_message({'throttled': True, 'reason': 'rate', 'until': None}
                                                         ).startswith("Taking a short break")
        assert MigrationProgressScreen._throttle_message({'throttled': True, 'reason': 'quota', 'until': None}
                                                         ).startswith("Daily limit reached")

    def test_paused_info_banner_has_no_button_of_its_own(self, live):
        refresh(live, [_job('A', 'queued', 5, 10, 5, 0)], _status(is_paused=True))
        assert live.mode == MODE_PAUSED
        assert banner_kinds(live) == ['banner:info']
        assert "Paused. Click Resume when you're ready." in texts(live.banner_holder)

    def test_auth_beats_throttle_beats_paused(self, live):
        thr = {'throttled': True, 'reason': 'rate', 'until': time.time() + 60, 'message': ''}
        refresh(live, [_job('A', 'paused_auth', 1, 10, 1, 0)], _status(auth_required=True, throttle=thr,
                                                                        is_paused=True), throttle=thr)
        assert live.wait_banner_kind == BANNER_AUTH

        refresh(live, [_job('A', 'queued', 1, 10, 1, 0)], _status(throttle=thr, is_paused=True), throttle=thr)
        assert live.wait_banner_kind == BANNER_THROTTLE

        refresh(live, [_job('A', 'queued', 1, 10, 1, 0)], _status(is_paused=True))
        assert live.wait_banner_kind == BANNER_PAUSED

    def test_only_one_banner_at_a_time(self, live):
        thr = {'throttled': True, 'reason': 'rate', 'until': time.time() + 60, 'message': ''}
        refresh(live, [_job('A', 'paused_auth', 1, 10, 1, 0)], _status(auth_required=True, throttle=thr),
                throttle=thr)
        assert len(banner_kinds(live)) == 1

    def test_banner_clears_and_reconnected_message_shows_for_five_seconds(self, live):
        refresh(live, [_job('A', 'paused_auth', 1, 10, 1, 0)], _status(auth_required=True))
        assert live.wait_banner_kind == BANNER_AUTH

        refresh(live, [_job('A', 'in_progress', 4, 10, 4, 0)], _status())
        assert live.wait_banner_kind == BANNER_RECONNECTED
        assert banner_kinds(live) == ['banner:success']
        assert "Reconnected automatically." in texts(live.banner_holder)

        live._reconnected_until = time.time() - 1          # 5 s have passed
        refresh(live, [_job('A', 'in_progress', 5, 10, 5, 0)], _status())
        assert live.wait_banner_kind is None
        assert live.banner_holder.visible is False

    def test_no_banner_while_simply_running(self, live):
        refresh(live, RUNNING)
        assert live.banner_holder.visible is False and live.wait_banner_kind is None

    def test_banner_is_rebuilt_only_on_change(self, live):
        jobs = [_job('A', 'paused_auth', 1, 10, 1, 0)]
        refresh(live, jobs, _status(auth_required=True))
        first = live.banner_holder.controls[0]
        live.refresh_from_manager()
        assert live.banner_holder.controls[0] is first

    def test_refresh_without_manager_or_jobs_is_a_noop(self, screen):
        assert screen.refresh_from_manager() is False
        screen.migration_manager = Mock()
        assert screen.refresh_from_manager() is False
        screen.migration_manager.get_batch_progress.assert_not_called()

    def test_start_failure_is_an_error_banner_with_a_way_back(self, screen):
        screen.build()
        screen._fail_start("No playlists selected")
        assert "No playlists selected" in texts(screen.banner_holder)
        assert "Choose playlists" in texts(screen.banner_holder)


# ----------------------------------------------------------------------------
# reconnect
# ----------------------------------------------------------------------------

class TestReconnect:

    def _auth(self, live):
        refresh(live, [_job('A', 'paused_auth', 1, 10, 1, 0)], _status(auth_required=True))

    def test_without_a_hub_it_says_to_restart(self, live):
        self._auth(live)
        live._on_reconnect_click()
        assert "restart the app" in live.reconnect_status.value.lower()

    def test_success_swaps_the_client(self, live):
        self._auth(live)
        res = Mock(ok=True, client='new-client')
        live._on_reconnect_result(res)
        assert live.app_state['youtube_client'] == 'new-client'
        assert live.reconnect_status.value == "Reconnected."

    @pytest.mark.parametrize("code", ["no_extension", "signed_out", "network", "rate_limited"])
    def test_failures_are_explained_in_plain_language(self, live, code):
        self._auth(live)
        live._on_reconnect_result(Mock(ok=False, code=code))
        assert live.reconnect_status.value == MigrationProgressScreen.RECONNECT_MESSAGES[code]
        assert live.reconnect_button.disabled is False

    def test_click_runs_capture_off_the_ui_thread_and_disables_the_button(self, live):
        self._auth(live)
        hub = Mock()
        hub.request_capture.return_value = Mock(ok=True, client='c')
        live.app_state['capture_hub'] = hub
        with patch('src.ui.screens.migration_progress_screen.threading.Thread') as thread:
            live._on_reconnect_click()
            thread.return_value.start.assert_called_once()
        assert live.reconnect_button.disabled is True
        assert live.reconnect_status.value == "Reconnecting..."
        thread.call_args.kwargs['target']()     # run the worker body inline
        hub.request_capture.assert_called_once_with("reauth")
        assert live.app_state['youtube_client'] == 'c'


# ----------------------------------------------------------------------------
# pause / resume
# ----------------------------------------------------------------------------

class TestPauseResume:

    def test_pause_asks_the_engine_and_says_it_waits_for_the_playlist(self, live):
        refresh(live, RUNNING)
        live.on_pause_click(None)
        live.migration_manager.pause_migrations.assert_called_once()
        assert live.is_paused is True and live.mode == MODE_PAUSING
        assert "Pausing…" in texts(live.actions_row)
        assert find(live.actions_row, "pausing").tooltip == "Pausing after this playlist"
        assert find(live.actions_row, 'pause') is None

    def test_paused_once_the_playlist_has_finished(self, live):
        refresh(live, RUNNING, _status(is_paused=True))
        assert live.mode == MODE_PAUSING
        refresh(live, [_job('A', 'completed', 5, 5, 5, 0), _job('B', 'queued', 0, 5, 0, 0)],
                _status(is_paused=True))
        assert live.mode == MODE_PAUSED
        assert find(live.actions_row, 'resume') is not None
        assert find(live.actions_row, 'pause') is None
        assert live.now_block.visible is False          # nothing is "right now" while paused

    def test_resume_asks_the_engine_and_clears_the_paused_banner(self, live):
        refresh(live, [_job('A', 'queued', 5, 10, 5, 0)], _status(is_paused=True))
        assert live.wait_banner_kind == BANNER_PAUSED
        live.on_resume_click(None)
        live.migration_manager.resume_migrations.assert_called_once()
        assert live.is_paused is False and live.mode == MODE_RUNNING
        assert live.banner_holder.visible is False
        assert find(live.actions_row, 'pause') is not None

    def test_pause_and_resume_without_a_manager_do_nothing(self, screen):
        screen.build()
        screen.on_pause_click(None)
        screen.on_resume_click(None)
        assert screen.is_paused is False

    def test_pause_failure_is_shown_not_raised(self, live):
        live.migration_manager.pause_migrations.side_effect = RuntimeError("not started")
        live.on_pause_click(None)
        assert "Couldn't pause" in texts(live.banner_holder)


# ----------------------------------------------------------------------------
# stop
# ----------------------------------------------------------------------------

class TestStop:

    def test_stop_opens_the_confirm_dialog_with_the_design_copy(self, live):
        live.page.open = Mock()
        live.on_cancel_click(None)
        dialog = live.stop_dialog
        live.page.open.assert_called_once_with(dialog)   # the page manages it (and its barrier)
        text = texts(dialog)
        assert "Stop moving music?" in text
        assert ("Playlists already finished stay on YouTube Music. Anything half-finished stays "
                "half-finished. You can run it again later and the finished songs won't be "
                "duplicated.") in text
        assert "lost" not in text.lower()
        assert [a.text for a in dialog.actions] == ["Keep going", "Stop"]

    def test_keep_going_closes_the_dialog_and_leaves_the_job_alone(self, live):
        live.on_cancel_click(None)
        dialog = live.stop_dialog
        live._close_stop_dialog()
        assert dialog.open is False and live.stop_dialog is None   # released, can't linger
        live.migration_manager.cancel_all.assert_not_called()
        assert live.is_cancelled is False

    def test_confirm_cancels_every_job_stops_the_engine_and_returns_to_choose(self, live):
        live.app_state['migration_manager'] = live.migration_manager
        live.on_cancel_click(None)
        dialog = live.stop_dialog
        confirm = dialog.actions[1]
        with patch.object(live, 'navigate_to') as nav:
            confirm.on_click(None)
            from src.ui.screens.playlist_selection_screen import PlaylistSelectionScreen
            nav.assert_called_once()
            assert nav.call_args[0][0] is PlaylistSelectionScreen
        live.migration_manager.cancel_all.assert_called_once_with(force=True)
        live.migration_manager.stop.assert_called_once()
        assert live.is_cancelled is True
        assert live.app_state['migration_manager'] is None    # background survival sees no job
        assert dialog.open is False and live.stop_dialog is None

    def test_a_cancelled_screen_stops_polling_and_ignores_completion(self, live):
        live._handle_cancel_confirmed()
        live._schedule_poll.reset_mock()
        with patch.object(live, 'navigate_to') as nav:
            live.on_migration_complete(batch=_batch([_job('A', 'completed', 1, 1, 1, 0)]))
            nav.assert_not_called()
        live._schedule_poll()
        assert live.is_cancelled is True

    def test_stop_always_leaves_even_if_the_engine_errors(self, live):
        """Was: an error kept the user on Move with a banner. Stop must always
        get the user out; the engine's own error is logged."""
        live.migration_manager.cancel_all.side_effect = RuntimeError("db locked")
        with patch.object(live, 'navigate_to') as nav:
            live._handle_cancel_confirmed()
        nav.assert_called_once()


# ----------------------------------------------------------------------------
# multi-playlist completion and the hand-off to S4
# ----------------------------------------------------------------------------

DONE_JOBS = [_job('Rock Classics', 'completed', 50, 50, 48, 2, ids=['yt1']),
             _job('Pop Hits', 'completed', 30, 30, 30, 0, ids=['yt2a', 'yt2b'])]


class TestCompletion:

    def test_all_done_shows_the_full_bar_and_hides_the_buttons(self, live):
        assert refresh(live, DONE_JOBS) is True
        assert live.mode == MODE_COMPLETE
        assert live.progress_bar.value == 1.0
        assert live.bar_label.value == "80 of 80 songs · 100%"
        assert live.actions_row.controls == []
        assert live.time_text.value == "All done. Opening your results…"

    def test_all_done_hands_off_to_results_with_aggregates(self, live):
        refresh(live, DONE_JOBS)
        with patch.object(live, 'navigate_to') as nav:
            live.on_migration_complete(batch=live.last_batch)
            from src.ui.screens.results_screen import ResultsScreen
            nav.assert_called_once()
            assert nav.call_args[0][0] is ResultsScreen
        r = live.app_state['migration_results']
        assert (r['total_playlists'], r['total_tracks'], r['matched_count'], r['failed_count']) == (2, 80, 78, 2)
        assert r['playlists_created'] == 3 and r['failed_playlists'] == 0 and r['duration'] > 0
        per = live.app_state['playlist_results']
        assert [p['name'] for p in per] == ['Rock Classics', 'Pop Hits']
        assert per[0]['youtube_playlist_url'].endswith('list=yt1') and per[1]['shard_count'] == 2

    def test_hold_then_go_after_two_seconds(self, live):
        with patch('src.ui.screens.migration_progress_screen.threading.Timer') as timer_cls:
            live._finish({'all_done': True, 'jobs': []})
            timer_cls.assert_called_once()
            assert timer_cls.call_args[0][0] == MigrationProgressScreen.COMPLETION_DELAY_SECONDS == 2.0
            assert timer_cls.call_args[0][1] == live.on_migration_complete
            timer_cls.return_value.start.assert_called_once()
        assert live.is_complete is True
        with patch('src.ui.screens.migration_progress_screen.threading.Timer') as timer_cls:
            live._finish({'all_done': True, 'jobs': []})
            timer_cls.assert_not_called()

    def test_poll_cycle_finishes_once_all_jobs_terminal(self, live):
        running = _batch([_job('Rock Classics', 'in_progress', 20, 50, 19, 1), _job('Pop Hits', 'queued', 0, 30, 0, 0)])
        done = _batch([_job('Rock Classics', 'completed', 50, 50, 48, 2, ids=['a']),
                       _job('Pop Hits', 'failed', 12, 30, 11, 1, ids=['b'], error='boom')])
        live.migration_manager.get_batch_progress.side_effect = [running, running, done]
        with patch.object(live, '_finish') as finish:
            live._poll_status()
            live._poll_status()
            assert finish.call_count == 0
            assert live._schedule_poll.call_count == 2
            live._poll_status()
            finish.assert_called_once()
            assert finish.call_args[0][0]['all_done'] is True    # a failed job is still terminal

    def test_single_playlist_still_completes(self, live):
        live.job_ids = ['job-Only']
        assert refresh(live, [_job('Only', 'completed', 14, 14, 14, 0, ids=['yt'])]) is True
        assert live.progress_bar.value == 1.0
        with patch.object(live, 'navigate_to') as nav:
            live.on_migration_complete(batch=live.last_batch)
            nav.assert_called_once()
        assert live.app_state['migration_results']['total_tracks'] == 14

    def test_failed_job_is_counted_in_results(self, live):
        refresh(live, [_job('A', 'completed', 5, 5, 5, 0), _job('B', 'failed', 3, 9, 3, 0, error='x')])
        with patch.object(live, 'navigate_to'):
            live.on_migration_complete(batch=live.last_batch)
        assert live.app_state['migration_results']['failed_playlists'] == 1
        assert live.app_state['playlist_results'][1]['status'] == 'failed'

    def test_without_a_batch_it_falls_back_to_screen_counters(self, screen):
        screen.total_playlists, screen.total_tracks = 1, 12
        screen.matched_count, screen.failed_count = 12, 0
        screen.start_time = time.time()
        with patch.object(screen, 'navigate_to'):
            screen.on_migration_complete()
        assert screen.app_state['migration_results']['matched_count'] == 12
        assert screen.app_state['playlist_results'] == []

    def test_a_paused_auth_batch_is_not_complete(self, live):
        assert refresh(live, [_job('A', 'paused_auth', 1, 10, 1, 0)], _status(auth_required=True)) is False
        assert live.is_complete is False


# ----------------------------------------------------------------------------
# start-up wiring
# ----------------------------------------------------------------------------

class TestStartMigration:

    def _start(self, screen, fake_manager):
        screen.show_error = Mock()
        screen._schedule_poll = Mock()
        with patch('src.ui.screens.migration_progress_screen.MigrationManager', return_value=fake_manager):
            asyncio.run(screen.start_migration())

    def test_publishes_the_manager_to_app_state(self, screen, app_state):
        """main.py's close-with-job and sleep inhibition read this key (contract §4.3)."""
        screen.build()
        fake = Mock()
        fake.migrate_playlists.return_value = ['job1']
        assert app_state.get('migration_manager') is None
        self._start(screen, fake)
        assert app_state['migration_manager'] is fake and screen.migration_manager is fake
        fake.start.assert_called_once()

    def test_begins_polling_and_records_job_ids(self, screen, app_state):
        screen.build()
        fake = Mock()
        fake.migrate_playlists.return_value = ['j1', 'j2']
        self._start(screen, fake)
        assert screen.job_ids == ['j1', 'j2'] and app_state['migration_job_ids'] == ['j1', 'j2']
        screen._schedule_poll.assert_called_once()

    def test_attaches_the_capture_hub_for_silent_reconnect(self, screen, app_state):
        screen.build()
        app_state['capture_hub'] = Mock()
        fake = Mock()
        fake.migrate_playlists.return_value = ['j1']
        self._start(screen, fake)
        app_state['capture_hub'].attach_engine.assert_called_once_with(fake)

    def test_nothing_queued_tells_the_user_and_does_not_poll(self, screen):
        screen.build()
        fake = Mock()
        fake.migrate_playlists.return_value = []
        self._start(screen, fake)
        assert "Nothing to migrate" in texts(screen.banner_holder)
        screen._schedule_poll.assert_not_called()

    @pytest.mark.parametrize("missing,message", [
        ('selected_playlists', "No playlists selected for migration"),
        ('spotify_client', "Spotify client not initialized"),
        ('youtube_client', "YouTube Music client not initialized"),
        ('cache_manager', "Cache manager not initialized"),
    ])
    def test_missing_prerequisites_are_reported(self, screen, app_state, missing, message):
        screen.build()
        del app_state[missing]
        self._start(screen, Mock())
        assert message in texts(screen.banner_holder)

    def test_resume_mode_tracks_existing_jobs_without_requeueing(self, mock_page, app_state):
        app_state['resume_job_ids'] = ['j1', 'j2']
        existing = Mock()
        app_state['migration_manager'] = existing
        s = MigrationProgressScreen(mock_page, app_state)
        s.build()
        s._schedule_poll = Mock()
        asyncio.run(s.start_migration())
        existing.migrate_playlists.assert_not_called()
        assert s.job_ids == ['j1', 'j2']
        s._schedule_poll.assert_called_once()


# ----------------------------------------------------------------------------
# first-close toast (main.py hook)
# ----------------------------------------------------------------------------

class TestBackgroundToast:

    def test_build_installs_the_hook_main_calls(self, screen, app_state):
        screen.build()
        assert app_state['on_hidden_to_background'] == screen._on_hidden_to_background

    def test_first_hide_shows_the_tray_toast_once(self, screen, app_state):
        screen.build()
        with patch('src.ui.screens.migration_progress_screen.kit.toast') as toast:
            app_state['on_hidden_to_background']('tray')
            app_state['on_hidden_to_background']('tray')
            toast.assert_called_once_with(
                screen.page, "Still running in the background. Find me in the system tray.")

    def test_minimized_fallback_does_not_mention_the_tray(self, screen):
        screen.build()
        with patch('src.ui.screens.migration_progress_screen.kit.toast') as toast:
            screen._on_hidden_to_background('minimized')
            assert "tray" not in toast.call_args[0][1]

    def test_hook_is_released_when_leaving_the_screen(self, live):
        with patch.object(live, 'navigate_to'):
            live.on_migration_complete(batch=_batch(DONE_JOBS))
        assert live.app_state['on_hidden_to_background'] is None


class TestStopDoubleClick:
    """Release test blocker: double-clicking Stop left a second modal dialog
    that froze the window. The first fix removed the dialog from the overlay
    by hand, which left its barrier (a near-opaque white sheet) over the next
    screen on a real machine; the dialog now goes through page.open/close."""

    def test_a_second_click_opens_no_second_dialog(self, live):
        live.page.open = Mock()
        live.on_cancel_click()
        live.on_cancel_click()
        live.page.open.assert_called_once()

    def test_the_dialog_is_opened_and_closed_by_the_page(self, live):
        live.page.open, live.page.close = Mock(), Mock()
        live.page.overlay = []
        live.on_cancel_click()
        dialog = live.page.open.call_args.args[0]
        live._close_stop_dialog()
        live.page.close.assert_called_once_with(dialog)
        assert live.page.overlay == []              # never added or removed by hand
        live.on_cancel_click()                      # can be opened again afterwards
        assert live.page.open.call_count == 2

    def test_confirming_closes_the_dialog_and_ignores_late_clicks(self, live):
        live.page.open, live.page.close = Mock(), Mock()
        live.on_cancel_click()
        with patch.object(live, 'navigate_to'):
            live._handle_cancel_confirmed()
            live.on_cancel_click()                  # a late click while leaving
        live.page.close.assert_called_once()
        live.page.open.assert_called_once()


class TestPauseOnlyWhenSomethingWaits:
    def test_single_playlist_has_no_pause_button(self, live):
        live.total_playlists = 1
        refresh(live, [_job('A', 'in_progress', 2, 10, 2, 0)])
        assert find(live.actions_row, 'pause') is None
        assert find(live.actions_row, 'stop') is not None

    def test_pause_appears_while_another_playlist_waits(self, live):
        refresh(live, [_job('A', 'in_progress', 2, 10, 2, 0), _job('B', 'queued', 0, 5, 0, 0)])
        assert find(live.actions_row, 'pause') is not None

    def test_pause_goes_when_the_last_playlist_starts(self, live):
        refresh(live, [_job('A', 'completed', 5, 5, 5, 0), _job('B', 'in_progress', 1, 5, 1, 0)])
        assert find(live.actions_row, 'pause') is None

    def test_footer_slot_has_one_width_for_pause_pausing_resume(self, live):
        refresh(live, [_job('A', 'in_progress', 2, 10, 2, 0), _job('B', 'queued', 0, 5, 0, 0)])
        widths = {find(live.actions_row, 'pause').width}
        live.on_pause_click(None)
        widths.add(find(live.actions_row, 'pausing').width)
        refresh(live, [_job('A', 'completed', 5, 5, 5, 0), _job('B', 'queued', 0, 5, 0, 0)],
                _status(is_paused=True))
        widths.add(find(live.actions_row, 'resume').width)
        assert widths == {live.PAUSE_SLOT_WIDTH}
