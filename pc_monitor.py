#!/usr/bin/env python3
"""
PC Health Monitor v3.2.1 — Windows 系统健康监控工具
CPU/内存/硬盘/GPU(NVIDIA+AMD+Intel集显)/网络/电池 使用率 & 温度，右侧抽屉弹窗，系统托盘常驻。
v3.2.1: 修复 Windows 快速启动导致开机时长显示不准的问题。
"""

import tkinter as tk
from tkinter import ttk, Menu, font as tkfont, messagebox
import threading, time, queue, os, sys, json, subprocess, csv, atexit
from datetime import datetime
import psutil

try:  # GPU NVIDIA
    import pynvml; NVML_AVAILABLE = True
except ImportError: NVML_AVAILABLE = False

# AMD ADL (驱动自带 atiadlxx.dll，无需额外安装)
import ctypes as _ctypes
_AMD_DLL = os.path.join(os.environ.get("SystemRoot", "C:\\Windows"), "System32", "atiadlxx.dll")
if not os.path.exists(_AMD_DLL):
    _AMD_DLL = os.path.join(os.environ.get("SystemRoot", "C:\\Windows"), "System32", "atiadlxy.dll")
AMD_AVAILABLE = os.path.exists(_AMD_DLL)

try:  # WMI
    import pythoncom, wmi; WMI_AVAILABLE = True
except ImportError: pythoncom = None; WMI_AVAILABLE = False

try:  # Tray
    import pystray
    from PIL import Image, ImageDraw; SYSTRAY_AVAILABLE = True
except ImportError: SYSTRAY_AVAILABLE = False


# ═══════════════════════════════ CONFIG ═══════════════════════════════
APP_NAME = "PC健康监控"; APP_VERSION = "v3.2"
WINDOW_WIDTH, WINDOW_HEIGHT = 330, 580
REFRESH_INTERVAL = 1.0; HIDE_DELAY = 3.0

THEME_LIGHT = {
    "bg":"#f0f0f0","title_bg":"#e0e0e0","title_fg":"#333","fg_primary":"#222",
    "fg_secondary":"#666","bar_bg":"#f0f0f0","track_bg":"#c8c8c8","chart_bg":"#e8e8e8",
    "green":"#2ca02c","orange":"#e67e22","red":"#d62728",
}
THEME_DARK = {
    "bg":"#1e1e1e","title_bg":"#2d2d2d","title_fg":"#bbb","fg_primary":"#d0d0d0",
    "fg_secondary":"#999","bar_bg":"#1e1e1e","track_bg":"#3a3a3a","chart_bg":"#2a2a2a",
    "green":"#4ec94e","orange":"#e8a840","red":"#e84040",
}

CONFIG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
LOG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "monitor_log.csv")

def load_config():
    d = {"theme":"dark","auto_hide":True,"alert_cpu":85,"alert_gpu":82,"log_interval":60}
    try:
        if os.path.exists(CONFIG_FILE):
            with open(CONFIG_FILE,"r",encoding="utf-8") as f: d.update(json.load(f))
    except: pass
    return d
def save_config(cfg):
    try:
        with open(CONFIG_FILE,"w",encoding="utf-8") as f: json.dump(cfg,f,ensure_ascii=False,indent=2)
    except: pass

# ── System fonts ──
def _init_fonts():
    tmp = tk.Tk(); tmp.withdraw()
    try:
        df = tkfont.nametofont("TkDefaultFont"); f = df.cget("family"); s = df.cget("size")
    except: f, s = "Segoe UI", 9
    tmp.destroy(); return f, s
_SYS_FAMILY, _SYS_SIZE = _init_fonts()
FONT_UI     = (_SYS_FAMILY, _SYS_SIZE+4)
FONT_TITLE  = (_SYS_FAMILY, _SYS_SIZE+4, "bold")
FONT_VALUE  = ("Consolas", _SYS_SIZE+8, "bold")
FONT_DETAIL = (_SYS_FAMILY, _SYS_SIZE+3)
FONT_SMALL  = (_SYS_FAMILY, _SYS_SIZE+2)
FONT_PROC   = (_SYS_FAMILY, _SYS_SIZE+2)


# ═══════════════════════════════ SPARKLINE ═══════════════════════════════
class Sparkline:
    """环形缓冲区 + Canvas 迷你折线图"""
    def __init__(self, maxlen=60):
        self.data = [0.0] * maxlen
        self.pos = 0
        self.maxlen = maxlen
    def push(self, v):
        self.data[self.pos] = float(v)
        self.pos = (self.pos + 1) % self.maxlen
    def values(self):
        """按时间顺序返回 [oldest ... newest]"""
        return self.data[self.pos:] + self.data[:self.pos]

class SparklineWidget(tk.Canvas):
    def __init__(self, parent, width=65, height=20, **kw):
        super().__init__(parent, width=width, height=height, highlightthickness=0, bd=0, **kw)
        self.w, self.h = width, height
    def draw(self, sparkline: Sparkline, color="#4ec94e"):
        self.delete("all")
        vals = sparkline.values()
        if not vals: return
        n = len(vals)
        x_step = self.w / (n - 1) if n > 1 else self.w
        y_max = max(max(vals), 1.0)
        points = []
        for i, v in enumerate(vals):
            x = i * x_step
            y = self.h - (v / y_max * (self.h - 2)) - 1
            points.extend([x, y])
        if len(points) >= 4:
            self.create_line(*points, fill=color, width=1, smooth=True)


# ═══════════════════════════════ DATA ═══════════════════════════════
class MonitorData:
    __slots__ = ('cpu_percent','cpu_temp','memory_percent','memory_used_gb','memory_total_gb',
                 'disks','gpu_list','net_down_bps','net_up_bps','top_procs','timestamp',
                 'gpu_mem_used_gb','gpu_mem_total_gb','gpu_fan_pct','battery_percent',
                 'battery_charging','battery_left_min','uptime_hours','disk_io',
                 'uptime_warn_fast_startup')
    def __init__(self):
        self.cpu_percent=0.0; self.cpu_temp=None; self.memory_percent=0.0
        self.memory_used_gb=0.0; self.memory_total_gb=0.0
        self.disks=[]; self.gpu_list=[]; self.net_down_bps=0; self.net_up_bps=0
        self.top_procs=[]; self.timestamp=0.0
        self.gpu_mem_used_gb=0.0; self.gpu_mem_total_gb=0.0; self.gpu_fan_pct=None
        self.battery_percent=None; self.battery_charging=None; self.battery_left_min=None
        self.uptime_hours=0.0
        self.disk_io={}  # mount -> {read_bps, write_bps}
        self.uptime_warn_fast_startup=False  # 快速启动警告


