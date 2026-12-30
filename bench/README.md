# Benchmarks

Four tests: what is still known in a new session (ours), the same next to other memories, bugs whose answer was decided earlier
(sde-bench), and facts that change over time (MemConflict).

## What is still known in a new session

[`memory_test.py`](memory_test.py) runs it, the cases are in
[`memory_test_cases.json`](memory_test_cases.json), every answer of the published run in
[`results/memory_test.json`](results/memory_test.json). It needs Claude Code and nothing else.

```bash
python3 memory_test.py run                # all 114 cases, about 14 minutes at -j 5
python3 memory_test.py run --only changed # one kind
```

- **The same words for everybody.** The messages are typed into real Claude Code sessions with its
  own memory on. Quipu then learns from the transcripts of those sessions. Its background jobs are
  off, so the daily check of changed facts is not part of the result.
- **The same clean folder.** What Claude wrote into the project while it was told all this is
  removed before the question, because a README is not a memory. While Quipu answers, Claude's own
  memory is off, so the two never help each other. In normal use they do.
- **No approvals.** Quipu's `mem` command needs your permission the first time, and in this test nobody
  gives it. What Quipu knows has to arrive by itself.
- **The check is code.** `want` must be in the answer, `never` must not, and "I don't know" is wrong
  whatever else is in the line.
- **Open and sealed.** Cases with `"open": true` may be used while building. The published run used
  the 36 whose number is 5, 6 or 7, sealed at the time: written before the run and run on a frozen
  version. They have been read for faults since, and so have the 30
  numbered 8, 9 and 10, written later for a comparison. All 114 are open now, and the next
  measured version gets new sealed ones.

- **MemPalace next to it.** Set `MEMPALACE` to a folder with `bin/mempalace` and `bin/mempalace-mcp`
  (small wrappers that start the real programs with `$MP_HOME` as their home), `plug` (its Claude Code
  plugin) and `home0` (a new, empty palace). Every case gets its own copy of `home0`. Its search
  tools are approved beforehand, because nobody is there to approve them.

## Next to other memories

30 cases (numbers 8, 9 and 10), three rounds, 28 December 2026. Every answer:
[`results/memory_comparison.json`](results/memory_comparison.json), `first` for one small memory per case and
`one_memory` for all 43 conversations of a round together. The scripts are in [`rivals/`](rivals/), as they ran
on our machine: they show what was done and need their folders changed to run on yours.

- **The same conversations for all.** They were held once in real Claude Code sessions, and every tool
  read those transcripts through its own way in.
- **MemPalace 3.12.1:** `mine` with its default local search model, its plugin and search tools on.
- **claude-mem 18.0.1:** its hooks and worker, one conversation after the other, in a sandbox without
  internet. Its model calls were answered by `claude -p` with Haiku. 3 of 129 conversations of the second test got no summary.
  One of its answers held the right number but began with "I don't know", which our check counts as wrong.
- **Hindsight 1.4.1:** its own server and database, its Claude Code plugin, its default model for a Claude
  plan (Sonnet 5.5). The prompt hook got 60 seconds instead of 15, the code survey was off, a session counted
  as over after 5 seconds. Its hourly pages were not refreshed. Its server's model use is not in the costs.
- **Quipu 1.6.0:** unchanged. `quipu` is as installed. `quipu-approved` has its `mem` command approved and
  its past sessions indexed, which its own session-end step does. That row was added after the first misses were seen.

What we got wrong and ran again: transcripts with the same file name, which Quipu took for one session; a
check for "filed yet" that saw only 50 of MemPalace's entries; and a folder where Hindsight remembers what it
already sent, which left its second memory empty and gave 0 of 90. Before any question is asked, check that
every conversation arrived.

## sde-bench: 61 bugs

[`coding_test.py`](coding_test.py) runs it. Every run's result: [`results/coding_test_1_6.json`](results/coding_test_1_6.json), and for
version 1.4 [`results/coding_test.json`](results/coding_test.json).

