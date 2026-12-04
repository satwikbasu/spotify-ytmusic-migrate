"""Tests for the redesigned S4 Done screen (ResultsScreen) and its
"Songs we couldn't find" view. Failed-song tests use a real temporary SQLite
CacheManager, not mocks."""

import csv
from unittest.mock import Mock, patch

import flet as ft
import pytest

from src.ui.screens.results_screen import (
    ResultsScreen, plain_error, REASON_CATALOGUE, REASON_STOPPED, ALL_PLAYLISTS,
)
from src.utils.cache_manager import CacheManager


# ------------------------------------------------------------------ helpers

def walk(control):
    """Yield every control in a tree."""
    yield control
    for attr in ('content', 'controls', 'items'):
        child = getattr(control, attr, None)
        if child is None:
            continue
        for item in (child if isinstance(child, list) else [child]):
            if isinstance(item, ft.Control):
                yield from walk(item)


def texts(control):
    out = []
    for c in walk(control):
        if isinstance(c, ft.Text) and c.value:
            out.append(c.value)
        elif hasattr(c, 'text') and isinstance(getattr(c, 'text'), str) and c.text:
            out.append(c.text)
    return out


def find(control, data):
    return [c for c in walk(control) if getattr(c, 'data', None) == data]


def button(control, label):
    for c in walk(control):
        if getattr(c, 'text', None) == label:
            return c
    raise AssertionError(f"no button {label!r} in {texts(control)}")


@pytest.fixture
def page():
    p = Mock(spec=ft.Page)
    p.overlay = []
    p.update = Mock()
    p.width = 1100
    return p


@pytest.fixture
def cache(tmp_path):
    cm = CacheManager(str(tmp_path / "cache.db"))
    yield cm
    cm.close() if hasattr(cm, 'close') else None


def fail(cache, pid, n, name, artist='An Artist', reason='No match found above threshold', pos=0):
    cache.record_failed_track(pid, {'id': n, 'name': name, 'artists': [artist]}, reason, pos)


def result(name, total, matched, status='completed', ids=('a',), error=None, pid=None):
    r = {'name': name, 'status': status, 'total_tracks': total, 'matched_tracks': matched,
         'failed_count': total - matched, 'failed_tracks': [], 'youtube_playlist_ids': list(ids),
         'shard_count': len(ids), 'error_message': error}
    if pid:
        r['playlist_id'] = pid
    return r


def state(cache, results, failed=None, created=0, failed_playlists=0, duration=600, **extra):
    total = sum(r['total_tracks'] for r in results)
    matched = sum(r['matched_tracks'] for r in results)
    st = {
        'migration_results': {
            'total_playlists': len(results), 'total_tracks': total, 'matched_count': matched,
            'failed_count': total - matched if failed is None else failed,
            'playlists_created': created, 'failed_playlists': failed_playlists, 'duration': duration,
        },
        'playlist_results': results,
        'selected_playlists': [{'id': f'pl{i}', 'name': r['name'], 'tracks_count': r['total_tracks']}
                               for i, r in enumerate(results)],
        'cache_manager': cache,
    }
    st.update(extra)
    return st


@pytest.fixture
def gaps_screen(page, cache):
    fail(cache, 'pl0', 's1', 'Night Drive', 'Mira', pos=0)
    fail(cache, 'pl0', 's2', 'Paper Hearts', 'Juno', pos=1)
    fail(cache, 'pl1', 's3', 'Midnight Static', 'Mira', pos=0)
    results = [result('Rock', 50, 48, pid='pl0'), result('Pop', 20, 19, pid='pl1')]
    return ResultsScreen(page, state(cache, results))


# ------------------------------------------------------------------ initialization (kept)

class TestInit:
    def test_extracts_totals_and_rate(self, page, cache):
        st = state(cache, [result('A', 100, 95)], failed=5, duration=600)
        s = ResultsScreen(page, st)
        assert (s.total_playlists, s.total_tracks, s.matched_count, s.failed_count) == (1, 100, 95, 5)
        assert s.duration == 600 and s.success_rate == 0.95

    def test_empty_app_state(self, page):
        s = ResultsScreen(page, {})
        assert s.total_tracks == 0 and s.success_rate == 0.0 and s.failures == []
        assert s.title == "Done!"
        assert s.build() is not None

    def test_is_full_screen(self):
        assert ResultsScreen.FULL_SCREEN is True

    def test_all_tracks_failed_builds(self, page):
        s = ResultsScreen(page, {'migration_results': {
            'total_playlists': 1, 'total_tracks': 10, 'matched_count': 0, 'failed_count': 10, 'duration': 100}})
        assert s.success_rate == 0.0
        assert "10 songs couldn't be found on YouTube Music" in texts(s.build())