# ═══════════════════════════════ MONITOR THREAD ═══════════════════════════════
# ═══════════════════════════════ AMD ADL WRAPPER ═══════════════════════════════
class AMDMonitor:
    """ctypes 封装 AMD ADL (atiadlxx.dll)，读取 GPU 温度/使用率/风扇。
    驱动自带 DLL，无需额外安装。DLL 不存在时静默禁用。"""

    def __init__(self):
        self._dll = None
        self._adapter_count = 0
        self._adapters = []   # [{'idx':0,'name':'...'}]
        if not AMD_AVAILABLE:
            return
        try:
            self._dll = _ctypes.CDLL(_AMD_DLL)
            # ADL_Main_Control_Create
            self._dll.ADL_Main_Control_Create.restype = _ctypes.c_int
            self._dll.ADL_Main_Control_Create.argtypes = [_ctypes.c_void_p, _ctypes.c_int]
            ret = self._dll.ADL_Main_Control_Create(None, 1)  # 1 = enum adapters
            if ret != 0:
                self._dll = None; return
            # GPU 数量
            self._dll.ADL_Adapter_NumberOfAdapters_Get.restype = _ctypes.c_int
            buf = _ctypes.c_int(0)
            ret = self._dll.ADL_Adapter_NumberOfAdapters_Get(_ctypes.byref(buf))
            if ret != 0 or buf.value == 0:
                self._dll.ADL_Main_Control_Destroy(); self._dll = None; return
            self._adapter_count = buf.value
            # 获取每个 GPU 名称
            self._load_adapter_info()
        except Exception:
            self._try_destroy(); self._dll = None; self._adapter_count = 0

    def _load_adapter_info(self):
        self._adapters = []
        for i in range(self._adapter_count):
            try:
                # ADL_Adapter_AdapterInfo_Get
                info = _ctypes.create_string_buffer(1024)
                _ctypes.cast(info, _ctypes.POINTER(_ctypes.c_int)).contents.value = 1024
                self._dll.ADL_Adapter_AdapterInfo_Get.restype = _ctypes.c_int
                self._dll.ADL_Adapter_AdapterInfo_Get.argtypes = [_ctypes.c_void_p, _ctypes.c_int]
                ret = self._dll.ADL_Adapter_AdapterInfo_Get(info, 1024)
                if ret == 0:
                    name_bytes = info[8:264]  # strAdapterName at offset 8, max 256 bytes
                    name = name_bytes.split(b'\x00')[0].decode('utf-8', errors='replace').strip()
                    if name:
                        self._adapters.append({'idx': i, 'name': name})
            except Exception:
                pass

    def _try_destroy(self):
        try:
            if self._dll:
                self._dll.ADL_Main_Control_Destroy.restype = _ctypes.c_int
                self._dll.ADL_Main_Control_Destroy()
        except Exception:
            pass

    def _temp_get(self, adapter_idx: int):
        try:
            temp_struct = _ctypes.c_int * 3  # iSize, iTemperature, iThermalDomainIndex
            buf = temp_struct(12, 0, 0)
            self._dll.ADL_Overdrive5_Temperature_Get.argtypes = [_ctypes.c_int, _ctypes.c_int, _ctypes.c_void_p]
            ret = self._dll.ADL_Overdrive5_Temperature_Get(adapter_idx, 0, _ctypes.byref(buf))
            if ret == 0:
                return round(buf[1] / 1000.0, 1)  # millidegrees C → °C
        except Exception:
            pass
        return None

    def _fan_get(self, adapter_idx: int):
        try:
            fan_struct = _ctypes.c_int * 4
            buf = fan_struct(16, 0, 0, 0)  # iSize, iFanSpeed, iFanSpeedPercent, iFlags
            self._dll.ADL_Overdrive5_FanSpeed_Get.argtypes = [_ctypes.c_int, _ctypes.c_int, _ctypes.c_void_p]
            ret = self._dll.ADL_Overdrive5_FanSpeed_Get(adapter_idx, 0, _ctypes.byref(buf))
            if ret == 0 and buf[2] > 0:
                return buf[2]  # iFanSpeedPercent
        except Exception:
            pass
        return None

    def _usage_get(self, adapter_idx: int):
        try:
            act_struct = _ctypes.c_int * 9
            buf = act_struct(36, 0, 0, 0, 0, 0, 0, 0, 0)
            self._dll.ADL_Overdrive5_CurrentActivity_Get.argtypes = [_ctypes.c_int, _ctypes.c_void_p]
            ret = self._dll.ADL_Overdrive5_CurrentActivity_Get(adapter_idx, _ctypes.byref(buf))
            if ret == 0:
                return buf[4]  # iActivityPercent (0-100)
        except Exception:
            pass
        return None

    def is_available(self) -> bool:
        return self._dll is not None and self._adapter_count > 0

    def read_all(self) -> list:
        """返回 [{'name':'AMD Radeon ...', 'usage':int, 'temp':float, 'fan':int}]"""
        result = []
        if not self.is_available():
            return result
        for adp in self._adapters:
            gpu = {'name': adp['name'], 'usage': 0, 'temp': None, 'fan': None}
            u = self._usage_get(adp['idx'])
            if u is not None:
                gpu['usage'] = u
            t = self._temp_get(adp['idx'])
            if t is not None and 0 < t < 150:
                gpu['temp'] = int(t)
            f = self._fan_get(adp['idx'])
            if f is not None and 0 < f <= 100:
                gpu['fan'] = f
            result.append(gpu)
        return result

    def shutdown(self):
        self._try_destroy()
        self._dll = None
        self._adapters = []


