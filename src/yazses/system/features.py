"""Capabilities registry — the single source of truth for `yazses features`.

Each capability knows: its display name, the config it reads to tell on/off, a
recommendation tier (so we can advise what to turn on), and — for the toggleable
ones — exactly which config key(s) `yazses features enable/disable` must write.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Callable

from yazses.system.command_routes import other_command_routes

# Recommendation tiers (drive the advice column + enable/disable guard).
CORE = "core"            # always on, not toggleable
DEFAULT_ON = "on"        # on out of the box — keep it
RECOMMENDED = "rec"      # safe and useful — worth turning on
OPTIONAL = "opt"         # enable only if you want that capability
EXPERIMENTAL = "exp"     # known rough edges — not advised yet

_TIER_LABEL = {
    CORE: "core",
    DEFAULT_ON: "recommended (on by default)",
    RECOMMENDED: "recommended",
    OPTIONAL: "optional",
    EXPERIMENTAL: "experimental — not advised yet",
}

# Functional categories — group the (large) capability list under headings in
# `yazses features` instead of one flat table. Order here is the display order.
# A one-line blurb per category explains what the group is for.
CAT_CORE = "Core dictation"
CAT_ACCURACY = "Accuracy & correction"
CAT_FORMAT = "Formatting & structure"
CAT_EDIT = "Editing & navigation"
CAT_COMMANDS = "Commands & automation"
CAT_LANG = "Multilingual"
CAT_ACCESS = "Accessibility & input modalities"
CAT_LEARN = "Learning, memory & analytics"
CAT_CAPTURE = "Conversation & recording capture"

CATEGORY_ORDER: tuple[str, ...] = (
    CAT_CORE, CAT_ACCURACY, CAT_FORMAT, CAT_EDIT, CAT_COMMANDS,
    CAT_LANG, CAT_ACCESS, CAT_LEARN, CAT_CAPTURE,
)

CATEGORY_BLURB: dict[str, str] = {
    CAT_CORE: "The hold-to-talk essentials and how speech is captured and turned into text.",
    CAT_ACCURACY: "Get the words right — bias, correction, and cleanup of what was heard.",
    CAT_FORMAT: "Shape the output — punctuation, structure, casing, code, math, and markup.",
    CAT_EDIT: "Revise, navigate, and manage text and windows by voice.",
    CAT_COMMANDS: "Fire shortcuts, run tools, and automate actions by voice.",
    CAT_LANG: "Dictate, translate, and switch between languages.",
    CAT_ACCESS: "Alternative input, eyes-free feedback, and accessibility aids.",
    CAT_LEARN: "On-device learning, personal memory, and private analytics.",
    CAT_CAPTURE: "Multi-speaker capture, recordings, and noisy-environment focus.",
}


@dataclass(frozen=True)
class Feature:
    name: str
    on: bool
    note: str = ""
    slug: str = ""
    tier: str = OPTIONAL
    why: str = ""
    # A concrete "how to use it" example (spoken trigger or command) shown by
    # `yazses features info <slug>`.
    example: str = ""
    # A one-line "when would I reach for this" scenario, shown by
    # `yazses features info <slug>` as a "Use when:" line.
    use_case: str = ""
    # config writes to flip it; empty = not toggleable from the CLI (core).
    on_writes: tuple = ()
    off_writes: tuple = ()
    # Functional group (one of CATEGORY_ORDER), used to cluster the list.
    category: str = ""
    # Optional pip deps auto-installed on `features enable`: import names to
    # probe, and packages to install when any are missing. Empty = nothing to do.
    check_modules: tuple = ()
    pip_packages: tuple = ()
    # False = designed but not yet wired into any runtime path: enabling it
    # would write a config key nothing reads. `features enable` refuses these.
    wired: bool = True

    @property
    def tier_label(self) -> str:
        if not self.wired:
            return "planned — designed, not yet wired"
        return _TIER_LABEL.get(self.tier, self.tier)

    @property
    def toggleable(self) -> bool:
        return bool(self.on_writes)

    @property
    def inert(self) -> bool:
        """The config turns this on and nothing in this build reads it.

        `features enable` refuses an unwired capability, so this state is not
        reachable today -- but a config seeded by a version before `_UNWIRED`
        existed can still carry the key, and it then reads as a working feature
        on every surface that prints `on` without consulting `wired`.
        """
        return self.on and not self.wired


@dataclass(frozen=True)
class _Def:
    slug: str
    name: str
    note: str
    tier: str
    why: str
    status: Callable
    on_writes: tuple = ()
    off_writes: tuple = ()
    example: str = ""
    # Optional pip deps installed automatically on `features enable`: the import
    # names to probe, and the packages to install when any are missing.
    check_modules: tuple = ()
    pip_packages: tuple = ()


def _bool(section: str, key: str = "enabled") -> tuple:
    """A single boolean config key: enable writes true, disable writes false."""
    on = ((section, key, "true", False),)
    off = ((section, key, "false", False),)
    return on, off


def _preset_requested(cfg) -> bool:
    """``[handsfree] enabled`` as the file says it (see :func:`yazses.config.handsfree_preset`)."""
    from yazses.config import handsfree_preset

    return bool(handsfree_preset(cfg).enabled)


def _sendto_verification() -> str:
    """ADR-031 §5: the clients `sendto` was verified on, read from its validation record.

    Read at call time, so a row added to ``sendto/validation.py::ROWS`` reaches
    `features info` and the generated docs with no edit here.
    """
    from yazses.sendto import validation

    return validation.verification_sentence(validation.ROWS)


# One row per capability. `status` reads the live config; `*_writes` are
# (section, key, value, quote) tuples handed to set_config_key.
def _registry() -> list[_Def]:
    s_on, s_off = _bool("streaming")
    c_on, c_off = _bool("commands")
    m_on, m_off = _bool("macros")
    r_on, r_off = _bool("revise")
    p_on, p_off = _bool("punch_in")
    pr_on, pr_off = _bool("prosody")
    e_on, e_off = _bool("endpoint")
    l_on, l_off = _bool("learning")
    o_on, o_off = _bool("overlay")
    tray_on, tray_off = _bool("tray")
    # Text-target guard is a string setting (clipboard|warn|off), not a bool.
    tgt_on = (("injection", "target_guard", "clipboard", True),)
    tgt_off = (("injection", "target_guard", "off", True),)
    # Enabling picks Simplified: it is what the large majority of Chinese users
    # write, and Taiwan/Hong Kong users can set "traditional" by hand. Disabling
    # restores Whisper's own per-utterance choice rather than forcing the other
    # script, which would be a different opinion, not an off switch.
    han_on = (("stt", "chinese_script", "simplified", True),)
    han_off = (("stt", "chinese_script", "", True),)
    pers_on, pers_off = _bool("stt", "persian_normalisation")
    # STT engine is a string setting: enable selects Parakeet, disable restores
    # the faster-whisper default (stt/factory.py falls back safely either way).
    pk_on = (("stt", "engine", "parakeet", True),)
    pk_off = (("stt", "engine", "faster-whisper", True),)
    # `ms_*` is already mouthswitch's — a collision here silently makes one
    # feature write the other's config key (test_features_write_targets).
    moon_on = (("stt", "engine", "moonshine", True),)
    moon_off = (("stt", "engine", "faster-whisper", True),)
    # Mic-change guard: one toggle drives both the device-change monitor and the
    # silent-streak notifier (both live under [audio]). Distinct var names — `mg_*`
    # is already taken by mousegrid below (a toggle-collision the tests guard against).
    micguard_on = (
        ("audio", "device_change_notify", "true", False),
        ("audio", "silent_streak_notify", "true", False),
    )
    micguard_off = (
        ("audio", "device_change_notify", "false", False),
        ("audio", "silent_streak_notify", "false", False),
    )
    # The only feature in YazSes that opens an outbound connection, so it is
    # OPTIONAL rather than RECOMMENDED and ships off. `uc_*` — `u_*` would collide.
    # The spoken exit from the mic guard's toast (ADR-022). Separate toggle from
    # `mic-guard` on purpose: that one decides whether YazSes *asks*, this one
    # decides whether the question can be answered without a pointer, and it
    # consumes an utterance so it must be opted into on its own.
    mva_on, mva_off = _bool("audio", "voice_answer")
    # Reduced motion is tri-state, not a boolean, so disabling restores "auto"
    # (follow the desktop) rather than writing "off". Forcing full animation on a
    # user whose desktop asked for less would be a different opinion, not an off
    # switch -- the same reasoning as `chinese-script` above.
    rm_on = (("overlay", "reduced_motion", "on", True),)
    rm_off = (("overlay", "reduced_motion", "auto", True),)
    uc_on, uc_off = _bool("general", "update_check")
    pe_on, pe_off = _bool("personalize")
    co_on, co_off = _bool("cocktail")
    # Gaze: enabling also turns on routing, so the feature actually targets the
    # looked-at pane (enabled alone samples the camera but changes nothing).
    fg_on, fg_off = _bool("facegesture")
    bio_on, bio_off = _bool("biosignal")
    g_on = (("gaze", "enabled", "true", False), ("gaze", "route_dictation", "true", False))
    g_off = (("gaze", "enabled", "false", False), ("gaze", "route_dictation", "false", False))
    pg_on, pg_off = _bool("polyglot")
    llm_on, llm_off = _bool("filters.disfluency", "llm_enabled")
    dys_on, dys_off = _bool("accessibility", "dysfluency_friendly")
    vp_on, vp_off = _bool("commands", "voice_punctuation")
    conf_on, conf_off = _bool("confidence")
    stgd_on, stgd_off = _bool("staged")
    ctx_on, ctx_off = _bool("context")
    se_on, se_off = _bool("commands", "spoken_edit")
    re_on, re_off = _bool("recall")
    ag_on, ag_off = _bool("agent")
    pi_on, pi_off = _bool("pilot")
    md_on, md_off = _bool("modality")
    cn_on, cn_off = _bool("continuum")
    br_on, br_off = _bool("bridge")
    tr_on, tr_off = _bool("translate")
    af_on, af_off = _bool("affect")
    dn_on, dn_off = _bool("denoise")
    pd_on, pd_off = _bool("predict")
    # Voice Guard compares each burst with the voiceprint `[voiceprint]` loads, so
    # enabling it alone would leave an inert guard; disabling it leaves `[voiceprint]`
    # alone, since Cocktail Filter and voice profiles read it too.
    # Only its own key, as cocktail does: `[voiceprint]` is shared (cocktail, multi-profile),
    # so a disable that switched it off would silently break them, and an enable that set it
    # could not be undone. inactive_reason() names the missing [voiceprint] step instead.
    vg_on, vg_off = _bool("voiceguard")
    sc_on, sc_off = _bool("scribe")
    rg_on, rg_off = _bool("rag")
    cd_on, cd_off = _bool("codec")
    hl_on, hl_off = _bool("hallucination")
    sn_on, sn_off = _bool("snippets")
    ph_on, ph_off = _bool("phonetic")
    mp_on, mp_off = _bool("voiceprint", "multi_profile")
    as_on, as_off = _bool("autostop")
    mg_on, mg_off = _bool("mousegrid")
    co_on2, co_off2 = _bool("code")
    ma_on, ma_off = _bool("math")
    ww_on, ww_off = _bool("wakeword")
    vh_on, vh_off = _bool("voicehealth")
    ch_on, ch_off = _bool("coach")
    sp_on, sp_off = _bool("smartpaste")
    scr_on, scr_off = _bool("scrub")
    rf_on, rf_off = _bool("reflow")
    ap_on, ap_off = _bool("acoustic_profiles")
    st_on, st_off = _bool("sentiment")
    pn_on, pn_off = _bool("pronunciation")
    rbc_on, rbc_off = _bool("tts", "clone_voice")
    ge_on, ge_off = _bool("gesture")
    ip_on, ip_off = _bool("interpret")
    itn_on, itn_off = _bool("itn")
    rd_on, rd_off = _bool("redaction")
    fa_on, fa_off = _bool("fieldaware")
    cvs_on, cvs_off = _bool("learning", "anonymize_audio")
    cp_on, cp_off = _bool("compose")
    gec_on, gec_off = _bool("gec")
    sg_on, sg_off = _bool("screengrounded")
    hp_on, hp_off = _bool("headpointer")
    hf_on, hf_off = _bool("handsfree")
    lr_on, lr_off = _bool("lipread")
    sn2_on, sn2_off = _bool("sign")
    sym_on, sym_off = _bool("commands", "symbols")
    cv_on, cv_off = _bool("convert")
    tmp_on, tmp_off = _bool("temporal")
    sr_on, sr_off = _bool("commands", "self_repair")
    ss_on, ss_off = _bool("spreadsheet")
    clh_on, clh_off = _bool("cliphistory")
    ag2_on, ag2_off = _bool("audioguard")
    cnd_on, cnd_off = _bool("condense")
    slf_on, slf_off = _bool("slotfill")
    cs2_on, cs2_off = _bool("cmdspotter")
    csf_on, csf_off = _bool("cmdsafety")
    srx_on, srx_off = _bool("spokenregex")
    mk_on, mk_off = _bool("markup")
    fr_on, fr_off = _bool("findreplace")
    # Hotwords: enabling writes the opt-in next to `enabled`, and the feature runs only
    # when both are true. First-run setup in v2.11.0-dev.9..v2.13.0 seeded
    # `[hotwords] enabled = true` into new configs while the slug was unwired, so that
    # line alone is not a choice; only this toggle (CLI, Settings) records one.
    hw_on = (("hotwords", "enabled", "true", False), ("hotwords", "opted_in", "true", False))
    hw_off = (("hotwords", "enabled", "false", False), ("hotwords", "opted_in", "false", False))
    wc_on, wc_off = _bool("windowctl")
    rw_on, rw_off = _bool("commands", "rewrite")
    ci_on, ci_off = _bool("cite")
    lrt_on, lrt_off = _bool("langroute")
    lat_on, lat_off = _bool("latency")
    diz_on, diz_off = _bool("diarize")
    spl_on, spl_off = _bool("spelling")
    gv_on, gv_off = _bool("gitvoice")
    rk_on, rk_off = _bool("reask")
    vbt_on, vbt_off = _bool("verbatim")
    cdx_on, cdx_off = _bool("corrdict")
    fo_on, fo_off = _bool("fileopen")
    jmp_on, jmp_off = _bool("jump")
    shp_on, shp_off = _bool("shellpipe")
    ri_on, ri_off = _bool("recimport")
    mtg_on, mtg_off = _bool("meeting")
    cwp_on, cwp_off = _bool("crowdproof")
    chd_on, chd_off = _bool("chords")
    cmp_on, cmp_off = _bool("compute")
    cst_on, cst_off = _bool("casetransform")
    apr_on, apr_off = _bool("autopair")
    tl_on, tl_off = _bool("timeline")
    bm_on, bm_off = _bool("bookmarks")
    tbl_on, tbl_off = _bool("tablecsv")
    wg_on, wg_off = _bool("wordgoal")
    vt_on, vt_off = _bool("voicetimer")
    # "Send to" (ADR-031): one switch; the targets are a closed table, nothing else to set.
    snd_on, snd_off = _bool("sendto")
    fp_on, fp_off = _bool("focusprofile")
    vj_on, vj_off = _bool("vocaljoystick")
    ec_on, ec_off = _bool("earcon")
    sv_on, sv_off = _bool("spatialvad")
    pp_on, pp_off = _bool("prosodypunct")
    hes_on, hes_off = _bool("hesitation")
    cg_on, cg_off = _bool("contour")
    bre_on, bre_off = _bool("breath")
    wm_on, wm_off = _bool("whispermode")
    ms_on, ms_off = _bool("mouthswitch")
    iv_on, iv_off = _bool("involuntary")
    mv_on, mv_off = _bool("morsevox")
    ckd_on, ckd_off = _bool("checkdigit")
    sb_on, sb_off = _bool("sembr")
    ac_on, ac_off = _bool("acronyms")
    stg_on, stg_off = _bool("styleguard")
    sug_on, sug_off = _bool("suggestmode")
    scp_on, scp_off = _bool("screenplay")
    srs_on, srs_off = _bool("srscap")
    dv_on, dv_off = _bool("diagramvox")
    pb_on, pb_off = _bool("proofback")
    hs_on, hs_off = _bool("hatselect")
    trl_on, trl_off = _bool("translit")
    bo_on, bo_off = _bool("brailleout")
    ol_on, ol_off = _bool("outline")
    dia_on, dia_off = _bool("diacritize")
    sgl_on, sgl_off = _bool("safeglyph")
    wf_on, wf_off = _bool("wordfind")
    lg_on, lg_off = _bool("loadguard")
    eco_on, eco_off = _bool("echo")
    srp_on, srp_off = _bool("srpace")

    defs = [
        _Def("dictation", "Dictation core", "always on", CORE,
             "The core hold-to-talk transcription. Can't be turned off.",
             lambda c: True),
        _Def("commands", "Voice commands", "[commands]", DEFAULT_ON,
             "Spoken commands like 'undo', 'save', 'delete last word'. Keep on.",
             lambda c: c.commands.enabled, c_on, c_off),
        _Def("voice-punctuation", "Voice punctuation", "[commands] voice_punctuation", OPTIONAL,
             "Say 'comma', 'period', 'new line', 'question mark' to insert marks. "
             "Off by default — those words also occur in ordinary speech.",
             lambda c: c.commands.voice_punctuation, vp_on, vp_off),
        _Def("undo", "Mid-Thought Undo", "[revise] — say 'scratch that'", DEFAULT_ON,
             "Say 'scratch that' to drop the last phrase. Keep on.",
             lambda c: c.revise.enabled, r_on, r_off),
        _Def("overlay", "Voice-activity overlay", "[overlay] — sonar rings", OPTIONAL,
             "Sonar rings near the cursor while you talk. Visual only. Off by default: on "
             "Wayland a new window can take keyboard focus and swallow the dictated text.",
             lambda c: c.overlay.enabled, o_on, o_off),
        _Def("tray", "System-tray icon", "[tray] — top-bar menu", DEFAULT_ON,
             "A microphone icon in the top bar; click it to pick/pin your mic, "
             "re-calibrate, and start/stop the daemon. Needs a system tray (GNOME: "
             "AppIndicator extension).",
             lambda c: c.tray.enabled, tray_on, tray_off),
        _Def("target-guard", "Text-target guard", "[injection] target_guard", DEFAULT_ON,
             "When you dictate with no text field focused, don't type into the wrong place "
             "— turn the tray icon yellow and copy the transcript to the clipboard instead. "
             "Precise with AT-SPI (apt install python3-pyatspi gir1.2-atspi-2.0), else "
             "best-effort on X11.",
             lambda c: c.injection.target_guard != "off", tgt_on, tgt_off),
        _Def("chinese-script", "Chinese script (简体/繁體)", "[stt] chinese_script", OPTIONAL,
             "Write Chinese output in one Han script instead of whichever one Whisper "
             "picked for that utterance. Measured on clean Mandarin speech, 13 of 20 "
             "correct transcriptions came back in Traditional characters. Enable for "
             "Simplified (mainland); set [stt] chinese_script = \"traditional\" for "
             "Taiwan/Hong Kong. Only affects Chinese text, so it also needs a "
             "multilingual model ([stt] model without the .en suffix) and "
             "language = \"zh\" — on an English-only model it can do nothing.",
             lambda c: bool(getattr(c.stt, "chinese_script", "")), han_on, han_off),
        _Def("persian-normalisation", "Persian text (فارسی)", "[stt] persian_normalisation",
             OPTIONAL,
             "Writes Arabic Yeh (ي), Alef Maksura (ى) and Arabic Kaf (ك) as the Persian "
             "letters ی and ک, collapses runs of zero-width non-joiners, removes any at the "
             "very start or end of the text, composes the text to Unicode NFC and strips bidi "
             "override controls. Leaves the letters of URLs, emails, paths, version numbers "
             "and Latin identifiers as dictated (the NFC and bidi steps still reach them). "
             "It is not a grammar corrector: it "
             "does not change words, spelling, digits or punctuation. Only applies when "
             "[stt] language is Persian (\"fa\"); on any other language it does nothing. "
             "Off by default, so an upgrade does not change the text you already get.",
             lambda c: bool(getattr(c.stt, "persian_normalisation", False)), pers_on, pers_off),
        _Def("mic-guard", "Mic-change guard", "[audio] device_change_notify", DEFAULT_ON,
             "Notifies + auto-heals when your microphone silently switches (e.g. a "
             "USB-C monitor stealing capture) so dictation never dies in silence. Keep on.",
             lambda c: c.audio.device_change_notify, micguard_on, micguard_off),
        _Def("mic-voice-answer", "Mic guard: answer by voice", "[audio] voice_answer",
             OPTIONAL,
             "Say \"re-calibrate\", \"pin this mic\" or \"ignore\" to answer the mic "
             "guard's toast, instead of clicking it. Without this the daemon asks a "
             "question about your microphone that only a pointer can answer -- and the "
             "person seeing it is the one whose dictation just stopped. Off by default "
             "because it consumes a burst that would otherwise be typed; the whole "
             "utterance must be the answer, and only within 45s of the toast.",
             lambda c: bool(getattr(c.audio, "voice_answer", False)), mva_on, mva_off),
        _Def("overlay-reduced-motion", "Overlay: reduced motion",
             "[overlay] reduced_motion", OPTIONAL,
             "Stops the overlay's rings travelling: one steady ring while you speak, "
             "brightness in discrete steps. The default is \"auto\", which already "
             "follows GNOME/macOS/Windows' own reduce-animations setting -- enable this "
             "only if your desktop has no such setting YazSes can read (KDE, Xfce, a "
             "bare WM). Disabling restores \"auto\", not full motion.",
             lambda c: getattr(c.overlay, "reduced_motion", "auto") == "on",
             rm_on, rm_off),
        _Def("update-check", "Update check", "[general] update_check", OPTIONAL,
             "Tells you once when a newer YazSes is released, with the exact steps "
             "to update. OFF by default and the only thing here that touches the "
             "network — it asks github.com/PyPI for a version number and nothing else.",
             lambda c: bool(getattr(c.general, "update_check", False)), uc_on, uc_off),
        _Def("dysfluency", "Dysfluency-Friendly", "[accessibility]", RECOMMENDED,
             "Collapses stutters/repeats (b-b-because→because). Try it if you "
             "stutter or have dysarthria. On after first-run setup (the config key "
             "itself defaults to off).",
             lambda c: c.accessibility.dysfluency_friendly, dys_on, dys_off),
        _Def("punch-in", "Punch-In", "[punch_in] — re-speak to fix", OPTIONAL,
             "Re-speak a phrase to correct the last one. Handy, safe.",
             lambda c: c.punch_in.enabled, p_on, p_off),
        _Def("prosody", "Prosody Ink", "[prosody] — pause→¶, emphasis→bold", OPTIONAL,
             "Turns pauses into paragraphs and stressed words into bold.",
             lambda c: c.prosody.enabled, pr_on, pr_off),
        _Def("ghost-ahead", "Ghost Ahead", "[endpoint] — endpoint pre-warm", OPTIONAL,
             "Pre-warms the decoder for slightly faster first words.",
             lambda c: c.endpoint.enabled, e_on, e_off),
        _Def("macros", "Say-Macro", "[macros]", OPTIONAL,
             "Speak a trigger word to expand canned text. Needs setup.",
             lambda c: c.macros.enabled, m_on, m_off),
        _Def("read-back", "Read-Back Loop", "[tts] + [accessibility] read_back", OPTIONAL,
             "Speaks the transcript back to you (accessibility). Downloads a TTS "
             "model on first use.",
             lambda c: c.tts.enabled and c.accessibility.read_back != "off",
             (("tts", "enabled", "true", False), ("accessibility", "read_back", "final", True)),
             # `[tts] enabled` is cleared here too. Disabling used to write only
             # `read_back = "off"`, so the catalogue reported the feature off while
             # `[tts] enabled` stayed true -- and `build_tts` returns a live backend for
             # that, which on a machine with the `tts` extra loads Kokoro and, per
             # `tts/download.py`, fetches ~340 MB the first time. This is the only
             # feature that writes the key, so nothing else depends on it staying on.
             (("tts", "enabled", "false", False), ("accessibility", "read_back", "off", True))),
        _Def("personalize", "Voiceprint Mind (personalize)", "[personalize] — vocab bias", OPTIONAL,
             "Biases STT toward terms you use often. Local only.",
             lambda c: c.personalize.enabled, pe_on, pe_off),
        _Def("polyglot", "Polyglot Switch", "[polyglot] — mixed-language", OPTIONAL,
             "Would decode a burst that mixes the two languages of a declared pair with a "
             "code-switch adapter you train yourself (ADR-v2-008). Not wired: no decode path "
             "produces the per-span language IDs the router needs, so every burst is decoded "
             "by the [stt] model whatever [polyglot] says.",
             lambda c: c.polyglot.enabled, pg_on, pg_off),
        _Def("streaming", "Streaming transcription", "[streaming]", OPTIONAL,
             "Injects words live as you speak (overtype). Off by default because "
             "it can fight some editors; enable if you want live text.",
             lambda c: c.streaming.enabled, s_on, s_off),
        _Def("stt-parakeet", "Parakeet STT engine (high accuracy)", "[stt] engine", OPTIONAL,
             "Swaps Whisper for NVIDIA Parakeet TDT: 2.06% word error rate "
             "against whisper-large-v3's 3.23% on 200 LibriSpeech utterances, at "
             "roughly twice whisper-small's CPU speed, and an eighth of "
             "large-v3's insertions. English only (v2). Downloads the model "
             "(~600 MB) on first use; disable restores faster-whisper.",
             lambda c: (c.stt.engine or "").strip().lower() == "parakeet",
             pk_on, pk_off),
        _Def("stt-moonshine", "Moonshine STT engine (fast, short bursts)", "[stt] engine",
             OPTIONAL,
             "Swaps Whisper for Moonshine, which is built for short segments on "
             "CPU — the shape of hold-to-talk. Needs only onnxruntime and "
             "tokenizers (no torch), so it is a much smaller install than the "
             "alternatives. English only; no per-word timings. Disable restores "
             "faster-whisper.",
             lambda c: (c.stt.engine or "").strip().lower() == "moonshine",
             moon_on, moon_off),
        _Def("learning", "Learning loop", "[learning] — yazses tune", OPTIONAL,
             "Records an encrypted local corpus so `yazses tune` can improve "
             "accuracy. Opt-in; nothing leaves your machine.",
             lambda c: c.learning.enabled, l_on, l_off),
        _Def("llm-cleanup", "LLM cleanup", "[filters.disfluency]", OPTIONAL,
             "Reformats dictation with a small offline LLM. Needs a model file.",
             lambda c: c.filters.disfluency.llm_enabled, llm_on, llm_off),
        _Def("staged", "Staged dictation", "[staged] — review before it types", OPTIONAL,
             "Dictation lands in a buffer you review instead of typing straight into "
             "the app; `yazses staged commit` types it. For code and terminals, where a "
             "mis-transcribed token is a command you did not mean to run.",
             lambda c: c.staged.enabled, stgd_on, stgd_off),
        _Def("confidence", "Confidence Ink", "[confidence] — mark unsure words", OPTIONAL,
             "Marks words Whisper was unsure about so you can re-pick them by voice "
             "instead of re-dictating. Uses Whisper's own confidence; local only.",
             lambda c: c.confidence.enabled, conf_on, conf_off),
        _Def("spoken-edit", "Spoken Edit Mode", "[commands] spoken_edit", OPTIONAL,
             "Edit the last dictation by voice ('change their to there', 'delete the "
             "last sentence'). Command-key gated. Off by default.",
             lambda c: c.commands.spoken_edit, se_on, se_off),
        _Def("context", "Context-Primed Dictation", "[context] — window/selection terms", OPTIONAL,
             "Primes STT with terms from the active window/selection so domain words "
             "are transcribed right. Read transiently, never stored. Linux only. Off by default.",
             lambda c: c.context.enabled, ctx_on, ctx_off),
        _Def("continuum", "Accessibility Continuum", "[continuum] — quiet-speech mode", OPTIONAL,
             "Whisper/Low-Effort Mode lowers the mic gate so quiet or effortful speech "
             "is still captured (no shouting). Semantic capture is opt-in. Off by default.",
             lambda c: c.continuum.enabled, cn_on, cn_off),
        _Def("wakeword", "Wake-Word Activation", "[wakeword] — 'Hey Yaz', experimental", EXPERIMENTAL,
             "Start dictation hands-free by saying a keyword. Always-listening (local only, "
             "nothing stored until it fires). Needs the wakeword extra. Off by default.",
             lambda c: c.wakeword.enabled, ww_on, ww_off),
        _Def("hatselect", "HatSelect Structural Editing", "[hatselect] — address tokens by spoken label",
             EXPERIMENTAL,
             "Every visible token gets a spoken label so you can edit structurally — 'select alpha to "
             "charlie', 'delete bravo' — without cursor motions (Cursorless-style). Off by default.",
             lambda c: c.hatselect.enabled, hs_on, hs_off),
        _Def("translit", "Transliteration", "[translit] — romanized → native script", OPTIONAL,
             "Dictate your native language in Latin letters ('salam, chetori?') and inject the native "
             "script — Whisper nails romanized phonetics where native audio fails. Off by default.",
             lambda c: c.translit.enabled, trl_on, trl_off),
        _Def("brailleout", "BrailleOut", "[brailleout] — dictation as Unicode Braille", OPTIONAL,
             "Emit Grade-2 (UEB) Unicode Braille cells so a Braille-display or DeafBlind user gets "
             "dictation directly in Braille — no screen-reader round-trip. Off by default.",
             lambda c: c.brailleout.enabled, bo_on, bo_off),
        _Def("outline", "Spoken Outline", "[outline] — voice-driven outline tree", OPTIONAL,
             "Say 'new item / indent / promote / collapse' to drive a live outline tree and render "
             "it as Markdown or OPML — structured idea capture by voice. Off by default.",
             lambda c: c.outline.enabled, ol_on, ol_off),
        _Def("diacritize", "Diacritize", "[diacritize] — restore dropped diacritics", OPTIONAL,
             "Restore the diacritics ASR drops — 'cafe' → 'café', 'naive' → 'naïve' — via an "
             "unambiguous lexicon (ambiguous words left alone). Off by default.",
             lambda c: c.diacritize.enabled, dia_on, dia_off),
        _Def("safeglyph", "SafeGlyph", "[safeglyph] — flag homoglyph hazards", OPTIONAL,
             "Flag Unicode confusables in dictated identifiers/URLs — Cyrillic 'а' vs Latin 'a', "
             "zero-width characters, mixed-script words — before they are injected. Off by default.",
             lambda c: c.safeglyph.enabled, sgl_on, sgl_off),
        _Def("wordfind", "WordFind Reverse Dictionary", "[wordfind] — describe a word, get it", OPTIONAL,
             "Offline reverse dictionary for tip-of-the-tongue moments — 'the word for when water "
             "turns to gas' → a ranked shortlist (evaporation, …). Anomia/AAC-friendly. Off by default.",
             lambda c: c.wordfind.enabled, wf_on, wf_off),
        _Def("loadguard", "LoadGuard", "[loadguard] — cognitive-load guardrails", OPTIONAL,
             "When your speech shows rising cognitive load (pauses, fillers, slowdown), widen "
             "confirmations and defer risky actions instead of firing them. Off by default.",
             lambda c: c.loadguard.enabled, lg_on, lg_off),
        _Def("echo", "Echo Own-Audio Replay", "[echo] — 'play that back'", OPTIONAL,
             "Say 'play that back' to replay your own captured audio for a text span (not TTS) — "
             "catch homophone/ASR errors by ear, eyes-free. Off by default.",
             lambda c: c.echo.enabled, eco_on, eco_off),
        _Def("srpace", "Screen-Reader Pacing", "[srpace] — pace injection to a screen reader", OPTIONAL,
             "Pace injected text to a screen reader's reading rate, clause-chunked, instead of one "
             "burst — so the screen reader can announce it coherently. Off by default.",
             lambda c: c.srpace.enabled, srp_on, srp_off),
        _Def("diagramvox", "Diagrams-as-Code by Voice", "[diagramvox] — dictate a flowchart", OPTIONAL,
             "Dictate a flowchart ('start goes to login; login goes to dashboard if success') and get "
             "Mermaid/Graphviz source — draw diagrams without a mouse or canvas. \"And\" fans a clause "
             "out to multiple sources or destinations, so one utterance can describe a whole graph, not "
             "just one edge. Off by default.",
             lambda c: c.diagramvox.enabled, dv_on, dv_off),
        _Def("proofback", "Interruptible Proofreading", "[proofback] — barge-in read-back editing",
             EXPERIMENTAL,
             "Hold the dictation key while a dictation is being read back: the word being read is "
             "marked, and what you say next replaces the text from that word to the end of that "
             "dictation — eyes-free proofreading. Needs Read-Back on. Experimental: word timing "
             "is estimated, untested on real hardware. Off by default.",
             lambda c: c.proofback.enabled, pb_on, pb_off),
        _Def("screenplay", "Screenplay Auto-Format", "[screenplay] — dialogue → Fountain", OPTIONAL,
             "Formats dictated scenes and dialogue as Fountain screenplay markup (scene headings, "
             "character cues, smart curly quotes). For screenwriters and playwrights. Off by default.",
             lambda c: c.screenplay.enabled, scp_on, scp_off),
        _Def("srscap", "Spaced-Repetition Capture", "[srscap] — voice → Anki cloze cards", OPTIONAL,
             "Say 'remember that X is Y' mid-dictation and it makes a local Anki cloze study card, "
             "scheduled by SM-2 — study material captured in the flow of work. Off by default.",
             lambda c: c.srscap.enabled, srs_on, srs_off),
        _Def("styleguard", "Style-Consistency Enforcer", "[styleguard] — apply your house style", OPTIONAL,
             "Applies your style sheet to each dictation ('e-mail' not 'email', US spelling, 'cannot' "
             "not 'can not') so terminology stays consistent — a Vale-lite pass. Off by default.",
             lambda c: c.styleguard.enabled, stg_on, stg_off),
        _Def("suggestmode", "Suggestion-Mode Dictation", "[suggestmode] — edits as tracked changes",
             OPTIONAL,
             "Emits dictated edits as CriticMarkup tracked changes ({++add++}, {--cut--}, {~~old~>"
             "new~~}) for an editor to review later, instead of applying them. Off by default.",
             lambda c: c.suggestmode.enabled, sug_on, sug_off),
        _Def("sembr", "Semantic Line Breaks", "[sembr] — one clause per source line", OPTIONAL,
             "Breaks dictated prose one clause per line so git diffs and merges stay clean — the "
             "rendered output is unchanged. For anyone versioning prose in git. Off by default.",
             lambda c: c.sembr.enabled, sb_on, sb_off),
        _Def("acronyms", "Acronym & Glossary Manager", "[acronyms] — expand on first use", OPTIONAL,
             "Expands an acronym on first mention ('World Health Organization (WHO)'), contracts it "
             "after, and warns about acronyms you never defined. Off by default.",
             lambda c: c.acronyms.enabled, ac_on, ac_off),
        _Def("morsevox", "Vocal Morse", "[morsevox] — two-tone Morse text entry", EXPERIMENTAL,
             "Type by Morse with your voice: a short hum is a dot, a long hum a dash, and each "
             "decoded letter is typed (speech-to-text is not run). Start it hands-free by "
             "humming one long steady tone (1.5 s) or by saying 'morse mode'; 3 s of silence "
             "ends it, and so does the end-of-work prosign SK (...-.-, keyed as one "
             "character), which is not typed. Adapts the dot/dash timing to your rhythm. With the hum entry on, the "
             "microphone stays open (a level only). For minimal-ability users. Experimental: "
             "timings tuned on synthetic signals only. Off by default.",
             lambda c: c.morsevox.enabled, mv_on, mv_off),
        _Def("checkdigit", "Checksum-Validated Entry", "[checkdigit] — verify dictated ID numbers",
             RECOMMENDED,
             "Runs dictated account/ID numbers (credit card, IBAN, ISBN) through their check-digit "
             "algorithm and flags a mis-heard digit before it lands — with fix suggestions. "
             "On after first-run setup (the config key itself defaults to off).",
             lambda c: c.checkdigit.enabled, ckd_on, ckd_off),
        _Def("mouthswitch", "Mouth-Sound Switch Access", "[mouthswitch] — scan-and-select by mouth sounds",
             EXPERIMENTAL,
             "Single-switch scanning with non-verbal mouth sounds, for people who can't produce "
             "reliable speech: a lip pop starts (or stops) a highlight in the overlay that steps "
             "through Enter, Undo, Scroll up, Scroll down and Click every 1.2 s, and a tongue "
             "click runs the lit one; the scan keeps going on that item, so another click "
             "repeats it. Armed by `yazses handsfree resume`, stopped by `handsfree "
             "pause`. Where the overlay cannot run, each step is announced instead with an "
             "earcon and, with [tts] on, the item's name; `[mouthswitch] speak_names` says "
             "the names without turning on read-back of your dictation. Thresholds tuned on "
             "synthetic sounds only. Off by default.",
             lambda c: c.mouthswitch.enabled, ms_on, ms_off),
        _Def("involuntary", "Involuntary-Vocalization Excision", "[involuntary] — drop coughs & sneezes",
             OPTIONAL,
             "Detects and deletes involuntary sounds (cough, throat-clear, sneeze) from the stream so "
             "they never become garbage tokens or spurious commands. Off by default.",
             lambda c: c.involuntary.enabled, iv_on, iv_off),
        _Def("breath", "Breath-Paced Dictation", "[breath] — segment by natural breath groups", OPTIONAL,
             "Uses your natural breath onsets as sentence/paragraph boundaries, so dictation chunks "
             "the way you actually breathe — even without silent pauses. Off by default.",
             lambda c: c.breath.enabled, bre_on, bre_off),
        _Def("whispermode", "Whisper-Aware Mode", "[whispermode] — accurate whispered dictation",
             OPTIONAL,
             "Detects when you drop to a whisper and adapts gain, VAD, and the STT prompt so quiet "
             "dictation stays accurate in shared or private spaces. Off by default.",
             lambda c: c.whispermode.enabled, wm_on, wm_off),
        _Def("hesitation", "Hesitation-Hold Endpointing", "[hesitation] — don't cut off filled pauses",
             EXPERIMENTAL,
             "Holds the turn open when you trail off with a filled hesitation ('annnd… uhh…') instead "
             "of cutting you off — for anyone who thinks out loud. Needs hands-free [autostop]: it "
             "only lengthens that silence timeout. Tuned on synthetic signals only. Off by default.",
             lambda c: c.hesitation.enabled, hes_on, hes_off),
        _Def("contour", "Pitch-Contour Gestures", "[contour] — hum a shape to run a command",
             EXPERIMENTAL,
             "Hum a pitch shape as a word-free command: rising = confirm, falling = cancel, rise-fall "
             "= undo; a flat hum does nothing. Fires only on an empty or hum-only transcript of "
             "mostly-voiced audio, with thresholds tuned on synthetic tones only. Off by default.",
             lambda c: c.contour.enabled, cg_on, cg_off),
        _Def("spatialvad", "Beam-Steered Spatial VAD", "[spatialvad] — 2-mic direction gate", OPTIONAL,
             "With a stereo/2-mic input, drops any sound not coming from your seat (a TV, a "
             "colleague) by its arrival direction — enrollment-free, complements Cocktail Filter. "
             "Off by default.",
             lambda c: c.spatialvad.enabled, sv_on, sv_off),
        _Def("prosodypunct", "Prosodic Auto-Punctuation", "[prosodypunct] — punctuation from prosody",
             OPTIONAL,
             "Inserts periods and commas from the pauses in how you speak — no need to say 'comma' "
             "or 'period'. Fills gaps only: punctuation the recognizer already wrote is kept. "
             "Batch dictation only. Off by default.",
             lambda c: c.prosodypunct.enabled, pp_on, pp_off),
        _Def("vocaljoystick", "Vocal Joystick", "[vocaljoystick] — analog cursor control by voice",
             EXPERIMENTAL,
             "Continuous cursor control by sustaining vowels — 'eee' up-left, 'ooo' up-right, 'ahh' "
             "down-right, louder = faster, a held pitch jump = click. No words. Armed by `yazses "
             "handsfree resume`, stopped by `handsfree pause`; thresholds tuned on synthetic "
             "signals only. For severe motor impairment. Off by default.",
             lambda c: c.vocaljoystick.enabled, vj_on, vj_off),
        _Def("earcon", "Earcon Feedback", "[earcon] — non-speech state tones", OPTIONAL,
             "Tiny structured tones signal daemon state eyes-free (rising motif = recording, buzz = "
             "low confidence, chime = command done) — faster than spoken read-back. Off by default.",
             lambda c: c.earcon.enabled, ec_on, ec_off),
        _Def("voicetimer", "Local Voice Timer", "[voicetimer] — offline timers & break reminders", OPTIONAL,
             "Set a timer or break reminder by voice: hold the command key and say 'set a timer "
             "for 25 minutes'; 'cancel the timer' stops it. Announced by a desktop notification "
             "— fully offline, no phone or cloud assistant. Needs [hotkey] command_key bound. "
             "Off by default.",
             lambda c: c.voicetimer.enabled, vt_on, vt_off),
        _Def("focusprofile", "Focus-Class Auto-Profile", "[focusprofile] — auto grammar per app class",
             RECOMMENDED,
             "Auto-selects the dictation profile from the focused window's class (terminal→shell, "
             "editor→code, browser→prose) so you never switch profiles by hand. On after first-run setup (the config key itself defaults to off).",
             lambda c: c.focusprofile.enabled, fp_on, fp_off),
        _Def("tablecsv", "Spoken Table Entry", "[tablecsv] — dictate rows of data", OPTIONAL,
             "Bulk data entry by voice: 'row: Ada, 1815, London' types tab/comma cells and 'next "
             "row' moves down. For spreadsheets and forms. Off by default.",
             lambda c: c.tablecsv.enabled, tbl_on, tbl_off),
        _Def("wordgoal", "Word-Count & Goal Tracker", "[wordgoal] — track your writing goal", OPTIONAL,
             "Counts dictated words and tracks a goal: say 'goal 500 words', then 'how many words "
             "so far?' for spoken progress. Off by default.",
             lambda c: c.wordgoal.enabled, wg_on, wg_off),
        _Def("timeline", "Voice Undo/Redo Timeline", "[timeline] — undo YazSes output by voice", RECOMMENDED,
             "Undo/redo YazSes's own output across bursts by voice — 'undo the last sentence', "
             "'redo' — even where the app's Ctrl+Z is unreliable. On after first-run setup (the config key itself defaults to off).",
             lambda c: c.timeline.enabled, tl_on, tl_off),
        _Def("bookmarks", "Session Bookmarks", "[bookmarks] — checkpoints in a long session", OPTIONAL,
             "Drop named anchors in a long dictation ('bookmark here as intro') and jump back "
             "('jump to my last bookmark') after a break. Off by default.",
             lambda c: c.bookmarks.enabled, bm_on, bm_off),
        _Def("casetransform", "Voice Case Transform", "[casetransform] — recase the selection", OPTIONAL,
             "Recase the selected text by voice: 'make this snake_case', 'Title Case', 'SHOUT', "
             "'camelCase'. Off by default.",
             lambda c: c.casetransform.enabled, cst_on, cst_off),
        _Def("autopair", "Auto-Pairing & Wrap", "[autopair] — balance brackets, wrap selection", OPTIONAL,
             "Balances brackets/quotes in dictated code and wraps a selection ('wrap this in "
             "parens'). Off by default.",
             lambda c: c.autopair.enabled, apr_on, apr_off),
        # OPTIONAL, not RECOMMENDED. The recommended tier is what `firstrun` writes into
        # a fresh config, and nothing reads `[chords] enabled` -- `yazses chords` is a CLI
        # command that renders a chord and never consults it. Seeding it made every new
        # install carry a key that does nothing while `yazses features` listed the
        # capability as ON, and contradicted this entry's own "Off by default".
        # The text used to say "Say any shortcut and it's pressed": no dictation path
        # parses a chord and nothing presses one (`chords/parse.py` is imported by the
        # CLI command alone), so it now describes the command that exists.
        _Def("chords", "Chorded Shortcut Synthesis", "[chords] — spoken shortcut → key-combo text", OPTIONAL,
             "Run `yazses chords \"<spoken shortcut>\"` — 'press control shift P', 'escape "
             "twice', 'hit F5' → it prints the key combo (ctrl+shift+p), one per line, to "
             "review, script or bind. A command-line tool: it presses nothing, and dictation "
             "does not recognise spoken shortcuts. The command works whether or not "
             "[chords] enabled is set — nothing reads that key.",
             lambda c: c.chords.enabled, chd_on, chd_off),
        _Def("compute", "Inline Compute", "[compute] — types the answer", RECOMMENDED,
             "Say 'what's 15% of 240' and it types 36. On-device arithmetic and percentages, no "
             "cloud calculator. On after first-run setup (the config key itself defaults to off).",
             lambda c: c.compute.enabled, cmp_on, cmp_off),
        _Def("recimport", "Recording Import", "[recimport] — transcribe existing files", OPTIONAL,
             "Run `yazses transcribe <file>` to batch-transcribe voice memos/lectures/meetings "
             "offline to .txt/.md/.srt/.vtt/.json. Add --diarize to tag who said what "
             "('Speaker 1: …'), --names/--rename or an enrolled voiceprint for real names. "
             "Needs the diarization extra for speaker tags. Off by default.",
             lambda c: c.recimport.enabled, ri_on, ri_off),
        _Def("meeting", "Meeting Mode", "[meeting] — hands-free meeting scribe", OPTIONAL,
             "`yazses meeting start` records a whole meeting hands-free (no key to hold), "
             "streams a live transcript, and at `yazses meeting stop` writes a speaker-labelled "
             "transcript ('Alice: …', 'You: …') plus opt-in notes. Speakers are found by voice "
             "embedding + clustering (auto count); fix a miscount with `yazses meeting relabel`. "
             "Needs the diarization extra for speaker tags. On-device; off by default.",
             lambda c: c.meeting.enabled, mtg_on, mtg_off),
        _Def("crowdproof", "Crowd-Proof Dictation", "[crowdproof] — dictate in a crowd", EXPERIMENTAL,
             "Reconstructs your enrolled voice out of overlapping babble before STT, so dictation "
             "survives an open-plan office or café. Needs the crowdproof extra. Off by default.",
             lambda c: c.crowdproof.enabled, cwp_on, cwp_off),
        _Def("jump", "Voice Jump-to-Symbol", "[jump] — jump to a line or symbol", OPTIONAL,
             "Run `yazses jump \"<target>\"` — 'jump to function tokenize', 'go to line "
             "240' → the editor moves there (fuzzy symbol match, or a search fallback). It is "
             "a command you run; speech does not trigger it. Needs pynvim (the lsp extra) and "
             "$NVIM: run it from a terminal inside Neovim, or set NVIM to the address you gave "
             "`nvim --listen`. VS Code is not supported for jumping: its "
             "bridge is context-only and no YazSes VS Code extension is published. Off by default.",
             lambda c: c.jump.enabled, jmp_on, jmp_off),
        _Def("shellpipe", "Spoken Shell Pipeline Builder", "[shellpipe] — build pipelines, preview first", OPTIONAL,
             "Speak stages ('list files, pipe to grep error, pipe to word count') → renders 'ls | "
             "grep error | wc -l' as text for you to review and run yourself. It never executes "
             "anything. Off by default.",
             lambda c: c.shellpipe.enabled, shp_on, shp_off),
        _Def("corrdict", "Self-Learning Correction Dictionary", "[corrdict] — auto-fix your recurring errors", RECOMMENDED,
             "Learns the ASR errors you keep fixing (e.g. 'yaz says' → 'YazSes') and applies them "
             "automatically to future output. High-precision, from your own edits. On after first-run setup (the config key itself defaults to off).",
             lambda c: c.corrdict.enabled, cdx_on, cdx_off),
        _Def("fileopen", "Voice Fuzzy File Open", "[fileopen] — open files by voice", OPTIONAL,
             "Run `yazses fileopen \"<spoken query>\"` to fuzzy-match your local files and open "
             "the best one — 'open the notes about the mortgage'. Shows the match and asks "
             "before launching unless you pass --yes. `[fileopen] threshold` sets how close a "
             "match has to be. Mouse-free. Off by default.",
             lambda c: c.fileopen.enabled, fo_on, fo_off),
        _Def("reask", "Confidence-Gated Re-Ask", "[reask] — resolve uncertain words", OPTIONAL,
             "When Whisper is unsure which of their/there, to/too/two, its/it's... you said, "
             "the burst waits and a notification lists the options. Say 'first', 'second', "
             "'third' or the word itself to patch just that word; anything else releases the "
             "text unchanged, and an unanswered hold goes to the clipboard after ten seconds. "
             "Fires only on one uncertain word at a time. `[reask] threshold` is the "
             "log-probability below which a word counts as unsure. Off by default.",
             lambda c: c.reask.enabled, rk_on, rk_off),
        _Def("verbatim", "Verbatim / Autoformat Toggle", "[verbatim] — freeze formatting on command", RECOMMENDED,
             "Say 'dictate verbatim' on its own to freeze all formatting (ITN, punctuation, reflow) "
             "for exact capture, 'resume formatting' on its own to restore. On after first-run setup (the config key itself defaults to off).",
             lambda c: c.verbatim.enabled, vbt_on, vbt_off),
        _Def("spelling", "Phonetic Spelling Mode", "[spelling] — NATO → exact characters", RECOMMENDED,
             "A character-exact mode for passwords/codes/IDs: hold the command key and say "
             "'spell capital alpha bravo double lima' → 'Abll'. Handles digits and symbols. "
             "Needs [hotkey] command_key bound. On after first-run setup (the config key itself defaults to off).",
             lambda c: c.spelling.enabled, spl_on, spl_off),
        # A command-line tool, not a voice path: `yazses gitvoice` is the only way in, and
        # it never consults `[gitvoice] enabled`. This text used to promise a spoken
        # confirm and a spoken undo; neither exists (2026-10-21 docs audit).
        _Def("gitvoice", "Voice Git Choreographer", "[gitvoice] — safe git by voice", OPTIONAL,
             "Run `yazses gitvoice \"<spoken git command>\"` — 'commit with message …', "
             "'create branch feature slash login', 'push to main' → it prints the git command "
             "and how to undo it. `--run` runs it; a destructive one (force-push, reset --hard, "
             "branch -D, discarding changes) also needs `--yes`. A command-line tool: nothing "
             "is spoken, there is no spoken confirm, and dictation never runs git. The "
             "command works whether or not [gitvoice] enabled is set — nothing reads that key.",
             lambda c: c.gitvoice.enabled, gv_on, gv_off),
        # OPTIONAL, not RECOMMENDED: first run seeds the RECOMMENDED tier, and this row
        # would then load a second Whisper model (~116 MB RSS for tiny.en, ADR-029) on
        # every new install whose own description says "Off by default".
        _Def("latency", "Adaptive Latency Governor", "[latency] — load-aware decode", OPTIONAL,
             "Adapts decoding to system load: while the 1-minute load average is at or above "
             "[latency] high_load it decodes with [latency] light_model at a greedy beam, and "
             "otherwise with your normal model. The light model loads in the background the first "
             "time that happens and then stays resident (~75 MB for tiny.en) unless [residency] "
             "latency_keep_alive_s releases it after that many idle seconds. POSIX only — Windows "
             "exposes no load average, and there the governor says so and stays off. The "
             "speculative-decoding half of ADR-v2-073 is designed but not built. Off by default.",
             lambda c: c.latency.enabled, lat_on, lat_off),
        _Def("diarize", "Diarized Conversation Capture", "[diarize] — attributed multi-speaker", OPTIONAL,
             "Capture a live conversation as attributed Markdown (**Alice:** …) and rename "
             "speakers by voice ('call speaker two Alice'). Needs the diarize extra. Off by default.",
             lambda c: c.diarize.enabled, diz_on, diz_off),
        _Def("cite", "Citation-by-Voice", "[cite] — cite from your local .bib", OPTIONAL,
             "Say 'cite Vaswani 2017' and it inserts a formatted citation from your local BibTeX "
             "library, fully offline. Off by default.",
             lambda c: c.cite.enabled, ci_on, ci_off),
        _Def("langroute", "Per-Language Auto Switching", "[langroute] — detect & swap model", OPTIONAL,
             "Detects the language you speak and hot-swaps to its specialized model + punctuation, "
             "no manual toggle. Needs the per-language model files. Off by default.",
             lambda c: c.langroute.enabled, lrt_on, lrt_off),
        _Def("hotwords", "Hotwords", "[hotwords] — fix mis-heard names/jargon", OPTIONAL,
             "Repairs names and jargon from your vocabulary (`yazses vocab`, plus [hotwords] "
             "terms) that the recogniser mis-heard, after decoding, with any engine. A word is "
             "only changed when it sounds the same and is spelled almost the same, and each "
             "change is logged. It does not bias the decoder itself. Off by default.",
             lambda c: c.hotwords.active, hw_on, hw_off),
        _Def("rewrite", "Offline Command Mode (rewrite selection)", "[commands] rewrite",
             OPTIONAL,
             "Select text, hold the command key and say 'make this shorter' or 'fix "
             "the grammar' — the selection is rewritten in place by the LOCAL model. "
             "Needs a GGUF configured under [filters.disfluency]. Nothing leaves your "
             "machine, and a rewrite that fails its safety checks leaves your text "
             "untouched. Linux only: Windows and macOS cannot read the selection yet. "
             "Off by default.",
             lambda c: c.commands.rewrite, rw_on, rw_off),
        # Describes focusing only, because that is all that runs. The layout verbs
        # ("move window left half", "maximize", "workspace 3") were advertised here
        # for a long time and none of them worked: their grammar lives in
        # windowctl/commands.py, which nothing imports, and the WindowBackend
        # protocol has only list_windows() and focus() — so there is no method that
        # could carry out a WmAction even once it were wired. Enabling the feature
        # succeeded and the examples did nothing, which is worse than not offering
        # it. Guarded by tests/test_windowctl_promises.py -- which now reads the
        # `example` and `use_case` dicts too. It scanned only name+why, and both of
        # those live far away in `_EXAMPLES`/`_USE_CASES`, so "move window left half"
        # and "workspace 3" survived the correction in the two lines printed directly
        # underneath it by `yazses features info`.
        _Def("windowctl", "Voice Window Control", "[windowctl] — focus and arrange windows", OPTIONAL,
             "Say 'focus the browser' to raise a window by name, or 'move window left "
             "half', 'maximize', 'workspace 3' to arrange them. X11 only (Wayland does "
             "not let one app focus or move another's window). Off by default.",
             lambda c: c.windowctl.enabled, wc_on, wc_off),
        _Def("markup", "Structured-Markup Dictation", "[markup] — speak lists & tables", OPTIONAL,
             "Speak structure and get Markdown/org: 'bullet list: apples; oranges' → a list; "
             "'table columns Name, Age; row Alice, 30' → a table. Off by default.",
             lambda c: c.markup.enabled, mk_on, mk_off),
        _Def("findreplace", "Document Find-and-Replace", "[findreplace] — edit the whole document", OPTIONAL,
             "Edit the whole document by voice: 'replace every utilise with use'. Not just the "
             "last utterance. Off by default.",
             lambda c: c.findreplace.enabled, fr_on, fr_off),
        _Def("cmdsafety", "Command Safety Gate", "[cmdsafety] — confirm dangerous commands", RECOMMENDED,
             "Holds a destructive dictated command (rm -rf, mkfs, dd, curl|sh, force-push) until "
             "you say 'confirm', so a misrecognition can't fire it. Judged on the command text, "
             "not on which window is focused, so it still protects on Wayland. On after first-run setup (the config key itself defaults to off).",
             lambda c: c.cmdsafety.enabled, csf_on, csf_off),
        _Def("spokenregex", "Spoken Regex Builder", "[spokenregex] — dictate search patterns", OPTIONAL,
             "Build regexes by voice: hold the command key and say 'regex four digits dash "
             "two digits' → \\d{4}-\\d{2}. Feeds find dialogs and grep. Needs "
             "[hotkey] command_key bound. Off by default.",
             lambda c: c.spokenregex.enabled, srx_on, srx_off),
        _Def("slotfill", "Slot-Filling Dictation", "[slotfill] — one utterance → a form", OPTIONAL,
             "Speak once and fill a named-field template: 'bug in login, high priority, affects "
             "Firefox' routes each value to its field. Off by default.",
             lambda c: c.slotfill.enabled, slf_on, slf_off),
        _Def("cmdspotter", "Few-Shot Command Spotter", "[cmdspotter] — enrolled micro-commands", OPTIONAL,
             "Enroll a few examples of short commands ('send', 'stop') that fire instantly "
             "without a full decode. Needs the kws extra. Off by default.",
             lambda c: c.cmdspotter.enabled, cs2_on, cs2_off),
        _Def("audioguard", "Ambient Audio-Event Guard", "[audioguard] — pause on interruptions", OPTIONAL,
             "Auto-pauses dictation (or alerts) when it hears a doorbell, phone, alarm or your "
             "name. Needs the soundawareness extra. Off by default.",
             lambda c: c.audioguard.enabled, ag2_on, ag2_off),
        _Def("condense", "On-Device Condense", "[condense] — summarise your ramble", OPTIONAL,
             "Say 'condense' (or 'summarise'/'tighten') and then a rambling paragraph, and the "
             "tightened version is typed instead. Local, extractive, no model. Operates on what "
             "you just said rather than on text already on screen, which would need a caret "
             "position nothing can supply yet. Off by default.",
             lambda c: c.condense.enabled, cnd_on, cnd_off),
        _Def("spreadsheet", "Spoken Spreadsheet", "[spreadsheet] — grid nav + cells", OPTIONAL,
             "Grid navigation for spreadsheets by voice: 'next row', 'cell down', 'top of "
             "column'. Hands-free 2D entry. Cell addressing ('go to B7') is deliberately not "
             "wired: it needs an app-specific Go To binding and Excel and Calc disagree, so a "
             "guessed shortcut would silently act on whatever is focused. Off by default.",
             lambda c: c.spreadsheet.enabled, ss_on, ss_off),
        _Def("cliphistory", "Clipboard-History by Voice", "[cliphistory] — recall copies", OPTIONAL,
             "Recall recent copies by voice: 'paste the second thing I copied', 'the URL I "
             "copied'. Local in-memory buffer. Off by default.",
             lambda c: c.cliphistory.enabled, clh_on, clh_off),
        _Def("temporal", "Spoken Temporal Normalizer", "[temporal] — dates from speech", OPTIONAL,
             "Resolves spoken dates against the clock: 'next Friday' → a concrete date, "
             "'tomorrow', 'in two weeks'. Uses only the local clock. Off by default.",
             lambda c: c.temporal.enabled, tmp_on, tmp_off),
        _Def("self_repair", "Mid-Utterance Self-Repair", "[commands] self_repair", OPTIONAL,
             "Applies in-burst corrections before typing: 'email Sarah no I mean Sara' → "
             "'email Sara'. Off by default — editing phrases occur in ordinary speech.",
             lambda c: c.commands.self_repair, sr_on, sr_off),
        _Def("symbols", "Emoji & Symbol by Voice", "[commands] symbols", OPTIONAL,
             "Speak emoji, symbols and arrows: 'shrug emoji' → 🤷, 'right arrow' → →, "
             "'degree sign' → °. Off by default — the names occur in ordinary speech.",
             lambda c: c.commands.symbols, sym_on, sym_off),
        _Def("convert", "Voice Unit Conversion", "[convert] — inline conversions", OPTIONAL,
             "Evaluate spoken conversions inline: 'twenty miles in kilometers' → '32.19 "
             "kilometers'. Offline, no cloud. Off by default.",
             lambda c: c.convert.enabled, cv_on, cv_off),
        _Def("lipread", "Silent Lip-Reading", "[lipread] — dictate with no voice", OPTIONAL,
             "Dictate silently — a webcam reads your lips when you can't or shouldn't speak. "
             "Needs a webcam (vsr extra). Off by default.",
             lambda c: c.lipread.enabled, lr_on, lr_off),
        _Def("sign", "Sign-Language Input", "[sign] — sign to the webcam", OPTIONAL,
             "Deaf/HoH signers dictate by signing to the webcam; ASL is recognized on-device "
             "and typed. Needs a webcam (sign extra). Off by default.",
             lambda c: c.sign.enabled, sn2_on, sn2_off),
        _Def("screengrounded", "Screen-Grounded Dictation", "[screengrounded] — bias from screen", OPTIONAL,
             "Primes Whisper with names visible in the focused window so they transcribe right "
             "the first time. Reads labels via AT-SPI at the start of each hold (Linux + "
             "pyatspi); no OCR yet. Experimental. Off by default.",
             lambda c: c.screengrounded.enabled, sg_on, sg_off),
        _Def("headpointer", "Head-Pointer", "[headpointer] — cursor by head pose", OPTIONAL,
             "Move and click the mouse by tilting your head, and pair it with voice for a "
             "hands-free desktop. Experimental: it has not been validated with users, and its "
             "speed caps and dwell time are provisional. Needs a webcam (OpenCV + "
             "MediaPipe, shared with Glance-Type) and a pointer backend. Off by default.",
             lambda c: c.headpointer.enabled, hp_on, hp_off),
        _Def("compose", "Compose-in-Target-Language", "[compose] — speak L1, type L2", OPTIONAL,
             "Speak your strongest language and inject the text in a target language you write "
             "less fluently. Offline MT (translate extra). Off by default.",
             lambda c: c.compose.enabled, cp_on, cp_off),
        _Def("gec", "Grammar Repair", "[gec] — minimal-edit correction", OPTIONAL,
             "Fixes article/agreement errors in dictated text with minimal edits, tuned for "
             "non-native speakers. Register-preserving; local-only. Off by default.",
             lambda c: c.gec.enabled, gec_on, gec_off),
        _Def("corpus_scrub", "Corpus Voiceprint Scrub", "[learning] anonymize_audio", OPTIONAL,
             "Speaker-anonymizes learning-corpus audio before storage so retained clips keep "
             "what was said but not an identifiable voice. Needs learning on. Off by default.",
             lambda c: c.learning.anonymize_audio, cvs_on, cvs_off),
        _Def("redaction", "Redaction Ink", "[redaction] — mask secrets before typing", OPTIONAL,
             "Detects spoken secrets (card numbers, SSNs, keys, emails) and masks them before "
             "they're typed into another window, in verbatim mode too. With streaming on, text "
             "is typed on release rather than live. Regex + Luhn, local-only. Off by default.",
             lambda c: c.redaction.enabled, rd_on, rd_off),
        _Def("fieldaware", "Field-Aware Dictation", "[fieldaware] — shape output by field", OPTIONAL,
             "Reshapes output to the focused control: number field → digits, search box → no "
             "trailing period, password field → refuses to type. Needs AT-SPI (Linux, pyatspi and "
             "an accessibility bus); without it, password fields are NOT refused. Off by default.",
             lambda c: c.fieldaware.enabled, fa_on, fa_off),
        _Def("itn", "Entity ITN", "[itn] — spoken emails/versions → written", OPTIONAL,
             "Turns spoken structured entities into written form with no command words: "
             "'john dot doe at gmail dot com' → the email, 'version two point one' → v2.1. "
             "Off by default.",
             lambda c: c.itn.enabled, itn_on, itn_off),
        _Def("gesture", "Gesture Chords", "[gesture] — multi-input chords", OPTIONAL,
             "Bind chords of face and head gestures (jaw open, brow raise, nod, shake, tilt) to "
             "abstract actions like pause or recenter the pointer. Needs a webcam (OpenCV + "
             "MediaPipe, shared with Glance-Type) and binds nothing until you add a chord. "
             "Experimental: no false-activation study exists yet. Off by default.",
             lambda c: c.gesture.enabled, ge_on, ge_off),
        _Def("interpret", "Two-Way Interpreter", "[interpret] — face-to-face translate", OPTIONAL,
             "Face-to-face mode: two speakers alternate and each turn is translated into the "
             "other language. Reuses the offline translate + TTS path. Off by default.",
             lambda c: c.interpret.enabled, ip_on, ip_off),
        _Def("pronunciation", "Pronunciation Feedback", "[pronunciation] — L2 practice", OPTIONAL,
             "Practice mode: dictate a target phrase and get per-phoneme good/fair/poor "
             "feedback for accent training. Needs the pronunciation extra. Off by default.",
             lambda c: c.pronunciation.enabled, pn_on, pn_off),
        _Def("readback_clone", "Personal Read-Back Voice", "[tts] clone_voice — your own voice", OPTIONAL,
             "Read the transcript back in a clone of your own voice from a short enrollment. "
             "Permissive OpenVoice V2 default; embedding stays in the encrypted corpus. Needs the "
             "tts extra and downloads a voice-clone model on first use. Off by default.",
             lambda c: c.tts.clone_voice, rbc_on, rbc_off),
        _Def("acoustic_profiles", "Acoustic Profiles", "[acoustic_profiles] — scene-adaptive", OPTIONAL,
             "Judges whether the room is quiet or noisy from the quietest moments of each "
             "recording and, in a noisy room, holds flat background noise to a slightly higher "
             "silence gate so it is not sent to Whisper. The gate is relative to your own "
             "vad_threshold, never above 1.5x it, in memory only, and speech is never held to "
             "it. No extra needed. Off by default.",
             lambda c: c.acoustic_profiles.enabled, ap_on, ap_off),
        _Def("sentiment", "Mood Ledger", "[sentiment] — private mood journal", OPTIONAL,
             "Tags each dictation with an emotion and builds a private mood-over-time view. "
             "Labels stay in the encrypted corpus. Needs the sentiment extra. Off by default.",
             lambda c: c.sentiment.enabled, st_on, st_off),
        _Def("reflow", "Dictation Reflow", "[reflow] — 'structure this' → outline", OPTIONAL,
             "Say 'structure this' to rewrite your last ramble into bullets and action items. "
             "Pure heuristic; a local SLM refines it via the reflow extra. Off by default.",
             lambda c: c.reflow.enabled, rf_on, rf_off),
        _Def("smartpaste", "Smart-Paste", "[smartpaste] — adapt syntax to app", OPTIONAL,
             "Adapts injected text to the focused app: a spoken bullet becomes '- ' and a bare "
             "URL is angle-bracketed in Markdown notes; terminals, editors, mail and plain fields "
             "are left exactly as dictated. Local window info only, no model. Needs the "
             "focused-window probe, so [injection] target_guard must not be \"off\". "
             "Off by default.",
             lambda c: c.smartpaste.enabled, sp_on, sp_off),
        _Def("scrub", "Audio-Anchored Scrubbing", "[scrub] — replay/pinpoint a word", OPTIONAL,
             "Keeps word-level timestamps so you can replay what you said or pick a word to "
             "re-dictate just that word. Audio stays in RAM. Off by default.",
             lambda c: c.scrub.enabled, scr_on, scr_off),
        _Def("coach", "Speaking Coach", "[coach] — private speech analytics", OPTIONAL,
             "Private on-device analytics of your dictation: filler rate, words-per-minute, "
             "vocabulary diversity, trend. From the encrypted corpus only. Off by default.",
             lambda c: c.coach.enabled, ch_on, ch_off),
        _Def("voicehealth", "Vocal-Strain Guard", "[voicehealth] — break reminders", EXPERIMENTAL,
             "Advises a break when your voice shows rising strain (jitter/shimmer/HNR) over a "
             "session. Advisory only, not diagnostic; thresholds tuned on synthetic signals "
             "only. Needs the `prosody` extra. Off by default.",
             lambda c: c.voicehealth.enabled, vh_on, vh_off),
        _Def("code", "Spoken Code Mode", "[code] — dictate code syntax", OPTIONAL,
             "Dictate code: spoken symbols become punctuation, and a style phrase plus words "
             "becomes one identifier ('code self dot camel case user name' -> self.userName; "
             "camel/pascal/snake/kebab/constant case). The identifier ends at the next symbol, "
             "the next style phrase, 'end case', or the end of the phrase. Hold the command "
             "key and start with 'code'; needs [hotkey] command_key bound. Off by default.",
             lambda c: c.code.enabled, co_on2, co_off2),
        _Def("math", "Spoken Math (LaTeX)", "[math] — dictate equations", OPTIONAL,
             "Dictate math and inject LaTeX: hold the command key and say 'math x squared "
             "plus y squared' -> x^{2} + y^{2}. The leading 'math' is required — the "
             "keywords are ordinary English, so prose would otherwise be rewritten. "
             "Needs [hotkey] command_key bound. Off by default.",
             lambda c: c.math.enabled, ma_on, ma_off),
        _Def("autostop", "Hands-Free Auto-Stop", "[autostop] — tap & speak", OPTIONAL,
             "Tap the hotkey once and speak; recording auto-stops when you finish (silence "
             "timeout + duration cap). A longer hold is still plain hold-to-talk. Needs a "
             "modifier hotkey (the default), since a tap on a character key is invisible. "
             "Restart the daemon after enabling. Off by default.",
             lambda c: c.autostop.enabled, as_on, as_off),
        _Def("mousegrid", "Voice Mouse Grid", "[mousegrid] — click by voice, experimental",
             EXPERIMENTAL,
             "Say 'mouse grid', then cell numbers ('three', 'seven') to move the pointer to "
             "that cell's centre, then 'click' ('right click', 'double click'); 'back' zooms "
             "out, 'cancel' closes. Works where no accessibility tree exists. Needs absolute "
             "pointer motion (X11 or macOS); the numbered grid is drawn by the overlay when "
             "[overlay] is on. Experimental: tuned on synthetic input only. Off by default.",
             lambda c: c.mousegrid.enabled, mg_on, mg_off),
        _Def("multiprofile", "Multi-User Profiles", "[voiceprint] multi_profile", OPTIONAL,
             "On a shared machine, loads each enrolled speaker's own vocab/hotkey/cleanup "
             "from their voiceprint — no manual switching. Needs the voiceprint extra + 2+ "
             "enrolled profiles. Off by default.",
             lambda c: c.voiceprint.multi_profile, mp_on, mp_off),
        _Def("snippets", "Voice Snippets", "[snippets] — spoken text expander", OPTIONAL,
             "Hold the command key and say a trigger ('insert my signature') to type a "
             "stored template. Add entries under [snippets]. Needs [hotkey] command_key "
             "bound. Off by default.",
             lambda c: c.snippets.enabled, sn_on, sn_off),
        _Def("phonetic", "Phonetic Corrector", "[phonetic] — fix mis-heard names", OPTIONAL,
             "Fixes mis-heard proper nouns by sound against your vocabulary "
             "('Cuber Netties'->'Kubernetes'). Pure, conservative. Off by default.",
             lambda c: c.phonetic.enabled, ph_on, ph_off),
        _Def("hallucination", "Hallucination Guard", "[hallucination] — drop ghost text", OPTIONAL,
             "Drops Whisper's fabricated text on silence/noise (the phantom 'Thank you.', "
             "'please subscribe', or looped phrases) before it's typed. Pure, conservative. Off.",
             lambda c: c.hallucination.enabled, hl_on, hl_off),
        _Def("codec", "Codec Streaming (low latency)", "[codec] — Kyutai/Mimi engine", OPTIONAL,
             "Routes decoding to a streaming neural-codec engine for lower latency. "
             "Needs the codec extra (Kyutai/Mimi); English/French-centric. Off by default.",
             lambda c: c.codec.enabled, cd_on, cd_off),
        _Def("rag", "Ask My Notes (voice RAG)", "[rag] — cited answers from local docs", OPTIONAL,
             "Ask a question by voice and get an answer grounded in — and citing — your own "
             "local notes/docs. Needs the rag extra (embeddings + index). Off by default.",
             lambda c: c.rag.enabled, rg_on, rg_off),
        _Def("scribe", "Meeting Scribe", "[scribe] — who-said-what transcript", OPTIONAL,
             "Records a multi-speaker meeting transcript on-device, tagging you as 'You' "
             "and others as Speaker N. Needs the scribe extra (diarization). Off by default.",
             lambda c: c.scribe.enabled, sc_on, sc_off),
        _Def("denoise", "Noise Suppression", "[denoise] — clean mic before STT",
             EXPERIMENTAL,
             "Removes background noise/echo before transcription so dictation works in "
             "noisy rooms. Enabling installs noisereduce and uses the spectral backend "
             "(the default): steady broadband noise -- fans, air conditioning, road hum "
             "-- not a second speaker, which is the Cocktail Filter's job. The "
             "deepfilternet backend still parses but can never be installed (it caps "
             "numpy<2.0 against this project's numpy>=2.4.6) and passes audio through. "
             "Off by default.",
             lambda c: c.denoise.enabled, dn_on, dn_off),
        _Def("predict", "Predictive Completion", "[predict] — voice autosuggest, experimental",
             EXPERIMENTAL,
             "After a dictation is typed, a local model proposes the rest of the sentence "
             "in a notification; say \"take it\" or \"accept suggestion\" within 10 "
             "seconds to type it, or \"discard\" to drop it. Anything else you say -- a "
             "one-word \"No.\", \"Decline.\" or \"Keep it.\" included -- dismisses it and "
             "is typed as usual, and nothing is typed without the accept. "
             "Needs llama-cpp-python (the slm extra) and a local GGUF model at "
             "[predict] model_path. Off by default.",
             lambda c: c.predict.enabled, pd_on, pd_off),
        _Def("affect", "Tone-Aware Formatting", "[affect] — tone → !/?", OPTIONAL,
             "Adds ! or ? based on your vocal tone (excited/question), beyond pause "
             "punctuation. Needs the affect extra for detection; conservative by default. Off.",
             lambda c: c.affect.enabled, af_on, af_off),
        _Def("translate", "Speech Translation", "[translate] — dictate L1, type English", OPTIONAL,
             "Speak another language and type English (Whisper's built-in translate; no "
             "extra download). Other targets need the seamless extra. Off by default.",
             lambda c: c.translate.enabled, tr_on, tr_off),
        _Def("recall", "Spoken Recall & Scratch", "[recall] — query past dictation", OPTIONAL,
             "Search your past dictations ('yazses recall …') and capture spoken "
             "notes-to-self. Search requires the learning corpus enabled ([learning]); "
             "local corpus only, nothing leaves the machine. Off by default.",
             lambda c: c.recall.enabled, re_on, re_off),
        _Def("agent", "Voice-to-Tool (Spoken MCP)", "[agent] — run tools by voice", OPTIONAL,
             "Speak an intent to run allowlisted tools via MCP; state-changing tools "
             "ask first. Needs the 'agent' extra + a local planner model. Off by default.",
             lambda c: c.agent.enabled, ag_on, ag_off),
        _Def("pilot", "Voice Pilot (AT-SPI)", "[pilot] — click by voice", OPTIONAL,
             "Click controls in the focused window by voice in command mode ('click Save', "
             "'toggle dark mode'). Acts on one exact match only; anything else asks you to "
             "confirm. Linux + pyatspi; labels only, no screenshots. Experimental. Off by default.",
             lambda c: c.pilot.enabled, pi_on, pi_off),
        # ADR-031. OPTIONAL, like `pilot`, rather than EXPERIMENTAL: no rough edge is known,
        # and EXPERIMENTAL would make `features enable sendto` demand --force. But nothing
        # is verified either -- §5 makes "never sent" something observed per client and OS,
        # and no hand-off has been tried against a real Claude or Codex install -- so the
        # text says so. The verification sentence is read from the validation record
        # (`sendto/validation.py::ROWS`, empty until a person runs a real client), so the
        # verified client versions §5 asks for appear here without a hand edit.
        _Def("sendto", "Send to Claude / Codex (pre-filled)",
             "[sendto] — open an AI app with your prompt filled in, never sent", OPTIONAL,
             "Say 'send to Claude', 'send to Claude Code' or 'send to Codex' as a whole "
             "utterance, or run `yazses send-to claude|claude-code|codex [TEXT]`: that desktop "
             "app opens a new conversation with the text in its prompt box, and YazSes types "
             "nothing. The text is the staged buffer when staged mode is on, else the last "
             "burst (already typed) or the TEXT you give. It is never sent: you press Enter "
             "there. Only those three apps' own links, no web fallback; over 14,000 characters "
             "is refused, never cut. " + _sendto_verification() + " "
             "Off by default.",
             lambda c: c.sendto.enabled, snd_on, snd_off),
        _Def("cocktail", "Cocktail Filter (voice focus)", "[cocktail] — experimental", EXPERIMENTAL,
             "Tries to focus on your voice and reject other speakers. Currently "
             "over-rejects your OWN voice — leave off until improved.",
             lambda c: c.cocktail.enabled, co_on, co_off),
        _Def("voiceguard", "Voice Guard (speaker match)", "[voiceguard] — experimental", EXPERIMENTAL,
             "Refuses a dictation burst, before it is transcribed, when the speaker does not "
             "match your enrolled voiceprint (`yazses enroll-voice`). Speaker match only: no "
             "anti-spoof model ships, so a recording of your voice is still admitted. Threshold "
             "tuned on synthetic signals only; false-reject risk. Off by default.",
             lambda c: c.voiceguard.enabled, vg_on, vg_off),
        _Def("bridge", "Glasses↔Desktop Bridge", "[bridge] — phone/glasses mic, experimental", EXPERIMENTAL,
             "Dictate from a paired phone/glasses; the desktop does STT + typing. "
             "Reuses the remote transport; local link only. Experimental. Off by default.",
             lambda c: c.bridge.enabled, br_on, br_off),
        _Def("modality", "Modality Role Router", "[modality] — multi-input, experimental", EXPERIMENTAL,
             "Routes each input to its fastest role (gaze→point, EMG→command, "
             "voice→dictation). Needs EMG/gaze hardware; experimental. Off by default.",
             lambda c: c.modality.enabled, md_on, md_off),
        _Def("gaze", "Glance-Type (camera)", "[gaze] — look-to-pane, experimental", EXPERIMENTAL,
             "Uses the webcam to route dictation to the pane you look at. "
             "Experimental; needs a webcam + X11.",
             lambda c: c.gaze.enabled, g_on, g_off),
        _Def("facegesture", "Face-Gesture Switch (camera)",
             "[facegesture] — hold a face, not a key", EXPERIMENTAL,
             "Opens the mic while you hold a facial movement (jaw open, brows raised) "
             "instead of a key — switch access for people who can speak but cannot "
             "press one. Needs a webcam; experimental. Off by default.",
             lambda c: c.facegesture.enabled, fg_on, fg_off),
        _Def("biosignal", "Biosignal Switch (EEG/EMG/EOG)",
             "[biosignal] — a muscle squeeze or double blink as a switch", EXPERIMENTAL,
             "Reads an electrode board (OpenBCI, Muse and other BrainFlow boards, a Lab Streaming "
             "Layer stream, a NeuroSky or BITalino device, a Myo armband), a recording (CSV, EDF/BDF, "
             "XDF) or "
             "the built-in synthetic generator and turns only the reliable things an electrode can "
             "tell a computer — a muscle squeeze and its strength, a deliberate double blink, "
             "optionally a jaw clench — into a switch press, for people who can speak but cannot "
             "press a key. It never decodes thoughts. Needs `[biosignal] source` and a calibration "
             "(`yazses biosignal calibrate`); a board needs the `emg-band` extra (BrainFlow), "
             "the other devices need `lsl`, `emg` or `ble`, while the synthetic and replay sources "
             "need nothing. Measure the false-positive "
             "rate with `yazses biosignal report` first. Experimental; off by default.",
             lambda c: c.biosignal.enabled, bio_on, bio_off),
        # The preset is a composition, not a capability of its own (ADR-v2-148): its one key
        # is expanded by the config loader into the rows above. It is a row so that the one
        # switch is reachable from `yazses features` and the settings window, and both route
        # the turn-on through `enable_refusal` (the safety floor) before writing anything.
        _Def(PRESET_SLUG, "Hands-Free Preset",
             "[handsfree] — gaze + head pointer + face switch + voice stop, experimental",
             EXPERIMENTAL,
             "One switch that turns on Glance-Type, Head-Pointer with dwell-click, the face "
             "switch, Gesture Chords and a voice stop word together, under one global stop. "
             "No new engine: it sets their ordinary keys (`yazses handsfree explain`). "
             "Every value is provisional. Needs a webcam. Off by default.",
             _preset_requested, hf_on, hf_off),
    ]
    return [_attach_deps(d) for d in defs]


# Optional pip extras installed on-demand when a heavy feature is enabled
# (`yazses features enable <name>`). slug → (import names to probe, packages to
# install). Only features whose deps are declared pip extras appear here; the
# many pure-logic features install nothing. Keep in sync with pyproject extras.
#: The two requirement strings that together cover every platform, kept in one
#: place because they are used by two features and must stay identical to the
#: `tts` extra. See the note on `read-back` below.
_ONNXRUNTIME = (
    "onnxruntime>=1.27.0; sys_platform != 'darwin' or platform_machine != 'x86_64'",
    "onnxruntime>=1.23.2,<1.24; sys_platform == 'darwin' and platform_machine == 'x86_64'",
)

#: The camera runtime every camera feature installs, identical to the `gaze` extra.
#: `opencv-contrib-python`, not `opencv-python`: mediapipe itself requires the contrib
#: build, and the two are separate distributions that both write the same `cv2/`
#: package. Naming the plain build here installed both (~70 MB twice) and left `cv2`
#: to whichever installed last. Contrib is a superset of the plain build, and YazSes
#: calls only `VideoCapture` and `cvtColor`, which both carry.
#: tests/test_one_opencv_distribution.py derives the same rule from uv.lock.
_CAMERA = ("mediapipe>=0.10.35", "opencv-contrib-python>=5.0")

_FEATURE_DEPS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "gaze": (("cv2", "mediapipe"), _CAMERA),
    # The same two packages and the same FaceLandmarker asset as Glance-Type: the
    # face-gesture switch reads blendshapes off the model gaze already downloads,
    # so enabling it after gaze installs nothing.
    "facegesture": (("cv2", "mediapipe"), _CAMERA),
    "headpointer": (("cv2", "mediapipe"), _CAMERA),
    # The preset composes the three camera features above, so it needs exactly their packages.
    "handsfree": (("cv2", "mediapipe"), _CAMERA),
    # Chords read face and head tokens off the same shared camera source.
    "gesture": (("cv2", "mediapipe"), _CAMERA),
    "overlay": (("PySide6",), ("PySide6>=6.11.1,<6.12",)),
    # Same Qt dependency as the overlay. Registered separately because PySide6 is
    # no longer a base dependency (it is the `desktop` extra), so enabling the tray
    # on a headless-installed copy has to be able to fetch it too.
    "tray": (("PySide6",), ("PySide6>=6.11.1,<6.12",)),
    "chinese-script": (("opencc",), ("opencc-python-reimplemented>=0.1.7",)),
    # Its absence is the reason this map now has a guard. `features enable denoise`
    # wrote `[denoise] enabled = true`, installed nothing, and the daemon then warned
    # once at startup and passed audio through untouched for the rest of the install --
    # found on this machine, line 2 of a 574 KB daemon.log from 2026-08-17. The pin
    # matches the `denoise` extra in pyproject.toml, which is what the warning tells
    # the user to install.
    "denoise": (("noisereduce",), ("noisereduce>=3.0.3",)),
    "prosody": (("parselmouth",), ("praat-parselmouth>=0.4.7",)),
    "voicehealth": (("parselmouth",), ("praat-parselmouth>=0.4.7",)),
    # onnxruntime carries an environment marker rather than one floor: it stopped
    # publishing an Intel macOS wheel after 1.23.2, so a bare `>=1.27` is not a
    # preference on that platform but an install that cannot resolve at all. The two
    # strings are the `tts` extra's, character for character -- which
    # `tests/test_feature_pins_match_the_extras.py` enforces, and which is why they
    # are spelled out here instead of being simplified to one.
    "read-back": (("kokoro_onnx", "onnxruntime", "soundfile"),
                  ("kokoro-onnx>=0.5.0", *_ONNXRUNTIME, "soundfile>=0.14.0")),
    "readback_clone": (("kokoro_onnx", "onnxruntime", "soundfile"),
                       ("kokoro-onnx>=0.5.0", *_ONNXRUNTIME, "soundfile>=0.14.0")),
    "llm-cleanup": (("llama_cpp",), ("llama-cpp-python>=0.3.33",)),
    # Predictive Completion runs its own local completion model through the same binding.
    "predict": (("llama_cpp",), ("llama-cpp-python>=0.3.33",)),
    "agent": (("mcp",), ("mcp>=1.28.1",)),
    "cocktail": (("speechbrain",), ("speechbrain>=1.1",)),
    "multiprofile": (("speechbrain",), ("speechbrain>=1.1",)),
    "voiceguard": (("speechbrain",), ("speechbrain>=1.1",)),
    # sherpa-onnx-core is named alongside the bindings on purpose: it carries
    # libonnxruntime.so and the two sherpa .so files, and the dependency between
    # them is declared only in the wheel's METADATA (never the sdist's PKG-INFO),
    # so a resolver reading the sdist installs bindings that cannot import. See
    # tests/test_diarization_extra_ships_its_runtime.py.
    "diarize": (
        ("sherpa_onnx",),
        ("sherpa-onnx>=1.13.6", "sherpa-onnx-core>=1.13.6"),
    ),
    # [cpu] pins onnxruntime; [hub] adds huggingface-hub so load_model can
    # actually download the Parakeet checkpoint on first use.
    "stt-parakeet": (("onnx_asr",), ("onnx-asr[cpu,hub]>=0.13",)),
    "stt-moonshine": (("moonshine_onnx",), ("useful-moonshine-onnx>=20251121",)),
    "recimport": (
        ("sherpa_onnx",),
        ("sherpa-onnx>=1.13.6", "sherpa-onnx-core>=1.13.6"),
    ),
    "meeting": (
        ("sherpa_onnx",),
        ("sherpa-onnx>=1.13.6", "sherpa-onnx-core>=1.13.6"),
    ),
}


def _attach_deps(d: "_Def") -> "_Def":
    """Attach a feature's optional pip deps from :data:`_FEATURE_DEPS`, if any."""
    dep = _FEATURE_DEPS.get(d.slug)
    if dep is None:
        return d
    import dataclasses

    return dataclasses.replace(d, check_modules=dep[0], pip_packages=dep[1])