# ------------------------------------------------------------------ title / summary math

class TestTitleAndSummary:
    def test_done(self, page, cache):
        s = ResultsScreen(page, state(cache, [result('A', 10, 10)]))
        assert s.title == "Done!"
        assert not find(s.build(), "missing-row")

    def test_done_with_gaps(self, gaps_screen):
        assert gaps_screen.title == "Done, with a few gaps"

    def test_stopped_early_singular_and_plural(self, page, cache):
        one = ResultsScreen(page, state(cache, [result('A', 10, 10), result('B', 10, 3, 'failed')]))
        assert one.title == "Finished, but 1 playlist stopped early"
        two = ResultsScreen(page, state(cache, [result('A', 10, 3, 'failed'), result('B', 10, 3, 'failed')]))
        assert two.title == "Finished, but 2 playlists stopped early"

    def test_stopped_wins_over_gaps(self, page, cache):
        s = ResultsScreen(page, state(cache, [result('A', 10, 9), result('B', 10, 3, 'failed')]))
        assert s.title.startswith("Finished, but")

    def test_failed_playlists_count_used_without_result_rows(self, page):
        s = ResultsScreen(page, {'migration_results': {
            'total_playlists': 3, 'total_tracks': 9, 'matched_count': 9, 'failed_count': 0,
            'failed_playlists': 2, 'duration': 5}})
        assert s.title == "Finished, but 2 playlists stopped early"

    def test_headline_math(self, page, cache):
        # 2 jobs, one stopped: "1 playlist moved"; 1,500 of 2,000 -> 75%
        s = ResultsScreen(page, state(cache, [result('A', 1000, 1000), result('B', 1000, 500, 'failed')]))
        assert s.moved_count == 1
        assert s.headline == "1 playlist moved · 1,500 of 2,000 songs (75%)"

    def test_headline_floors_percentage(self, page, cache):
        s = ResultsScreen(page, state(cache, [result('A', 3, 2), result('B', 3, 3)]))
        assert s.headline.endswith("(83%)")  # 5/6 = 83.3

    def test_split_note_only_when_created_differs(self, page, cache):
        results = [result('A', 6000, 6000, ids=('a', 'b')), result('B', 10, 10)]
        with_split = ResultsScreen(page, state(cache, results, created=3))
        assert any(t.startswith("Created 3 YouTube Music playlists") for t in texts(with_split.build()))
        no_split = ResultsScreen(page, state(cache, results, created=2))
        assert not find(no_split.build(), "split-note")
        unknown = ResultsScreen(page, state(cache, results, created=0))
        assert not find(unknown.build(), "split-note")

    def test_took_formats(self, page, cache):
        def took(sec, **kw):
            return ResultsScreen(page, state(cache, [result('A', 1, 1)], duration=sec, **kw)).took_text
        assert took(45) == "Took 45 seconds"
        assert took(60) == "Took 1 minute"
        assert took(2520) == "Took 42 minutes"
        assert took(3600) == "Took 1 hour"
        assert took(4 * 3600 + 52 * 60) == "Took 4 hours 52 minutes"

    def test_took_across_sessions(self, page, cache):
        st = state(cache, [result('A', 1, 1)], duration=5 * 3600 + 600)
        st['migration_results']['sessions'] = 2
        assert ResultsScreen(page, st).took_text == "Took 5 hours 10 minutes across 2 sessions"

    def test_persisted_duration_replaces_process_duration(self, page, cache):
        manager = Mock()
        manager.get_batch_progress.return_value = {'duration_seconds': 7200}
        manager.get_all_jobs.return_value = []
        manager.get_failed_tracks.return_value = []
        s = ResultsScreen(page, state(cache, [result('A', 1, 1)], duration=5,
                                      migration_manager=manager, migration_job_ids=['j1']))
        assert s.duration == 7200 and s.took_text == "Took 2 hours"

    def test_missing_row_copy_and_actions(self, gaps_screen):
        tree = gaps_screen.build()
        row = find(tree, "missing-row")[0]
        t = texts(row)
        assert "3 songs couldn't be found on YouTube Music" in t or \
            f"{gaps_screen.failed_count} songs couldn't be found on YouTube Music" in t
        assert "Usually these simply aren't in YouTube Music's catalogue." in t
        assert {"View", "Save a report"} <= set(t)

    def test_save_report_moves_to_footer_when_nothing_missing(self, page, cache):
        tree = ResultsScreen(page, state(cache, [result('A', 5, 5)])).build()
        assert "Save a report" in texts(find(tree, "footer")[0])
        gaps = ResultsScreen(page, state(cache, [result('A', 5, 4)])).build()
        assert "Save a report" not in texts(find(gaps, "footer")[0])

    def test_footer_actions(self, gaps_screen):
        footer = find(gaps_screen.build(), "footer")[0]
        t = texts(footer)
        assert "Migrate more playlists" in t and "Open YouTube Music" in t

    def test_no_stepper_shown(self, gaps_screen):
        assert not find(gaps_screen.build(), "stepper")