# ═══════════════════════════════ MONITOR THREAD ═══════════════════════════════
class SystemMonitor:
    def __init__(self, data_queue, interval=REFRESH_INTERVAL):
        self.queue=data_queue; self.interval=interval; self._running=False; self._thread=None
        self._nvml_ok=False; self._gpu_count=0
        if NVML_AVAILABLE:
            try:
                import ctypes as _ct
                dll=os.path.join(os.environ.get("SystemRoot","C:\\Windows"),"System32","nvml.dll")
                if os.path.exists(dll): pynvml.nvmlLib=_ct.CDLL(dll)
                pynvml.nvmlInit(); self._nvml_ok=True; self._gpu_count=pynvml.nvmlDeviceGetCount()
            except: self._nvml_ok=False
        self._amd = AMDMonitor()  # AMD ADL（无 AMD 显卡则自动禁用）
        self._wmi=None; self._wmi_cimv2=None; self._wmi_ready=False
        self._net_prev=None; self._net_prev_time=None
        self._disk_io_prev=None; self._disk_io_prev_time=None  # 磁盘读写速度追踪
        self._disk_mapping={}  # 分区挂载点 -> 物理磁盘名 映射
        self._fast_startup=False  # Windows 快速启动是否开启
        self._log_counter=0
        psutil.cpu_percent(interval=None)
        self._detect_fast_startup()

    def _init_wmi(self):
        if self._wmi_ready or not WMI_AVAILABLE: return
        try:
            pythoncom.CoInitialize()
            self._wmi=wmi.WMI(namespace="root\\wmi"); self._wmi_cimv2=wmi.WMI(namespace="root\\cimv2")
            self._wmi_ready=True
        except: pass

    def _detect_fast_startup(self):
        """检测 Windows 快速启动是否开启（开启会导致开机时长计算不准）"""
        try:
            import winreg
            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                r"SYSTEM\CurrentControlSet\Control\Session Manager\Power")
            val, _ = winreg.QueryValueEx(key, "HiberbootEnabled")
            winreg.CloseKey(key)
            self._fast_startup = (val == 1)
        except Exception:
            self._fast_startup = False

    def _read_uptime_hours(self):
        """读取系统开机时长（小时）。处理 Windows 快速启动导致 psutil.boot_time()
        不重置的问题：使用 GetTickCount64 直接读取内核 tick 计数，同时通过 WMI 交叉验证。
        返回 (uptime_hours, fast_startup_warning)"""
        import ctypes as _ct
        # 方法1: GetTickCount64 — 自上次完全启动以来的毫秒数
        try:
            tick_ms = _ct.windll.kernel32.GetTickCount64()
            uptime1 = tick_ms / 3600000.0
        except Exception:
            uptime1 = (time.time() - psutil.boot_time()) / 3600.0

        # 方法2: WMI LastBootUpTime (备用交叉验证)
        uptime2 = None
        if self._wmi_ready:
            try:
                os_list = self._wmi_cimv2.Win32_OperatingSystem()
                if os_list:
                    boot_str = os_list[0].LastBootUpTime
                    if boot_str:
                        # WMI 格式: YYYYMMDDHHMMSS.UUUUUU+UUU
                        import re
                        match = re.match(r'(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})', str(boot_str))
                        if match:
                            from datetime import datetime, timedelta
                            y,mo,d,h,mi,s = map(int, match.groups())
                            boot_dt = datetime(y,mo,d,h,mi,s)
                            # 解析时区偏移（WMI 返回 local time）
                            tz_match = re.search(r'([+-]\d{3,4})$', str(boot_str))
                            if tz_match:
                                offset_str = tz_match.group(1)
                                offset_min = int(offset_str)
                                # WMI 使用 local time，转为 UTC
                                tz_delta = timedelta(minutes=offset_min)
                                boot_dt = boot_dt - tz_delta
                            now_utc = datetime.utcnow()
                            uptime2 = (now_utc - boot_dt).total_seconds() / 3600.0
            except Exception:
                pass

        # 取较新的启动时间（较小的 uptime），防止快速启动偏差
        if uptime2 is not None and 0 <= uptime2 < uptime1 * 0.95:
            uptime = uptime2
        else:
            uptime = uptime1

        uptime = max(0.0, uptime)

        # 快速启动警告：开机 > 2 天触发
        fast_warning = (self._fast_startup and uptime > 48.0)
        return uptime, fast_warning

    def _read_cpu_temp(self):
        if not self._wmi_ready: return None
        try:
            zones=self._wmi.MSAcpi_ThermalZoneTemperature()
            if zones:
                c=round(float(zones[0].CurrentTemperature)/10.0-273.15,1)
                if 0<c<120: return c
        except: pass
        try:
            zones=self._wmi_cimv2.Win32_PerfFormattedData_Counters_ThermalZoneInformation()
            if zones:
                for z in zones:
                    c=round(float(z.Temperature)/10.0,1)
                    if 0<c<120: return c
        except: pass
        return None

    def _read_gpu(self):
        lst=[]; mem_u=0; mem_t=0; fan=None
        # NVIDIA
        if self._nvml_ok:
            try:
                for i in range(self._gpu_count):
                    h=pynvml.nvmlDeviceGetHandleByIndex(i)
                    name=pynvml.nvmlDeviceGetName(h)
                    if isinstance(name,bytes): name=name.decode("utf-8",errors="replace")
                    util=pynvml.nvmlDeviceGetUtilizationRates(h)
                    temp=pynvml.nvmlDeviceGetTemperature(h,pynvml.NVML_TEMPERATURE_GPU)
                    try:
                        m=pynvml.nvmlDeviceGetMemoryInfo(h); mem_u+=m.used/(1024**3); mem_t+=m.total/(1024**3)
                    except: pass
                    try: fan=pynvml.nvmlDeviceGetFanSpeed(h)
                    except: pass
                    lst.append({"name":name,"usage":util.gpu,"temp":temp,"is_integrated":False})
            except: pass
        # AMD
        if self._amd.is_available():
            for g in self._amd.read_all():
                lst.append({"name":g['name'],"usage":g['usage'],"temp":g['temp'],"is_integrated":False})
                if g.get('fan') is not None and fan is None:
                    fan = g['fan']
        # Intel 集成显卡 (WMI 性能计数器)
        for ig in self._read_igpu_usage():
            lst.append({"name":ig['name'],"usage":ig['usage'],"temp":ig.get('temp'),
                        "is_integrated":ig.get('is_integrated',True)})
        return lst, mem_u, mem_t, fan

    def _read_disks(self):
        disks=[]
        for p in psutil.disk_partitions():
            if "fixed" in p.opts.lower() or p.fstype=="NTFS":
                try:
                    u=psutil.disk_usage(p.mountpoint)
                    disks.append({"mount":p.mountpoint.replace("\\",""),"percent":u.percent,
                                  "used":u.used/(1024**3),"total":u.total/(1024**3)})
                except: pass
        return disks

    def _read_network(self):
        now=time.time(); net=psutil.net_io_counters()
        if self._net_prev and self._net_prev_time:
            dt=now-self._net_prev_time
            if dt>0:
                d=(net.bytes_recv-self._net_prev[0])/dt; u=(net.bytes_sent-self._net_prev[1])/dt
                self._net_prev=(net.bytes_recv,net.bytes_sent); self._net_prev_time=now; return d,u
        self._net_prev=(net.bytes_recv,net.bytes_sent); self._net_prev_time=now; return 0,0

    def _build_disk_mapping(self):
        """使用 WMI 建立分区挂载点(C:,D:)到物理磁盘(PhysicalDrive0)的映射"""
        if self._disk_mapping:
            return
        self._init_wmi()  # 确保 WMI 已初始化
        if not self._wmi_ready:
            return
        try:
            for disk in self._wmi_cimv2.Win32_DiskDrive():
                disk_name = disk.DeviceID.split('\\')[-1] if disk.DeviceID else ""
                try:
                    for part in disk.associators("Win32_DiskDriveToDiskPartition"):
                        for logical in part.associators("Win32_LogicalDiskToPartition"):
                            if logical.DeviceID:
                                self._disk_mapping[logical.DeviceID] = disk_name
                except Exception:
                    pass
        except Exception:
            pass

    def _read_disk_io(self):
        """读取每物理磁盘的读写速度 (bytes/sec)，映射到分区挂载点。
        返回 dict: mount_point -> {read_bps, write_bps}"""
        now = time.time()
        result = {}
        try:
            per_disk = psutil.disk_io_counters(perdisk=True)
            if not per_disk:
                return result
            # 计算各物理磁盘速度
            if self._disk_io_prev and self._disk_io_prev_time:
                dt = now - self._disk_io_prev_time
                if dt > 0:
                    for disk_name, counters in per_disk.items():
                        if disk_name in self._disk_io_prev:
                            prev = self._disk_io_prev[disk_name]
                            read_bps = (counters.read_bytes - prev[0]) / dt
                            write_bps = (counters.write_bytes - prev[1]) / dt
                            # 映射到挂载点
                            mapped = False
                            for mount, phys in self._disk_mapping.items():
                                if phys.upper() == disk_name.upper():
                                    result[mount] = {'read_bps': max(0, read_bps), 'write_bps': max(0, write_bps)}
                                    mapped = True
                            if not mapped:
                                result[disk_name] = {'read_bps': max(0, read_bps), 'write_bps': max(0, write_bps)}
            # 保存本次快照
            self._disk_io_prev = {}
            for disk_name, counters in per_disk.items():
                self._disk_io_prev[disk_name] = (counters.read_bytes, counters.write_bytes)
            self._disk_io_prev_time = now
        except Exception:
            pass
        return result

    def _read_igpu_usage(self):
        """通过 WMI 性能计数器读取 Intel 集成显卡利用率。
        返回 [{'name':'...', 'usage':int, 'temp':None, 'is_integrated':True}]"""
        result = []
        if not self._wmi_ready:
            return result
        try:
            # 方案1: Win32_PerfFormattedData_GPUPerformanceCounters (Win10 1709+)
            counters = self._wmi_cimv2.Win32_PerfFormattedData_GPUPerformanceCounters()
            for c in counters:
                name = getattr(c, 'Name', '') or ''
                # 跳过已由 NVML/ADL 覆盖的 NVIDIA/AMD 独显
                if 'NVIDIA' in name.upper() or 'AMD' in name.upper() or 'RADEON' in name.upper():
                    continue
                usage = None
                for attr in ('PercentGPUTime', 'EngineUtilization', 'GPUTimePercent',
                             'PercentUtilization', 'GPUUtilization'):
                    try:
                        val = getattr(c, attr, None)
                        if val is not None and val >= 0:
                            usage = int(val)
                            break
                    except Exception:
                        continue
                if usage is not None and name:
                    # 过滤掉非 GPU 名称（如软件适配器名）
                    skip_names = ('Microsoft', 'Render', 'Copy', 'Video', 'Compute')
                    if not any(s in name for s in skip_names if s in name and 'Intel' not in name):
                        result.append({'name': name, 'usage': usage, 'temp': None, 'is_integrated': True})
        except Exception:
            pass
        # 如果方案1没有结果，尝试方案2: Win32_PerfFormattedData_Counters_GPUEngine
        if not result:
            try:
                engines = self._wmi_cimv2.Win32_PerfFormattedData_Counters_GPUEngine()
                gpu_usage = {}  # gpu_luid -> total_usage
                gpu_names = {}  # gpu_luid -> name
                for eng in engines:
                    name = getattr(eng, 'Name', '') or ''
                    if '3D' not in name and 'Graphics' not in name:
                        continue
                    luid = getattr(eng, 'GPULuid', '') or name
                    util = getattr(eng, 'PercentUtilization', None)
                    if util is None:
                        util = getattr(eng, 'UtilizationPercentage', None)
                    if util is not None:
                        gpu_usage[luid] = max(gpu_usage.get(luid, 0), int(util))
                        gpu_names[luid] = name
                for luid, usage in gpu_usage.items():
                    result.append({'name': gpu_names.get(luid, luid),
                                   'usage': usage, 'temp': None, 'is_integrated': True})
            except Exception:
                pass
        return result

    def _read_top_procs(self, n=3):
        procs=[]; cc=psutil.cpu_count() or 1
        try:
            for p in psutil.process_iter(['name','cpu_percent','pid']):
                try:
                    cpu=(p.info['cpu_percent'] or 0)/cc
                    if cpu>0.5:
                        nm=p.info['name'] or ''; nm=nm[:-4] if nm.endswith('.exe') else nm
                        procs.append({'name':nm[:22],'cpu':cpu,'pid':p.info['pid']})
                except: pass
            procs.sort(key=lambda x:x['cpu'], reverse=True)
        except: pass
        return procs[:n]

    def _read_battery(self):
        try:
            b=psutil.sensors_battery()
            if b: return b.percent, b.power_plugged, b.secsleft//60 if b.secsleft>0 else None
        except: pass
        return None, None, None

    def collect(self):
        d=MonitorData(); d.timestamp=time.time()
        d.cpu_percent=psutil.cpu_percent(interval=None)
        d.cpu_temp=self._read_cpu_temp()
        mem=psutil.virtual_memory(); d.memory_percent=mem.percent
        d.memory_used_gb=mem.used/(1024**3); d.memory_total_gb=mem.total/(1024**3)
        d.disks=self._read_disks()
        self._build_disk_mapping()  # 建立分区到物理磁盘的映射
        d.disk_io=self._read_disk_io()  # 磁盘读写速度
        glst, mu, mt, fan=self._read_gpu(); d.gpu_list=glst
        d.gpu_mem_used_gb=mu; d.gpu_mem_total_gb=mt; d.gpu_fan_pct=fan
        dwn,up=self._read_network(); d.net_down_bps=dwn; d.net_up_bps=up
        d.top_procs=self._read_top_procs()
        bp,bc,bl=self._read_battery(); d.battery_percent=bp; d.battery_charging=bc; d.battery_left_min=bl
        d.uptime_hours, d.uptime_warn_fast_startup = self._read_uptime_hours()
        return d

    def _loop(self):
        self._init_wmi()
        while self._running:
            try:
                d=self.collect(); self.queue.put(d)
                self._log_counter+=1
                if self._log_counter>=60:
                    self._log_csv(d); self._log_counter=0
            except: self.queue.put(None)
            time.sleep(self.interval)

    def _log_csv(self, d: MonitorData):
        try:
            newfile=not os.path.exists(LOG_FILE) or os.path.getsize(LOG_FILE)>5*1024*1024
            with open(LOG_FILE,"a",newline="",encoding="utf-8") as f:
                w=csv.writer(f)
                if newfile:
                    # 汇总所有 GPU 使用率（含集显）
                    gpu_headers = []
                    for gi, g in enumerate(d.gpu_list):
                        tag = f"igpu{gi}" if g.get('is_integrated') else f"dgpu{gi}"
                        gpu_headers += [f"gpu{gi}_name", f"{tag}_usage%", f"{tag}_temp"]
                    # 磁盘 IO 汇总
                    disk_io_headers = []
                    for mount in sorted(d.disk_io.keys()) if d.disk_io else []:
                        disk_io_headers += [f"disk_{mount}_read_kbps", f"disk_{mount}_write_kbps"]
                    w.writerow(["time","cpu%","cpu_temp","mem%"] + gpu_headers +
                                ["gpu_mem_used_gb","gpu_fan%","net_down_kbps","net_up_kbps",
                                 "battery%","uptime_h"] + disk_io_headers)
                    new_gpu_count = len(d.gpu_list)
                # 写入行
                row = [
                    datetime.fromtimestamp(d.timestamp).strftime("%Y-%m-%d %H:%M:%S"),
                    f"{d.cpu_percent:.1f}", d.cpu_temp or "",
                    f"{d.memory_percent:.1f}",
                ]
                for g in d.gpu_list:
                    row += [g.get('name','')[:30], str(g['usage']), g.get('temp') or ""]
                row += [
                    f"{d.gpu_mem_used_gb:.2f}", d.gpu_fan_pct or "",
                    f"{d.net_down_bps/1024:.1f}", f"{d.net_up_bps/1024:.1f}",
                    d.battery_percent or "", f"{d.uptime_hours:.1f}"
                ]
                for mount in sorted(d.disk_io.keys()):
                    io = d.disk_io[mount]
                    row += [f"{io['read_bps']/1024:.1f}", f"{io['write_bps']/1024:.1f}"]
                w.writerow(row)
        except: pass

    def start(self):
        if self._running: return
        self._running=True; self._thread=threading.Thread(target=self._loop,daemon=True); self._thread.start()
    def stop(self):
        self._running=False
        if self._nvml_ok:
            try: pynvml.nvmlShutdown()
            except: pass
        self._nvml_ok=False
        self._amd.shutdown()
    def update_interval(self, s): self.interval=s


