"""Synthetic keys only: Win32 window → ConPTY → system SSH → disposable PTY."""
from upload_test import UploadApp,fixture,Path,sys,g,time
from manual_ssh_test import connect,command
import asyncio
def run(exe,manual):
    with fixture() as f:
        rx=[];pty=[]
        f.key_input=rx.append
        f.key_probe=lambda p:pty.extend([asyncio.get_running_loop(),p])
        app=UploadApp(exe,f)
        try:
            if manual:connect(app,f,command(f,False))
            else:app.connect(f)
            def mode(seq):
                pty[0].call_soon_threadsafe(pty[1].stdout.write,seq);time.sleep(.4);rx.clear()
            def press(keys,expected):
                rx.clear()
                for k in keys:
                    system=k==121
                    g.PostMessage(app.h,260 if system else 256,k,0x440001 if system else 1);time.sleep(.04)
                    if system:g.PostMessage(app.h,261,k,-1069285375)
                time.sleep(.25);got=''.join(rx);print('received:',repr(got))
                assert got==expected,(repr(expected),repr(got))
            arrows=[38,40,39,37]
            mode('\x1b[?1l');press(arrows,'\x1b[A\x1b[B\x1b[C\x1b[D')
            mode('\x1b[?1049h\x1b[?1h\x1b=');press(arrows,'\x1bOA\x1bOB\x1bOC\x1bOD')
            press([9], '\t')
            press([36,35], '\x1bOH\x1bOF')
            press([122,123], '\x1b[23~\x1b[24~')
            press([112,113,114,115,116,117,118,119,120,121], '\x1bOP\x1bOQ\x1bOR\x1bOS\x1b[15~\x1b[17~\x1b[18~\x1b[19~\x1b[20~\x1b[21~')
            mode('\x1b[?1l\x1b>\x1b[?1049l');press(arrows,'\x1b[A\x1b[B\x1b[C\x1b[D')
            print('PASS: cursor modes and F1-F10', 'manual' if manual else 'manager')
        finally:app.close()
for manual in [True,False]:run(Path(sys.argv[1]).resolve(strict=True),manual)