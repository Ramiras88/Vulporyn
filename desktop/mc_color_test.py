from upload_test import UploadApp,fixture,Path,sys,time,capture
import asyncio
with fixture() as f:
    pair=[]
    f.key_probe=lambda p:pair.extend([asyncio.get_running_loop(),p])
    app=UploadApp(Path(sys.argv[1]).resolve(strict=True),f)
    try:
        app.connect(f)
        screen='\033[?1049h\033[H\033[2J\033[30;46m   Left     File     Command     Options     Right   \033[0m\r\n'
        for i in range(18):
            color,txt=[('33;44','       Name                 Size      Modify time'),('30;46',' /..                       UP--DIR'),('97;44',' /projects'),('37;44','  README.md                2048'),('36;44','  run.sh                   1024')][min(i,4)] if i<5 else ('37;44','')
            screen+='\033['+color+'m'+txt.ljust(52)+'\033[0m\r\n'
        screen+='\033[30;46m 1Help     2Menu     3View     4Edit      10Quit    \033[0m'
        pair[0].call_soon_threadsafe(pair[1].stdout.write,screen);time.sleep(.4)
        im=capture(app.h,'mc-palette').convert('RGB');print(sorted(im.getcolors(100000),reverse=True)[:5]);assert im.getcolors(100000) and sum(1 for c in im.getdata() if c==(97,175,239))<500
        assert sum(1 for c in im.getdata() if c==(26,42,66))>50000
    finally:app.close()
