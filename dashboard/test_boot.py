"""boot.sh를 임시 HOME, 따로 띄운 tmux 서버, 가짜 agt·python3로 돌린다. 실제 팀과 대시보드는 건드리지 않는다."""

import os
import shutil
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent

AGT = """#!/bin/bash
[ -t 0 ] || { echo "터미널 아님" >> "$HOME/calls"; exit 1; }
read -r answer
echo "agt $* $answer $PWD" >> "$HOME/calls"
[ -e "$HOME/agt-fails" ] && exit 1
tmux new-session -d -s "$(basename "$PWD")/main" sleep 60
nohup sleep 60 >/dev/null 2>&1 &
echo $! > .agent-mail/watch.pid
"""
PYTHON = """#!/bin/bash
echo "python3 $*" >> "$HOME/calls"
case "$1" in
  *server.py) exec -a "python3 dashboard/server.py $*" "$REAL_PYTHON" -m http.server "$DASH_PORT" --bind 127.0.0.1 ;;
  *) exec sleep 60 ;;
esac
"""


class BootTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="boot-"))
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        bin_ = self.home / ".local/bin"
        bin_.mkdir(parents=True)
        for name, text in (("agt", AGT), ("python3", PYTHON), ("node", "#!/bin/bash\n")):
            (bin_ / name).write_text(text)
            (bin_ / name).chmod(0o755)
        self.repo = self.home / "projects/demo app"
        (self.repo / ".agent-mail").mkdir(parents=True)
        conf = self.home / ".config/control-center"
        conf.mkdir(parents=True)
        self.list = conf / "boot-projects"
        self.list.write_text("# 켤 프로젝트\n~/projects/demo app\r\n")
        self.env = {"HOME": str(self.home), "PATH": os.environ["PATH"], "TERM": "xterm", "DASH_PORT": str(self.port),
                    "TMUX_TMPDIR": str(self.home), "REAL_PYTHON": shutil.which("python3"), "LANG": "C.UTF-8"}
        self.addCleanup(self.stop)

    def stop(self):
        pid = self.repo / ".agent-mail/watch.pid"
        if pid.exists():
            subprocess.run(["kill", pid.read_text().strip()], capture_output=True)
        subprocess.run(["tmux", "kill-server"], env=self.env, capture_output=True)

    def boot(self):
        return subprocess.run(["bash", str(HERE / "boot.sh")], env=self.env, capture_output=True, text=True, timeout=60)

    def calls(self):
        path = self.home / "calls"
        return path.read_text().splitlines() if path.exists() else []

    def test_starts_in_order_then_leaves_running_things_alone(self):
        first = self.boot()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        calls = self.calls()
        self.assertEqual(len(calls), 3, calls)
        self.assertEqual(calls[0], f"agt start Y {self.repo}")
        self.assertIn("server.py", calls[1])
        self.assertTrue(calls[1].endswith("--listen"), calls[1])
        self.assertIn(f"watchdog.py --repo {self.repo}", calls[2])
        self.assertNotIn("--auto-lead", calls[2])

        second = self.boot()
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual(self.calls(), calls)

    def test_failure_is_reported_and_the_rest_still_starts(self):
        (self.home / "agt-fails").touch()
        self.list.write_text("~/projects/none\n~/projects/demo app\n")
        out = self.boot()
        self.assertEqual(out.returncode, 1)
        self.assertIn("none 에 .agent-mail이 없습니다", out.stdout)
        self.assertIn("demo app 을 켜지 못했습니다", out.stdout)
        self.assertTrue(any("server.py" in c for c in self.calls()))

    def test_port_used_by_something_else_is_not_touched(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", self.port))
            s.listen()
            out = self.boot()
        self.assertEqual(out.returncode, 1)
        self.assertIn(f"{self.port}번 포트", out.stdout)
        self.assertFalse(any("server.py" in c for c in self.calls()))


if __name__ == "__main__":
    unittest.main()
