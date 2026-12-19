"""Из x64 Native Tools: python -B lock_copy_test.py. Без окон, клавиатуры и системного буфера."""
from pathlib import Path
import subprocess as sp
import tempfile


# Компилируем саму ветку shortcut и copyText: обычный WM_CHAR уже миновал
# TranslateMessage и не воспроизводит утечку при снятии блокировки.
def source():
    window = Path(__file__).with_name('window.cpp').read_text('utf8')

    def fragment(start, end):
        i = window.index(start)
        return window[i:window.index(end, i)]

    return r'''
#define NOMINMAX
#define UNICODE
#include "keys.h"
static bool selected, copied;
static const wchar_t* selection(int) { return selected ? L"текст" : L""; }
static int cur() { return 0; }
static void mark(int, int, int, bool) { selected = false; }
static bool locked;
static bool rejectInput(HWND) { return locked; }
static HANDLE publish(HGLOBAL mem) {
  auto p = static_cast<const wchar_t*>(GlobalLock(mem));
  copied = p && !wcscmp(p, L"текст");
  GlobalUnlock(mem);
  return mem;
}
static HGLOBAL owned;
#define OpenClipboard(h) true
#define EmptyClipboard() true
#define SetClipboardData(fmt, mem) (owned = publish(mem))
#define CloseClipboard() ((void)0)
#define InvalidateRect(...) ((void)0)
''' + fragment('static bool copyText(', 'static void paste(') + r'''
static bool consumed(int code) {
  HWND h = nullptr;
  switch (keys::find(code)) {
''' + fragment('case keys::CopySel:', 'case keys::Paste:') + r'''
  default: return false;
  }
  return true;
}
int main() {
  const int ctrlC = keys::C + 'C';
  locked = true;
  if (!consumed(ctrlC)) return 1;
  if (owned) return 2;
  selected = true;
  if (!consumed(ctrlC) || selected || !copied) return 3;
  GlobalFree(owned);
  locked = false;
  if (consumed(ctrlC)) return 4;
  return 0;
}
'''


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as tmp:
        Path(tmp, 'copy.cpp').write_text(source(), 'utf8')
        sp.run(['cl', '/nologo', '/std:c++17', '/EHsc', '/utf-8', '/O2',
                '/I' + str(Path(__file__).resolve().parent), 'copy.cpp'], check=True,
               cwd=tmp, creationflags=sp.CREATE_NO_WINDOW, stdin=sp.DEVNULL)
        code = sp.run([str(Path(tmp, 'copy.exe'))], cwd=tmp, creationflags=sp.CREATE_NO_WINDOW,
                      stdin=sp.DEVNULL).returncode
        if code:
            raise AssertionError({1: 'Ctrl+C под замком дошёл до TranslateMessage',
                                  2: 'Копирование без выделения', 3: 'Не скопировано выделение',
                                  4: 'Без замка Ctrl+C не дошёл до терминала'}.get(code, code))
        print('PASS: Ctrl+C до TranslateMessage, копирование выделения, прерывание без замка')
