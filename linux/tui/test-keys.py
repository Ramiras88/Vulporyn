"""Private PTY regression on Windows Git Bash or Linux Bash. No global input."""
from pathlib import Path
import sys, tempfile, shutil, os, time, threading, queue
script=Path(__file__).resolve().with_name('vulporyn.sh')
assert script.is_file(), 'TUI entry point missing'
with tempfile.TemporaryDirectory() as tmp:
    root=Path(tmp);(root/'source').mkdir();(root/'dst').mkdir()
    (root/'source'/'first').write_bytes(b'wrong')
    (root/'source'/'second file').write_bytes(b'bytes\0\xff')
    env=dict(os.environ, HOME=tmp,HISTFILE='/dev/null',INPUTRC='/dev/null',TERM='xterm-256color',TMPDIR=tmp,TEMP=tmp,TMP=tmp,LANG='C.UTF-8')
    argv=[shutil.which('bash'),'--noprofile','--norc',str(script)]
    demo = '--demo' in sys.argv
    if os.name=='nt':
        import winpty
        argv[-1]='/'+script.drive[0].lower()+script.as_posix()[2:]
        env['TMPDIR']='/'+root.drive[0].lower()+root.as_posix()[2:];env['HOME']=env['TMPDIR']
    if demo:
        argv.append('--demo')
    if os.name=='nt':
        p=winpty.PtyProcess.spawn(argv,cwd=tmp,env=env)
        send=p.write
        def read():return p.read(2048)
    else:
        import pty,signal
        pid,fd=pty.fork()
        if pid==0:
            os.chdir(tmp);os.execve(argv[0],argv,env)
        def send(s):os.write(fd,s.encode())
        def read():return os.read(fd,2048).decode('utf-8','replace')
    q=queue.Queue()
    def drain():
        try:
            while True:
                part=read()
                if not part:break
                q.put(part)
        except (OSError, EOFError): pass
    threading.Thread(target=drain,daemon=True).start()
    def expect(pattern,timeout=6):
        end=time.monotonic()+timeout;s=''
        while pattern not in s:
            try:s+=q.get(timeout=max(0.01,end-time.monotonic()))
            except queue.Empty:raise AssertionError((pattern,repr(s[-700:])))
        return s
    try:
        greeting=expect('vp$')
        assert 'Esc' not in greeting
        if demo:
            assert '0.0.18' in greeting, 'missing isolated demo'
            work,=root.glob('vulporyn.*/demo')
            send('ls source\r');expect('project');time.sleep(.4)
            send('\x18c');expect('Esc');send(' ');time.sleep(.25)
            send('\x1b[B');time.sleep(.25);send(' ');time.sleep(.25);send('\r');expect('vp$')
            send('cd dest\r');expect('vp$');send('\x18v');expect('[y/N]');send('y\r');expect('vp$',12)
            assert sorted(x.name for x in (work/'dest').iterdir())==['example.txt','project']
            for f in ('example.txt','project/notes.txt'):
                assert (work/'dest'/f).read_bytes()==(work/'source'/f).read_bytes()
            send('exit\r');time.sleep(.6)
            if os.name=='nt': assert not p.isalive()
            else: assert os.waitpid(pid,0)[1]==0;pid=None
            assert not work.exists()
            print('PASS: isolated demo, Ctrl-X c, Space, skipped middle, Ctrl-X v, group bytes, cleanup')
            sys.exit(0)
        send('printf BAD > should-not-exist');time.sleep(.12);send('\x03');expect('vp$')
        assert not (root/'should-not-exist').exists()
        send('ls source\r');expect('second');time.sleep(.25)
        send('\x18c');expect('Esc');send('\x1b');time.sleep(.55)
        send('\x18c');expect('Esc');send('\x1b[B');time.sleep(.15);send('\r');expect('second file');time.sleep(.35)
        send('cd dst\r');expect('vp$');send('\x18v');expect('[y/N]');send('n\r');expect('vp$');assert not (root/'dst'/'second file').exists()
        send('\x18v');expect('[y/N]');send('y\r');expect('vp$');assert (root/'dst'/'second file').read_bytes()==b'bytes\0\xff'
        assert not (root/'dst'/'first').exists()
        send('exit\r');time.sleep(.45)
        if os.name=='nt':assert not p.isalive()
        else:assert os.waitpid(pid,0)[1]==0;pid=None
        assert not list(root.glob('vulporyn.*'))
        print('PASS: clean Bash prompt, ls source, Ctrl-X c, Esc, arrow, Enter, cd, Ctrl-X v, n/y, exact file bytes, exit cleanup')
    finally:
        if os.name=='nt':
            if p.isalive():p.terminate(force=True)
        elif pid:
            os.kill(pid,signal.SIGHUP);os.waitpid(pid,0)
