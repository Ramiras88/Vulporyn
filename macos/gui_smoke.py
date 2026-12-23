"""Exercise the shared window and two independent login PTYs in a disposable HOME."""
import os
import sys
import tempfile
import time
from pathlib import Path


def main():
    if sys.platform != 'darwin' or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted':
        raise SystemExit('Requires a disposable macOS runner')
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'linux/desktop'))
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp).resolve()
        os.environ.update(HOME=str(home), ZDOTDIR=str(home), SHELL='/bin/zsh',
                          XDG_CONFIG_HOME=str(home / 'config'), LANG='en_US.UTF-8')
        os.chdir(home)
        (home / '.zshrc').write_text('PROMPT="Ready> "\n')
        import vulporyn as ui
        from vp_gtk import Gdk, Gtk, Vte
        screen = Gdk.Screen.get_default()
        assert screen and 'Quartz' in screen.get_display().__gtype__.name
        errors = []
        previous = sys.excepthook

        def fail(*args):
            previous(*args)
            errors.append(args[0])

        sys.excepthook = fail

        def wait(predicate, label):
            deadline = time.monotonic() + 18
            while time.monotonic() < deadline:
                Gtk.main_iteration_do(False)
                if errors:
                    raise RuntimeError(label)
                if predicate():
                    return
                time.sleep(0.005)
            raise TimeoutError(label)

        def ready(p):
            return p.pid and p.live and p.term.get_mapped() and p.term.get_column_count() > 8

        def output(p):
            t = p.term
            row = t.get_cursor_position()[1]
            return t.get_text_range_format(Vte.Format.TEXT, 0, 0, row, t.get_column_count())[0]

        app = ui.Desktop()
        try:
            first = app.ws.focus
            wait(lambda: app.window.get_mapped() and ready(first), 'first frame')
            assert first.program == '/bin/zsh' and app.updates is None
            assert first.suggest and not app.suggestions
            wait(lambda: first.events.prompt, 'ZLE prompt in the application')
            import vp_updates
            assert not vp_updates.Settings(app.flags_path.with_name('updates.v1')).read().auto
            app.open_updates()
            assert app.updates.kind == vp_updates.package() and not app.updates.busy
            assert not app.updates.install.get_visible() and not app.updates.options.pre
            app.updates.close()
            print('VP_MAC_QUARTZ', app.window.get_size(), app.bar.get_allocated_height(), flush=True)
            first.term.feed_child(b'print VP_LEFT_$((7*9))\r')
            wait(lambda: 'VP_LEFT_63' in output(first), 'Zsh output')
            app.run('horizontal')
            wait(lambda: len(app.ws.page.panes) == 2 and all(map(ready, app.ws.page.panes)), 'split')
            second, = [p for p in app.ws.page.panes if p is not first]
            assert first.pid != second.pid
            second.term.feed_child(b'print VP_RIGHT_$((6*8))\r')
            wait(lambda: 'VP_RIGHT_48' in output(second), 'second PTY')
            assert 'VP_RIGHT_48' not in output(first) and 'VP_LEFT_63' not in output(second)
            app.run('new')
            wait(lambda: len(app.ws.pages) == 2 and ready(app.ws.focus), 'new tab')
            assert app.ws.focus.pid not in (first.pid, second.pid)
        finally:
            app.shutdown()
            sys.excepthook = previous
        assert app.clean_exit and not errors
        os.chdir('/')
    print('VP_MAC_GUI_PASS: Quartz, Zsh, independent split, tab, shutdown')


if __name__ == '__main__':
    main()
