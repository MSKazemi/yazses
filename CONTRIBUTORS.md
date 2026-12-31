# Contributors 💛

YazSes is built by its community. **Everyone who lands a merged PR is added here** — code, docs,
translations, a mic entry, a showcase, anything. Thank you for making it better.

**Code is not the only contribution that counts.** A design review that changes a decision before
it is built is worth more than most patches, and it leaves no diff to point at — so those are
credited too, in their own section below.

## Maintainer
- [@MSKazemi](https://github.com/MSKazemi) — creator & maintainer

## Design review & research

Reviewers whose analysis changed the design. No merged PR required — the contribution is the
argument, and the record of it is the decision it altered.

- [@YossiMH](https://github.com/YossiMH) — found that the cross-platform contract pinned
  implementation parity but not *meaning*, and that a golden contract generated from the code
  under test cannot detect a rule that erases a distinction ([#98](https://github.com/MSKazemi/yazses/issues/98)).
  Adopted as **ADR-MOB-008 §8** and shipped as `contract/semantic/`, which found five
  meaning-destroying bugs on its first run ([#146](https://github.com/MSKazemi/yazses/issues/146))
  while all 191 parity vectors were green. Also raised the agency-preserving uncertainty
  invariant for graded EMG activation ([#103](https://github.com/MSKazemi/yazses/issues/103)).
  Since then, specified a **pre-recruitment corpus gate** for the dysfluent-speech study
  ([#255](https://github.com/MSKazemi/yazses/issues/255)) — a paired error taxonomy that
  separates destructive semantic transformations from benign cleanup, run over a frozen
  SEP-28k sample with byte-identical input to both conditions, so the filter can be checked
  against real disfluent speech before anyone is asked to donate their time. It converted an
  issue that read "needs participants someday" into one with a runnable checkpoint, and the
  protocol is now the shape of the issue rather than an appendix to it.

- [@greatlord](https://github.com/greatlord) (Magnus Olsen) — found that dictation on
  Wayland silently drops `å`, `ä`, `ö` and every other non-ASCII character, and correctly
  placed the cause at the injector rather than the recogniser: ydotool presses keycodes
  against the active layout, and a character with no keycode has nothing to press
  ([#314](https://github.com/MSKazemi/yazses/discussions/314) →
  [#329](https://github.com/MSKazemi/yazses/issues/329)). This one contradicted a promise
  the project already makes — `[stt] language` is supported, Whisper transcribes Swedish
  correctly, and 28 locales ship — so a non-English user was understood and then watched
  their own alphabet disappear, with nothing erroring. Did not stop at the report: built
  [`fake-ydotool`](https://github.com/greatlord/fake-ydotool), a working proof that
  `libxkbcommon` + `/dev/uinput` can inject arbitrary Unicode where ydotool declines to,
  and offered to dual-license it. The demonstration is what turned "we should replace the
  injector" from an aspiration into a decided fix direction.

- [@LE-VAI](https://github.com/LE-VAI) — independently built the same EMG activation pipeline
  (envelope → TKEO → dual thresholds → calibrated levels) in `access-input`, recorded the
  convergence, and showed that the daemon's two channels — threshold-crossing episodes and the
  audio window as a witness of intent — make a false-activation rate measurable
  ([#140](https://github.com/MSKazemi/yazses/issues/140)).

## Testing & field reports

Running an unproven build on your own machine and writing down exactly what happened.
This project had **three supported platforms and hardware for one of them**, so for a
long time the macOS and Windows builds were correct only in the sense that nobody had
disproved them. These reports are what turned that into evidence — and two of them
found defects that no amount of reading the code here would have surfaced.

- [@happytester-funbugs](https://github.com/happytester-funbugs) (Tanya Martin-McClellan) —
  the first person to take the macOS build all the way through, on an M2 running
  Tahoe: both `.dmg` routes and Homebrew, Gatekeeper, the permission panes, and
  `doctor` output at every step ([#182](https://github.com/MSKazemi/yazses/issues/182),
  [#241](https://github.com/MSKazemi/yazses/issues/241),
  [#6](https://github.com/MSKazemi/yazses/issues/6)). The report that mattered most was
  the one that looked like three separate bugs — Accessibility granted and enabled, the
  dictation key dead everywhere, and YazSes absent from the Microphone pane with no way
  to add it. It is one cause: a `CGEventTap` needs **Input Monitoring** as well as
  Accessibility on macOS 10.15+, and YazSes never asked for it, so nothing ever recorded
  and macOS never showed the microphone prompt that puts an app in that list. Reported
  carefully enough — with the state of each toggle, not just "it doesn't work" — that
  the cause was findable without a Mac.
- [@AtmanActive](https://github.com/AtmanActive) — the first bug report from a real user
  outside the project ([#310](https://github.com/MSKazemi/yazses/issues/310)): a crash on
  first run that turned out to be a firewall blocking the model download, i.e. the
  offline-first tool failing at the one moment it is not yet offline.
- [@slegarraga](https://github.com/slegarraga) (Sebastian Legarraga) — ran the Homebrew
  cask route end to end on an Apple M4, the route this project had marked "never
  executed", and found that Homebrew's new tap-trust gate makes the **documented
  one-liner fail for every new user** without `brew trust`
  ([#182](https://github.com/MSKazemi/yazses/issues/182)); and found that the tap's
  cask still uses the deprecated `depends_on macos:` string form, with the fix written and
  verified ([homebrew-yazses#1](https://github.com/MSKazemi/homebrew-yazses/pull/1) — open,
  and it turns out it could not have held there: the release workflow copies
  `packaging/homebrew/yazses.rb` over the tap's cask on every tag, so a downstream copy
  cannot carry a fix). Notably declined to claim `doctor` output that could not be captured
  from a sandbox — a report that says where it stops is worth more than one that guesses.
- [@hoti-code](https://github.com/hoti-code) — ran the Homebrew cask on an M5 and reported
  every symptom precisely: no Accessibility, Input Monitoring or Microphone prompt, no
  menu-bar icon, a dead hotkey, and `doctor` unable to name its own version
  ([#318](https://github.com/MSKazemi/yazses/pull/318)). They read as the two macOS fixes
  having failed. They were not — the tap had been serving **2.18.2 since 2026-08-13**, so
  the build predated both. The report is what surfaced a distribution channel frozen for
  seventeen releases that no dashboard was reporting, because the drift watch compares
  against the previous release and a permanently-stale channel is its own baseline. A
  faithful list of symptoms was worth more here than a diagnosis would have been.

- [@fall-water-zxc](https://github.com/fall-water-zxc) — took the Scoop manifest through a
  clean Windows 11 machine, the step [#79](https://github.com/MSKazemi/yazses/issues/79) had
  been blocked on for a month, and proved two things nobody knew: `scoop install` works, and
  `yazses update --check` correctly self-identifies as `via scoop` — a branch of
  `system/updater.py` that had never been executed by anything. Then hit a wall and
  **reproduced it on pipx before filing it**, which is what proved it was not Scoop's fault
  ([#330](https://github.com/MSKazemi/yazses/issues/330)). The report is worth more than the
  two symptoms in it: chasing them down found that `platform/windows/ipc.py` declares its
  *own* `IpcUnreachableError`, unrelated to the one `cli.py` catches, so **14** error
  handlers across `status`, `stop`, `doctor`, `logs` and the tray are dead code on Windows —
  which is a good deal of why Windows has felt rougher than the other two platforms without
  anyone being able to say why.
- [@visheshbpatel](https://github.com/visheshbpatel) (Vishesh Patel) — the first end-to-end
  Windows 11 report on this project: the whole procedure written down rather than a verdict,
  with the model, compute type, injection backend and the four applications tried
  ([#183](https://github.com/MSKazemi/yazses/issues/183)). The one warning reported almost as
  a footnote — that YazSes had not set itself to start at login — turned out to be a real
  defect, and one only visible from that end: `yazses start` installs the login entry *after*
  the line that raises on Windows, so it never gets there. Read together with #330 it is the
  same bug seen from the opposite side, and neither report alone would have shown that.

## Contributors
- [@Adharsh75r](https://github.com/Adharsh75r) (Adharsh Narayan) — Windows 11 showcase entry:
  dictation into the terminal, VS Code, email and the browser while debugging and writing
  documentation ([#547](https://github.com/MSKazemi/yazses/pull/547))
- [@Akgithub2028](https://github.com/Akgithub2028) (Aayaann Kausar) — the **first real entry**
  on the known-good microphone list, which had been asking for one since it was created: the
  Dell Inspiron 15 3520 built-in on Ubuntu 24.04 / GNOME Wayland, measured rather than guessed
  ([#333](https://github.com/MSKazemi/yazses/pull/333)). Recorded the half that makes the page
  worth having — the distance it held speech at and the room noise it rejected — instead of
  "works fine"
- [@alphan3231](https://github.com/alphan3231) (Alphan Özcan): contract cases for double
  negation, stutter versus intended repetition and self-correction scope
  ([#1023](https://github.com/MSKazemi/yazses/pull/1023),
  [#1027](https://github.com/MSKazemi/yazses/pull/1027),
  [#1024](https://github.com/MSKazemi/yazses/pull/1024)), and privacy tests for home-path
  redaction and the daemon log ([#1026](https://github.com/MSKazemi/yazses/pull/1026),
  [#1028](https://github.com/MSKazemi/yazses/pull/1028))
- [@2D00M6](https://github.com/2D00M6) — native-speaker review of the German page: reworded the
  machine-assisted draft so it reads naturally, and promoted `de` from a generator-owned draft to
  a human-owned translation so it can no longer be silently overwritten
  ([#337](https://github.com/MSKazemi/yazses/issues/337) →
  [#729](https://github.com/MSKazemi/yazses/pull/729))
- [@4nmus](https://github.com/4nmus) — Russian README translation, the project's first in
  Cyrillic script
- [@AmothissacrajT](https://github.com/AmothissacrajT) (Amoth issac raj) — Ubuntu 24.04 (X11) showcase
  entry: dictation into bash, VS Code and GNOME Text Editor with both an external and the
  built-in microphone, and a note on the voice-level setting
  ([#546](https://github.com/MSKazemi/yazses/pull/546))
- [@Ash-Isha](https://github.com/Ash-Isha)
- [@auroraxo](https://github.com/auroraxo) (Aurora) — found that **two different classes
  called `IpcUnreachableError`** existed with no relationship between them, so the fourteen
  `except IpcUnreachableError:` handlers in `cli.py` — plus the tray, the MCP server and the
  Windows lifecycle — were dead code on Windows while behaving correctly on Linux and macOS
  ([#330](https://github.com/MSKazemi/yazses/issues/330) →
  [#360](https://github.com/MSKazemi/yazses/pull/360)). Also found the `SIGKILL` guard that
  was *unreachable* rather than missing, because Python evaluates an argument before the
  call that would have returned early. Both defects were Windows-only and both causes were
  plain Python, and the thirteen tests that come with the fix prove them on Linux — including
  the one that asserts the Linux force-kill sequence is unchanged, so a platform fix could not
  quietly weaken the platform it was not about. Has since opened the Persian programme's
  first slices: the conservative Persian normaliser
  ([#554](https://github.com/MSKazemi/yazses/pull/554)), 35 hand-written Persian and RTL
  vectors for the portable contract ([#552](https://github.com/MSKazemi/yazses/pull/552)),
  the reproducible Persian benchmark harness
  ([#558](https://github.com/MSKazemi/yazses/pull/558)) and its pinned FLEURS and Common
  Voice corpus adapters ([#559](https://github.com/MSKazemi/yazses/pull/559)); then the
  FA-05 model comparison that runs on them: an auditable Hugging Face → CTranslate2
  conversion ([#570](https://github.com/MSKazemi/yazses/pull/570)) and archived result cells
  for large-v3-turbo, a Persian fine-tune and the Common Voice domain shift
  ([#571](https://github.com/MSKazemi/yazses/pull/571),
  [#573](https://github.com/MSKazemi/yazses/pull/573),
  [#576](https://github.com/MSKazemi/yazses/pull/576))
- [@bferanmi806-sketch](https://github.com/bferanmi806-sketch) (Enoch) — the first
  device-level test of the Android model verifier, run on a real device or emulator
  against a bundled asset
  ([#674](https://github.com/MSKazemi/yazses/issues/674) →
  [#1008](https://github.com/MSKazemi/yazses/pull/1008))
- [@bhuvanvkunte-ux](https://github.com/bhuvanvkunte-ux) — Windows 11 showcase entry: dictation
  into Notepad, Chrome, VS Code and PowerShell with a built-in microphone and an Indian English
  accent, including the note that a few words came out wrong
  ([#956](https://github.com/MSKazemi/yazses/pull/956))
- [@codeman101](https://github.com/codeman101) (Frank Greico) — measured how much the GPU cache state changes
  the first decode, and added the first-versus-warm comparison to the accelerator research note.
- [@doeil1614-ops](https://github.com/doeil1614-ops) — native-speaker review of the Korean
  page, read in full against the English source and `i18n/glossary.yml`, with commands, code,
  the project name and the contributor-wall markup deliberately left untouched
  ([#346](https://github.com/MSKazemi/yazses/issues/346) →
  [#365](https://github.com/MSKazemi/yazses/pull/365))
- [@fall-water-zxc](https://github.com/fall-water-zxc) — Windows 11 showcase entry:
  dictation into Notepad, the browser, the terminal and VS Code, with a laptop's
  built-in microphone and not sitting close to it
  ([#328](https://github.com/MSKazemi/yazses/pull/328)); the Discord profile
  `examples/config.discord.toml`, run end to end in Discord web on Windows 11 with a check
  that its hotkey clears Discord's own keybinds
  ([#228](https://github.com/MSKazemi/yazses/issues/228) →
  [#590](https://github.com/MSKazemi/yazses/pull/590)); also see
  **Testing & field reports** above
- [@filip-dzivy](https://github.com/filip-dzivy) — split pull-request CI into a fast lane and
  a full cross-platform lane, so a docs-only PR stops spending about four runner-hours on a
  matrix it cannot affect, and added `ci-gate`, the single stable status a branch rule can
  require ([#535](https://github.com/MSKazemi/yazses/issues/535) →
  [#603](https://github.com/MSKazemi/yazses/pull/603)). Checked it the hard way: broke the
  change seven different ways and confirmed each one turned a test red
- [@Guruharishb](https://github.com/Guruharishb) — native-speaker review of the Tamil
  page (`docs/ta/index.md`), extending it well past a wording pass to full parity with
  the current English docs site — the "Why YazSes", use-cases, "when not to use it",
  "how it works" and FAQ sections the original machine draft never had
  ([#351](https://github.com/MSKazemi/yazses/issues/351) →
  [#363](https://github.com/MSKazemi/yazses/pull/363))
- [@HarshRajSinghania](https://github.com/HarshRajSinghania) (Harsh Raj Singhania) — synced the
  AI-optional/cost-safety wording from #453 into the already-English contributor blocks on the
  Hindi and Russian landing pages, without touching the translated prose
  ([#476](https://github.com/MSKazemi/yazses/issues/476) →
  [#477](https://github.com/MSKazemi/yazses/pull/477))
- [@HeaTTap](https://github.com/HeaTTap)
- [@jackie-cqz](https://github.com/jackie-cqz)
- [@jayavandhiniMK](https://github.com/jayavandhiniMK) (Jayavandhini M K) — Windows 11
  showcase entry ([#317](https://github.com/MSKazemi/yazses/pull/317))
- [@laurash96](https://github.com/laurash96) (Laura Saldarriaga Higuita) — native-speaker
  review of the Spanish page: restored the "by default" qualifier the draft had dropped from
  the offline/privacy claims, fixed register and regional neutrality, and promoted `es` from
  a generator-owned draft to a human-owned translation so it can no longer be silently
  overwritten ([#339](https://github.com/MSKazemi/yazses/issues/339) →
  [#474](https://github.com/MSKazemi/yazses/pull/474))
- [@lntutor](https://github.com/lntutor)
- [@loneicewolf](https://github.com/loneicewolf) — native-speaker review of the Swedish page:
  reworded the machine-assisted draft so it reads naturally, and promoted `sv` from a
  generator-owned draft to a human-owned translation so it can no longer be silently
  overwritten ([#350](https://github.com/MSKazemi/yazses/issues/350) →
  [#728](https://github.com/MSKazemi/yazses/pull/728))
- [@Maqbool61](https://github.com/Maqbool61)
- [@MarekMnahoncak](https://github.com/MarekMnahoncak) — the CI change classifier: a
  standard-library script that maps a pull request's changed paths to CI scopes and fails safe
  toward *more* validation, with guards that fail when a new top-level tree or a new
  path-filtered workflow has no classification decision
  ([#534](https://github.com/MSKazemi/yazses/issues/534) → [#594](https://github.com/MSKazemi/yazses/pull/594))
- [@matinkalanigha-pixel](https://github.com/matinkalanigha-pixel) — native-speaker review of the
  Persian page, adding the per-operating-system install steps and first-launch warnings.
- [@mercael91](https://github.com/mercael91) — went after the FreeBSD CI job nobody had looked
  at, which is how we learned the BSD backend had never once been executed
  ([#306](https://github.com/MSKazemi/yazses/issues/306)); and brought the Logseq app
  profile, the one that made the probe harness reach AppImage apps
  ([#309](https://github.com/MSKazemi/yazses/pull/309)); and proposed pinning the structure of the paper-v2 manuscript with a test
  so a destructive rewrite of its entry point is caught — the merged guard checks that every
  include resolves, no section file is left out and every citation key is defined
  ([#532](https://github.com/MSKazemi/yazses/issues/532) → [#591](https://github.com/MSKazemi/yazses/pull/591))
- [@Mr-Neutr0n](https://github.com/Mr-Neutr0n) — the VS Code app profile
  ([#43](https://github.com/MSKazemi/yazses/issues/43)), the project's first Electron editor
  and the one most people asked for
- [@mrCabez](https://github.com/mrCabez) — native-speaker review of the Italian page:
  replaced the draft's calques ("nessun percorso verso il cloud", "la tua macchina") with
  natural phrasing, kept dictation distinct from voice commands as the glossary asks, and
  pointed out that Tier-1 voice-command grammars exist only for English and Mandarin
  ([#344](https://github.com/MSKazemi/yazses/issues/344) → [#595](https://github.com/MSKazemi/yazses/pull/595))
- [@musabustun](https://github.com/musabustun) (Musab Yusuf Üstün) — native-speaker review of
  the Turkish page, and the one that caught a real mistranslation rather than only phrasing:
  the hero line described YazSes as a *sesli yazdırma servisi*, which a Turkish reader parses
  as a voice-triggered **printing** service — corrected to *sesli dikte servisi*, matching the
  page's own "Dikte" heading
  ([#354](https://github.com/MSKazemi/yazses/issues/354) →
  [#372](https://github.com/MSKazemi/yazses/pull/372))
- [@nuthakkikeerthi](https://github.com/nuthakkikeerthi) — reworded the second sentence of the
  Telugu page's opening so it says plainly that the key is pressed, held and then released, and
  that the words are typed as text into the app in use
  ([#668](https://github.com/MSKazemi/yazses/pull/668))
- [@Parinitha-26](https://github.com/Parinitha-26)
- [@Prithvi4904](https://github.com/Prithvi4904) — first README translation (Hindi), and the
  language switcher that makes every later translation reachable
- [@Ptraaah](https://github.com/Ptraaah) — native-speaker review of the Indonesian page: reworded the
  machine-assisted draft so it reads naturally, and promoted `id` from a generator-owned draft to a
  human-owned translation so it can no longer be silently overwritten
  ([#343](https://github.com/MSKazemi/yazses/issues/343) →
  [#743](https://github.com/MSKazemi/yazses/pull/743))
- [@sahanaekin7-crypto](https://github.com/sahanaekin7-crypto) — reviewed the Tamil page
  (`docs/ta/index.md`) and improved its wording and grammar for clarity and consistency,
  then took the draft marker off ([#549](https://github.com/MSKazemi/yazses/pull/549))
- [@sameer8945](https://github.com/sameer8945) — Windows 11 showcase entry: dictation into
  VS Code, PowerShell and the browser while coding
  ([#391](https://github.com/MSKazemi/yazses/pull/391))
- [@shashiharanramvanam-crypto](https://github.com/shashiharanramvanam-crypto) (Vanam Shashi
  Haran Ram) — native-speaker review of the Telugu page: corrected the draft's renderings of
  "subscription" and "documents", replaced a literal calque of "no cloud path", and wrote the
  privacy claim as offline *by default* as the glossary requires
  ([#352](https://github.com/MSKazemi/yazses/issues/352) → [#592](https://github.com/MSKazemi/yazses/pull/592))
- [@slegarraga](https://github.com/slegarraga) — see **Testing & field reports** above
- [@Tiyatrotist](https://github.com/Tiyatrotist) — corrected MSIX/store wording that described
  Face-Gesture as already implemented when no runtime detector or activation adapter exists yet
  ([#392](https://github.com/MSKazemi/yazses/issues/392) →
  [#473](https://github.com/MSKazemi/yazses/pull/473))
- [@VatsalRaina01](https://github.com/VatsalRaina01) (Vatsal Raina) — the Slack app profile,
  `examples/config.slack.toml`, written from the terminal example to avoid shortcut clashes
  ([#582](https://github.com/MSKazemi/yazses/pull/582), closes
  [#227](https://github.com/MSKazemi/yazses/issues/227))
- [@visheshbpatel](https://github.com/visheshbpatel) (Vishesh Patel) — Windows 11 showcase entry:
  dictation into PowerShell, VS Code and the browser, on the platform this project has
  the least evidence for ([#327](https://github.com/MSKazemi/yazses/pull/327)); also see
  **Testing & field reports** above
- [@vithursika](https://github.com/vithursika) (Vithursika Vinasiththamby) — native-speaker review of the
  Dutch page: its introduction, install, quickstart, feature and privacy sections.
- [@vortsghost2025](https://github.com/vortsghost2025) — the opt-in `unicode` injector
  backend (`src/yazses/inject/unicode.py`): resolves characters through
  `libxkbcommon` XKB state and emits key events via a private `/dev/uinput`
  keyboard, so `å`, `ö`, `é` and the rest of what the Wayland `ydotool` path
  silently dropped now type correctly
  ([#329](https://github.com/MSKazemi/yazses/issues/329) →
  [#364](https://github.com/MSKazemi/yazses/pull/364))
- [@Warayuth014](https://github.com/Warayuth014) (Warayut Bunbanlu) — native-speaker review of the
  Thai page (`docs/th/index.md`), which had been a machine-assisted draft. Reworded it so it reads
  naturally, catching things only a Thai reader would — for example "ถอดความ", which in Thai means to
  paraphrase and now says *transcribe* — and the page is marked reviewed instead of draft
  ([#353](https://github.com/MSKazemi/yazses/issues/353) →
  [#665](https://github.com/MSKazemi/yazses/pull/665))
- [@waterlemonnn](https://github.com/MSKazemi/yazses/commits?author=waterlemonnn)
- [@yama5869](https://github.com/yama5869) — native-speaker review of the Japanese page,
  rewording ten strings that read as machine translation.
- [@yangjie-AE](https://github.com/yangjie-AE) — completed the sentence that stopped at
  "那么" ("then") in the Chinese page's description, checking the wording against the English
  "When not to use it" section ([#589](https://github.com/MSKazemi/yazses/pull/589))
- [@yoreva-01](https://github.com/yoreva-01) (Yusuf Orçan) — filled the Android model catalogue
  with its **first two real entries**, `tiny.en` and `base.en`, after the file had shipped empty on
  purpose because no checksum in the repository could be trusted. Took the SHA-256 and size from the
  upstream release, cross-checked them against the published SHA-1, and said where each number came
  from instead of asking us to believe it
  ([#675](https://github.com/MSKazemi/yazses/issues/675) →
  [#682](https://github.com/MSKazemi/yazses/pull/682)). Then took the follow-up unprompted and
  pinned both URLs to an upstream commit, so a replaced file cannot change what is downloaded
  ([#683](https://github.com/MSKazemi/yazses/issues/683) →
  [#684](https://github.com/MSKazemi/yazses/pull/684))
- [@YuuGR1337](https://github.com/YuuGR1337) (Elkero) — found that the "improving this
  translation is a welcome first contribution" link on **every** draft translation page pointed
  at that locale's *closed* `Translate the README` issue, so the one line whose whole job is to
  recruit a reviewer sent readers to finished, locked work
  ([#359](https://github.com/MSKazemi/yazses/pull/359)). Fixed it for Brazilian Portuguese and
  the pattern held for all 25 locales. Also wrote the first localized recruiting sentence, in
  Portuguese, next to the ⚠️ draft banner — the page that a Brazilian reader actually lands on,
  rather than the English README — which is now the template for the other 24

<!-- New contributors: added on merge, alphabetical. Want to be here? See CONTRIBUTING.md and grab a
     good first issue: https://github.com/MSKazemi/yazses/labels/good%20first%20issue
     (CONTRIBUTING.md lives in .github/ — GitHub surfaces it from there.) -->

---

*Want to join this list? It's easier than you think — pick a
[good first issue](https://github.com/MSKazemi/yazses/labels/good%20first%20issue), open a PR, and
we'll help you through it. We review fast.*

*No code? Read an [open ADR](https://github.com/MSKazemi/yazses/tree/main/docs/mobile/adr) and tell
us what is wrong with it. That path is on this page too, and it has already changed the
architecture once.*
