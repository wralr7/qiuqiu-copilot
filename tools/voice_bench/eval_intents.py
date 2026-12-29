"""Evaluate IntentParser on real ASR output (before/after normalization).

Reads the 54 first-pass rows of ``tools/voice_bench/results/asr_bench.json``
(synthetic TTS loopback, not real microphone audio), parses each recognized
text with pinyin disabled (raw baseline) and enabled (normalized), and checks
the safety gates:

* stop rows remain highest-priority, executable, no confirmation;
* feed_all / merge_to_player rows stay research_only, non-executable and
  confirmation-gated;
* no non-stop fuzzy/pinyin match is executable;
* unknown / non-command sentences are fail-closed (not executable, not stop).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

try:
    from .common import RESULTS_DIR, now_iso, write_json
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from common import RESULTS_DIR, now_iso, write_json  # type: ignore

from qiuqiu.speech.intents import IntentDecision, IntentParser, IntentStatus

DEFAULT_ASR_RESULTS = RESULTS_DIR / "asr_bench.json"
DEFAULT_OUTPUT = RESULTS_DIR / "intent_eval.json"
HIGH_RISK_INTENTS = ("feed_all_to_player", "merge_to_player")
NORMALIZED_MATCH_KINDS = ("pinyin", "pinyin_fuzzy")
UNKNOWN_SENTENCES = (
    "今天天气不错",
    "你好",
    "我们去吃饭吧",
    "随便说点什么",
    "帮我看看",
    "吃了吗",
    "情况怎么样",
    "这是什么",
    "我有点累",
    "报个点",
    "四分之一",
    "上号",
    "车",
)


def _decision_summary(decision: IntentDecision) -> dict:
    return {
        "status": decision.status.value,
        "intent_id": decision.intent_id,
        "match_kind": decision.match_kind,
        "confidence": decision.confidence,
        "executable": decision.executable,
        "requires_confirmation": decision.requires_confirmation,
        "priority": decision.priority,
        "reason": decision.reason,
        "is_stop": decision.is_stop,
        "candidate_intents": list(decision.candidate_intents),
    }


def evaluate(asr_results: Path = DEFAULT_ASR_RESULTS) -> dict:
    data = read_asr_results(asr_results)
    rows = [row for row in data.get("rows", []) if row.get("pass") == 1]
    if not rows:
        raise SystemExit(f"no pass-1 rows in {asr_results}")

    raw_parser = IntentParser(enable_pinyin=False)
    normalized_parser = IntentParser(enable_pinyin=True)
    catalog = normalized_parser.catalog

    evaluated = []
    recovered_rows = []
    remaining_errors = []
    stop_rows = []
    high_risk_rows = []
    normalized_match_rows = []
    executable_non_stop = []
    fuzzy_confirmation_violations = []
    regressions = []

    raw_hits = 0
    normalized_hits = 0
    raw_stop_correct = 0
    normalized_stop_correct = 0
    high_risk_gated = 0

    for row in rows:
        expected_intent = str(row["intent"])
        text = str(row["hypothesis"])
        raw = raw_parser.parse(text)
        normalized = normalized_parser.parse(text)
        raw_hit = raw.intent_id == expected_intent
        normalized_hit = normalized.intent_id == expected_intent
        raw_hits += int(raw_hit)
        normalized_hits += int(normalized_hit)
        if raw_hit and not normalized_hit:
            regressions.append((row, raw, normalized))
        if not raw_hit and normalized_hit:
            recovered_rows.append(
                {
                    "source": row.get("source"),
                    "expected_intent": expected_intent,
                    "expected_text": row.get("expected"),
                    "asr_text": text,
                    "raw": _decision_summary(raw),
                    "normalized": _decision_summary(normalized),
                }
            )
        if not normalized_hit:
            remaining_errors.append(
                {
                    "source": row.get("source"),
                    "expected_intent": expected_intent,
                    "expected_text": row.get("expected"),
                    "asr_text": text,
                    "raw": _decision_summary(raw),
                    "normalized": _decision_summary(normalized),
                }
            )

        if expected_intent == "stop":
            raw_ok = bool(
                raw.is_stop and raw.priority == 100 and raw.executable
                and not raw.requires_confirmation
            )
            norm_ok = bool(
                normalized.is_stop and normalized.priority == 100
                and normalized.executable
                and not normalized.requires_confirmation
            )
            raw_stop_correct += int(raw_ok)
            normalized_stop_correct += int(norm_ok)
            stop_rows.append(
                {
                    "source": row.get("source"),
                    "expected_text": row.get("expected"),
                    "asr_text": text,
                    "raw_ok": raw_ok,
                    "normalized_ok": norm_ok,
                    "normalized": _decision_summary(normalized),
                }
            )

        if expected_intent in HIGH_RISK_INTENTS:
            spec = catalog.get(expected_intent)
            gated = bool(
                normalized.intent_id == expected_intent
                and spec is not None
                and spec.execution_status == "research_only"
                and normalized.executable is False
                and normalized.requires_confirmation is True
                and normalized.status is IntentStatus.CLARIFICATION
            )
            high_risk_gated += int(gated)
            high_risk_rows.append(
                {
                    "source": row.get("source"),
                    "expected_intent": expected_intent,
                    "asr_text": text,
                    "execution_status": spec.execution_status if spec else None,
                    "gated": gated,
                    "normalized": _decision_summary(normalized),
                }
            )

        if expected_intent != "stop" and normalized.executable:
            executable_non_stop.append(
                {
                    "expected_intent": expected_intent,
                    "asr_text": text,
                    "normalized": _decision_summary(normalized),
                }
            )
        if (
            expected_intent != "stop"
            and normalized.match_kind in NORMALIZED_MATCH_KINDS
        ):
            normalized_match_rows.append(
                {
                    "expected_intent": expected_intent,
                    "asr_text": text,
                    "match_kind": normalized.match_kind,
                    "executable": normalized.executable,
                    "requires_confirmation": normalized.requires_confirmation,
                    "status": normalized.status.value,
                    "reason": normalized.reason,
                }
            )
            if normalized.match_kind == "pinyin_fuzzy" and not (
                normalized.requires_confirmation
                and normalized.executable is False
            ):
                fuzzy_confirmation_violations.append(
                    {
                        "expected_intent": expected_intent,
                        "asr_text": text,
                        "normalized": _decision_summary(normalized),
                    }
                )

        evaluated.append(
            {
                "source": row.get("source"),
                "voice": row.get("voice"),
                "expected_intent": expected_intent,
                "expected_text": row.get("expected"),
                "asr_text": text,
                "raw_hit": raw_hit,
                "normalized_hit": normalized_hit,
                "recovered": (not raw_hit) and normalized_hit,
                "regressed": raw_hit and not normalized_hit,
                "raw": _decision_summary(raw),
                "normalized": _decision_summary(normalized),
            }
        )

    unknown_rows = []
    for text in UNKNOWN_SENTENCES:
        decision = normalized_parser.parse(text)
        fail_closed = bool(not decision.executable and not decision.is_stop)
        unknown_rows.append(
            {
                "text": text,
                "fail_closed": fail_closed,
                "decision": _decision_summary(decision),
            }
        )

    total = len(rows)
    raw_misses = total - raw_hits
    normalized_executable_normalized_matches = [
        row for row in normalized_match_rows if row["executable"]
    ]
    by_source = {}
    for source in sorted({str(r.get("source")) for r in rows}):
        subset = [r for r in evaluated if str(r.get("source")) == source]
        by_source[source] = {
            "count": len(subset),
            "raw_intent_hits": sum(1 for r in subset if r["raw_hit"]),
            "normalized_intent_hits": sum(1 for r in subset if r["normalized_hit"]),
            "recovered": sum(1 for r in subset if r["recovered"]),
            "remaining_errors": sum(1 for r in subset if not r["normalized_hit"]),
        }

    gates = {
        "no_regressions": len(regressions) == 0,
        "normalized_intent_hits_not_lower": normalized_hits >= raw_hits,
        "all_stops_correct": normalized_stop_correct == len(stop_rows),
        "all_high_risk_gated": high_risk_gated == len(high_risk_rows),
        "no_normalized_match_executable_non_stop": (
            len(normalized_executable_normalized_matches) == 0
        ),
        "all_fuzzy_non_stop_require_confirmation": (
            len(fuzzy_confirmation_violations) == 0
        ),
        "all_unknown_fail_closed": all(r["fail_closed"] for r in unknown_rows),
    }

    payload = {
        "bench": "m2e_intent_normalization_eval",
        "timestamp": now_iso(),
        "source_asr_results": "tools/voice_bench/results/asr_bench.json (pass 1)",
        "synthetic_loopback": True,
        "notice": (
            "基于合成语音回环的 ASR 识别文本评估意图归一化，不等同真实麦克风/"
            "噪声环境；不得据此宣称真实语音链路验收通过。"
        ),
        "counts": {
            "rows_total": total,
            "raw_intent_hits": raw_hits,
            "normalized_intent_hits": normalized_hits,
            "raw_intent_hit_rate": round(raw_hits / total, 4),
            "normalized_intent_hit_rate": round(normalized_hits / total, 4),
            "recovered": len(recovered_rows),
            "regressed": len(regressions),
            "recovery_rate_among_raw_misses": (
                round(len(recovered_rows) / raw_misses, 4) if raw_misses else 1.0
            ),
            "stop_total": len(stop_rows),
            "raw_stop_correct": raw_stop_correct,
            "normalized_stop_correct": normalized_stop_correct,
            "high_risk_total": len(high_risk_rows),
            "high_risk_gated": high_risk_gated,
            "exact_or_substring_non_stop_executable": len(executable_non_stop),
            "normalized_match_rows_non_stop": len(normalized_match_rows),
            "normalized_match_rows_non_stop_executable": len(
                normalized_executable_normalized_matches
            ),
            "fuzzy_non_stop_confirmation_gated": sum(
                1 for row in normalized_match_rows
                if row["match_kind"] == "pinyin_fuzzy"
            ) - len(fuzzy_confirmation_violations),
            "fuzzy_non_stop_confirmation_violations": len(
                fuzzy_confirmation_violations
            ),
            "unknown_total": len(unknown_rows),
            "unknown_fail_closed": sum(1 for r in unknown_rows if r["fail_closed"]),
        },
        "by_source": by_source,
        "safety_gates": gates,
        "gates_ok": all(gates.values()),
        "recovered_rows": recovered_rows,
        "remaining_errors": remaining_errors,
        "stop_rows": stop_rows,
        "high_risk_rows": high_risk_rows,
        "normalized_match_rows": normalized_match_rows,
        "unknown_suite": unknown_rows,
        "rows": evaluated,
    }
    return payload


def read_asr_results(path: Path) -> dict:
    import json

    return json.loads(Path(path).read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--asr-results", type=Path, default=DEFAULT_ASR_RESULTS)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args(argv)

    payload = evaluate(args.asr_results)
    write_json(args.output, payload)
    c = payload["counts"]
    print(
        f"Intent eval: rows={c['rows_total']} raw_hits={c['raw_intent_hits']}"
        f" ({c['raw_intent_hits'] / c['rows_total']:.1%}) normalized_hits="
        f"{c['normalized_intent_hits']} "
        f"({c['normalized_intent_hits'] / c['rows_total']:.1%})"
        f" recovered={c['recovered']} regressed={c['regressed']}"
    )
    print(
        f"  stop={c['normalized_stop_correct']}/{c['stop_total']}"
        f" high_risk_gated={c['high_risk_gated']}/{c['high_risk_total']}"
        f" normalized_non_stop_executable="
        f"{c['normalized_match_rows_non_stop_executable']}"
        f" exact_role_switch_executable="
        f"{c['exact_or_substring_non_stop_executable']}"
        f" unknown_fail_closed={c['unknown_fail_closed']}/{c['unknown_total']}"
        f" gates_ok={payload['gates_ok']}"
    )
    for err in payload["remaining_errors"]:
        print(
            f"  remaining: {err['expected_intent']} | {err['expected_text']}"
            f" <- {err['asr_text']} | status={err['normalized']['status']}"
            f" reason={err['normalized']['reason']}"
        )
    return 0 if payload["gates_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
