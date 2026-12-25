"""Offline LLM reformatting of dictated text — Python-path counterpart of the
Rust v1.0 ``[cleanup]`` engine (see ``crates/yazses-llm/src/cleanup.rs``).

Runs *after* the deterministic disfluency filter and *before* injection. It is
fully optional and OFF by default (honours ADR-011: no behaviour change unless
``[filters.disfluency] llm_enabled`` is set). Two backends, resolved lazily:

1. **Local GGUF** via ``llama-cpp-python`` when ``llm_model`` points at a file
   (the offline-first path, mirroring :class:`~yazses.commands.slm_router.SLMRouter`).
2. **A local HTTP model server** at ``llm_endpoint`` via the standard library (no
   extra dep) when no local model is configured: Ollama's ``/api/generate``, or with
   ``llm_api = "openai"`` the ``/v1/chat/completions`` route that llama-server,
   LM Studio and vLLM serve. Both go through one loopback gate.

Every call returns the input text unchanged on: disabled, missing backend,
empty input, timeout, backend error, or a failed output guard. The guards
(length-ratio + critical-token preservation) match the Rust engine so the two
paths reject the same hallucinations.
"""
from __future__ import annotations

import difflib
import ipaddress
import json
import logging
import re
import unicodedata
import urllib.parse
from pathlib import Path
from typing import TYPE_CHECKING, Any

from yazses.config import DisfluencyConfig
from yazses.stt.filters.disfluency import _is_protected

if TYPE_CHECKING:  # pragma: no cover - type hints only
    from llama_cpp import Llama  # type: ignore[import-untyped]

logger = logging.getLogger(__name__)

#: Sent when ``[filters.disfluency] llm_endpoint_model`` is empty — the name every
#: install sent before that key existed.
DEFAULT_ENDPOINT_MODEL = "qwen2.5:1.5b"


# ---------------------------------------------------------------------------
# Endpoint locality (the "nothing leaves the machine" guard)
# ---------------------------------------------------------------------------

def is_loopback_endpoint(endpoint: str) -> bool:
    """True when ``endpoint`` can only reach this machine.

    Cleanup is the one path that sends **transcribed text** anywhere, and the
    endpoint is a plain user-supplied string. Ollama's own default is
    ``http://localhost:11434``, so the overwhelmingly common case is local and
    a one-character typo (``localhost`` → a real host that resolves) is what
    turns an offline tool into an exfiltrating one. This decides that question
    syntactically, before any socket is opened.

    Loopback means the literal names ``localhost``/``localhost.localdomain``,
    or an address inside 127.0.0.0/8 or ``::1``. A hostname that merely
    *resolves* to 127.0.0.1 is deliberately **not** trusted — resolution is
    attacker- and DNS-controlled, can change between the check and the connect,
    and treating it as local would make the guard depend on the network it
    exists to avoid.

    A string with no host component is **not** loopback either. It is not an
    address at all, and saying so here turns a malformed endpoint into one
    logged sentence at startup instead of a fresh traceback on every burst —
    ``urllib`` raises ``ValueError`` for it well after the point where the
    decision should already have been made.

    Note ``urlsplit`` puts userinfo outside ``hostname``, so the classic
    ``http://127.0.0.1@evil.com`` bypass resolves to ``evil.com`` and is
    correctly refused. That case is pinned by a test.
    """
    try:
        parsed = urllib.parse.urlsplit(endpoint.strip())
    except ValueError:
        return False
    host = parsed.hostname
    if not host:
        return False
    if host.lower() in {"localhost", "localhost.localdomain"}:
        return True
    try:
        # A distinct name: `parsed` above is the split URL, and reusing it for an
        # address made this privacy-critical function read as though one variable
        # held two unrelated types.
        addr = ipaddress.ip_address(host)
        # `::ffff:127.0.0.1` reaches 127.0.0.1 on this machine, and CPython only
        # started saying so in 3.13: on 3.11 and 3.12 `is_loopback` is False for
        # IPv4-mapped addresses. This project supports 3.11 through 3.14, so relying on that
        # made a privacy guard answer differently per interpreter -- an endpoint
        # accepted on one runner and refused on another, which CI caught only
        # because the matrix spans the change. Resolve the mapping ourselves.
        mapped = getattr(addr, "ipv4_mapped", None)
        if mapped is not None:
            return bool(mapped.is_loopback)
        return bool(addr.is_loopback)
    except ValueError:
        # A name we cannot classify without DNS. Not local as far as we know.
        return False


