from harness import SRC
from ranking import search

rows = {
    "a": dict(owner="amber", text="violet clay", links=["b", "c"]),
    "b": dict(owner="indigo", text="kiln", shared=True),
    "c": dict(owner="indigo", text="violet clay"),
}
for method in ("keyword", "ppr"):
    assert search(rows, "violet", user="amber", method=method) == ["a"]
    shared = search(rows, "violet", user="amber", scope="shared", method=method)
    assert shared == (["a", "b"] if method == "ppr" else ["a"])
    assert not search(rows, "absent", user="amber", method=method)
print("scoped ranking OK")
