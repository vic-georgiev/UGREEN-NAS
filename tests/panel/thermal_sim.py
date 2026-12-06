"""Simulated DXP8800 Plus sensors for tests: fake hwmon tree whose temperatures follow the PWMs.
usage: thermal_sim.py <root> <time-scale>   (stops when <root>/stop exists)"""
import os, time, sys, math
from pathlib import Path


def put(path, text):  # atomic, like sysfs: a reader never sees a half-written file
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, path)

R = Path(sys.argv[1]); scale = float(sys.argv[2])
def mk(i, name, dev):
    hw = R/"hwmon"/f"hwmon{i}"; hw.mkdir(parents=True); (hw/"name").write_text(name+"\n")
    d = R/"devices"/dev; d.mkdir(parents=True, exist_ok=True); (hw/"device").symlink_to(d); return hw, d
chip,_ = mk(0,"it8613","platform/it87.2608")
for c in (2,3,4):
    (chip/f"pwm{c}").write_text("128\n"); (chip/f"pwm{c}_enable").write_text("2\n"); (chip/f"fan{c}_input").write_text("900\n")
S = {}
# Like the DXP8800 Plus: two 4-port SATA controllers under root ports 1d.0 (bays 1-4) and 1d.2 (bays
# 5-8), plus a Thunderbolt enclosure probed first, which takes ata1-2 and must be ignored.
ctrl = {1: "pci0000:00/0000:00:1d.0/0000:59:00.0", 2: "pci0000:00/0000:00:1d.2/0000:5a:00.0"}
for b in range(1,9):
    port = b + 2
    hw,_ = mk(b,"drivetemp",f"{ctrl[1 if b <= 4 else 2]}/ata{port}/host{port}/target/{port}:0:0:0"); S[f"bay{b}"]=(hw/"temp1_input",38.0)
for i,port in ((20,1),(21,2)):
    hw,d = mk(i,"drivetemp",f"pci0000:00/0000:00:07.0/0000:04:00.0/ata{port}/host{port}/target/{port}:0:0:0")
    (hw/"temp1_input").write_text("60000\n"); (d/"model").write_text("ST4000DM004-2CV1\n")
    (d/"block"/f"sd{chr(104+port)}").mkdir(parents=True)
for i,a in ((9,"50"),(10,"52")):
    hw,_ = mk(i,"spd5118",f"pci0000:00/i2c-0/0-00{a}"); S[f"ram{a}"]=(hw/"temp1_input",36.0)
for i,(n,m) in ((11,("nvme0","WDC WDS500G2B0C-00PXH0")),(12,("nvme1","Patriot M.2 P320 256GB"))):
    hw,d = mk(i,"nvme",f"pci0000:00/nvme/{n}"); (d/"model").write_text(m+"\n"); S[n]=(hw/"temp1_input",30.0)
S["cpu"]=(chip/"temp1_input",44.0); S["board"]=(chip/"temp2_input",30.0)
T = {k:v for k,(p,v) in S.items()}
(R/"ready").write_text("1")
last = time.time()
while not (R/"stop").exists():
    now = time.time(); dt = (now-last)/(60*scale); last = now
    try:
        p = {c:int((chip/f"pwm{c}").read_text())/255 for c in (2,3,4)}
    except ValueError:
        continue
    L, Rt, C = p[3], p[4], p[2]
    for k in T:
        if k.startswith("bay"):
            b=int(k[3:]); wl = max(0,(5-b)/4); wr = max(0,(b-4)/4); wl = wl or (0.5 if b in (5,6) else 0); wr = wr or (0.5 if b in (3,4) else 0)
            eq = 58 - 22*min(1, 2*(wl*L + wr*Rt)) ; tau=12
        elif k.startswith("ram"): eq = 45 - 14*Rt - 3*C; tau=4
        elif k=="nvme0": eq = 40 - 9*Rt - 2*C; tau=5
        elif k=="nvme1": eq = 34 - 10*L; tau=3
        elif k=="cpu": eq = 50 - 6*Rt - 8*C; tau=2
        else: eq = 34 - 14*L; tau=2
        T[k] += (eq - T[k]) * (1-math.exp(-dt/tau))
        put(S[k][0], f"{int(T[k]*1000)}\n")
    for c in (2,3,4): put(chip/f"fan{c}_input", f"{int(p[c]*1900)}\n")
    time.sleep(0.005)