def endpoint_is_permitted(config: DisfluencyConfig) -> bool:
    """True when cleanup may talk to ``config.llm_endpoint``.

    The opt-out is explicit and separate from the endpoint itself, so pointing
    at a remote host takes two deliberate edits rather than one.
    """
    return config.llm_allow_remote_endpoint or is_loopback_endpoint(config.llm_endpoint)


# ---------------------------------------------------------------------------
# Output guards (parity with crates/yazses-llm/src/cleanup.rs)
# ---------------------------------------------------------------------------

def _length_ratio_ok(input_text: str, output: str, min_ratio: float, max_ratio: float) -> bool:
    """True if ``len(output)`` is within ``[min, max] × len(input)``.

    Empty input always passes (nothing to compare).
    """
    inlen = len(input_text)
    if inlen == 0:
        return True
    ratio = len(output) / inlen
    return min_ratio <= ratio <= max_ratio


def _critical_tokens(text: str) -> list[str]:
    """Tokens that must survive reformatting: anything a proper noun / code id.

    Reuses the disfluency filter's :func:`_is_protected` heuristic (uppercase,
    underscore, slash, dot) plus any token containing a digit, so the two
    offline passes agree on what is meaning-critical.
    """
    out: list[str] = []
    for raw in text.split():
        tok = raw.strip(",;:!?")
        if not tok:
            continue
        if _is_protected(tok) or any(c.isdigit() for c in tok):
            out.append(tok)
    return out


def _token_present(tok: str, output: str) -> bool:
    """Is *tok* still in *output* -- exactly, if it carries a number. Pure.

    A plain substring test is right for a word and wrong for a number. "API" surviving as
    "APIs" is legitimate reformatting; "100" surviving as "1000" is the model changing an
    amount by an order of magnitude, and ``"100" in "1000"`` is True, so it passed the very
    guard meant to stop it:

        "transfer 100 dollars"  ->  "Transfer 1000 dollars."   accepted
        "upgrade to v2.1"       ->  "Upgrade to v2.10."        accepted

    So a token containing a digit must match on a boundary; anything else keeps the
    lenient test, because tightening it would reject ordinary rewrites that pluralise or
    punctuate a word.
    """
    if any(c.isdigit() for c in tok):
        # The lookahead must NOT exclude a following ".": a trailing sentence period is
        # the commonest thing this cleanup adds, and excluding it rejected
        # "deploy at 0900" -> "Deploy at 0900." -- a correct rewrite. The digit case it
        # was meant to catch ("v2.1" -> "v2.10") is already covered by \w.
        # A following ".5" or ",000" makes it another number, though ".", "," alone do not.
        return re.search(rf"(?<![\w.]){re.escape(tok)}(?!\w|[.,]\d)", output) is not None
    return tok in output


def _tokens_preserved(input_text: str, output: str) -> bool:
    """True if every critical token from the input appears in the output."""
    return all(_token_present(tok, output) for tok in _critical_tokens(input_text))


def _word_key(word: str) -> str:
    """A word as reformatting leaves it: case and punctuation ignored. Pure."""
    return "".join(ch for ch in word.casefold() if ch.isalnum()) or word


def _is_line_break(gap: str) -> bool:
    """True if *gap* holds any character ``str.splitlines`` breaks a line on. Pure."""
    return len(f"a{gap}b".splitlines()) > 1


