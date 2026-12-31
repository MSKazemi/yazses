package com.yazses.core.postprocess

import kotlin.test.Test
import kotlin.test.assertEquals

/** Mirrors the desktop filler-punctuation and hyphen-compound regression tests. */
class TextPipelineRegressionTest {

    @Test
    fun `filler removal leaves other punctuation alone`() {
        val cases = listOf(
            "um add a :hover rule" to "add a :hover rule",
            "uh type :wq to quit" to "type :wq to quit",
            "uh the smiley :) is fine" to "the smiley :) is fine",
            "um .env is missing" to ".env is missing",
            "um um .env is missing" to ".env is missing",
            "open um .env now" to "open .env now",
            // The seam a removed filler leaves is still repaired.
            "the word um , then more" to "the word, then more",
            "Uh... so I think" to "so I think",
        )
        for ((spoken, typed) in cases) {
            assertEquals(typed, filterTranscript(spoken).text, spoken)
        }
    }

    @Test
    fun `voice punctuation leaves hyphenated compounds alone`() {
        val cases = listOf(
            "we need a comma-separated list",
            "a newline-delimited file",
            "period-correct furniture",
            "a semi-colon-free style",
        )
        for (text in cases) {
            assertEquals(text, applyVoicePunctuation(text))
        }
    }

    @Test
    fun `a dotted capital I does not shift the rollback offsets`() {
        val cases = listOf(
            "\u0130stanbul scratch that" to "",
            "\u0130stanbul to \u0130zmir scratch that hello" to "hello",
            "Call \u0130pek. no wait call Ali" to "Call \u0130pek. call Ali",
        )
        for ((spoken, typed) in cases) {
            assertEquals(typed, filterTranscript(spoken).text, spoken)
        }
    }

    @Test
    fun `a configured trigger with a dotted capital I still matches`() {
        val config = DisfluencyConfig(selfCorrectionTriggers = listOf("\u0130ptal et"))
        val spoken = "Ara beni. \u0130ptal et yaz bana"
        assertEquals("Ara beni. yaz bana", filterTranscript(spoken, config).text)
    }
}
