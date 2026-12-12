from __future__ import annotations
import tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from winpulse.alerts import AlertEngine, AlertRules

class AlertTests(unittest.TestCase):
    def test_thresholds_and_cooldown(self):
        engine=AlertEngine(Path(tempfile.gettempdir())/'winpulse-alert-test.json')
        engine.rules=AlertRules(enabled=True,cpu_percent=50,memory_percent=50,disk_free_percent=10,gpu_temp_c=80,cooldown_seconds=300)
        snap=SimpleNamespace(cpu_percent=60.0,memory_percent=70.0,disks=[SimpleNamespace(percent=95.0,mountpoint='C:')])
        events=engine.evaluate(snap,None)
        self.assertEqual({e.key for e in events},{'cpu','memory','disk'})
        self.assertEqual(engine.evaluate(snap,None),[])
        engine.dismiss(1)
        # cooldown still suppresses
        self.assertEqual(engine.evaluate(snap,None),[])

if __name__=='__main__': unittest.main()
