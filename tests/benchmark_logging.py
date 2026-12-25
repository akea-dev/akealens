"""WSL microbenchmark. Each invocation measures one isolated process."""
from pathlib import Path
from types import SimpleNamespace
from concurrent.futures import ThreadPoolExecutor
import json
import resource
import sys
import tempfile
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'source'))
from akealens.application_log import History


def elapsed(fn):
    start = time.perf_counter()
    fn()
    return round(1000*(time.perf_counter()-start),2)


def measure(capacity,mode,directory):
    settings = SimpleNamespace(log_mode=mode,log_capacity=capacity,log_keep=True,data_dir=directory)
    log = History()
    log.configure(settings)
    def fill():
        for n in range(capacity):
            log.add('recorder','launch' if n%20==0 else 'stop',n%2+1,(30,20,10)[mode])
    def query():
        assert log.page(0,{'q':'launch'})['matching']==capacity//20
    def exports():
        with ThreadPoolExecutor(2) as pool:
            results = [pool.submit(log.page,0,filters,True) for filters in ({},{'q':'launch'})]
            assert [len(f.result()) for f in results]==[capacity,capacity//20]
    restored = History()
    print(json.dumps(dict(mode=mode,capacity=capacity,fill_ms=elapsed(fill),
                          poll_ms=elapsed(lambda:log.page(capacity)),
                          search_ms=elapsed(query),snapshots_ms=elapsed(exports),
                          save_ms=elapsed(lambda:log.save(settings)),
                          restore_ms=elapsed(lambda:restored.restore(settings)),
                          peak_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)))
    assert len(restored.rows)==capacity


if __name__=='__main__':
    with tempfile.TemporaryDirectory() as tmp:
        measure(int(sys.argv[1]),int(sys.argv[2]),Path(tmp))
