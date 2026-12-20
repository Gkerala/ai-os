"""시스템 상태: CPU·메모리·디스크·네트워크·GPU 전체 사용률(%)과 프로세스별 사용량.

읽기만 한다 — 프로세스 종료·우선순위 변경 같은 조작은 없다.
사용률은 두 번 잰 값의 차이로 구하므로, 화면을 보고 있을 때만 백그라운드에서 3초마다 잰다
(마지막 요청 뒤 60초가 지나면 멈춘다).

- CPU·메모리·프로세스: psutil
- 디스크: 작업 관리자와 같은 '활성 시간' = 100 - PhysicalDisk(_Total) % Idle Time (Windows 성능 카운터)
- 네트워크: 실제 어댑터마다 (보내기+받기 bps) / 링크 속도, 가장 높은 값. 가상 어댑터(WSL·VMware·Tailscale·VPN 등)는 뺀다
- GPU 전체: nvidia-smi. 프로세스별 GPU: 성능 카운터 GPU Engine (엔진 종류별 합 중 최댓값, 작업 관리자 방식)
- ai-os 자신(0.12.1): 이 웹 서버 프로세스 + 자식 전부(claude -p·git·nvidia-smi 등) + venv 런처 부모를 합친다.
  브리핑 작업('ai-os daily brief', run_brief.py)은 별도 프로세스라 실행 중일 때만 명령줄로 찾아 따로 합친다.
- 프로세스별 네트워크는 Windows가 일반 API로 주지 않아(ETW 필요) 넣지 않는다.
  프로세스 'I/O'는 디스크·네트워크·기타 입출력을 합친 값이다.
"""
from __future__ import annotations

import ctypes
import os
import re
import subprocess
import sys
import threading
import time
from collections import defaultdict

from aios.proc import NO_WINDOW

try:
    import psutil
except ImportError:  # 테스트·다른 OS에서도 모듈은 읽히게
    psutil = None

INTERVAL = 3.0
IDLE_STOP = 60.0
BRIEF_SCRIPT = "run_brief.py"  # 작업 스케줄러 'ai-os daily brief'가 돌리는 스크립트


# ---------- 계산 (순수 함수, 테스트 대상) ----------

def pct(part: float, whole: float) -> float:
    if not whole or whole <= 0:
        return 0.0
    return round(max(0.0, min(100.0, 100.0 * part / whole)), 1)


def cpu_pct(cpu_seconds: float, elapsed: float, ncpu: int) -> float:
    """프로세스 CPU 시간 증가분 → 전체 CPU 대비 % (작업 관리자처럼 코어 수로 나눔)."""
    return pct(cpu_seconds, elapsed * max(ncpu, 1))


# 가상 어댑터: 실제 회선이 아니라서 % 기준으로 쓰면 값이 틀어진다 (Tailscale 트래픽도 실제 어댑터를 지나간다)
VIRTUAL_NIC = re.compile(r"vethernet|hyper-v|wsl|vmware|virtualbox|vbox|loopback|pseudo|tailscale|wireguard|zerotier|"
                         r"sstap|tap-|tun|vpn|npcap|bluetooth|docker", re.I)


def group_usage(procs: list[dict], pids: set[int]) -> dict | None:
    """프로세스 목록에서 pids에 든 것만 합친다. 하나도 없으면 None. CPU·GPU는 100%를 넘지 않게."""
    sel = [p for p in procs if p["pid"] in pids]
    if not sel:
        return None
    s = lambda k: sum(p.get(k) or 0.0 for p in sel)
    return {"n": len(sel), "cpu": round(min(100.0, s("cpu")), 1), "mem_mb": round(s("mem_mb"), 1),
            "mem": round(s("mem"), 2), "gpu": round(min(100.0, s("gpu")), 1), "io_mbs": round(s("io_mbs"), 2)}


def aios_usage(procs: list[dict], web: set[int], brief: set[int]) -> dict:
    """ai-os가 쓰는 몫: web(이 서버와 자식), brief(실행 중인 브리핑 작업과 자식), all(둘을 합침).
    procs의 각 항목에 'aios': 'web' | 'brief'를 붙인다(표 강조용)."""
    brief = brief - web
    for p in procs:
        if p["pid"] in web:
            p["aios"] = "web"
        elif p["pid"] in brief:
            p["aios"] = "brief"
    return {"web": group_usage(procs, web), "brief": group_usage(procs, brief), "all": group_usage(procs, web | brief)}


