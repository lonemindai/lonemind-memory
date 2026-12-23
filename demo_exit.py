"""Record both gate attempts without touching the default ledger."""
from pathlib import Path
import shlex
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent


def demo(folder):
    transcript = []

    def run(*args, expected=0):
        proc = subprocess.run(
            [sys.executable, "-B", "exit_file.py", "--dir", folder, *args],
            cwd=HERE, text=True, capture_output=True, timeout=10)
        transcript.append(f'$ python3 -B exit_file.py --dir "$session" {shlex.join(args)}\n'
                          f'{proc.stdout}{proc.stderr}[exit {proc.returncode}]\n')
        if proc.returncode != expected:
            raise RuntimeError(transcript[-1])
        if args == ("gate",) and proc.stdout != (folder / "EXIT.md").read_text():
            raise RuntimeError("printed gate differs from EXIT.md")
        return proc.stdout.strip()

    first = run("open", "Verify the exported index")
    second = run("open", "Send the reviewed summary")
    last = run("open", "Report the failed import")
    run("close", first)
    run("carry", second, "Awaiting review", "--to", "Morning handoff, item 2")
    blocked = run("gate", expected=1)
    if f"#{last} Report the failed import" not in blocked:
        raise RuntimeError("gate omitted the blocker")
    sample = (folder / "EXIT.md").read_bytes()
    run("close", last)
    run("gate")
    output = HERE / "exit-demo"
    output.mkdir(exist_ok=True)
    (output / "EXIT.md").write_bytes(sample)
    (output / "transcript.txt").write_text("\n".join(transcript))
    print(*transcript, sep="\n", end="")


if __name__ == "__main__":
    with TemporaryDirectory(dir=HERE) as session:
        demo(Path(session))
