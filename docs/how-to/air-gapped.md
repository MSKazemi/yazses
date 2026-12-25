---
title: Running YazSes fully air-gapped
description: Which model files YazSes needs, how to move them to a machine with no network, and how to prove for yourself that nothing tries to phone home.
---

# Running fully air-gapped

YazSes transcribes on-device, so an air-gapped machine is a supported case rather
than a workaround. The only thing that ever needs the network is **fetching a model
once**, and this page shows how to do that elsewhere and carry it across — and how
to verify the claim rather than take it on trust.

!!! info "Verified on"

    Ubuntu 24.04 · Python 3.14 · YazSes 2.18.2 (Aug 2026) · faster-whisper, int8 CPU.
    Every command below was run there; output may differ in later versions.

## What actually needs the network

| Thing | When | Air-gapped answer |
|---|---|---|
| The Whisper model | first use of each model | copy the cache directory |
| Diarization models | only when you run `yazses transcribe --download-models` | copy the data directory |
| The latency governor's second model (`[latency]`, default `tiny.en`) | the first time a busy CPU calls for it | run `yazses model download tiny.en`, then copy the cache |
| The package itself | install | `pip download` on a connected machine |
| Optional feature models (read-back voice, camera face model, Parakeet/Moonshine, Cocktail voiceprint) and feature packages | first enable / first use | enable and use each once on the connected machine, then copy the caches |
| **Anything else** | never, unless you enable `[general] update_check` | — |

There is no telemetry, no update check on the dictation path, and no cloud
inference. The one place a remote endpoint can be configured — the optional LLM
cleanup — **refuses a non-loopback address** unless you explicitly opt out with
`[filters.disfluency] llm_allow_remote_endpoint`, and `yazses doctor` reports it
as a WARN for as long as that is on.

## Step 1 — fetch the models on a connected machine

Install YazSes there, then pull each model you want by using it once:

```bash
yazses transcribe some-recording.wav --model base.en
yazses transcribe --download-models      # only if you want --diarize
```

Confirm where they landed:

```bash
yazses doctor | grep -i "model cache"
```

```
  [OK] Model cache: /home/mohsen/.cache/huggingface/hub
```

```bash
du -sh ~/.cache/huggingface/hub/models--Systran--faster-whisper-base.en
```

```
141M	/home/mohsen/.cache/huggingface/hub/models--Systran--faster-whisper-base.en
```

## Step 2 — carry the model folders across

```bash
# on the connected machine (Linux paths)
tar czf yazses-models.tar.gz \
    -C ~ .cache/huggingface/hub \
    .local/share/yazses/diarization \
    .local/share/yazses/tts \
    .cache/yazses/models
```

Drop a line for any feature you never enable, because tar reports an error for a path that
does not exist (it still writes the archive). The lines are: the speech cache
(`.cache/huggingface/hub`); the diarization models, only for `--diarize`
(`.local/share/yazses/diarization`); the Read-Back voice, Kokoro
(`.local/share/yazses/tts`, from `src/yazses/tts/download.py`); and the intent-routing GGUF
and camera face model (`.cache/yazses/models`, from `src/yazses/commands/model_manager.py`
and `src/yazses/gaze/download.py`). On macOS and Windows these folders are elsewhere:
`yazses model list` prints where each non-speech model is.

!!! note "Not covered by the verification above"

    The `tts` and `.cache/yazses/models` lines, and the instruction to drop unused lines, were
    taken from the source and were not run on the page's machine. Only the speech and
    diarization lines were.

```bash
# on the air-gapped machine
tar xzf yazses-models.tar.gz -C ~
```

Sizes, so you can pick media: `tiny.en` 78 MB, `base.en` 148 MB, `small.en` 486 MB
on disk; the diarization pair is about 45 MB.

## Step 3 — install the package without a network

On the connected machine, matching the target's Python version and architecture:

```bash
pip download yazses -d yazses-wheels
```

On the air-gapped machine:

```bash
pip install --no-index --find-links yazses-wheels yazses
```

!!! warning "`evdev` builds from source on Linux"

    It publishes **no wheels at all**, so `pip download` fetches an sdist and the
    target machine needs a compiler and kernel headers — `build-essential
    python3-dev` on Debian/Ubuntu. This catches people out precisely because every
    other dependency is a wheel.

## Step 4 — prove it does not phone home

Do not take this page's word for it. Every model loader asks for a cached snapshot
first and only falls back to downloading if that fails, so setting the hub offline is a
real test rather than a placebo. Note that `HF_HUB_OFFLINE=1` also *disables* that
fallback: with it set, a model that is not already on disk fails instead of being fetched,
which is the behaviour an air-gapped machine wants and the reason this check means
something.

```bash
HF_HUB_OFFLINE=1 python3 -c "
import soundfile as sf, dataclasses
from yazses.config import SttConfig
from yazses.stt.factory import build_engine
eng = build_engine(dataclasses.replace(SttConfig(), model='base.en'))
a, sr = sf.read('clip.wav', dtype='float32')
print(eng.transcribe(a, sr)[:60])"
```

Real output:

```
And so my fellow Americans, ask not what your country can do
```

Stronger, and the one worth doing if it matters to you — watch the syscalls:

```bash
sudo strace -f -e trace=network -o /tmp/net.log yazses transcribe clip.wav
grep -c "connect(" /tmp/net.log
```

Strongest — take the interface down and dictate:

```bash
sudo ip link set <iface> down
yazses restart && yazses status
```

## What to turn off

Nothing on the dictation path reaches out. Two optional settings would, if enabled:

```toml
[filters.disfluency]
llm_enabled = false                # or point it at 127.0.0.1 and keep the guard on

[general]
update_check = false               # the default
```

Leave `[general] update_check` at its default, `false`: it is the only thing in
YazSes that reaches out on its own, and only if you turned it on (`yazses features
enable update-check`). `yazses update` contacts PyPI, GitHub Releases or the Snap
Store (and, for a Windows install, the Chocolatey, winget or Scoop index) only when you
run it.

## What is not covered here

- **`yazses update` on an air-gapped machine** has no offline path; upgrade by
  repeating step 3 with newer wheels.
- **A genuinely disconnected machine was not used for this page.** The verification
  above was done with the hub forced offline and the model cache in place, which
  exercises the same code path — but nobody unplugged a cable. If you run YazSes on
  a real air-gapped system,
  [tell us what happened](https://github.com/MSKazemi/yazses/issues).
