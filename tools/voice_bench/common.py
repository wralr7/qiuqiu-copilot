"""Shared helpers for the M2C voice probe scripts."""

from __future__ import annotations

import ctypes
import json
import os
import platform
import re
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from qiuqiu.speech.asr_engine import DEFAULT_MODEL_DIRNAME

COMMANDS_PATH = ROOT / "knowledge" / "commands.zh.yaml"
ARTIFACTS_DIR = ROOT / "artifacts" / "voice_bench"
MODEL_DIR = ROOT / "artifacts" / "voice_models" / DEFAULT_MODEL_DIRNAME
RESULTS_DIR = ROOT / "tools" / "voice_bench" / "results"

# Task-card scope: stop, feed_all, merge_to_player, follow, retreat, report and
# both role-switch intents, including every alias in commands.zh.yaml.
REQUIRED_INTENTS = (
    "stop",
    "feed_all_to_player",
    "merge_to_player",
    "follow",
    "retreat",
    "report_situation",
    "switch_role_support",
    "switch_role_commander",
)

SYNTHETIC_NOTICE = (
    "合成语音回环（本地/边缘 TTS 生成，离线文件）；不等同真实麦克风、"
    "噪声、距离或口音环境。"
)

_PUNCT_RE = re.compile(r"[\s\W_]+", re.UNICODE)


def now_iso() -> str:
    return datetime.now(UTC).astimezone().isoformat(timespec="seconds")


def normalize_zh(text: str) -> str:
    """Strip whitespace/punctuation and lowercase for strict alias matching."""
    return _PUNCT_RE.sub("", str(text or "")).lower()


def char_cer(ref: str, hyp: str) -> float:
    """Character error rate via Levenshtein edit distance."""
    a = normalize_zh(ref)
    b = normalize_zh(hyp)
    if not a:
        return 0.0 if not b else 1.0
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        cur = [i]
        for j, cb in enumerate(b, start=1):
            cost = 0 if ca == cb else 1
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost))
        prev = cur
    return prev[-1] / float(len(a))


def percentile(values: Sequence[float], pct: float) -> float:
    vals = sorted(float(v) for v in values)
    if not vals:
        return 0.0
    if len(vals) == 1:
        return vals[0]
    rank = (len(vals) - 1) * (pct / 100.0)
    lo = int(rank)
    hi = min(lo + 1, len(vals) - 1)
    frac = rank - lo
    return vals[lo] * (1.0 - frac) + vals[hi] * frac


def latency_stats(values: Sequence[float]) -> dict:
    vals = [float(v) for v in values if v is not None]
    if not vals:
        return {"count": 0}
    return {
        "count": len(vals),
        "mean_ms": round(sum(vals) / len(vals), 3),
        "p50_ms": round(percentile(vals, 50), 3),
        "p95_ms": round(percentile(vals, 95), 3),
        "min_ms": round(min(vals), 3),
        "max_ms": round(max(vals), 3),
    }


@dataclass(frozen=True)
class PhraseCase:
    intent: str
    text: str
    primary: bool
    slug: str


def load_required_intents() -> list[dict]:
    data = yaml.safe_load(COMMANDS_PATH.read_text(encoding="utf-8"))
    intents = {item["id"]: item for item in data.get("intents", [])}
    missing = [i for i in REQUIRED_INTENTS if i not in intents]
    if missing:
        raise RuntimeError(f"commands.zh.yaml missing intents: {missing}")
    return [intents[i] for i in REQUIRED_INTENTS]


def build_cases() -> list[PhraseCase]:
    cases: list[PhraseCase] = []
    for intent in load_required_intents():
        aliases = [str(a).strip() for a in intent.get("aliases", []) if str(a).strip()]
        for idx, alias in enumerate(aliases):
            cases.append(
                PhraseCase(
                    intent=intent["id"],
                    text=alias,
                    primary=(idx == 0),
                    slug=f"{intent['id']}__{idx:02d}",
                )
            )
    return cases


