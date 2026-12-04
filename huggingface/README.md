# huggingface/ — what YazSes publishes on the Hugging Face Hub

This directory holds the sources of YazSes's public Hugging Face presence, and
`manifest.json`, the single list of what may ever be uploaded. Nothing here is uploaded
unless the manifest names it, the owner has approved it, and the publish workflow runs.

## Layout

| Directory | Hub destination | Manifest name |
|---|---|---|
| `organization/` | Space `yazses/README` (the organisation card) | `org-card` |
| `showcase/` | static Space `mskazemi/yazses-showcase` | `showcase` |
| `benchmarks/` | dataset `mskazemi/yazses-benchmark-results`, generated from the private results archive | `benchmarks` |
| `space-demo/` | existing Space `mskazemi/yazses-offline-transcription-demo` | `demo-space` |
| `manifest.json` | the allowlist, the approval flags and the Collection definition | — |

## The public/private rule

Only the files listed under a destination's `files` are ever uploaded. Everything else in
this repository stays where it is, in particular:

- never the private manuscript tree wholesale (the benchmark tables are generated from the
  private results archive, not copied);
- never the design records, the coding-agent directory, or the strategy tree;
- never PDFs, audio or video (a tiny synthetic fixture must be named in the manifest),
  keys, databases, dotfiles, or anything containing a token, a private key, or a home path;
- never code from somewhere else: a published page loads nothing from another server (a
  clickable link is fine, a remote script, stylesheet, image, font or frame is not), and a
  Space's `requirements.txt` holds package names and versions only, with no URL, repository,
  local path or pip option. The manifest cannot switch this off.

`scripts/hf_preflight.py` enforces this offline and read-only. It cannot publish: it
imports nothing that talks to the Hub, and a test asserts that. The remote-load check is a
text scan for known forms written out literally in the source, so it does not see an address
that a script builds at run time or keeps in a variable. Uploaded Python files are parsed,
never run, and checked for specific forms only: a written-out remote address given to a
listed network call, `curl` or `wget` run on one through a listed way of starting a command,
and `exec` or `eval` of content that a listed URL-opening call fetches (`urllib.request`,
`requests`, `httpx`, `aiohttp`; content read through `http.client` or a socket is not
counted). A file that does not parse is rejected. Model downloads through Hugging Face Hub library calls are not judged. The check is
not complete; the docstring of `check_external_code` lists forms it does not see. A pass does
not replace reading the code.

The personal profile draft, `design/hci-huggingface/HF_PROFILE_TEXT.md`, is in no manifest
destination and is never uploaded. The preflight still checks its proposed text offline on
every run: the quoted lines under its "Short bio" and "About text" sections, with the unmarked
lines that continue a quote. Its tables, sources and owner notes are not scanned.

- The proposed text gets the same secret and private-path rules as the uploads.
- A Markdown link there must be absolute. `https:`, `mailto:`, `tel:` and `data:` can pass;
  relative links, `#anchors`, `//host` links, `http:` and other schemes fail, as does an
  `https:` address whose written host is local, a private address or spelled in a way the
  check cannot judge. Bare `scheme://` addresses are judged by the same rule; bare `file:`,
  `javascript:` and `vbscript:` addresses and HTML tags with attributes also fail.
- No message prints any part of the draft's text.
- These are errors too: a missing file; a missing or repeated section; a section with no quoted
  text; a fenced block anywhere in the draft; an HTML `blockquote`; a link reference or footnote
  definition outside the proposed text; a quote outside the two sections; and a quote indented
  four or more spaces, behind a tab or in a list item.

This matches the source text. It does not decode character references or Markdown backslash
escapes, does not see bare `www.` addresses, and does not look up a host name. A pass does not
replace reading the text before pasting it.

## Everyday commands (all offline, nothing is uploaded)

```sh
uv run python scripts/hf_preflight.py --print-plan          # validate, list file -> repo
uv run python scripts/hf_preflight.py --select showcase     # one destination
uv run python scripts/hf_collection.py --offline            # Collection plan, no network
uv run python scripts/hf_collection.py                      # Collection diff, anonymous read
```

`hf_collection.py --apply` is the only command that changes the Hub from a laptop, and it
refuses to run unless `collection.owner_approved` is true and you are logged in.

## Publishing

The only thing that uploads is `.github/workflows/huggingface-publish.yml`, a manual
`workflow_dispatch` run from `main`. It validates first, then, if `dry_run` is unticked,
uploads exactly the allowlisted files of one destination using Hugging Face
[Trusted Publishers](https://huggingface.co/docs/hub/trusted-publishers): a short-lived,
single-repository token obtained from the job's OIDC identity. There is no stored token.
Remote files are never deleted.

To bring a destination live (owner steps):

1. Create the repository named in the manifest if it does not exist yet (an empty one is
   fine). The `yazses` organisation already exists; it owns `yazses/README`.
2. On the repository's Settings, Trusted Publishers, add a GitHub Actions publisher:
   repository equals `MSKazemi/yazses`, ref equals `refs/heads/main`, workflow_ref starts with
   `MSKazemi/yazses/.github/workflows/huggingface-publish.yml@` (the claims as the Hub's form shows them).
3. In GitHub, put a required reviewer on the `huggingface-publish` environment.
4. In `manifest.json`, set that destination to `"status": "live"` and
   `"owner_approved": true`, record its verified `url`, and merge the change.
5. Run the workflow with `dry_run` unticked.

A URL is recorded in the manifest only after the resource has been seen to exist. Planned
resources keep `"url": null` and are skipped by the Collection script until they are live.
