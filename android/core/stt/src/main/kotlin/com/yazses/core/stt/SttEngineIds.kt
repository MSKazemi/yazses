package com.yazses.core.stt

/**
 * The engine ids of ADR-MOB-005: the keys an [SttEngineFactory] registers under, the
 * [SttEngine.id] values, and the `engine` field of the shipped model catalogue.
 *
 * `whisper.cpp` with a dot is the upstream project's name, not an engine id.
 */
public object SttEngineIds {
    public const val WHISPER_CPP: String = "whisper-cpp"
    public const val SHERPA_ONNX: String = "sherpa-onnx"

    /** Every planned engine id. */
    public val ALL: Set<String> = setOf(WHISPER_CPP, SHERPA_ONNX)
}
