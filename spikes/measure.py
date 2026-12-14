"""Local Windows graphics experiment. No shell, network, clipboard or global input."""
import argparse, json, queue, subprocess, threading, time
from pathlib import Path
import psutil, win32gui as gui, win32process as wp, win32pdh as pdh
from PIL import Image
from statistics import median
from math import ceil
clock=time.perf_counter

class GPU:
    def __init__(self,pid):
        self.q=pdh.OpenQuery()
        self.counters={}
        try:
            for name,key in [('GPU Engine','Utilization Percentage'),('GPU Process Memory','Dedicated Usage')]:
                instances=pdh.EnumObjectItems(None,None,name,400)[1]
                self.counters[key]=[pdh.AddCounter(self.q,fr'\{name}({s})\{key}') for s in instances if s.startswith('pid_'+str(pid)+'_')]
            pdh.CollectQueryData(self.q)
        except Exception as e: print('GPU counters unavailable',repr(e),flush=True)
    def read(self):
        try:pdh.CollectQueryData(self.q)
        except Exception:return None,None
        out=[]
        for k in ('Utilization Percentage','Dedicated Usage'):
            arr=[]
            for c in self.counters.get(k,[]):
                try:arr.append(pdh.GetFormattedCounterValue(c,pdh.PDH_FMT_DOUBLE)[1])
                except Exception:pass
            out.append(None if not arr else max(arr) if k.startswith('Util') else sum(arr)/1048576)
        return out

def cpu(p):
    t=p.cpu_times();return t.user+t.system

def measure(exe,tabs,software,snapshot,idle):
    q=queue.Queue();hwnd=0;gpu=None
    start=clock();p=subprocess.Popen([exe,str(tabs)]+(['--software'] if software else []),stdout=subprocess.PIPE,stderr=subprocess.STDOUT,creationflags=subprocess.CREATE_NO_WINDOW,cwd=Path(exe).parent)
    def reader():
        assert p.stdout is not None
        for line in p.stdout:q.put((clock(),line.decode('utf8','replace').strip()))
    threading.Thread(target=reader,daemon=True).start()
    try:
        proc=psutil.Process(p.pid);ready=None;log=[]
        while clock()-start<20 and not (hwnd and ready):
            windows=[]
            def find(h,_):
                if gui.IsWindowVisible(h) and wp.GetWindowThreadProcessId(h)[1]==p.pid and gui.GetClientRect(h)[2]>300:windows.append(h)
            gui.EnumWindows(find,None)
            if windows:hwnd=windows[0]
            while not q.empty():
                t,s=q.get();log.append(s[:200]);
                if s=='READY':ready=t
            if p.poll() is not None:break
            time.sleep(.005)
        if not (ready and hwnd):raise RuntimeError(('No visible window or READY',hwnd,log[-8:],p.poll()))
        time.sleep(.5)
        width,height=gui.GetClientRect(hwnd)[2:]
        if snapshot:
            # Capture only this application's client surface, not the desktop.
            import win32ui,ctypes
            dc=gui.GetDC(hwnd);src=win32ui.CreateDCFromHandle(dc);dst=src.CreateCompatibleDC();bmp=win32ui.CreateBitmap();bmp.CreateCompatibleBitmap(src,width,height);dst.SelectObject(bmp)
            ok=ctypes.windll.user32.PrintWindow(hwnd,dst.GetSafeHdc(),3)
            if ok:Image.frombuffer('RGB',(width,height),bmp.GetBitmapBits(True),'raw','BGRX',0,1).save(snapshot)
            dst.DeleteDC();gui.ReleaseDC(hwnd,dc);gui.DeleteObject(bmp.GetHandle());time.sleep(.4)
        gpu=GPU(p.pid);a=clock();ut=cpu(proc);time.sleep(idle);idlecpu=100*(cpu(proc)-ut)/(clock()-a);ig,iv=gpu.read();m=proc.memory_info();tree=sum(c.memory_info().private for c in proc.children(recursive=True))+m.private
        timings=[];done=None;before=clock();ut=cpu(proc);key=0
        while clock()-before<25 and done is None:
            sent=clock();key+=1
            gui.PostMessage(hwnd,0x100,32,0x390001);gui.PostMessage(hwnd,0x101,32,0xC0390001)
            while True:
                try:t,s=q.get(timeout=3)
                except queue.Empty:raise RuntimeError(('No input acknowledgement',key,log[-5:]))
                if s.startswith('DONE '):done=int(s.split()[1])/1000;break
                if s.startswith('KEY '):
                    timings.append((t-sent)*1000);break
                log.append(s[:160])
            if not done:time.sleep(.013)
        if not done:raise RuntimeError('Workload not finished')
        loadcpu=100*(cpu(proc)-ut)/(clock()-before);lg,lv=gpu.read()
        values=dict(tabs=tabs,size=f'{width}x{height}',ready_ms=(ready-start)*1000,private_mib=m.private/1048576,tree_mib=tree/1048576,rss_mib=m.rss/1048576,peak_rss=proc.memory_info().peak_wset/1048576,idle_cpu=idlecpu,idle_gpu=ig,idle_vram=iv,load_cpu=loadcpu,load_gpu=lg,load_vram=lv,rows_ms=done,inputs=len(timings),p50_ms=median(timings),p95_ms=sorted(timings)[ceil(.95*len(timings))-1])
        return {k:round(v,3) if isinstance(v,float) else v for k,v in values.items()}
    finally:
        if gpu:pdh.CloseQuery(gpu.q)
        if hwnd and gui.IsWindow(hwnd):gui.PostMessage(hwnd,16,0,0)
        try:p.wait(timeout=2)
        except subprocess.TimeoutExpired:p.terminate();p.wait(timeout=5)

if __name__=='__main__':
    ap=argparse.ArgumentParser();ap.add_argument('exe');ap.add_argument('--software',action='store_true');ap.add_argument('--idle',type=float,default=5);ap.add_argument('--snapshot');ap.add_argument('--tabs',type=int,nargs='+',default=[1,10]);ap.add_argument('--repeat',type=int,default=5);ap.add_argument('--out',required=True);args=ap.parse_args()
    with open(args.out,'x',encoding='utf8') as f:
        for k in range(args.repeat):
            for tabs in args.tabs:
                r=measure(str(Path(args.exe).resolve()),tabs,args.software,args.snapshot if not k and tabs==args.tabs[0] else None,args.idle);r['run']=k+1;print(r,flush=True);print(json.dumps(r),file=f,flush=True)
