import sys,time,tempfile,shutil
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
import vm
image=Path(sys.argv[1]); base=Path(tempfile.mkdtemp(dir='/tmp'))
net=vm.make_network(base)
for n in range(int(sys.argv[2])):
    f=base/f"m{n}"; t=time.time(); m=vm.Machine(image,f); m.set_up(); w=time.time()-t; m.start()
    d=time.time()+90; said=""
    while time.time()<d:
        said=(f/"serial.log").read_text(errors="replace") if (f/"serial.log").exists() else ""
        if "starting Boot" in said or "failed" in said: break
        time.sleep(.3)
    print(n, f"write {w:.0f}s", "FAILED" if "failed" in said else "starts" if "starting" in said else "nothing", flush=True)
    if "failed" in said:
        m.monitor("system_reset")
        time.sleep(20)
        print("after a reset:", (f / "serial.log").read_text(errors="replace")[len(said):][-400:])
    m.cut_power(); shutil.rmtree(f)
net.kill()
