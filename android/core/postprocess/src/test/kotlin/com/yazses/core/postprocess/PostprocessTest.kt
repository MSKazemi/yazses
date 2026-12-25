package com.yazses.core.postprocess

import kotlin.test.Test
import kotlin.test.assertEquals

/**
 * Unit tests for the ported units.
 *
 * The *contract* lives in `:core:contract-test`, which runs the same JSON the
 * Python suite uses — that is what says whether the port is correct. These are
 * the cases worth stating in Kotlin as well, because they are the ones a future
 * refactor is most likely to break quietly.
 */
class PostprocessTest {

    @Test
    fun `a blank-audio artefact never reaches the user`() {
        assertEquals("", cleanText("[BLANK_AUDIO]"))
    }

    @Test
    fun `a continuation gets one space, and none before closing punctuation`() {
        assertEquals(" ", continuationPrefix("I mean", hadRecentInjection = true))
        assertEquals("", continuationPrefix(".", hadRecentInjection = true))
        assertEquals("", continuationPrefix("first burst", hadRecentInjection = false))
    }

    @Test
    fun `Persian closing punctuation hugs the word, and an opening guillemet does not`() {
        // U+060C, U+061F, U+061B, U+00BB close; U+00AB opens (contract 7.0.0, #551).
        for (closer in listOf("\u060C", "\u061F", "\u061B", "\u00BB")) {
            assertEquals("", continuationPrefix("$closer next", hadRecentInjection = true), closer)
        }
        assertEquals(" ", continuationPrefix("\u00AB next", hadRecentInjection = true))
    }

    @Test
    fun `an invisible format character neither hides closing punctuation nor masks a word`() {
        // U+200C ZWNJ then a Persian comma: the comma is what the user sees.
        assertEquals("", continuationPrefix("\u200C\u060C next", hadRecentInjection = true))
        // U+200C then a letter: a boundary ZWNJ is not a reason to glue the burst on.
        assertEquals(" ", continuationPrefix("\u200C\u0633", hadRecentInjection = true))
        // Nothing visible at all keeps the default separator.
        assertEquals(" ", continuationPrefix("\u200C", hadRecentInjection = true))
    }

    @Test
    fun `spoken punctuation hugs the preceding word`() {
        assertEquals("hello, world.", applyVoicePunctuation("hello comma world period"))
    }

    @Test
    fun `a spoken mark replaces the punctuation the recogniser put around it`() {
        assertEquals("Hello, world.", applyVoicePunctuation("Hello, comma, world period."))
        assertEquals("I went home.", applyVoicePunctuation("I went home. Period."))
        assertEquals("really?", applyVoicePunctuation("really, question mark?"))
        assertEquals("line one\nline two", applyVoicePunctuation("line one new line. line two"))
    }

    @Test
    fun `a sentence mark that differs from the spoken one is kept, and so is an inserted one`() {
        assertEquals("Mr., hello", applyVoicePunctuation("Mr. comma hello"))
        assertEquals("a,.", applyVoicePunctuation("a comma period"))
    }

    @Test
    fun `two spoken tabs stay two tabs`() {
        assertEquals("a\t\tb", applyVoicePunctuation("a tab key tab key b"))
    }

    @Test
    fun `repeated digits are data, not a stutter`() {
        for (text in listOf(
            "4 7 4 7",
            "the code is 3 3 3 3 3 3",
            "four seven four seven",
            "Nine. one Nine. one",
            "\u06F4 \u06F7 \u06F4 \u06F7", // Persian digits
            "room 12 room 12",
        )) {
            assertEquals(text, filterTranscript(text).text)
        }
        assertEquals("New York New York is big", filterTranscript("New York New York is big").text)
        assertEquals(
            "New York is big",
            filterTranscript("New York New York is big", DisfluencyConfig(collapseRepetitions = true)).text,
        )
    }

    @Test
    fun `a hyphenated hesitation is dropped whole, even in quotes, and a cut-off one is kept`() {
        assertEquals("the meeting", filterTranscript("\"um-um\" the meeting").text)
        assertEquals("the um- thing", filterTranscript("the um- thing").text)
    }

    @Test
    fun `a filler is removed and its stranded comma with it`() {
        assertEquals("this is probably fine", filterTranscript("this is probably fine, you know").text)
        assertEquals("the tests are slow", filterTranscript("the tests, you know, are slow").text)
    }

    @Test
    fun `a default filler that carries the sentence is kept`() {
        for (text in listOf(
            "Do you know him",
            "Let me show you what i mean",
            "Is it okay so far?",
            "Before you know it, we're done.",
            "Unless you know the password, stop.",
            "I think you know him.",
            "I saw Bob, you know him.",
            "Is that okay so far?",
            "Sounds okay so I will go.",
            "ER visits rose last year.",
            "AH 64 helicopter",
        )) {
            assertEquals(text, filterTranscript(text).text)
        }
        assertEquals("Er ist hier", filterTranscript("Er ist hier", language = "de").text)
        assertEquals("um carro novo", filterTranscript("um carro novo", language = "pt-BR").text)
        assertEquals("the meeting is at noon", filterTranscript("the meeting, you know, is at noon").text)
        assertEquals("It was the best", filterTranscript("It was, you know, the best").text)
        assertEquals("so we left", filterTranscript("so, you know, we left").text)
    }

    @Test
    fun `a hedge is not a filler`() {
        val text = "it seems basically correct"
        assertEquals(text, filterTranscript(text).text)
    }

    @Test
    fun `a sentence that merely contains a correction phrase is left alone`() {
        for (text in listOf(
            "delete that file when you are done",
            "never mind the warning",
            "you should never mind the warning",
            "please do not delete that branch",
        )) {
            assertEquals(text, filterTranscript(text).text, "must not be treated as a correction")
        }
    }

    @Test
    fun `a real correction still rolls back`() {
        assertEquals(
            "send it to the inbox",
            filterTranscript("send it to the archive, scratch that send it to the inbox").text,
        )
    }

    @Test
    fun `the pause survives the filler that carried its comma`() {
        assertEquals("meet at four", filterTranscript("Meet at three, um, no wait meet at four").text)
        val unmarked = "meet at three no wait at four"
        assertEquals(unmarked, filterTranscript(unmarked).text)
    }

    @Test
    fun `a code identifier containing a filler survives`() {
        assertEquals("call basically_fn in main.py", filterTranscript("call basically_fn in um main.py").text)
    }

    @Test
    fun `disabled is a no-op even on obvious fillers`() {
        val text = "um so like the thing"
        assertEquals(text, filterTranscript(text, DisfluencyConfig(enabled = false)).text)
    }
}