# Which top-level ``yazses.*`` package(s) implement each capability, keyed by
# slug, for slugs whose implementation does NOT live in a package of the same
# name (features folded into a shared package, renamed packages, or planned
# packages that don't exist yet). Every other slug maps to the package named
# exactly like itself. Consumed by tests/test_feature_wiring_honesty.py, which
# computes the transitive import closure from the real entry points
# (daemon/CLI/tray/overlay/agent) and asserts :data:`_UNWIRED` matches it.
_SLUG_PACKAGES: dict[str, tuple[str, ...]] = {
    "dictation": ("core",),
    "voice-punctuation": ("postprocess",),
    "chinese-script": ("postprocess",),  # postprocess/han_script.py
    "persian-normalisation": ("postprocess",),  # postprocess/persian_text.py
    "undo": ("commands",),           # commands/revise.py, wired in daemon._on_hold_end
    "target-guard": ("inject",),     # inject/target.py
    "mic-guard": ("audio",),         # audio/device_monitor.py
    "mic-voice-answer": ("audio",),  # audio/mic_prompt.py, wired in daemon._on_hold_end
    "overlay-reduced-motion": ("overlay",),  # overlay/motion.py
    "update-check": ("system",),     # system/update_notify.py, wired in core/daemon.py
    "dysfluency": ("stt",),          # stt/filters/disfluency.py
    "punch-in": ("postprocess",),    # postprocess/punch_in.py
    "prosody": ("postprocess",),     # postprocess/prosody.py
    "ghost-ahead": ("stt",),         # stt/endpoint.py (EndpointAnticipator)
    "macros": ("commands",),         # commands/macros.py
    "read-back": ("tts",),
    "streaming": ("stt",),           # stt/streaming.py
    "stt-parakeet": ("stt",),        # stt/parakeet.py
    "stt-moonshine": ("stt",),       # stt/moonshine.py
    "llm-cleanup": ("postprocess",),  # postprocess/llm_cleanup.py
    "confidence": ("postprocess",),  # postprocess/confidence.py
    "staged": ("staged",),           # staged/buffer.py
    "spoken-edit": ("commands",),    # commands/edit_ops.py
    "context": ("system",),          # system/context_read.py
    "self_repair": ("selfrepair",),
    "phonetic": ("postprocess",),    # postprocess/phonetic.py
    "hallucination": ("postprocess",),  # postprocess/hallucination.py
    "corpus_scrub": ("voiceprivacy",),  # voiceprivacy/anonymize.py via learning/capture.py
    "cocktail": ("audio", "voiceprint"),  # audio/personal_vad.py
    "autostop": ("endpoint",),       # endpoint/autostop.py via core/daemon.py
    "acoustic_profiles": ("acoustic",),  # acoustic/gate.py via core/daemon.py
    # hotwords: the N-best design (biasing/trie.py) had no producer and was retired; the
    # slug now switches on vocab_correct (#73) and feeds it `[hotwords] terms`.
    "hotwords": ("postprocess",),    # postprocess/hotwords.py + vocab_correct.py via core/daemon.py
    # --- designed-but-unwired: the package that WOULD implement it ---
    "readback_clone": ("readback",),  # readback/clone.py — never reached at runtime
    "multiprofile": ("multiprofile",),  # no implementation package exists yet
    "sentiment": ("mood",),          # mood/ledger.py — never reached at runtime
}