def join_added_lines(source: str, cleaned: str) -> str:
    """*cleaned*, with line breaks only where *source* had them. Pure.

    A typed newline is Return, so a break the model added becomes a space and the rest
    of the reformatting is kept. A break the user's text already had is carried over to
    the matching place, found by aligning the words of the two texts. A break with no
    word left to anchor it becomes a space, so the result never has more than *source*.
    """
    src = re.split(r"(\s+)", source.strip())
    out = re.split(r"(\s+)", cleaned.strip())
    words, gaps = out[::2], out[1::2]
    gaps = [" " if _is_line_break(gap) else gap for gap in gaps]

    src_words = src[::2]
    matcher = difflib.SequenceMatcher(
        None, [_word_key(w) for w in src_words], [_word_key(w) for w in words], autojunk=False
    )
    matched = {
        block.a + k: block.b + k
        for block in matcher.get_matching_blocks()
        for k in range(block.size)
    }

    carried: dict[int, str] = {}
    for i, gap in enumerate(src[1::2]):
        if not gaps or not _is_line_break(gap):
            continue
        # Gap j of the output sits between its words j and j + 1.
        if i in matched:
            j = matched[i]
        elif i + 1 in matched:
            j = matched[i + 1] - 1
        else:
            after = next((matched[k] for k in range(i + 2, len(src_words)) if k in matched), None)
            before = next((matched[k] for k in range(i - 1, -1, -1) if k in matched), None)
            if after is not None:
                j = after - 1
            elif before is not None:
                j = before
            else:
                continue
        j = min(max(j, 0), len(gaps) - 1)
        carried[j] = carried.get(j, "") + gap
    for j, gap in carried.items():
        gaps[j] = gap

    body = words[0] + "".join(gap + word for gap, word in zip(gaps, words[1:], strict=True))
    # The cleaner strips its answer; put back a leading or trailing break of the source.
    lead = source[: len(source) - len(source.lstrip())]
    tail = source[len(source.rstrip()) :]
    return (
        (lead if _is_line_break(lead) else "")
        + body
        + (tail if _is_line_break(tail) else "")
    )


_THINK_BLOCK = re.compile(r"\A\s*<think>.*?</think>", re.DOTALL | re.IGNORECASE)


def _strip_think(output: str) -> str:
    """Drop a leading ``<think>…</think>`` reasoning block. Pure.

    A thinking model served over an OpenAI-compatible route often has no switch to turn
    the trace off, and inlines it ahead of the answer. Typed as-is it would be the
    model's reasoning, not the user's sentence. An *unclosed* leading block -- the token
    budget ran out mid-thought -- holds no answer at all, so it becomes ``""``, which
    the caller rejects like any other empty output.
    """
    match = _THINK_BLOCK.match(output)
    if match:
        return output[match.end():]
    if output.lstrip()[:7].lower() == "<think>":
        return ""
    return output


def _drop_control_chars(source: str, output: str) -> str:
    """*output* without the control characters a model must not type. Pure.

    Injected ESC, backspace or Ctrl-C are keys, not text: they act on the focused
    window. A Tab is one too (completion, next field), so it becomes a space unless
    *source* already had one. Line breaks are left for the line guards to judge.
    """
    if "\t" not in source:
        output = output.replace("\t", " ")
    # Some controls count as whitespace (form feed, U+001C): those become a space.
    return "".join(
        ch if ch in "\n\r\t" or unicodedata.category(ch) != "Cc"
        else " " if ch.isspace() else ""
        for ch in output
    )


def _numbers_preserved(input_text: str, output: str) -> bool:
    """True if every token of *input_text* holding a digit is still in *output*. Pure."""
    return all(
        _token_present(tok.rstrip("."), output)
        for tok in _critical_tokens(input_text)
        if any(c.isdigit() for c in tok)
    )


# ---------------------------------------------------------------------------
# Cleaner
# ---------------------------------------------------------------------------

