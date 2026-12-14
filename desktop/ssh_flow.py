from ssh_manager_test import *
from ssh_fixture import fixture

def run(exe,tmp,f):
    a=App(exe,tmp)
    def cmd(i):g.PostMessage(a.h,273,i,0);time.sleep(.2)
    def button(i):g.PostMessage(a.m,273,i,0);time.sleep(.17)
    def ctl(i):return g.GetDlgItem(a.m,i)
    def field(i,s):g.SendMessage(ctl(i),12,0,s)
    def confirm():
        d=wait(lambda:windows(a.p.pid,'#32770'),'confirmation')[0];g.PostMessage(d,273,6,0);time.sleep(.35)
    def add(name,user,auth,group):
        button(102);field(201,name);field(202,f'{user}@127.0.0.1:{f.port}');field(203,group)
        g.SendMessage(ctl(204),334,auth,0);g.SendMessage(a.m,273,(1<<16)+204,ctl(204))
        if auth==2:field(205,f.key)
        button(220+auth);button(207);button(208)
        assert not windows(a.p.pid,'#32770')
    try:
        known=Path(tmp)/'known_hosts';known.write_bytes(f'[127.0.0.1]:{f.port} '.encode()+f.host_public_key)
        a.manager(2);add('Тестовый стенд','demo',1,'Разработка');add('Сборка','demo',2,'Лаборатория')
        button(113);g.PostMessage(a.m,16,0,0);time.sleep(.3);a.close();a=App(exe,tmp);a.manager(-1)
        assert g.GetClientRect(a.m)[2]>600
        assert g.SendMessage(ctl(104),395,0,0)==2
        for i in [112,111,110]:
            button(i);capture(a.m,'ssh-'+str(i))
        field(101,'Сборка');time.sleep(.2);assert g.SendMessage(ctl(104),395,0,0)==1
        g.PostMessage(ctl(101),256,13,0);wait(lambda:'ready' in f.events,'key connection')
        print('profiles, preferred view, search, key OK')
        def line(s):
            for char in s+'\r':g.PostMessage(a.h,258,ord(char),0)
            wait(lambda:'received:'+s in f.events,'echo')
        line('first');cmd(202);wait(lambda:f.events.count('ready')==2,'split');line('second');capture(a.h,'ssh-live')
        cmd(207);confirm();wait(lambda:f.events.count('ready')==3,'reconnect');line('third')
        assert f.events==['ready','received:first','ready','received:second','ready','received:third'],f.events
        print('split, reconnect without replay OK')
        # Exercise first-use confirmation with a fresh disposable trust store.
        known.unlink()
        a.manager(2);field(101,'стенд');time.sleep(.25);button(105)
        def dialogs():
            return [w for proc in psutil.Process(a.p.pid).children(recursive=True) if proc.name().lower()=='vulporyn.exe' for w in windows(proc.pid,'#32770')]
        import hashlib,base64
        pin='SHA256:'+base64.b64encode(hashlib.sha256(base64.b64decode(f.host_public_key.split()[1])).digest()).decode().rstrip('=')
        first=wait(dialogs,'first-use verification',9)[0]
        assert any(pin in g.GetWindowText(w) for w in children(first) if g.GetClassName(w)=='Static'),'host fingerprint mismatch'
        g.PostMessage(first,273,6,0);wait(lambda:not g.IsWindow(first),'first-use dismissal')
        dlg=wait(dialogs,'password UI',9)[0]
        edits=[w for w in children(dlg) if g.GetClassName(w).lower()=='edit' and g.GetWindowLong(w,-16)&32]
        assert len(edits)==1,'masked password field required'
        g.SendMessage(edits[0],12,0,f.password);g.PostMessage(dlg,273,1,0)
        wait(lambda:f.events.count('ready')==4,'password authentication');line('fourth')
        assert f.host_public_key.split()[1] in known.read_bytes()
        assert all(f.password.encode(enc) not in file.read_bytes() for file in Path(tmp).iterdir() if file.is_file() for enc in ['utf8','utf-16le'])
        print('password, no plaintext in profiles OK')
    finally:a.close()
if __name__=='__main__':
    with tempfile.TemporaryDirectory(dir='D:/AI/Hermes/cache/scratch') as t,fixture() as f:run(str(Path(sys.argv[1]).resolve()),t,f)