def feature_packages(slug: str) -> tuple[str, ...]:
    """The top-level ``yazses.*`` package(s) implementing a capability slug."""
    return _SLUG_PACKAGES.get(slug, (slug,))


# Capabilities that are DESIGNED but not yet WIRED into any runtime path — the
# daemon pipeline, a CLI command, or the tray/overlay/agent entry points. Their
# implementation package (if it exists at all) is transitively unreachable from
# every entry point, so `yazses features enable <slug>` would write a config key
# that nothing ever reads: the toggle would lie. `features enable` therefore
# refuses them (no --force — nothing can make them work), `features disable`
# still works to clean up config written by older versions, and listings show
# them as "planned". They stay in the registry on purpose: the catalog documents
# the intended surface and contributors can pick one up (see design/adr/).
#
# tests/test_feature_wiring_honesty.py recomputes reachability from the entry
# points on every run and asserts this set EXACTLY matches the code: wiring a
# feature later forces removing it here, and adding a stub registry entry
# without wiring it fails CI.
_UNWIRED: frozenset[str] = frozenset({
    "affect", "agent", "audioguard", "breath", "bridge", "cmdspotter",
    "codec", "compose", "crowdproof", "hatselect", "interpret", "langroute", "lipread", "loadguard",
    "multiprofile", "polyglot", "pronunciation", "rag", "readback_clone",
    "scribe", "scrub", "sentiment", "sign", "spatialvad", "wakeword",
})