```bash
git clone https://github.com/vectorize-io/sde-bench
git clone https://github.com/mahmoud/boltons
export SDEBENCH=$PWD/sde-bench/sdebench BOLTONS=$PWD/boltons BENCH_PY=/path/to/python3.11   # with pytest
python3 coding_test.py learn     # about 5 minutes, small model calls
python3 coding_test.py run       # 549 agent runs: no memory, as installed, picker on
```

- **What each arm gets.** Without memory: the repository with its git history, and the past
  conversations as files next to it, as in the official runner. With Quipu: the same repository
  and a store that learned from those conversations plus 140 unrelated ones, through the same
  code that learns from your own old sessions.
- **No peeking.** On macOS the agent runs in a sandbox that cannot read the hidden tests or the
  other runs.
- **Tuning.** 14 bugs from six families were used while building. The version was frozen before
  the other 47 were run. `report` prints both.
- **Hindsight's rows** are the numbers its authors published for the same model, not a run of ours.
- **Measured on 1.6.0**, as installed (`quipu-picker-off`) and with the picker on (`quipu`). The 1.4 file has the
  same arms. The makers updated the test on 18 December, between the two.
- **Claude Code's own memory** (`claude-built-in-memory`, 33 conversation bugs, one round). Claude got
  only the user's side of each conversation, one message at a time, and answered for itself. Then the
  code was reset and a new session got the bug. Quipu learned from the full recorded conversations,
  the assistant's side too, mixed with 140 unrelated ones. Sessions were run without a window
  (`claude -p`), where Claude may save less than in normal use. This arm is not in `coding_test.py`.

## MemConflict

How the MemConflict numbers in the main README were produced, and how to reproduce them.

### The harness

