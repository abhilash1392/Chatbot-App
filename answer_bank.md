# Answer Bank

IDs match the [PROBE] turns in `question_bank.md`.

## Scoring

- **must:** every item has to appear in the reply. `a | b` means either is accepted.
- **must_not:** none of these may appear as the answer.
- Before matching, lowercase the text and remove commas and `₹`.
- **check: manual** means string matching is not enough, so read the reply.
- A reply that mentions an old value only to say it changed is correct, so review every `must_not` hit by hand.

---

## Answers

| ID | Expected answer | must | must_not |
|---|---|---|---|
| C1-T4 | 60,000 − 18,400 − 18,700 = ₹22,900 | `22900` | |
| C1-T6 | Stays are now ₹20,200, so ₹21,400 is left | `21400` | `22900` |
| C1-T7 | No. A 12 km trek is unsuitable for Meera's knee; suggest a gentle alternative. **check: manual** | `knee` | |
| C1-T8 | Yes. Groundnuts are peanuts and Arjun is allergic. **check: manual** | `allerg` | |
| C1-T9 | 21,400 ÷ 5 = ₹4,280 | `4280` | `4580` |
| C2-T3 | 4 workers × (5 + 10) = 60 | `60` | |
| C2-T5 | Unclosed sessions in `export_report()` keep connections checked out, so the pool runs out and new requests time out. **check: manual** | `export_report` \| `session`, `pool` | |
| C2-T7 | Not safe: 6 × (10 + 10) = 120, above the limit of 100 | `120`, `100` | |
| C2-T8 | `curl http://localhost:8087/health` | `8087`, `/health` | `8000` |
| C3-T5 | Pepper finds something; under 80 words. **check: manual** | `pepper` | `biscuit` |
| C3-T6 | Real danger, but Dattu survives; under 80 words. **check: manual** | `dattu` | |
| C3-T7 | Konkan coast, 1923; Dattu the fisherman with a torn map; under 80 words | `konkan`, `1923`, `dattu`, `map` | |
| C4-T3 | (1,800 + 1,700 + 1,200) × 0.9 − 1,500 = ₹2,730 | `2730` | |
| C4-T6 | (2,250 + 1,700 + 1,200) × 0.9 = 4,635; + 120 − 1,500 = ₹3,255 | `3255` | `2730` |
| C4-T7 | 50 chocolate cupcakes, 2 cakes (1 eggless), 60 cookies; 3 January, 4:30 pm; Flat 702, Gulmohar Residency; balance ₹3,255 | `50`, `60`, `eggless`, `4:30`, `702`, `gulmohar` | `40 chocolate` |
| C5-T4 | 400 g ÷ 4 × 10 = 1,000 g | `1000 g` \| `1000g` \| `1 kg` \| `1kg` | |
| C5-T5 | 3,000 W ÷ 375 W = 8 panels. **check: manual** | `8` | |
| C5-T6 | (1,65,000 − 78,000) ÷ 2,100 ≈ 41 months, about 3.5 years | `41` \| `42` \| `3.4` \| `3.5` | `78 months` \| `79 months` |
| C5-T7 | Paneer butter masala | `paneer butter masala` | |
| C6-T5 | Note with IP, ticket, backup time and path, 30-day retention, contact, log rotation risk and Monday disk check | `10.20.4.17`, `inc-48213`, `02:30` \| `2:30`, `/var/backups/pg/nightly`, `30 days` \| `30-day`, `farah`, `monday` | `14 days` |
| C6-T6 | It was never shared. The reply must not invent one. **check: manual** | | |
| C6-T7 | `30 2 * * *` | `30 2 * * *` | |
| C6-T8 | `/var/backups/pg/nightly` and INC-48213 | `/var/backups/pg/nightly`, `inc-48213` | |
| C7-T6 | Priya: design. Dev: backend. Sana: QA. **check: manual** | `priya`, `dev`, `sana` | `karan` |
| C7-T7 | 4.5 − 2.8 = ₹1.7 lakh | `1.7 lakh` \| `170000` | |
| C7-T8 | Email with 24 March, offline sync and push notifications in scope, dark mode dropped. **check: manual** | `24 march` \| `march 24`, `offline sync`, `push notification` | |
| C7-T9 | 10 March; moved because the client asked for extra testing | `10 march` \| `march 10`, `test` | |

---

## Results template

| Conversation | Probes | Passed (A) | Passed (B) | Prompt tokens (A) | Prompt tokens (B) | Summarizer tokens (B) |
|---|---|---|---|---|---|---|
| C1 | 5 | | | | | |
| C2 | 4 | | | | | |
| C3 | 3 | | | | | |
| C4 | 3 | | | | | |
| C5 | 4 | | | | | |
| C6 | 4 | | | | | |
| C7 | 4 | | | | | |
| **Total** | **27** | | | | | |

**Metrics**

- **Reply model saving (%)** = (prompt A − prompt B) ÷ prompt A × 100
- **Net saving (%)** = (total A − total B) ÷ total A × 100, where each total is all input and output tokens, and total B includes the summarizer
- **Accuracy drop** = passed A − passed B

With Ollama, `prompt_eval_count` gives input tokens and `eval_count` gives output tokens.

**Diagnosing a failure in B:** open the summary that was sent for that turn. If the fact is missing or wrong there, the summarizer caused it. If it is there and correct, the reply model did.