# ------------------------------------------------------------------ per-playlist rows

class TestPlaylistRows:
    def test_count_split_and_links(self, page, cache):
        r = result('Big', 6340, 6248, ids=('x1', 'x2'))
        s = ResultsScreen(page, state(cache, [r], created=2))
        row = find(s.build(), "playlist:Big")[0]
        t = texts(row)
        assert "6,248/6,340" in t and "· split into 2" in t
        assert "(1)" in t and "(2)" in t and "Open" in t
        with patch('webbrowser.open') as op:
            button(row, "(2)").on_click(None)
            op.assert_called_once_with("https://music.youtube.com/playlist?list=x2")
            op.reset_mock()
            button(row, "Open").on_click(None)
            op.assert_called_once_with("https://music.youtube.com/playlist?list=x1")

    def test_unsplit_has_no_part_links(self, page, cache):
        s = ResultsScreen(page, state(cache, [result('Small', 10, 10)]))
        t = texts(find(s.build(), "playlist:Small")[0])
        assert "(1)" not in t and not any("split into" in x for x in t)

    def test_stopped_row_shows_plain_error(self, page, cache):
        r = result('Road', 142, 57, 'failed', error="HTTP 400: something technical {json}")
        s = ResultsScreen(page, state(cache, [r]))
        t = texts(find(s.build(), "playlist:Road")[0])
        assert "57/142" in t
        assert "· stopped early: YouTube Music wouldn't create this playlist" in t
        assert not any("json" in x for x in t)

    def test_row_without_url_opens_library(self, page, cache):
        r = result('NoId', 5, 5, ids=())
        s = ResultsScreen(page, state(cache, [r]))
        with patch('webbrowser.open') as op:
            button(find(s.build(), "playlist:NoId")[0], "Open").on_click(None)
            op.assert_called_once_with("https://music.youtube.com/library/playlists")

    def test_row_with_legacy_url_field(self, page, cache):
        r = result('Old', 5, 5, ids=())
        r['youtube_playlist_url'] = 'https://music.youtube.com/playlist?list=zz'
        s = ResultsScreen(page, state(cache, [r]))
        assert s._playlist_url(r) == 'https://music.youtube.com/playlist?list=zz'

    def test_incomplete_result_dict_renders(self, page, cache):
        s = ResultsScreen(page, state(cache, [result('A', 1, 1)]))
        assert s._build_playlist_row({'name': 'Test'}) is not None

    @pytest.mark.parametrize("msg,expected", [
        ("YouTube Music sign-in expired - reconnect", "your YouTube Music sign-in expired"),
        ("HTTP 429 too many requests", "YouTube Music asked us to slow down"),
        ("weird", "YouTube Music wouldn't create this playlist"),
        (None, "YouTube Music wouldn't create this playlist"),
    ])
    def test_plain_error(self, msg, expected):
        assert plain_error(msg) == expected


# ------------------------------------------------------------------ not-found data

