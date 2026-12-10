#!/usr/bin/env python3
"""Meta-Harness local run & verification CLI for PLE."""
import ast
import glob
import json
import os
import py_compile
import sys

RUNS_DIR = os.path.expanduser("~/ple/runs")
HARNESS_DIR = os.path.expanduser("~/my-harness")


def load_runs():
    out = []
    for rdir in sorted(glob.glob(f"{RUNS_DIR}/my-harness-*")):
        run = os.path.basename(rdir)
        tasks = []
        for tdir in sorted(glob.glob(f"{rdir}/attempt*/jobs/dev/*__*")):
            tname = os.path.basename(tdir).split("__")[0]
            pf = os.path.join(tdir, "verifier", "paper_score.json")
            gf = os.path.join(tdir, "verifier", "grade.json")
            rwf = os.path.join(tdir, "verifier", "reward.json")
            rf = os.path.join(tdir, "verifier", "reward.txt")
            rj_p = os.path.join(tdir, "result.json")
            log_p = os.path.join(tdir, "agent", "my-harness.txt")
            score = None
            note = ""
            if os.path.exists(pf):
                d = json.load(open(pf))
                score = d.get("reward")
                note = d.get("note", "")
            elif os.path.exists(rwf):
                try:
                    score = json.load(open(rwf)).get("reward")
                except Exception:
                    pass
                if os.path.exists(gf):
                    try:
                        note = (json.load(open(gf)).get("paper_score") or {}).get("note", "")
                    except Exception:
                        pass
            elif os.path.exists(rf):
                try:
                    score = float(open(rf).read().strip())
                except Exception:
                    pass
            if score is None:
                res_top = os.path.join(rdir, "results.json")
                if os.path.exists(res_top):
                    try:
                        for rt in json.load(open(res_top)).get("tasks", []):
                            if rt.get("id") == tname:
                                score = rt.get("score")
                                break
                    except Exception:
                        pass
            in_t = out_t = ca_t = 0
            exc = ""
            if os.path.exists(rj_p):
                rj = json.load(open(rj_p))
                ar = rj.get("agent_result") or {}
                in_t = ar.get("n_input_tokens") or 0
                out_t = ar.get("n_output_tokens") or 0
                ca_t = ar.get("n_cache_tokens") or 0
                exc = (rj.get("exception_info") or {}).get("exception_type") or ""
            comp = ret = err = 0
            if os.path.exists(log_p):
                for ln in open(log_p, errors="replace"):
                    if "compaction_start" in ln:
                        comp += 1
                    if "auto_retry_start" in ln or "transient error" in ln:
                        ret += 1
                    if "model error" in ln:
                        err += 1
            tasks.append(
                dict(
                    id=tname,
                    score=score,
                    in_t=in_t,
                    ca_t=ca_t,
                    out_t=out_t,
                    comp=comp,
                    ret=ret,
                    err=err,
                    exc=exc,
                    note=note,
                )
            )
        out.append((run, tasks))
    return out


def cmd_summary():
    for run, tasks in load_runs():
        if not tasks:
            continue
        vals = [t["score"] for t in tasks if t["score"] is not None]
        mean = sum(vals) / len(vals) if vals else 0.0
        tot_in = sum(t["in_t"] for t in tasks)
        print(f"=== {run} (n={len(tasks)}, mean={mean:.4f}, total_in={tot_in:,}) ===")
        for t in tasks:
            sc = f"{t['score']:.4f}" if t["score"] is not None else "NA    "
            detail = t["exc"] or t["note"][:55]
            print(
                f"  {t['id']:30s} score={sc} in={t['in_t']:9,d} cache={t['ca_t']:9,d}"
                f" out={t['out_t']:6,d} comp={t['comp']} ret={t['ret']} err={t['err']} {detail}"
            )


def cmd_pareto():
    rows = []
    for run, tasks in load_runs():
        vals = [t["score"] for t in tasks if t["score"] is not None]
        if not vals:
            continue
        avg_s = sum(vals) / len(vals)
        avg_in = sum(t["in_t"] for t in tasks) / len(tasks)
        avg_out = sum(t["out_t"] for t in tasks) / len(tasks)
        rows.append((run, len(tasks), avg_s, avg_in, avg_out))
    for r, n, s, ai, ao in rows:
        dom = any(
            r2 != r and s2 >= s and ai2 <= ai and (s2 > s or ai2 < ai)
            for r2, _, s2, ai2, _ in rows
        )
        tag = "PARETO" if not dom else "      "
        print(f"{tag} {r:26s} n={n:2d} mean_score={s:.4f} avg_in={ai:10,.0f} avg_out={ao:7,.0f}")


def cmd_verify():
    hp = os.path.join(HARNESS_DIR, "harness.py")
    py_compile.compile(hp, doraise=True)
    src = open(hp).read()
    tree = ast.parse(src)
    for name in ("RECON_SCRIPT", "AUDIT_SCRIPT"):
        code = next(
            n.value
            for n in tree.body
            if isinstance(n, ast.Assign) and n.targets[0].id == name
        ).func.value.value.strip()
        compile(code, name, "exec")
    print("VERIFY_OK: harness.py, RECON_SCRIPT, AUDIT_SCRIPT compiled cleanly")


def cmd_tasks():
    import re
    troot = os.path.expanduser("~/.cache/plebench/tasks")
    revs = sorted(glob.glob(f"{troot}/*/tasks"))
    if not revs:
        print("no cached tasks")
        return
    base = revs[-1]
    for t in sorted(os.listdir(base)):
        tp = os.path.join(base, t)
        toml_p = os.path.join(tp, "task.toml")
        df_p = os.path.join(tp, "environment", "Dockerfile")
        txt = open(toml_p).read() if os.path.exists(toml_p) else ""
        img = re.findall(r'(?:docker|verifier)_image\s*=\s*"([^"]+)"', txt)
        nc = "nextcloud" in (open(df_p, errors="replace").read() if os.path.exists(df_p) else "")
        from_l = ""
        if os.path.exists(df_p):
            for ln in open(df_p, errors="replace"):
                if ln.strip().upper().startswith("FROM "):
                    from_l = ln.strip()[:60]
                    break
        print(f"{t:33s} nc={str(nc):5s} img={img} from={from_l}")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "summary"
    if cmd == "summary":
        cmd_summary()
    elif cmd == "pareto":
        cmd_pareto()
    elif cmd == "verify":
        cmd_verify()
    elif cmd == "tasks":
        cmd_tasks()
    else:
        print("usage: ops.py [summary|pareto|verify|tasks]")
