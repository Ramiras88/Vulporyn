#[path = "../../work.rs"]
mod work;

use gpui::{
    App, Application, Bounds, FocusHandle, KeyDownEvent, Window, WindowBounds, WindowOptions, div,
    prelude::*, px, rgb, size,
};

struct View {
    bench: work::Bench,
    focus: FocusHandle,
}

impl Render for View {
    fn render(&mut self, window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        let text = self.bench.frame();
        if self.bench.busy() {
            window.request_animation_frame();
        }
        div()
            .size_full()
            .track_focus(&self.focus)
            .on_key_down(cx.listener(|view, _: &KeyDownEvent, _, cx| {
                view.bench.key();
                cx.notify();
            }))
            .bg(rgb(0x141729))
            .text_color(rgb(0x38dfa1))
            .font_family("Consolas")
            .text_size(px(16.))
            .line_height(px(20.))
            .whitespace_nowrap()
            .p(px(12.))
            .child(text)
    }
}

fn main() {
    Application::new().run(|cx: &mut App| {
        let bounds = Bounds::centered(None, size(px(960.), px(570.)), cx);
        cx.on_window_closed(|cx| cx.quit()).detach();
        cx.open_window(
            WindowOptions {
                window_bounds: Some(WindowBounds::Windowed(bounds)),
                ..Default::default()
            },
            |window, cx| {
                window.set_window_title("NEXUS GPUI");
                cx.new(|cx| {
                    let focus = cx.focus_handle();
                    window.focus(&focus);
                    View {
                        bench: work::Bench::new(),
                        focus,
                    }
                })
            },
        )
        .expect("open GPUI window");
        cx.activate(true);
    });
}
