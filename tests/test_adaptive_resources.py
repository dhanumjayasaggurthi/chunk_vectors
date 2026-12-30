import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from adaptive_resources import CapacityMetrics, GIB, configure, plan
from resource_guard import ResourceGuard
from ingestion_control import retryable_exception
from source_intake import SourceError


class AdaptiveTests(unittest.TestCase):
    def metrics(self,cores,threads=1,ram=32,quota=None,cgroup_ram=None):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        root=Path(tmp.name);proc=root/'proc';sys_cpu=root/'cpu';mount=root/'cg';leaf=mount/'service'
        (proc/'self').mkdir(parents=True);leaf.mkdir(parents=True)
        (proc/'self/cgroup').write_text('0::/service\n')
        (proc/'self/mountinfo').write_text(f'1 0 0:1 / {mount} rw - cgroup2 cgroup rw\n')
        (proc/'meminfo').write_text(f'MemTotal: {ram*1024**2} kB\nMemAvailable: {ram*1024**2*3//4} kB\n')
        (proc/'stat').write_text(''.join(f'cpu{i} 100 0 100 800 0 0 0 0\n' for i in range(cores*threads)))
        (mount/'cpu.max').write_text('max 100000' if quota is None else f'{int(quota*100000)} 100000')
        (leaf/'cpu.max').write_text('max 100000')
        for directory in (mount,leaf):
            (directory/'memory.current').write_text(str(GIB))
            (directory/'memory.max').write_text(str(cgroup_ram*GIB) if directory==mount and cgroup_ram else 'max')
            (directory/'memory.high').write_text('max')
        for i in range(cores*threads):
            p=sys_cpu/f'cpu{i}'/'topology';p.mkdir(parents=True)
            (p/'physical_package_id').write_text('0');(p/'core_id').write_text(str(i//threads))
        return CapacityMetrics(proc=proc,sys_cpu=sys_cpu,affinity=range(cores*threads)),mount

    def test_portable_budgets(self):
        for cores,threads,ram,expected in [(2,1,4,1),(4,1,8,3),(8,2,30,8),(16,2,64,16),(32,1,96,32),(64,1,256,32)]:
            with self.subTest(cores=cores):
                m,_=self.metrics(cores,threads,ram)
                p=plan(m)
                self.assertEqual(p['worker_budget'],expected)
                self.assertEqual(p['logical_cpus'],cores*threads)
                self.assertEqual(p['physical_cores'],cores)

    def test_ancestor_quota_and_memory(self):
        m,mount=self.metrics(16,2,64,quota=4,cgroup_ram=8)
        self.assertEqual(plan(m)['worker_budget'],3)
        self.assertEqual(m.effective_cores,4)
        self.assertEqual(m.capacity,8*GIB)
        (mount/'memory.current').write_text(str(7*GIB))
        self.assertEqual(m.memory(),GIB)

    def test_stage_ceiling_and_no_static_eight_worker_cap(self):
        m,_=self.metrics(16,2,64)
        batch={'workers':8,'resource_guard':None};limits={'finish_workers':4,'materialize_workers':2,'finish_materialize_workers':2};source={'download_workers':4}
        p=configure(batch,limits,source,metrics=m)
        self.assertEqual(batch['workers'],16)
        self.assertEqual(batch['resource_guard']['initial_workers'],1)
        self.assertEqual(p['download_workers'],4)
        self.assertEqual(limits['materialize_workers'],2)

    def test_sustained_recovery_and_memory_pause(self):
        m,_=self.metrics(8,2,30)
        batch={'workers':8};limits={'finish_workers':4,'materialize_workers':2,'finish_materialize_workers':2}
        configure(batch,limits,{},metrics=m)
        clock=[0];sample=[20,20*GIB,None]
        fake=SimpleNamespace(thresholds=m.thresholds,last={})
        class Metrics:
            thresholds=staticmethod(m.thresholds);last={}
            def __call__(self):return tuple(sample)
        g=ResourceGuard(batch['resource_guard'],8,metrics=Metrics(),clock=lambda:clock[0])
        self.assertEqual(g.poll(),1)
        clock[0]=30;self.assertEqual(g.poll(),2)
        sample[0]=99;clock[0]=35;self.assertEqual(g.poll(),1)
        sample[:]=[20,3*GIB,None];clock[0]=40;self.assertEqual(g.poll(),0)
        sample[:]=[20,6*GIB,None];clock[0]=45;self.assertEqual(g.poll(),0)
        sample[:]=[20,20*GIB,None];clock[0]=50;self.assertEqual(g.poll(),0)
        clock[0]=80;self.assertEqual(g.poll(),1)
        self.assertEqual(g.report()['last_measurement']['available_bytes'],20*GIB)

    def test_too_small_memory_and_manual_cap(self):
        m,_=self.metrics(16,2,64,cgroup_ram=1)
        with self.assertRaises(ValueError):plan(m)
        m,_=self.metrics(16,2,64)
        self.assertEqual(plan(m,cap=4)['worker_budget'],4)

    def test_retry_classification(self):
        self.assertTrue(retryable_exception(SourceError('SOURCE_ADMISSION_TIMEOUT',systemic=True)))
        self.assertTrue(retryable_exception(SourceError('SOURCE_TRANSIENT')))
        self.assertFalse(retryable_exception(SourceError('SOURCE_AUTH_OR_CONFIGURATION',systemic=True)))
        self.assertFalse(retryable_exception(ValueError('bad config')))
        self.assertFalse(retryable_exception(RuntimeError('OCR_TERMINAL_ASSET_FAILURE')))


@unittest.skipUnless(sys.platform.startswith('linux'),'Linux process lifecycle')
class RestartTests(unittest.TestCase):
    def run_stub(self,codes,*,stop=False,attempts=2):
        root_src=Path(__file__).resolve().parent
        if not (root_src/'start.sh').exists():root_src=root_src.parent
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for name in ('start.sh','ingestion_control.py'):
                shutil.copyfile(root_src/name,root/name)
            (root/'production.py').write_text('''import sys
from pathlib import Path
if sys.argv[1]=='init':sys.exit(0)
p=Path('attempts');n=int(p.read_text()) if p.exists() else 0;p.write_text(str(n+1))
codes='''+repr(codes)+'''\nsys.exit(codes[min(n,len(codes)-1)])\n''')
            env={**os.environ,'PY':sys.executable,'INGEST_RESTART_MAX_ATTEMPTS':str(attempts),'INGEST_RESTART_INITIAL_SECONDS':'5' if stop else '0','INGEST_RESTART_MAX_SECONDS':'5','INGEST_STOP_TIMEOUT_SECONDS':'5'}
            if stop:
                with (root/'out').open('w') as log:
                    proc=subprocess.Popen(['bash','start.sh','--ingest'],cwd=root,env=env,stdout=log,stderr=subprocess.STDOUT)
                deadline=time.monotonic()+5
                while time.monotonic()<deadline and 'Recoverable exit' not in (root/'out').read_text():time.sleep(.05)
                try:
                    self.assertIn('Recoverable exit',(root/'out').read_text())
                    subprocess.run(['bash','start.sh','--stop'],cwd=root,env=env,check=True,capture_output=True,timeout=10)
                finally:
                    proc.wait(timeout=15)
                rc=proc.returncode
            else:
                r=subprocess.run(['bash','start.sh','--ingest'],cwd=root,env=env,capture_output=True,text=True,timeout=20)
                rc=r.returncode
            return rc,int((root/'attempts').read_text())

    def test_recoverable_restarts_then_success(self):self.assertEqual(self.run_stub([76,76,0]),(0,3))
    def test_unknown_exit_not_restarted(self):self.assertEqual(self.run_stub([1,0]),(1,1))
    def test_retry_budget_is_bounded(self):self.assertEqual(self.run_stub([76]),(76,3))
    def test_user_stop_during_backoff(self):self.assertEqual(self.run_stub([76,0],stop=True),(75,1))


if __name__=='__main__':unittest.main()