#: The capabilities routed through `spokencmd/registry.py`. They share one
#: precondition that no other feature has — command mode — so the set is named
#: once here rather than repeated in the CLI, the caveat and the tests.
SPOKEN_COMMAND_SLUGS: frozenset[str] = frozenset({
    "spelling", "code", "math", "spokenregex", "snippets", "voicetimer",
    "condense", "diagramvox", "spreadsheet", "echo", "bookmarks", "pilot",
})

#: Every capability whose switch does nothing outside command mode: the spoken ones
#: above plus those the daemon's command branch handles itself. `enable_caveat` reads
#: this; tests/test_command_mode_slugs.py holds it against that branch.
COMMAND_MODE_SLUGS: frozenset[str] = SPOKEN_COMMAND_SLUGS | {
    "rewrite", "spoken-edit", "windowctl",
}


def unwired_slugs() -> frozenset[str]:
    """Slugs of capabilities that are designed but not yet wired into this build."""
    return _UNWIRED


# Wired capabilities whose `features enable` switch is read by NOTHING: the capability
# is a command-line tool that works whether the switch is on or off. Keyed by slug, the
# value says how the capability is actually used. The generated feature reference
# prints it in place of "Activate: `yazses features enable <slug>` then `yazses
# restart`", which for these is an instruction that changes nothing.
#
# The other half of the fact lives in `scripts/config_status.py`: each slug's toggle
# key is listed in `AMBIGUOUS_UNREAD` there, so `docs/configuration.md` marks it inert.
# tests/test_unread_toggles_are_flagged.py holds the two equal, so wiring a toggle
# later forces removing it from both, and a new unread toggle cannot hide in one.
_TOGGLE_NOT_READ: dict[str, str] = {
    "gitvoice": (
        "run `yazses gitvoice \"<spoken git command>\"`; it prints the git command and "
        "its undo, `--run` runs it, and a destructive one also needs `--yes`"
    ),
    "chords": (
        "run `yazses chords \"<spoken shortcut>\"`; it prints the key combo (e.g. "
        "`ctrl+shift+p`) and presses nothing"
    ),
}


