---
description: "Which YazSes translations exist, who reviews each language, and how far each has drifted from the English source. Reviewed translations are native human work; unreviewed drafts are labelled as drafts."
---

# Translation status

English (`README.md`) is the source of truth. A translation marked `active` is native
human work. A `draft` is machine-assisted, says so at the top in its own language, and
waits for a native reviewer. **No reviewed page is ever rewritten by a machine** — if a
machine rewrote a translator's sentences, the translator would stop translating. Once a
page leaves `draft`, the generator leaves it alone.

`scripts/check-translations.py` is read-only. It reports drift; a human who reads the
language fixes it.

## Matrix

| Locale | File | Scope | Native reviewer | Translated from | Status | Next action |
|---|---|---|---|---|---|---|
| हिंदी (`hi`) | [docs/hi/index.md](https://mskazemi.com/yazses/hi/index.html) | full | @Sushanttmishraa — *account deleted* | `96711bc` (2026-08-13) | active | **a new native reviewer is wanted**; the translation itself is unaffected |
| 한국어 (`ko`) | [docs/ko/index.md](https://mskazemi.com/yazses/ko/index.html) | partial | [@doeil1614-ops](https://github.com/doeil1614-ops) | `3baacb8` (2026-09-12) | active | re-check against English when the README changes materially |
| 简体中文 (`zh-CN`) | [docs/zh-CN/index.md](https://mskazemi.com/yazses/zh-CN/index.html) | partial | *needed* | `96711bc` (2026-08-13) | active | covers install + quickstart only; a native reviewer is wanted |
| Русский (`ru`) | [docs/ru/index.md](https://mskazemi.com/yazses/ru/index.html) | full | [@4nmus](https://github.com/4nmus) | `96711bc` (2026-08-13) | active | re-check against English when the README changes materially |
| Türkçe (`tr`) | [docs/tr/index.md](https://mskazemi.com/yazses/tr/index.html) | partial | [@musabustun](https://github.com/musabustun) | `119a9c4` (2026-09-13) | active | covers the hero, install and quickstart, "what it does" and privacy only; re-check against English when the README changes materially |
| español (`es`) | [docs/es/index.md](https://mskazemi.com/yazses/es/index.html) | partial | [@laurash96](https://github.com/laurash96) | `5b5fd29` (2026-09-20) | active | covers the hero, install and quickstart, "what it does" and privacy only; re-check against English when the README changes materially |
| తెలుగు (`te`) | [docs/te/index.md](https://mskazemi.com/yazses/te/index.html) | partial | [@shashiharanramvanam-crypto](https://github.com/shashiharanramvanam-crypto) | `3baacb8` (2026-10-14) | active | covers the hero, install and quickstart, "what it does" and privacy only; re-check against English when the README changes materially |


<!-- generated-drafts:start -->
| Deutsch (`de`) | [docs/de/index.md](https://mskazemi.com/yazses/de/index.html) | partial | [@2D00M6](https://github.com/2D00M6) | `3baacb8` | active | re-check against English when the README changes materially |
| Nederlands (`nl`) | [docs/nl/index.md](https://mskazemi.com/yazses/nl/index.html) | partial | [@vithursika](https://github.com/vithursika) | `3baacb8` | active | re-check against English when the README changes materially |
| Tiếng Việt (`vi`) | [docs/vi/index.md](https://mskazemi.com/yazses/vi/index.html) | partial | *needed* | `3baacb8` | draft | needs a native reviewer — [#357](https://github.com/MSKazemi/yazses/issues/357) |
| bahasa Indonesia (`id`) | [docs/id/index.md](https://mskazemi.com/yazses/id/index.html) | partial | [@Ptraaah](https://github.com/Ptraaah) | `3baacb8` | active | re-check against English when the README changes materially |
| français (`fr`) | [docs/fr/index.md](https://mskazemi.com/yazses/fr/index.html) | partial | [@vortsghost2025](https://github.com/vortsghost2025) | `8090680` | active | re-check against English when the README changes materially |
| italiano (`it`) | [docs/it/index.md](https://mskazemi.com/yazses/it/index.html) | partial | [@mrCabez](https://github.com/mrCabez) | `3baacb8` | active | re-check against English when the README changes materially |
| polski (`pl`) | [docs/pl/index.md](https://mskazemi.com/yazses/pl/index.html) | partial | *needed* | `3baacb8` | draft | needs a native reviewer — [#348](https://github.com/MSKazemi/yazses/issues/348) |
| português do Brasil (`pt-BR`) | [docs/pt-BR/index.md](https://mskazemi.com/yazses/pt-BR/index.html) | partial | *needed* | `3baacb8` | draft | needs a native reviewer — [#349](https://github.com/MSKazemi/yazses/issues/349) |
| svenska (`sv`) | [docs/sv/index.md](https://mskazemi.com/yazses/sv/index.html) | partial | [@loneicewolf](https://github.com/loneicewolf) | `3baacb8` | active | re-check against English when the README changes materially |
| čeština (`cs`) | [docs/cs/index.md](https://mskazemi.com/yazses/cs/index.html) | partial | *needed* | `3baacb8` | draft | needs a native reviewer — [#336](https://github.com/MSKazemi/yazses/issues/336) |
| ελληνικά (`el`) | [docs/el/index.md](https://mskazemi.com/yazses/el/index.html) | partial | *needed* | `3baacb8` | draft | needs a native reviewer — [#338](https://github.com/MSKazemi/yazses/issues/338) |
| українська (`uk`) | [docs/uk/index.md](https://mskazemi.com/yazses/uk/index.html) | partial | *needed* | `3baacb8` | draft | needs a native reviewer — [#355](https://github.com/MSKazemi/yazses/issues/355) |
| اردو (`ur`) | [docs/ur/index.md](https://mskazemi.com/yazses/ur/index.html) | partial | *needed* | `3baacb8` | draft | needs a native reviewer — [#356](https://github.com/MSKazemi/yazses/issues/356) |
| العربية (`ar`) | [docs/ar/index.md](https://mskazemi.com/yazses/ar/index.html) | partial | *needed* | `3baacb8` | draft | needs a native reviewer — [#334](https://github.com/MSKazemi/yazses/issues/334) |
| فارسی (`fa`) | [docs/fa/index.md](https://mskazemi.com/yazses/fa/index.html) | partial | [@matinkalanigha-pixel](https://github.com/matinkalanigha-pixel) | `3baacb8` | active | re-check against English when the README changes materially |
| বাংলা (`bn`) | [docs/bn/index.md](https://mskazemi.com/yazses/bn/index.html) | partial | *needed* | `3baacb8` | draft | needs a native reviewer — [#335](https://github.com/MSKazemi/yazses/issues/335) |
| தமிழ் (`ta`) | [docs/ta/index.md](https://mskazemi.com/yazses/ta/index.html) | partial | [@Guruharishb](https://github.com/Guruharishb) | `3baacb8` | active | re-check against English when the README changes materially |
| ไทย (`th`) | [docs/th/index.md](https://mskazemi.com/yazses/th/index.html) | partial | [@Warayuth014](https://github.com/Warayuth014) | `3baacb8` | active | re-check against English when the README changes materially |
| 日本語 (`ja`) | [docs/ja/index.md](https://mskazemi.com/yazses/ja/index.html) | partial | [@yama5869](https://github.com/yama5869) | `3baacb8` | active | re-check against English when the README changes materially |
| 繁體中文 (`zh-TW`) | [docs/zh-TW/index.md](https://mskazemi.com/yazses/zh-TW/index.html) | partial | *needed* | `3baacb8` | draft | needs a native reviewer — [#358](https://github.com/MSKazemi/yazses/issues/358) |
<!-- generated-drafts:end -->

The rows above are generated by `scripts/gen-readme-translation.py` from the string table in `scripts/translations.py`. A row whose status is `draft` is a **machine-assisted draft** and says so in the reader's own language at the top of the file; an `active` row has been reviewed by a native speaker. **Reviewing a draft is a much smaller job than translating a README from scratch**, and it is the single most useful thing a native speaker can do here — correct the prose in the string table and regenerate.

Correct the table, not the page: the page is output and the next regeneration rewrites
it. Once your language is reviewed, set its `status` to `active` and name yourself as
`reviewer` in the page's metadata comment — the generator leaves a page alone from then
on, and the row above follows what the page says.

**Scope** is what the translation claims to cover — `full` (the whole README) or
`partial` (a named subset). A partial translation is not a defect; an *undeclared*
partial translation is, because a reader cannot tell what is missing.

**Status** is one of:

| Status | Meaning |
|---|---|
| `active` | reviewed by a native speaker and believed current |
| `draft` | usable but not yet native-reviewed — must show a visible banner saying so |
| `stale` | known to lag English materially; needs a pass before it is trusted |

## Sync metadata

Every translation carries one HTML comment, directly under the language switcher. It
renders as nothing on GitHub and exists so the checker — and the next translator —
can answer "which English commit was this translated from?":

```html
<!-- yazses-l10n: locale=ru; source=README.md; source_sha=96711bc; scope=full; status=active; reviewer=@4nmus -->
```

| Key | Meaning |
|---|---|
| `locale` | BCP-47-ish tag matching the directory (`docs/<locale>/index.md`) |
| `source` | always `README.md` — English is the source of truth |
| `source_sha` | the short SHA of the English README this was translated from |
| `scope` | `full` or `partial` |
| `status` | `active`, `draft` or `stale` |
| `reviewer` | GitHub handle of the native reviewer, if there is one |

## If you are updating a translation

1. Find what changed in English since your `source_sha`:

   ```bash
   git diff 96711bc..HEAD -- README.md
   ```

2. Translate the prose that changed. **Copy every command, path and URL verbatim** —
   a translated command is the one kind of drift that actively harms a reader, because
   `yazses диагностика` is not a command that exists.
3. Update `source_sha` in your metadata comment to the English commit you just synced
   to, and update your row in the matrix above.
4. Run the checker:

   ```bash
   uv run python scripts/check-translations.py
   ```

   It never edits your file. Exit code 1 means it found something for you to look at.

## If you are adding a new language

Add your language's strings to `scripts/translations.py` and run
`uv run python scripts/gen-readme-translation.py --all`. This creates the draft
`docs/<locale>/index.md` — with the language switcher, the metadata comment and the
visible draft banner — and its row here. Then translate or review the page and set its
metadata to `status=active`. The checker enforces the banner on every draft, so a reader
is never misled about how vetted the text is.

## What the checker does not do

It cannot read your language. It does not judge translation quality, tone, or whether
a sentence still means what the English one means. Those need a human, which is why
the reviewer column exists.
