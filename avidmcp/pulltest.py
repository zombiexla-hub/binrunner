"""Phase 2 promotion test for `pull`: real requests scored against the bites the editor actually cut.

Key (private, avid-mcp-ae/promotion/<show>.pulls.json): requests in producer language, the search an AE
would type, and the editor's own bites for that topic (interview + source seconds) taken from a cut he
made himself. A request PASSES when pull returns at least half of his bites (any overlap of >= 0.5 s, or
the bite's midpoint inside a returned bite) with no more than `max_bites` results. The ladder's gate is
>= 16 of 20 requests, and then the editor's own review of the pulls ("accepted without rework").

Run: python -m avidmcp.pulltest --key ~/dev/avid-mcp-ae/promotion/PilotShow.pulls.json
"""
import argparse, json, os, sys

from . import pull as P


def overlaps(ref, bite, min_s=0.5):
    a, z = max(ref["in_s"], bite["t_start"]), min(ref["out_s"], bite["t_end"])
    mid = (ref["in_s"] + ref["out_s"]) / 2
    return (z - a) >= min(min_s, (ref["out_s"] - ref["in_s"]) * 0.5) or bite["t_start"] <= mid <= bite["t_end"]


def score(req, bites):
    caught = []
    for lb in req["leo_bites"]:
        hit = next((b for b in bites if b["interview"] == lb["interview"] and overlaps(lb, b)), None)
        caught.append(bool(hit))
    n = len(caught)
    return {"id": req["id"], "request": req["request"], "query": req["query"], "who": req.get("who"),
            "caught": sum(caught), "of": n, "returned": len(bites),
            "missed": [lb for lb, c in zip(req["leo_bites"], caught) if not c],
            "pass": n > 0 and sum(caught) * 2 >= n}


def run(key_path, project=None, max_bites=40, gate=16):
    key = json.load(open(os.path.expanduser(key_path)))
    project = project or key["project"]
    rows = []
    for r in key["requests"]:
        res = P.search(project, r["query"], r.get("who"), context_s=0.0, max_bites=max_bites)
        row = score(r, res["bites"])                      # what the editor receives (ranked when too many)
        row["total"] = res["total"]
        # strict = the rule registered before the 11-07 ranking fix: more than max_bites hits = too broad
        row["pass_strict"] = row["pass"] and res["total"] <= max_bites
        if res["total"] > max_bites:
            row["note"] = f"{res['total']} hits, ranked to {max_bites}"
        rows.append(row)
    passed = sum(r["pass"] for r in rows)
    strict = sum(r["pass_strict"] for r in rows)
    total_leo = sum(r["of"] for r in rows)
    return {"project": project, "requests": len(rows), "passed": passed, "gate": gate,
            "verdict": "PASS" if passed >= gate else "FAIL", "passed_strict": strict,
            "leo_bites_caught": f"{sum(r['caught'] for r in rows)}/{total_leo}", "rows": rows,
            "bias": key.get("bias")}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--key", required=True)
    ap.add_argument("--project")
    ap.add_argument("--max-bites", type=int, default=40)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    r = run(a.key, a.project, a.max_bites)
    if a.json:
        print(json.dumps(r, indent=1)); return
    for x in r["rows"]:
        print(f"{'PASS' if x['pass'] else 'FAIL'} {x['id']} {x['caught']}/{x['of']} ({x['returned']} bites) "
              f"{x['request']}  [{x['who'] or 'all'}: {x['query']}]" + (f"  -- {x['note']}" if x.get("note") else ""))
        for m in x["missed"]:
            print(f"      missed {m['interview']} {m['in_s']:.0f}s: {m['text'][:90]}")
    print(f"\n{r['verdict']}: {r['passed']}/{r['requests']} requests (gate {r['gate']}); strict (>40 hits = fail): "
          f"{r['passed_strict']}/{r['requests']}; the editor's bites caught {r['leo_bites_caught']}")


if __name__ == "__main__":
    main()