class TestFailureLoading:
    def test_reads_outstanding_failures_from_real_db(self, gaps_screen):
        songs = [(f['song'], f['artist'], f['playlist']) for f in gaps_screen.failures]
        assert ('Night Drive', 'Mira', 'Rock') in songs
        assert ('Midnight Static', 'Mira', 'Pop') in songs
        assert len(songs) == 3

    def test_sorted_by_song(self, gaps_screen):
        names = [f['song'] for f in gaps_screen.failures]
        assert names == sorted(names, key=str.casefold)

    def test_resolved_failures_are_not_listed(self, page, cache):
        fail(cache, 'pl0', 's1', 'Gone Later')
        fail(cache, 'pl0', 's2', 'Still Missing')
        cache.resolve_failed_track('pl0', 's1')
        s = ResultsScreen(page, state(cache, [result('Rock', 10, 8, pid='pl0')]))
        assert [f['song'] for f in s.failures] == ['Still Missing']

    def test_reason_flag_follows_playlist_status(self, page, cache):
        fail(cache, 'pl0', 's1', 'A song')
        fail(cache, 'pl1', 's2', 'B song')
        results = [result('Fine', 10, 9), result('Broke', 10, 4, 'failed', error='x')]
        s = ResultsScreen(page, state(cache, results))
        flags = {f['song']: f['stopped'] for f in s.failures}
        assert flags == {'A song': False, 'B song': True}

    def test_uses_manager_with_job_ids_and_its_playlist_names(self, page, cache):
        manager = Mock()
        manager.get_all_jobs.return_value = []
        manager.get_failed_tracks.return_value = [
            {'playlist_id': 'p', 'playlist_name': 'Via manager', 'name': 'S', 'artist': 'A', 'reason': 'r'}]
        s = ResultsScreen(page, state(cache, [result('X', 1, 0)], migration_manager=manager,
                                      migration_job_ids=['j1', 'j2']))
        manager.get_failed_tracks.assert_called_once_with(job_ids=['j1', 'j2'])
        assert s.failures[0]['playlist'] == 'Via manager'

    def test_manager_error_gives_empty_list(self, page, cache):
        manager = Mock()
        manager.get_all_jobs.return_value = []
        manager.get_failed_tracks.side_effect = RuntimeError("db gone")
        s = ResultsScreen(page, state(cache, [result('X', 1, 0)], migration_manager=manager))
        assert s.failures == []

    def test_falls_back_to_result_failed_tracks_when_db_empty(self, page):
        r = result('Old', 2, 0)
        r['failed_tracks'] = [{'name': 'Legacy', 'artist': 'Z', 'failure_reason': 'No match', 'id': 'q'}]
        s = ResultsScreen(page, {'playlist_results': [r], 'migration_results': {'failed_count': 1}})
        assert [(f['song'], f['playlist']) for f in s.failures] == [('Legacy', 'Old')]


# ------------------------------------------------------------------ not-found view

def open_view(screen):
    screen.build()
    screen.on_view_not_found_click()
    return screen._root


@pytest.fixture
def many(page, cache):
    """150 failures over three playlists; the middle one stopped early."""
    names = ['Liked', 'Road trip 2019', 'Gym']
    for i in range(150):
        pid = f'pl{i % 3}'
        fail(cache, pid, f's{i}', f'Song {i:03d}', 'Night Owl' if i % 10 == 0 else 'Someone', pos=i)
    results = [result(names[0], 100, 50, pid='pl0'),
               result(names[1], 100, 50, 'failed', error='x', pid='pl1'),
               result(names[2], 100, 50, pid='pl2')]
    return ResultsScreen(page, state(cache, results, failed=100))


