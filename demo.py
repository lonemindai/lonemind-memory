"""Synthetic walk-through in a temporary folder that is removed afterwards."""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from seat import DB, Seat, UNKNOWN


def main():
    day = date(2030, 1, 10)
    with TemporaryDirectory() as temp:
        home = Path(temp).resolve()
        (home / "live").mkdir()
        (home / "memory").mkdir()
        overview = b"# Sample overview\n\nThe workshop has 12 widgets.\n"
        (home / "MEMORY.md").write_bytes(overview)
        with Seat(home / "live" / DB, create=True, today=lambda: day) as store:
            store.record("MEMORY.md", overview, "sample overview")
            store.sync(home)
            first = store.finish(home, dict(
                slug="first-count", model="demo", note="Counted 12 widgets on the shelf.\n",
                facts=[dict(key="widget count", value="12", source="shelf count",
                            recheck="2030-02-01")]))
            print("stored:", store.get("widget count").value)
            store.finish(home, dict(
                slug="recount", model="demo", note="Recounted: 14 widgets.\n",
                facts=[dict(key="widget count", value="14", source="second count",
                            expected_id=first["revisions"]["widget count"],
                            recheck="2030-02-01")]))
            print("current:", store.get("widget count").value)
            print("superseded:", [f.value for f in store.archive("widget count")])
            print("pointer index:")
            print(store.index(), end="")
            day = date(2030, 2, 1)
            print("on the recheck day:", store.get("widget count").value
                  if store.get("widget count") is not UNKNOWN else "UNKNOWN")
            print("check:", store.verify(home))


if __name__ == "__main__":
    main()
