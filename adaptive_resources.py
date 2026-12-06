"""Host-aware ingestion budgets; operational only, never part of a source identity."""
from __future__ import annotations
import math
import os
import re
import time
from pathlib import Path

GIB=1024**3


def _read(path):
    try:
        return path.read_text().strip()
    except FileNotFoundError:
        return None


def _unescape(value):
    return re.sub(r'\\([0-7]{3})',lambda m:chr(int(m[1],8)),value)


def _hierarchy(proc,controller):
    """Resolve v1/v2 cgroup mounts and every visible ancestor, including root."""
    groups=[]
    for line in (proc/'self/cgroup').read_text().splitlines():
        _,names,path=line.split(':',2)
        if not names or controller in names.split(','):
            groups.append((not names,Path(path)))
    for unified,group in groups:
        for line in (proc/'self/mountinfo').read_text().splitlines():
            left,right=line.split(' - ',1)
            f=left.split(); fs,_,opts=right.split()[:3]
            if (unified and fs!='cgroup2') or (not unified and (fs!='cgroup' or controller not in opts.split(','))):
                continue
            root=Path(_unescape(f[3])); mount=Path(_unescape(f[4]))
            try:
                relative=group.relative_to(root)
            except ValueError:
                # A cgroup namespace may expose its mount root as /.
                if group!=Path('/'):
                    continue
                relative=Path('.')
            leaf=mount/relative
            if not leaf.is_dir():
                continue
            return unified,[leaf,*[p for p in leaf.parents if p==mount or mount in p.parents]]
        if not unified:
            raise ValueError('Cannot locate '+controller+' cgroup mount; use explicit manual profile after checking limits')
    if groups:
        raise ValueError('Cannot locate unified cgroup mount; inspect service resource limits')
    return True,[]


