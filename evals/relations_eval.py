"""
Eval for Conflict Watch relationship labels.

  python evals/relations_eval.py sample   # 200 stratified items from evals/pool.json -> evals/set.json
  python evals/relations_eval.py gold     # reference labels (Claude Opus 5.5, high effort, reads the article)
  python evals/relations_eval.py run      # keyword / Haiku / Haiku+agent predictions -> evals/predictions.json
  python evals/relations_eval.py report   # metrics -> evals/results.md

The three systems see exactly what production sees: the stored headline (the
pool comes from the public timeline API, which exposes titles, not summaries).
The gold labeller also reads the full article, so it is held to a higher
standard than the first-pass labeller.
"""
import json
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import relations  # noqa: E402

HERE = Path(__file__).parent
KEYWORD_TO_RELATION = {"conflict": "conflict", "alliance": "cooperation",
                       "diplomatic": "diplomacy", "economic": "economic"}

GOLD_SYSTEM = relations.AGENT_SYSTEM.replace(
    "You are the escalation reviewer for Flashpoint's Conflict Watch. A cheaper model was unsure how two actors relate in a news story. Decide it properly.",
    "You are producing reference labels for an evaluation of Flashpoint's Conflict Watch. Decide carefully how two actors relate in a news story.",
).replace("- pair_history: the recent labelled stories for this actor pair from our database, for context.\n", "")


def sample():
    import main  # production actor matcher
    pool = json.load(open(HERE / "pool.json"))
    # Production only AI-labels pairs whose actors both appear in the stored
    # text (here: the headline), so the eval is drawn from the same population.
    pool = [r for r in pool if {r["a"], r["b"]} <= set(main._detect_actors(r["title"]))]
    rng = random.Random(20261222)
    quota = {"conflict": 100, "diplomatic": 60, "alliance": 20, "economic": 20}
    by_type = defaultdict(list)
    for r in pool:
        by_type[r["keyword_type"]].append(r)
    items = []
    for t, n in quota.items():
        items += rng.sample(by_type[t], min(n, len(by_type[t])))
    rng.shuffle(items)
    for i, it in enumerate(items):
        it["id"] = i
        it["split"] = "dev" if i < 40 else "test"
    json.dump(items, open(HERE / "set.json", "w"), indent=1, ensure_ascii=False)
    print(len(items), "items;", Counter(i["keyword_type"] for i in items))


def gold():
    items = json.load(open(HERE / "set.json"))
    path = HERE / "gold.json"
    done = json.load(open(path)) if path.exists() else {}
    client = relations._client()
    usage = relations.Usage()
    for it in items:
        if str(it["id"]) in done:
            continue
        prompt = (f"Story URL: {it['url']}\nHeadline: {it['title']}\n\n"
                  f"Actor pair: {it['a']} - {it['b']}\n\nRead the article, then decide the relation for this pair.")
        messages = [{"role": "user", "content": prompt}]
        resp = None
        for _ in range(4):
            resp = client.messages.create(
                model=relations.GOLD_MODEL, max_tokens=16000, system=GOLD_SYSTEM,
                tools=[{"type": "web_fetch_20260318", "name": "web_fetch", "max_uses": 1,
                        "max_content_tokens": 4000}],
                output_config={"effort": "high",
                               "format": {"type": "json_schema", "schema": relations.AGENT_SCHEMA}},
                messages=messages,
                extra_headers={"anthropic-beta": "server-side-fallback-2026-07-01"},
                extra_body={"fallbacks": "default"},
            )
            usage.add(relations.GOLD_MODEL, resp.usage)
            if resp.stop_reason != "pause_turn":
                break
            messages.append({"role": "assistant", "content": resp.content})
        if resp.stop_reason != "end_turn":
            print("skip", it["id"], resp.stop_reason)
            continue
        done[str(it["id"])] = json.loads(relations._text_of(resp))
        json.dump(done, open(path, "w"), indent=1, ensure_ascii=False)
        print(it["id"], done[str(it["id"])]["relation"], f"${usage.dollars():.2f}")
    print(f"gold cost this run: ${usage.dollars():.2f}")


BUDGET_USD = 2.50  # hard stop for one run of the systems under test


def run():
    gold = json.load(open(HERE / "gold.json"))
    items = [it for it in json.load(open(HERE / "set.json")) if str(it["id"]) in gold]
    stories = [{"key": f"{it['id']}", "title": it["title"], "text": it["title"],
                "pairs": [(it["a"], it["b"])]} for it in items]
    u_label = relations.Usage()
    labels = relations.label_stories(stories, u_label)

    # pair_history for the agent: the rest of the pool (never the item itself)
    pool = json.load(open(HERE / "pool.json"))
    def history(a, b):
        s, t = sorted((a, b))
        return [{"date": r["seen_at"][:10], "label": r["keyword_type"], "headline": r["title"]}
                for r in pool if (r["a"], r["b"]) == (s, t)][:15]

    u_agent = relations.Usage()
    preds = {}
    for it, st in zip(items, stories):
        key = (st["key"], *sorted((it["a"], it["b"])))
        lab = labels.get(key)
        p = {"keyword": KEYWORD_TO_RELATION[it["keyword_type"]]}
        if lab:
            p["llm"] = lab["relation"]
            p["llm_conf"] = lab["confidence"]
            p["llm_grounded"] = lab["grounded"]
            p["escalated"] = relations.needs_escalation(lab)
            p["agent"] = lab["relation"]
            if p["escalated"] and u_label.dollars() + u_agent.dollars() < BUDGET_USD:
                story = {"key": it["url"], "title": it["title"], "text": it["title"]}
                rev = relations.review_with_agent(story, it["a"], it["b"], lab,
                                                  lambda a, b, _id=it["url"]: [h for h in history(a, b)
                                                                               if h["headline"] != it["title"]],
                                                  u_agent)
                if rev:
                    p["agent"] = rev["relation"]
                    p["agent_conf"] = rev["confidence"]
        preds[str(it["id"])] = p
    out = {"preds": preds,
           "cost": {"llm_usd": u_label.dollars(), "agent_usd": u_agent.dollars(),
                    "web_fetches": u_agent.web_fetches,
                    "tokens": {**u_label.tokens, **{f"agent:{k}": v for k, v in u_agent.tokens.items()}}}}
    json.dump(out, open(HERE / "predictions.json", "w"), indent=1)
    print(json.dumps(out["cost"], indent=1))


