import subprocess,time,psutil,win32gui as g,win32process as wp,sys
from pathlib import Path
exe=Path(sys.argv[1]).resolve() if len(sys.argv)>1 else Path(__file__).parent/'target/release/vulporyn.exe'
p=subprocess.Popen([exe,'--cmd'])
proc=psutil.Process(p.pid)
def wait(fn):
 for _ in range(120):
  if fn():return
  time.sleep(.1)
 raise AssertionError('timeout')
def shells():return [c.name().lower() for c in proc.children(recursive=True) if c.is_running()]
def windows():
 found=[]
 g.EnumWindows(lambda h,l:found.append(h) if wp.GetWindowThreadProcessId(h)[1]==p.pid and g.GetClassName(h)=='VulporynWindow' else None,None)
 return found
try:
 wait(lambda:windows() and 'cmd.exe' in shells());h=windows()[0]
 print('CMD started',shells())
 import ctypes,win32ui
 from PIL import Image,ImageChops
 def shot(name):
  time.sleep(.45)
  if g.IsIconic(h):
   g.ShowWindow(h,9);time.sleep(.4)
  _,_,w,d=g.GetClientRect(h);assert w>=440 and d>=210,(w,d)
  dc=g.GetDC(h);src=win32ui.CreateDCFromHandle(dc);dst=src.CreateCompatibleDC();bmp=win32ui.CreateBitmap();bmp.CreateCompatibleBitmap(src,w,d);dst.SelectObject(bmp)
  assert ctypes.windll.user32.PrintWindow(h,dst.GetSafeHdc(),3)
  im=Image.frombuffer('RGB',(w,d),bmp.GetBitmapBits(True),'raw','BGRX',0,1).copy()
  dst.DeleteDC();g.ReleaseDC(h,dc);g.DeleteObject(bmp.GetHandle());im.save(name+'.png');return im
 def click(x,y):
  for msg in [513,514]:g.PostMessage(h,msg,int(msg==513),x+(y<<16))
 def enter(s):
  for c in s+'\r':g.PostMessage(h,258,ord(c),0)
 time.sleep(.4);enter('cd /d %SystemRoot%');enter('cls');enter('echo Привет, Vulporyn!');time.sleep(.4)
 im=shot('cmd');assert len(im.getcolors(100000))>10
 height=next(y for y in range(60) if im.getpixel((450,y)) != im.getpixel((450,10)))
 assert height==30, f'toolbar: {height}px instead of 30px'
 for y,hit in [(29,2),(30,1)]:
  sx,sy=g.ClientToScreen(h,(450,y));assert g.SendMessage(h,132,0,(sx&65535)|((sy&65535)<<16))==hit
 for m,x in [(513,18),(512,94),(514,94)]:g.PostMessage(h,m,int(m in (513,512)),x+(63<<16))
 area=(16,58,94,78)
 assert ImageChops.difference(im.crop(area),shot('selection').crop(area)).getbbox()
 click(18,63);assert not ImageChops.difference(im.crop(area),shot('unselected').crop(area)).getbbox()
 click(218,15);wait(lambda:'pwsh.exe' in shells() or 'powershell.exe' in shells());time.sleep(1.3)
 enter('Set-Location $env:SystemRoot');enter('Clear-Host');enter("Write-Host 'Привет из PowerShell' -ForegroundColor Cyan");time.sleep(.6);im2=shot('pwsh');print('both',shells());assert ImageChops.difference(im,im2).getbbox()
 enter('1..120 | ForEach-Object { "line $_" }');time.sleep(.8);bottom=shot('rows');g.PostMessage(h,522,120<<16,0);up=shot('scroll');assert ImageChops.difference(bottom,up).getbbox()
 click(100,15);time.sleep(.4);assert not ImageChops.difference(im.crop((0,48,900,119)),shot('return').crop((0,48,900,119))).getbbox()
 g.MoveWindow(h,80,80,820,510,True);time.sleep(.3);shot('resize');click(338,15);wait(lambda:'pwsh.exe' not in shells() and 'powershell.exe' not in shells());print('closed PowerShell',shells())
 kids=proc.children(recursive=True)
 g.PostMessage(h,16,0,0);assert p.wait(5)==0;time.sleep(.5);assert not any(c.is_running() for c in kids);print('PASS: startup, tabs, scroll, resize, shutdown')
finally:
 if p.poll() is None:
  remaining=windows()
  if remaining:g.PostMessage(remaining[0],16,0,0)
  try:p.wait(4)
  except subprocess.TimeoutExpired:p.terminate();p.wait(4)