def is_virtual_nic(name: str) -> bool:
    return bool(VIRTUAL_NIC.search(name or ""))


_GPU_INST = re.compile(r"pid_(\d+)_.*engtype_(.+)$")


def gpu_by_pid(samples: dict[str, float]) -> dict[int, float]:
    """GPU Engine 카운터 인스턴스(pid_123_luid_..._eng_0_engtype_3D) → pid별 %.
    같은 엔진 종류는 더하고, 종류 중 가장 큰 값을 그 프로세스의 GPU %로 본다."""
    per = defaultdict(lambda: defaultdict(float))
    for name, v in samples.items():
        m = _GPU_INST.search(name)
        if m and v > 0:
            per[int(m.group(1))][m.group(2)] += v
    return {pid: round(min(100.0, max(engs.values())), 1) for pid, engs in per.items()}


def gpu_total_from_engines(samples: dict[str, float]) -> float:
    """nvidia-smi가 없을 때: 엔진 종류별 전체 합 중 최댓값."""
    tot = defaultdict(float)
    for name, v in samples.items():
        m = _GPU_INST.search(name)
        if m and v > 0:
            tot[m.group(2)] += v
    return round(min(100.0, max(tot.values())), 1) if tot else 0.0


def parse_nvidia_smi(out: str) -> dict | None:
    """`nvidia-smi --query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu --format=csv,noheader,nounits` 첫 줄."""
    line = out.strip().splitlines()[0] if out.strip() else ""
    parts = [p.strip() for p in line.split(",")]
    if len(parts) < 5:
        return None
    try:
        util, used, total, temp = (float(p) for p in parts[1:5])
    except ValueError:
        return None
    return {"name": parts[0], "pct": round(util, 1), "mem_used_mb": used, "mem_total_mb": total,
            "mem_pct": pct(used, total), "temp": temp}


def net_pct(prev: dict, cur: dict, speeds_mbps: dict, elapsed: float) -> dict:
    """어댑터별 바이트 카운터 두 번 → 가장 바쁜 어댑터의 링크 대비 %와 전체 보내기/받기 Mbps."""
    best, best_name, up, down = 0.0, None, 0.0, 0.0
    for nic, (sent, recv) in cur.items():
        if nic not in prev or elapsed <= 0:
            continue
        ds = max(0, sent - prev[nic][0]) * 8 / elapsed
        dr = max(0, recv - prev[nic][1]) * 8 / elapsed
        speed = speeds_mbps.get(nic) or 0
        if speed <= 0 or is_virtual_nic(nic):
            continue
        up += ds
        down += dr
        p = pct(ds + dr, speed * 1e6)
        if p >= best:
            best, best_name = p, nic
    return {"pct": best, "nic": best_name, "up_mbps": round(up / 1e6, 2), "down_mbps": round(down / 1e6, 2)}


# ---------- Windows 성능 카운터 (ctypes, pywin32 없이) ----------

