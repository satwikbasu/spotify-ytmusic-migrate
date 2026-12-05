"""Tests for main.py application entry point."""

import pytest
from unittest.mock import Mock, patch, MagicMock
import logging
from pathlib import Path

import flet as ft


@pytest.fixture
def isolated_root_logger():
    """Give the test a root logger with no handlers, as at real app start-up,
    and restore pytest's own handlers afterwards."""
    root = logging.getLogger()
    saved_handlers, saved_level = root.handlers[:], root.level
    for h in saved_handlers:
        root.removeHandler(h)
    yield root
    for h in root.handlers[:]:
        root.removeHandler(h)
        h.close()
    for h in saved_handlers:
        root.addHandler(h)
    root.setLevel(saved_level)


@pytest.fixture
def log_file(tmp_path, monkeypatch):
    """Point every app log path at a temp dir (never the real home)."""
    import main
    from config import app_config
    path = tmp_path / ".playlist_migrator" / "app.log"
    monkeypatch.setattr(main.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(app_config, "LOG_FILE_PATH", str(path))
    monkeypatch.setattr(app_config, "ensure_app_directories", lambda: None)
    return path


def _flush_root():
    for h in logging.getLogger().handlers:
        h.flush()


class TestLoggingSetup:
    """app.log must actually receive the app's log records."""

    def test_log_file_receives_records_even_if_something_logged_first(
            self, isolated_root_logger, log_file):
        """Regression: main.py logged at import time, before setup_logging().

        That made Python install its default console-only config, so the later
        basicConfig() was a silent no-op and app.log stayed 0 bytes forever.
        """
        from main import setup_logging
        logging.info("logged before setup, as main.py used to at import")
        setup_logging()
        logging.getLogger("src.some.module").info("hello from the app")
        _flush_root()
        assert log_file.exists()
        assert "hello from the app" in log_file.read_text(encoding="utf-8")

    def test_log_file_rotates_per_config(self, isolated_root_logger, log_file):
        """A 13-hour migration must not grow one unbounded log file."""
        from logging.handlers import RotatingFileHandler
        from config import app_config
        from main import setup_logging
        setup_logging()
        rotating = [h for h in logging.getLogger().handlers if isinstance(h, RotatingFileHandler)]
        assert len(rotating) == 1
        assert rotating[0].maxBytes == app_config.LOG_MAX_BYTES
        assert rotating[0].backupCount == app_config.LOG_BACKUP_COUNT

    def test_setup_logging_twice_does_not_duplicate_handlers(self, isolated_root_logger, log_file):
        from logging.handlers import RotatingFileHandler
        from main import setup_logging
        setup_logging()
        setup_logging()
        handlers = logging.getLogger().handlers
        assert sum(isinstance(h, RotatingFileHandler) for h in handlers) == 1
        assert len(handlers) == 2  # one file, one console

    def test_console_logging_goes_to_stderr_not_stdout(self, isolated_root_logger, log_file):
        """stdout is reserved for program output (and is the native-messaging
        channel in host mode); diagnostics belong on stderr."""
        import sys
        from main import setup_logging
        setup_logging()
        streams = [h.stream for h in logging.getLogger().handlers
                   if type(h) is logging.StreamHandler]
        assert streams == [sys.stderr]


class TestAppStateManagement:
    """Test application state initialization and cleanup."""
    
    def test_initialize_app_state_creates_dict(self):
        """Test that app state is initialized with required keys."""
        from main import initialize_app_state
        
        with patch('main.CacheManager'):
            app_state = initialize_app_state()
            
            assert isinstance(app_state, dict)
            assert 'spotify_client' in app_state
            assert 'youtube_client' in app_state
            assert 'cache_manager' in app_state
            assert 'selected_playlists' in app_state
            assert 'migration_results' in app_state
    
    def test_initialize_app_state_creates_cache_manager(self):
        """Test that cache manager is initialized."""
        from main import initialize_app_state
        
        mock_cache = Mock()
        with patch('main.CacheManager', return_value=mock_cache):
            app_state = initialize_app_state()
            
            assert app_state['cache_manager'] == mock_cache
    
    def test_initialize_app_state_handles_cache_error(self):
        """Test graceful handling of cache manager initialization error."""
        from main import initialize_app_state
        
        with patch('main.CacheManager', side_effect=Exception("DB error")):
            app_state = initialize_app_state()
            
            # Should not crash, cache_manager should be None
            assert app_state['cache_manager'] is None
    
    def test_cleanup_app_state_stops_migration_manager(self):
        """Test that cleanup stops migration manager."""
        from main import cleanup_app_state
        
        mock_manager = Mock()
        mock_manager.stop = Mock()
        
        app_state = {
            'migration_manager': mock_manager,
            'cache_manager': None
        }
        
        cleanup_app_state(app_state)
        
        mock_manager.stop.assert_called_once()
    
    def test_cleanup_app_state_closes_cache_manager(self):
        """Test that cleanup closes cache manager."""
        from main import cleanup_app_state
        
        mock_cache = Mock()
        mock_cache.close = Mock()
        
        app_state = {
            'migration_manager': None,
            'cache_manager': mock_cache
        }
        
        cleanup_app_state(app_state)
        
        mock_cache.close.assert_called_once()
    
    def test_cleanup_app_state_handles_errors(self):
        """Test that cleanup handles errors gracefully."""
        from main import cleanup_app_state
        
        mock_manager = Mock()
        mock_manager.stop = Mock(side_effect=Exception("Stop error"))
        
        app_state = {
            'migration_manager': mock_manager,
            'cache_manager': None
        }
        
        # Should not raise exception
        cleanup_app_state(app_state)


class TestWindowEventHandling:
    """Test window event handling."""
    
    def test_handle_window_event_close(self):
        """Test handling window close event."""
        from main import handle_window_event
        
        mock_event = Mock()
        mock_event.data = "close"
        
        app_state = {
            'migration_manager': None,
            'cache_manager': None
        }
        
        # Should not raise exception
        handle_window_event(mock_event, app_state)
    
    def test_handle_window_event_calls_cleanup(self):
        """Test that window close calls cleanup."""
        from main import handle_window_event
        
        mock_event = Mock()
        mock_event.data = "close"
        
        mock_manager = Mock()
        mock_manager.stop = Mock()
        
        app_state = {
            'migration_manager': mock_manager,
            'cache_manager': None
        }
        
        handle_window_event(mock_event, app_state)
        
        mock_manager.stop.assert_called_once()


class TestErrorHandling:
    """Test error handling and dialogs."""
    
    def test_show_error_dialog_creates_dialog(self):
        """Test that error dialog is created and shown."""
        from main import show_error_dialog
        
        mock_page = Mock()
        mock_page.overlay = []
        mock_page.update = Mock()
        
        show_error_dialog(mock_page, "Test error message")
        
        assert len(mock_page.overlay) == 1
        assert mock_page.overlay[0].open is True
        mock_page.update.assert_called_once()
    
    def test_close_dialog_closes_dialog(self):
        """Test that dialog is properly closed."""
        from main import close_dialog
        
        mock_dialog = Mock()
        mock_dialog.open = True
        
        mock_page = Mock()
        mock_page.update = Mock()
        
        close_dialog(mock_dialog, mock_page)
        
        assert mock_dialog.open is False
        mock_page.update.assert_called_once()
    
    def test_handle_exception_logs_and_shows_dialog(self):
        """Test that exception is logged and dialog is shown."""
        from main import handle_exception
        
        mock_page = Mock()
        mock_page.overlay = []
        mock_page.update = Mock()
        
        test_exception = ValueError("Test error")
        
        handle_exception(mock_page, test_exception)
        
        # Should show error dialog
        assert len(mock_page.overlay) > 0


class TestMainFunction:
    """Test main application function."""
    
    def test_main_configures_page(self):
        """Test that main function configures page properties."""
        from main import main
        
        mock_page = Mock(spec=ft.Page)
        mock_page.overlay = []
        
        # No real screen: a small display (e.g. a CI runner) would shrink the window.
        with patch('main.initialize_app_state', return_value={}), \
                patch('main.screen_work_area', return_value=None):
            with patch('main.WelcomeScreen') as mock_screen_class:
                mock_screen = Mock()
                mock_screen_class.return_value = mock_screen

                main(mock_page)
                
                assert mock_page.title == "Ferry"
                # Flet 0.28 ignores the deprecated page.window_width etc. (the audit
                # measured ~1264x700 while the log claimed 800x600): use page.window.
                assert mock_page.window.width == 1100
                assert mock_page.window.height == 760
                assert mock_page.window.min_width == 860
                assert mock_page.window.min_height == 600
                assert mock_page.window.resizable is True

    def test_main_applies_the_design_theme(self):
        """Both token themes and the bundled fonts are installed at startup."""
        from main import main
        from src.ui import theme
        mock_page = Mock(spec=ft.Page)
        mock_page.overlay = []
        with patch('main.initialize_app_state', return_value={}), patch('main.WelcomeScreen'):
            main(mock_page)
        assert mock_page.fonts == theme.FONTS
        assert mock_page.theme.color_scheme.primary == theme.TOKENS["color"]["light"]["primary"]
        assert mock_page.dark_theme.color_scheme.primary == theme.TOKENS["color"]["dark"]["primary"]
    
    def test_main_initializes_app_state(self):
        """Test that main function initializes app state."""
        from main import main
        
        mock_page = Mock(spec=ft.Page)
        mock_page.overlay = []
        
        with patch('main.initialize_app_state') as mock_init:
            mock_init.return_value = {}
            with patch('main.WelcomeScreen'):
                main(mock_page)
                
                mock_init.assert_called_once()
    
    def test_main_creates_welcome_screen(self):
        """Test that main function creates and shows WelcomeScreen."""
        from main import main
        
        mock_page = Mock(spec=ft.Page)
        mock_page.overlay = []
        
        app_state = {}
        with patch('main.initialize_app_state', return_value=app_state):
            with patch('main.WelcomeScreen') as mock_screen_class:
                mock_screen = Mock()
                mock_screen.show = Mock()
                mock_screen_class.return_value = mock_screen
                
                main(mock_page)
                
                # the screens get the shared state dict (main() adds lifecycle handles to it)
                mock_screen_class.assert_called_once_with(mock_page, app_state)
                mock_screen.show.assert_called_once()
    
    def test_main_handles_initialization_error(self):
        """Test that main function handles initialization errors."""
        from main import main
        
        mock_page = Mock(spec=ft.Page)
        mock_page.overlay = []
        mock_page.update = Mock()
        
        with patch('main.initialize_app_state', side_effect=Exception("Init error")):
            main(mock_page)
            
            # Should show error dialog instead of crashing
            assert len(mock_page.overlay) > 0
    
    def test_main_sets_window_event_handler(self):
        """Test that main sets window event handler."""
        from main import main
        
        mock_page = Mock(spec=ft.Page)
        mock_page.overlay = []
        mock_page.on_window_event = None
        
        with patch('main.initialize_app_state', return_value={}):
            with patch('main.WelcomeScreen'):
                main(mock_page)
                
                assert mock_page.on_window_event is not None


class TestIntegration:
    """Test integrated functionality."""
    
    def test_full_initialization_flow(self):
        """Test complete initialization sequence."""
        from main import main, initialize_app_state
        
        mock_page = Mock(spec=ft.Page)
        mock_page.overlay = []
        
        with patch('main.CacheManager'):
            with patch('main.WelcomeScreen') as mock_screen_class:
                mock_screen = Mock()
                mock_screen.show = Mock()
                mock_screen_class.return_value = mock_screen
                
                main(mock_page)
                
                # Verify page configuration
                assert mock_page.title is not None
                assert mock_page.window.width > 0
                assert mock_page.window.height > 0
                
                # Verify screen was shown
                mock_screen.show.assert_called_once()


def test_assets_dir_is_absolute_and_holds_the_fonts():
    """Flet resolves a relative assets_dir against the running script; an
    absolute one keeps the bundled fonts loading from any entry point."""
    import main
    from src.ui import theme
    assert main.ASSETS_DIR.is_absolute()
    for rel in theme.FONTS.values():
        assert (main.ASSETS_DIR / rel).is_file()
    assert "assets_dir=str(ASSETS_DIR)" in Path(main.__file__).read_text(encoding="utf-8")


class TestWindowFitsTheScreen:
    """Release test: on a 1366x768 laptop (work area ~1366x720) the 760 px
    window ran under the taskbar and cut the footer off."""

    def test_a_small_laptop_gets_a_shorter_window(self):
        from main import fit_window_to_screen
        assert fit_window_to_screen(1100, 760, work_area=(1366, 720)) == (1100, 680)

    def test_a_big_screen_keeps_the_default(self):
        from main import fit_window_to_screen
        assert fit_window_to_screen(1100, 760, work_area=(1920, 1040)) == (1100, 760)

    def test_never_below_the_minimum(self):
        from main import fit_window_to_screen
        assert fit_window_to_screen(1100, 760, work_area=(800, 560)) == (860, 600)

    def test_unknown_screen_keeps_the_default(self):
        from main import fit_window_to_screen
        with patch('main.screen_work_area', return_value=None):
            assert fit_window_to_screen(1100, 760) == (1100, 760)