# ═══════════════════════════════ PROGRESS BAR ═══════════════════════════════
class ProgressBar(tk.Canvas):
    def __init__(self, parent, width=290, height=12, colors=None, **kw):
        super().__init__(parent, width=width, height=height, highlightthickness=0, bd=0, **kw)
        self.bar_w=width; self.bar_h=height
        self.colors=colors or {"green":"#4ec94e","orange":"#e8a840","red":"#e84040"}
    def set_value(self, pct):
        pct=max(0.0,min(100.0,pct)); self.delete("all")
        c=self.colors["green"] if pct<60 else (self.colors["orange"] if pct<80 else self.colors["red"])
        self.create_rectangle(0,0,self.bar_w,self.bar_h,fill="#3a3a3a",outline="",tags="t")
        fw=int(self.bar_w*pct/100.0)
        if fw>2: self.create_rectangle(0,0,fw,self.bar_h,fill=c,outline="",tags="f")


# ═══════════════════════════════ MAIN APP ═══════════════════════════════
class MonitorApp:
    def __init__(self):
        self.config=load_config()
        self.theme=THEME_DARK if self.config.get("theme")=="dark" else THEME_LIGHT
        self.root=tk.Tk()
        try:
            import ctypes as _ct; _ct.windll.shcore.SetProcessDpiAwareness(1)
        except: pass
        self.root.tk.call("tk","scaling",1.0)

        self._started=False; self._last_gpu_count=-1; self._last_disk_count=-1
        self._cpu_peak=0.0; self._gpu_peak=0.0; self._mem_peak=0.0
        self._mouse_away_since=0.0
        self._auto_hide_enabled=self.config.get("auto_hide",True)

        # Sparklines (60s history)
        self._sp_cpu=Sparkline(60); self._sp_gpu=Sparkline(60); self._sp_mem=Sparkline(60)

        self._queue=queue.Queue(maxsize=10)
        self._monitor=SystemMonitor(self._queue,REFRESH_INTERVAL)
        self._tray=None

        self.root.title(APP_NAME); self.root.configure(bg=self.theme["bg"])
        self._position_window()

        self._drag_x=0; self._drag_y=0; self._drag_skip=False
        self.root.bind("<Button-1>",self._on_drag_start,add="+")
        self.root.bind("<B1-Motion>",self._on_drag_motion,add="+")
        self.root.bind_all("<Button-1>",self._on_drag_all_start,add="+")
        self.root.bind_all("<B1-Motion>",self._on_drag_motion,add="+")

        self._build_context_menu(); self._build_ui()

        self.root.overrideredirect(True)
        self.root.wm_attributes("-topmost",True)
        self.root.wm_attributes("-alpha",0.90)
        self.root.wm_attributes("-toolwindow",True)
        self.root.withdraw(); self._hide_from_taskbar()
        self.root.protocol("WM_DELETE_WINDOW",self.hide_to_tray)
        self._register_hotkey()
        self._monitor.start(); self._setup_tray()
        psutil.cpu_percent(interval=None)
        self.root.after(200,self._show_and_update)

    def _position_window(self):
        sw=self.root.winfo_screenwidth(); sh=self.root.winfo_screenheight()
        x=sw-WINDOW_WIDTH-5; y=max(0,(sh-WINDOW_HEIGHT)//2)
        self.root.geometry(f"{WINDOW_WIDTH}x{WINDOW_HEIGHT}+{x}+{y}")

    # ─── MENU ───
    def _build_context_menu(self):
        self._ctx=Menu(self.root,tearoff=0,bg="#333",fg="#fff",activebackground="#555",font=FONT_UI)
        self._ctx.add_command(label="设为开机启动",command=self._toggle_autostart)
        self._ctx.add_separator()
        ah="自动隐藏: 开" if self._auto_hide_enabled else "自动隐藏: 关"
        self._ctx.add_command(label=ah,command=self._toggle_autohide)
        self._ctx.add_separator()
        rm=Menu(self._ctx,tearoff=0,bg="#333",fg="#fff",activebackground="#555",font=FONT_UI)
        rm.add_command(label="1 秒",command=lambda:self._set_interval(1.0))
        rm.add_command(label="2 秒",command=lambda:self._set_interval(2.0))
        rm.add_command(label="5 秒",command=lambda:self._set_interval(5.0))
        self._ctx.add_cascade(label="刷新频率",menu=rm)
        self._ctx.add_separator()
        am=Menu(self._ctx,tearoff=0,bg="#333",fg="#fff",activebackground="#555",font=FONT_UI)
        am.add_command(label="CPU 高温: 70°C",command=lambda:self._set_alert("alert_cpu",70))
        am.add_command(label="CPU 高温: 80°C",command=lambda:self._set_alert("alert_cpu",80))
        am.add_command(label="CPU 高温: 85°C",command=lambda:self._set_alert("alert_cpu",85))
        am.add_command(label="CPU 高温: 90°C",command=lambda:self._set_alert("alert_cpu",90))
        am.add_separator()
        am.add_command(label="GPU 高温: 75°C",command=lambda:self._set_alert("alert_gpu",75))
        am.add_command(label="GPU 高温: 82°C",command=lambda:self._set_alert("alert_gpu",82))
        am.add_command(label="GPU 高温: 88°C",command=lambda:self._set_alert("alert_gpu",88))
        self._ctx.add_cascade(label="高温告警阈值",menu=am)
        self._ctx.add_separator()
        th="切换亮色主题" if self.config.get("theme")=="dark" else "切换暗色主题"
        self._ctx.add_command(label=th,command=self._toggle_theme)
        self._ctx.add_command(label="重置峰值记录",command=self._reset_peaks)
        self._ctx.add_command(label="导出诊断报告",command=self._export_report)
        self._ctx.add_command(label="打开磁盘清理",command=self._open_disk_cleanup)
        self._ctx.add_separator()
        self._ctx.add_command(label="退出程序",command=self.quit_app)
        self.root.bind("<Button-3>",self._on_right_click)

    def _on_right_click(self, event):
        self._ctx.entryconfigure(0,label="取消开机启动" if _autostart_enabled() else "设为开机启动")
        ah="自动隐藏: 开" if self._auto_hide_enabled else "自动隐藏: 关"
        self._ctx.entryconfigure(2,label=ah)
        th="切换亮色主题" if self.config.get("theme")=="dark" else "切换暗色主题"
        self._ctx.entryconfigure(8,label=th)
        try: self._ctx.tk_popup(event.x_root,event.y_root)
        finally: self._ctx.grab_release()

    def _set_alert(self, key, val):
        self.config[key]=val; save_config(self.config)

    # ─── UI BUILD ───
    def _build_ui(self):
        t=self.theme
        title=tk.Frame(self.root,bg=t["title_bg"],height=30)
        title.pack(fill=tk.X,side=tk.TOP); title.pack_propagate(False)
        tk.Label(title,text=f"● {APP_NAME} {APP_VERSION}",fg=t["title_fg"],bg=t["title_bg"],
                 font=FONT_SMALL).pack(side=tk.LEFT,padx=8,pady=5)
        cb=tk.Label(title,text="✕",fg=t["title_fg"],bg=t["title_bg"],font=("Segoe UI",12),cursor="hand2")
        cb.pack(side=tk.RIGHT,padx=8,pady=2)
        cb.bind("<Button-1>",lambda e:(setattr(self,'_drag_skip',True),self.hide_to_tray()))
        cb.bind("<Enter>",lambda e:cb.configure(fg="#f44"))
        cb.bind("<Leave>",lambda e:cb.configure(fg=t["title_fg"]))

        cvs=tk.Canvas(self.root,bg=t["bg"],highlightthickness=0)
        cvs.pack(side=tk.LEFT,fill=tk.BOTH,expand=True,padx=1)
        self._content=tk.Frame(cvs,bg=t["bg"])
        cvs.create_window((0,0),window=self._content,anchor=tk.NW)
        cvs.bind("<Configure>",lambda e:cvs.configure(scrollregion=cvs.bbox("all")))
        def _mw(e): cvs.yview_scroll(int(-1*(e.delta/120)),"units")
        cvs.bind_all("<MouseWheel>",_mw)

        # CPU
        self._cpu_val,self._cpu_bar,self._cpu_extra,self._cpu_spark=\
            self._make_row("CPU",spark=self._sp_cpu,color=t["green"])
        ttk.Separator(self._content,orient="horizontal").pack(fill=tk.X,padx=10,pady=2)
        # GPU
        self._gpu_frame=tk.Frame(self._content,bg=t["bg"]); self._gpu_frame.pack(fill=tk.X)
        self._gpu_widgets=[]
        ttk.Separator(self._content,orient="horizontal").pack(fill=tk.X,padx=10,pady=2)
        # Memory
        self._mem_val,self._mem_bar,self._mem_extra,self._mem_spark=\
            self._make_row("内存",spark=self._sp_mem,color=t["green"])
        ttk.Separator(self._content,orient="horizontal").pack(fill=tk.X,padx=10,pady=2)
        # Disks
        self._disk_frame=tk.Frame(self._content,bg=t["bg"]); self._disk_frame.pack(fill=tk.X)
        self._disk_widgets=[]
        ttk.Separator(self._content,orient="horizontal").pack(fill=tk.X,padx=10,pady=2)
        # Network
        self._net_val,self._net_bar,self._net_extra,_=self._make_row("网络",bar=False)
        ttk.Separator(self._content,orient="horizontal").pack(fill=tk.X,padx=10,pady=2)
        # Uptime
        self._uptime_lbl=tk.Label(self._content,text="",fg=t["fg_secondary"],bg=t["bg"],
                                  font=FONT_DETAIL,anchor=tk.W)
        self._uptime_lbl.pack(fill=tk.X,padx=10,pady=(2,0))
        ttk.Separator(self._content,orient="horizontal").pack(fill=tk.X,padx=10,pady=2)
        # Top Processes
        self._proc_label=tk.Label(self._content,text="Top CPU:",fg=t["fg_secondary"],
                                  bg=t["bg"],font=FONT_PROC,anchor=tk.W,justify=tk.LEFT)
        self._proc_label.pack(fill=tk.X,padx=10,pady=(2,0))
        self._proc_label.bind("<Button-3>",self._on_proc_right_click)
        # Footer
        tk.Label(self._content,text=f"{APP_VERSION} | Ctrl+Shift+H 显隐 | 右键菜单",
                 fg="#555",bg=t["bg"],font=FONT_SMALL).pack(side=tk.BOTTOM,pady=8)

    def _make_row(self, label, bar=True, spark=None, color=None):
        t=self.theme
        row=tk.Frame(self._content,bg=t["bg"]); row.pack(fill=tk.X,pady=(3,0))
        tk.Label(row,text="■",fg=color or t["green"],bg=t["bg"],font=FONT_UI).pack(side=tk.LEFT,padx=(10,4))
        tk.Label(row,text=label,fg=t["fg_primary"],bg=t["bg"],font=FONT_TITLE).pack(side=tk.LEFT)
        val=tk.Label(row,text="--",fg=color or t["green"],bg=t["bg"],font=FONT_VALUE)
        val.pack(side=tk.RIGHT,padx=(0,10))
        # Sparkline
        sw=None
        if spark is not None:
            sw=SparklineWidget(self._content,width=290,height=18,bg=t["chart_bg"])
            sw.pack(padx=10,pady=(1,0))
        # Progress bar
        bw=None
        if bar:
            bw=ProgressBar(self._content,width=290,colors={"green":t["green"],"orange":t["orange"],"red":t["red"]})
            bw.configure(bg=t["bar_bg"]); bw.pack(padx=10,pady=(1,1))
        extra=tk.Label(self._content,text="",fg=t["fg_secondary"],bg=t["bg"],
                       font=FONT_DETAIL,anchor=tk.W,justify=tk.LEFT)
        extra.pack(fill=tk.X,padx=10)
        return val,bw,extra,sw

    # ─── DRAG ───
    def _on_drag_start(self,event):
        if self._drag_skip: self._drag_skip=False; return
        self._drag_x,self._drag_y=event.x_root,event.y_root
    def _on_drag_all_start(self,event):
        if self._drag_skip: self._drag_skip=False; return
        w=event.widget
        if isinstance(w,tk.Label) and w.cget("text")=="✕": return
        self._drag_x,self._drag_y=event.x_root,event.y_root
    def _on_drag_motion(self,event):
        dx,dy=event.x_root-self._drag_x,event.y_root-self._drag_y
        if abs(dx)>2 or abs(dy)>2:
            self.root.geometry(f"+{self.root.winfo_x()+dx}+{self.root.winfo_y()+dy}")
            self._drag_x,self._drag_y=event.x_root,event.y_root

    # ─── ACTIONS ───
    def _toggle_autostart(self): _autostart_add() if not _autostart_enabled() else _autostart_remove()
    def _toggle_autohide(self):
        self._auto_hide_enabled=not self._auto_hide_enabled; self.config["auto_hide"]=self._auto_hide_enabled
        save_config(self.config)
        self._mouse_away_since=0.0
    def _toggle_theme(self):
        self.config["theme"]="light" if self.config["theme"]=="dark" else "dark"; save_config(self.config)
        subprocess.Popen([sys.executable]+(sys.argv if getattr(sys,'frozen',False) else [os.path.abspath(__file__)]),
                         creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess,'CREATE_NO_WINDOW') else 0)
        self.quit_app()
    def _reset_peaks(self): self._cpu_peak=self._gpu_peak=self._mem_peak=0.0
    def _open_disk_cleanup(self):
        try: subprocess.Popen("cleanmgr.exe",shell=True)
        except: pass
    def _set_interval(self,s): self._monitor.update_interval(s)

    def _export_report(self):
        """导出诊断报告"""
        try:
            now=datetime.now().strftime("%Y%m%d_%H%M%S")
            dl=os.path.join(os.environ.get("USERPROFILE",""),"Downloads")
            path=os.path.join(dl,f"诊断报告_{now}.txt")
            lines=[f"PC健康监控 诊断报告 — {datetime.now():%Y-%m-%d %H:%M:%S}","="*50]
            lines.append(f"\n[系统]")
            uptime_h, fast_warn = self._monitor._read_uptime_hours() if self._monitor else (0, False)
            lines.append(f"  开机时长: {self._fmt_uptime(uptime_h*3600)}")
            if fast_warn:
                lines.append('  ⚠ 检测到 Windows 快速启动已开启，开机时长可能不准。请使用"重启"而非"关机"来重置计时。')
            try:
                import platform
                lines.append(f"  系统: {platform.system()} {platform.version()}")
                lines.append(f"  主机: {platform.node()}")
            except: pass
            # Wait for next data
            try:
                d=self._queue.get(timeout=1.5)
                lines.append(f"\n[CPU]"); lines.append(f"  使用率: {d.cpu_percent:.1f}%")
                lines.append(f"  温度: {d.cpu_temp}°C" if d.cpu_temp else "  温度: N/A")
                lines.append(f"\n[内存]"); lines.append(f"  使用率: {d.memory_percent:.1f}%")
                lines.append(f"  已用: {d.memory_used_gb:.1f}/{d.memory_total_gb:.1f} GB")
                lines.append(f"\n[硬盘]")
                for dk in d.disks:
                    io_info = d.disk_io.get(dk['mount'].replace("\\","")) if d.disk_io else None
                    io_str = ""
                    if io_info:
                        rs = self._fmt_speed(io_info['read_bps'])
                        ws = self._fmt_speed(io_info['write_bps'])
                        io_str = f" | 读 {rs}  写 {ws}"
                    lines.append(f"  {dk['mount']}: {dk['percent']:.0f}% ({dk['used']:.0f}/{dk['total']:.0f} GB){io_str}")
                lines.append(f"\n[GPU]")
                for g in d.gpu_list:
                    gtype = "集显" if g.get('is_integrated') else "独显"
                    lines.append(f"  [{gtype}] {g['name']}: {g['usage']}% | 温度: {g.get('temp','N/A')}°C")
                if d.gpu_mem_used_gb > 0:
                    lines.append(f"  显存: {d.gpu_mem_used_gb:.1f}/{d.gpu_mem_total_gb:.1f} GB")
                if d.gpu_fan_pct: lines.append(f"  风扇: {d.gpu_fan_pct}%")
                lines.append(f"\n[网络]")
                lines.append(f"  下载: {self._fmt_speed(d.net_down_bps)}  上传: {self._fmt_speed(d.net_up_bps)}")
                if d.battery_percent is not None:
                    lines.append(f"\n[电池]")
                    lines.append(f"  电量: {d.battery_percent}% {'充电中' if d.battery_charging else '放电中'}")
                lines.append(f"\n[进程]")
                for p in d.top_procs:
                    lines.append(f"  {p['name']:<25} {p['cpu']:5.1f}%")
            except queue.Empty: pass
            lines.append(f"\n{'='*50}\n报告生成完毕")
            with open(path,"w",encoding="utf-8") as f: f.write("\n".join(lines))
            messagebox.showinfo("导出成功",f"诊断报告已保存到:\n{path}")
        except Exception as e:
            messagebox.showerror("导出失败",str(e))

    def _on_proc_right_click(self, event):
        menu=Menu(self.root,tearoff=0,bg="#333",fg="#fff",activebackground="#555",font=FONT_UI)
        menu.add_command(label="终止进程 (需确认)",command=self._kill_top_proc)
        try: menu.tk_popup(event.x_root,event.y_root)
        finally: menu.grab_release()

    def _kill_top_proc(self):
        try:
            d=None
            while True:
                try: d=self._queue.get_nowait()
                except queue.Empty: break
            if d and d.top_procs:
                p=d.top_procs[0]
                if messagebox.askyesno("确认","终止进程 {} (PID {})?".format(p['name'],p['pid'])):
                    psutil.Process(p['pid']).terminate()
        except: messagebox.showerror("错误","无法终止该进程")

    # ─── SHOW/HIDE ───
    def _show_and_update(self):
        if not self._started: self.root.deiconify(); self._started=True
        self._update_display(); self.root.after(1000,self._update_loop)
    def _update_loop(self):
        self._update_display(); self._check_auto_hide(); self.root.after(500,self._update_loop)
    def hide_to_tray(self,_=None): self.root.withdraw()
    def show_window(self):
        self._mouse_away_since=0.0
        self.root.deiconify(); self.root.lift(); self.root.focus_force()

    def _hide_from_taskbar(self):
        try:
            import ctypes as _ct
            hwnd=_ct.windll.user32.GetParent(self.root.winfo_id())
            if hwnd:
                s=_ct.windll.user32.GetWindowLongW(hwnd,-20)
                _ct.windll.user32.SetWindowLongW(hwnd,-20,(s|0x80)&~0x40000)
        except: pass

    def _register_hotkey(self):
        try:
            import ctypes as _ct
            _ct.windll.user32.RegisterHotKey(self.root.winfo_id(),1,0x0002|0x0004,0x48)
            self.root.bind("<KeyPress>",self._on_hotkey,add="+")
        except: pass
    def _on_hotkey(self,e):
        if e.keycode==72 and e.state&0x0006==0x0006:
            self.show_window() if self.root.state()=="withdrawn" else self.hide_to_tray()

    # ─── AUTO-HIDE (鼠标离开3秒后自动最小化到托盘) ───
    def _check_auto_hide(self):
        if not self._auto_hide_enabled: return
        wx,wy=self.root.winfo_pointerxy()
        gx,gy=self.root.winfo_x(),self.root.winfo_y()
        gw,gh=self.root.winfo_width(),self.root.winfo_height()
        in_win=(gx<=wx<gx+gw and gy<=wy<gy+gh)
        if in_win: self._mouse_away_since=0.0
        else:
            now=time.time()
            if self._mouse_away_since==0.0: self._mouse_away_since=now
            elif now-self._mouse_away_since>=HIDE_DELAY: self._mouse_away_since=0.0; self.hide_to_tray()

    # ─── DISPLAY ───
    def _update_display(self):
        d=None
        try:
            while True: d=self._queue.get_nowait()
        except queue.Empty: pass
        if d is None: return
        t=self.theme

        # Peaks
        if d.cpu_percent>self._cpu_peak: self._cpu_peak=d.cpu_percent
        if d.memory_percent>self._mem_peak: self._mem_peak=d.memory_percent

        # Sparklines
        self._sp_cpu.push(d.cpu_percent); self._sp_mem.push(d.memory_percent)
        if d.gpu_list: self._sp_gpu.push(d.gpu_list[0]['usage'])

        # CPU
        cc=t["green"] if d.cpu_percent<60 else (t["orange"] if d.cpu_percent<80 else t["red"])
        self._cpu_val.config(text=f"{d.cpu_percent:.0f}%",fg=cc)
        self._cpu_bar.set_value(d.cpu_percent)
        ts=f"{d.cpu_temp}°C" if d.cpu_temp is not None else "N/A"
        alert_cpu=self.config.get("alert_cpu",85)
        self._cpu_extra.config(text=f"  温度: {ts} | 峰值 {self._cpu_peak:.0f}% | 告警 ≥{alert_cpu}°C")
        self._cpu_val.config(bg=t["red"],fg="#fff") if d.cpu_temp and d.cpu_temp>=alert_cpu else self._cpu_val.config(bg=t["bg"])
        if self._cpu_spark: self._cpu_spark.draw(self._sp_cpu,cc)

        # GPU
        if len(d.gpu_list)!=self._last_gpu_count: self._rebuild_gpu(d); self._last_gpu_count=len(d.gpu_list)
        else: self._update_gpu(d)
        for g in d.gpu_list:
            if g['usage']>self._gpu_peak: self._gpu_peak=g['usage']

        # Memory
        mc=t["green"] if d.memory_percent<60 else (t["orange"] if d.memory_percent<80 else t["red"])
        self._mem_val.config(text=f"{d.memory_percent:.0f}%",fg=mc)
        self._mem_bar.set_value(d.memory_percent)
        self._mem_extra.config(text=f"  {d.memory_used_gb:.1f}/{d.memory_total_gb:.1f} GB | 峰值 {self._mem_peak:.0f}%")
        if self._mem_spark: self._mem_spark.draw(self._sp_mem,mc)

        # Disks
        if len(d.disks)!=self._last_disk_count: self._rebuild_disks(d); self._last_disk_count=len(d.disks)
        else: self._update_disks(d)

        # Network & Uptime
        self._net_val.config(text=f"↓{self._fmt_speed(d.net_down_bps)}",fg=t["fg_primary"])
        self._net_extra.config(text=f"  ↑ {self._fmt_speed(d.net_up_bps)}")
        self._uptime_lbl.config(text=f"  开机: {self._fmt_uptime(d.uptime_hours*3600)}" +
            ("  ⚠ 快速启动未重置" if d.uptime_warn_fast_startup else ""),
            fg=t["orange"] if d.uptime_warn_fast_startup else t["fg_secondary"])

        # Top processes
        if d.top_procs:
            lines=["Top CPU (右键终止首位):"]+[f"  {p['name']:<22} {p['cpu']:5.1f}%" for p in d.top_procs]
            self._proc_label.config(text="\n".join(lines))
        else: self._proc_label.config(text="Top CPU: (idle)")

    def _fmt_speed(self,bps):
        if bps<1024: return f"{bps:.0f} B/s"
        if bps<1048576: return f"{bps/1024:.1f} KB/s"
        return f"{bps/1048576:.1f} MB/s"

    def _fmt_uptime(self,secs):
        h=int(secs//3600); m=int((secs%3600)//60)
        return f"{h}小时{m}分" if h<24 else f"{h//24}天{h%24}小时{m}分"

    def _rebuild_gpu(self, d):
        t=self.theme
        for w in self._gpu_widgets: w.destroy()
        self._gpu_widgets.clear()
        if not d.gpu_list:
            tk.Label(self._gpu_frame,text="GPU: 未检测到",fg=t["fg_secondary"],bg=t["bg"],font=FONT_UI).pack(anchor=tk.W)
            return
        for g in d.gpu_list:
            short=g["name"][:28]
            row=tk.Frame(self._gpu_frame,bg=t["bg"]); row.pack(fill=tk.X,padx=10,pady=(2,0)); self._gpu_widgets.append(row)
            tk.Label(row,text=f"GPU: {short}",fg=t["fg_primary"],bg=t["bg"],font=FONT_TITLE).pack(side=tk.LEFT)
            val=tk.Label(row,text="--",fg=t["green"],bg=t["bg"],font=FONT_VALUE); val.pack(side=tk.RIGHT); self._gpu_widgets.append(val)
            sw=SparklineWidget(self._gpu_frame,width=290,height=18,bg=t["chart_bg"])
            sw.pack(padx=10,pady=(1,0)); self._gpu_widgets.append(sw)
            bar=ProgressBar(self._gpu_frame,width=290,colors={"green":t["green"],"orange":t["orange"],"red":t["red"]})
            bar.configure(bg=t["bar_bg"]); bar.pack(padx=10,pady=(0,1)); self._gpu_widgets.append(bar)
            extra=tk.Label(self._gpu_frame,text="",fg=t["fg_secondary"],bg=t["bg"],
                           font=FONT_DETAIL, anchor=tk.W, justify=tk.LEFT,
                           wraplength=WINDOW_WIDTH-20)
            extra.pack(fill=tk.X,padx=10); self._gpu_widgets.append(extra)

    def _update_gpu(self, d):
        t=self.theme; idx=0
        alert_gpu=self.config.get("alert_gpu",82)
        for g in d.gpu_list:
            if idx+4>=len(self._gpu_widgets): return
            vw=self._gpu_widgets[idx+1]; gc=t["green"] if g['usage']<60 else (t["orange"] if g['usage']<80 else t["red"])
            if isinstance(vw,tk.Label): vw.config(text=f"{g['usage']}%",fg=gc)
            is_ig = g.get('is_integrated', False)
            temp_val = g.get('temp')
            if temp_val is not None and not is_ig:
                if temp_val>=alert_gpu: vw.config(bg=t["red"],fg="#fff")
                else: vw.config(bg=t["bg"])
            else: vw.config(bg=t["bg"])
            sw2=self._gpu_widgets[idx+2]; isinstance(sw2,SparklineWidget) and sw2.draw(self._sp_gpu,gc)
            bw2=self._gpu_widgets[idx+3]; isinstance(bw2,ProgressBar) and bw2.set_value(g['usage'])
            ew=self._gpu_widgets[idx+4]
            if isinstance(ew,tk.Label):
                if is_ig:
                    # 集成显卡：温度/显存/风扇通常不可用
                    line1 = "  集显 (无独立显存)"
                    line2 = f"  GPU峰值 {self._gpu_peak:.0f}%  |  告警 ≥{alert_gpu}°C"
                else:
                    line1 = f"  温度: {temp_val}°C" if temp_val is not None else "  温度: N/A"
                    if d.gpu_mem_used_gb > 0:
                        line1 += f"  |  显存: {d.gpu_mem_used_gb:.1f}/{d.gpu_mem_total_gb:.1f} GB"
                    if d.gpu_fan_pct is not None:
                        line1 += f"  |  风扇: {d.gpu_fan_pct}%"
                    line2 = f"  GPU峰值 {self._gpu_peak:.0f}%  |  告警 ≥{alert_gpu}°C"
                ew.config(text=f"{line1}\n{line2}")
            idx+=5

    def _rebuild_disks(self, d):
        t=self.theme; dlist=d.disks
        for w in self._disk_widgets: w.destroy(); self._disk_widgets.clear()
        for dk in dlist:
            row=tk.Frame(self._disk_frame,bg=t["bg"]); row.pack(fill=tk.X,padx=10,pady=(2,0)); self._disk_widgets.append(row)
            tk.Label(row,text=f"硬盘 {dk['mount']}",fg=t["fg_primary"],bg=t["bg"],font=FONT_TITLE).pack(side=tk.LEFT)
            dc=t["green"] if dk['percent']<60 else (t["orange"] if dk['percent']<80 else t["red"])
            val=tk.Label(row,text=f"{dk['percent']:.0f}%",fg=dc,bg=t["bg"],font=FONT_VALUE); val.pack(side=tk.RIGHT)
            self._disk_widgets.append(val)
            bar=ProgressBar(self._disk_frame,width=290,colors={"green":t["green"],"orange":t["orange"],"red":t["red"]})
            bar.configure(bg=t["bar_bg"]); bar.pack(padx=10,pady=(1,1)); self._disk_widgets.append(bar)
            # 磁盘读写速度标签
            io_label=tk.Label(self._disk_frame,text="",fg=t["fg_secondary"],bg=t["bg"],
                             font=FONT_DETAIL,anchor=tk.W)
            io_label.pack(fill=tk.X,padx=10); self._disk_widgets.append(io_label)
            extra=tk.Label(self._disk_frame,text=f"  {dk['used']:.1f}/{dk['total']:.1f} GB",
                           fg=t["fg_secondary"],bg=t["bg"],font=FONT_DETAIL); extra.pack(anchor=tk.W,padx=10)
            self._disk_widgets.append(extra)
        # 首次更新 IO 数据
        self._update_disks(d)

    def _update_disks(self, d):
        t=self.theme; dlist=d.disks; idx=0
        for dk in dlist:
            if idx+4>=len(self._disk_widgets): return
            vw=self._disk_widgets[idx+1]
            if isinstance(vw,tk.Label): vw.config(text=f"{dk['percent']:.0f}%",
                fg=t["green"] if dk['percent']<60 else (t["orange"] if dk['percent']<80 else t["red"]))
            bw2=self._disk_widgets[idx+2]; isinstance(bw2,ProgressBar) and bw2.set_value(dk['percent'])
            # 更新磁盘读写速度
            io_label=self._disk_widgets[idx+3]
            if isinstance(io_label,tk.Label):
                mount = dk['mount'].replace("\\","")
                io_info = d.disk_io.get(mount) if d.disk_io else None
                if io_info:
                    rs = self._fmt_speed(io_info['read_bps'])
                    ws = self._fmt_speed(io_info['write_bps'])
                    io_label.config(text=f"  读 {rs}  |  写 {ws}")
                else:
                    # 尝试用物理磁盘名匹配
                    io_text = ""
                    if d.disk_io:
                        for k, v in d.disk_io.items():
                            rs = self._fmt_speed(v['read_bps'])
                            ws = self._fmt_speed(v['write_bps'])
                            io_text += f"  {k}: 读{rs} 写{ws}"
                            break  # 只显示第一个匹配的
                    if not io_text:
                        io_text = "  磁盘 I/O: 采集初始化中..."
                    io_label.config(text=io_text)
            ew=self._disk_widgets[idx+4]; isinstance(ew,tk.Label) and ew.config(text=f"  {dk['used']:.1f}/{dk['total']:.1f} GB")
            idx+=5

    # ─── TRAY ───
    def _setup_tray(self):
        if not SYSTRAY_AVAILABLE: return
        def _icon():
            img=Image.new("RGBA",(64,64),(30,30,30,255)); d=ImageDraw.Draw(img)
            d.rectangle([6,6,58,40],fill=(78,201,78,255)); d.rectangle([10,10,54,36],fill=(30,30,30,255))
            d.rectangle([24,40,40,56],fill=(78,201,78,255)); d.rectangle([12,52,52,56],fill=(78,201,78,255))
            return img
        menu=pystray.Menu(pystray.MenuItem("显示窗口",lambda *a:self.show_window(),default=True),
                           pystray.MenuItem("退出程序",lambda *a:self.quit_app()))
        self._tray=pystray.Icon("pc_monitor",_icon(),APP_NAME,menu)
        threading.Thread(target=self._tray.run,daemon=True).start()

    def quit_app(self):
        self._monitor.stop()
        if self._tray:
            try: self._tray.stop()
            except: pass
        self.root.destroy(); os._exit(0)
    def run(self): self.root.mainloop()


# ═══════════════════════════════ AUTOSTART ═══════════════════════════════
def _startup_lnk_path():
    return os.path.join(os.environ.get("APPDATA",""),"Microsoft","Windows","Start Menu","Programs","Startup","电脑健康监控.lnk")
def _autostart_enabled():
    old=os.path.join(os.path.dirname(_startup_lnk_path()),"pc_monitor.vbs")
    return os.path.isfile(_startup_lnk_path()) or os.path.isfile(old)
def _autostart_add():
    try:
        import pythoncom as _pc; from win32com.client import Dispatch as _D; _pc.CoInitialize()
        s=_D("WScript.Shell").CreateShortcut(_startup_lnk_path())
        s.TargetPath=sys.executable
        s.Arguments='"{0}"'.format(os.path.join(os.path.dirname(os.path.abspath(__file__)),"pc_monitor.py")) if not getattr(sys,'frozen',False) else ""
        s.WorkingDirectory=os.path.dirname(os.path.abspath(__file__)); s.WindowStyle=7; s.Save()
    except: pass
def _autostart_remove():
    for n in ("pc_monitor.vbs","电脑健康监控.lnk"):
        try: os.remove(os.path.join(os.path.dirname(_startup_lnk_path()),n))
        except: pass

def main():
    import ctypes
    try:
        if ctypes.windll.kernel32.CreateMutexW(None,False,"PC_Monitor_v3") and ctypes.windll.kernel32.GetLastError()==183: sys.exit(0)
    except: pass
    MonitorApp().run()

if __name__=="__main__": main()