def unread_toggle_usage(slug: str) -> str:
    """How a capability whose switch nothing reads is really used, or ``""``.

    Non-empty means `features enable <slug>` would write a key that no code consults:
    the capability is reached some other way, and this says which.
    """
    return _TOGGLE_NOT_READ.get((slug or "").strip().lower(), "")


# A concrete "how to use it" example per capability, keyed by slug. Kept beside the
# registry (still a single source of truth) and enforced complete by
# tests/test_features_examples.py so every new feature ships with a usage example.
_EXAMPLES: dict[str, str] = {
    "staged": (
        "Hold the hotkey and say \"git checkout minus b feature slash retry\". Nothing "
        "is typed — `yazses staged status` shows it waiting. Read it, then "
        "`yazses staged commit` types it, or `yazses staged undo` drops the burst."
    ),
    "dictation": "Hold your hotkey and speak; release to type.",
    "commands": "Hold the command key and say 'undo' or 'save'.",
    "voice-punctuation": "Say 'hello comma world period' → 'hello, world.'",
    "undo": "Say 'scratch that' to drop the last phrase.",
    "overlay": "Watch the sonar rings near the cursor while you talk.",
    "dysfluency": "Say 'b-b-because' → 'because' (stutters collapsed).",
    "punch-in": "Re-speak a phrase right after to correct the last one.",
    "chinese-script": "Dictating 简体中文 and getting 繁體字 back — this pins the script.",
    "persian-normalisation": "Persian dictation whose Arabic-keyboard ي and ك come out as the Persian ی and ک.",
    "prosody": "Pause between thoughts → a new paragraph; stress a word → bold.",
    "ghost-ahead": "Nothing to do — the decoder pre-warms for faster first words.",
    "macros": "Say your trigger word to expand canned text (configure [macros]).",
    "read-back": "yazses features enable read-back — then it speaks the transcript back.",
    "personalize": "yazses features enable personalize — biases STT to your frequent terms.",
    "polyglot": "Planned: set [polyglot] pair='fa-en' and adapter_path; mixed fa/en bursts would use the adapter.",
    "streaming": "yazses features enable streaming — text appears as you speak.",
    "stt-parakeet": "yazses features enable stt-parakeet — same hotkey, sharper transcripts.",
    "stt-moonshine": "yazses features enable stt-moonshine — a smaller, faster engine for short bursts.",
    "learning": "yazses features enable learning; then 'yazses tune' to review proposals.",
    "llm-cleanup": "yazses features enable llm-cleanup — offline LLM tidies dictation.",
    "confidence": "See the low-confidence word count in 'yazses status'.",
    "spoken-edit": "Say 'delete last sentence' or 'capitalize that'.",
    "context": "Open a file in your editor; dictation is primed from its LSP context.",
    "continuum": "yazses features enable continuum — whisper-quiet speech still registers.",
    "wakeword": "Say your wake word to start dictation hands-free (--force).",
    "itn": "Say 'john dot doe at gmail dot com' → john.doe@gmail.com.",
    "hatselect": "Say 'delete bravo' and the token labeled bravo is gone — no cursor.",
    "translit": "Dictate 'salam' and it types سلام in Persian script.",
    "brailleout": "Dictate 'hello' and your Braille display gets ⠓⠑⠇⠇⠕ directly.",
    "outline": "Say 'new item groceries, indent, new item milk' → a nested outline.",
    "diacritize": "Dictate 'a cafe cliche' and get 'a café cliché'.",
    "safeglyph": "A pasted 'pаypal.com' (Cyrillic а) gets flagged before injection.",
    "wordfind": "Say 'the word for when water turns to gas' → evaporation.",
    "loadguard": "Sounding overloaded? Destructive commands wait for a wider confirm.",
    "echo": "Say 'play that back' and hear your own recording of the last words.",
    "srpace": "Dictate a paragraph and your screen reader keeps up, clause by clause.",
    "diagramvox": "Say 'A goes to B and C, B goes to D' and get a three-edge Mermaid flowchart.",
    "proofback": "Hold the key while a dictation is read back, then say the fix: it replaces the text from the word you interrupted.",
    "screenplay": "Dictate a scene and it lands as proper INT./EXT. Fountain markup.",
    "srscap": "Say 'remember that the capital of France is Paris' → a flashcard.",
    "styleguard": "Say 'email' and your style sheet rewrites it to 'e-mail' automatically.",
    "suggestmode": "Your edit lands as {~~old~>new~~} for the author to accept later.",
    "sembr": "Dictate a paragraph and each clause lands on its own source line.",
    "acronyms": "Say 'WHO' the first time and it writes out the full name for you.",
    "morsevox": "One short hum, one long — spell a whole word by voice-Morse.",
    "checkdigit": "Dictate a card number and a mis-heard digit is caught instantly.",
    "mouthswitch": "Pop your lips to start the scan, click your tongue when 'Undo' lights up — no words.",
    "involuntary": "Cough mid-sentence and it's dropped before it reaches the text.",
    "breath": "Take a breath and YazSes commits that phrase and starts a new one.",
    "whispermode": "Drop to a whisper and it turns up the gain so it still hears you.",
    "hesitation": "Trail off with 'annnd… uhh…' and it waits instead of cutting you off.",
    "contour": "Hum a rising note to confirm, a falling one to cancel — no words.",
    "spatialvad": "A colleague talks beside you and it's gated out by direction.",
    "prosodypunct": "Speak naturally and the periods and commas appear on their own.",
    "vocaljoystick": "Hum 'eee' and the cursor glides up and to the left — louder moves it faster.",
    "earcon": "A rising two-note beep tells you recording started, no glance needed.",
    "voicetimer": "Say 'set a timer for 25 minutes' — it reminds you, fully offline.",
    "focusprofile": "Move from your editor to a terminal and the grammar follows.",
    "tablecsv": "Say 'row: Ada, 1815, London' to fill a spreadsheet row.",
    "wordgoal": "Say 'how many words so far?' and it tells you your progress.",
    "timeline": "Say 'undo the last sentence' to take back what YazSes just typed.",
    "bookmarks": "Say 'bookmark here', then 'jump to my last bookmark' after a break.",
    "casetransform": "Select a name, say 'make this snake_case', and it rewrites.",
    "autopair": "Dictate '(a plus b' and it closes to '(a plus b)'.",
    "chords": "`yazses chords \"press control shift P\"` prints ctrl+shift+p; nothing is pressed.",
    "compute": "Say \"what's 15% of 240\" and it types 36.",
    "recimport": "Drop in a lecture recording and get a searchable .srt transcript.",
    "meeting": "Hit start, put the phone down, and get who-said-what minutes at the end.",
    "crowdproof": "Dictate in a noisy café and the interfering voices are stripped out.",
    "jump": "In a terminal inside Neovim, run `yazses jump \"go to line 240\"`.",
    "shellpipe": "Speak 'list files pipe to grep error' to build a previewed pipeline.",
    "corrdict": "You keep fixing 'yaz says'→'YazSes'; soon it's fixed automatically.",
    "fileopen": "Say 'open the mortgage notes' to launch the right file.",
    "reask": "An unsure 'their/there' pops a quick pick instead of guessing wrong.",
    "verbatim": "Say 'dictate verbatim' and 'one hundred dollars' types literally.",
    "spelling": "Say 'capital alpha bravo double lima' to type 'Abll' exactly.",
    "gitvoice": "`yazses gitvoice \"force push\" --run` prints the command and its undo, and refuses without --yes.",
    "latency": "Dictation stays snappy when your CPU is busy, faster when it's idle.",
    "diarize": "A two-person chat is typed as **Alice:** … **Bob:** … you can rename by voice.",
    "cite": "Say 'cite Vaswani 2017' to insert a citation from your .bib.",
    "langroute": "Switch languages mid-session and the right model loads automatically.",
    "hotwords": "Add 'Kubernetes' to vocab and it stops being mis-heard.",
    "windowctl": "Say 'focus the browser' to raise it, or 'move window left half' / 'workspace 3' to arrange.",
    "rewrite": "Select a paragraph, hold the command key, say 'make this shorter'.",
    "markup": "Say 'bullet list: apples; oranges; pears' to type a Markdown list.",
    "findreplace": "Say 'replace every utilise with use' to edit the whole document.",
    "cmdsafety": "Dictate 'rm -rf' and it waits for you to say 'confirm' before it types.",
    "spokenregex": "Say 'four digits dash two digits' to build \\d{4}-\\d{2}.",
    "slotfill": "Say 'high priority, affects Firefox' to fill a bug-report form.",
    "cmdspotter": "Enroll 'send' once, then say it to fire the action instantly.",
    "audioguard": "The doorbell rings mid-dictation and recording auto-pauses.",
    "condense": "Ramble for a paragraph and a tightened 2-sentence summary is typed.",
    "spreadsheet": "Say 'next row' or 'go to B7' to drive a spreadsheet.",
    "cliphistory": "Say 'paste the second thing I copied' to recall a copy.",
    "temporal": "Say 'next Friday' and it types the concrete date.",
    "self_repair": "Say 'email Sarah no I mean Sara' → 'email Sara'.",
    "symbols": "Say 'right arrow' → → or 'shrug emoji' → 🤷.",
    "convert": "Say 'twenty miles in kilometers' → '32.19 kilometers'.",
    "lipread": "Mouth the words silently and a webcam reads your lips into text.",
    "sign": "Sign to the webcam and your ASL is recognized and typed.",
    "screengrounded": "A name shown on screen transcribes right the first time.",
    "headpointer": "Tilt your head to move the cursor; dwell to click.",
    "compose": "Speak Farsi with [compose] target='en' and type English.",
    "gec": "Dictate 'a apple' and it's corrected to 'an apple'.",
    "corpus_scrub": "Stored learning clips are pitch-shifted to hide your voice identity.",
    "redaction": "Speak a card number and it's typed as [CARD], not the digits.",
    "fieldaware": "Focus a number field and 'forty two' is typed as 42.",
    "gesture": "Raise your brows and nod to recenter the pointer (bind chords in [gesture.chords]).",
    "interpret": "Set [interpret] pair='en-es'; each speaker's turn is translated.",
    "pronunciation": "Practice mode: dictate a phrase, see per-phoneme good/fair/poor.",
    "readback_clone": "Enroll once; read-back then uses a clone of your own voice.",
    "acoustic_profiles": "Work somewhere with a steady hum — a held key over just room noise types nothing.",
    "sentiment": "yazses features enable sentiment — builds a private mood-over-time view.",
    "reflow": "Ramble, then say 'structure this' → a bulleted outline.",
    "smartpaste": "Dictate into markdown vs a terminal — syntax adapts to the app.",
    "scrub": "Say a word to replay its audio or re-dictate just that word.",
    "coach": "yazses features enable coach — see filler rate + words-per-minute.",
    "voicehealth": "Get a break reminder when your voice shows rising strain.",
    "code": "Say 'code self dot camel case user name' → 'self.userName' in code mode.",
    "math": "Say 'x squared plus y squared' → 'x^{2} + y^{2}'.",
    "autostop": "Tap once and speak; recording stops when you finish.",
    "mousegrid": "Say a grid number to move the cursor, then 'click'.",
    "mic-guard": "Plug in a USB-C monitor; YazSes notices the mic switched and pops a fix.",
    "mic-voice-answer": "The mic-switch toast appears; say \"pin this mic\" instead of reaching for the mouse.",
    "overlay-reduced-motion": "The rings stop travelling; one steady ring shows the mic is live.",
    "update-check": "A new release lands; you get one toast with the command to install it.",
    "tray": "Click the top-bar mic icon → pick a microphone or re-calibrate, no terminal.",
    "target-guard": "Dictate with no text box focused → it's copied to the clipboard, not lost.",
    "multiprofile": "Each enrolled speaker loads their own vocab/hotkey automatically.",
    "snippets": "Say 'insert my signature' to type a stored template.",
    "phonetic": "'Cuber Netties' is auto-corrected to 'Kubernetes'.",
    "hallucination": "Nothing to do — fabricated silence transcripts are dropped.",
    "codec": "yazses features enable codec — streaming decode engine selection.",
    "rag": "Ask 'what did I note about the budget?' → a cited answer from your local docs.",
    "scribe": "Meeting mode: turns are diarized into a labelled transcript.",
    "denoise": "yazses features enable denoise — background noise is filtered pre-STT.",
    "predict": "Dictate 'the meeting is moved to', then say 'take it' to type the suggested rest.",
    "affect": "Excited speech → an exclamation mark; questions → a question mark.",
    "translate": "yazses features enable translate — speak any language, type English.",
    "recall": "yazses recall 'the address I dictated yesterday'.",
    "agent": "Say 'create a calendar event tomorrow at 3' (allowlisted tools).",
    "pilot": "Say 'click the Save button' to drive the focused app via AT-SPI.",
    "sendto": (
        "Dictate a prompt into the staged buffer, then say 'send to Claude': the Claude app "
        "opens with it pre-filled, and you press Enter. Or run `yazses send-to codex "
        "\"explain the failing test\"`."
    ),
    "cocktail": "yazses features enable cocktail --force — filters other voices (experimental).",
    "voiceguard": "yazses features enable voiceguard --force — another speaker's burst is not typed.",
    "bridge": "Pair smart glasses to relay audio to the desktop (experimental).",
    "modality": "Route dictation vs commands to different targets by role.",
    "gaze": "Glance at a screen zone to choose where the next dictation lands.",
    "facegesture": "Open your jaw to start dictating, close it to stop — no key at all.",
    "biosignal": "yazses biosignal doctor — then calibrate; squeeze a forearm muscle to start dictating, squeeze to stop.",
    "handsfree": (
        "yazses handsfree explain — read what it sets; yazses features enable handsfree "
        "--force, yazses restart, then yazses handsfree resume to arm it."
    ),
}


