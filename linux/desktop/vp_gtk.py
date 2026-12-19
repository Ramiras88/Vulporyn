"""PyGObject adapter, shared visual primitives and guarded dialogs."""

from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("Vte", "2.91")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk, Pango, Vte  # noqa: E402

__all__ = [
    "ALT",
    "CTRL",
    "SHIFT",
    "GLib",
    "Gdk",
    "GdkPixbuf",
    "Gio",
    "Gtk",
    "Pango",
    "Vte",
    "alert",
    "button",
    "init_style",
    "label",
    "pack",
    "shortcut_key",
    "style",
    "terminal",
]

ROOT = Path(__file__).resolve().parent
CTRL = Gdk.ModifierType.CONTROL_MASK
SHIFT = Gdk.ModifierType.SHIFT_MASK
ALT = Gdk.ModifierType.MOD1_MASK

# Only keys supported by the shortcut editor. The Russian full stop is on
# the US slash key, not a second alias for the US period (Ю).
_RU_KEYS = dict(zip("йцукенгшщзфывапролдячсмитьбю.", "qwertyuiopasdfghjklzxcvbnm,./"))


def shortcut_key(window, event):
    """Resolve a shortcut name without changing text input or switching groups."""
    if event.state & (Gdk.ModifierType.SUPER_MASK | Gdk.ModifierType.MOD4_MASK
                      | Gdk.ModifierType.MOD5_MASK):
        return None
    name = Gdk.keyval_name(event.keyval) or ""
    if not event.hardware_keycode or not event.state & (CTRL | ALT):
        return name
    keymap = Gdk.Keymap.get_for_display(window.get_display())
    base = keymap.translate_keyboard_state(event.hardware_keycode, Gdk.ModifierType(0), 0)
    if not base[0]:
        return name
    # Keep the existing primary layout (e.g. AZERTY / QWERTZ) unless it is
    # Russian. Check distinctive unshifted symbols, not numeric X11 keycodes.
    char = chr(Gdk.keyval_to_unicode(base[1]))
    if char in _RU_KEYS and all(
        any(k.group == 0 and k.level == 0 for k in keymap.get_entries_for_keyval(symbol)[1] or ())
        for symbol in (Gdk.KEY_Cyrillic_yeru, Gdk.KEY_Cyrillic_hardsign, Gdk.KEY_Cyrillic_e)
    ):
        return _RU_KEYS[char]
    return Gdk.keyval_name(base[1]) or name


def init_style():
    styles = Gtk.CssProvider()
    styles.load_from_path(str(ROOT / "jade.css"))
    Gtk.StyleContext.add_provider_for_screen(
        Gdk.Screen.get_default(), styles, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )
    settings = Gtk.Settings.get_default()
    settings.set_property("gtk-application-prefer-dark-theme", True)
    settings.set_property("gtk-menu-bar-accel", "")
    settings.set_property("gtk-enable-mnemonics", False)


def style(widget, name, on=True):
    ctx = widget.get_style_context()
    if on:
        ctx.add_class(name)
    else:
        ctx.remove_class(name)
    return widget


def label(text="", width=1):
    w = Gtk.Label(label=text, xalign=0)
    w.set_ellipsize(Pango.EllipsizeMode.END)
    w.set_width_chars(width)
    return w


def button(caption, callback, tip=None, width=None):
    w = Gtk.Button(label=caption)
    w.set_can_focus(False)
    if tip:
        w.set_tooltip_text(tip)
    if width:
        w.set_size_request(width, -1)
    w.connect("clicked", lambda b: callback())
    return w


def pack(box, child, expand=False, pad=0):
    box.pack_start(child, expand, True, pad)
    return child


def alert(window, title, detail="", ask=False):
    dialog = Gtk.MessageDialog(
        transient_for=window,
        modal=True,
        destroy_with_parent=True,
        message_type=Gtk.MessageType.QUESTION if ask else Gtk.MessageType.INFO,
        buttons=Gtk.ButtonsType.YES_NO if ask else Gtk.ButtonsType.CLOSE,
        text=title,
    )
    if detail:
        dialog.format_secondary_text(detail)
    dialog.set_default_response(Gtk.ResponseType.NO if ask else Gtk.ResponseType.CLOSE)
    try:
        return dialog.run() == Gtk.ResponseType.YES
    finally:
        dialog.destroy()


def rgba(hexrgb):
    out = Gdk.RGBA()
    if not out.parse("#" + hexrgb):
        raise ValueError("Bad palette value")
    return out


def terminal():
    term = Vte.Terminal()
    term.set_font(Pango.FontDescription.from_string("Monospace 11"))
    term.set_scrollback_lines(12000)
    term.set_audible_bell(False)
    term.set_scroll_on_output(False)
    term.set_scroll_on_keystroke(True)
    term.set_allow_hyperlink(False)
    term.set_cursor_shape(Vte.CursorShape.UNDERLINE)
    # VTE shares ANSI slots for ink and background. Keep dark blue/cyan fills,
    # lift the same slots a bit for standalone coloured text on black.
    ansi = (
        "202431 e06c75 98c379 e5c07b 345882 c678dd 297484 c8cfdf "
        "687187 ff858e b5e890 ffda93 628ec5 e49afa 58abb5 ffffff"
    )
    term.set_colors(rgba("dce3f2"), rgba("101421"), [rgba(c) for c in ansi.split()])
    term.set_color_cursor(rgba("5cdeb2"))
    term.set_color_highlight(rgba("355774"))
    term.set_hexpand(True)
    term.set_vexpand(True)
    return term
