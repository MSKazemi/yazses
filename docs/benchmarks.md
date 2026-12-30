---
title: YazSes benchmarks — accuracy, latency and memory on CPU
description: Measured word error rate, decode latency and memory for offline Whisper dictation on a laptop CPU, across tiny.en, base.en and small.en. Full method, hardware, and the recipe each number was measured with.
---

# Benchmarks

Every number on this page was measured on real hardware with the shipping code, and the
recipe for each is recorded here. The harness is no longer part of this repository, so the
published figures stand as recorded on this page, with their dates. Nothing here is
estimated, extrapolated, or measured on a machine chosen to flatter the result.

These are the same measurements reported in the
[accompanying paper](https://arxiv.org/abs/2607.28878) (arXiv:2607.28878).

Every measurement ever archived — including the ones that contradicted a claim on this
page and the runs that were later superseded — is indexed in a manifest in the author's
private results archive, one row per file with what it measured, the script and command
line that produced it, and the machine it ran on. The harness and those files are not part
of this repository (see [What you can and cannot re-run](#what-you-can-and-cannot-re-run)).
This page is the reading.

!!! info "Test machine"
    13th Gen Intel Core i7-1370P · 20 logical CPUs · 33.3 GB RAM · Ubuntu 24.04.4
    · Python 3.12.3 · faster-whisper 1.2.1 · YazSes 2.12.0 · **int8 on CPU, no GPU**

    A slower or older CPU will be proportionally slower. Report yours — see
    [contributing](https://github.com/MSKazemi/yazses/blob/main/.github/CONTRIBUTING.md).

!!! tip "Measure your own machine, without running anything"
    `yazses status` reports **p50 and p95 decode latency per model** from your own
    dictation — no benchmark run, no dataset, nothing to enable. This page is one
    machine; that is yours. See
    [`yazses status`](cli-reference.md#yazses-status).

## Accuracy — word error rate

**Dataset:** LibriSpeech `test-clean` ([Panayotov et al., ICASSP 2015](https://www.openslr.org/12/)),
200 utterances across 40 speakers, chosen by deterministic speaker-stratified
round-robin so the sample is not cherry-picked. 1,808 seconds of audio in total.
Text is normalised with Whisper's own `EnglishTextNormalizer` before scoring, which
is the standard that makes these numbers comparable with other Whisper results.

| Model | WER | Substitutions | Deletions | Insertions | On-disk size |
|---|---|---|---|---|---|
| `tiny.en` | 4.82 % | 159 | 27 | 39 | 78 MB |
| `base.en` **(default)** | 4.07 % | 145 | 17 | 28 | 148 MB |
| `small.en` | **2.59 %** | 98 | 15 | 8 | 486 MB |

LibriSpeech is read audiobook speech in clean conditions. **Your dictation WER will
be worse than this** — a real microphone in a real room with spontaneous speech is a
harder problem than the benchmark. Treat these as a comparison *between models*, not
as a promise about your desk.

**And treat the third decimal as noise.** These three rows were measured on the
reference laptop; the engine matrix in the next section measures the same three
checkpoints on the same 200 utterances on a 16-vCPU Xeon, and gets 5.18 %, 4.01 % and
2.66 % instead of 4.82 %, 4.07 % and 2.59 %. Nothing is wrong with either run — int8
kernels differ per instruction set and the thread count changes the order partial sums
are reduced in, so a decode is reproducible on one machine and not across two. Every one
of those three laptop figures falls inside the 95 % interval the Xeon run reports for the
same model, which is exactly what an interval is for and exactly what this table, having
none, cannot tell you. **The ordering is the finding here; the digits are not.**

## Every engine, measured against every other

The table above is the three default Whisper checkpoints on the reference laptop. This
one is the whole pluggable-engine matrix, including the two engines the documentation
had been comparing on the vendors' word since they shipped. Measured on a 16-vCPU Intel
Xeon Platinum 8573C (Azure `Standard_D16s_v6`, Ubuntu 24.04, CTranslate2 4.8.1, int8 on
CPU, otherwise idle), the same 200-utterance speaker-stratified `test-clean` subset, the
same `EnglishTextNormalizer`, and every engine built through the shipping
`stt.factory.build_engine` rather than a bespoke call.

| Engine / model | WER | 95 % CI | Sub | Del | Ins | RTF | vs real time |
|---|---|---|---|---|---|---|---|
| `parakeet-tdt-0.6b-v2` | **2.06 %** | 1.54–2.68 | 73 | 12 | 11 | 0.050 | 19.8× |
| `small.en` | 2.66 % | 2.05–3.28 | 100 | 16 | 8 | 0.092 | 10.9× |
| `moonshine/base` | 3.17 % | 2.49–4.02 | 110 | 15 | 23 | **0.023** | **42.6×** |
| `large-v3` | 3.23 % | 1.95–5.00 | **62** | 8 | **89** | 0.451 | 2.2× |
| `medium.en` | 3.28 % | 2.09–5.01 | 86 | 27 | 40 | 0.246 | 4.1× |
| `base.en` **(default)** | 4.01 % | 3.21–4.87 | 141 | 16 | 30 | 0.042 | 24.1× |
| `moonshine/tiny` | 4.20 % | 3.42–5.06 | 152 | 16 | 28 | 0.016 | 62.6× |
| `tiny.en` | 5.18 % | 4.22–6.31 | 166 | 23 | 42 | 0.028 | 35.4× |

RTF is real-time factor — decode seconds per audio second, so lower is faster. It is a
property of this machine and may not be carried to another one; the WER column may.

**The two largest Whisper models lose, and the reason is insertions, not recognition.**
`large-v3` has the *fewest* substitutions of anything measured — 62, against `small.en`'s
100 — so as a recogniser it is exactly as good as its reputation. It also has 89
insertions against `small.en`'s 8. On dictation-length clips the large models add text
that was never spoken, and on a short utterance that is the dominant error. This is the
same failure mode as Whisper's hallucination on silence, and it is why a bigger model is
not automatically the better choice for hold-to-talk.

**Parakeet wins, and the confidence intervals overlap.** 2.06 % against `large-v3`'s
3.23 % is a point estimate on 200 utterances, and the intervals (1.54–2.68 against
1.95–5.00) share a lot of ground. Parakeet is the right way to bet on this evidence;
"Parakeet beats whisper-large-v3" is not something 200 utterances establish.

**Parakeet is about twice `small.en`'s speed, not four times.** Five places in this
project's own documentation said "roughly 4× whisper-small CPU speed", inherited from
the vendor. 0.092 / 0.050 = 1.84, and a second run on the same box gave 1.79. The
vendor's ~30× real time is ~20× here. Those five places now quote this table.

**Moonshine is the fastest thing here by a distance**, and `moonshine/base` reaches
`large-v3`'s accuracy at twenty times the speed — worth knowing before assuming the
accuracy/latency trade-off has to be paid in the usual direction.

### How much worse: the same models on `test-other`

This page has always said "your dictation WER will be worse than this" without measuring
anything that was worse — the benchmark harness only knew about `test-clean`. It now
takes `--split test-other`: the same corpus, the same readers' format, drawn from the
half LibriSpeech's authors set aside as harder. 200 utterances, 33 speakers, 23.4 minutes,
same machine, same method.

| Engine / model | `test-clean` | `test-other` | Multiplier |
|---|---|---|---|
| `parakeet-tdt-0.6b-v2` | 2.06 % | **2.88 %** | **1.4×** |
| `large-v3` | 3.23 % | 4.86 % / **7.69 %** ⚠ | 1.5× / 2.4× |
| `small.en` | 2.66 % | 5.59 % | 2.1× |
| `medium.en` | 3.28 % | 5.51 % | 1.7× |
| `moonshine/base` | 3.17 % | 8.04 % | 2.5× |
| `base.en` **(default)** | 4.01 % | 9.46 % | 2.4× |
| `moonshine/tiny` | 4.20 % | 10.35 % | 2.5× |
| `tiny.en` | 5.18 % | 11.61 % | 2.2× |

⚠ **The `large-v3` cell is two measurements, not one.** The whole matrix was run twice
on the same instance, same code, same 200 utterances. Six of the eight engines returned
**bit-identical** WERs; `tiny.en` moved 0.16 of a point; `large-v3` moved **2.83**. Both of
its numbers are shown because there is no basis for choosing one — see
[the reproducibility section](#the-same-number-measured-twice-is-not-the-same-number),
which turns out to predict exactly these two models and no others.

**Take the right lesson from the multiplier.** `test-other` is still read speech from a
recording session; it is not you dictating into a laptop microphone with a fan running.
So this is not a prediction of your desk — it is a lower bound on how far a number from
this page can move when only the audio gets harder. On the default model that is 4 % to
9.5 %, which is the difference between "occasional fix" and "one word in ten".

**The ranking is not stable across the two splits, and `large-v3` cannot be ranked at
all.** On clean audio `small.en` beats `medium.en`; on harder audio it falls behind. That
much is solid — both models are bit-reproducible on both splits. `large-v3` is a different
matter: at 4.86 % it is the best Whisper checkpoint here, at 7.69 % it is the *worst of the
four English-capable Whisper models*, behind `medium.en` (5.51 %) and `small.en` (5.59 %),
and this page has no way to say which run to believe. **An earlier version of this section
claimed the first of those as a finding. It was one run, and the second run disproved it.**

The error breakdown says what moved. `large-v3`'s substitutions are the same number on both
splits and in both runs — **87** every time, the fewest of anything measured, and its
recognition advantage is real. Its *insertions* went 89 → 184 between the two `test-other`
runs while deletions barely moved. The model does not mis-hear more on the second run; it
invents more. That is the temperature-fallback mechanism documented below, and it is the
same failure that makes `tiny.en` unstable, arriving at the opposite end of the size range.

**One model barely degrades** — Parakeet, 2.88 % against 2.06 %, a 1.4× multiplier, and it
is bit-reproducible across runs on both splits. Everything else lands between 1.7× and
2.5×, with `base.en` and both Moonshine models at the top of that range. `large-v3` is
1.5× or 2.4× depending on the run, which is another way of saying this column does not
describe it. If you are choosing a model for conditions you cannot control, this column
matters more than the `test-clean` one — and a model whose multiplier moves by a whole
point between identical runs is not a model to choose for conditions you cannot control.

### The same number, measured twice, is not the same number

Repeating the whole matrix on the same box, same code, same 200 utterances — on **both**
splits:

| Model | `test-clean`, repeated runs | `test-other`, repeated runs |
|---|---|---|
| `tiny.en` | 4.93 %, 4.95 %, 5.18 %, 5.25 % | 11.61 %, 11.77 % |
| `large-v3` | 3.23 %, 3.41 %, 3.98 % | 4.86 %, **7.69 %** |
| `base.en`, `small.en`, `medium.en`, `parakeet`, both `moonshine` | identical every time | identical every time |

So two of the eight are unstable and the other six do not move at all — **the same two on
both splits**, which is the part worth pausing on. `test-other` was measured after the
mechanism below had already been isolated on `test-clean`, and it is an independent corpus:
different speakers, different recordings, no utterance in common. It moved exactly the two
models the mechanism predicts and none of the six it does not. That is the closest thing
this page has to a confirmed prediction rather than a described observation.

It is also much bigger on hard audio. Three quarters of a point on `test-clean`; **2.83
points** for `large-v3` on `test-other` — larger than the entire gap between the best and
worst Whisper checkpoint on clean audio. The second run's own 95 % interval is
[3.52, 14.63], four times as wide as any other row in the matrix: the bootstrap can see
that a handful of utterances are carrying the damage. That is not the machine. Decoding the same subset **twice inside one
process** — same loaded weights, same threads, same instruction set — still produced one
differing utterance in two hundred, and seeding CTranslate2's RNG changed nothing.

Decoding that one clip (`7176-88083-0001`, 16.6 s) forty times names the mechanism:

| `tiny.en`, 40 decodes of one clip | Distinct outputs |
|---|---|
| faster-whisper defaults | **34** |
| `temperature=0.0` (fallback disabled) | **1** — and it is the single word `"The"` |
| `condition_on_previous_text=False` | 34 |
| `beam_size=1` | 35 |

The greedy decode of this clip **fails**, emitting one word. faster-whisper's default
`temperature=[0.0, 0.2, … 1.0]` fallback notices — the output fails its compression-ratio
and log-probability checks — and re-decodes by *sampling* until something plausible comes
out. The fallback is what rescues the utterance; sampling is why the rescue is a
different sentence each time. Turning it off is not a fix: it trades a random correct-ish
sentence for a deterministic one-word truncation.

Run against `base.en` and `small.en`, the same clip gives **1 distinct output in 40**,
with the fallback on or off. The instability is not general — it is what happens when a
model's first-choice decode fails the quality check on some clip, and on these two corpora
that is `tiny.en` and `large-v3` and nothing else. Note that this is **not** a size effect,
which is how it first looked on `test-clean` alone: it is the smallest and the largest
checkpoint, with the three in between stable on both splits. What the two share is not
capacity but a first-choice decode that trips the compression-ratio and log-probability
gates — `tiny.en` because it truncates, `large-v3` because it runs on, its `test-other`
insertions ranging from 101 to 184 across repeated runs while its 87 substitutions did not
move at all.

Two things follow. On `test-clean`, the second decimal place on the `tiny.en` and
`large-v3` rows above is noise and the first is not entirely safe either; on `test-other`,
`large-v3`'s **units** digit is not safe, which is enough to reorder it against three other
models. Treat every `large-v3` figure on this page as a draw from a distribution — one that
has now been measured, immediately below. And it is a **product** behaviour, not
only a benchmark artefact: on `tiny.en`, dictating one long sentence twice can return two
different transcripts, or one word. YazSes' default is `base.en`, which on this evidence
does not do it.

#### The distribution, measured

`probes/largev3_repeat.py` decoded the same 200 `test-other` utterances
four more times, one process per repeat, on a box carrying a steady load average of ~4 on
16 vCPUs. The shape is sharper than "it moves":

| run | WER | insertions | substitutions | deletions | hits |
|---|---|---|---|---|---|
| repeat 1 | 6.53 % | 141 | 87 | 15 | 3619 |
| repeat 2 | 6.07 % | 124 | 87 | 15 | 3619 |
| repeat 3 | **5.46 %** | **101** | 87 | 15 | 3619 |
| repeat 4 | 6.61 % | 144 | 87 | 15 | 3619 |
| the matrix run tabled above | **7.69 %** | **184** | 87 | 15 | 3619 |

**Four of those five columns never move.** Across five independent decodes the
substitutions, the deletions and the hits are *bit-identical* — not close, identical — so
all 3721 reference words are aligned the same way every single time. The only quantity
that changes is how much extra text the model emits, and it changes by a factor of **1.8**.

Every WER in that column is therefore exactly `(102 + insertions) / 3721`: substitutions
and deletions contribute a constant 102 errors to all five runs, and the whole 2.2-point
spread is the insertion count and nothing else. That is a stronger claim than the one this
page made before the probe ran. `large-v3` is not unreliable at recognising the words that
were said. It is unreliable at **stopping**.

Two cautions on reading the table. The 7.69 % run is included because it is the number
this page published, but it was decoded on a *saturated* box (load average 15.97 against
~4 for the repeats) and it is the extreme of the five; whether the saturation is why is
not something five runs can decide, and the honest within-condition figure is the repeats'
own **1.15-point** spread, 5.46 % to 6.61 %. And the fall across repeats 1–3 (141 → 124 →
101) looked at the time like a warm-up artefact of the harness; repeat 4's 144 refutes
that. It is variance, not a trend.

The probe is `probes/largev3_repeat.py` (4 repeats, `test-other`, 200 utterances); its artifact is
`probes/largev3-instability-test-other.json`, both in the private archive.

#### Can it be turned off? Yes — and it changes nothing for the default install

The obvious next question is whether a decode setting removes this. Four settings — a 2×2
over the temperature fallback and `condition_on_previous_text` — were run five times each
over the same 200 utterances, on `large-v3` and again on `base.en`, which is what YazSes
actually ships.

| arm | `large-v3` `test-other` | `base.en` `test-clean` | `base.en` `test-other` |
|---|---|---|---|
| **faster-whisper defaults (ships)** | 4.84–6.21, **5 distinct** | **4.01 %** | **9.46 %** |
| `temperature=0.0` | 15.26 % | 10.33 % | 9.46 % |
| `condition_on_previous_text=False` | **3.82 %**, 1 distinct | 4.24–4.28, **5 distinct** | 9.81 % |

**`temperature=0.0` is the worst arm measured anywhere** — it removes the rescue and keeps
the cause, costing 6.3 points on `base.en`/`test-clean` (325 insertions against 30). It is
not a fix and this page recommends against it.

`condition_on_previous_text=False` is the interesting one: on `large-v3` it removes the
runaway repetition entirely and is **bit-reproducible five times out of five**. But the
effect **reverses on the shipped model** — it costs 0.23–0.35 of a point on `base.en`, and
on `test-clean` it is the one arm there that is *not* reproducible. Neither the direction
of the effect nor the reproducibility is a property of the setting; both depend on the
checkpoint.

**And the `large-v3` gain is not what a corpus average makes it look like.** Scored per
utterance against a paired baseline, the 1.05-point improvement has a 95 % interval of
[−2.59, +0.16] — it crosses zero — *more* utterances got worse (8) than better (4), and
**95.7 % of the whole gain comes from three clips out of 200**. What the setting actually
does is remove a rare catastrophic failure: on roughly 1.5 % of utterances conditioning
sends the model into a repetition loop that emits hundreds of words. For a dictation tool
that is not a one-point WER event, it is a ruined document — which is a good reason to
turn the setting off on a large model, and not the same claim as "it lowers WER".

So: **no default changes.** `base.en` is already the best of the four arms on both splits
and is already bit-reproducible. The measurement did change one thing: the knob it found
had no way to be reached, so `[stt] condition_on_previous_text` now exists.

```toml
[stt]
model = "large-v3"
condition_on_previous_text = false   # never lose a paragraph to a repetition loop
```

It defaults to `true`, which is faster-whisper's own default and what every number on this
page was measured at, and it is sent to the decoder only when you turn it off — so nothing
changes for anyone who does not set it. Set it if you have configured a large checkpoint
and care more about never getting a runaway than about a tenth of a point. On this evidence
the better answer for most people is to stay on the default model, where the question does
not arise.

One last thing worth knowing, because it decides who is affected: conditioning is *not*
confined to long recordings. It is only consulted between 30-second windows, so a
hold-to-talk burst looks immune — but faster-whisper advances its read position to the
model's **last emitted timestamp**, not by a whole window, so 8–20 % of ordinary
sub-30-second utterances take a second pass whose prompt is the first pass's text. The
behaviour reaches dictation, not just `yazses transcribe` and Meeting Mode.

#### Where the benefit changes sign

Two checkpoints do not make a ladder, and the new key shipped with `base.en` at one end
and `large-v3` at the other and nothing in between. So the two arms were run five times
each on `small.en` and `medium.en` as well, same 200 `test-other` utterances:

| model | conditioning on | conditioning off | effect |
|---|---|---|---|
| `base.en` | **9.46 %** | 9.81 % | helps by 0.35 |
| `small.en` | **5.59 %** | 5.70 % | helps by 0.11 |
| `medium.en` | 5.51 % | 5.51 % | **identical output, byte for byte** |
| `large-v3` | 4.84–6.21 % | **3.82 %** | hurts, and costs reproducibility |

The benefit shrinks monotonically with the checkpoint and reaches exactly zero at
`medium.en` — not a small difference, *no* difference: all ten decodes, both arms,
return one hash. `test-clean` says the same thing more quietly (`base.en` 4.01 against
4.24–4.28 %, `small.en` 2.66 against 2.72 %).

Counting decode passes says why, and it is not the obvious reason. The share of
utterances taking a second pass — the only ones a prompt can reach — falls with the
checkpoint too: **8 % on `base.en`, 1.5 % on `small.en`, 0.5 % on `medium.en`**. But
`medium.en`'s one multi-pass utterance *was* handed the previous text, and the output
is identical anyway. The prompt arrives and the model is not swayed by it. A stronger
acoustic model needs the context less, right up until `large-v3`, where the context
stops being a hint and becomes something to run away with.

**So the guidance is a size rule, not a preference.** On `base.en` and `small.en`, leave
`condition_on_previous_text` alone — it is earning its keep. On `medium.en` it makes no
difference at all. Set it to `false` only on `large-v3` and above, where the failure it
prevents is a repetition loop rather than a tenth of a point.

Artifacts:
`decode-determinism-large-v3-test-other.json`,
`-no_context.json`,
`base.en-test-clean`,
`base.en-test-other`,
`decode-arms-per-utterance`,
`small.en-test-other`,
`small.en-test-clean`,
`medium.en-test-other`,
`decode-mechanism-small.en`,
`decode-mechanism-medium.en`,
`decode-mechanism-base.en-test-other`.

### The same code on four instruction sets

Everything above was measured on one machine. The natural objection is that a WER is
partly a property of the CPU it was decoded on — CTranslate2 dispatches different int8
kernels per ISA and reduces partial sums in a different order — so the (since removed) benchmark workflow was
dispatched across every runner GitHub offers. Same 60 utterances, same checkpoints,
CTranslate2 4.8.1 everywhere:

| Model | Linux x86_64 | Linux arm64 | macOS arm64 | Windows x86_64 | spread |
|---|---|---|---|---|---|
| | AMD EPYC 9V74 | Neoverse-N2 | Apple M1 | AMD EPYC 7763 | |
| `tiny.en` | 3.39 % | 3.60 % | 3.74 % | 3.88 % | 0.49 |
| `base.en` | 3.32 % | 3.32 % | 3.25 % | 3.39 % | 0.14 |
| `small.en` | **2.05 %** | **2.05 %** | **2.05 %** | **2.05 %** | **0.00** |

The spread closes as the model grows, and on `small.en` it closes completely: four
instruction sets, two operating-system families, one number to three significant
figures. That is the same pattern the thread-count experiment found on one laptop,
which makes it a property of the models rather than of that laptop — and it puts a
figure on how far a `tiny.en` number may be trusted when it was measured somewhere
else.

**The timings from that dispatch are not comparable and are not quoted here.** The
macOS runner reported a one-minute load average of **30.44** on three logical CPUs. The
provenance block is what says so; a table of RTFs would not have.

The full artifacts, one directory per runner, are in the private archive (`platforms/`).
The workflow had never run before this dispatch, and its Intel-macOS leg had never
installed at all. `uv sync` there resolves the `all` extra, and three separate
dependencies have stopped publishing macOS x86_64 wheels: [`onnxruntime`](https://pypi.org/project/onnxruntime/#files)
after 1.23.2, [`mediapipe`](https://pypi.org/project/mediapipe/#files) after 0.10.21, and
[`torch`](https://pypi.org/project/torch/#files) — which `pyannote.audio` pulls in —
after 2.2.2. Only the first was a version floor that could be lowered; see
[what installs where](#what-installs-where).

### What installs where

Every test in this repository runs on a machine where the install already succeeded, so
an extra that cannot be resolved at all is invisible to the suite — and in CI it looks
like an infrastructure flake rather than a defect. It is therefore measured:
`bench_platform_resolution.py`
resolves the base install and all 22 extras against each supported platform with
`uv pip compile --python-platform`, which needs no machine of that kind and installs
nothing. **92 combinations; 84 resolve.**

The eight that do not divide into two kinds that look identical in a resolver's output
and mean opposite things:

| platform | target | blocked by | last version with a wheel | kind |
|---|---|---|---|---|
| Intel macOS | `gaze` | `mediapipe>=0.10.35` | **0.10.21** | floor above the last supported version |
| Intel macOS | `diarization-pyannote` | `torch>=2.8.0` | **2.2.2** | floor above the last supported version |
| Apple silicon | `tts`, `silero`, `all` | `onnxruntime>=1.27.0` | 1.29.0 | wants macOS 14+ |
| Linux x86-64 | `overlay`, `desktop`, `all` | `pyside6>=6.11.1` | 6.11.2 | wants glibc 2.34+ |

**The bottom two rows are not defects and not fixable here.** They are wheels that
exist, satisfy the declared floor, and want a newer OS than this probe assumes
(`manylinux_2_28`, `macosx_13_0`) — every mainstream Linux distribution and every
supported macOS is newer. They are listed because the distinction is the whole point:
reading one of them as a manifest error is how a correct manifest gets "fixed" into a
wrong one. What they do say honestly is that **`yazses[tts]` needs macOS 14 or newer**,
including on Apple silicon.

**The top two rows are real, and they are deliberate.** `mediapipe` and `torch` have
stopped publishing Intel macOS wheels entirely, so nothing this repository declares can
make those two extras installable there. `yazses[all]` therefore carries a platform
marker on both and installs everything else, while `yazses[gaze]` and
`yazses[diarization-pyannote]` keep failing loudly: **asking for everything means
everything that can work on this machine, but asking for one feature by name should say
the feature is unavailable rather than install a hollow subset of it.** Gaze routing is
X11-only by design in any case, so on macOS this removes a ~100 MB dependency for
something that could not have run.

**A third dependency was a real defect and is fixed.** `onnxruntime` was floored at
`>=1.27.0` while `1.23.2` was the last release with an x86_64 macOS wheel, which made
`tts`, `silero` and `all` unsatisfiable on Intel macOS — the reason that CI leg had never
produced a number. The base install was never affected: `faster-whisper` asks only for
`onnxruntime<2,>=1.14`, so a resolver backtracks to 1.23.2 on its own.

### The 300 ms of silence before every decode

`[accessibility] pre_speech_padding_ms` prepends synthetic silence to every burst
before it reaches the decoder. The reason written next to it was that
"faster-whisper drops/clips the first word when a clip starts abruptly
mid-utterance". Nothing had measured it.

**Method.** 200 stratified `test-clean` utterances, `base.en` int8, on an otherwise
idle 16-vCPU Xeon. Each clip opens with a beat of room tone, which would hide the
effect, so the leading silence is trimmed first (10 ms frames, peak ≥ 0.01; median
290 ms removed) to put speech at sample 0. To simulate a hotkey pressed *late*, a
further slice of **speech** is then removed. The reported metric is how often the
first word of the reference is the first word of the hypothesis — WER is given too,
but it is the whole-utterance number and mostly measures things this setting cannot
touch.

**The full grid.** Five lead-ins × four clipping severities, each run end to end
twice. The cell is how often the first reference word is the first hypothesis word,
out of 200.

| speech removed | lead 0 ms | 100 ms | **300 ms (default)** | 600 ms | 1000 ms |
|---|---|---|---|---|---|
| none (onset intact) | 186 | 190 | **189** | 190 | 190 |
| 40 ms | 176 | **184** | 182 | 182 | 180 |
| 120 ms | **143** | 130 | 132 | 129 | 127 |
| 240 ms | **83** | 78 | 79 | 78 | 79 |

**The grid reproduces; the paired test still refuses to call it.** The table above was
run twice, and it has since been run twice more in a separate session on the same
instance. **19 of the 20 cells came out identical in all four runs.** The exception is
the 240 ms row's baseline, which moved by one utterance (83, then 84). Whole-utterance
WER is a different story: between the two runs of the newer session it moved by as much
as **0.88 points** on cells whose first-word count did not move at all — the decoder's
temperature fallback re-rolls the tail of an utterance while the onset stays put. That is
an argument for the metric, not against the result: the thing this setting acts on is
measured far more stably than the headline number usually quoted next to it.

**The paired test.** With `first_word_hits` now recorded, each cell is compared to its
own row's lead-0 baseline by exact McNemar — throwing away the ~180 utterances both
conditions got the same and asking only about the handful whose verdict moved.
`analyze_onset.py`
produces `onset-significance.json`.
Sixteen distinct comparisons were asked, each measured twice. **None survives correction
for multiplicity** (Bonferroni threshold 0.0031). Two reach uncorrected `p < 0.05` in
*both* replicates, and both say the same thing:

| comparison | first-word count | baseline wins | cell wins | p (both runs) |
|---|---|---|---|---|
| 120 ms clipped, lead 600 ms | 143 → 129 | 26 | 12 | 0.0336 |
| 120 ms clipped, lead 1000 ms | 143 → 127 | 26 | 10 | 0.0113 |

The correction is taken over the sixteen *conditions*, not the thirty-two rows. Running
the same comparison twice on the same 200 utterances with a near-deterministic decoder
produces a replicate, not a second test; counting it as one would both over-correct the
threshold and let a single lucky cell be quoted as two findings.

**So the sign change is real in direction and unproven in size.** The earlier version of
this section said the sign change was "not marginal", and cited the 40 ms row buying back
6 to 8 opening words. The paired test does not support that half: the best cell in that
row, lead 100 ms, reaches `p = 0.057`, and the shipped 300 ms reaches `p = 0.18`. **The
only side of the trade with any replicated support is the side where the lead-in hurts** —
at 120 ms of lost speech, and still not past a corrected threshold. Every direction in the
grid is consistent across replicates, which is why the shape is quoted at all; no single
cell of it may be quoted as an established effect.

The mechanism suggested for the sign change stands as a hypothesis and nothing more:
silence plausibly gives the decoder a clean word boundary at a point that is *not* a word
boundary, so it commits to an onset that was never there, while an abrupt start leaves it
readier to recover. Nothing here tests that explanation.

**300 ms is not the best cell in its own row**, and the paired test agrees it does not
matter. At 40 ms clipping the best lead-in measured is 100 ms (184) against the shipped
300 ms (182); paired, that pair is nowhere near significant. Changing a shipped default on
a two-in-200 difference from one sample of read audiobook speech would be exactly the kind
of move this page exists to prevent.

**What this does not say.** It does not say the setting is useless, and it does not say
the setting helps. It says that on 200 utterances of read audiobook speech, **no lead-in
value is measurably better than no lead-in at all**, in either direction, once the
comparison is made properly. It costs nothing measurable when the onset is intact
(`p = 0.375` at the shipped 300 ms; `p = 0.125` at the other three lead-ins), which is the
overwhelmingly common case, so the default is left where it is
— not because it was vindicated, but because there is no evidence on which to move it.

What the grid does establish, and establishes clearly, is the thing the setting was
supposed to fix: **no amount of prepended silence recovers a word that was not captured.**
Losing 120 ms of speech costs about 43 opening words in 200 and losing 240 ms costs about
103, and no lead-in value recovers any of them. The mechanism that could — retaining real
audio from *before* the key went down — exists in `audio/padding.py` and is deliberately
never fed, because feeding it means listening while the key is up. That trade is
[pinned as a test](https://github.com/MSKazemi/yazses/blob/main/tests/test_pre_speech_buffer_is_never_fed.py),
not left to a future tidy-up.

## Speed — how long until the text appears

Decode time for a single utterance, **decode-only** (the time inside the speech model,
not the whole path from key press to typed text), measured on 30 utterances (median
duration 7.3 s). Non-decode pipeline overhead is recorded separately in the benchmark
data, not in this table.

| Model | Cold-start load | Decode, median | Decode, p95 | Real-time factor (median) |
|---|---|---|---|---|
| `tiny.en` | 0.60 s | **0.89 s** | 1.61 s | 0.154 (6.5× faster than real time) |
| `base.en` **(default)** | 0.85 s | **1.56 s** | 3.53 s | 0.283 (3.5× faster than real time) |
| `small.en` | 1.63 s | **5.05 s** | 8.97 s | 0.520 (1.9× faster than real time) |

These are **single-run historical numbers on one laptop**, good for ranking the models
against each other, not for predicting your machine. The run recorded no load average,
no thread count and no inference-library version, and the model revision was not recorded
(`latency_decode.csv` leaves those fields blank). The same default model's decode on
that laptop CPU model is stated differently on the
[low-RAM guide](how-to/low-ram-models.md), and the Xeon matrix near the top of this page
reports much lower real-time factors on a different machine; the three were never
reconciled. Do not mix figures from them in one comparison.

Read this table before choosing a model. The honest summary:

- **`tiny.en`** feels instant, and costs you about 2.2 points of WER against `small.en`.
- **`base.en`** is the default because it is the best compromise: noticeably more
  accurate than `tiny.en`, and still returns a typical utterance in about a second
  and a half.
- **`small.en`** is the most accurate and is the right choice for transcribing files
  or meetings — but at a **5-second median** for live dictation it is slow enough to
  break your flow. Use it for `yazses transcribe` and Meeting Mode, not for typing.

Change it with `[stt] model` in your config, or see
[performance tuning](how-to/performance-tuning.md).

### The one decode knob that is not the model

`[stt] beam_size` is the only setting that changes how the decoder searches rather than
what it searches with. `0` — the default — leaves faster-whisper's own default of 5.
This project's source described `1` as "measurably faster and measurably worse", which
had never been measured. It is now, on the same 200-utterance subsets and the same idle
16-vCPU Xeon as the tables above:

| Model | Split | `beam_size` | WER | RTF |
|---|---|---|---|---|
| `base.en` | `test-clean` | 1 | 4.39 % | 0.0314 |
| `base.en` | `test-clean` | 2 | **4.01 %** | 0.0332 |
| `base.en` | `test-clean` | 3 | 4.07 % | 0.0373 |
| `base.en` | `test-clean` | 5 *(default)* | **4.01 %** | 0.0370 |
| `base.en` | `test-clean` | 8 | **4.01 %** | 0.0385 |
| `base.en` | `test-other` | 1 | 10.56 % | 0.0382 |
| `base.en` | `test-other` | 2 | 9.49 % | 0.0395 |
| `base.en` | `test-other` | 3 | 9.51 % | 0.0403 |
| `base.en` | `test-other` | 5 *(default)* | **9.46 %** | 0.0426 |
| `base.en` | `test-other` | 8 | 9.84 % | 0.0469 |
| `small.en` | `test-clean` | 1 | **2.53 %** | 0.0703 |
| `small.en` | `test-clean` | 5 *(default)* | 2.66 % | 0.0780 |
| `small.en` | `test-other` | 1 | 6.18 % | 0.0856 |
| `small.en` | `test-other` | 5 *(default)* | **5.59 %** | 0.0932 |

**"Faster" is 9–18 %, not a category change.** Greedy decoding sounds like it should
be several times quicker. It is not: the beam is not where a Whisper decode spends its
time. On a five-second utterance the whole saving is 22–38 ms.

**"Worse" depends on the model and the audio.** Greedy costs `base.en` 0.38 points on
clean audio (`p = 0.019`) and 1.10 on hard audio (`p = 0.0010`) — the harder the audio,
the more the search is worth, and both of those hold up paired. The apparent *reversal*
on `small.en` and clean audio, where greedy scored better (2.53 % against 2.66 %), does
not: paired, that gap is 0.13 points with `p = 0.15`. It is reported because it is what
the table says, and it is no longer offered as evidence that the sign of the effect
changes.

**More beam is not monotonically better — but that ordering is not established.**
`base.en` on hard audio scores 9.46 % at beam 5 and 9.84 % at beam 8, and an earlier
version of this section presented the reversal as a finding. The public data has no paired
test of beam 8 against beam 5. The nearest one is against beam 2: on hard audio beam 8 is
0.35 points worse with a 95 % interval of [−1.18, +0.34] and `p = 0.40`, and on clean audio
the two do not differ (0.00 points, `p = 1.00`). Neither is distinguishable from noise on
200 utterances. What survives is the weaker, sufficient
statement — **a wider beam buys nothing here, and costs 16–19 % more decode than beam 2.**

**Everything beam 5 buys, beam 2 already has — and this one is settled.** Paired on the
same utterances, `base.en` at beam 2 against beam 5 differs by **0.000 points on clean
audio** (95 % CI [−0.21, +0.18], `p = 1.00`) and **0.03 points on hard audio** (95 % CI
[−0.33, +0.40], `p = 0.96`). Those intervals do not merely straddle zero; they are tight
enough to **exclude a benefit larger than about 0.4 points in either direction**, which
is the difference between "we could not tell" and "there is nothing there". Beam 5 costs
7.8 % more decode than beam 2 on hard audio and 11.4 % more on clean.

`[stt] beam_size` stays at its default of `0`, which means "let faster-whisper choose"
and is deliberately not a pin — the upstream default is theirs to change, and freezing
it here to match a measurement of one model on one corpus would be the same mistake in
the opposite direction.

#### The beam the latency governor picks

The Adaptive Latency Governor is the one place a beam width is chosen *for* the user, so
it is the one place this had to be settled rather than left as advice. Under high CPU
load it switches model — `base.en` to `tiny.en` — and narrows the beam at the same time.
It hardcoded **1** there, on the reasonable-sounding argument that a policy for a busy
machine should buy back every cycle available.

The grid above cannot answer that, and the reason is worth stating because it is the
easy mistake: it scores beam 1 on `base.en`, a combination the governor never runs. So
`tiny.en` was scored directly, 200 utterances per split:

| Model | Split | `beam_size` | WER | RTF |
|---|---|---|---|---|
| `tiny.en` | test-clean | 1 | 5.53 % | 0.0236 |
| `tiny.en` | test-clean | 2 | 5.12 % | 0.0241 |
| `tiny.en` | test-clean | 5 | 4.95 % | 0.0271 |
| `tiny.en` | test-other | 1 | 12.42 % | 0.0283 |
| `tiny.en` | test-other | 2 | 12.04 % | 0.0295 |
| `tiny.en` | test-other | 5 | 11.82 % | 0.0341 |
| `small.en` | test-clean | 2 | 2.63 % | 0.0779 |
| `small.en` | test-other | 2 | 6.02 % | 0.0944 |

**The two grids disagree, and the disagreement is the finding.** On `base.en`, beam 1
loses to beam 2 significantly (`p = 0.0026` hard, `p = 0.024` clean). On `tiny.en` it
does not — `p = 0.41` and `p = 0.099` — so the constant could not be decided by carrying
the earlier result across. What decides it is the ceiling: paired on the same
utterances, **beam 2 is indistinguishable from beam 5 on both splits** (`p = 0.27`
clean, `p = 0.62` hard) while **beam 1 loses to beam 5 on clean audio** by 0.58 points
(95 % CI [+0.09, +1.14], `p = 0.023`). Beam 2 reaches the best accuracy these three
widths show; beam 1 demonstrably does not.

It costs **2.1 % more decode on clean audio and 4.2 % on hard** — against the 12–16 %
beam 5 would cost over beam 2. And the beam was never where this policy's saving came
from: `base.en` at beam 5 decodes the hard split at RTF 0.0426, so `tiny.en` at beam 2
still costs 31 % less decode time. Widening 1 → 2 hands back a twelfth of that saving on
hard audio and a twenty-seventh on clean.

**The governor's light beam is now 2.** Its normal-load beam is now whatever
`[stt] beam_size` says, which is a separate defect the measurement exposed: the policy
returned a hardcoded 5 there, so enabling the governor silently discarded a configured
width — and because the engine pool is keyed on `(model, beam_size)` and holds the
daemon's own engine under the *configured* key, a request for 5 missed it on every
normal-load burst and loaded a second copy of the model already in memory.

**The WER column reproduces exactly; the RTF column does not.** Every one of these
rows was measured twice on the same instance half an hour apart — once by hand while
the question was being scoped, once by the committed harness, in separate processes
with the models re-loaded. All twelve overlapping WER figures came back
**bit-identical**, to the second decimal. The RTF figures moved by up to 3 % between
the two runs, and by 23–26 % when a second job shared the box. That is run-to-run
repeatability on one machine; for the cross-machine version see the four-runner
comparison below, and the third-decimal note under the headline table. Accuracy on a
fixed subset is a property of the model and the audio; throughput is a property of the
machine and of what else is running on it, and only the first kind of number should be
carried between reports.

**What settled it.** The gaps at stake are fractions of a point, and at 200 utterances
the 95 % interval on any single row here is wider than every gap in the grid — so two
published percentages could not settle whether 9.46 beats 9.84. The comparison that can
is a bootstrap **paired on the utterances both settings decoded**, which throws away the
variance the two conditions share, and it needs per-utterance error counts that the
first artifacts did not record. `bench_beam.py` now writes them and
`analyze_beam.py`
reads them, against beam 1 by default and against any other width with `--baseline=N`;
the verdicts are in
`beam-test-clean-significance.json`
and its `test-other` and `-vs-beam2` companions.

Of the four conclusions this section drew from the bare grid, **two survived the paired
test and two did not.** Beam search earning its cost against greedy survived on both
splits; beam 2 matching beam 5 survived and got sharper. The beam-8 reversal and the
`small.en` sign flip did not, and are now written as observations rather than findings.
That ratio is the argument for the method: the two that failed are exactly the two that
read most like discoveries.

### Everything that isn't the model is free

The rest of the pipeline is irrelevant to your latency. Measured over 2,000
repetitions each:

| Stage | Median |
|---|---|
| VAD gate | 0.063 ms |
| Text cleaner | 0.005 ms |
| Disfluency filter | 0.147 ms |
| Command grammar (dictation) | 0.075 ms |
| Command grammar (command) | 0.044 ms |
| **Total non-decode overhead** | **0.29 ms** |

That is roughly **0.02 %** of `base.en` decode time. All latency is the speech model;
optimising anything else would be pointless.

### …except typing it

Re-measured on 2026-11-20, the default post-processing chain still costs **0.13 ms** for 40
words and **0.36 ms** for 150. Once the text exists, the time goes to **keystroke pacing**:
`xdotool type --delay 12` on X11 and `ydotool type -d 6 -H 6` on Wayland both spend about
12 ms per character, so a 150-word dictation takes ~9 s to type. That default is
unchanged, but it is yours to change: `[injection] type_delay_ms` sets the milliseconds per
typed character (the measurements and recommendations are in
[the injection latency note](https://github.com/MSKazemi/yazses/blob/main/design/research/2026-11-20-dictation-latency-inject.md)).

```toml
[injection]
type_delay_ms = 5   # -1 (default) = each backend's own pacing; 0-200 otherwise
```

| Backend | Unset (`-1`) — today's pacing | `type_delay_ms = N` |
|---|---|---|
| xdotool (X11) | `type --delay 12` | `type --delay N` |
| ydotool 1.x (Wayland) | `type -d 6 -H 6` | `-d ⌈N/2⌉ -H ⌊N/2⌋` (key delay + hold), so 12 is today's 6/6 |
| ydotool 0.1.x (Debian/Ubuntu) | `type --key-delay 6` | `--key-delay ⌈N/2⌉` (it has no hold time) |
| wtype (wlroots Wayland) | no `-d`: wtype's own 0 ms | `-d N`; 0 sends no `-d`, since wtype refuses `-d 0` |

It applies to typed text only: key combos, backspaces and the clipboard paste keep their own
pacing, and the portal, Windows and macOS backends ignore it. The trade-off is reliability.
Some applications, toolkits and remote sessions drop or reorder keystrokes that arrive too
fast, and 0 is the worst case. Try 4–6 ms, dictate a long paragraph into the apps you use,
and only go lower if every character arrives. A value outside -1..200 is reported by
`yazses doctor` and the default is used.

12 ms per character, so a 150-word dictation takes ~9 s to type. That is a default, and
changing it is an owner decision. The measurements and recommendations are in
[the injection latency note](https://github.com/MSKazemi/yazses/blob/main/design/research/2026-11-20-dictation-latency-inject.md).

Two fixed costs on Wayland ydotool sessions were cut without changing what is typed:

| Per burst | Before | After |
|---|---|---|
| Flood-guard key-ups after typing (ydotool waits 12 ms after each) | 60 keys, ~730 ms | the burst's own keys, ~360–420 ms |
| Hold-end hotkey key-up | ~18 ms, in front of the decode | runs alongside the decode |

These come from a stand-in `ydotool` that sleeps the documented pacing around real
process spawns. They are not a uinput measurement.



### Release → transcript, stage by stage

Measured 2026-11-20 with `scripts/bench-decode-latency.py` on an Intel i7-6500U
(2 cores / 4 threads), faster-whisper 1.2.1, ctranslate2 4.8.1, `base.en` int8
(rev `3d3d5dee`), the shipped decode settings (built-in prompt, 300 ms lead-in), on
`jfk.wav` cut at silences into 2.5 s, 5 s and 11 s bursts. 15 repetitions per cell,
variants interleaved; the machine was shared, and the load average is given with each
number. Full method, provenance and every cell:
[the research note](https://github.com/MSKazemi/yazses/blob/main/design/research/2026-11-20-dictation-latency-decode.md).

| Stage (warm, load ≈ 3.5) | 2.5 s burst | 5 s burst | 11 s burst |
|---|---|---|---|
| Pre-decode audio work (Silero speech check: 11 ms; everything else: < 0.5 ms) | 11 ms | 11 ms | 11 ms |
| Log-mel features | 9 ms | 6 ms | 7 ms |
| Encoder | 1 279 ms | 1 118 ms | 1 060 ms |
| Decoder (beam 5) | 322 ms | 325 ms | 623 ms |
| **Decode total, median (p95)** | **1 645 (1 912) ms** | **1 418 (2 171) ms** | **1 678 (2 191) ms** |

**The encoder is a constant.** Whisper encodes a fixed 30-second window, so a two-word
burst pays the same ~1.1 s of encoder as a full sentence; only the decoder grows with what
was said. That constant is why no setting below moves the total by more than about a
fifth.

**The first dictation after a start.** In 15 fresh processes per arm (load ≈ 5.6), the
model loaded from the local cache in 1.5 s (median). The first decode was not measurably
slower than the second (+74 ms paired median, interquartile range −63 to +283), and a
throw-away warm-up decode did not change that while costing 1.9 s of start-up, so there
is no warm-up. Silero's first call *was* slower — 48 ms against 13 ms — and the daemon now
runs it once on silence while it is still loading, which removes the difference. A model
left resident for 10 or 30 s decoded as fast as a hot one (1 367 / 1 298 ms against
1 310 ms).

**Faster settings change the text.** `beam_size = 2` saved 0–20 % and `beam_size = 1`
13–27 %, `without_timestamps` 0–8 %; each changed the transcript of at least one of the
three bursts (mostly punctuation). `cpu_threads = 2` — one thread per physical core here
— was 5–13 % faster in one run and −11 to +3 % in another, with identical text; `1` was
17–37 % slower, and the default (`0`) behaved like `4`. None of these is changed: a
default that alters transcripts needs the paired accuracy evidence of ADR-033 first. On a
two-core laptop, `[stt] cpu_threads = 2` is a safe thing to try.

## Speech end → text: what you actually wait for

The table above measures the model. This measures **you**: from the moment you stop
speaking, how long until the text is there? It is the number commercial dictation
products advertise, so it is the one worth publishing.

**Method:** 15 speaker-stratified LibriSpeech utterances (median duration 10.4 s), fed
at **real time** — a microphone delivers 100 ms of audio every 100 ms, and a benchmark
that feeds faster than that invents a machine which hears the future. Measured with
`bench_streaming.py` on 15 utterances. Same machine as above.

| Model | Batch (default) | Streaming | Text already visible at release |
|---|---|---|---|
| `tiny.en` | **0.92 s** | 1.22 s | 72 % |
| `base.en` **(default)** | **1.42 s** | 2.21 s | **0 %** |

Two results here are worth stating bluntly, because both cut against the feature.

**Streaming does not make the final text arrive sooner. It makes it arrive later.**
`StreamingEngine.commit()` re-decodes the whole utterance on release regardless, so
streaming adds a decode loop running every 300 ms *alongside* the decode that actually
produces your text. On a CPU they compete. That costs 32 % on `tiny.en` and 56 % on
`base.en`.

**On the default model, streaming usually shows you nothing at all.** In 9 of 15
`base.en` utterances, **not one partial was confirmed before the key was released** —
median visible-at-release 0 %. LocalAgreement only emits a prefix two consecutive
decode passes agree on, and on `base.en` a rolling window over a growing 10-second
buffer takes long enough that the audio ends first. `tiny.en` is fast enough to keep
up (72 % visible, a partial in every single utterance).

So the honest guidance is narrower than "streaming buys perceived latency":

- **`[streaming] enabled = true` is only worth it on `tiny.en`.** There it does what it
  claims — most of your sentence is on screen before you let go — at the cost of ~0.3 s
  on the final text and considerably more CPU.
- **On `base.en` or `small.en`, enabling streaming is a straight loss:** a slower final
  result, usually with no live text to show for it. This is a real trap, because
  `yazses features enable streaming` does not currently check which model you run.
- It remains **off by default**, which these numbers support independently of the
  injection-correctness reason it was originally defaulted off for
  ([troubleshooting](troubleshooting.md)).

**Where these figures can be checked.** The table and the counts above have no public
artifact.
[`streaming_latency.csv`](https://github.com/MSKazemi/yazses/blob/main/huggingface/benchmarks/data/streaming_latency.csv)
holds a different, later run (2026-08-23, v2.30.0, same laptop CPU, 1-minute load average
24.13). Its medians are: batch 1.38 s and streaming 2.37 s on `tiny.en`, 4.02 s and 7.61 s
on `base.en`; text visible at release 59 % and 0 %; no partial before release in 0 of 15
and 12 of 15 utterances. It agrees that streaming delays the final text and that `base.en`
usually shows nothing. It does not reproduce the figures above.

Caveats, in the spirit of the rest of this page: one machine, one run, n=15, and read
audiobook speech rather than spontaneous dictation. The direction of the result is
large and consistent; the exact percentages are not precise to the point given.

## Memory

| Model | RSS after load | Peak RSS | Model's own footprint |
|---|---|---|---|
| `tiny.en` | 857 MB | 873 MB | 37 MB |
| `base.en` | 874 MB | 892 MB | 53 MB |
| `small.en` | 1,340 MB | 1,340 MB | 520 MB |

The 820 MB baseline is the Python process with its dependencies loaded, before any
model, measured on 2026-07-30. This is the honest cost of a Python daemon — it is why the
requirements say 4 GB minimum and 8 GB comfortable.

**Re-measured 2026-10-21.** The baseline has since fallen to about 70 MB: features that
are switched off no longer import their libraries at start. The setup was faster-whisper
1.2.1, ctranslate2 4.8.1, int8 on the CPU, on an AMD Ryzen 5 PRO 4650U under Linux 7.0.
Each row is a fresh process that imports `yazses.core.daemon`, loads the model from the
local cache with `HF_HUB_OFFLINE=1`, and decodes `data/librispeech-sample/jfk.wav` (11 s,
beam 1). Each process was run twice, and the two runs agreed within 4 MB:

| Model | Baseline (daemon imported) | RSS after load | Peak RSS (`ru_maxrss`) |
|---|---|---|---|
| `tiny.en` | 42–46 MB | 165 MB | 272 MB |
| `base.en` | 42 MB | 202 MB | 342–344 MB |
| `small.en` | 42 MB | 384 MB | 618 MB |

This covers the module import plus the model, not a running daemon. A daemon also loads
whatever switched-on features load at start. A bare `faster_whisper.WhisperModel` with no
YazSes import peaks 7 MB lower.

## Voice-activity gate

The gate that decides whether a recording contains speech at all, tested against 200
LibriSpeech clips as positives and 5 negatives — digital silence plus Gaussian noise at
0.1×, 0.25×, 0.5× and 0.75× the threshold:

| Metric | Result |
|---|---|
| Speech detected | 100 % (200/200) |
| Silence rejected | 100 % (5/5) |
| Balanced accuracy | 100 % |
| Median speech level vs threshold | 3.1× margin |

The 3.1× margin is why `yazses mic-level --set` matters: the default threshold works
because typical speech sits well above it, but a quiet voice or a low-gain
microphone can fall below it — which shows up as `Silent audio -- discarding` in the
log rather than as an error.

## Command recognition

Whether a spoken phrase is correctly routed to *type this text* or *run this action*.
Tested on 68 command phrases and 80 lines of ordinary dictation:

| Metric | Result |
|---|---|
| Correct action for recognised commands | 100 % (68/68) |
| Commands recognised by the Tier-1 regex grammar | 92.6 % |
| **Dictation misfiring as a command** | **0 % (0/80)** |
| Classification time, median | 0.022 ms |

The zero false-positive rate is the number that matters. A dictation tool that
occasionally interprets your sentence as "delete the last three words" is worse than
one that occasionally fails to recognise a command — the remaining 7.4 % of commands
get typed as text, which is annoying but harmless. The optional Tier-2 SLM router can
catch some of those, but it contributes nothing to the numbers above: this benchmark
runs Tier 1 alone, which is also what every install that sets no
`[commands] slm_model_path` runs. Treat the table as the floor, not the ceiling.

## Dysfluency-Friendly Mode

The opt-in pass that collapses stutters and repeats (`b-b-because` → `because`),
tested against a pre-registered gate defined *before* the evaluation was run
(ADR-015):

| Metric | Result | Pre-registered gate |
|---|---|---|
| False collapse on fluent control speech | **0 %** (33 clips) | < 2 % |
| Recall on dysfluent speech | **92.9 %** (28 clips) | ≥ 60 % |

The false-collapse rate is the safety-critical one: the feature must never mangle
fluent speech. The sample is small — 61 clips — so treat the recall figure as
indicative rather than precise.

## Persian (fa) — first measured numbers

Persian is benchmarked on the pinned Google FLEURS `fa_ir` test split through the same
shipping engine, scored raw and after the versioned evaluation normalizer
(`fa-eval-v1`), with the text-quality block the
[Persian benchmark spec](https://github.com/MSKazemi/yazses/blob/main/design/specs/persian-benchmark-and-validation.md) requires.
Full method and commands: the harness README in the private archive.
These runs are FA-04 slice 3 ([#513](https://github.com/MSKazemi/yazses/issues/513));
machine: AMD EPYC, 4 vCPU, 8.3 GB RAM, int8, 4 threads, Ubuntu 24.04.4.

**The full test split — 871 utterances, no subsampling — is the published number:**

| Model | WER raw | WER norm | CER norm | RTF | p50 | p95 |
|---|---|---|---|---|---|---|
| `base` | 89.14 % | 89.10 % | 33.69 % | 0.626 | 9.1 s | 16.7 s |
| `small` | 59.43 % | 59.29 % | 18.68 % | 1.444 | 20.6 s | 34.9 s |
| `small` (idle-host re-measure) | 59.25 % | 59.11 % | 18.51 % | 1.27 | 18.2 s | 31.0 s |
| `large-v3-turbo` | 36.16 % | 36.13 % | 8.92 % | 1.716 | 24.8 s | 34.6 s |
| `steja/whisper-small-persian` (CT2 int8) | 37.34 % | 37.28 % | 10.98 % | 1.334 | 18.9 s | 31.7 s |

**A 50-utterance seed-42 sample extends the sweep** (sample, not the number — it ran
3.6–5.3 points easier than the full split, which is exactly why §8 says to publish the
full run):

| Model | WER raw | WER norm | CER norm | RTF | p50 |
|---|---|---|---|---|---|
| `base` | 83.86 % | 83.86 % | 31.88 % | 0.609 | 9.3 s |
| `small` | 55.79 % | 55.71 % | 18.09 % | 1.289 | 19.1 s |
| `medium` | 41.80 % | 41.72 % | 11.15 % | 3.250 | 48.2 s |
| `large-v3` | — | — | — | skipped: 5.2 GB free < 6.0 GB needed | — |

**No default recommendation follows from this table yet**, by the spec's own §9 rule:
the only model faster than real time (`base`) is unusable at 89 % WER, and every model
accurate enough for dictation is slower than real time on this machine class, with
`large-v3` not fitting 8 GB at all. That is a measured statement about 4-vCPU CPU
boxes, not about the models.

`large-v3-turbo` (FA-05, [#514](https://github.com/MSKazemi/yazses/issues/514)) fits
and is measured: 1.6 GB int8, 1.74 GB peak RSS (the runtime block recorded
`model_load_s` 5.95, `rss_before_load_mb` 38.6, `peak_rss_mb` 1738.5). It answers the
accuracy half of §9 decisively — 36.16 % raw is 23 points under `small` — but it is
still slower than real time (RTF 1.716 at provenance load average 3.31, peak p50
latency 24.8 s). So the §9 statement sharpens rather than flips: no Whisper-family
checkpoint measured on this 4-vCPU/8 GB class is simultaneously accurate enough for
dictation and faster than real time, and turbo is the closest approach — 61 % of
`small`'s error at 1.19× its RTF. Whether a distilled/fine-tuned Persian checkpoint
can close that gap is exactly what the FA-05 fine-tune cells measure next.

The first fine-tune cell has landed, and it nearly closes it: **`steja/whisper-small-persian`**
(Apache-2.0, `small` architecture, converted to CT2 int8 locally with
`convert_hf_to_ct2.py` and measured offline — [FA-05, #514](https://github.com/MSKazemi/yazses/issues/514))
scores **37.34 % raw / 37.28 % normalized WER on the same 871-row split** — 22.1 points
under stock `small` and within 1.2 points of `large-v3-turbo` — at **RTF 1.334** (0.78×
turbo's) and **1174.4 MB peak RSS** (68 % of turbo's, `model_load_s` 1.48). The runtime
block is present since #569; on this Linux run the peak is the `/proc` high-water mark.
It is still not faster than real time, so §9 does not flip — but it now has a second
measured close approach from the *small* class, and the accuracy that took an 809 M-parameter
model (`large-v3-turbo`) to reach is reachable from a 244 M fine-tune of `small` on
this class of hardware. ZWNJ stays at 0/1435 like every other cell: the fine-tune does not
emit the zero-width joiner, so the §7 normalization caveat still applies to its numbers.

**Run-to-run stability** (§9's third criterion): repeating the 50-row `small` cell
reproduced WER bit-for-bit — 55.79 raw / 55.71 norm, every CER digit identical — and
moved RTF 1.289 → 1.341. The full-split `small` cell was then re-measured on the same
machine at a quieter moment (provenance load average 2.65; the other runs in this
section were taken at 2.97–3.55): WER 59.43 → 59.25 raw and RTF 1.444 → 1.27 — the
decode reproduces to within 0.2 of a WER point, while the timing moves by more than a
sixth. That is the shape this criterion exists to catch: accuracy claims are
reproducible on this harness, RTF claims are load-sensitive, and the per-result load
average recorded in each provenance block is what makes them comparable.

**ZWNJ: zero of 1,435 reference half-spaces survive any model on the full split**
(0 of 71 on the sample, at every size measured). None of the three Whisper sizes
tested emitted U+200C on this corpus — a measurement of those models on FLEURS, not
a claim about every Whisper model or every speaker, and the measured justification for
the conservative production normalizer.

### Common Voice `fa` — a second corpus, and an in-domain one for the fine-tune

FLEURS is read speech from a fixed prompt set; §9's report asks for Common Voice
Persian too, and the two are not the same measurement. Both FA-05 cells now run the
**full Common Voice `fa` test split — 10,559 utterances, no subsampling** (manifest
rows SHA-256 pinned, corpus `b16a30c622e4aa86`, anonymous-mirror read path from
[#514](https://github.com/MSKazemi/yazses/issues/514)), on the same 4-vCPU AMD EPYC
machine and harness:

| Model | WER raw | WER norm | CER norm | RTF | p50 | p95 |
|---|---|---|---|---|---|---|
| `small` | 75.89 % | 75.58 % | 27.52 % | 2.369 | 11.2 s | 19.7 s |
| `steja/whisper-small-persian` (CT2 int8) | 46.04 % | 45.59 % | 13.76 % | 2.202 | 10.3 s | 17.1 s |

**Read the fine-tune's column with its training data in mind.** The model card says
`steja/whisper-small-persian` was fine-tuned on `mozilla-foundation/common_voice_11_0`
`fa`, so Common Voice is the fine-tune's *own* domain and FLEURS is the out-of-domain
split; stock `small` is zero-shot on both. This table is therefore not a
domain-shift test of the fine-tune, and the 29.9-point lead over stock `small` here
(75.89 vs 46.04, against 22.1 points on FLEURS) is not evidence that fine-tuning
generalizes — it is partly the advantage of having trained on this kind of speech.
Whether any Common Voice 17 test clip also appears in the Common Voice 11 training
data has **not been checked** here; the splits are speaker-disjoint by Mozilla's
design, but that is not a measured guarantee.

What the pair does support: stock `small` is 16.5 WER points worse on Common Voice
than on FLEURS (59.43 → 75.89), so the corpora differ in difficulty for a zero-shot
model; the fine-tune is 8.7 points worse (37.34 → 46.04) even on its own domain,
which says Common Voice is the harder corpus rather than that the fine-tune
degrades. Exact match is 11.8 % of utterances under `steja` versus 1.3 % under stock
`small` (FLEURS: 0.6 % vs 0.0 % at full-split scale). Peak RSS 1205.4 MB (`steja`)
and 1266.6 MB (`small`) both fit the 8 GB box; `model_load_s` 1.79 vs 5.57. The §9
speed statement is unchanged: neither cell is faster than real time (RTF 2.20 / 2.37),
and both ran at provenance load average 4.2–4.6, so these RTFs are conservative
against the idle-host FLEURS figures rather than comparable to them. Caveat carried
over: the ZWNJ references in this split contain zero U+200C to begin with, so this
corpus cannot re-test the §7 normalizer question — `steja` emitted none, `small`
emitted 5 unmatched.

### Recorded, not measured: one skip and two exclusions

FA-05 ([#514](https://github.com/MSKazemi/yazses/issues/514)) asks for failures and
unsupported combinations to be recorded rather than omitted. The candidates below
were considered and **not decoded**, so no result file exists for them and the tables
above cannot show them. Each figure comes from the issue comment linked in its row,
not from an archived artifact;
the archive's manifest
lists the same three under "Recorded without an artifact".

| Candidate | Disposition | Reason | Source |
|---|---|---|---|
| `nezamisafa/whisper-persian-v4` (Apache-2.0, rev `b84fc89f`, `large-v3` fine-tune) | **SKIP**: memory gate, conversion not attempted | 6.17 GB of fp32 weights (two safetensors shards, 4.99 + 1.18 GB); loading them for conversion needs ≥ 6.2 GB RAM, and the 4 vCPU / 8 GB FA-05 host had 4.80–5.15 GB available | [#514 comment](https://github.com/MSKazemi/yazses/issues/514#issuecomment-5961845919) |
| Every other Persian Whisper fine-tune in the Hub survey (about 70 repositories searched), including the medium-class ytcv-persian, farbodbij and colloquial/telephony series | **Excluded**: no licence declared | #514 admits a Persian-specific checkpoint only with a documented licence; only `steja/whisper-small-persian` (measured above) and `nezamisafa/whisper-persian-v4` declared one | [#514 comment](https://github.com/MSKazemi/yazses/issues/514#issuecomment-5951777490) |
| Qwen3-ASR, NeMo Canary | **Excluded**: outside scope | Not Whisper-family; #514's matrix is Whisper-family only | [#514 comment](https://github.com/MSKazemi/yazses/issues/514#issuecomment-5946394603) |

The `nezamisafa` skip is the same boundary as the stock `large-v3` row in the
50-utterance table above (skipped: 5.2 GB free < 6.0 GB needed), now on a
fine-tune of that model. It says this 8 GB host class cannot convert the
checkpoint. It says nothing about the model's accuracy, which remains unmeasured.

## Community results

This table tracks performance across different machines and engines, measured with the
community benchmark harness.

| CPU/GPU | Engine (Model) | WER | RTF | Peak RSS |
|---|---|---|---|---|
| 13th Gen Intel Core i7-1370P (CPU) | `faster-whisper` (`base.en`) | 0.0 % | 0.13x | 283.1 MB |

**This table is a smoke test, not an accuracy measurement.** The corpus that ships with
the repository is a *single* 11-second, 22-word clip, so the only WER values it can
produce at all are multiples of 1/22 — 0 %, 4.5 %, 9.1 %, and so on. It tells you the
pipeline decodes correctly on your machine; the RTF and peak-RSS columns are the ones
carrying real information. For an accuracy figure, use the 200-utterance, 40-speaker
LibriSpeech run under [Accuracy](#accuracy--word-error-rate) instead.

> **Correction (2026-08-23).** This row previously read `4.2 % | 0.85x | 215.3 MB`, and
> two separate things were wrong with it.
>
> First, that WER cannot be produced by this harness on this corpus at all: with a
> 22-word reference every possible result is a multiple of 1/22, and 4.2 % is not one.
> The row had been typed by hand rather than pasted from the harness, which prints its
> percentage with no space before the `%`.
>
> Second, and worse, the harness itself was scoring wrongly. It compared texts after a
> bare lower-case fold, which counts punctuation as part of the word it is attached to.
> On this clip `base.en` returns the reference **exactly**, apart from two commas — and
> the lower-fold scored that flawless transcription at **9.09 %** while the standard
> Whisper `EnglishTextNormalizer` scores it **0.00 %**. So the community table was
> publishing recognition errors that were not recognition errors, and its numbers were
> not comparable with the paper harness, which had always normalised properly.
> `scripts/bench-stt.py` now uses the same normaliser, and says which one it used.
>
> Both are corrected here rather than quietly deleted: a benchmark page's whole value is
> that its numbers are real and its method repeatable, and that includes the times the
> method was wrong.

Want to contribute your machine's benchmark? See [Add your machine](#add-your-machine) below.

## Add your machine

Run the reproducible benchmark harness to measure your machine's performance and add it to the table above.

```sh
# 1. Download a tiny sample of LibriSpeech for a standardised test
uv run python scripts/download-sample.py

# 2. Run the harness
uv run python scripts/bench-stt.py data/librispeech-sample --engine faster-whisper --model base.en
```

The script will output a Markdown row at the end. Open a PR to add your row to the table!

The harness refuses to report numbers it cannot stand behind:

- If the engine factory falls back to a different engine than the one you asked for, the script
  exits with status 2 instead of scoring the fallback under the requested name. Pass
  `--allow-fallback` to score it anyway; the row is then labelled `FALLBACK`.
- Every file is counted as scored or failed, with a reason for each failure. If fewer than all
  files were scored, the script prints the results and exits with status 3; pass
  `--allow-partial` to exit 0, and the row still states the coverage.
- `--json-out FILE` writes a header (commit, engine, library versions, CPU, OS, normaliser) and
  one row per file. Peak memory is reported as the process's true peak resident size.

## What you can and cannot re-run

The benchmark harness reuses the shipping code rather than a reimplementation and writes JSON
with a provenance block recording the exact hardware and library versions. **The harness and
the raw result files are not part of this repository**: they are kept in the author's private
research repository, so no number on this page can be re-run from a clone of this one. What
this page gives you instead is the recipe each row was measured with: the model, the decode
settings, the corpus subset (LibriSpeech `test-clean` or `test-other`, 200 utterances unless a
row says otherwise; the corpus is public, [OpenSLR 12](https://www.openslr.org/12)), and the
machine. Different CPUs are expected to differ, but if a measurement of yours disagrees with a
row here on the same class of hardware, that is worth an
[issue](https://github.com/MSKazemi/yazses/issues).

## Diarization (Meeting Mode)

Scored on two corpora that answer two different questions. **Their numbers are not
comparable and must never be averaged.** Scoring is frame-based at 10 ms with an
optimal one-to-one speaker mapping (md-eval semantics),
`bench_diarization.py`; the backend is sherpa-onnx — pyannote
segmentation-3.0 plus a 3D-Speaker ERes2Net embedder — with the defaults as shipped.

The aggregate is the **mean across recordings**, not time-weighted across the corpus.
That is a deliberate choice (a 40-minute meeting should not drown out three short
ones) and it is a different number from the corpus-aggregated DER most papers quote,
so it is named here rather than left for a reader to assume.

**Both are now reported, because only one of them is comparable to a paper.** NIST
`md-eval`, and every published AMI and DIHARD table, aggregates error time over scored
speech time. On the AMI test split below that is **27.37 %** (20.51 % at a 250 ms
collar) across 30 714 s — 8.5 hours — of scored speech, against the per-recording mean
of 26.71 %. Quote the time-weighted figure when placing this beside published work and
the mean when asking how a meeting will go; they are 0.66 points apart here and need
not be, on a corpus whose recordings differ in length by 3.5x. Both come from the same
`meetings` rows in
`diarization-ami16_corpus-der.json`,
which is also the first artifact to carry the 26.71 % headline **per recording**: it
had previously been quoted from a sweep row that could not be decomposed, re-aggregated
or bootstrapped.

### On real meetings: AMI — the number that matters

The **whole AMI test split**: 16 recordings, 543.7 minutes of real four-person meetings
in real rooms, headset mix, scored against the human reference RTTMs published by
`pyannote/AMI-diarization-setup` (`only_words`, test split). This is what Meeting Mode is
actually pointed at.

Every row names **both** settings that decide the result. They used to name one, and
two of the rows differed in both — see the reading below.

| | `cluster_threshold` | speaker count | DER (collar 0) | mean speaker-count error | exact count |
|---|---|---|---|---|---|
| defaults **before v2.30** | 0.5 | estimated | **75.21%** | **+155.19** | 0 / 16 |
| the same, count supplied | 0.5 | `max_speakers = 4` | 29.42% | +0.06 | 15 / 16 |
| defaults **now** (`[meeting]`) | **1.2** | estimated | **26.71%** | +2.06 | 2 / 16 |
| threshold 1.2 **and** the count | 1.2 | `max_speakers = 4` | 29.42% | +0.06 | 15 / 16 |

The one miss with the count supplied is EN2002c, which has three speakers: the setting pins
the cluster count, so it was given four. The last two columns of this row said "16 / 16" until
2026-12-25; `diarization_recordings.csv` shows 15. The threshold-0.5 count-supplied run has
no per-recording public data, and its figure follows from being identical to this one
(below).

Per recording the old default ran from 53.7% to 92.0% DER, finding between **81 and 272**
speakers in rooms holding four people. The threshold change is
[ADR-v2-133](https://github.com/MSKazemi/yazses/blob/main/design/adr/adr-v2-133-diarization-clustering-default.md);
the rest of this section is the evidence behind it, kept because the old numbers were
published and deleting them would be the wrong kind of tidy.

**A claim this table used to make has been withdrawn.** It read: *"Supplying the exact
speaker count is now worse than letting the clustering estimate it — 29.42% against
26.71%."* Those two runs differ in the threshold **and** in the speaker count, so that
comparison cannot separate the two, and within its own condition the data says the
opposite: at threshold 0.5, supplying the count takes DER from 75.21% to 29.42%, a
45.8-point improvement and the largest single effect on this page.

What the four rows do support is the reason the default moved: **raising the threshold
achieved more than supplying the count did, and without having to ask the user
anything.**

#### Supplying the count makes `cluster_threshold` inert

Rows 2 and 4 are not two measurements. They are **bit-identical on all sixteen
recordings** — every DER, every miss, every false alarm, to the second decimal. Two runs
two weeks and one config change apart do not agree that closely by chance, and the code
says why: `sherpa_onnx.FastClusteringConfig` takes a `num_clusters` *and* a `threshold`
and uses the threshold **only when the count is unset**. Pin the count and the
agglomeration stops at that many clusters; the threshold decides nothing.

So **none of ADR-v2-133 reaches a user who supplies a speaker count.** The 75.21 % →
26.71 % improvement is the threshold's, and `--speakers 4` or `[meeting] max_speakers = 4`
switches the threshold off. Both settings sit in the same config table and nothing said
so, which is now a `WARNING` on the run
(`recimport/diarizer.py::warn_pinned_count`) rather than a fact you had to measure to
discover. Artifacts: `probes/ami16-maxspk.json` (0.5) and
`diarization-ami16_corpus-maxspk4.json` (1.2).


#### Does the count help at the new threshold? The sample cannot say

The withdrawn claim is **not** replaced by its opposite. Rows 3 and 4 are a properly
paired comparison — same sixteen meetings, same segmentation (identical `missed_pct` of
8.66 % and an identical 30 714.0 s of scored reference time, as it must be, since the count
touches only clustering) — and per recording it is a coin flip with a very long tail:

| | strict (collar 0) | collar 250 ms |
|---|---|---|
| recordings the supplied count improved | 7 | 6 |
| recordings the supplied count worsened | 7 | 8 |
| unchanged (free clustering had already found four) | 2 | 2 |
| exact sign test | *p* = 1.0 | *p* = 0.79 |
| mean Δ DER | +2.71 [−1.64, +7.60] | +3.46 [−1.15, +8.65] |
| time-weighted Δ DER | +1.96 [−3.39, +7.69] | +2.84 [−2.93, +9.09] |
| worst single recording | **+28.72** (TS3003b) | +30.74 |
| best single recording | **−15.99** (EN2002c) | −15.77 |

Both intervals cross zero and the sign test is flat, so the honest verdict is *no
difference this sample can resolve* — the +2.71 mean is carried by two of sixteen
recordings. Brackets are 95 % paired-bootstrap intervals over the recordings, 10 000
resamples, seed 20260824, from
`analyze_diarization.py`.

**The mechanism is worth knowing, because it says when to use the flag.** Free clustering
finds 2 to 9 clusters on these recordings, and mostly *over*-splits: 12 of the 16 get more
clusters than they have speakers (5 to 9 of them), 2 get exactly four, and 2 get too few.
Over-splitting is cheap under DER — after the Hungarian mapping, a speaker split in two
loses only the smaller fragment. A *forced merge* is not cheap: pinning TS3003b at four
took it from 15.53 % to 44.25 %, and the increase is almost all speaker confusion. That
asymmetry is the whole result. The supplied count works in both directions, because it is
an exact count and not a maximum: on ES2004a, where free clustering found **two** speakers
for four, it produced four, though DER barely moved (39.39 % to 38.82 %).

**What the count reliably buys is the count**, not the transcript: mean speaker-count
error 2.06 → 0.06, right in 15 of 16 recordings against 2 of 16. If a downstream step
needs "exactly four speakers", ask for it. If you want the better diarization, leave it
alone and keep the tuned threshold.

#### The four-meeting subset, at the old defaults

The first measurement, kept for continuity with the sweeps further down, which were all
run on these four (EN2002a, ES2004a, IS1009a, TS3003a — 90 minutes).

| Metric | Shipped defaults | `max_speakers = 4` |
|---|---|---|
| **DER (collar 0)** | **84.09%** | **28.55%** |
| DER (250 ms collar) | 78.32% | 22.21% |
| Missed speech | 10.88% | 10.70% |
| False alarm | 4.73% | 4.44% |
| Speaker confusion | **68.49%** | 13.41% |
| Mean speaker-count error | **+126.5** | **0.0** |

Per meeting, with the number of speakers the clustering found in each four-person room:

| Meeting | Shipped defaults | `max_speakers = 4` |
|---|---|---|
| EN2002a | 90.47% (257 speakers) | 35.42% (4 / 4) |
| ES2004a | 74.02% (81 speakers) | 38.82% (4 / 4) |
| IS1009a | 90.20% (86 speakers) | 21.89% (4 / 4) |
| TS3003a | 81.67% (98 speakers) | 18.08% (4 / 4) |

**This is a clustering failure, not a speech-detection failure.** Missed speech and
false alarm barely move between the two columns — the segmentation model finds the
speech either way. What collapses is who said it: 68.49% of scored time is attributed
to the wrong speaker at the defaults, because the clustering split four people into
between 81 and 257 clusters. A transcript in that state is not "somewhat inaccurate";
it is unreadable.

**At the old threshold, telling it the speaker count was the single largest improvement
available** — `--speakers 4` on `yazses transcribe`, or `[meeting] max_speakers` in
`config.toml`, took the DER from 84.09% to 28.55% and the speaker count from wrong in 4 of
4 meetings to exact in 4 of 4. **That is no longer true at the shipped defaults**: on the
full test split the count-supplied run scores 29.42% against auto's 26.71%. The flag is
still worth setting when you know the number and the recording is unusual — a crowded
call, or a meeting where the labels come out obviously wrong — but it is not a fix for a
broken default any more, because the default is not broken any more.

Note that on the shipped sherpa backend this is an **exact** cluster count, not an upper
bound — a cautious "at most 6" for a three-person conversation invents six speakers, which
is why nothing recommends guessing it.

### Where the threshold actually sits on real audio

`cluster_threshold` used to default to `0.5` on both features. Swept on IS1009a,
which that value scores at 90.20%:

| `cluster_threshold` | DER | Speakers found (true: 4) |
|---|---|---|
| **0.5 — the old default** | **90.20%** | 86 |
| 0.7 | 76.49% | 56 |
| 0.9 | 51.68% | 28 |
| 1.0 | 31.89% | 21 |
| 1.1 | 28.14% | 10 |
| **1.2** | **21.89%** | **4** |
| 1.3 | 45.45% | 1 |
| 1.5 | 45.45% | 1 |
| 2.0 | 45.45% | 1 |

Two things are worth reading off that table. The optimum is **more than twice** the old
default, and the window around it is narrow: `1.3` merges every speaker into
one cluster. And `1.2` reaches 21.89% — the same figure `max_speakers = 4` reaches on
this meeting — because both routes arrive at the same four-cluster solution.

Higher is *more permissive* here, which is backwards from most tuning intuitions.
sherpa-onnx L2-normalises the embeddings, measures cosine distance and uses
**complete** linkage, so the threshold is a dendrogram cut height that has to exceed
the **worst-case** same-speaker pair anywhere in the recording. That is why the useful
value grows with how long and how variable the recording is — and why the default
range of `--sweep` (which stops at `0.9`) reports a metric still improving at the edge
rather than "your range is too narrow".

### The embedding model matters less than the threshold

The shipped embedder is a 3D-Speaker ERes2Net trained on Mandarin (`zh-cn`). Six
embedders on IS1009a, DER with the speaker count in brackets:

| Embedder | 0.5 | 0.7 | 0.9 |
|---|---|---|---|
| ERes2Net zh-cn — **shipped** | 90.20% (86) | 76.49% (56) | 51.68% (28) |
| ERes2Net EN (VoxCeleb) | 52.89% (62) | 41.96% (46) | 32.87% (25) |
| CAM++ EN (VoxCeleb) | 74.16% (36) | 73.49% (20) | 72.27% (9) |
| CAM++ zh+en advanced | 74.88% (68) | 53.03% (43) | 30.86% (24) |
| WeSpeaker EN CAM++ | 81.47% (22) | 69.70% (8) | 53.11% (4) |
| NeMo EN TitaNet-small | 78.47% (67) | 34.20% (46) | 27.96% (29) |

An English-trained embedder is worth a lot at the shipped threshold — but every model
in the table is still far from usable at `0.5`, and the shipped model at `1.2` (21.89%)
beats every alternative at `0.9`. The threshold dominates; the embedder is second.
An earlier reading of this data blamed the Mandarin embedder first, and the sweeps
above are what corrected it.

**Both defaults have since been changed on the strength of these numbers, to two
different values.** `[meeting] cluster_threshold` is `1.2` and `[recimport]
cluster_threshold` is `1.0`, because the two features are handed different audio and a
cut height is a property of the recording rather than of the product. The reasoning, the
cross-domain gate that nearly stopped it, and what the decision explicitly does *not*
claim are in
[ADR-v2-133](https://github.com/MSKazemi/yazses/blob/main/design/adr/adr-v2-133-diarization-clustering-default.md).

### The cross-domain check: VoxConverse

A threshold tuned on meetings could easily be a threshold that only works on meetings, so
it was gated against a corpus that is not meetings before anything moved. 15 VoxConverse
dev recordings, 137.7 minutes of broadcast and YouTube audio, 1 to 20 speakers each:

| `cluster_threshold` | DER | speaker-count error | right count |
|---|---|---|---|
| 0.5 (old default) | 41.72% | +31.73 | 1 / 15 |
| 0.6 | 31.61% | +22.80 | 1 / 15 |
| 0.7 | 24.39% | +16.20 | 2 / 15 |
| **0.9** | **16.30%** | +5.20 | **4 / 15** |
| **1.0 — `[recimport]` default** | 17.34% | **+0.73** | 3 / 15 |
| 1.1 | 24.99% | −3.27 | 2 / 15 |
| 1.2 — `[meeting]` default | 42.13% | −6.40 | 1 / 15 |

Two things to read off it. **AMI's optimum is VoxConverse's worst**, and the count error
changes *sign*: at `1.2` a crowd-scene broadcast is under-counted by 6.4 speakers where a
meeting is within 0.75. And **`0.5` is optimal on none of the three corpora measured** —
synthetic peaks at 0.8–0.9, VoxConverse at 0.9, AMI at 1.2 — which is the whole case for
moving it, and does not depend on agreeing about where to move it to.

`[recimport]` takes `1.0` rather than the `0.9` that scores 1 pp better here, because
`yazses transcribe` is handed arbitrary files: `1.0` gets the speaker count almost exactly
right (+0.73 against +5.20), which the naming path downstream depends on, and it degrades
far more gracefully toward meeting audio (33.58% against 46.28%).

### How often the plausibility guard fires, and how often it is right

A warning is only worth having if it is rare and correct. `recimport/plausibility.py`
warns when a diarization result looks like fragments rather than people; it was measured
against the same corpora, at the **shipped** defaults, after it had already shipped.

| corpus / threshold | recordings | genuinely over-split | flat 20 s fires | of those, correct |
|---|---|---|---|---|
| VoxConverse @ `0.9` | 15 | 11 | 8 | 7 |
| VoxConverse @ `1.0` — `[recimport]` default | 15 | 5 | **7** | **4** |
| AMI @ `1.2` — `[meeting]` default | 16 | **12** | **1** | **1** |

**Seven firings in fifteen recordings, three of them wrong.** And wrong in the way that
matters: `aisvi` found 8 speakers where there were 8, `epdpg` 9 where there were 12,
`vmaiq` 14 where there were 17 — so the sentence the user was shown, *"a person's worth of
speech split apart rather than that many people"*, was false about the result it was
describing. A warning that fires on half a corpus and misdiagnoses three of those trains
people to dismiss it, and a dismissed guard costs attention and catches nothing.

The cause was a constant with a unit nobody had noticed: **20 seconds is a
meeting-length number.** AMI recordings run forty minutes, where a participant holding the
floor for under twenty seconds is barely present. VoxConverse clips run three to fifteen
minutes, where twenty seconds is an ordinary speaker's whole contribution.

The threshold now scales with the recording — `min(20 s, max(5 s, 2 % of total speech))` —
which takes both corpora to **zero false alarms** with the same true positives at `1.0`
and one fewer at `0.9`. Two bounds, each earning its place: the ceiling means every number
on this page still stands, because 2 % of half an hour is 36 s and AMI is evaluated at the
same 20 s it always was; the floor catches what a proportion cannot, since a three-minute
clip shattered into forty equal slivers gives every label exactly `total/40` and a
fraction-of-total threshold moves with the shattering instead of catching it.

That AMI claim was then measured rather than left as arithmetic. Scoring the whole
16-recording test split at the shipped `1.2` under both rules agrees **16 / 16**: the
derived threshold clamps to the 20 s ceiling on twelve, and on the four shorter sessions
where it does drop (13.8–19.1 s) no verdict moves. One recording fires under either rule
— `IS1009d`, 6 labels for 4 speakers — and it is a genuine over-split.

**On real meetings the guard almost never fires, and that is the honest headline.** Twelve
of the sixteen AMI recordings *are* over-split at the shipped threshold — eleven of them
produce 6 to 9 labels and one produces 5 — and the guard catches **one**. Zero false alarms on
the four that are not over-split, so every warning it did give was true; but recall is
1 in 12, not something a reader should discover by installing it.

The reason is structural rather than a bad constant, and it is worth stating because no
retuning fixes it. The rule asks whether *half* the labels are shorter than the fragment
threshold. What over-splitting actually looks like in a forty-minute meeting is one
speaker cut into two clusters of several minutes each — `EN2002b` has 6 labels for 4
speakers and its smallest is 98 s, `ES2004d` has 6 for 4 and two of them run 274 s and
498 s. Those are not fragments by any threshold; they are people-sized pieces of the wrong
person. A shape test for *fragmentation* is blind to them by construction, and residual
2× over-counting therefore passes silently.

The guard is precision-first, and deliberately so: a warning that interrupts a correct
transcript teaches the user to dismiss the next one, and a dismissed guard catches nothing
at all. So the fix had to keep false alarms at zero or not happen.

#### What a second rule recovers: 1/12 → 10/12, still zero false alarms

The paragraph above used to end here, concluding that no retuning could help and that the
merge-sized error needed a different signal entirely. That was **half right, and the half
that was wrong was a generalisation from one recording.** `EN2002b` really is invisible to
any shape test — 6 labels for 4 people and its smallest holds 98 s — but ten of the twelve
are not like `EN2002b` at all. They were being missed because the rule is **absolute** and
these recordings are **long**, which are two different problems that happened to look the
same from the corpus average.

Over-splitting a forty-minute meeting produces a tail: a few labels carrying the
discussion and several holding a small share each. That is scale-free, so the second arm
compares every label with the *mean* label rather than with a constant, and applies only
above 15 minutes of speech — below that an uneven distribution is ordinary, which is
exactly what the flat 20 s constant was already caught assuming about VoxConverse.

| rule | recall | false alarms | AMI @ `1.2` |
|---|---|---|---|
| absolute only (what shipped) | 39.3% | 0 | 1 / 12 |
| **+ relative arm on long recordings** | **78.6%** | **0** | **10 / 12** |

Measured over all 46 scored results — 16 AMI meetings plus 15 VoxConverse recordings at
two clustering thresholds, 28 of them genuinely over-split. False alarms stay at zero on
every corpus, and the 15-minute gate is a real gate rather than a way of spelling "AMI":
three VoxConverse recordings sit above it and none of them false-alarms.

Two cases remain, and both are honest limits rather than tuning headroom. `EN2002b` is the
merge the original paragraph described, and it still needs centroid comparison, not label
counting. `TS3003a` produces 5 labels and is refused by `MIN_LABELS = 6` before any shape
is examined — lowering that floor to reach one recording would put four-person calls with
one-word answers back in range, which is the trade this guard exists to refuse.

One more constraint came from a test rather than from either corpus. A long meeting where
several people genuinely say one word each has the same label count and the same tail size
as an over-split one; what separates them is that an over-split does not *invent* speech,
it takes it from the real speakers. Its tail holds 1.6–6.9% of all speech, against 0.44%
for four one-word answers — so the tail must carry at least 1% of the meeting before the
warning fires. Neither corpus contains that case; the existing regression test did, and it
failed the moment the arm was added.

### Scoring cross-check

Because every number above rests on the scorer, it was validated against two
independent implementations on IS1009a. `pyannote.metrics` 4.1 returns **exactly** the
same DER, miss, false-alarm and confusion figures. NIST `md-eval-22.pl` returns
89.34% against this harness's 90.20%, with the whole 0.86-point gap in false alarm —
the expected difference between a frame-based scorer and a segment-based one.

### The synthetic corpus — the regression fixture

8 synthesised meetings, 23.3 minutes, 2–6 speakers each, generated by
`scripts/gen-meeting-corpus.py` — a language model writes the dialogue, Azure Speech
neural TTS renders each turn in a distinct voice, and a mixer lays the turns onto one
16 kHz mono timeline with ~18% of turns barging in on the previous one. Because the
mixer *places* every turn, the reference is exact rather than annotated, so the
primary figure is scored with **no forgiveness collar**.

| Metric | Value |
|---|---|
| **DER (collar 0)** | **22.8%** |
| DER (250 ms collar) | 18.4% |
| Missed speech | 10.3% |
| False alarm | 0.4% |
| Speaker confusion | 12.1% |
| Mean speaker-count error | **+3.4** |
| Meetings with the right speaker count | **0 of 8** |

**Read this as a floor, not as the DER**, and never as a substitute for the AMI number
above. TTS voices are cleaner and more separable than people in a room: the same
defaults that score 22.8% here scored 84.09% on real meetings. Its job is regression
detection — "did this change make separation worse" — on a corpus that can be
regenerated on demand.

Swept the whole way to `1.6`, it has an interior minimum near `0.8`–`0.9` and gets
*worse* above it, where AMI is still improving at `1.0` and optimal at `1.2`:

| `cluster_threshold` | DER | speaker-count error | right count |
|---|---|---|---|
| 0.5 (the old default) | 22.77% | +3.38 | 0 / 8 |
| 0.7 | 15.98% | +0.62 | 6 / 8 |
| 0.8 | 14.7% | +0.12 | — |
| **0.9** | **15.79%** | −0.25 | **7 / 8** |
| 1.0 | 28.33% | −1.12 | 3 / 8 |
| 1.1 | 37.58% | −1.62 | 3 / 8 |
| 1.2 | 63.61% | −2.62 | 0 / 8 |
| 1.3 – 1.6 | 63.61% | −2.62 | 0 / 8 |

Flat from `1.2` upward because everything has already collapsed into one or two
clusters, so a higher cut has nothing left to merge.

**The two corpora disagreeing was predicted before the sweep was run, and the widened
range is what tested it.** The prediction on the record was: if this optimum stays near
`0.8`–`0.9` when the range is widened to `1.6`, the complete-linkage mechanism described
above explains both corpora; if it drifts up toward AMI's `1.2`, they disagree about
something else and the mechanism is wrong. It stayed. Complete linkage cuts a dendrogram
at a fixed height, so the cut has to clear the worst-case *same-speaker* pair in the
recording — and these meetings are three minutes long in deliberately distinct synthetic
voices, so that pair is close by, while forty minutes of a person in a real room is not.

Two things follow. **A default cannot be tuned here**, because the parameter this corpus
is most likely to overfit is the one being tuned — so it is now a regression fixture and
nothing more. And the useful cut height is a property of the *recording* rather than of
the dataset, which is why the fix that shipped is two constants rather than one, and why
even two is a compromise: the right answer is a per-recording estimate that nobody has.

### pyannote 3.1 against community-1 — not yet measured

`[recimport] backend = "pyannote"` loads `pyannote/speaker-diarization-3.1`. Whether it
should move to `pyannote/speaker-diarization-community-1` has **not been measured**, and
this section has no numbers in it until someone runs the comparison. The pin stays at
3.1 until then.

The comparison is public and runs from a clone:
[`scripts/bench-pyannote-pipelines.py`](https://github.com/MSKazemi/yazses/blob/main/scripts/bench-pyannote-pipelines.py).
Both pipelines are gated, so you need a Hugging Face account that has accepted the
conditions of both repos (and of `pyannote/segmentation-3.0`, which 3.1 loads). Download
once, then measure offline:

```sh
uv sync --extra diarization-pyannote
hf auth login
hf download pyannote/speaker-diarization-3.1
hf download pyannote/segmentation-3.0
hf download pyannote/speaker-diarization-community-1
uv run python scripts/bench-pyannote-pipelines.py FIXTURES \
    --evidence-class synthetic --corpus-label <name> --json-out n2.json
```

`FIXTURES` holds `<name>.wav` and a reference `<name>.rttm` for each recording. Use
synthetic or explicitly consented audio only, for example the meetings that
`scripts/gen-meeting-corpus.py` generates. The script sets `HF_HUB_OFFLINE=1` unless you
pass `--allow-download`.

It runs both pipelines on the same files and reports, for each, the DER (mean across
recordings and time-weighted), JER, miss / false alarm / confusion, speaker-count error,
wall time and real-time factor, and cold load time. Scoring is `pyannote.metrics`, collar
0 by default. A pyannote.audio 4.x pipeline returns a regular diarization and an
`exclusive_speaker_diarization` with one speaker per instant. Both are scored, and the
row marked *shipped* is the view the adapter would pass to `align.py`; the adapter reads
the exclusive view when the output has one. The JSON header records the ADR-033 fields:
commit, snapshot revision and SHA-256 for each pipeline, the revisions of every cached
`pyannote/*` repo, library versions, CPU, OS, torch threads, corpus label, a hash per
fixture and the evidence class. A fixture that fails is listed, and the script exits 3
unless you pass `--allow-partial`.

Changing the pin also needs the model's licence (community-1 is CC-BY-4.0) added to the
model manifest and the licence notices. A fixture set as small as the synthetic corpus
may not be able to separate the two pipelines, and a result that says so still counts.


## What is not measured here

Being explicit about the gaps, because a benchmark that only reports its wins is
not a benchmark:

- **No real-world dictation WER.** Everything above uses read audiobook speech.
  Spontaneous speech into a laptop microphone in a normal room is harder, and we do
  not have a licensed corpus to quantify it.
- **Diarization is scored on AMI (headset mix) and VoxConverse dev only.** See
  [Diarization](#diarization-meeting-mode) above. Far-field AMI, other meeting corpora
  and non-English meetings are unscored, and neither corpus can be redistributed as a
  fixture here: AMI is 100+ GB, and VoxConverse's audio is pulled from YouTube under
  terms that forbid redistribution.
- **No macOS or Windows timings.** WER has been measured on macOS arm64 and Windows
  x86_64 (see [The same code on four instruction sets](#the-same-code-on-four-instruction-sets)),
  but the timings from that dispatch are not comparable (the macOS runner was heavily
  overloaded) and are not quoted, so every timing on this page is from Linux x86_64.
- **No arm64 timings.** arm64 WER is published (Neoverse-N2 and Apple M1, above);
  latency and memory have not been measured on arm64.
- **No time-to-ready or reload latency.** How long the daemon takes to become ready, and
  how long the first dictation after an
  [idle unload](how-to/low-ram-models.md#release-the-model-when-idle) waits for the
  model, have not been measured.
- **No cross-machine variance for timings.** Timings come from a few Linux x86_64
  hosts (the reference laptop, a 16-vCPU Xeon for the engine matrix, a 4-vCPU EPYC for
  Persian), and no timing is repeated across machines. WER has a cross-ISA spread (four
  runners, above) but no repeated-run variance across machines.

When those runs do land, latency and RTF get **one table per host and are never
merged**: latency is a property of the machine. Word error rate is *nearly* a
property of the model — near enough to rank checkpoints, not near enough to read a
tenth of a point between two hosts. CTranslate2 owns the int8 kernels and the order
their partial sums are reduced in, and that order depends on the instruction set it
dispatched to and on how many threads it split the matrix multiply across. On one
laptop, one byte-identical 200-utterance subset and one set of library versions,
`tiny.en` scored 4.78% with the thread count left to CTranslate2, 4.88% at one
thread and 4.95% at four; `base.en` and `small.en` did not move at all. The 0.17
point spread sits well inside the 95% interval the harness already reports for
`tiny.en` (4.03–5.83), so it changes no conclusion on this page — but it is why
`bench_wer.py` takes `--threads` and records the value in every result. Each result
JSON also carries a provenance block naming the CPU, OS, thread count, load average
and library versions that produced it, so a number can never be quoted without its
conditions.

Contributions on any of these are welcome, and reporting results from your own
hardware is a genuinely useful first contribution.