# A one-line "when would I reach for this" scenario per capability, keyed by slug.
# Distinct from _EXAMPLES (the how/trigger): this is the WHEN/WHY. Shown by
# `yazses features info <slug>` as a "Use when:" line, and enforced complete by
# tests/test_features_examples.py.
_USE_CASES: dict[str, str] = {
    "staged": (
        "Dictating into a terminal or a source file, where a single mis-transcribed "
        "token is not a typo you skim past but a command you did not mean to run. "
        "\"Scratch that\" is already too late once the wrong text is in your shell; "
        "this puts the review before anything reaches the app."
    ),
    "dictation": "When you want to type anywhere by voice instead of the keyboard, hands-free.",
    "commands": "When you want to trigger edits and actions by voice mid-dictation without touching keys.",
    "voice-punctuation": "When you must place exact punctuation and line breaks and won't trust automatic guessing.",
    "undo": "When you misspeak and want to retract the last phrase without reaching for backspace.",
    "overlay": "When you want a glanceable visual cue that the mic is live and hearing you.",
    "dysfluency": "When you stutter, have dysarthria, or repeat words and want them cleaned to fluent text.",
    "punch-in": "When one phrase came out wrong and you'd rather re-say it than manually edit.",
    "chinese-script": "When you dictate Chinese and want it always written in your own script — Simplified on the mainland, Traditional in Taiwan or Hong Kong.",
    "persian-normalisation": "When you dictate Persian and the text mixes Arabic and Persian letters that search and copy-paste treat as different characters.",
    "prosody": "When you want your natural pauses and emphasis to become paragraphs and bold automatically.",
    "ghost-ahead": "When first-word latency bugs you and you want the decoder warm before you speak.",
    "macros": "When you repeatedly type the same boilerplate and want a spoken shortcut for it.",
    "read-back": "When you can't or won't look at the screen and need to hear what was transcribed.",
    "personalize": "When your jargon or names get mis-heard and you want STT biased to your own frequent terms.",
    "polyglot": "When you naturally mix two languages in one sentence and need both transcribed correctly.",
    "streaming": (
        "When you want to see text land live as you talk rather than only on "
        "release \u2014 and you run tiny.en. Measured on base.en the rolling decode "
        "cannot keep up: no live text appears in most utterances, and the final "
        "text lands 56 % later than with streaming off (docs/benchmarks.md)."
    ),
    "stt-parakeet": "When you want noticeably fewer English word errors without a bigger, slower Whisper model.",
    "stt-moonshine": "When you dictate in short bursts and want the smallest, quickest engine that still reads well.",
    "learning": "When you want dictation accuracy to improve over time from your own corrected usage.",
    "llm-cleanup": "When rambly dictation needs polishing into clean prose and you have an offline LLM available.",
    "confidence": "When you want to spot and fix words the recognizer was unsure of instead of re-reading everything.",
    "spoken-edit": "When you want to revise the text you just dictated by voice rather than by keyboard.",
    "context": "When domain-specific words in your active window keep getting transcribed wrong.",
    "continuum": "When you speak quietly or with low effort and the normal mic gate keeps discarding you.",
    "wakeword": "When you want to start dictation completely hands-free without pressing a hotkey.",
    "itn": "When you dictate emails, versions, or numbers and want them written in proper form, no command words.",
    "hatselect": "When you want to edit code or text structurally by label instead of moving the cursor.",
    "translit": "When your native language transcribes better romanized and you want it injected in native script.",
    "brailleout": "When a Braille-display or DeafBlind user needs dictation as Braille cells, no screen reader.",
    "outline": "When you're capturing structured ideas and want a live outline tree built by voice.",
    "diacritize": "When ASR strips accents from words like cafe or naive and you need them restored.",
    "safeglyph": "When you dictate identifiers or URLs and must catch look-alike or hidden Unicode before it lands.",
    "wordfind": "When a word is on the tip of your tongue and you can only describe what it means.",
    "loadguard": "When you're mentally taxed and want the system to slow down and confirm before risky actions.",
    "echo": "When you suspect a homophone or ASR error and want to verify it by hearing your own audio.",
    "srpace": "When a screen-reader user needs injected text paced so the reader can announce it coherently.",
    "diagramvox": "When you want to build a flowchart as code by voice without touching a mouse or canvas.",
    "proofback": "When you're proofreading a long dictation eyes-free and need to jump to a mistake as you hear it.",
    "screenplay": "When you're drafting a script and want scenes and dialogue formatted without typing Fountain markup.",
    "srscap": "When you're studying and want to bank facts as flashcards without breaking your dictation flow.",
    "styleguard": "When you write to a house style and need terms and spellings kept consistent automatically.",
    "suggestmode": "When you edit a shared doc where changes must be reviewed before they're accepted, not applied.",
    "sembr": "When you version prose in git and want clean diffs by keeping one clause per source line.",
    "acronyms": "When you write reports full of acronyms and need each defined on first use and kept consistent.",
    "morsevox": "When you can produce only one or two reliable vocal sounds and need a full-alphabet entry path.",
    "checkdigit": "When you dictate a card, IBAN, or ID number where one mis-heard digit would be costly to miss.",
    "mouthswitch": "When you can't produce reliable speech and need to drive a scanning selector with mouth sounds, on screen or by ear (speak_names says each item).",
    "involuntary": "When a cough, throat-clear, or sneeze keeps turning into garbage tokens in your dictation.",
    "breath": "When you dictate in long continuous runs and want sentences segmented by breathing, not silence.",
    "whispermode": "When you're in a shared or quiet space and must dictate under your breath without losing accuracy.",
    "hesitation": "When you think out loud and keep getting cut off whenever you pause to find the next word.",
    "contour": "When you want to confirm or cancel hands- and word-free, even in noise where speech struggles.",
    "spatialvad": "When you have a stereo mic and want sound from a TV or nearby colleague gated out by direction.",
    "prosodypunct": "When you want natural punctuation from how you speak instead of saying 'comma' and 'period'.",
    "vocaljoystick": "When you have severe motor impairment and need continuous cursor/scroll control by voice.",
    "earcon": "When you want instant eyes-free confirmation of daemon state without waiting for a read-back.",
    "voicetimer": "When you want to set a timer or break reminder by voice without a phone or cloud assistant.",
    "focusprofile": "When you move between a terminal, editor, and browser and don't want to switch profiles by hand.",
    "tablecsv": "When you're doing repetitive row-by-row data entry and want to speak the cells instead of tabbing.",
    "wordgoal": "When you're writing toward a word-count target and want spoken progress without leaving your flow.",
    "timeline": "When you need to take back what YazSes typed across bursts in an app whose own undo is unreliable.",
    "bookmarks": "When you're in a long dictation session and want named checkpoints to jump back to after a break.",
    "casetransform": "When you need to recase a selection to snake_case, camelCase, or Title Case without retyping.",
    "autopair": "When you dictate code by voice and keep leaving brackets or quotes unbalanced, or need to wrap.",
    "chords": "When you want the exact key-combo string for a spoken shortcut, to review, script or bind it.",
    "compute": "When you need a quick sum or percentage typed straight into your text without a calculator.",
    "recimport": "When you have existing voice memos, lectures, or meeting recordings to batch-transcribe offline.",
    "meeting": "When you're in a live meeting and want a hands-free, speaker-labelled transcript and notes afterwards.",
    "crowdproof": "When you must dictate in an open-plan office or café where overlapping voices swamp the mic.",
    "jump": "When you want to move the Neovim cursor to a function or line from a command or script.",
    "shellpipe": "When you want to build a shell pipeline by voice and see it as text before anything runs.",
    "corrdict": "When you keep fixing the same ASR mistake and want it corrected automatically from now on.",
    "fileopen": "When you know a file by topic but not its path and want to open it without the mouse.",
    "reask": "When one word is often guessed wrong and you'd rather confirm it than retype the whole line.",
    "verbatim": "When you need exact literal capture (a quote, a code block) with no auto-formatting applied.",
    "spelling": "When dictating a password, code, or ID that has to be character-exact.",
    "gitvoice": "When you want a spoken git phrase turned into the exact git command, shown before anything runs.",
    "latency": "When your CPU is busy and dictation lags, but you still want fast response when it's idle.",
    "diarize": "When capturing a live multi-speaker conversation you need attributed to each person.",
    "cite": "When writing a paper by voice and you want citations pulled from your local BibTeX library.",
    "langroute": "When you switch spoken languages during a session and don't want to toggle models by hand.",
    "hotwords": "When rare names or jargon keep getting mis-transcribed despite a vocabulary prompt.",
    "windowctl": "When you want to raise, snap or resize a window without reaching for the mouse or Alt-Tab.",
    "rewrite": "When you edit prose all day and want an offline alternative to the cloud voice-editing tools.",
    "markup": "When dictating notes that need real lists or tables, not a flat paragraph.",
    "findreplace": "When you need to change a word across the whole document, not just the last utterance.",
    "cmdsafety": "When you dictate into a shell and a misheard rm or force-push would be unrecoverable.",
    "spokenregex": "When you need a regex for a find dialog or grep but don't want to type the syntax.",
    "slotfill": "When filing a structured ticket or form and want one utterance routed to its named fields.",
    "cmdspotter": "When a few short commands come up constantly and you want them to fire without a full decode.",
    "audioguard": "When dictating somewhere with interruptions (doorbell, phone) that should pause recording.",
    "condense": "When you tend to ramble and want a tightened summary typed instead of the full transcript.",
    "spreadsheet": "When entering data into a grid and you need hands-free cell navigation and addressing.",
    "cliphistory": "When you've copied several things and need to paste an earlier one without re-copying.",
    "temporal": "When dictating dates like 'next Friday' that should land as concrete calendar dates.",
    "symbols": "When you often need emoji, arrows, or special symbols you can't easily produce by voice.",
    "convert": "When you say a unit conversion mid-dictation and want the answer typed, not the words.",
    "lipread": "When you can't or shouldn't speak aloud but still need to dictate (quiet room, privacy).",
    "sign": "When a Deaf or hard-of-hearing signer wants to dictate by signing instead of speaking.",
    "screengrounded": "When names visible on your screen keep getting mis-transcribed in replies and chats.",
    "headpointer": "When your hands are unavailable and you need mouse cursor control from head movement.",
    "compose": "When you think best in your native language but must write the output in another one.",
    "gec": "When you're a non-native speaker and want article/agreement slips fixed with minimal edits.",
    "redaction": "When dictating near secrets (card numbers, SSNs) that must never be typed into another app.",
    "fieldaware": "When dictating into forms where each field needs different formatting (digits, no period).",
    "gesture": "When your hands are busy and you want to pause or recenter the pointer with a face-and-head gesture, not a word.",
    "interpret": "When you're in a face-to-face conversation with someone whose language you don't share.",
    "pronunciation": "When you're learning a language and want per-phoneme feedback on how close your accent is.",
    "sentiment": "When you want a private journal that tracks how your mood shifts across your dictations.",
    "reflow": "When you've brain-dumped a messy ramble and want it reshaped into clean bullets and action items.",
    "smartpaste": "When you dictate the same text into different apps and want the formatting to fit each one.",
    "scrub": "When you're unsure a word came out right and want to replay your audio or re-dictate just that word.",
    "coach": "When you want to track and cut down your filler words, speaking pace, or vocabulary over time.",
    "voicehealth": "When you dictate in long stretches and want a nudge to rest before your voice strains.",
    "code": "When you're writing code by voice and need spoken symbols and cased identifiers, not prose.",
    "math": "When you're writing equations by voice and want them injected as LaTeX.",
    "autostop": "When holding the hotkey the whole time is tiring and you'd rather tap once and let it stop itself.",
    "mousegrid": "When you need to click somewhere no accessibility tree exists and want to do it hands-free.",
    "mic-guard": "When plugging in a monitor/headset silently switches your mic and dictation stops working with no clue why.",
    "mic-voice-answer": "When you cannot (or would rather not) use a pointer, and a toast asking about your microphone is the one thing you cannot answer hands-free.",
    "overlay-reduced-motion": "When moving things on screen make you unwell and your desktop has no reduce-animations setting YazSes can read.",
    "update-check": "When you'd rather be told a fix has shipped than remember to run `yazses update` yourself.",
    "tray": "When you'd rather click a top-bar icon to switch mics or restart than remember terminal commands.",
    "target-guard": "When you sometimes speak before clicking into a text field and your words vanish into the wrong window.",
    "multiprofile": "When several people share one machine and each wants their own vocab and settings loaded.",
    "snippets": "When you keep typing the same boilerplate (signature, address) and want a spoken shortcut.",
    "phonetic": "When STT keeps mangling the same proper nouns or jargon and you want them auto-fixed by sound.",
    "hallucination": "When Whisper types phantom phrases like 'Thank you.' during silence or background noise.",
    "codec": "When you want lower-latency dictation and can install the streaming codec engine.",
    "rag": "When you want a spoken, cited answer pulled from your own local notes and documents.",
    "scribe": "When you're recording a multi-speaker meeting and want a who-said-what transcript.",
    "denoise": "When you're dictating in a noisy room and background sound is hurting accuracy.",
    "predict": "When you want the daemon to finish your sentence so you can speak less.",
    "affect": "When you want exclamation and question marks added from your tone, not spoken punctuation.",
    "translate": "When you think in another language but need the text to land in English.",
    "recall": "When you want to search things you dictated earlier or leave yourself spoken notes-to-self.",
    "agent": "When you want to run allowlisted tools or actions by voice through a local planner.",
    "pilot": "When you want a hands-free desktop, clicking buttons by their labels on Linux.",
    "sendto": (
        "When you dictate a prompt for the Claude or Codex desktop app and want to read it "
        "there before it is sent, without first focusing the app's input box."
    ),
    "cocktail": "When others are talking nearby and you want only your own voice to reach STT (still rough).",
    "voiceguard": "When other people talk near your microphone and only your own voice should type (a recording of you still gets through).",
    "bridge": "When you want to dictate from a paired phone or glasses mic while your desktop does STT.",
    "modality": "When you have EMG or gaze hardware and want each input assigned to its fastest role.",
    "gaze": "When you have several panes open and want dictation to land in whichever one you look at.",
    "facegesture": "When you cannot hold a key — a facial movement becomes the hotkey, using only the webcam.",
    "biosignal": "When you cannot press a key but can squeeze a muscle or blink twice — an electrode board turns that into the hotkey, measured on your own signal.",
    "handsfree": "When you want voice, gaze, head pointer and a face switch working together, with one stop.",
    "self_repair": "When you catch a slip mid-sentence and naturally say 'no I mean X' instead of editing.",
    "corpus_scrub": "When you enable the learning corpus but want stored audio stripped of your voice identity.",
    "readback_clone": "When you want read-back spoken in a clone of your own voice, not a generic TTS voice.",
    "acoustic_profiles": "When a fan or traffic hum keeps getting transcribed as stray words on a key press with no speech.",
}


