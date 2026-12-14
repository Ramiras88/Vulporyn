from upload_test import *
from manual_ssh_test import text
exe=Path(sys.argv[1]).resolve(strict=True)
with fixture() as f:
    app=UploadApp(exe,f); dialogs=[]
    try:
        app.connect(f);f.slow=True
        for i in range(4):
            path=f.tmp/f'item-{i}.bin';path.write_bytes(bytes([65+i])*(12*1024*1024 if i<2 else 12345))
            drop(app.h,[path]);h=wait(lambda:list(set(windows(app.p.pid,UPLOAD))-set(dialogs)),'new review')[0];dialogs.append(h)
            wait(lambda:g.GetDlgItem(h,301),'review');g.SendMessage(g.GetDlgItem(h,301),12,0,'/target');click(h,START)
            center=wait(lambda:windows(app.p.pid,'VulporynTransfers'),'missing transfer center',2)[0]
        state=lambda:g.GetWindowText(center)
        wait(lambda:'2 / 2' in state(),'expected two running, two pending',2)
        wait(lambda:f.written>0,'progress');time.sleep(.45)
        assert g.GetClientRect(center)[2]<=155 and g.GetClientRect(center)[3]<=26,'oversized copy indicator'
        assert not windows(app.p.pid,UPLOAD),'duplicate progress dialog'
        capture(center,'mini-progress');g.PostMessage(center,514,0,(10<<16)|12)
        wait(lambda:g.GetClientRect(center)[3]>110,'open from indicator')
        g.PostMessage(center,273,513,0)
        wait(lambda:'2 / 1' in state(),'cancel queued',2)
        wait(lambda:f.written>0,'progress');time.sleep(.35);capture(center,'mini-expanded')
        assert not (f.target/'item-2.bin').exists()
        g.PostMessage(center,273,501,0);wait(lambda:g.GetClientRect(center)[3]<65,'fold')
        g.PostMessage(center,273,501,0);wait(lambda:g.GetClientRect(center)[3]>110,'unfold')
        g.PostMessage(center,273,510,0);f.slow=False
        wait(lambda:'0 / 0' in state(),'complete',35)
        assert not (f.target/'item-3.bin').exists() and not (f.target/'item-0.bin').exists();assert not list(f.target.glob('*.part'))
        for i in (1,2):assert (f.target/f'item-{i}.bin').read_bytes()==(f.tmp/f'item-{i}.bin').read_bytes()
        g.PostMessage(center,273,501,0);wait(lambda:not g.IsWindowVisible(center),'dismiss history')
        last=f.tmp/'last.txt';last.write_text('done');app.finish(app.start([last]))
        wait(lambda:not g.IsWindowVisible(center),'auto hide after success');assert (f.target/'last.txt').read_text()=='done'
        before=f.written
        g.PostMessage(app.h,273,214,0)
        wait(lambda:g.IsWindowVisible(center) and g.GetClientRect(center)[3]>110,'reopen completed history',2)
        assert '0 / 0' in state() and before==f.written
        g.PostMessage(app.h,273,214,0);wait(lambda:not g.IsWindowVisible(center),'close history')
        print('PASS: 2 active, 2 queued, pending cancellation, fold, cancel one, dispatch next, verified contents, history without replay')
    finally:
        for h in dialogs:
            if g.IsWindow(h):g.PostMessage(h,16,0,0)
        time.sleep(.5);app.close();wait(lambda:not f.ready.is_set(),'SSH release')