def _prf(gold, pred, cls):
    tp = sum(g == cls and p == cls for g, p in zip(gold, pred))
    fp = sum(g != cls and p == cls for g, p in zip(gold, pred))
    fn = sum(g == cls and p != cls for g, p in zip(gold, pred))
    prec = tp / (tp + fp) if tp + fp else 0.0
    rec = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
    return prec, rec, f1


def report():
    items = {str(i["id"]): i for i in json.load(open(HERE / "set.json"))}
    gold = json.load(open(HERE / "gold.json"))
    P = json.load(open(HERE / "predictions.json"))
    preds, cost = P["preds"], P["cost"]
    lines = []
    # Prompts were written before any eval results were seen and not tuned on
    # them afterwards, so every labelled item is reported as one held-out set.
    for split in ("all",):
        ids = [k for k in items if k in gold and "llm" in preds.get(k, {})]
        g = [gold[k]["relation"] for k in ids]
        lines.append(f"### Results on {len(ids)} real pairs\n")
        lines.append("| System | Accuracy (6 labels) | Conflict precision | Conflict recall | Conflict F1 | Wrong-actor pairs caught |")
        lines.append("|---|---|---|---|---|---|")
        n_not = sum(x == "not_involved" for x in g)
        for name in ("keyword", "llm", "agent"):
            p = [preds[k][name] for k in ids]
            acc = sum(a == b for a, b in zip(g, p)) / len(ids)
            pr, rc, f1 = _prf(g, p, "conflict")
            caught = sum(a == b == "not_involved" for a, b in zip(g, p))
            label = {"keyword": "Keywords (before)", "llm": "Haiku 5.5 labeller",
                     "agent": "Haiku 5.5 + Sonnet 5.5 escalation agent"}[name]
            lines.append(f"| {label} | {acc:.0%} | {pr:.0%} | {rc:.0%} | {f1:.2f} | {caught}/{n_not} |")
        esc = [k for k in ids if preds[k].get("escalated")]
        lines.append(f"\nEscalated to the agent: {len(esc)}/{len(ids)} ({len(esc)/len(ids):.0%}).")
        if esc:
            before = sum(preds[k]["llm"] == gold[k]["relation"] for k in esc)
            after = sum(preds[k]["agent"] == gold[k]["relation"] for k in esc)
            lines.append(f"On escalated pairs, accuracy went from {before}/{len(esc)} to {after}/{len(esc)}.")
        # calibration of the labeller's confidence
        buckets = defaultdict(list)
        for k in ids:
            c = preds[k]["llm_conf"]
            b = "0.9-1.0" if c >= 0.9 else "0.7-0.9" if c >= 0.7 else "below 0.7"
            buckets[b].append(preds[k]["llm"] == gold[k]["relation"])
        lines.append("\n| Labeller confidence | Pairs | Actually correct |\n|---|---|---|")
        for b in ("0.9-1.0", "0.7-0.9", "below 0.7"):
            if buckets[b]:
                lines.append(f"| {b} | {len(buckets[b])} | {sum(buckets[b])/len(buckets[b]):.0%} |")
        lines.append("")
    # confusion for keyword vs gold on all items
    allk = [k for k in items if k in gold and "llm" in preds.get(k, {})]
    conf = Counter((preds[k]["keyword"], gold[k]["relation"]) for k in allk)
    lines.append("### What keyword 'conflict' labels really were (all splits)\n")
    lines.append("| Reference label | Pairs |\n|---|---|")
    for (kw, gl), n in sorted(conf.items(), key=lambda x: -x[1]):
        if kw == "conflict":
            lines.append(f"| {gl} | {n} |")
    n_items = len(allk)
    lines.append(f"\n### Cost\n\nLabeller: ${cost['llm_usd']:.4f} for {n_items} pairs "
                 f"(${cost['llm_usd']/n_items*1000:.2f} per 1,000). Agent: ${cost['agent_usd']:.2f} for "
                 f"{sum(1 for k in allk if preds[k].get('escalated'))} escalations, "
                 f"{cost['web_fetches']} article fetches.")
    (HERE / "results.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    {"sample": sample, "gold": gold, "run": run, "report": report}[sys.argv[1]]()