class LlmCleaner:
    """Reformats dictated text with a local or Ollama-backed LLM.

    Construction is cheap and never raises; backend resolution is deferred to
    the first :meth:`cleanup` call so a missing model only disables the feature.
    """

    def __init__(self, config: DisfluencyConfig) -> None:
        self._config = config
        self._enabled = config.llm_enabled
        self._model: Llama | None = None
        self._model_tried = False
        self._warned_remote = False

    @property
    def enabled(self) -> bool:
        """Whether cleanup will attempt a reformat (master switch only)."""
        return self._enabled

    def cleanup(self, text: str, custom_prompt: str | None = None) -> str:
        """Reformat *text*; return it unchanged on any failure or guard rejection."""
        if not self._enabled or not text.strip():
            return text

        try:
            cleaned = self._complete(text, custom_prompt)
        except Exception:  # never let cleanup break the dictation pipeline
            logger.exception("LLM cleanup raised unexpectedly — returning input")
            return text

        if cleaned is None:
            return text
        cleaned = _drop_control_chars(text, cleaned).strip()

        if (
            not cleaned
            or not _length_ratio_ok(
                text, cleaned, self._config.llm_min_length_ratio, self._config.llm_max_length_ratio
            )
            or not _tokens_preserved(text, cleaned)
        ):
            logger.debug("LLM cleanup output rejected by guards — returning input")
            return text
        return cleaned

    def rewrite(self, instruction: str, text: str) -> str:
        """Apply a spoken rewrite *instruction* to *text*; *text* itself on failure.

        Not `cleanup`: its guards assume reformatting (every capitalised or
        punctuated word survives, length within the cleanup band), which refuses
        almost any real rewrite. `commands.rewrite.check_rewrite` judges the result
        per instruction; only the numbers are held here.
        """
        if not self._enabled or not text.strip():
            return text
        try:
            result = self._complete(text, instruction)
        except Exception:
            logger.exception("LLM rewrite raised unexpectedly — returning input")
            return text
        if result is None:
            return text
        result = _drop_control_chars(text, result).strip()
        if result and not _numbers_preserved(text, result):
            logger.debug("LLM rewrite changed a number — returning input")
            return text
        return result

    # ------------------------------------------------------------------
    # Backends
    # ------------------------------------------------------------------

    def _complete(self, text: str, custom_prompt: str | None) -> str | None:
        """Run the configured backend; ``None`` means 'no usable backend'."""
        if self._config.llm_model:
            return self._complete_local(text, custom_prompt)
        if self._config.llm_endpoint:
            if not endpoint_is_permitted(self._config):
                # Refuse per call, not once at construction: the check is cheap
                # and this is the only place the text would actually leave.
                self._warn_remote_endpoint_once()
                return None
            if self._config.llm_api.strip().lower() == "openai":
                return self._complete_openai(text, custom_prompt)
            return self._complete_ollama(text, custom_prompt)
        return None

    def _warn_remote_endpoint_once(self) -> None:
        if self._warned_remote:
            return
        self._warned_remote = True
        logger.warning(
            "LLM cleanup is disabled: [filters.disfluency] llm_endpoint (%r) is not a "
            "loopback address, and cleanup would send transcribed text to it. Point it "
            "at localhost (e.g. http://localhost:11434), or set "
            "llm_allow_remote_endpoint = true if sending dictated text off this machine "
            "is what you intend. A malformed URL lands here too — check the scheme.",
            self._config.llm_endpoint,
        )

    def _cut_off(self, stop_reason: object) -> bool:
        """True when the model stopped at the token limit instead of finishing.

        Such an answer is the beginning of the reformatted text with the rest
        missing, and it can still pass the length and token guards, so typing it
        would silently lose the end of what the user said.
        """
        if stop_reason != "length":
            return False
        logger.warning(
            "LLM cleanup: the model hit [filters.disfluency] llm_max_tokens (%d) before "
            "finishing; keeping the original text.",
            self._config.llm_max_tokens,
        )
        return True

    def _prompt(self, text: str, custom_prompt: str | None) -> str:
        prompt = custom_prompt if custom_prompt is not None else self._config.llm_system_prompt
        return f"{prompt}\n\nText:\n{text}\n\nReformatted:"

    def _complete_local(self, text: str, custom_prompt: str | None) -> str | None:
        model = self._load_local_model()
        if model is None:
            return None
        result: Any = model.create_completion(
            self._prompt(text, custom_prompt),
            max_tokens=self._config.llm_max_tokens,
            temperature=0.0,
        )
        try:
            choice = result["choices"][0]
            if self._cut_off(choice.get("finish_reason")):
                return None
            return str(choice["text"])
        except (KeyError, IndexError, TypeError, AttributeError) as exc:
            logger.debug("LLM cleanup: unexpected completion structure (%s)", exc)
            return None

    def _load_local_model(self) -> Llama | None:
        if self._model is not None:
            return self._model
        if self._model_tried:
            return None
        self._model_tried = True

        if not Path(self._config.llm_model).is_file():
            logger.warning("LLM cleanup disabled: model file not found at %r", self._config.llm_model)
            return None
        try:
            from llama_cpp import Llama  # type: ignore[import-untyped]  # noqa: PLC0415
        except ImportError:
            logger.debug("LLM cleanup local backend unavailable: llama-cpp-python not installed")
            return None
        try:
            self._model = Llama(model_path=self._config.llm_model, n_ctx=2048, verbose=False)
            logger.info("LLM cleanup loaded local model from %r", self._config.llm_model)
        except Exception:
            logger.exception("LLM cleanup disabled: failed to load model from %r", self._config.llm_model)
            return None
        return self._model

    def _endpoint_model(self) -> str:
        """The model name sent to the HTTP endpoint.

        It used to be hardcoded, so anyone whose Ollama held a different model got a
        404 on every burst and a silent fallback to raw text. Empty keeps the old name
        so an existing install sends the same request it always did.
        """
        return self._config.llm_endpoint_model.strip() or DEFAULT_ENDPOINT_MODEL

    def _complete_ollama(self, text: str, custom_prompt: str | None) -> str | None:
        body = self._post_json(
            "/api/generate",
            {
                "model": self._endpoint_model(),
                "prompt": self._prompt(text, custom_prompt),
                "stream": False,
                # A thinking model (Qwen3, DeepSeek-R1, ...) would otherwise spend the
                # token budget and the timeout on its reasoning. Ollama answers 400 only
                # for `think: true` on a model without thinking; `false` is accepted by
                # every model, and older servers ignore the unknown field.
                "think": False,
                "options": {"temperature": 0.0, "num_predict": self._config.llm_max_tokens},
            },
        )
        if body is None or self._cut_off(body.get("done_reason")):
            return None
        response = body.get("response")
        return _strip_think(response) if isinstance(response, str) else None

    def _complete_openai(self, text: str, custom_prompt: str | None) -> str | None:
        """The OpenAI chat-completions shape, as llama-server, LM Studio and vLLM serve it.

        ``max_tokens`` rather than OpenAI's newer ``max_completion_tokens``: the old name
        is the one every local server implements, and the new one is not yet universal.
        ``stream`` is sent explicitly because not every server defaults it to false.
        """
        prompt = custom_prompt if custom_prompt is not None else self._config.llm_system_prompt
        body = self._post_json(
            "/v1/chat/completions",
            {
                "model": self._endpoint_model(),
                "messages": [
                    {"role": "system", "content": prompt},
                    {"role": "user", "content": text},
                ],
                "temperature": 0,
                "max_tokens": self._config.llm_max_tokens,
                "stream": False,
            },
        )
        if body is None:
            return None
        try:
            choice = body["choices"][0]
            if self._cut_off(choice.get("finish_reason")):
                return None
            content = choice["message"]["content"]
        except (KeyError, IndexError, TypeError, AttributeError) as exc:
            logger.debug("LLM cleanup: unexpected chat-completion structure (%s)", exc)
            return None
        return _strip_think(content) if isinstance(content, str) else None

    def _post_json(self, path: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        """POST ``payload`` to ``llm_endpoint + path``; the decoded JSON object, or None.

        The one place cleanup opens a socket. Callers are reached only through
        `_complete`, which has already applied `endpoint_is_permitted`.
        """
        # Imported here, not at module scope: the daemon imports this module on every
        # start to build a cleaner that is disabled by default, and `urllib.request`
        # drags in http.client, ssl and email (~13 ms) for a backend nobody enabled.
        import urllib.error
        import urllib.request

        url = self._config.llm_endpoint.rstrip("/") + path
        req = urllib.request.Request(
            url, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"}
        )
        timeout_s = max(0.1, self._config.llm_timeout_ms / 1000.0)

        class _NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args: Any, **kwargs: Any) -> None:
                return None

        # A redirect would let a loopback server send the request to another host,
        # whose answer would then be typed. No redirect can carry a POST body anyway.
        handlers: list[Any] = [_NoRedirect()]
        # urllib sends even localhost through `http_proxy` (or the system proxy)
        # unless told otherwise, which would carry the text off this machine.
        if is_loopback_endpoint(self._config.llm_endpoint):
            handlers.append(urllib.request.ProxyHandler({}))
        opener = urllib.request.build_opener(*handlers)
        try:
            # S310: the scheme/host is not arbitrary — `_complete` gates this call on
            # `endpoint_is_permitted`, so we are here only for a loopback endpoint or an
            # explicit `llm_allow_remote_endpoint = true`. This comment used to read
            # "localhost only" as a statement of intent; it is now enforced.
            with opener.open(req, timeout=timeout_s) as resp:  # noqa: S310
                body = json.loads(resp.read().decode())
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            logger.debug("LLM cleanup endpoint %s unavailable (%s)", path, exc)
            return None
        return body if isinstance(body, dict) else None


def build_cleaner(config: DisfluencyConfig) -> LlmCleaner | None:
    """Return an :class:`LlmCleaner`, or ``None`` when cleanup is disabled.

    Mirrors ``learning.capture.build_writer`` so the daemon can keep the
    feature fully dormant by holding ``None``.
    """
    if not config.llm_enabled:
        return None
    return LlmCleaner(config)