class TestNotFoundView:
    def test_view_button_switches_view_and_back_returns(self, gaps_screen):
        gaps_screen.build()
        button(gaps_screen._root, "View").on_click(None)
        t = texts(gaps_screen._root)
        assert "Songs we couldn't find" in t and gaps_screen.view == 'notfound'
        button(gaps_screen._root, "Back to results").on_click(None)
        assert gaps_screen.view == 'results'
        assert "Done, with a few gaps" in texts(gaps_screen._root)

    def test_app_bar_back_arrow_returns(self, gaps_screen):
        root = open_view(gaps_screen)
        find(root, "back")[0].on_click(None)
        assert gaps_screen.view == 'results'

    def test_lists_every_row_with_columns_and_count(self, gaps_screen):
        root = open_view(gaps_screen)
        t = texts(root)
        assert {"Song", "Artist", "Playlist", "Reason"} <= set(t)
        assert {"Night Drive", "Paper Hearts", "Midnight Static"} <= set(t)
        assert len(find(root, "nf-row")) == 3 and "3 songs" in t
        assert REASON_CATALOGUE in t and REASON_STOPPED not in t

    def test_hundreds_of_rows_in_a_scrolling_list_with_fixed_chrome(self, many):
        root = open_view(many)
        assert len(find(root, "nf-row")) == 150
        lst = find(root, "nf-list")[0]
        assert any(isinstance(c, ft.ListView) for c in walk(lst))
        # header, toolbar and footer live outside the scrolling list
        assert find(root, "app-bar") and find(root, "nf-toolbar") and find(root, "nf-footer")
        assert not find(lst, "nf-footer") and not find(lst, "nf-toolbar")

    def test_both_reasons(self, many):
        root = open_view(many)
        t = texts(root)
        assert REASON_CATALOGUE in t and REASON_STOPPED in t
        assert len(find(root, "reason:stopped")) == 50

    def test_search_filters_song_or_artist_case_insensitively(self, many):
        open_view(many)
        many._on_nf_query(Mock(data="NIGHT"))
        assert len(find(many._root, "nf-row")) == 15
        assert many._nf_count.value == "Showing 15 of 150 songs"
        many._on_nf_query(Mock(data="song 007"))
        rows = find(many._root, "nf-row")
        assert len(rows) == 1 and "Song 007" in texts(rows[0])

    def test_playlist_filter_and_count_label(self, many):
        open_view(many)
        many._on_nf_playlist('Road trip 2019')
        rows = find(many._root, "nf-row")
        assert len(rows) == 50
        assert all(REASON_STOPPED in texts(r) for r in rows)
        assert many._nf_count.value == "Showing 50 of 150 songs"
        assert many._nf_pl_label.value == "Road trip 2019 (50)"

    def test_filter_menu_lists_all_and_per_playlist_counts(self, many):
        root = open_view(many)
        menu = find(root, "pl-menu")[0]
        labels = [i.text for i in menu.items]
        assert labels[0] == "All playlists (150)"
        assert sorted(labels[1:]) == ["Gym (50)", "Liked (50)", "Road trip 2019 (50)"]

    def test_search_and_filter_combine(self, many):
        open_view(many)
        many._on_nf_playlist('Liked')
        many._on_nf_query(Mock(data="night"))
        rows = find(many._root, "nf-row")
        assert all("Liked" in texts(r) for r in rows) and 0 < len(rows) < 15

    def test_no_results_state_with_clear(self, many):
        open_view(many)
        many._on_nf_query(Mock(data="bossa nova"))
        box = find(many._root, "nf-no-match")[0]
        assert "No songs match 'bossa nova'." in texts(box)
        assert many._nf_count.value == "Showing 0 of 150 songs"
        button(box, "Clear search").on_click(None)
        assert many.nf_query == '' and many.nf_playlist == ALL_PLAYLISTS
        assert len(find(many._root, "nf-row")) == 150

    def test_no_results_names_the_playlist(self, many):
        open_view(many)
        many._on_nf_playlist('Gym')
        many._on_nf_query(Mock(data="zzz"))
        assert "No songs match 'zzz' in Gym." in texts(find(many._root, "nf-no-match")[0])

    def test_empty_state_has_no_search_or_save(self, page, cache):
        s = ResultsScreen(page, state(cache, [result('A', 5, 5)]))
        root = open_view(s)
        assert "Every song was found on YouTube Music." in texts(root)
        assert not find(root, "search-box") and not find(root, "nf-head")
        assert "Save a report" not in texts(find(root, "nf-footer")[0])
        assert "Back to results" in texts(find(root, "nf-footer")[0])

    def test_footer_save_a_report_opens_picker(self, many):
        root = open_view(many)
        many.file_picker = Mock()
        button(find(root, "nf-footer")[0], "Save a report").on_click(None)
        many.file_picker.save_file.assert_called_once()

    def test_opening_view_resets_filters(self, many):
        open_view(many)
        many._on_nf_query(Mock(data="x"))
        many._on_back_to_results()
        many.on_view_not_found_click()
        assert many.nf_query == '' and many.nf_playlist == ALL_PLAYLISTS

    def test_narrow_window_narrows_the_column(self, many):
        many.page.width = 860
        assert many._nf_width() == 812
        many.page.width = 1400
        assert many._nf_width() == 960