class CapacityMetrics:
    def __init__(self,*,proc=Path('/proc'),sys_cpu=Path('/sys/devices/system/cpu'),affinity=None,clock=time.monotonic):
        self.proc=Path(proc); self.clock=clock
        self.cpus=set(affinity if affinity is not None else os.sched_getaffinity(0))
        if not self.cpus:
            raise ValueError('Empty CPU affinity')
        physical=set()
        for cpu in self.cpus:
            topo=Path(sys_cpu)/f'cpu{cpu}'/'topology'
            package=_read(topo/'physical_package_id'); core=_read(topo/'core_id')
            # Unknown topology: treat logical CPUs individually.
            physical.add((package,core) if package not in (None,'-1') and core not in (None,'-1') else ('logical',cpu))
        self.physical_cores=len(physical)
        self.cpu_v2,self.cpu_dirs=_hierarchy(self.proc,'cpu')
        self.mem_v2,self.mem_dirs=_hierarchy(self.proc,'memory')
        self.group=self.mem_dirs[0] if self.mem_dirs else None
        self.quota=None
        for directory in self.cpu_dirs:
            if self.cpu_v2:
                value=_read(directory/'cpu.max')
                if not value:continue
                quota,period=value.split()
                if quota=='max':continue
            else:
                quota=_read(directory/'cpu.cfs_quota_us');period=_read(directory/'cpu.cfs_period_us')
                if quota in (None,'-1') or not period:continue
            n=int(quota)/int(period)
            if n<=0:raise ValueError('Invalid CPU quota')
            self.quota=n if self.quota is None else min(n,self.quota)
        self.effective_cores=min(self.physical_cores,self.quota if self.quota is not None else len(self.cpus))
        self.previous=None; self.previous_group=None
        self.last={}
        self.memory()

    def memory(self):
        fields={line.split(':',1)[0]:int(line.split()[1])*1024 for line in (self.proc/'meminfo').read_text().splitlines() if line.startswith(('MemTotal:','MemAvailable:'))}
        total=fields['MemTotal']; host=fields['MemAvailable']; capacity=total; headroom=host
        limiting=None; group_used=None
        for directory in self.mem_dirs:
            usage=_read(directory/('memory.current' if self.mem_v2 else 'memory.usage_in_bytes'))
            limits=[_read(directory/name) for name in (('memory.max','memory.high') if self.mem_v2 else ('memory.limit_in_bytes',))]
            finite=[int(x) for x in limits if x not in (None,'max') and int(x)<2**60]
            if not finite:continue
            if usage is None:raise ValueError('Cgroup memory usage unavailable for finite limit')
            cap=min(finite); used=int(usage); capacity=min(capacity,cap)
            if cap-used<headroom:
                headroom=cap-used;limiting=str(directory);group_used=used
        self.capacity=capacity
        self.last.update(host_total_bytes=total,host_available_bytes=host,effective_memory_bytes=capacity,
                         effective_available_bytes=max(0,headroom),limiting_cgroup=limiting,limiting_cgroup_used_bytes=group_used)
        return max(0,headroom)

    def __call__(self):
        available=self.memory(); total=idle=0
        for line in (self.proc/'stat').read_text().splitlines():
            fields=line.split()
            if fields and fields[0].startswith('cpu') and fields[0][3:].isdigit() and int(fields[0][3:]) in self.cpus:
                ticks=list(map(int,fields[1:9]));total+=sum(ticks);idle+=ticks[3]+ticks[4]
        busy=None
        if self.previous:
            dt=total-self.previous[0];di=idle-self.previous[1]
            if dt>0 and di>=0:busy=max(0.,min(100.,100*(1-di/dt)))
        self.previous=total,idle
        # When a quota is smaller than the affinity mask, host CPU percentage
        # alone misses quota saturation. Account for each visible v2 ancestor.
        now=self.clock(); samples={}
        if self.cpu_v2 and self.quota is not None:
            for directory in self.cpu_dirs:
                stat=_read(directory/'cpu.stat'); maximum=_read(directory/'cpu.max')
                if not stat or not maximum:continue
                quota,period=maximum.split()
                if quota=='max':continue
                usage=dict(line.split() for line in stat.splitlines()).get('usage_usec')
                if usage is None:continue
                samples[directory]=(now,int(usage))
                old=(self.previous_group or {}).get(directory)
                if old and now>old[0]:
                    pct=100*(int(usage)-old[1])/1e6/(now-old[0])/(int(quota)/int(period))
                    busy=max(busy or 0.,min(100.,max(0.,pct)))
        self.previous_group=samples
        self.last['cpu_busy_percent']=busy
        return busy,available,None

    def thresholds(self):
        # Small hosts still reserve at least 1 GiB; no impossible fixed 8 GiB recovery.
        stop=max(GIB,int(self.capacity*.15))
        resume=max(stop+GIB//2,int(self.capacity*.25))
        return stop,resume


def plan(metrics,cap=32):
    if type(cap) is not int or not 1<=cap<=32:raise ValueError('auto_worker_cap must be 1..32')
    stop,resume=metrics.thresholds()
    if metrics.capacity<2*GIB or resume>=metrics.capacity:
        raise ValueError('Effective memory capacity is too small for automatic ingestion (need at least 2 GiB)')
    cpu=max(1,math.floor(metrics.effective_cores))
    # Conservative bootstrap estimate, not a hard bound on PDF memory use.
    memory=max(1,(metrics.capacity-stop)//(2*GIB))
    budget=min(cap,cpu,memory)
    return {'logical_cpus':len(metrics.cpus),'physical_cores':metrics.physical_cores,'cpu_quota_cores':metrics.quota,
            'effective_cores':metrics.effective_cores,'cpu_budget':cpu,'memory_budget':memory,'worker_budget':budget,
            'stop_available_bytes':stop,'resume_available_bytes':resume,**metrics.last}


def configure(batch,limits,source,*,cap=32,metrics=None):
    metrics=metrics if metrics is not None else CapacityMetrics()
    result=plan(metrics,cap);budget=result['worker_budget']
    # No increase to existing DB/provider/network concurrency ceilings.
    batch['workers']=budget
    guard=batch.get('resource_guard') or {'initial_workers':1,'poll_seconds':5,'recovery_seconds':30,'max_pause_seconds':600,
        'cpu_high_percent':92,'cpu_recover_percent':80,'host_stop_available_gib':5,'host_resume_available_gib':8,
        'group_stop_gib':20,'group_resume_gib':17}
    batch['resource_guard']={**guard,'initial_workers':1,'auto_capacity':True}
    limits['finish_workers']=min(limits['finish_workers'],max(1,budget//4))
    limits['materialize_workers']=min(limits['materialize_workers'],max(1,budget//4))
    limits['finish_materialize_workers']=min(limits['finish_materialize_workers'],limits['finish_workers'],limits['materialize_workers'])
    if 'download_workers' in source:
        source['download_workers']=min(source['download_workers'],max(1,budget//2))
    return {**result,'finish_workers':limits['finish_workers'],'materialize_workers':limits['materialize_workers'],
            'download_workers':source.get('download_workers')}