class _FmtValue(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [("longValue", ctypes.c_long), ("doubleValue", ctypes.c_double), ("largeValue", ctypes.c_longlong)]
    _fields_ = [("CStatus", ctypes.c_ulong), ("u", _U)]


class _FmtItem(ctypes.Structure):
    _fields_ = [("szName", ctypes.c_wchar_p), ("FmtValue", _FmtValue)]


class Pdh:
    """성능 카운터 묶음. add()로 넣고 collect()를 두 번 이상 부른 뒤 값을 읽는다."""
    FMT_DOUBLE, FMT_NOCAP100, MORE_DATA = 0x200, 0x8000, 0x800007D2

    def __init__(self):
        self.ok = sys.platform == "win32"
        self.q = ctypes.c_void_p()
        if self.ok:
            self.pdh = ctypes.WinDLL("pdh")
            self.ok = self.pdh.PdhOpenQueryW(None, None, ctypes.byref(self.q)) == 0

    def add(self, path: str):
        if not self.ok:
            return None
        h = ctypes.c_void_p()
        return h if self.pdh.PdhAddEnglishCounterW(self.q, path, None, ctypes.byref(h)) == 0 else None

    def collect(self) -> bool:
        return self.ok and self.pdh.PdhCollectQueryData(self.q) == 0

    def value(self, h) -> float | None:
        if h is None:
            return None
        v = _FmtValue()
        if self.pdh.PdhGetFormattedCounterValue(h, self.FMT_DOUBLE | self.FMT_NOCAP100, None, ctypes.byref(v)) != 0:
            return None
        return v.u.doubleValue

    def array(self, h) -> dict[str, float]:
        if h is None:
            return {}
        size, count = ctypes.c_ulong(0), ctypes.c_ulong(0)
        flags = self.FMT_DOUBLE | self.FMT_NOCAP100
        r = self.pdh.PdhGetFormattedCounterArrayW(h, flags, ctypes.byref(size), ctypes.byref(count), None)
        if r & 0xFFFFFFFF != self.MORE_DATA or not size.value:
            return {}
        buf = ctypes.create_string_buffer(size.value)
        if self.pdh.PdhGetFormattedCounterArrayW(h, flags, ctypes.byref(size), ctypes.byref(count), buf) != 0:
            return {}
        items = ctypes.cast(buf, ctypes.POINTER(_FmtItem))
        return {items[i].szName: items[i].FmtValue.u.doubleValue for i in range(count.value)
                if items[i].FmtValue.CStatus in (0, 1)}


def nvidia_smi() -> dict | None:
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu",
                            "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=5,
                           creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return None
    return parse_nvidia_smi(r.stdout) if r.returncode == 0 else None


# ---------- 표본 수집 ----------

class Sampler:
    def __init__(self, interval: float = INTERVAL, idle_stop: float = IDLE_STOP):
        self.interval, self.idle_stop = interval, idle_stop
        self.lock = threading.Lock()
        self.latest: dict | None = None
        self.last_access = 0.0
        self.thread: threading.Thread | None = None
        self._prev = None
        self._pdh = None

    def snapshot(self) -> dict:
        """가장 최근 값. 처음이면 바로 두 번 재서 돌려주고, 백그라운드 측정을 켠다."""
        self.last_access = time.monotonic()
        with self.lock:
            if self.thread is None or not self.thread.is_alive():
                self.thread = threading.Thread(target=self._loop, daemon=True, name="sysmon")
                self.thread.start()
        deadline = time.monotonic() + 5
        while self.latest is None and time.monotonic() < deadline:
            time.sleep(0.05)
        return self.latest or {"available": False, "error": "측정 준비 중"}

    def _loop(self):
        try:
            self._init()
            time.sleep(0.5)
            while time.monotonic() - self.last_access < self.idle_stop:
                self.latest = self._sample()
                time.sleep(self.interval)
        except Exception as e:  # 측정이 실패해도 웹은 계속
            self.latest = {"available": False, "error": f"{type(e).__name__}: {e}"}
        finally:
            self._prev = None

    def _init(self):
        if psutil is None:
            raise RuntimeError("psutil이 설치되지 않았어요")
        if self._pdh is None:
            p = Pdh()
            self._pdh = (p, p.add(r"\PhysicalDisk(_Total)\% Idle Time"), p.add(r"\GPU Engine(*)\Utilization Percentage"))
        self._pdh[0].collect()
        psutil.cpu_percent(None)
        self._prev = self._read_raw()

    def _read_raw(self) -> dict:
        procs = {}
        # io_counters도 같은 한 번의 조회로 받는다(따로 부르면 시간이 두 배)
        for p in psutil.process_iter(["pid", "name", "cpu_times", "memory_info", "io_counters"]):
            info = p.info
            ct, mi, io = info.get("cpu_times"), info.get("memory_info"), info.get("io_counters")
            if ct is None or mi is None or info["pid"] == 0:  # pid 0 = System Idle Process (남는 CPU)
                continue
            iob = (io.read_bytes + io.write_bytes + getattr(io, "other_bytes", 0)) if io else None
            procs[info["pid"]] = {"name": info.get("name") or str(info["pid"]), "cpu": ct.user + ct.system,
                                  "rss": mi.rss, "io": iob}
        nics = {n: (c.bytes_sent, c.bytes_recv) for n, c in psutil.net_io_counters(pernic=True).items()}
        d = psutil.disk_io_counters()
        return {"t": time.monotonic(), "procs": procs, "nics": nics,
                "disk_ms": (d.read_time + d.write_time) if d else None}

    def _sample(self) -> dict:
        prev, cur = self._prev, self._read_raw()
        elapsed = max(cur["t"] - prev["t"], 1e-6)
        ncpu = psutil.cpu_count() or 1
        vm = psutil.virtual_memory()
        pdh, h_idle, h_gpu = self._pdh
        pdh.collect()

        idle = pdh.value(h_idle)
        if idle is not None:
            disk = round(max(0.0, min(100.0, 100.0 - idle)), 1)
        elif cur["disk_ms"] is not None and prev["disk_ms"] is not None:
            disk = pct((cur["disk_ms"] - prev["disk_ms"]) / 1000, elapsed)
        else:
            disk = 0.0

        stats = psutil.net_if_stats()
        speeds = {n: s.speed for n, s in stats.items() if s.isup}
        net = net_pct(prev["nics"], cur["nics"], speeds, elapsed)

        engines = pdh.array(h_gpu)
        gpu = nvidia_smi() or ({"name": None, "pct": gpu_total_from_engines(engines)} if engines else None)
        gpu_pid = gpu_by_pid(engines)

        procs = []
        for pid, c in cur["procs"].items():
            p0 = prev["procs"].get(pid)
            cpu = cpu_pct(c["cpu"] - p0["cpu"], elapsed, ncpu) if p0 and p0["name"] == c["name"] else 0.0
            io = ((c["io"] - p0["io"]) / elapsed) if p0 and c["io"] is not None and p0["io"] is not None else 0.0
            procs.append({"pid": pid, "name": c["name"], "cpu": cpu, "mem_mb": round(c["rss"] / 2**20, 1),
                          "mem": pct(c["rss"], vm.total), "io_mbs": round(max(io, 0) / 2**20, 2),
                          "gpu": gpu_pid.get(pid, 0.0)})
        procs.sort(key=lambda p: (p["cpu"], p["mem"]), reverse=True)
        aios = aios_usage(procs, *self._aios_pids())

        drives = []
        for part in psutil.disk_partitions(all=False):
            if "cdrom" in part.opts or not part.fstype:
                continue
            try:
                u = psutil.disk_usage(part.mountpoint)
            except (OSError, PermissionError):
                continue
            drives.append({"name": part.mountpoint.rstrip("\\"), "pct": round(u.percent, 1),
                           "used_gb": round(u.used / 2**30), "total_gb": round(u.total / 2**30)})

        self._prev = cur
        return {
            "available": True,
            "at": time.strftime("%H:%M:%S"),
            "total": {"cpu": round(psutil.cpu_percent(None), 1), "mem": round(vm.percent, 1), "disk": disk,
                      "net": net["pct"], "gpu": gpu["pct"] if gpu else None},
            "detail": {"ncpu": ncpu, "mem_used_gb": round(vm.used / 2**30, 1), "mem_total_gb": round(vm.total / 2**30, 1),
                       "net": net, "gpu": gpu, "drives": drives},
            "procs": procs,
            "aios": aios,
        }

    def _aios_pids(self) -> tuple[set[int], set[int]]:
        """(이 웹 서버 + 자식 + venv 런처 부모, 실행 중인 브리핑 작업 + 자식). 못 읽는 프로세스는 건너뛴다."""
        def tree(p) -> set[int]:
            out = {p.pid}
            try:
                out |= {c.pid for c in p.children(recursive=True)}
            except (psutil.Error, OSError):
                pass
            return out

        me = psutil.Process(os.getpid())
        web = tree(me)
        try:  # Windows venv의 python.exe는 진짜 파이썬을 자식으로 띄우는 런처 — 같은 명령줄인 부모도 ai-os
            par = me.parent()
            if par and par.name().lower().startswith("python") and par.cmdline()[1:] == me.cmdline()[1:]:
                web.add(par.pid)
        except (psutil.Error, OSError):
            pass
        brief: set[int] = set()
        for p in psutil.process_iter(["pid", "name"]):
            if p.pid in web or not (p.info.get("name") or "").lower().startswith("python"):
                continue
            try:
                if any(a.replace("\\", "/").endswith(BRIEF_SCRIPT) for a in p.cmdline()):
                    brief |= tree(p)
            except (psutil.Error, OSError):
                continue
        return web, brief
