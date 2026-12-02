# ThinkGear blink-switch path — as built after ADR-v2-155, and the gates that remain

**Status:** Review aid for [ADR-v2-155](../adr/adr-v2-155-thinkgear-transport-safety.md) (Accepted 2026-11-13, G0 [#827](https://github.com/MSKazemi/yazses/issues/827)) and its implementation in [#828](https://github.com/MSKazemi/yazses/issues/828)–[#830](https://github.com/MSKazemi/yazses/issues/830). Every figure was drawn from the code at `2c5480d0` (`feat/thinkgear-parity-830`, stacked on `feat/thinkgear-gate-829` and `feat/thinkgear-health-828`), checked on 2026-11-13. The stack was then rebased under two follow-up fixes: the trust-return reset (`e5ad4b6a`, #829) and the field-test session getting the guarded source (`97206fb8`, #830). The line numbers below were retargeted to `97206fb8`, and Figures 2 and 3 now show the trust-return reset. Those branches are **not merged into `main`**.  
**Related:** [ADR-v2-155](../adr/adr-v2-155-thinkgear-transport-safety.md), [implementation contract](../specs/thinkgear-hardware-qualification.md), [first-device roadmap](2026-11-03-first-device-roadmap.md), [biosignal pipeline spec](../specs/biosignal-pipeline.md).

The ADR and its spec describe the ThinkGear (TGAM-class headset) path in prose. This page draws
what the code does, so a reviewer can compare the two. Where the code differs from the spec, the
figures follow the code and the differences are listed under Figure 3. Each figure is a Mermaid
block: it renders on GitHub and on the docs site, and the block is the source, so edit it here.

Colours mean the same thing in every figure. Lavender is an ordinary step. Green is an outcome,
a trusted read, or a finished item. Red is a veto or a refused event. Amber is work that is
implemented and waiting for review and merge. Grey dashed boxes are annotations or items not
started.

## Figure 1 — As built: one transport, one constructor, three ways in

```mermaid
flowchart TB
    classDef normal  fill:#f5f0ff,stroke:#a78bfa,stroke-width:1.5px,color:#20212b
    classDef success fill:#ecfdf5,stroke:#43a780,stroke-width:1.5px,color:#065f46
    classDef failure fill:#fff1f2,stroke:#fb7185,stroke-width:1.5px,color:#9f1239
    classDef muted   fill:#f4f4f6,stroke:#8c91a0,stroke-width:1px,stroke-dasharray:4 3,color:#3d4150

    subgraph T[Transport - thinkgear.py + thinkgear_health.py]
        SER[Serial port<br/>pyserial, local RFCOMM/TTY<br/>at most 64 KiB per read]
        PAR[ThinkGearParser.feed<br/>0x80 raw rows<br/>0x02 POOR_SIGNAL<br/>reject + skip counters]
        HL[ThinkGearHealth<br/>observe_batch / observe_idle<br/>one verdict per read]
        SRC[ThinkGearSource.read<br/>SampleBlock + BatchHealth<br/>health_for block]
        SER -->|bytes| PAR -->|packets in wire order| HL -->|BatchHealth| SRC
    end

    subgraph SG[" "]
        SGH[One constructor for all three<br/>source_gates.py]:::muted
        GS[guard_source<br/>IntegrityGuard<br/>arrival check if live;<br/>keeps health_for<br/>across copies]
        CQ[compose_quality_gate<br/>SourceHealthGate around<br/>IntegrityGate around<br/>SignalQualityMonitor]
        SGH --> GS --> CQ
    end

    SRC -->|SampleBlock| SGH
    SRC -.->|not through source_gates| CS[yazses biosignal<br/>check-source<br/>conformance.check_source<br/>plus protocol health, #831]:::normal

    CQ --> DH
    CQ --> MH
    CQ --> FH

    subgraph D[" "]
        DH[Daemon<br/>runner.py<br/>build_runner_from_config]:::muted
        DR[BiosignalRunner.step<br/>watchdog; detector reset<br/>after a long gap]
        DA[daemon callbacks<br/>on_intent / on_mode_start]:::success
        DH --> DR --> DA
    end

    subgraph M[" "]
        MH[yazses biosignal<br/>monitor<br/>cli_impl.py run_monitor]:::muted
        MP[_pump through the guard<br/>prints Source health<br/>when it changes]
        MO[terminal lines only<br/>no action]:::success
        MH --> MP --> MO
    end

    subgraph F[" "]
        FH[yazses biosignal<br/>field-test<br/>cli_impl.py run_field_test]:::muted
        FP[guard.read<br/>then FieldTestSession.feed]
        FO[refused blocks left<br/>out of exposure<br/>aggregate report]:::success
        FH --> FP --> FO
    end

    class SER,PAR,HL,SRC,GS,CQ,DR,MP,FP normal
```

**The field-test gap is closed in this code.** Before #830, `biosignal field-test` read the
bare source with no `IntegrityGuard` and built its pipeline without `IntegrityGate`. Now the
daemon, `monitor` and `field-test` all build the guarded source and the event gate through
`source_gates.py`. With a `thinkgear:` source, that gate is `SourceHealthGate` around
`IntegrityGate` around `SignalQualityMonitor`. Every other source (synthetic, file, BrainFlow,
LSL, BITalino, Myo) gets the guard and a plain `IntegrityGate`, the same as before.

| Step in the figure | Where it is (file:line on `97206fb8`) |
|---|---|
| One serial read, capped at 64 KiB | `biosignal/thinkgear.py:465` `ThinkGearSource.read`; cap at `:470` (`_MAX_READ`, `:143`) |
| Parser; a packet with several `0x02` rows reports the largest | `biosignal/thinkgear.py:197` `ThinkGearParser.feed`; `:283` |
| Health verdict for the read, or an idle tick | `biosignal/thinkgear.py:488` `observe_batch`; `:476` `observe_idle` |
| Block and verdict kept together, last 8 blocks | `biosignal/thinkgear.py:503`; `:515` `health_for`; depth `:145` |
| `start()` begins a new session; `stop()` and a lost port clear trust | `biosignal/thinkgear.py:458` `health.reset()`; `:509` and `:541` `_invalidate_health()` |
| `guard_source`: `IntegrityGuard`, arrival-rate check for live sources | `biosignal/source_gates.py:91` |
| The guard carries the verdict across a sanitized copy | `biosignal/integrity.py:664` (records `_source_health(raw)`, `:717`); `:696` `IntegrityGuard.health_for` |
| `compose_quality_gate`: adds `SourceHealthGate` for ThinkGear | `biosignal/source_gates.py:111`; scheme list `:73`; `needs_source_health` `:100` |
| Daemon uses the constructor | `biosignal/runner.py:922` (`compose_quality_gate`), `:926` (`guard_source`) |
| Daemon only: detector reset after a gap longer than the watchdog | `biosignal/runner.py:391-399` in `BiosignalRunner.step` (`:377`) |
| Monitor uses the constructor; prints `Source health:` when the verdict changes | `biosignal/cli_impl.py:756-759` in `run_monitor` (`:718`); pumped through the guard at `:850` |
| Field test uses the constructor and reads through the guard | `biosignal/cli_impl.py:1711` (`guard_source`), `:1721` (`compose_quality_gate`), `:1758` `guard.read()`, `:1768` `session.feed(block)` |
| Field test leaves refused blocks out of exposure | `biosignal/fieldtest.py:877` `FieldTestSession.feed`; `:1054` `_trust` |

Three things the figure shows that a reviewer may want to act on:

- **`yazses biosignal check-source` does not use `source_gates`.** `run_check_source` passes
  the bare source to `conformance.check_source`. Since #831 (added 2026-11-27, after the line
  numbers above were taken) it then prints the protocol-health block ADR-v2-155 decision 6
  asks for, from `ThinkGearSource.protocol_health()`. That block counts what the run saw; it
  gates nothing and does not change the exit code.
- **The daemon still has one extra reset.** After a silence longer than its watchdog, the
  daemon releases a held squeeze and resets the pipeline (`runner.py:391-399`). `monitor` and
  `field-test` rely on the stream gate's stall check instead. The #830 CHANGELOG entry
  records this difference.
- **`FieldTestSession` gets the guarded source (fixed in `97206fb8`).** On `2c5480d0`,
  `run_field_test` built `FieldTestSession(src, ...)` with the raw `src`. That was harmless,
  because only `FieldTestSession.run()` reads that source (`fieldtest.py:902-911`) and
  `run_field_test` never calls it, but a later switch to `session.run()` would have skipped
  the guard. It now passes the guard (`cli_impl.py:1734`), and a test fails if the bare
  source is handed over.

## Figure 2 — As built: inside `BiosignalPipeline.process`

```mermaid
flowchart LR
    classDef normal  fill:#f5f0ff,stroke:#a78bfa,stroke-width:1.5px,color:#20212b
    classDef success fill:#ecfdf5,stroke:#43a780,stroke-width:1.5px,color:#065f46
    classDef failure fill:#fff1f2,stroke:#fb7185,stroke-width:1.5px,color:#9f1239
    classDef muted   fill:#f4f4f6,stroke:#8c91a0,stroke-width:1px,stroke-dasharray:4 3,color:#3d4150

    B[SampleBlock]:::normal --> QG[_quality_gate<br/>SourceHealthGate.update]:::normal
    B --> FL[_filter<br/>EEG notch + band-pass]:::normal
    QG --> RS{new session, fault epoch<br/>or trust returning?}
    RS -->|yes| RD[_reset_detectors_locked<br/>filters + detectors only]:::normal
    RS -->|no| C{gate closed?<br/>BAD, suppress_events<br/>or bad_during_update}
    RD --> C
    FL --> BD[BlinkDetector.process<br/>double_only=True]:::normal
    BD --> AD[_admit per event<br/>closed-span history,<br/>suspension, confidence]:::normal
    C -->|yes| DROP[events refused<br/>stream or quality<br/>held squeeze gets OFF]:::failure
    C -->|no| AD
    AD --> GOV[_govern<br/>false-positive budget]:::normal
    GOV --> OUT[PipelineResult<br/>accepted events + status]:::success
    QX[inner gate or health<br/>lookup raised]:::muted -.->|held: fail closed| QG
```

`pipeline.py:630` `process` asks the quality gate (`_quality_gate`, `:791`), which for ThinkGear
is `SourceHealthGate.update`. The report asks for a reset (`reset_detector_state`, read at
`:802`) when the source starts a new session or fault epoch, and again at the first trusted
block after an untrusted, unknown or rearming one. The pipeline then resets only its filters
and detectors (`_reset_detectors_locked`, called at `:650`) and filters that block again with
the fresh chains (`:651`). The quality monitor, the closed-gate history, the governor and the
ledger are kept. The first reset stops a double blink from pairing a blink from before a
contact loss with one after it. The second is needed because the detector stamps a blink
about 0.17 s after its samples. On `2c5480d0`, a pair whose first blink came wholly from
rearming reads could therefore pass the closed-span check (`e5ad4b6a`). A closed gate refuses the events
and releases a held squeeze, as before (`_admit`, `:855`).

The dashed note marks a fail-closed change. Before ADR-v2-155, an exception in the quality
monitor turned the pipeline's whole gate off (`pipeline.py:798`). `SourceHealthGate` now catches
a failure of its inner gate and of the health lookup, and holds events instead
(`source_gates.py:174-230`). The pipeline's own "gate off" path is still there, so it only
applies if an exception escapes `SourceHealthGate.update` itself.

## Figure 3 — As built: the source-health state machine (`thinkgear_health.py`)

```mermaid
stateDiagram-v2
    direction TB
    classDef normal  fill:#f5f0ff,stroke:#a78bfa,stroke-width:1.5px,color:#20212b
    classDef success fill:#ecfdf5,stroke:#43a780,stroke-width:1.5px,color:#065f46
    classDef failure fill:#fff1f2,stroke:#fb7185,stroke-width:1.5px,color:#9f1239
    classDef muted   fill:#f4f4f6,stroke:#8c91a0,stroke-width:1px,color:#3d4150

    [*] --> Session : start() = reset(), new session
    Session --> Stopped : stop() or port lost = invalidate()
    Stopped --> Session : start() = reset(), new session
    state "One source session - thinkgear_health.py ThinkGearHealth" as Session {
        [*] --> UNKNOWN
        UNKNOWN --> UNKNOWN : clean read, no zero report
        UNKNOWN --> REARMING : clean read with a zero report
        UNKNOWN --> UNTRUSTED : fault
        UNKNOWN --> READY : one read completes rearm (vetoed)
        UNTRUSTED --> UNTRUSTED : fault (same epoch) or no zero report
        UNTRUSTED --> REARMING : clean read with a zero report
        UNTRUSTED --> READY : one read completes rearm (vetoed)
        REARMING --> REARMING : clean read, counts grow
        REARMING --> READY : 2 zero reports and 512 clean samples (vetoed)
        REARMING --> UNTRUSTED : fault, stale 3.0 s or stall 1.5 s
        READY --> READY : clean read, report at most 3.0 s old - TRUSTED
        READY --> UNTRUSTED : fault or stale 3.0 s
    }

    class UNKNOWN normal
    class REARMING normal
    class READY success
    class UNTRUSTED failure
    class Stopped muted
```

A **fault** is any of: a rejected packet or skipped framing byte (`corrupt_packet`),
`POOR_SIGNAL=200` (`no_contact`), any other nonzero `POOR_SIGNAL` (`contact_contaminated`), or a
clock that is not finite or went backwards (`clock_invalid`). A **clean read** is one with no
fault and no timing fault for the current state. An idle read (no bytes) runs only the timing
checks.

| From | Read | Verdict for this read | To | Code |
|---|---|---|---|---|
| (start) | `start()`: `reset()`, new session, epoch 0 | — | UNKNOWN | `thinkgear_health.py:208`; `thinkgear.py:458` |
| any | `stop()` or a lost port: `invalidate()`, same session | — | UNKNOWN (stopped) | `thinkgear_health.py:214`; `thinkgear.py:509`, `:541` |
| UNKNOWN | clean, no zero report | vetoed | UNKNOWN | `:300-301` |
| UNKNOWN or UNTRUSTED | clean, at least one zero report | vetoed | REARMING. Counts every zero in the read, and only the samples **after** the first zero | `:291-299` |
| UNKNOWN or UNTRUSTED | clean, and that one read already has 2 zeros and 512 samples after the first zero | vetoed | READY | `:299` via `_maybe_ready` `:325-329` |
| UNTRUSTED | clean, no zero report | vetoed | UNTRUSTED (reason unchanged, except `unknown_contact` when no contact report has come yet in the session) | `:486-498` |
| any but UNTRUSTED | fault | vetoed | UNTRUSTED, counters cleared, epoch + 1 | `:289-290`, `_enter_untrusted` `:351-357` |
| UNTRUSTED | fault | vetoed | UNTRUSTED, counters cleared, **same epoch** | `:352-353` |
| REARMING | clean | vetoed | REARMING, or READY once 2 zeros and 512 samples are counted | `:302-306` |
| REARMING or READY | no zero report for more than 3.0 s (`contact_stale`) | vetoed | UNTRUSTED | `_timing_fault` `:334-336` |
| REARMING | no bytes for more than 1.5 s (`transport_stalled`) | vetoed | UNTRUSTED | `:337-339` |
| READY | clean | **trusted** | READY | `:307-311` |

The thresholds are module constants (`:79-89`): `CONTACT_TTL_S = 3.0`, `REARM_GOOD_REPORTS = 2`,
`REARM_CLEAN_SAMPLE_S = 1.0` (512 samples at 512 Hz) and `TRANSPORT_STALL_S = 1.5`. They are
still engineering choices, not measured values (ADR decision 4).

**Where the code differs from the spec's state table** ([spec §3](../specs/thinkgear-hardware-qualification.md#state-table)):

1. **One read can go straight to READY.** The spec draws UNKNOWN → REARMING on the first zero.
   The code jumps to READY in a single read that already holds 2 zeros and 512 samples after the
   first one. That read is still vetoed. The spec's prose allows this ("two good reports in one
   large serial batch"), but its table does not show it.
2. **Leaving UNTRUSTED needs only a zero report.** The spec's row says "one good report; clean
   valid raw". The code moves to REARMING on a fault-free read with a zero report, even if that
   read has no raw samples. Raw samples are still needed later, to reach READY.
3. **A fault while UNTRUSTED does not start a new epoch.** The epoch goes up only when the
   source enters UNTRUSTED from another state. The counters are cleared either way. So the
   detector reset in Figure 2 happens once per fault episode, not once per bad read.
4. **The stall check runs only while REARMING.** In READY, a silent link is caught by the 3.0 s
   contact timeout, and by `IntegrityGuard`'s own stall check, which closes the stream gate.
   The 1.5 s health stall does not apply there.
5. **There is no timeout before the first zero.** The stale check runs only in REARMING and
   READY. UNKNOWN and UNTRUSTED do not need one, because nothing is trusted in those states.
6. **A late zero cannot rescue its own read.** The timing check runs before the read's own
   reports are counted (`:271`, then `:283-286`). A READY read whose zero arrives 3.1 s after
   the previous report is judged stale and moves to UNTRUSTED.
7. **A bad clock is its own fault in every state** (`clock_invalid`). The spec mentions it in
   prose, but its table has no row for it.
8. **Stop and start do different things.** `stop()` or a lost port calls `invalidate()`: back
   to UNKNOWN, with the same session. `start()` calls `reset()`: a new session. The spec's last
   row combines the two.
9. **Any skipped framing byte taints the read.** The spec says a lone extra byte "need not equal
   a dropped sample but may conservatively veto". The code takes the conservative choice every
   time.

Items 1, 2, 3, 5, 6, 8 and 9 were checked by calling `ThinkGearHealth` directly with
synthetic `PacketReport` sequences on `2c5480d0`. Item 4 was checked by idling 1.6 s in
REARMING (moves to UNTRUSTED) and in READY (stays READY, then moves to UNTRUSTED at 3.1 s).
Item 7 was checked with a clock that went backwards in UNKNOWN.

## Figure 4 — As built: one serial read

```mermaid
flowchart TB
    classDef normal  fill:#f5f0ff,stroke:#a78bfa,stroke-width:1.5px,color:#20212b
    classDef success fill:#ecfdf5,stroke:#43a780,stroke-width:1.5px,color:#065f46
    classDef failure fill:#fff1f2,stroke:#fb7185,stroke-width:1.5px,color:#9f1239
    classDef muted   fill:#f4f4f6,stroke:#8c91a0,stroke-width:1px,stroke-dasharray:4 3,color:#3d4150

    R1[ThinkGearSource.read<br/>at most 64 KiB]:::normal
    R1 --> R2{any bytes?}
    R2 -->|no| ID[observe_idle<br/>timing check only]:::normal
    ID --> NB[return None]:::muted
    R2 -->|yes| R3[snapshot reject + skip counters<br/>parser.feed<br/>one PacketReport per packet]:::normal
    R3 --> R4[observe_batch<br/>walk packets in wire order<br/>count zero and nonzero reports]:::normal
    R4 --> R5{fault, in priority order:<br/>reject or skipped byte,<br/>POOR_SIGNAL 200, other nonzero,<br/>then timing: stale,<br/>stall, bad clock}
    R5 -->|yes| R6[UNTRUSTED<br/>counters cleared<br/>epoch +1 unless already untrusted]:::failure
    R5 -->|no| R7{state at the<br/>start of the read}
    R7 -->|UNKNOWN or UNTRUSTED<br/>with a zero report| R8[REARMING: count zeros<br/>and samples after the first zero]:::normal
    R7 -->|REARMING| R9[add zeros and samples]:::normal
    R7 -->|READY| R10[trusted read]:::success
    R7 -->|UNKNOWN or UNTRUSTED<br/>no zero report| R16[vetoed, state unchanged]:::failure
    R8 --> R11{2 zeros and<br/>512 samples?}
    R9 --> R11
    R11 -->|yes| R12[READY, but this<br/>read stays vetoed]:::failure
    R11 -->|no| R13[vetoed, keep rearming]:::failure
    R6 --> R14{raw samples<br/>in the read?}
    R10 --> R14
    R12 --> R14
    R13 --> R14
    R16 --> R14
    R14 -->|yes| R15[SampleBlock, and its BatchHealth<br/>kept for health_for, last 8 blocks]:::normal
    R14 -->|no| NB
```

This is `ThinkGearSource.read` (`thinkgear.py:465`) and `ThinkGearHealth.observe_batch`
(`thinkgear_health.py:237`). The parser counters are read before and after `feed`, and the
differences are the read's reject and skipped-byte counts (`thinkgear.py:478-490`). Faults are
ranked in the order shown (`thinkgear_health.py:269-281`). A read with no raw samples returns
no block, but its health still moves the state and the epoch. The next block's verdict then
carries that change, so a fault in a sample-less read still causes the detector reset in
Figure 2.

## Figure 5 — As built: the gate stack for a ThinkGear block

```mermaid
flowchart LR
    classDef normal  fill:#f5f0ff,stroke:#a78bfa,stroke-width:1.5px,color:#20212b
    classDef success fill:#ecfdf5,stroke:#43a780,stroke-width:1.5px,color:#065f46
    classDef failure fill:#fff1f2,stroke:#fb7185,stroke-width:1.5px,color:#9f1239
    classDef muted   fill:#f4f4f6,stroke:#8c91a0,stroke-width:1px,stroke-dasharray:4 3,color:#3d4150

    SB[SampleBlock<br/>from ThinkGearSource]:::normal --> IG[IntegrityGuard.read<br/>records the source's<br/>health_for the raw block<br/>beside the emitted one]:::normal
    IG --> SH[SourceHealthGate.update]:::normal
    SH --> IN[inner: IntegrityGate<br/>around SignalQualityMonitor]:::normal
    SH --> HF[guard.health_for block]:::normal
    IN --> V{health trusted<br/>AND inner gate open?}
    HF --> V
    HF --> K{session or epoch changed,<br/>or first trusted block<br/>after an untrusted one?}
    K -->|yes| RST[reset_detector_state<br/>for the pipeline]:::normal
    V -->|yes| OK[overall from the<br/>quality monitor;<br/>events may pass]:::success
    V -->|no| BAD[overall BAD<br/>suppress_events<br/>reason: stream or quality]:::failure
    ERR[no verdict, unknown block,<br/>or the inner gate or<br/>lookup raised]:::muted -.->|counts as untrusted| V
```

`SourceHealthGate.update` (`source_gates.py:174`) runs the inner `IntegrityGate` and looks up
the verdict for this exact block (`guard.health_for`). The gate is closed unless the verdict is
trusted **and** the inner gate is open (`:220`). A block with no verdict, or a failure in either
lookup, counts as untrusted. A change in `(session, epoch)`, or the first trusted block
after an untrusted one, sets `reset_detector_state` (`:191-199`). Transport reasons (`corrupt_packet`, `transport_stalled`, `clock_invalid`,
`:77`) are filed as `stream` refusals. Contact reasons are filed as `quality`.

## Figure 6 — Gate dependencies, #827 to #833

```mermaid
flowchart LR
    classDef success fill:#ecfdf5,stroke:#43a780,stroke-width:1.5px,color:#065f46
    classDef failure fill:#fff1f2,stroke:#fb7185,stroke-width:1.5px,color:#9f1239
    classDef muted   fill:#f4f4f6,stroke:#8c91a0,stroke-width:1px,stroke-dasharray:4 3,color:#3d4150
    classDef review  fill:#fff7e6,stroke:#d9a43a,stroke-width:2px,color:#5c3d00

    subgraph E[Epic #826 - every issue still OPEN on 2026-11-13]
        G0[G0 #827<br/>maintainer<br/>DECIDED 2026-11-13<br/>ADR accepted]:::success
        G1a[G1a #828<br/>pure health state<br/>IMPLEMENTED<br/>local branch<br/>not merged]:::review
        G1b[G1b #829<br/>compose the gates<br/>IMPLEMENTED<br/>local branch<br/>not merged]:::review
        G2a[G2a #830<br/>field-test parity<br/>IMPLEMENTED<br/>local branch<br/>not merged]:::review
        G2b[G2b #831<br/>diagnostics, docs,<br/>Linux preflight<br/>IMPLEMENTED 2026-11-27<br/>no hardware run]:::review
        G3[G3 #832<br/>human + device<br/>needs a unit<br/>NOT STARTED]:::muted
        G4[G4 #833<br/>maintainer<br/>claims decision<br/>NOT STARTED]:::muted
        G0 -->|approved| G1a --> G1b --> G2a --> G2b --> G3 --> G4
        G1b --> G2b
    end
```

Issue states were read from GitHub on 2026-11-13: #826 to #833 are all still **open**. The G0
decision is recorded as a maintainer comment on #827 (2026-11-13), and the ADR status now reads
Accepted. #828, #829 and #830 are implemented on the stacked local branches named at the top of
this page. They are not on `origin` and not merged into `main`. #831 depends on #829 and #830,
which are implemented but not merged. #832 needs a physical unit and a person; a cloud agent
cannot run it.

Update, 2026-11-27: #828, #829 and #830 have since been merged into `main` and closed, and #831
is implemented and awaiting review (the G2b box). The rest of the figure and the paragraph above
are the 2026-11-13 snapshot. Nothing here has been run on a physical headset.

## Keeping this page true

The line numbers point at `97206fb8`. A rebase or merge can move them. Before relying on them,
rerun the checks they rest on:

```sh
grep -n "source_gates\." src/yazses/biosignal/cli_impl.py src/yazses/biosignal/runner.py
grep -n "def _timing_fault\|def _enter_untrusted\|def _maybe_ready" src/yazses/biosignal/thinkgear_health.py
```

If `check-source` starts to gate on source health, or `FieldTestSession` stops being built from
the guard, update Figure 1 and the notes under it.
