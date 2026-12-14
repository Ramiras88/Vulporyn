"""Measure private process memory in an isolated Vulporyn session."""
from pathlib import Path
import psutil, subprocess, time, win32gui as g, win32process as wp
exe=Path(__file__).parent/'target/release/vulporyn.exe'
for args in (['--cmd'],[]):
    p=subprocess.Popen([exe,*args])
    app=psutil.Process(p.pid)
    handles=[]
    try:
        time.sleep(3)
        g.EnumWindows(lambda h,l:handles.append(h) if wp.GetWindowThreadProcessId(h)[1]==p.pid and g.GetClassName(h)=='VulporynWindow' else None,None)
        h=handles[0]
        start=time.monotonic();a=app.cpu_times();time.sleep(5);b=app.cpu_times();dt=time.monotonic()-start
        family=[app]+app.children(recursive=True)
        print([(s.name(),round(s.memory_info().private/1048576,2)) for s in family], 'sum MiB',round(sum(s.memory_info().private for s in family)/1048576,2),'app rss',round(app.memory_info().rss/1048576,2),'app idle CPU%',round(100*(b.user+b.system-a.user-a.system)/dt,3))
    finally:
        if handles:g.PostMessage(handles[0],16,0,0)
        try:p.wait(4)
        except subprocess.TimeoutExpired:p.terminate()