# ------------------------------------------------------------------ CSV report

def read_csv(path):
    with open(path, encoding='utf-8', newline='') as f:
        return list(csv.reader(f))


class TestCsvReport:
    def test_header_keeps_original_columns_and_adds_reason(self, gaps_screen, tmp_path):
        out = tmp_path / "r.csv"
        gaps_screen._export_csv_report(str(out))
        header = read_csv(out)[0]
        assert header[:7] == ['Playlist Name', 'Track Name', 'Artist', 'Spotify ID',
                              'YouTube Video ID', 'Confidence', 'Status']
        assert header[7] == 'Reason'

    def test_includes_every_failed_song_with_reason(self, gaps_screen, tmp_path):
        out = tmp_path / "r.csv"
        gaps_screen._export_csv_report(str(out))
        failed = [r for r in read_csv(out) if r[6] == 'Failed']
        assert len(failed) == 3
        by_song = {r[1]: r for r in failed}
        assert by_song['Night Drive'][0] == 'Rock' and by_song['Night Drive'][2] == 'Mira'
        # The report is read by people: the engine's reason in plain words.
        assert by_song['Night Drive'][7] == "Not in YouTube Music's catalogue"

    def test_stopped_playlist_gets_a_line_and_its_songs_a_stopped_reason(self, page, cache, tmp_path):
        fail(cache, 'pl0', 's1', 'Left behind')
        results = [result('Broke', 10, 4, 'failed', error='x', pid='pl0')]
        s = ResultsScreen(page, state(cache, results))
        out = tmp_path / "r.csv"
        s._export_csv_report(str(out))
        rows = read_csv(out)
        assert ['Broke', 'Left behind', 'An Artist', 's1', '', '0.0', 'Failed', REASON_STOPPED] in rows
        stopped = [r for r in rows if r[6] == 'Stopped early']
        assert len(stopped) == 1 and stopped[0][0] == 'Broke'

    def test_matched_details_still_exported(self, gaps_screen, tmp_path):
        gaps_screen.results[0]['matched_tracks_details'] = [
            {'name': 'T1', 'artist': 'A1', 'spotify_id': 'sp1', 'youtube_video_id': 'yt1', 'confidence': 95.5}]
        out = tmp_path / "r.csv"
        gaps_screen._export_csv_report(str(out))
        assert ['Rock', 'T1', 'A1', 'sp1', 'yt1', '95.5', 'Success', ''] in read_csv(out)

    def test_report_ignores_search_filter(self, many, tmp_path):
        open_view(many)
        many._on_nf_query(Mock(data="night"))
        out = tmp_path / "r.csv"
        many._export_csv_report(str(out))
        assert len([r for r in read_csv(out) if r[6] == 'Failed']) == 150

    def test_save_click_opens_picker(self, gaps_screen):
        gaps_screen.file_picker = Mock()
        gaps_screen.on_export_report_click(Mock())
        gaps_screen.file_picker.save_file.assert_called_once()
        assert gaps_screen.file_picker.save_file.call_args.kwargs['file_name'] == "migration_report.csv"

    def test_save_click_without_picker_shows_error(self, gaps_screen):
        gaps_screen.file_picker = None
        with patch.object(gaps_screen, 'show_error') as err:
            gaps_screen.on_export_report_click(Mock())
            err.assert_called_once()

    def test_picker_result_writes_file_and_toasts(self, gaps_screen, tmp_path):
        out = tmp_path / "x.csv"
        with patch('src.ui.screens.results_screen.kit.toast') as toast:
            gaps_screen._handle_file_picker_result(Mock(path=str(out)))
            assert out.exists() and toast.call_args[0][2] == "success"

    def test_picker_cancel_does_nothing(self, gaps_screen):
        with patch('src.ui.screens.results_screen.kit.toast') as toast:
            gaps_screen._handle_file_picker_result(Mock(path=None))
            toast.assert_not_called()

    def test_picker_write_error_toasts_error(self, gaps_screen, tmp_path):
        with patch('src.ui.screens.results_screen.kit.toast') as toast:
            gaps_screen._handle_file_picker_result(Mock(path=str(tmp_path / "no" / "dir" / "x.csv")))
            assert toast.call_args[0][2] == "error"


# ------------------------------------------------------------------ browser / navigation

