### Results on 76 real pairs

| System | Accuracy (6 labels) | Conflict precision | Conflict recall | Conflict F1 | Wrong-actor pairs caught |
|---|---|---|---|---|---|
| Keywords (before) | 42% | 50% | 79% | 0.61 | 0/3 |
| Haiku 5.5 labeller | 76% | 71% | 83% | 0.77 | 1/3 |
| Haiku 5.5 + Sonnet 5.5 escalation agent | 86% | 77% | 100% | 0.87 | 1/3 |

Escalated to the agent: 38/76 (50%).
On escalated pairs, accuracy went from 27/38 to 34/38.

| Labeller confidence | Pairs | Actually correct |
|---|---|---|
| 0.9-1.0 | 11 | 100% |
| 0.7-0.9 | 27 | 74% |
| below 0.7 | 38 | 71% |

### What keyword 'conflict' labels really were (all splits)

| Reference label | Pairs |
|---|---|
| conflict | 19 |
| co_mention | 10 |
| diplomacy | 6 |
| cooperation | 2 |
| not_involved | 1 |

### Cost

Labeller: $0.0038 for 76 pairs ($0.05 per 1,000). Agent: $1.47 for 38 escalations, 35 article fetches.
