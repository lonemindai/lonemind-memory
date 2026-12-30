"""Rank already authorized evidence. 'mine' filters before graph construction."""
import re


def personalized(gr: dict, v: dict, alpha: float, tol: float = 1e-12, max_iter: int = 200) -> tuple[dict, dict, float, int]:
    """-> (ppr, inflow, R, iterations) over the part of the graph reachable from v's support."""
    out, stats = gr["out"], gr["stats"]

    def pi(m):
        return 0.5 ** (stats.get(m, {}).get("fail_after", 0) or 0)
    x = dict(v)
    R, flow, it = 1.0, {}, 0
    for it in range(1, max_iter + 1):
        flow = {}
        for i, xi in x.items():
            if xi <= 0:
                continue
            for j, s in out.get(i, ()):
                flow[j] = flow.get(j, 0.0) + xi * alpha * s * pi(j)
        R = 1.0 - sum(flow.values())
        nx = {j: R * v.get(j, 0.0) + flow.get(j, 0.0) for j in set(v) | set(flow)}
        diff = sum(abs(nx.get(k, 0.0) - x.get(k, 0.0)) for k in set(nx) | set(x))
        x = nx
        if diff < tol:
            break
    return x, flow, R, it



def search(rows, query, *, user, scope="mine", method="ppr", limit=10):
    """Rows indexed by unique IDs; links are outgoing IDs, not text matches."""
    if not user or scope not in ("mine", "shared") or method not in ("ppr", "keyword"):
        raise ValueError("expected user, scope and ranking method")
    visible = {k: r for k, r in rows.items() if r["owner"] == user or
               (scope == "shared" and r.get("shared") is True)}

    def words(text):
        return set(re.findall(r"\w+", text.casefold()))

    terms = words(query)
    score = {k: len(terms & words(r["text"])) for k, r in visible.items()}
    total = sum(score.values())
    if not total:
        return []
    weights = {k: n / total for k, n in score.items() if n}
    if method == "ppr":
        out = {}
        for k, row in visible.items():
            links = sorted(set(row.get("links", ())) & visible.keys())
            out[k] = [(target, 1 / len(links)) for target in links]
        if any(out.values()):
            weights = personalized({"out": out, "stats": {}}, weights, 0.85)[0]
    return sorted(weights, key=lambda k: (-weights[k], k))[:max(0, limit)]