class TestBrowserOpening:
    def test_open_playlist(self, gaps_screen):
        with patch('webbrowser.open') as op:
            gaps_screen.on_open_playlist_click('https://music.youtube.com/test')
            op.assert_called_once_with('https://music.youtube.com/test')

    def test_open_playlist_error(self, gaps_screen):
        with patch('webbrowser.open', side_effect=Exception("x")), \
                patch.object(gaps_screen, 'show_error') as err:
            gaps_screen.on_open_playlist_click('https://t')
            err.assert_called_once()

    def test_open_youtube_music_goes_to_library_playlists(self, gaps_screen):
        with patch('webbrowser.open') as op:
            gaps_screen.on_open_youtube_music_click()
            op.assert_called_once_with('https://music.youtube.com/library/playlists')

    def test_primary_button_opens_youtube_music(self, gaps_screen):
        footer = find(gaps_screen.build(), "footer")[0]
        with patch('webbrowser.open') as op:
            button(footer, "Open YouTube Music").on_click(None)
            op.assert_called_once_with('https://music.youtube.com/library/playlists')

    def test_open_youtube_music_error(self, gaps_screen):
        with patch('webbrowser.open', side_effect=Exception("x")), \
                patch.object(gaps_screen, 'show_error') as err:
            gaps_screen.on_open_youtube_music_click()
            err.assert_called_once()


class TestNavigation:
    def test_migrate_more_clears_state_and_goes_to_s2(self, gaps_screen):
        gaps_screen.app_state['selected_playlists'] = [{'id': '1'}]
        gaps_screen.app_state['migration_job_ids'] = ['j']
        with patch.object(gaps_screen, 'navigate_to') as nav:
            gaps_screen.on_migrate_more_click(Mock())
        from src.ui.screens.playlist_selection_screen import PlaylistSelectionScreen
        assert nav.call_args[0][0] is PlaylistSelectionScreen
        for key in ('migration_results', 'playlist_results', 'migration_job_ids'):
            assert key not in gaps_screen.app_state
        assert gaps_screen.app_state['selected_playlists'] == []

    def test_footer_button_triggers_migrate_more(self, gaps_screen):
        footer = find(gaps_screen.build(), "footer")[0]
        with patch.object(gaps_screen, 'navigate_to') as nav:
            button(footer, "Migrate more playlists").on_click(None)
            nav.assert_called_once()

    def test_gear_goes_to_settings(self, gaps_screen):
        from src.ui.screens.settings_screen import SettingsScreen
        header = find(gaps_screen.build(), "header")[0]
        gear = find(header, "settings")[0]
        with patch.object(gaps_screen, 'navigate_to') as nav:
            gear.on_click(None)
            nav.assert_called_once_with(SettingsScreen)

    def test_back_handler_is_inert(self, gaps_screen):
        assert gaps_screen._handle_back(Mock()) is None


class TestRetry:
    def stopped(self, page, cache):
        results = [result('Fine', 10, 10, pid='pl0'),
                   result('Broke', 10, 3, 'failed', error='x', pid='pl1'),
                   result('Broke2', 20, 0, 'failed', error='x', pid='pl2')]
        return ResultsScreen(page, state(cache, results, failed_playlists=2))

    def test_row_only_with_failed_jobs(self, page, cache):
        assert find(ResultsScreen(page, state(cache, [result('A', 5, 5)])).build(), "retry-row") == []
        tree = self.stopped(page, cache).build()
        row = find(tree, "retry-row")[0]
        t = texts(row)
        assert "2 playlists stopped early" in t and "Retry the 2 that stopped early" in t
        assert "Songs already added won't be added twice." in t

    def test_retry_selects_only_failed_playlists_and_opens_s3(self, page, cache):
        s = self.stopped(page, cache)
        s.build()
        with patch.object(s, 'navigate_to') as nav:
            button(s._root, "Retry the 2 that stopped early").on_click(None)
        from src.ui.screens.migration_progress_screen import MigrationProgressScreen
        assert nav.call_args[0][0] is MigrationProgressScreen
        assert [p['id'] for p in s.app_state['selected_playlists']] == ['pl1', 'pl2']
        assert 'migration_results' not in s.app_state and 'migration_job_ids' not in s.app_state

    def test_retry_builds_selection_from_job_names_when_not_selected(self, page, cache):
        manager = Mock()
        manager.get_all_jobs.return_value = [{'playlist_id': 'zz', 'playlist_name': 'Broke'}]
        manager.get_failed_tracks.return_value = []
        results = [result('Broke', 10, 3, 'failed', error='x')]
        st = state(cache, results, migration_manager=manager)
        st['selected_playlists'] = []
        s = ResultsScreen(page, st)
        with patch.object(s, 'navigate_to'):
            s.on_retry_click()
        assert s.app_state['selected_playlists'] == [{'id': 'zz', 'name': 'Broke', 'tracks_count': 10}]

    def test_retry_with_unresolvable_playlists_stays_and_toasts(self, page, cache):
        st = state(cache, [result('Ghost', 10, 3, 'failed', error='x')])
        st['selected_playlists'] = []
        s = ResultsScreen(page, st)
        with patch.object(s, 'navigate_to') as nav, \
                patch('src.ui.screens.results_screen.kit.toast') as toast:
            s.on_retry_click()
        nav.assert_not_called()
        assert toast.call_args[0][2] == "error"
        assert 'migration_results' in s.app_state