# Functional category per capability, keyed by slug. Kept beside the registry as a
# single source of truth and enforced complete (every slug present, every value in
# CATEGORY_ORDER) by tests/test_features_categories.py so grouping never drifts.
_CATEGORIES: dict[str, str] = {
    # Core dictation — the hold-to-talk flow and how audio becomes text.
    "dictation": CAT_CORE, "commands": CAT_CORE, "voice-punctuation": CAT_CORE,
    "undo": CAT_CORE, "overlay": CAT_CORE, "streaming": CAT_CORE, "mic-guard": CAT_CORE,
    "stt-parakeet": CAT_CORE,
    "stt-moonshine": CAT_CORE,
    "tray": CAT_CORE, "target-guard": CAT_CORE, "staged": CAT_CORE,
    "update-check": CAT_CORE,
    "ghost-ahead": CAT_CORE, "autostop": CAT_CORE, "hesitation": CAT_CORE,
    "breath": CAT_CORE, "continuum": CAT_CORE, "whispermode": CAT_CORE,
    "wakeword": CAT_CORE, "focusprofile": CAT_CORE, "latency": CAT_CORE,
    "codec": CAT_CORE,
    # Accuracy & correction — get the words right.
    "dysfluency": CAT_ACCURACY, "punch-in": CAT_ACCURACY, "confidence": CAT_ACCURACY,
    "reask": CAT_ACCURACY, "corrdict": CAT_ACCURACY, "phonetic": CAT_ACCURACY,
    "hallucination": CAT_ACCURACY, "hotwords": CAT_ACCURACY, "gec": CAT_ACCURACY,
    "diacritize": CAT_ACCURACY, "involuntary": CAT_ACCURACY, "denoise": CAT_ACCURACY,
    "self_repair": CAT_ACCURACY, "safeglyph": CAT_ACCURACY, "checkdigit": CAT_ACCURACY,
    "acoustic_profiles": CAT_ACCURACY, "scrub": CAT_ACCURACY, "spelling": CAT_ACCURACY,
    "context": CAT_ACCURACY, "screengrounded": CAT_ACCURACY,
    # Formatting & structure — shape the output.
    # Chinese script selection shapes how correct text is written, not what was
    # heard, so it belongs with formatting rather than accuracy.
    "chinese-script": CAT_FORMAT,
    "persian-normalisation": CAT_LANG,
    "prosody": CAT_FORMAT, "prosodypunct": CAT_FORMAT, "itn": CAT_FORMAT,
    "markup": CAT_FORMAT, "sembr": CAT_FORMAT, "outline": CAT_FORMAT,
    "screenplay": CAT_FORMAT, "tablecsv": CAT_FORMAT, "spreadsheet": CAT_FORMAT,
    "math": CAT_FORMAT, "code": CAT_FORMAT, "symbols": CAT_FORMAT,
    "casetransform": CAT_FORMAT, "autopair": CAT_FORMAT, "verbatim": CAT_FORMAT,
    "styleguard": CAT_FORMAT, "suggestmode": CAT_FORMAT, "condense": CAT_FORMAT,
    "reflow": CAT_FORMAT, "smartpaste": CAT_FORMAT, "temporal": CAT_FORMAT,
    "convert": CAT_FORMAT, "compute": CAT_FORMAT, "acronyms": CAT_FORMAT,
    "spokenregex": CAT_FORMAT, "diagramvox": CAT_FORMAT, "brailleout": CAT_FORMAT,
    "redaction": CAT_FORMAT, "fieldaware": CAT_FORMAT, "llm-cleanup": CAT_FORMAT,
    "affect": CAT_FORMAT,  # "Tone-Aware Formatting" — adds !/? from vocal tone
    # Editing & navigation — revise and move around.
    "spoken-edit": CAT_EDIT, "timeline": CAT_EDIT, "findreplace": CAT_EDIT,
    "bookmarks": CAT_EDIT, "cliphistory": CAT_EDIT, "jump": CAT_EDIT,
    "fileopen": CAT_EDIT, "windowctl": CAT_EDIT, "hatselect": CAT_EDIT,
    "rewrite": CAT_EDIT,
    "wordfind": CAT_EDIT, "wordgoal": CAT_EDIT, "srscap": CAT_EDIT, "cite": CAT_EDIT,
    # Commands & automation — shortcuts, tools, actions.
    "chords": CAT_COMMANDS, "gitvoice": CAT_COMMANDS, "shellpipe": CAT_COMMANDS,
    "cmdsafety": CAT_COMMANDS, "cmdspotter": CAT_COMMANDS, "slotfill": CAT_COMMANDS,
    "snippets": CAT_COMMANDS, "macros": CAT_COMMANDS, "agent": CAT_COMMANDS,
    "pilot": CAT_COMMANDS, "gesture": CAT_COMMANDS, "audioguard": CAT_COMMANDS,
    "sendto": CAT_COMMANDS,
    # Multilingual.
    "polyglot": CAT_LANG, "translit": CAT_LANG, "langroute": CAT_LANG,
    "translate": CAT_LANG, "compose": CAT_LANG, "interpret": CAT_LANG,
    "pronunciation": CAT_LANG,
    # Accessibility & input modalities.
    "headpointer": CAT_ACCESS, "lipread": CAT_ACCESS, "sign": CAT_ACCESS,
    "vocaljoystick": CAT_ACCESS, "mouthswitch": CAT_ACCESS, "morsevox": CAT_ACCESS,
    "contour": CAT_ACCESS, "earcon": CAT_ACCESS, "srpace": CAT_ACCESS,
    "echo": CAT_ACCESS, "proofback": CAT_ACCESS, "read-back": CAT_ACCESS,
    "mic-voice-answer": CAT_ACCESS,
    "overlay-reduced-motion": CAT_ACCESS,
    "readback_clone": CAT_ACCESS, "voicehealth": CAT_ACCESS, "loadguard": CAT_ACCESS,
    "voicetimer": CAT_ACCESS, "spatialvad": CAT_ACCESS, "modality": CAT_ACCESS,
    "gaze": CAT_ACCESS, "mousegrid": CAT_ACCESS, "facegesture": CAT_ACCESS, "biosignal": CAT_ACCESS,
    "handsfree": CAT_ACCESS,
    # Learning, memory & analytics.
    "learning": CAT_LEARN, "personalize": CAT_LEARN, "coach": CAT_LEARN,
    "sentiment": CAT_LEARN, "recall": CAT_LEARN, "rag": CAT_LEARN,
    "corpus_scrub": CAT_LEARN, "multiprofile": CAT_LEARN, "predict": CAT_LEARN,
    # Conversation & recording capture.
    "diarize": CAT_CAPTURE, "scribe": CAT_CAPTURE, "recimport": CAT_CAPTURE,
    "meeting": CAT_CAPTURE,
    "crowdproof": CAT_CAPTURE, "cocktail": CAT_CAPTURE, "voiceguard": CAT_CAPTURE,
    "bridge": CAT_CAPTURE,
}


def feature_status(cfg) -> list[Feature]:
    """Return every user-facing capability and whether it's enabled in *cfg*."""
    return [
        Feature(
            name=d.name, on=bool(d.status(cfg)), note=d.note, slug=d.slug,
            tier=d.tier, why=d.why, on_writes=d.on_writes, off_writes=d.off_writes,
            example=_EXAMPLES.get(d.slug, ""),
            use_case=_USE_CASES.get(d.slug, ""),
            category=_CATEGORIES.get(d.slug, ""),
            check_modules=d.check_modules, pip_packages=d.pip_packages,
            wired=d.slug not in _UNWIRED,
        )
        for d in _registry()
    ]


def grouped_features(cfg) -> list[tuple[str, str, list[Feature]]]:
    """Every capability grouped by functional category, in CATEGORY_ORDER.

    Returns ``(category, blurb, features)`` tuples; empty categories are skipped.
    Used by ``yazses features`` to cluster the list under headings instead of one
    long flat table, and by the docs generator.
    """
    feats = feature_status(cfg)
    out: list[tuple[str, str, list[Feature]]] = []
    for cat in CATEGORY_ORDER:
        members = [f for f in feats if f.category == cat]
        if members:
            out.append((cat, CATEGORY_BLURB.get(cat, ""), members))
    return out


def find_feature(cfg, slug: str) -> Feature | None:
    """Look up one capability by its CLI slug (e.g. 'read-back')."""
    slug = slug.strip().lower()
    for f in feature_status(cfg):
        if f.slug == slug:
            return f
    return None


def toggleable_slugs() -> list[str]:
    return [d.slug for d in _registry() if d.on_writes]


#: The hands-free preset's toggle name. Turning it on is gated (:func:`enable_refusal`).
PRESET_SLUG = "handsfree"


def enable_refusal(slug: str, raw: Mapping[str, Any] | None) -> str:
    """Why turning *slug* on over this raw config file must be refused, or ``""``.

    One capability has a gate beyond tier and dependencies: the hands-free preset refuses, and
    writes nothing, when the user's own file would weaken its safety floor (ADR-v2-148). The CLI
    and the settings window both ask here, so they refuse the same files with the same words.
    ``raw is None`` means the caller could not read the file, and a gate that cannot see the
    file must not wave the preset through.
    """
    if (slug or "").strip().lower() != PRESET_SLUG:
        return ""
    if raw is None:
        return "the config file could not be read, so the hands-free safety floor cannot be checked."
    from yazses.handsfree.preset import enable_refusal as preset_refusal

    return preset_refusal(raw)


