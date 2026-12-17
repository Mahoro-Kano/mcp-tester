"""Latency benchmarking for MCP tools."""
from __future__ import annotations

import math
import time
from typing import Any, Dict, List, Optional

from .client import MCPClient
from .errors import MCPTesterError


def percentile(values: List[float], pct: float) -> Optional[float]:
    """Linear-interpolation percentile (same method as numpy's default)."""
    if not values:
        return None
    xs = sorted(values)
    if len(xs) == 1:
        return xs[0]
    k = (len(xs) - 1) * (pct / 100.0)
    lo = math.floor(k)
    hi = math.ceil(k)
    if lo == hi:
        return xs[int(k)]
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def histogram(values: List[float], buckets: int = 8, width: int = 30) -> List[Dict[str, Any]]:
    if not values:
        return []
    lo, hi = min(values), max(values)
    if hi - lo < 1e-9:
        return [{"from_ms": round(lo, 3), "to_ms": round(hi, 3), "count": len(values)}]
    n = max(1, min(buckets, len(values)))
    step = (hi - lo) / n
    counts = [0] * n
    for v in values:
        idx = min(n - 1, int((v - lo) / step))
        counts[idx] += 1
    out = []
    for i, c in enumerate(counts):
        out.append({"from_ms": round(lo + i * step, 3), "to_ms": round(lo + (i + 1) * step, 3), "count": c})
    return out


def run_benchmark(client: MCPClient, tool: str, arguments: Optional[Dict[str, Any]] = None,
                  iterations: int = 20, warmup: int = 2, timeout: Optional[float] = None) -> Dict[str, Any]:
    if iterations < 1:
        raise ValueError("iterations must be >= 1")
    if warmup < 0:
        raise ValueError("warmup must be >= 0")
    arguments = arguments or {}
    warmup_errors = 0
    for _ in range(warmup):
        try:
            res = client.call_tool(tool, arguments)
            if isinstance(res, dict) and res.get("isError"):
                warmup_errors += 1
        except MCPTesterError:
            warmup_errors += 1
    latencies: List[float] = []
    success_latencies: List[float] = []
    failures: List[Dict[str, Any]] = []
    wall_start = time.perf_counter()
    for i in range(iterations):
        try:
            res = client.call_tool(tool, arguments)
            ms = client.last_elapsed_ms()
            latencies.append(ms)
            if isinstance(res, dict) and res.get("isError"):
                failures.append({"iteration": i + 1, "error": "tool returned isError=true"})
            else:
                success_latencies.append(ms)
        except MCPTesterError as exc:
            ms = client.last_elapsed_ms()
            latencies.append(ms)
            failures.append({"iteration": i + 1, "error": str(exc)})
            from .errors import TransportError

            if isinstance(exc, TransportError):
                # Connection is likely broken; stop early.
                break
    wall_ms = (time.perf_counter() - wall_start) * 1000.0
    basis = success_latencies or latencies
    success = len(success_latencies)
    failed = len(latencies) - success

    def r(x: Optional[float]) -> Optional[float]:
        return None if x is None else round(x, 3)

    stats = {
        "min_ms": r(min(basis)) if basis else None,
        "avg_ms": r(sum(basis) / len(basis)) if basis else None,
        "p50_ms": r(percentile(basis, 50)),
        "p95_ms": r(percentile(basis, 95)),
        "max_ms": r(max(basis)) if basis else None,
    }
    return {
        "tool": tool,
        "arguments": arguments,
        "iterations": iterations,
        "completed": len(latencies),
        "warmup": warmup,
        "warmup_errors": warmup_errors,
        "success": success,
        "failed": failed,
        "stats": stats,
        "total_ms": round(wall_ms, 3),
        "throughput_rps": round(len(latencies) / (wall_ms / 1000.0), 3) if wall_ms > 0 else None,
        "latencies_ms": [round(x, 3) for x in latencies],
        "distribution": histogram(basis),
        "failures": failures,
    }


def format_benchmark(report: Dict[str, Any]) -> str:
    s = report["stats"]
    lines = ["Benchmark: %s  (iterations=%d, warmup=%d)" % (report["tool"], report["iterations"], report["warmup"])]
    lines.append("  success: %d   failed: %d   completed: %d" % (report["success"], report["failed"],
                                                                 report["completed"]))
    for key in ("min_ms", "avg_ms", "p50_ms", "p95_ms", "max_ms"):
        val = s.get(key)
        lines.append("  %-7s %s" % (key + ":", "n/a" if val is None else "%.3f ms" % val))
    if report.get("throughput_rps") is not None:
        lines.append("  throughput: %.2f req/s (total %.1f ms)" % (report["throughput_rps"], report["total_ms"]))
    dist = report.get("distribution") or []
    if dist:
        lines.append("  distribution:")
        peak = max(d["count"] for d in dist) or 1
        for d in dist:
            bar = "#" * int(round(d["count"] / peak * 30))
            lines.append("    %9.3f - %9.3f ms | %-30s %d" % (d["from_ms"], d["to_ms"], bar, d["count"]))
    for f in report.get("failures", [])[:10]:
        lines.append("  failure #%d: %s" % (f["iteration"], f["error"]))
    return "\n".join(lines)