# ------------------------------------------------------------------ build / edge cases

class TestBuild:
    def test_build_creates_file_picker_in_overlay(self, gaps_screen, page):
        gaps_screen.build()
        assert isinstance(gaps_screen.file_picker, ft.FilePicker)
        assert gaps_screen.file_picker in page.overlay

    def test_build_uses_kit_screen_with_header_body_footer(self, gaps_screen):
        root = gaps_screen.build()
        assert find(root, "header") and find(root, "body") and find(root, "footer")

    def test_zero_tracks(self, page):
        s = ResultsScreen(page, {'migration_results': {
            'total_playlists': 0, 'total_tracks': 0, 'matched_count': 0, 'failed_count': 0, 'duration': 0}})
        assert s.success_rate == 0.0 and s.build() is not None

    def test_dark_theme_builds(self, page, cache):
        page.theme_mode = ft.ThemeMode.DARK
        s = ResultsScreen(page, state(cache, [result('A', 5, 4)]))
        assert s.build() is not None

    def test_no_literal_colours_in_source(self):
        import re
        from pathlib import Path
        src = Path(__file__).resolve().parents[1] / "src" / "ui" / "screens" / "results_screen.py"
        code = src.read_text()
        assert not re.search(r"['\"]#[0-9A-Fa-f]{3,8}['\"]", code)
        assert "ft.Colors." not in code


class TestCsvMatchedSongs:
    """Release test: after a clean 25/25 run the report held only its header."""

    def test_every_moved_song_is_listed_with_its_video(self, page, cache):
        tracks = [{'id': f't{i}', 'name': f'Song {i}', 'artists': ['Mira'], 'duration_ms': 1}
                  for i in range(1, 4)]
        cache.cache_tracks(tracks, 'pl0')
        for i in (1, 2, 3):
            cache.cache_match(spotify_id=f't{i}', youtube_id=f'v{i}', confidence=0.9)
        s = ResultsScreen(page, state(cache, [result('Rock', 3, 3, pid='pl0')]))
        import tempfile, os
        out = os.path.join(tempfile.mkdtemp(), 'r.csv')
        s._export_csv_report(out)
        rows = [r for r in read_csv(out)[1:] if r[6] == 'Success']
        assert [(r[1], r[4], r[5]) for r in rows] == [
            ('Song 1', 'v1', '90.0'), ('Song 2', 'v2', '90.0'), ('Song 3', 'v3', '90.0')]

    def test_a_failed_song_is_not_also_listed_as_moved(self, page, cache):
        cache.cache_tracks([{'id': 's1', 'name': 'Night Drive', 'artists': ['Mira'],
                             'duration_ms': 1}], 'pl0')
        cache.cache_match(spotify_id='s1', youtube_id='old', confidence=0.8)  # an earlier run
        fail(cache, 'pl0', 's1', 'Night Drive', 'Mira')
        s = ResultsScreen(page, state(cache, [result('Rock', 1, 0, pid='pl0')]))
        import tempfile, os
        out = os.path.join(tempfile.mkdtemp(), 'r.csv')
        s._export_csv_report(out)
        statuses = [r[6] for r in read_csv(out)[1:] if r[1] == 'Night Drive']
        assert statuses == ['Failed']
