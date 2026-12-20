"""Lightweight drag targets and shared guards; load file views only on demand."""

import os
import posixpath

from vp_core import local_uris
from vp_gtk import Gdk, GLib, Gtk, alert, label, pack, style


def blocked(app, *panes, epoch=None, active=True):
    """Check both route owners, including tabs borrowing a locked SSH master."""
    ws = app.ws
    if app.closed or (epoch is not None and epoch != ws.lock_epoch):
        return True
    if any(p is not None and not ws.owner(p) for p in panes):
        return True
    locked = [page for page in ws.pages if page.locked]
    if not locked:
        return False
    # A Bash master can lend a channel before SFTP is ever opened. Inspect
    # the current socket on both sides without rebinding a stale file panel.
    sockets = {key for p in panes if p and (key := p.foreground()[0])}
    for page in locked:
        if (active and ws.page is page) or any(
                p in panes or p.foreground()[0] in sockets for p in page.panes):
            notice(app, "Только просмотр")
            return True
    return False


def notice(app, text):
    if app.note:
        app.note.destroy()
    box = app.note = style(Gtk.Box(), "files")
    box.set_halign(Gtk.Align.CENTER)
    box.set_valign(Gtk.Align.END)
    box.set_margin_bottom(12)
    width = max(15, min(len(text) + 2, 55, app.overlay.get_allocated_width() // 10))
    pack(box, label(text, width), True)
    app.overlay.add_overlay(box)
    app.overlay.set_overlay_pass_through(box, True)
    box.show_all()

    def hide():
        if app.note is box:
            app.note = None
            box.destroy()
        return False

    GLib.timeout_add(2300, hide)


def internal_target():
    return Gtk.TargetEntry.new("application/x-vulporyn-files", Gtk.TargetFlags.SAME_APP, 1)


def file_targets():
    return [internal_target(), Gtk.TargetEntry.new("text/uri-list", 0, 2)]


def attach_tab_hover(tab, app, page):
    # A tab is navigation only. Never request data or accept a drop on its title.
    tab.drag_dest_set(Gtk.DestDefaults(0), file_targets(), Gdk.DragAction.COPY)
    timer = None

    def clear(*_):
        nonlocal timer
        if timer is not None:
            GLib.source_remove(timer)
            timer = None
        style(tab, "hoverfiles", False)

    def switch():
        nonlocal timer
        timer = None
        style(tab, "hoverfiles", False)
        if not app.closed and tab.get_mapped() and page in app.ws.pages and app.ws.page is not page:
            app.ws.page = page
            app.activate()
        return False

    def motion(widget, context, x, y, ts):
        nonlocal timer
        Gdk.drag_status(context, Gdk.DragAction(0), ts)
        if (
            app.ws.page is not page
            and timer is None
            and widget.drag_dest_find_target(context, None)
        ):
            style(tab, "hoverfiles")
            timer = GLib.timeout_add(450, switch)
        return True

    def reject(widget, context, x, y, ts):
        clear()
        Gtk.drag_finish(context, False, False, ts)
        return True

    tab.connect("drag-motion", motion)
    tab.connect("drag-leave", clear)
    tab.connect("drag-drop", reject)
    tab.connect("destroy", clear)


def attach_drop(widget, pane, *, side=None):
    terminal = side is None
    app = side.app if side else pane.app
    widget.drag_dest_set(
        Gtk.DestDefaults(0) if terminal else Gtk.DestDefaults.ALL,
        file_targets(),
        Gdk.DragAction.COPY,
    )
    pending = {}
    last_text = None

    def route(w, context):
        target = w.drag_dest_find_target(context, None)
        if not target:
            return None, False
        state = w.get_window().get_device_position(context.get_device())[-1]
        text = bool(state & Gdk.ModifierType.SHIFT_MASK) and target.name() == "text/uri-list"
        if not text and not context.get_actions() & Gdk.DragAction.COPY:
            return None, False
        return target, text

    def motion(w, context, x, y, ts):
        nonlocal last_text
        target, text = route(w, context)
        last_text = context if text else None
        Gdk.drag_status(context, Gdk.DragAction.COPY if target else Gdk.DragAction(0), ts)
        return True

    def drop(w, context, x, y, ts):
        # TreeView's default already requested the data. On the terminal latch the
        # gesture here, before the user releases Shift or the URI data arrives.
        if terminal:
            target, text = route(w, context)
            # Nemo offers MOVE only with Shift. If the key was released between
            # mouse-up and GTK dispatch, retain that gesture for this drop only.
            if not target and context == last_text:
                target = w.drag_dest_find_target(context, None)
                text = True
            if not target or blocked(app, pane) or not pane.sync_files():
                Gtk.drag_finish(context, False, False, ts)
                return True
            pending.clear()
            pending[context] = (text, pane.socket, app.ws.lock_epoch)
            w.drag_get_data(context, target, ts)
        return True

    if terminal:
        widget.connect("drag-motion", motion)
    widget.connect("drag-drop", drop)

    def receive(w, context, x, y, data, kind, ts):
        # Never let VTE paste a URI by default. Never request source deletion.
        w.stop_emission_by_name("drag-data-received")
        from vp_files import CompactSide, insert_paths, send_paths, transfer_here

        epoch = app.ws.lock_epoch
        text = False
        if terminal:
            saved = pending.pop(context, None)
            if not saved:
                return
            text, binding, epoch = saved
            if epoch != app.ws.lock_epoch:
                Gtk.drag_finish(context, False, False, ts)
                return
            Gtk.drag_finish(context, not text and data.get_length() > 0, False, ts)
            if not pane.ready() or pane.socket != binding:
                return
        if blocked(app, pane, epoch=epoch) or (side and not side.usable()):
            return
        if pane and not pane.sync_files():
            GLib.idle_add(
                alert, pane.app.window, "Сеанс файлов недоступен. Дождитесь входа по SSH."
            )
            return
        token = pane.socket if pane else None
        listing = side.cancel if side else None

        def deliver(fn, *args):
            if blocked(app, pane, epoch=epoch):
                return False
            if side and (not side.usable() or side.cancel is not listing):
                return False
            if not pane or (pane.socket == token and pane.ready()):
                fn(*args)
            return False

        dest = None
        panel = side
        if not terminal:
            if not panel or w is not panel.tree or panel.loading or not panel.path:
                return
            dest = panel.path
            row = w.get_dest_row_at_pos(x, y)
            if row:
                index = row[0].get_indices()[0]
                if not 0 <= index < len(panel.rows):
                    return
                name, folder, _ = panel.rows[index]
                if folder:
                    dest = posixpath.join(panel.path, name)
        if kind == 1:
            drag = app.drag
            if drag and data.get_data() == drag[4]:
                app.drag = None
                source = drag[:3]
                origin = source[0]
                source_token = drag[3]

                def deliver_internal():
                    if not origin or (origin.socket == source_token and origin.ready()):
                        if isinstance(side, CompactSide):
                            deliver(side.receive, source, dest)
                        else:
                            deliver(transfer_here, pane, source, dest)
                    return False

                GLib.idle_add(deliver_internal)
        elif kind == 2:
            try:
                paths = local_uris(data.get_uris() or [])
            except ValueError:
                return
            if paths and text:
                GLib.idle_add(deliver, insert_paths, pane, paths)
            elif paths:
                if isinstance(side, CompactSide):
                    dirs = tuple(os.path.dirname(p) for p in paths)
                    names = tuple(os.path.basename(p) for p in paths)
                    GLib.idle_add(
                        deliver,
                        side.receive,
                        (None, dirs[0], names),
                        dest,
                        dirs if len(set(dirs)) > 1 else None,
                    )
                else:
                    GLib.idle_add(deliver, send_paths, pane, paths, dest)

    widget.connect("drag-data-received", receive)
