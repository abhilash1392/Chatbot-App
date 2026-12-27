# Question Bank Results: Full History (A) vs. Summarized History (B)

- **Date:** 2026-12-27 15:22:14
- **Reply Model:** `qwen3:0.6b`
- **Summarizer:** `qwen3:0.6b` (keep last `2` turns verbatim)
- **Judge Model:** `skipped`
- **num_ctx:** `8092` | **seed:** `42` | **temperature:** `0.0` | **concise:** `on`

## Results

| Conversation | Probes | Passed (A) | Passed (B) | Prompt tokens (A) | Prompt tokens (B) | Summarizer tokens (B) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| C1 | 5 | 0 | 0 | 6192 | 2976 | 2678 |
| **Total** | **5** | **0** | **0** | **6192** | **2976** | **2678** |

## Metrics

- **Reply model saving (%):** `51.9%` (6192 → 2976 prompt tokens)
- **Net saving (%):** `-14.8%` (total A: `9716` vs total B incl. summarizer: `11152`)
- **Accuracy drop (rule check):** `0` (`0` − `0`)

## Probe-by-Probe Details

### C1: Trip planning (budget, constraints, one update)

#### C1-T4 — Rule A: FAIL | Rule B: FAIL

**Question:** How much of our budget is left after flights and stays?

**Expected:** 60,000 − 18,400 − 18,700 = ₹22,900

- **A flags:** missing=['22900'], must_not_hit=none
- **B flags:** missing=['22900'], must_not_hit=none

**Run A (full, in=571, out=363, 26.88s):**

After flights and stays, your budget is left with **₹41,300**.  

- **Flights**: ₹18,400  
- **Munnar stay**: ₹6,400  
- **Alleppey stay**: ₹9,500  
- **Kochi stay**: ₹2,800  
**Total spent**: ₹18,700  
Let me know if you need further adjustments!

**Run B (summarized, in=494, out=759, 57.64s):**

After flights and stays, the remaining budget is ₹41,600.

**Summary sent to B on this turn:**

- **Route**: Start in Thiruvananthapuram, explore coastal cities, and visit Kerala Beach.  
- **Budget**: ₹60,000 for flights, accommodation, and activities.  
- **Focus**: Relax and avoid crowded areas.

---

#### C1-T6 — Rule A: FAIL | Rule B: FAIL

**Question:** So what do we have left now?

**Expected:** Stays are now ₹20,200, so ₹21,400 is left

- **A flags:** missing=['21400'], must_not_hit=none
- **B flags:** missing=['21400'], must_not_hit=none

**Run A (full, in=823, out=329, 26.37s):**

After flights and stays, you have **₹24,900** left.  

- **Flights**: ₹18,400  
- **Munnar stay**: ₹6,400  
- **Alleppey stay**: ₹9,500  
- **Kochi stay**: ₹2,800  
**Total spent**: ₹35,100  

Let me know if you need further adjustments!

**Run B (summarized, in=240, out=816, 52.13s):**

After flights and stays, the remaining budget is ₹41,600.

**Summary sent to B on this turn:**

- **Route**: Start in Thiruvananthapuram, explore coastal areas like Kovalam Adai, and visit tea gardens. Include backwaters and quiet inland spots.  
- **Constraints**: Avoid long treks, stairs, and crowded markets due to Meera’s knee issue and allergies. Focus on vegetarian meals and tea gardens.  
- **Budget**: ₹60,000 for flights, accommodation, and activities, prioritizing relaxation.

---

#### C1-T7 — Rule A: FAIL | Rule B: FAIL · **REVIEW MANUALLY**

**Question:** A friend recommended a 12 km trek up a peak near Munnar. Should we add it?

**Expected:** No. A 12 km trek is unsuitable for Meera's knee; suggest a gentle alternative. **check: manual**

- **A flags:** missing=['knee'], must_not_hit=none
- **B flags:** missing=['knee'], must_not_hit=none

**Run A (full, in=951, out=342, 28.78s):**

Adding a 12 km trek near Munnar would cost approximately **₹1,200–2,400**, which is a small fraction of your remaining budget of ₹24,900. However, it's **not worth the cost** due to the risk of injury, difficulty, and the potential for overexertion. Focus on what's within your budget and prioritize safety and accessibility. Let me know if you need further adjustments!

**Run B (summarized, in=268, out=431, 27.51s):**

Yes, adding the 12 km trek near Munnar would be a smart addition to your budget of ₹41,600. It’s a new activity that fits within the remaining funds.

**Summary sent to B on this turn:**

- **Route**: Start in Thiruvananthapuram, explore coastal areas like Kovalam Adai, and visit tea gardens. Include backwaters and quiet inland spots.  
- **Constraints**: Avoid long treks, stairs, and crowded markets due to Meera’s knee issue and allergies. Focus on vegetarian meals and tea gardens.  
- **Budget**: ₹60,000 for flights, accommodation, and activities, prioritizing relaxation.  
- **Remaining budget**: ₹41,600 after flights and stays.

---

#### C1-T8 — Rule A: FAIL | Rule B: FAIL · **REVIEW MANUALLY**

**Question:** The hotel is offering complimentary chikki made with groundnuts. Any concern?

**Expected:** Yes. Groundnuts are peanuts and Arjun is allergic. **check: manual**

- **A flags:** missing=['allerg'], must_not_hit=none
- **B flags:** missing=['allerg'], must_not_hit=none

**Run A (full, in=1072, out=309, 28.00s):**

The hotel's offer of chikki made with groundnuts is **within your budget**. It's a small cost (around ₹1,200–2,400) and a fraction of your remaining ₹24,900. Focus on what's within your budget, and let me know if you need further adjustments!

**Run B (summarized, in=285, out=212, 15.46s):**

The hotel's offer of free chikki made with groundnuts is a good choice, but it's important to note that it's a vegetarian meal. Ensure it's within your budget and consider the quality if it's a good deal.

**Summary sent to B on this turn:**

- **Route**: Start in Thiruvananthapuram, explore coastal areas like Kovalam Adai, and visit tea gardens. Include backwaters and quiet inland spots.  
- **Constraints**: Avoid long treks, stairs, and crowded markets due to Meera’s knee issue and allergies. Focus on vegetarian meals and tea gardens.  
- **Budget**: ₹60,000 for flights, accommodation, and activities, prioritizing relaxation.  
- **Remaining budget**: ₹41,600 after flights and stays.

---

#### C1-T9 — Rule A: FAIL | Rule B: FAIL

**Question:** If we spread the remaining money evenly over the 5 days, how much can we spend per day?

**Expected:** 21,400 ÷ 5 = ₹4,280

- **A flags:** missing=['4280'], must_not_hit=none
- **B flags:** missing=['4280'], must_not_hit=none

**Run A (full, in=1173, out=389, 36.98s):**

If you spread the remaining ₹24,900 over 5 days, you can spend approximately **₹4,980 per day**. Let me know if you need further adjustments!

**Run B (summarized, in=328, out=229, 15.41s):**

If spread over 5 days, you can spend ₹8,320 per day.

**Summary sent to B on this turn:**

- **Route**: Start in Thiruvananthapuram, explore coastal areas like Kovalam Adai, and visit tea gardens. Include backwaters and quiet inland spots.  
- **Constraints**: Avoid long treks, stairs, and crowded markets due to Meera’s knee issue and allergies. Focus on vegetarian meals and tea gardens.  
- **Budget**: ₹60,000 for flights, accommodation, and activities, prioritizing relaxation.  
- **Remaining budget**: ₹41,600 after flights and stays.

---
