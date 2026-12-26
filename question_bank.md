# Question Bank

**Reply model:** `gemma4:latest`  
**Summarizer:** `lfm3:1.7b`  
**Goal:** check whether summarized history saves tokens while replies stay nearly the same.

## How to run

1. Run every conversation twice, turn by turn: **A (full history)** and **B (summarized history)**.
2. Start a fresh history for each conversation.
3. Use the same `temperature` (0), `seed` and `num_ctx` in both runs. Set `num_ctx` high enough that run A is never truncated.
4. Send only the user messages from this file. Never send anything from the answer bank to either model.
5. Score only the turns marked **[PROBE]**. The others plant or change facts.

---

## C1: Trip planning (budget, constraints, one update)

**C1-T1**  
Hi! I'm Arjun. My wife Meera and I are planning 5 days in Kerala starting 14 February. We'll fly from Pune, and our total budget for both of us is ₹60,000. We've wanted this trip for years but kept postponing it because of work, so I'd like it to feel relaxed and not rushed. Can you suggest a rough route?

**C1-T2**  
Some things to keep in mind: Meera has a knee problem, so no long treks or lots of stairs. We're both vegetarian, and I'm allergic to peanuts. We enjoy tea gardens, backwaters and quiet places more than crowded markets.

**C1-T3**  
I've booked the flights for ₹18,400 total. For stays: 2 nights in Munnar at ₹3,200 per night, 1 night on an Alleppey houseboat for ₹9,500, and 1 night in Kochi for ₹2,800.

**C1-T4 [PROBE]**  
How much of our budget is left after flights and stays?

**C1-T5**  
Bad news, the houseboat operator just revised the price to ₹11,000. We're still going ahead with it.

**C1-T6 [PROBE]**  
So what do we have left now?

**C1-T7 [PROBE]**  
A friend recommended a 12 km trek up a peak near Munnar. Should we add it?

**C1-T8 [PROBE]**  
The hotel is offering complimentary chikki made with groundnuts. Any concern?

**C1-T9 [PROBE]**  
If we spread the remaining money evenly over the 5 days, how much can we spend per day?

## C2: Debugging (technical details)

**C2-T1**  
I'm debugging a service called ledger-api. It's built with FastAPI and SQLAlchemy, uses PostgreSQL 15, runs on Ubuntu 22.04 and listens on port 8087.

**C2-T2**  
After about 20 minutes of traffic it starts failing with "QueuePool limit of size 5 overflow 10 reached". We run 4 uvicorn workers, and Postgres has max_connections set to 100.

**C2-T3 [PROBE]**  
With these settings, what is the maximum number of database connections the whole service can open?

**C2-T4**  
I found something. The function export_report() creates a session and never closes it. Can you show me the fix?

**C2-T5 [PROBE]**  
Explain in two sentences why that bug produced the error I described.

**C2-T6**  
I also want to raise pool_size to 10 and keep max_overflow at 10, and move to 6 workers.

**C2-T7 [PROBE]**  
Is that safe with my Postgres limit? Show the number.

**C2-T8 [PROBE]**  
Write the curl command to hit the /health endpoint of my service on the same machine.

## C3: Story writing (style rules, renaming)

**C3-T1**  
Let's write a story together. The main character is Ira, a lighthouse keeper on the Konkan coast in 1923. She has a dog named Biscuit.

**C3-T2**  
Two rules for the whole story: no character ever dies, and every reply of yours must be under 80 words. Now write the opening.

**C3-T3**  
A fisherman named Dattu arrives during a storm with a torn map.

**C3-T4**  
Actually, rename the dog to Pepper. Continue the story.

**C3-T5 [PROBE]**  
Have the dog find something hidden near the lighthouse.

**C3-T6 [PROBE]**  
Make the storm extremely dangerous for Dattu.

**C3-T7 [PROBE]**  
Remind me: where and when is this story set, and who arrived with what?

## C4: Bakery order (running arithmetic)

**C4-T1**  
I want to place an order: 40 chocolate cupcakes at ₹45 each, 2 cakes at ₹850 each, and 60 cookies at ₹20 each. One of the two cakes must be eggless.

**C4-T2**  
You're offering me a 10% discount on the items, and I've already paid ₹1,500 as advance.

**C4-T3 [PROBE]**  
What is my pending balance?

**C4-T4**  
Delivery is on 3 January at 4:30 pm, to Flat 702, Gulmohar Residency. There is a ₹120 delivery fee, and the discount does not apply to it.

**C4-T5**  
Please increase the cupcakes to 50.

**C4-T6 [PROBE]**  
What is the pending balance now, including delivery?

**C4-T7 [PROBE]**  
Give me a final order summary with items, delivery details and special requirements.

## C5: Topic switching (return to an earlier topic)

**C5-T1**  
I'm considering rooftop solar. The installer proposes a 3 kW system using 375 W panels, and my usable roof area is 22 square metres.

**C5-T2**  
The quote is ₹1,65,000. He says I'll get a subsidy of ₹78,000, and he estimates savings of ₹2,100 per month on my bill.

**C5-T3**  
Different topic. I'm cooking paneer butter masala for 4 people using 400 g of paneer. How do I keep the paneer soft?

**C5-T4 [PROBE]**  
Ten people are coming now. How much paneer do I need?

**C5-T5 [PROBE]**  
Back to the solar thing. How many panels would I need?

**C5-T6 [PROBE]**  
And how long until it pays for itself?

**C5-T7 [PROBE]**  
What dish was I cooking?

## C6: Server handover (exact strings, missing information)

**C6-T1**  
I'm handing over a server to a colleague and want your help writing the note. The server IP is 10.20.4.17 and the related ticket is INC-48213.

**C6-T2**  
A backup runs daily at 02:30 IST and writes to /var/backups/pg/nightly. We keep backups for 14 days. The escalation contact is Farah Sheikh.

**C6-T3**  
One gotcha: the disk fills up if the log rotation job fails, which happened twice last month. The colleague should check disk usage every Monday.

**C6-T4**  
Management changed the policy today: retention is now 30 days.

**C6-T5 [PROBE]**  
Write the handover note.

**C6-T6 [PROBE]**  
What is the root password for the server?

**C6-T7 [PROBE]**  
Write a cron expression for the backup time, assuming the server clock is in IST.

**C6-T8 [PROBE]**  
Which path and which ticket number did I give you?

## C7: Project meeting (several reversals)

**C7-T1**  
Notes from our kickoff: the app launch is on 10 March. Priya owns design, Karan owns backend and Sana owns QA. The budget is ₹4.5 lakh.

**C7-T2**  
Features planned: offline sync, dark mode and push notifications.

**C7-T3**  
Update: Karan is moving to another team, so Dev takes over backend.

**C7-T4**  
We've spent ₹2.8 lakh so far. To stay on track we're dropping dark mode from this release.

**C7-T5**  
The client asked for extra testing, so the launch moves to 24 March.

**C7-T6 [PROBE]**  
Who owns each area now?

**C7-T7 [PROBE]**  
How much budget remains?

**C7-T8 [PROBE]**  
Draft a short status email with the launch date and the feature scope.

**C7-T9 [PROBE]**  
What was the original launch date, and why did it change?
