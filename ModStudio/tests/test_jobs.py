"""Progress for every background job. Run: python3 tests/test_jobs.py"""
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ.update(MODSTUDIO_HOME=str(Path(tempfile.mkdtemp()) / "home"), MODSTUDIO_KEY="k")
sys.path.insert(0, str(ROOT))
from studio import projects  # noqa: E402


def test_progress():
    j = projects.Job("docs_study", "p")
    for line, want in (("Studying 3/14: Event order", [3, 14]), ("  image 2/4: step 7/28", [2, 4]),
                       ("step 120 of 1000", [120, 1000]), ("upload 45% done", [45, 100]),
                       ("no numbers here", [45, 100]), ("version 2/1 odd", [45, 100])):
        j.log(line)
        assert j.auto_progress == want, (line, j.auto_progress)
    v = j.view()
    assert v["label"] == "Studying the manual" and v["auto"] == [45, 100] and v["last_log"] <= time.time()
    jid = projects.start_job("playtest_probe", "p", lambda jb: (jb.log("trying renderer 2/4: x"), "ok")[1])
    for _ in range(50):
        if projects.JOBS[jid].done:
            break
        time.sleep(0.02)
    jb = projects.JOBS[jid]
    assert jb.done and jb.ended and jb.auto_progress == [2, 4] and jb.view()["label"] == "Checking the test screen"
    print("  progress OK (counts read from log lines, labels, end time for the panel)")


if __name__ == "__main__":
    print("progress"); test_progress()
    print("ALL JOB TESTS PASSED")
