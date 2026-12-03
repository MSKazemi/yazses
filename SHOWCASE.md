# 🎙️ YazSes Showcase — how people use it

A community list of real YazSes setups. Seeing how others dictate helps newcomers get started —
and adding yours is a friendly **first contribution**.

A real test report is real work: once your entry is merged you are credited as a tester on the
contributors wall. It has to be **your own setup, in your own words**. An entry copied from
another one is closed without merging, and `scripts/check-compatibility.py` flags it on the PR.

## Add yours (a 2-minute PR)

1. Copy the block below to the **bottom** of this file (new entries go last to avoid conflicts).
2. Fill it in — keep it short.
3. Open a PR titled `showcase: add <your name/handle>`.

```markdown
### <your name or @handle>
- **OS / desktop:** e.g. Ubuntu 24.04 (GNOME, X11)
- **Mic:** e.g. Blue Yeti / laptop built-in
- **Apps you dictate into:** e.g. terminal, VS Code, email
- **How you use YazSes:** one or two lines — what it replaced, what you love, a tip
```

Any setup is welcome — beginner or power user. 💛

---

## Setups

### @MSKazemi (maintainer)
- **OS / desktop:** Ubuntu (GNOME, X11)
- **Mic:** laptop built-in (pinned with `yazses audio use`)
- **Apps you dictate into:** terminal, VS Code, git commit messages, GitHub issues
- **How you use YazSes:** hold-to-talk for everything I'd otherwise type — commit messages, notes,
  and long-form prose. The tray icon + mic-change auto-heal mean it "just works" even when a
  USB-C monitor tries to steal the mic. Tip: run `yazses mic-level --set` once after any mic change.

### @jayavandhiniMK
- **OS / desktop:** Windows 11 Home
- **Mic:** Laptop built-in microphone
- **Apps you dictate into:** VS Code, terminal, GitHub
- **How you use YazSes:** I use YazSes for coding, writing, and everyday text input.
  It helps me dictate quickly while working on projects and open-source contributions.

### @hoti-code
- **OS / desktop:** macOS (Apple silicon)
- **Mic:** MacBook Air built-in microphone
- **Apps you dictate into:** TextEdit
- **How you use YazSes:** Tested the Homebrew cask install for
  [#182](https://github.com/MSKazemi/yazses/issues/182). Install and the Gatekeeper override
  succeeded, but the app did not stay running, no menu-bar icon appeared, macOS showed no
  Accessibility / Input Monitoring / Microphone prompt, the Right Option hotkey produced no
  text, and `doctor` reported keyboard capture and microphone access denied.
  **Diagnosis: the tap was serving 2.18.2** — frozen since 2026-08-13 because `TAP_TOKEN` was
  never set — so this run predates both macOS fixes (`3bffc07`, `7b039fb`) and is not the
  current build's behaviour. This report is what surfaced the frozen tap, which no dashboard
  was reporting.

### @visheshbpatel
- **OS / desktop:** Windows 11
- **Mic:** Laptop built-in microphone
- **Apps you dictate into:** Web browser, VS Code, PowerShell, GitHub
- **How you use YazSes:** Tested YazSes on Windows 11 while working on an open-source
  contribution. I used it for writing GitHub comments, typing commands and notes in
  PowerShell, and writing in VS Code. Dictation successfully converted speech to text
  and injected it into the tested applications. It worked well as a hands-free text
  input method for everyday development tasks.

### @fall-water-zxc
- **OS / desktop:** Windows 11 Home
- **Mic:** Laptop built-in microphone
- **Apps you dictate into:** Notepad, web browser, terminal, VS Code
- **How you use YazSes:** I found YazSes very convenient for everyday tasks like browser
  searches and writing emails. It worked reliably even when I was not sitting close to the
  laptop, and it could accurately recognize my speech without me having to speak loudly.

### @sameer8945
- **OS / desktop:** Windows 11
- **Mic:** laptop built-in microphone
- **Apps you dictate into:**  VS Code, PowerShell, web browser
- **How you use YazSes:**  Mostly for typing while coding and working on GitHub. It’s nice being able to just
  hold the key, say what I want, and have it appear wherever I'm working instead of constantly switching back
  to the keyboard.
  
### @AmothissacrajT
- **OS / desktop:** ubuntu 24.04.5 (X11)
- **Mic:** Razer HyerClear Cardioid, laptop built-in microphone
- **Apps you dictate into:**  VS Code, Bash, Gnome-text-editor
- **How you use YazSes:**  Tested YazSes voice dictator using external microphone as well as in-built microphone.
  Used it in bash instead of manually typing commands repetitively. Also tested it across gnome test editor and vs code.
  The voice level setting helps in changing the voice level according to the surrounding and voice.
    

### @Adharsh75r
- **OS / desktop:** Windows 11
- **Mic:** Razer HyperClear Cardioid
- **Apps you dictate into:** terminal, VS Code, email, web browsers
- **How you use YazSes:** I use YazSes now as a quick way to turn my thoughts into text while
  working. It's especially useful when I'm debugging code, writing documentation, preparing
  GitHub contributions, or entering longer text where typing everything out would slow me
  down and cause mistakes I don't notice while working.

### @bhuvanvkunte-ux
- **OS / desktop:** Windows 11 Pro (build 26300), Samsung 750XGK, Intel Core 5 120U
- **Mic:** built-in Intel Microphone Array
- **Apps you dictate into:** Notepad, Google Chrome, VS Code, PowerShell
- **How you use YazSes:** I tested YazSes by holding the right Control key and speaking in my
  Indian English accent using my laptop's built-in microphone. I tried it in Notepad, Google
  Chrome, VS Code and PowerShell. It worked well in all four applications and converted my speech
  into text correctly; I noticed a few incorrect words during my testing but the repeat test
  worked properly.
- **YazSes version:** 2.53.0
- **Installation:** Windows x64 installer, installed for the current user
- **Speech model:** base.en

<!-- Add your entry above this line's section by appending a new ### block at the end. -->
