#!/usr/bin/env python3
"""W07 (#65) runner/parser: page benchmark (baseline vs percpu, CPUS=1/2/4/8) + object 5-round."""

import argparse
import csv
import datetime
import json
import os
import platform
import re
import select
import signal
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT_DIR = ROOT / "results" / "w07"
CLOCK_HZ = 10_000_000.0  # QEMU virt RISC-V time CSR = 10 MHz
QEMU_TIMEOUT_SEC = 120.0

DEFAULT_BACKENDS = ["baseline", "percpu"]
DEFAULT_CPUS = [1, 2, 4, 8]
BACKEND_FLAGS = {"baseline": 1, "percpu": 0}

DEFAULT_BATCH = 32
DEFAULT_ITERS = 250
EXPECTED_PAGE_RUNS = 3
EXPECTED_OBJ_ROUNDS = 5
EXPECTED_OBJ_CLASSES = 4
EXPECTED_OBJ_ROWS = EXPECTED_OBJ_ROUNDS * EXPECTED_OBJ_CLASSES

MEASURED_SOURCE_PATHS = ["kernel", "user", "mkfs", "Makefile"]


def cmd_out(cmd):
    try:
        return subprocess.check_output(
            cmd, cwd=ROOT, stderr=subprocess.STDOUT, text=True
        ).strip()
    except Exception as e:
        return f"unknown ({e})"


def collect_host_env():
    cpu_model = platform.processor() or "unknown"
    physical_cores = None
    mem_total_kb = None

    cpuinfo = Path("/proc/cpuinfo")
    if cpuinfo.exists():
        for line in cpuinfo.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.lower().startswith("model name"):
                _, val = line.split(":", 1)
                cpu_model = val.strip()
                break

    lscpu_txt = cmd_out(["lscpu"])
    m_cores = re.search(r"Core\(s\) per socket:\s*(\d+)", lscpu_txt)
    m_sockets = re.search(r"Socket\(s\):\s*(\d+)", lscpu_txt)
    if m_cores and m_sockets:
        physical_cores = int(m_cores.group(1)) * int(m_sockets.group(1))

    meminfo = Path("/proc/meminfo")
    if meminfo.exists():
        for line in meminfo.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("MemTotal:"):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    mem_total_kb = int(parts[1])
                break

    mem_gib = round(mem_total_kb / (1024 * 1024), 2) if mem_total_kb else None
    return {
        "os": cmd_out(["uname", "-a"]),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "cpu_model": cpu_model,
        "physical_cores": physical_cores,
        "logical_cpus": os.cpu_count(),
        "mem_total_kb": mem_total_kb,
        "mem_total_gib": mem_gib,
        "python_version": platform.python_version(),
    }


def check_git_state():
    full_sha = cmd_out(["git", "rev-parse", "HEAD"])
    short_sha = cmd_out(["git", "rev-parse", "--short", "HEAD"])
    porcelain = cmd_out(["git", "status", "--porcelain"])
    dirty_files = [line.strip() for line in porcelain.splitlines() if line.strip()]
    src_diff = cmd_out(["git", "status", "--porcelain", "--"] + MEASURED_SOURCE_PATHS)
    measured_source_dirty_files = [
        line.strip() for line in src_diff.splitlines() if line.strip()
    ]
    return {
        "full_sha": full_sha,
        "short_sha": short_sha,
        "git_dirty": bool(dirty_files),
        "dirty_files": dirty_files,
        "measured_source_clean": len(measured_source_dirty_files) == 0,
        "measured_source_dirty_files": measured_source_dirty_files,
    }


def parse_kv_line(line):
    parts = line.strip().split("|")
    data = {"_tag": parts[0]}
    for p in parts[1:]:
        if "=" in p:
            k, v = p.split("=", 1)
            data[k] = v
    return data