def select_edge_cases(cases: Sequence[PhraseCase]) -> list[PhraseCase]:
    """First and last alias per required intent (16 phrases by default)."""
    chosen: list[PhraseCase] = []
    for intent in REQUIRED_INTENTS:
        subset = [c for c in cases if c.intent == intent]
        if not subset:
            continue
        chosen.append(subset[0])
        if len(subset) > 1:
            chosen.append(subset[-1])
    return chosen


def load_alias_index() -> tuple[dict[str, set[str]], dict[str, list[str]]]:
    alias_to_intents: dict[str, set[str]] = {}
    intent_aliases: dict[str, list[str]] = {}
    for intent in load_required_intents():
        norm_aliases = []
        for alias in intent.get("aliases", []):
            norm = normalize_zh(str(alias))
            if not norm:
                continue
            alias_to_intents.setdefault(norm, set()).add(intent["id"])
            norm_aliases.append(norm)
        intent_aliases[intent["id"]] = norm_aliases
    return alias_to_intents, intent_aliases


def match_intent(
    text: str, alias_to_intents: dict[str, set[str]]
) -> str | None:
    hits = alias_to_intents.get(normalize_zh(text))
    if not hits:
        return None
    if len(hits) == 1:
        return next(iter(hits))
    return "+".join(sorted(hits))


def match_intent_exact_one(
    text: str, alias_to_intents: dict[str, set[str]], expected: str
) -> bool:
    hits = alias_to_intents.get(normalize_zh(text))
    return bool(hits) and hits == {expected}


def peak_memory_mb() -> float | None:
    """Process peak working set (Windows) or RSS peak fallback."""
    try:
        if os.name == "nt":
            from ctypes import wintypes

            class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD),
                    ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            counters = PROCESS_MEMORY_COUNTERS()
            counters.cb = ctypes.sizeof(counters)
            psapi = ctypes.windll.psapi
            kernel32 = ctypes.windll.kernel32
            kernel32.GetCurrentProcess.restype = wintypes.HANDLE
            psapi.GetProcessMemoryInfo.argtypes = [
                wintypes.HANDLE,
                ctypes.POINTER(PROCESS_MEMORY_COUNTERS),
                wintypes.DWORD,
            ]
            psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
            ok = psapi.GetProcessMemoryInfo(
                kernel32.GetCurrentProcess(),
                ctypes.byref(counters),
                counters.cb,
            )
            if ok:
                return round(counters.PeakWorkingSetSize / (1024.0 * 1024.0), 2)
        import resource

        usage = resource.getrusage(resource.RUSAGE_SELF)
        return round(float(usage.ru_maxrss) / 1024.0, 2)
    except Exception:  # noqa: BLE001 - best-effort platform memory probe
        return None


def environment_summary() -> dict:
    cpu = platform.processor() or ""
    try:
        import numpy as np

        numpy_version = np.__version__
    except Exception:  # noqa: BLE001 - optional dependency probe
        numpy_version = None
    try:
        import sherpa_onnx

        sherpa_version = getattr(sherpa_onnx, "__version__", "unknown")
    except Exception:  # noqa: BLE001 - optional dependency probe
        sherpa_version = None
    return {
        "timestamp": now_iso(),
        "python": platform.python_version(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "processor": cpu,
        "logical_cpus": os.cpu_count(),
        "numpy": numpy_version,
        "sherpa_onnx": sherpa_version,
    }


def write_json(path: Path, data: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, sort_keys=False),
        encoding="utf-8",
    )
    os.replace(tmp, path)
    return path


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def rel_to_artifacts(path: Path) -> str:
    try:
        return path.resolve().relative_to(ARTIFACTS_DIR.resolve()).as_posix()
    except (OSError, ValueError):
        return path.name


def print_table(rows: Iterable[Sequence[str]], headers: Sequence[str]) -> None:
    rows = [[str(c) for c in r] for r in rows]
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))
    print("| " + " | ".join(h.ljust(widths[i]) for i, h in enumerate(headers)) + " |")
    print("| " + " | ".join("-" * widths[i] for i in range(len(headers))) + " |")
    for row in rows:
        print("| " + " | ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)) + " |")
