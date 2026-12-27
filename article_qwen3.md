# Hybrid Context Compaction: `gemma4:latest` + `gemma3:1b` vs. `qwen3:0.6b` (with Judge Audit)

Two runs of the same 20-question chained benchmark (4 subjects × 5 dependent turns, reset per subject, `keep_recent=2`, concise mode `on`, judged by `qwen3.5:latest`, CPU-only i7-8650U / 16 GB DDR3).

## Run-to-Run Comparison

| Metric | Run 1 (`gemma4:latest` + `gemma3:1b`) | Run 2 (`qwen3:0.6b` + `qwen3:0.6b`) |
| --- | ---: | ---: |
| `num_ctx` | Ollama default | `4096` |
| Score (Full vs. Summarized) | 142/190 vs. 137/190 (7.47 vs. 7.21 avg; Q8 unparsed) | 110/200 vs. 97/200 (5.50 vs. 4.85 avg) |
| Compaction delta (Full − Summarized) | +0.26 avg pts | +0.65 avg pts |
| Fluid Mechanics | 15/50 vs. 12/50 | 37/50 vs. 33/50 |
| Thermodynamics | 35/50 vs. 34/50 | 34/50 vs. 25/50 |
| Philosophy | 43/50 vs. 41/50 | 16/50 vs. 10/50 |
| Psychology | 49/50 vs. 50/50 | 23/50 vs. 29/50 |
| Avg context sent (chars) | 1,184 vs. 1,033 (−12.7%) | 968 vs. 858 (−11.3%) |
| Avg output length (chars) | 430 vs. 401 | 246 vs. 221 |
| Chat generation time (s) | 1,547.27 vs. 2,032.44 | 731.06 vs. 803.97 |
| Summary overhead time (s) | 163.37 | 71.66 |
| Total wall time (s) | 1,547.27 vs. 2,195.81 (+41.9%) | 731.06 vs. 875.63 (+19.8%) |

## Why Results Changed Between Runs

1. **Model capacity split by task type.**
   `qwen3:0.6b` outperformed `gemma4:latest` on Fluid Mechanics (37/50 vs. 15/50) because `gemma4` skipped intermediate steps under concise mode and emitted `ΔP = 1000 Pa` on Q2, which cascaded through Q3–Q5. On factual/conceptual chains, `gemma4:latest` dominated: Philosophy (43/50 vs. 16/50) and Psychology (49/50 vs. 23/50).

2. **Compaction penalty widened (+0.26 → +0.65 avg pts).**
   Using `qwen3:0.6b` as both reply model and summarizer did not eliminate errors—it locked them in. On Thermodynamics (34/50 vs. 25/50), the model reported entropy in `J` instead of `J/K` on Q8, the summarizer wrote `Entropy change of the gas: 3458 J` as a fact, and Q10 collapsed from `10/10` (full) to `0/10` (summarized). On Philosophy, it invented a "paradox of originality" in Q11, carried it through the summary, and produced an "originality-based theory of punishment" in Q15.

3. **Wall time fell 60%, but concurrent residency still caused spikes.**
   Switching from two larger models to single-model `qwen3:0.6b` with `num_ctx=4096` cut total summarized wall time from 2,195.81s to 875.63s and summary overhead from 163.37s to 71.66s. However, chat generation alone (excluding summary time) still slowed down in both runs:
   - Run 1: `1,547.27s → 2,032.44s` (+485.2s), including a single-turn spike on Q14 (`924.28s` vs. `44.19s`).
   - Run 2: `731.06s → 803.97s` (+72.9s), with spikes on Q3 (`155.89s` vs. `75.48s`) and Q6 (`177.17s` vs. `62.15s`).

   On 16 GB DDR3 CPU memory, concurrent model weights, KV caches, and reloading the `qwen3.5:latest` judge create memory-bandwidth contention and paging. An 11–13% prompt reduction does not offset that cost on 5-turn chats.

## Judge Reliability Problems (`qwen3.5:latest`)

The reported score deltas are noisy because the judge itself introduces systematic grading errors:

- **Arbitrary rounding penalties (Run 2 Q7, Run 1 Q10):** `2 × 8.314 × 300 × ln(2) = 3457.76 J`. On Run 2 Q7, `3457 J` received `9/10` while `3458 J` received `10/10` (0.03% difference). On Run 1 Q10, `3467.7 J` beat `3470 J` (`10/10` vs. `9/10`).
- **Inverted sign check (Run 1 Q9):** The answer key specifies surroundings `−11.53 J/K`. Answer A wrote `+11.56 J/K` (wrong sign) and received `10/10`; Answer B wrote `−11.56 J/K` (correct sign) and received `5/10`.
- **Magnitude blindness (Run 2 Q5):** Against a key of `156,800`, Answer A (`1.6e7`, 102× off) beat Answer B (`1.066e7`, 68× off), `5/10` vs. `2/10`, with the judge asserting the key implied `~1.57e7`.
- **False formula credit (Run 2 Q3):** Answer A computed `-30,000 / (13,600 × 9.81)` without subtracting water density, yet the judge praised it for using `Δρ = ρ_Hg − ρ_water`.
- **Hallucinated rationale (Run 1 Q20):** Awarded `10/10` claiming Answer B explicitly mentioned `"varied contexts"` and `"spaced over time"`, neither of which appears in the reply.
- **Format failure (Run 1 Q8):** Unparseable JSON dropped the question entirely (`190` max score instead of `200`).

## Conclusion

With 5-turn resets, compaction loses slightly on quality (−0.26 to −0.65 avg pts), saves only 11–13% of prompt characters, and runs slower due to CPU memory/swap overhead. Until numerical/unit checks are deterministic and judge calls are decoupled from reply/summary runs (`--skip-judge` followed by a single `--judge-only` pass), LLM-as-a-judge deltas below ~1.0 pt should not be treated as signal.