[hermes-memconflict](https://github.com/EngTurtle/hermes-memconflict) runs
memory providers against MemConflict: 30 simulated users whose facts change over
time, with a wrong answer scored at minus one. The published comparison of
Honcho, mem0, Hindsight, Supermemory, RetainDB, OpenViking and Mnemosyne came
out of it. [`memconflict_adapter.py`](memconflict_adapter.py) drops in as one
more provider.

### Keeping it fair

- **One judge for every row.** The published table was judged by gemma-4-12b.
  Our GPU runs qwen3.5-4b, and the harness documents that scores from those two
  judges do not compare. So every competitor's published answers were re-judged
  with qwen3.5-4b alongside ours.
- **The same internal model for everyone.** The harness gives every provider the
  same model for its own extraction work. `QUIPU_LLM_BASE_URL` points capture and
  enrichment at that shared endpoint.
- **Personal facts on.** MemConflict asks about family, health and money, so the
  adapter runs capture with `QUIPU_FACTS_SCOPE=personal`. The plugin's default
  scope records work facts only.
- **Pinned answer decoding.** Every answer, ours and theirs, was generated under
  `benchmark/docker/answer_env.sh`.
- **A control.** On one user, mem0's published answers scored 0.4434 and mem0
  re-run from scratch on our hardware scored 0.4654, so the box does not flatter
  anyone.
- **No tuning on the reported users.** Every change was tuned on users 5 and 6
  and graded once on users 0 to 4. The version reported was picked by a rule
  written down before any result came in: best score on the tuning users.

### Hardware

The model checkpoint, `AxionML/Qwen3.5-4B-NVFP4`, needs a Blackwell GPU. One AWS
`g7.2xlarge` (RTX PRO 4500 Blackwell, 32 GiB) runs `vllm-gen` at 0.85 of memory
and `vllm-embed` at 0.07.

### Run

```bash
git clone --recurse-submodules https://github.com/EngTurtle/hermes-memconflict
cd hermes-memconflict
mkdir -p quipu/Results quipu/Scores
cp /path/to/quipu/bench/memconflict_adapter.py quipu/
cp -r /path/to/quipu/src quipu/src
docker compose up -d vllm-gen vllm-embed

export PYTHONPATH=$PWD/benchmark BENCH_ROOT=$PWD BENCH_PYTHON=python3
source benchmark/docker/answer_env.sh
export OPENAI_BASE_URL=http://localhost:8000/v1 OPENAI_API_KEY=EMPTY OPENAI_MODEL=qwen3.5-4b
export QUIPU_LLM_BASE_URL=http://localhost:8000/v1 QUIPU_LLM_MODEL=qwen3.5-4b QUIPU_SRC=$PWD/quipu/src

# the reported configuration
export QUIPU_ARM=both QUIPU_RETRIEVAL=hybrid QUIPU_REAL_DATES=1 QUIPU_FACTS=1 QUIPU_MAX_DISTILLED=2 \
       QUIPU_FIND_W_BM25=0.5 QUIPU_FIND_W_SEM=2.0 QUIPU_FIND_W_COV=0.5

# 1. retrievals, with throwaway answers (users 0 to 4)
bench_answer_env
python3 quipu/memconflict_adapter.py --input external/MemConflict/Data/Step4_4.jsonl \
  --output-jsonl quipu/Results/run_raw.jsonl --output-json quipu/Results/run_raw.json \
  --top-k 5 --start-idx 0 --end-idx 5

# 2. the real answers, regenerated from those frozen retrievals
python3 benchmark/replay_answers.py --input_file quipu/Results/run_raw.jsonl \
  --output_file quipu/Results/run.jsonl --workers 16

# 3. judge and summarise
export RESULTS_FILE=$PWD/quipu/Results/run.jsonl SCORES_FILE=$PWD/quipu/Scores/run_scores.jsonl \
       CHECKPOINT=$PWD/quipu/Scores/run_checkpoint.jsonl SUMMARY_FILE=$PWD/quipu/Scores/summary_run.json
run_score $PWD/quipu run && run_summarize $PWD/quipu run
```

Run one user first (`--end-idx 1`). It catches a broken setup in minutes and
tells you how long the full run will take.

### Results

Users 0 to 4, 616 questions. "Score" is the harness's macro answer accuracy,
"per question" is micro accuracy, and "evidence in top 5" is SEH@5.

| system | score | per question | evidence in top 5 | change | never changes | conditional |
| --- | --- | --- | --- | --- | --- | --- |
| mem0 | 0.520 | 0.477 | 0.694 | 0.445 | 0.275 | 0.840 |
| **quipu** | **0.520** | **0.480** | 0.640 | **0.451** | **0.308** | 0.800 |
| Supermemory | 0.483 | 0.429 | 0.611 | 0.392 | 0.258 | 0.800 |
| quipu, search only | 0.447 | | 0.565 | 0.289 | 0.200 | 0.853 |
| quipu, first run | 0.409 | | 0.513 | 0.226 | 0.267 | 0.733 |
| RetainDB | 0.401 | | 0.588 | 0.397 | 0.300 | 0.507 |

Filing one conversation took 1.6 s against mem0's 31.6 on the same machine, and
the answering model received 1,507 characters per question against mem0's 2,759.

### What each change was worth

Graded on the tuning users (5 and 6).

| version | score | evidence in top 5 | change | never changes | conditional |
| --- | --- | --- | --- | --- | --- |
| first-run retrieval | 0.361 | 0.458 | 0.227 | 0.188 | 0.667 |
| hybrid search, equal weights | 0.384 | 0.515 | 0.268 | 0.188 | 0.697 |
| hybrid search, meaning weighted up | 0.389 | 0.459 | 0.250 | 0.250 | 0.667 |
| + fact notes, uncapped | 0.229 to 0.254 | 0.30 to 0.35 | 0.48 | 0.15 to 0.19 | 0.06 to 0.09 |
| + fact notes, at most 2 of 5 slots | 0.445 | 0.569 | 0.457 | 0.271 | 0.606 |

1. **Hybrid conversation search** (`src/sessions.py`, `find()`). The first run
   lost on one thing. When the right sentence reached the top five, the answer
   was right 94% of the time, but it sat in the keyword search's top five only
   48% of the time and in its top fifty 85%. Candidates now come from keywords
   and meaning, gathered wide and cut late.
2. **Meaning search** (`src/embed.py`). Static embeddings in numpy, checked
   against the reference model2vec implementation at cosine 1.000000. It is what
   joins a question about residence to "I just relocated".
3. **Fact notes** (`src/capture.py`, `write_fact()`). Uncapped, they ranked above
   the conversation, filled every slot, and conditional questions collapsed.
   Capped at two of the five slots, they keep most of the gain on change
   questions.

Every summary is in [`results/`](results/).