def classify_failure(
    build_failed,
    timed_out,
    saw_panic,
    saw_assert,
    saw_done,
    any_row_fail,
    op_check_fail,
    measured_page_cnt,
    measured_obj_cnt,
):
    if build_failed:
        return "BUILD_FAIL"
    if timed_out:
        return "TIMEOUT"
    if saw_assert:
        return "ASSERTION_FAIL"
    if saw_panic:
        return "PANIC"
    if op_check_fail:
        return "ASSERTION_FAIL"
    if any_row_fail:
        return "ROW_FAIL"
    if not saw_done:
        return "INCOMPLETE_NO_DONE"
    if measured_page_cnt < EXPECTED_PAGE_RUNS or measured_obj_cnt < EXPECTED_OBJ_ROWS:
        return "MISSING_RUNS"
    return "OK"


def run_case(out_dir, backend, cpus, baseline_flag, full_sha, timeout_sec):
    raw_path = out_dir / f"raw_{backend}_cpus{cpus}.log"

    subprocess.run(
        ["make", "clean"],
        cwd=ROOT,
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.STDOUT,
    )

    compile_cmd = [
        "make",
        "kernel/kernel",
        "fs.img",
        f"CPUS={cpus}",
        f"KALLOC_BASELINE={baseline_flag}",
        "ALLOC_BENCH=1",
    ]
    run_cmd = [
        "make",
        "qemu",
        f"CPUS={cpus}",
        f"KALLOC_BASELINE={baseline_flag}",
        "ALLOC_BENCH=1",
    ]

    print(f"[BUILD] {' '.join(compile_cmd)}")
    build_proc = subprocess.run(
        compile_cmd,
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    if build_proc.returncode != 0:
        raw_path.write_text(
            f"# BUILD_FAIL rc={build_proc.returncode}\n" + build_proc.stdout,
            encoding="utf-8",
        )
        print(
            f"[FAIL ] backend={backend} cpus={cpus} -> BUILD_FAIL (rc={build_proc.returncode}), log={raw_path.name}"
        )
        fail_page = {
            "sha": full_sha,
            "backend": backend,
            "cpus": cpus,
            "workers_cfg": cpus,
            "workers_obs": 0,
            "obs_mask": "0x0",
            "workload": "page_batch_af",
            "run": 0,
            "warmup": 0,
            "time_ticks": 0,
            "time_sec": "0.000000",
            "ops": 0,
            "expected_ops": cpus * DEFAULT_BATCH * DEFAULT_ITERS,
            "throughput_ops_s": "0.00",
            "alloc_ok": 0,
            "alloc_fail": 0,
            "local_hit": 0,
            "local_miss": 0,
            "steal_attempts": 0,
            "steal_success": 0,
            "free_before": 0,
            "free_after": 0,
            "err": -1,
            "status": "FAIL",
            "fail_reason": "BUILD_FAIL",
        }
        case_info = {
            "backend": backend,
            "cpus": cpus,
            "kalloc_baseline_flag": baseline_flag,
            "build_command": " ".join(compile_cmd),
            "command": " ".join(run_cmd),
            "workers_cfg": cpus,
            "workers_obs": 0,
            "obs_mask": "0x0",
            "expected_ops_per_run": cpus * DEFAULT_BATCH * DEFAULT_ITERS,
            "valid_page_runs": 0,
            "valid_obj_rows": 0,
            "raw_log": str(raw_path.relative_to(ROOT)),
            "status": "FAIL",
            "reason": "BUILD_FAIL",
            "meta": {},
        }
        return case_info, [fail_page], []

    print(f"[RUN  ] {' '.join(run_cmd)} (timeout={timeout_sec}s)")

    raw_lines = []
    timed_out = False
    saw_done = False
    saw_panic = False
    saw_assert = False

    proc = subprocess.Popen(
        run_cmd,
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        bufsize=0,
        start_new_session=True,
    )

    pgid = proc.pid
    fd = proc.stdout.fileno()
    buf = b""
    deadline = time.monotonic() + timeout_sec

    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                break

            ready, _, _ = select.select([fd], [], [], min(remaining, 0.2))
            if not ready:
                if proc.poll() is not None:
                    break
                continue

            chunk = os.read(fd, 4096)
            if not chunk:
                break

            buf += chunk
            while b"\n" in buf:
                raw_line, buf = buf.split(b"\n", 1)
                line = (raw_line + b"\n").decode("utf-8", errors="replace")
                raw_lines.append(line)
                low = line.lower()
                if "assertion" in low or (
                    "alloc_bench:" in low
                    and ("failed" in low or "mismatch" in low or "corrupted" in low)
                ):
                    saw_assert = True
                    break
                if "panic:" in low or "scause" in low:
                    saw_panic = True
                    break
                if line.startswith("AB|done|"):
                    saw_done = True
                    break

            if saw_assert or saw_panic or saw_done:
                break

        if buf:
            raw_lines.append(buf.decode("utf-8", errors="replace"))
    finally:
        try:
            os.killpg(pgid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            pass
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(pgid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                pass
            proc.wait()
        proc.stdout.close()

    raw_path.write_text("".join(raw_lines), encoding="utf-8")

    meta = {}
    page_rows = []
    obj_rows = []
    for line in raw_lines:
        if line.startswith("AB|meta|"):
            meta = parse_kv_line(line)
        elif line.startswith("AB_PAGE|"):
            page_rows.append(parse_kv_line(line))
        elif line.startswith("AB_OBJ|"):
            obj_rows.append(parse_kv_line(line))

    workers_cfg = int(meta.get("workers_cfg", cpus))
    batch = int(meta.get("batch", DEFAULT_BATCH))
    iters = int(meta.get("iters", DEFAULT_ITERS))
    expected_ops = workers_cfg * batch * iters

    op_check_fail = False
    for r in page_rows:
        if (
            int(r.get("ops", "0")) != expected_ops
            or int(r.get("alloc_ok", "0")) != expected_ops
            or int(r.get("alloc_fail", "0")) != 0
            or int(r.get("err", "0")) != 0
            or int(r.get("workers", "0")) != workers_cfg
            or int(r.get("free_before", "0")) != int(r.get("free_after", "0"))
        ):
            op_check_fail = True

    measured_page = [r for r in page_rows if r.get("warmup") == "0"]
    measured_obj = [r for r in obj_rows if r.get("warmup") == "0"]
    any_row_fail = any(r.get("status") != "PASS" for r in page_rows + obj_rows)

    reason = classify_failure(
        build_failed=False,
        timed_out=timed_out,
        saw_panic=saw_panic,
        saw_assert=saw_assert,
        saw_done=saw_done,
        any_row_fail=any_row_fail,
        op_check_fail=op_check_fail,
        measured_page_cnt=len(measured_page),
        measured_obj_cnt=len(measured_obj),
    )
    case_ok = reason == "OK"

    print(
        f"[DONE ] backend={backend} cpus={cpus} -> {'PASS' if case_ok else 'FAIL'} ({reason}), log={raw_path.name}"
    )

    formatted_pages = []
    last_obs_workers = 0
    last_obs_mask = "0x0"
    if page_rows:
        for r in page_rows:
            ticks = int(r.get("time_ticks", "0"))
            ops = int(r.get("ops", "0"))
            w_obs = int(r.get("workers", "0"))
            obs_mask = r.get("obs_mask", "0x0")
            last_obs_workers = w_obs
            last_obs_mask = obs_mask
            alloc_ok = int(r.get("alloc_ok", "0"))
            alloc_fail = int(r.get("alloc_fail", "0"))
            fb = int(r.get("free_before", "0"))
            fa = int(r.get("free_after", "0"))
            err = int(r.get("err", "0"))
            t_sec = ticks / CLOCK_HZ if ticks > 0 else 0.0
            tput = (ops / t_sec) if t_sec > 0 else 0.0

            row_check_ok = (
                case_ok
                and r.get("status") == "PASS"
                and ops == expected_ops
                and alloc_ok == expected_ops
                and alloc_fail == 0
                and err == 0
                and w_obs == workers_cfg
                and fb == fa
            )
            row_reason = (
                "OK" if row_check_ok else (reason if not case_ok else "ASSERTION_FAIL")
            )
            formatted_pages.append(
                {
                    "sha": full_sha,
                    "backend": backend,
                    "cpus": cpus,
                    "workers_cfg": workers_cfg,
                    "workers_obs": w_obs,
                    "obs_mask": obs_mask,
                    "workload": r.get("workload", "page_batch_af"),
                    "run": int(r.get("run", "0")),
                    "warmup": int(r.get("warmup", "0")),
                    "time_ticks": ticks,
                    "time_sec": f"{t_sec:.6f}",
                    "ops": ops,
                    "expected_ops": expected_ops,
                    "throughput_ops_s": f"{tput:.2f}",
                    "alloc_ok": alloc_ok,
                    "alloc_fail": alloc_fail,
                    "local_hit": int(r.get("local_hit", "0")),
                    "local_miss": int(r.get("local_miss", "0")),
                    "steal_attempts": int(r.get("steal_attempts", "0")),
                    "steal_success": int(r.get("steal_success", "0")),
                    "free_before": fb,
                    "free_after": fa,
                    "err": err,
                    "status": "PASS" if row_check_ok else "FAIL",
                    "fail_reason": row_reason,
                }
            )
    else:
        formatted_pages.append(
            {
                "sha": full_sha,
                "backend": backend,
                "cpus": cpus,
                "workers_cfg": workers_cfg,
                "workers_obs": 0,
                "obs_mask": "0x0",
                "workload": "page_batch_af",
                "run": 0,
                "warmup": 0,
                "time_ticks": 0,
                "time_sec": "0.000000",
                "ops": 0,
                "expected_ops": expected_ops,
                "throughput_ops_s": "0.00",
                "alloc_ok": 0,
                "alloc_fail": 0,
                "local_hit": 0,
                "local_miss": 0,
                "steal_attempts": 0,
                "steal_success": 0,
                "free_before": 0,
                "free_after": 0,
                "err": -1,
                "status": "FAIL",
                "fail_reason": reason,
            }
        )

    formatted_objs = []
    for r in obj_rows:
        cap = int(r.get("cap", "0"))
        slab_pages = int(r.get("slab_pages", "0"))
        peak_live = int(r.get("peak_live", "0"))
        after_live = int(r.get("after_live", "0"))
        total_cap = slab_pages * cap
        row_ok = case_ok and r.get("status") == "PASS"
        formatted_objs.append(
            {
                "sha": full_sha,
                "backend": backend,
                "cpus": cpus,
                "workload": r.get("workload", "obj_4class_5r"),
                "round": int(r.get("round", "0")),
                "warmup": int(r.get("warmup", "0")),
                "class_size": int(r.get("class", "0")),
                "cap_per_slab": cap,
                "req_size": int(r.get("req_size", "0")),
                "test_objs": int(r.get("test_objs", "0")),
                "req_payload_B": int(r.get("req_payload_B", "0")),
                "stride_B": int(r.get("stride_B", "0")),
                "rounding_B": int(r.get("rounding_B", "0")),
                "meta_B": int(r.get("meta_B", "0")),
                "tail_pad_B": int(r.get("tail_pad_B", "0")),
                "base_live": int(r.get("base_live", "0")),
                "peak_live": peak_live,
                "after_live": after_live,
                "slab_pages": slab_pages,
                "total_capacity": total_cap,
                "free_slots_peak": total_cap - peak_live,
                "free_slots_after": total_cap - after_live,
                "empty_slabs": int(r.get("empty_slabs", "0")),
                "retained_B": int(r.get("retained_B", "0")),
                "status": "PASS" if row_ok else "FAIL",
                "fail_reason": "OK" if row_ok else reason,
            }
        )

    valid_page_runs = sum(
        1 for r in formatted_pages if r["status"] == "PASS" and r["warmup"] == 0
    )
    valid_obj_rows = sum(
        1 for r in formatted_objs if r["status"] == "PASS" and r["warmup"] == 0
    )

    case_info = {
        "backend": backend,
        "cpus": cpus,
        "kalloc_baseline_flag": baseline_flag,
        "build_command": " ".join(compile_cmd),
        "command": " ".join(run_cmd),
        "workers_cfg": workers_cfg,
        "workers_obs": last_obs_workers,
        "obs_mask": last_obs_mask,
        "expected_ops_per_run": expected_ops,
        "valid_page_runs": valid_page_runs,
        "valid_obj_rows": valid_obj_rows,
        "raw_log": str(raw_path.relative_to(ROOT)),
        "status": "PASS" if case_ok else "FAIL",
        "reason": reason,
        "meta": meta,
    }
    return case_info, formatted_pages, formatted_objs


def write_csv(path, fieldnames, rows):
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        w.writerows(rows)


def parse_list_arg(raw, cast_fn):
    return [cast_fn(x.strip()) for x in raw.split(",") if x.strip()]


def main():
    parser = argparse.ArgumentParser(
        description="W07 (#65) allocator benchmark runner (1/2/4/8 CPU, baseline vs percpu)"
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=DEFAULT_OUT_DIR,
        help="Output directory for raw logs, CSVs and manifest (default: %(default)s)",
    )
    parser.add_argument(
        "--cpus",
        type=str,
        default=",".join(str(c) for c in DEFAULT_CPUS),
        help="Comma-separated CPU counts to measure (default: %(default)s)",
    )
    parser.add_argument(
        "--backends",
        type=str,
        default=",".join(DEFAULT_BACKENDS),
        help="Comma-separated backends: baseline,percpu (default: %(default)s)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=QEMU_TIMEOUT_SEC,
        help="Timeout per QEMU run in seconds (default: %(default)s)",
    )
    args = parser.parse_args()

    out_dir = args.out_dir if args.out_dir.is_absolute() else (ROOT / args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    cpus_list = parse_list_arg(args.cpus, int)
    backends = parse_list_arg(args.backends, str)
    for b in backends:
        if b not in BACKEND_FLAGS:
            raise SystemExit(f"Unsupported backend: {b} (expected: baseline, percpu)")

    matrix = [(b, c, BACKEND_FLAGS[b]) for b in backends for c in cpus_list]
    git_state = check_git_state()
    host_env = collect_host_env()
    full_sha = git_state["full_sha"]

    all_cases, all_page_rows, all_obj_rows = [], [], []
    try:
        for backend, cpus, bflag in matrix:
            cinfo, prows, orows = run_case(
                out_dir, backend, cpus, bflag, full_sha, timeout_sec=args.timeout
            )
            all_cases.append(cinfo)
            all_page_rows.extend(prows)
            all_obj_rows.extend(orows)
    finally:
        # Don build ALLOC_BENCH=1 de lan chay test-xv6.py ke tiep luon dung build mac dinh
        subprocess.run(
            ["make", "clean"],
            cwd=ROOT,
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.STDOUT,
        )

    page_fields = [
        "sha", "backend", "cpus", "workers_cfg", "workers_obs", "obs_mask",
        "workload", "run", "warmup", "time_ticks", "time_sec", "ops",
        "expected_ops", "throughput_ops_s", "alloc_ok", "alloc_fail",
        "local_hit", "local_miss", "steal_attempts", "steal_success",
        "free_before", "free_after", "err", "status", "fail_reason",
    ]
    obj_fields = [
        "sha", "backend", "cpus", "workload", "round", "warmup", "class_size",
        "cap_per_slab", "req_size", "test_objs", "req_payload_B", "stride_B",
        "rounding_B", "meta_B", "tail_pad_B", "base_live", "peak_live",
        "after_live", "slab_pages", "total_capacity", "free_slots_peak",
        "free_slots_after", "empty_slabs", "retained_B", "status", "fail_reason",
    ]

    pass_page_rows = [
        r for r in all_page_rows if r["status"] == "PASS" and r["warmup"] == 0
    ]
    pass_obj_rows = [
        r for r in all_obj_rows if r["status"] == "PASS" and r["warmup"] == 0
    ]

    write_csv(out_dir / "page_bench_all.csv", page_fields, all_page_rows)
    write_csv(out_dir / "page_bench_pass.csv", page_fields, pass_page_rows)
    write_csv(out_dir / "obj_bench_all.csv", obj_fields, all_obj_rows)
    write_csv(out_dir / "obj_bench_pass.csv", obj_fields, pass_obj_rows)

    summary = {}
    for backend, cpus, _ in matrix:
        key = f"{backend}_cpus{cpus}"
        cell_pass = [
            r for r in pass_page_rows if r["backend"] == backend and r["cpus"] == cpus
        ]
        cell_warm = [
            r
            for r in all_page_rows
            if r["backend"] == backend
            and r["cpus"] == cpus
            and r["warmup"] == 1
            and r["status"] == "PASS"
        ]
        vals = [float(r["throughput_ops_s"]) for r in cell_pass]
        if vals:
            med = statistics.median(vals)
            vmin, vmax = min(vals), max(vals)
            summary[key] = {
                "valid_runs": len(vals),
                "expected_runs": EXPECTED_PAGE_RUNS,
                "mean_ops_s": round(statistics.mean(vals), 2),
                "median_ops_s": round(med, 2),
                "min_ops_s": round(vmin, 2),
                "max_ops_s": round(vmax, 2),
                "range_ops_s": round(vmax - vmin, 2),
                "spread_pct": round(((vmax - vmin) / med) * 100.0, 2) if med > 0 else 0.0,
                "measured_ops_per_run": cell_pass[0]["ops"],
                "measured_counters_sum": {
                    "alloc_ok": sum(r["alloc_ok"] for r in cell_pass),
                    "alloc_fail": sum(r["alloc_fail"] for r in cell_pass),
                    "local_hit": sum(r["local_hit"] for r in cell_pass),
                    "local_miss": sum(r["local_miss"] for r in cell_pass),
                    "steal_attempts": sum(r["steal_attempts"] for r in cell_pass),
                    "steal_success": sum(r["steal_success"] for r in cell_pass),
                },
                "warmup_counters": (
                    {
                        "ops": cell_warm[0]["ops"],
                        "local_hit": cell_warm[0]["local_hit"],
                        "local_miss": cell_warm[0]["local_miss"],
                        "steal_attempts": cell_warm[0]["steal_attempts"],
                        "steal_success": cell_warm[0]["steal_success"],
                    }
                    if cell_warm
                    else None
                ),
            }
        else:
            summary[key] = {
                "valid_runs": 0,
                "expected_runs": EXPECTED_PAGE_RUNS,
                "note": "NO_VALID_PASS_DATA",
            }

    speedup_summary = {}
    for cpus in cpus_list:
        b_med = summary.get(f"baseline_cpus{cpus}", {}).get("median_ops_s")
        p_med = summary.get(f"percpu_cpus{cpus}", {}).get("median_ops_s")
        if b_med and p_med and b_med > 0:
            ratio = p_med / b_med
            speedup_summary[f"cpus{cpus}"] = {
                "cpus": cpus,
                "baseline_median_ops_s": b_med,
                "percpu_median_ops_s": p_med,
                "speedup_percpu_vs_baseline": round(ratio, 4),
                "delta_pct": round((ratio - 1.0) * 100.0, 2),
                "status": "COMPLETE",
            }
        else:
            speedup_summary[f"cpus{cpus}"] = {
                "cpus": cpus,
                "baseline_median_ops_s": b_med,
                "percpu_median_ops_s": p_med,
                "speedup_percpu_vs_baseline": None,
                "delta_pct": None,
                "status": "INCOMPLETE_MISSING_SIDE",
            }

    missing_or_failed = [
        {
            "backend": c["backend"],
            "cpus": c["cpus"],
            "status": c["status"],
            "reason": c["reason"],
            "raw_log": c["raw_log"],
        }
        for c in all_cases
        if c["status"] != "PASS"
    ]

    manifest = {
        "issue": "#65 (W07 B03/B04)",
        "generated_at": datetime.datetime.now().astimezone().isoformat(),
        "git_sha": full_sha,
        "git_short_sha": git_state["short_sha"],
        "git_dirty": git_state["git_dirty"],
        "dirty_files": git_state["dirty_files"],
        "measured_source_sha": full_sha,
        "measured_source_clean": git_state["measured_source_clean"],
        "measured_source_dirty_files": git_state["measured_source_dirty_files"],
        "host_env": host_env,
        "gcc_version": cmd_out(["riscv64-unknown-elf-gcc", "--version"]).splitlines()[0],
        "qemu_version": cmd_out(["qemu-system-riscv64", "--version"]).splitlines()[0],
        "config": {
            "out_dir": str(out_dir.relative_to(ROOT))
            if out_dir.is_relative_to(ROOT)
            else str(out_dir),
            "backends": backends,
            "cpus_matrix": cpus_list,
            "ram_mb": 128,
            "qemu_timeout_sec": args.timeout,
            "time_unit": "riscv time CSR ticks (10 MHz on QEMU virt)",
            "clock_hz": int(CLOCK_HZ),
            "op_definition": "1 page op = 1 kalloc() + kfree() pair",
            "throughput_formula": "ops / (time_ticks / 10_000_000.0)",
            "workloads": {
                "page_batch_af": {
                    "batch_pages": DEFAULT_BATCH,
                    "iters_per_run": DEFAULT_ITERS,
                    "ops_per_worker_per_run": DEFAULT_BATCH * DEFAULT_ITERS,
                    "warmup_runs": 1,
                    "measured_runs": EXPECTED_PAGE_RUNS,
                },
                "obj_4class_5r": {
                    "classes_B": [64, 128, 256, 1280],
                    "req_sizes_B": [40, 100, 136, 1112],
                    "test_objs_per_class": [70, 35, 18, 5],
                    "warmup_rounds": 1,
                    "measured_rounds": EXPECTED_OBJ_ROUNDS,
                },
            },
            "baseline_method": "Same commit/source/slab/client/toolchain, switched via KALLOC_BASELINE=1 with make clean between cells",
            "counter_units": {
                "alloc_ok/alloc_fail/local_hit/local_miss": "kalloc() calls",
                "steal_attempts": "donor pool lock+try attempts",
                "steal_success": "successful 1-page steals (pages == successes)",
                "baseline_note": "single global lock has no local freelist -> local_hit/miss/steal = 0",
            },
        },
        "cases": all_cases,
        "missing_or_failed_cells": missing_or_failed,
        "pass_summary": summary,
        "speedup_summary": speedup_summary,
    }
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )

    print("\n=== SUMMARY (PASS DATA ONLY) ===")
    print(json.dumps(summary, indent=2))
    print("\n=== SPEEDUP (PERCPU / BASELINE MEDIAN) ===")
    print(json.dumps(speedup_summary, indent=2))

    if any(c["status"] != "PASS" for c in all_cases):
        sys.exit(1)


if __name__ == "__main__":
    main()