def inactive_reason(slug: str, cfg) -> str:
    """Why *cfg* says this capability is on and it is nonetheless off, or ``""``. Pure.

    One case today: `[hotwords] enabled = true` without `opted_in`. First-run setup in
    v2.11.0-dev.9 through v2.13.0 wrote that line into every new config while hotwords
    was an unwired recommended slug, so it is not a choice anybody made and must not
    start rewriting their words now that hotwords is wired. `yazses features`, the
    feature card and `doctor` all print this text, each followed by the one command
    that turns it on (`yazses features enable <slug>`), so they cannot disagree.

    Voice Guard too: `[voiceguard] enabled = true` with `[voiceprint]` off is a guard with
    nothing to compare against, and enabling it writes both keys, so the same command
    fixes it.
    """
    if (slug or "").strip().lower() == PRESET_SLUG:
        from yazses.config import handsfree_preset
        from yazses.handsfree.preset import floor_unmet

        unmet = floor_unmet(handsfree_preset(cfg), cfg)
        if not unmet:
            return ""
        # Only the keys the file itself set: the rest of `unmet` is unset because nothing applied.
        theirs = getattr(cfg, "handsfree_weakened", ())
        if not theirs:
            return (
                "Your config says [handsfree] enabled = true, but these safety settings are not "
                f"in effect: {', '.join(unmet)}. `yazses handsfree explain` says why."
            )
        return (
            "Your config says [handsfree] enabled = true, but the preset is not applied: "
            f"your own {', '.join(theirs)} weakens its safety floor, so it set nothing. "
            "`yazses handsfree explain` names the fix."
        )
    if (slug or "").strip().lower() == "voiceguard":
        vg = getattr(cfg, "voiceguard", None)
        if not getattr(vg, "enabled", False) or getattr(
            getattr(cfg, "voiceprint", None), "enabled", False
        ):
            return ""
        return (
            "Your config says [voiceguard] enabled = true, but Voice Guard is not active: "
            "it compares each burst with your enrolled voiceprint, and [voiceprint] "
            "enabled is false. Set [voiceprint] enabled = true in your config, then run "
            "`yazses enroll-voice`."
        )
    if (slug or "").strip().lower() != "hotwords":
        return ""
    hw = getattr(cfg, "hotwords", None)
    if hw is None or not getattr(hw, "stale_enabled", False):
        return ""
    return (
        "Your config says [hotwords] enabled = true, but Hotwords is not active: it "
        "also needs the opt-in that enabling it writes. First-run setup in "
        "v2.11.0-dev.9 to v2.13.0 put that line into every new config on its own, so "
        "it is not taken as your choice."
    )


def _gaze_session_caveat(*, preset: bool) -> str | None:
    """Why Glance-Type can pick no window on this session, or ``None`` (#418).

    Wayland gives no gaze target, so without this the toggle installed the camera
    libraries and read ON with nothing said. A ``headless`` answer is silent: a shell
    over SSH sees no display while the daemon may well be running in one.
    """
    from yazses.gaze.target_semantics import describe_gaze_target

    try:
        plan = describe_gaze_target()
    except Exception:  # noqa: BLE001 - advice is optional, never a reason to fail an enable
        return None
    if plan.available or plan.session == "headless":
        return None
    what = "the preset's Glance-Type part" if preset else "Glance-Type"
    advice = f"Heads up: {what} cannot pick a window on this session: {plan.reason}."
    if plan.remedy:
        advice += f" To change that: {plan.remedy}."
    return advice


def _preset_selects_gaze(cfg) -> bool:
    """Whether ``[handsfree]`` as written turns the gaze part on (a status read)."""
    from yazses.config import handsfree_preset

    try:
        return bool(getattr(handsfree_preset(cfg), "gaze", False))
    except AttributeError:  # a config double with no [handsfree] section
        return False


def enable_caveat(slug: str, cfg) -> str | None:
    """A measured reason this capability may not do what the user expects *here*.

    Distinct from the three refusals `features enable` already makes (unknown,
    unwired, deps-can-never-arrive): the config is valid and the feature does
    work. What it cannot express in the static registry is that some capabilities
    only pay off in combination with the *rest* of the config — so enabling one
    on the wrong settings is a silent loss rather than an error.

    Returns advice to print, or ``None``. Never refuses; the user may have a
    reason, and the honest move is to hand them the number, not the veto.
    """
    from yazses.config import handsfree_preset

    slug = (slug or "").strip().lower()
    if slug == "gaze" or (slug == PRESET_SLUG and handsfree_preset(cfg).gaze):
        advice = _gaze_session_caveat(preset=slug == PRESET_SLUG)
        if advice:
            return advice
    if slug in ("rewrite", "context"):
        from yazses.platform.factory import get_selection_unavailable_reason

        reason = get_selection_unavailable_reason()
        if reason and slug == "rewrite":
            return (
                f"Heads up: {reason}, so a spoken rewrite such as 'make this shorter' is "
                "refused with a notification and nothing is changed."
            )
        if reason:
            return (
                f"Heads up: {reason}, nor the window title or clipboard for priming, so "
                "enabling this changes nothing you dictate."
            )
    if slug in COMMAND_MODE_SLUGS:
        # These only ever run inside command mode. With [hotkey] command_key
        # unset — the default — and no other route into it (a face switch, a
        # squeeze, a whisper), `features enable spelling` writes a true config
        # key that no burst can ever reach, and `yazses features` then lists the
        # capability as ON. That is the "toggle that lies" shape this registry
        # exists to prevent, and it is not expressible statically: the same
        # feature is perfectly live on a machine that has bound the key.
        bound = (getattr(getattr(cfg, "hotkey", None), "command_key", "") or "").strip()
        if not bound and not other_command_routes(cfg):
            return (
                "Heads up: this capability only runs in command mode, [hotkey] "
                "command_key is not set and no other configured input enters command "
                "mode — so enabling it now changes nothing you can trigger. Bind a "
                "command key, e.g. "
                "`yazses hotkey command right_ctrl`, then `yazses restart`."
            )
    if slug == "persian-normalisation":
        # The toggle writes [stt] persian_normalisation only. The normaliser builds
        # nothing unless [stt] language is Persian, so on any other language the
        # feature reads ON in the list and changes no transcript.
        from yazses.postprocess.persian_text import is_persian_language

        language = getattr(getattr(cfg, "stt", None), "language", "")
        if not is_persian_language(language):
            return (
                f"Heads up: [stt] language is {language or 'auto-detect'!r}, not Persian, "
                "so enabling this changes nothing you dictate. Set Spoken language to Persian "
                "in Settings, or [stt] language = \"fa\" in config.toml, then restart YazSes."
            )
    if slug == "gitvoice":
        # The toggle records a choice and nothing more: `yazses gitvoice` never consults
        # `[gitvoice] enabled`, and no dictation path runs git. Saying "Enabled" and
        # "Apply it: yazses restart" without this would suggest the daemon now listens
        # for git commands. It does not.
        return (
            "Heads up: this capability is the `yazses gitvoice \"<phrase>\"` command, and "
            "it works whether or not this is enabled — nothing reads [gitvoice] enabled. "
            "Dictation never runs git, and nothing is spoken back: the command prints the "
            "git command and its undo, runs it only with --run, and a destructive one "
            "only with --yes as well."
        )
    if slug == "chords":
        # Same shape as gitvoice: `yazses chords` never consults `[chords] enabled`, and
        # no dictation path parses or presses a chord. Without this, "Enabled" plus
        # "Apply it: yazses restart" would suggest saying "press control shift P" now
        # presses it. It does not.
        return (
            "Heads up: this capability is the `yazses chords \"<spoken shortcut>\"` "
            "command, and it works whether or not this is enabled — nothing reads "
            "[chords] enabled. It prints the key combo (e.g. ctrl+shift+p) and presses "
            "nothing; dictation does not recognise spoken shortcuts."
        )
    if slug == "voiceguard":
        # Enabling writes [voiceprint] enabled too, but no write can enroll a voice, and
        # fail_open = false is refused outright (no anti-spoof score exists). Either way
        # the guard lets every burst through -- say so before the user trusts it.
        vg = getattr(cfg, "voiceguard", None)
        advice = (
            "Heads up: Voice Guard judges a burst only against an enrolled voiceprint. If "
            "you have not recorded one, run `yazses enroll-voice` -- until then it lets "
            "every burst through, and `yazses doctor` says so. It matches the speaker "
            "only: a recording of your voice is admitted."
        )
        if vg is not None and not getattr(vg, "fail_open", True):
            advice += (
                " Your [voiceguard] fail_open = false needs an anti-spoof score that no "
                "model produces yet, so the guard stays inactive until you set "
                "fail_open = true."
            )
        return advice
    if slug == "predict":
        # Enabling writes `[predict] enabled` only. Which model to run is the user's
        # choice, and the toggle installs nothing, so with no model path or no
        # llama-cpp-python the daemon says so once in its log and offers nothing.
        try:
            from yazses.predict.generator import dormant_reason

            pd = getattr(cfg, "predict", None)
            reason = dormant_reason(str(getattr(pd, "model_path", "") or ""))
        except Exception:
            reason = None
        if reason:
            return (
                f"Heads up: Predictive Completion stays dormant until it can run a local "
                f"model, and right now {reason}. Set [predict] model_path to a small GGUF "
                "completion model and install llama-cpp-python (the `slm` extra), then "
                "`yazses restart`."
            )
    if slug == "morsevox":
        # The long-hum entry is what lets a user who cannot press a key start Morse mode,
        # and it can only hear a hum through a stream that is already open. That is a
        # microphone left on while the daemon runs -- worth saying before, not after.
        hum = getattr(getattr(cfg, "morsevox", None), "entry_hum_s", 1.5)
        try:
            # Only an exact 0 turns the hum off; anything unusable (negative, NaN) is
            # repaired to the default by `morsevox.mode.resolve`, which listens.
            listening = float(hum) != 0.0
        except (TypeError, ValueError, OverflowError):
            listening = True
        if listening:
            return (
                "Heads up: to hear the long hum that starts Morse mode, the microphone "
                "stays open while the daemon runs (only a level is read; nothing is "
                "recorded or transcribed). Set [morsevox] entry_hum_s = 0 to start it only "
                "by saying \"morse mode\"; `yazses handsfree pause` closes it. Timings "
                "are untested on a real voice."
            )
    if slug == "corrdict":
        # The table is mined from corpus events, and the corpus is off by default
        # (ADR-011). Enabling corrdict alone is the same "toggle that lies" shape:
        # a true config key with nothing behind it.
        if not getattr(getattr(cfg, "learning", None), "enabled", False):
            return (
                "Heads up: this learns from the encrypted learning corpus, and "
                "[learning] enabled is false — so there is nothing to mine and "
                "enabling it now changes nothing. Turn on capture first: "
                "`yazses features enable learning`."
            )
    if slug in ("smartpaste", "focusprofile"):
        # Both key off the focused application the no-text-target detector resolves.
        # With the guard off nothing ever sets it, so both are silently inert rather
        # than merely less accurate. (`fieldaware` builds its own role reader.)
        guard = (getattr(getattr(cfg, "injection", None), "target_guard", "") or "").strip().lower()
        if guard == "off":
            return (
                "Heads up: this keys off which application has focus, and "
                "[injection] target_guard is "
                "\"off\", so the detector that resolves it is never built — enabling "
                "it now changes nothing. Set target_guard back to \"clipboard\" or "
                "\"warn\" first."
            )
    if slug == "fieldaware":
        # Stronger than the guard check above, and worth saying separately: the role
        # comes from AT-SPI and only from AT-SPI. X11 reports a *window* class, never
        # the focused widget, so on a machine with no accessibility bus this capability
        # is inert no matter how the target guard is set — and its headline behaviour
        # is refusing to type into a password box, which is precisely the thing a user
        # should not believe is protecting them when it is not.
        try:
            from yazses.inject.target import field_role_blocker

            reason = field_role_blocker()
            if reason:
                return (
                    "Heads up: this reads the focused field's role from AT-SPI, and "
                    f"{reason} — so no role is ever resolved and the password-field "
                    "refusal will not fire."
                )
        except Exception:
            pass

    if slug == "biosignal":
        # Enabling writes `[biosignal] enabled` only. With no source nothing starts, so the
        # toggle would be a true key with no effect -- the "toggle that lies" shape.
        source = (getattr(getattr(cfg, "biosignal", None), "source", "") or "").strip()
        if not source:
            return (
                "Heads up: the biosignal switch does nothing until [biosignal] source names "
                "where samples come from: `synthetic` (no hardware, to try it), "
                "`file:<recording>`, or `brainflow:<board_id>[:<serial port>]` (needs the "
                "`emg-band` extra). Run `yazses biosignal doctor`, then `yazses biosignal "
                "calibrate`, then `yazses restart`."
            )
    if slug == "proofback":
        # Proofreading interrupts the read-back; with read-back off there is nothing to
        # interrupt, and the toggle would be a true key with no effect.
        tts_on = bool(getattr(getattr(cfg, "tts", None), "enabled", False))
        mode = (getattr(getattr(cfg, "accessibility", None), "read_back", "off") or "off")
        if not tts_on or mode.strip().lower() == "off":
            return (
                "Heads up: proofreading interrupts the spoken read-back, and read-back is "
                "off ([tts] enabled / [accessibility] read_back) — so enabling it now "
                "changes nothing. Turn read-back on first: "
                "`yazses features enable read-back`, then `yazses restart`."
            )
    if slug in ("pilot", "screengrounded"):
        # Both read the focused window through the platform's accessibility backend, and
        # the only one that exists is Linux AT-SPI. Located, not imported: `find_spec`
        # answers "is the binding installed?" without loading GObject into the CLI.
        try:
            import importlib.util

            located = importlib.util.find_spec("pyatspi") is not None
        except Exception:
            located = True  # cannot tell -- say nothing rather than something wrong
        if not located:
            return (
                "Heads up: this reads the focused window through AT-SPI, and the pyatspi "
                "bindings are not installed here — so it stays inactive and the daemon "
                "log says why. On Linux install them from your distribution (Debian/"
                "Ubuntu: apt install python3-pyatspi gir1.2-atspi-2.0). macOS and "
                "Windows have no accessibility backend for this yet."
            )

    if slug == "hesitation" and not getattr(getattr(cfg, "autostop", None), "enabled", False):
        # Hesitation-hold only lengthens a hands-free turn's silence timeout; hold-to-talk
        # ends on key release, so with [autostop] off the toggle would change nothing.
        return (
            "Heads up: hesitation-hold only extends the hands-free auto-stop timeout, and "
            "[autostop] enabled is false — so enabling it now changes nothing. Turn on "
            "hands-free first: `yazses features enable autostop`, then `yazses restart`."
        )
    if slug == "streaming":
        model = (getattr(getattr(cfg, "stt", None), "model", "") or "").strip().lower()
        # Streaming only wins where a rolling decode keeps up with the speech.
        # Measured (benchmark/bench_streaming.py, n=15, real-time-fed):
        # tiny.en confirmed a live prefix in 15/15 utterances (72 % of the text
        # on screen at release); base.en managed it in 6/15 (0 % median), while
        # still making the final text 56 % slower than with streaming off.
        # These figures (and the ones in the message) have no public artifact;
        # huggingface/benchmarks/data/streaming_latency.csv is a different run
        # that agrees on direction but not on the numbers (docs/benchmarks.md).
        if model and not model.startswith("tiny"):
            return (
                f"Heads up: streaming is measured to pay off only on tiny.en, and "
                f"[stt] model is {model}. On {model} the rolling decode cannot keep "
                "up with the speech — in 9 of 15 benchmark utterances no live text "
                "appeared before the key was released, and the final text still "
                "arrived 56 % later than with streaming off. Either set "
                "[stt] model = tiny.en, or leave streaming off. "
                "Numbers: docs/benchmarks.md"
            )
    return None


# Tiers we turn on for a fresh install. DEFAULT_ON are already on by dataclass
# default; RECOMMENDED are "safe and useful" and enabled on first run so a new
# user (snap/pipx/apt) gets the good experience without hand-editing config.
_DEFAULT_ENABLED_TIERS = (DEFAULT_ON, RECOMMENDED)


def default_enabled_slugs() -> list[str]:
    """Slugs of the recommended-by-default feature set (DEFAULT_ON + RECOMMENDED).

    Excludes designed-but-unwired capabilities: seeding a config key nothing
    reads would only mislead (`yazses features` would show them ON while the
    daemon ignores them).
    """
    return [
        d.slug for d in _registry()
        if d.tier in _DEFAULT_ENABLED_TIERS and d.slug not in _UNWIRED
    ]


def default_enabled_writes() -> list[tuple]:
    """Config writes that enable the recommended-by-default feature set.

    Each item is a ``(section, key, value, quote)`` tuple ready for
    ``configedit.set_config_key``. Registry is the single source of truth, so new
    recommended features are picked up automatically. Drives first-run config
    generation (``system/firstrun.ensure_recommended_config``).
    """
    writes: list[tuple] = []
    for d in _registry():
        if d.tier in _DEFAULT_ENABLED_TIERS and d.slug not in _UNWIRED:
            writes.extend(d.on_writes)
    return writes


def default_state() -> dict[str, bool]:
    """The out-of-the-box on/off state of every toggleable capability.

    ``True`` for the recommended-by-default tiers — exactly what
    :func:`default_enabled_writes` seeds a fresh config with — and ``False`` for
    everything else, which is what each feature's ``off_writes`` restores and
    what its config dataclass already defaults to. So this is not a second
    opinion about defaults: it is the same one, expressed per capability.

    This is what "restore defaults" means, and both the settings window and
    ``yazses features reset`` read it, so they cannot drift apart.

    Designed-but-unwired capabilities are excluded for the same reason
    :func:`default_enabled_slugs` excludes them: nothing reads their key, so
    "resetting" one would only write a claim the daemon ignores.
    """
    return {
        d.slug: d.tier in _DEFAULT_ENABLED_TIERS
        for d in _registry()
        if d.on_writes and d.slug not in _UNWIRED
    }


def default_drift(cfg) -> list[tuple[Feature, bool]]:
    """Every capability whose state in *cfg* is not its shipped default.

    Returns ``(feature, default_state)`` pairs in registry order — the exact set
    of rows a reset has to write, and nothing else. Computing the difference
    rather than rewriting all ~200 keys matters: a reset that rewrote every key
    would churn the whole config file (and its comments) to change three lines.
    """
    defaults = default_state()
    return [
        (f, defaults[f.slug])
        for f in feature_status(cfg)
        if f.slug in defaults and f.on != defaults[f.slug]
    ]
