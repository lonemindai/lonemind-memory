"""Run in a separate interpreter: audit hooks last until process exit."""
from pathlib import Path
import subprocess
import sys
import unittest


class Offline(unittest.TestCase):
    def test_default(self):
        subprocess.run([sys.executable, "-B", "-c", """
import sys, tempfile, socket
from pathlib import Path
events = []
def guard(name, args):
    if name.startswith('socket.'):
        events.append(name)
        raise RuntimeError(name)
sys.addaudithook(guard)
try:
    socket.socket()
except RuntimeError:
    pass
assert events == ['socket.__new__']
events.clear()
from keel import Keel
with tempfile.TemporaryDirectory() as d:
    path = Path(d) / 'db'
    with Keel(path, create=True) as k:
        k.put('ink', 'blue', source='swatch', date='2000-01-01', recheck='9999-12-31')
    with Keel(path) as k:
        assert k.get('ink').value == 'blue'
assert not events, events
print('socket control blocked; default save -> reopen -> blue; socket events:', events)
"""], cwd=Path(__file__).resolve().parent, check=True)
