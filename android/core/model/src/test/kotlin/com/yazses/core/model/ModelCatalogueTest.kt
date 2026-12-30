package com.yazses.core.model

import com.yazses.core.stt.DecodeOptions
import com.yazses.core.stt.SttEngine
import com.yazses.core.stt.SttEngineFactory
import com.yazses.core.stt.SttEngineIds
import com.yazses.core.stt.Transcript
import java.io.File
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertTrue

class ModelCatalogueTest {

    // Synthetic fixture: the digest is SHA-256("hello"), not a real model's.
    private val helloSha = "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"

    private fun catalogue(models: String) = """{"schemaVersion": 1, "models": [$models]}"""

    private fun model(
        id: String = "synthetic-a",
        sha: String = helloSha,
        size: String = "5",
        url: String = "https://example.invalid/synthetic-a.bin",
    ) = """{"id": "$id", "displayName": "Synthetic A", "engine": "whisper-cpp",
        "sizeBytes": $size, "sha256": "$sha", "licence": "MIT", "url": "$url"}"""

    private fun problemsOf(text: String): List<String> =
        assertFailsWith<CatalogueException> { ModelCatalogue.parse(text) }.problems

    @Test
    fun `the shipped catalogue parses and is valid`() {
        // Gradle runs tests with the module directory as the working directory.
        val shipped = File("../../app/src/main/assets/models.json")
        val catalogue = ModelCatalogue.parse(shipped.readText())
        val ids = catalogue.models.map { it.id }
        assertEquals(listOf("tiny.en", "base.en"), ids)
        val lowerHex = Regex("^[0-9a-f]{64}$")
        assertTrue(catalogue.models.all { lowerHex.matches(it.sha256) })
        assertTrue(catalogue.models.all { it.sizeBytes > 0 })
        assertTrue(catalogue.models.all { it.url.startsWith("https://") })
    }

    private class StubEngine(override val id: String) : SttEngine {
        override fun transcribe(pcm: FloatArray, opts: DecodeOptions): Transcript = Transcript.EMPTY
        override fun decodeWindow(pcm: FloatArray, opts: DecodeOptions): Transcript = Transcript.EMPTY
        override fun close() = Unit
    }

    @Test
    fun `every shipped engine name is one the engine factory accepts`() {
        val shipped = File("../../app/src/main/assets/models.json")
        val models = ModelCatalogue.parse(shipped.readText()).models
        assertTrue(models.isNotEmpty(), "this guard is vacuous on an empty catalogue")
        val factory = SttEngineFactory(SttEngineIds.ALL.associateWith { id -> { StubEngine(id) } })
        for (model in models) {
            // create() throws UnknownSttEngineException for a name no engine is registered under.
            assertEquals(model.engine, factory.create(model.engine).id, "model '${model.id}'")
        }
    }

    // A Hugging Face "resolve" URL names a revision. A branch name ("main") moves when upstream
    // replaces the file; only a full 40-hex commit is immutable (#683).
    private val pinnedHuggingFace =
        Regex("^https://huggingface\\.co/[^/]+/[^/]+/resolve/[0-9a-f]{40}/[^/?#]+$")

    @Test
    fun `every shipped url is pinned to a commit, never a moving ref`() {
        val shipped = File("../../app/src/main/assets/models.json")
        val urls = ModelCatalogue.parse(shipped.readText()).models.map { it.url }
        assertTrue(urls.isNotEmpty(), "this guard is vacuous on an empty catalogue")
        for (url in urls) {
            assertTrue(
                pinnedHuggingFace.matches(url),
                "$url is not pinned to a 40-hex Hugging Face commit. A new host needs its own " +
                    "immutable-revision rule here before it can ship.",
            )
        }
    }

    @Test
    fun `the pin rule rejects branch names and short hashes and accepts a full commit`() {
        val commit = "5359861c739e955e79d9a303bcbc70fb988958b1"
        val base = "https://huggingface.co/ggerganov/whisper.cpp/resolve"
        assertTrue(pinnedHuggingFace.matches("$base/$commit/ggml-tiny.en.bin"))
        assertTrue(!pinnedHuggingFace.matches("$base/main/ggml-tiny.en.bin"))
        assertTrue(!pinnedHuggingFace.matches("$base/master/ggml-tiny.en.bin"))
        assertTrue(!pinnedHuggingFace.matches("$base/5359861/ggml-tiny.en.bin"))
        assertTrue(!pinnedHuggingFace.matches("$base/${commit.uppercase()}/ggml-tiny.en.bin"))
        assertTrue(!pinnedHuggingFace.matches("$base/${commit}0/ggml-tiny.en.bin"))
        assertTrue(!pinnedHuggingFace.matches("https://example.invalid/resolve/$commit/x.bin"))
    }

    @Test
    fun `a valid entry parses and can be looked up by id`() {
        val parsed = ModelCatalogue.parse(catalogue(model()))
        val entry = parsed.byId("synthetic-a")
        assertEquals(helloSha, entry?.sha256)
        assertEquals(5L, entry?.sizeBytes)
        assertEquals(null, parsed.byId("absent"))
    }

    @Test
    fun `an empty models array is a valid catalogue`() {
        assertEquals(emptyList(), ModelCatalogue.parse(catalogue("")).models)
    }

    @Test
    fun `a plain http url is rejected`() {
        val problems = problemsOf(catalogue(model(url = "http://example.invalid/a.bin")))
        assertTrue(problems.any { "https://" in it }, "got $problems")
    }

    @Test
    fun `a url with no scheme or host is rejected`() {
        assertTrue(problemsOf(catalogue(model(url = "example.invalid/a.bin"))).isNotEmpty())
        assertTrue(problemsOf(catalogue(model(url = "https:///a.bin"))).isNotEmpty())
    }

    @Test
    fun `an https url is accepted`() {
        ModelCatalogue.parse(catalogue(model(url = "HTTPS://example.invalid/a.bin")))
    }

    @Test
    fun `duplicate ids are rejected`() {
        val problems = problemsOf(
            catalogue(model(id = "dup", sha = helloSha) + "," + model(id = "dup", sha = "a".repeat(64))),
        )
        assertTrue(problems.any { "duplicate id 'dup'" in it }, "got $problems")
    }

    @Test
    fun `two entries sharing a digest are rejected as ambiguous`() {
        val problems = problemsOf(
            catalogue(model(id = "one") + "," + model(id = "two")),
        )
        assertTrue(problems.any { "share one sha256" in it }, "got $problems")
    }

    @Test
    fun `malformed hashes are rejected`() {
        val bad = listOf(
            helloSha.uppercase(),        // upper-case hex
            helloSha.take(63),           // too short
            helloSha + "0",              // too long
            helloSha.dropLast(1) + "g",  // not hex
            "",
        )
        for (sha in bad) {
            val problems = problemsOf(catalogue(model(sha = sha)))
            assertTrue(problems.any { "64 lower-case hex" in it }, "accepted '$sha': $problems")
        }
    }

    @Test
    fun `non-positive sizes are rejected`() {
        assertTrue(problemsOf(catalogue(model(size = "0"))).any { "sizeBytes must be positive" in it })
        assertTrue(problemsOf(catalogue(model(size = "-1"))).any { "sizeBytes must be positive" in it })
    }

    @Test
    fun `a file missing a required field is rejected, not defaulted`() {
        val noSha = """{"schemaVersion": 1, "models": [{"id": "x", "displayName": "X",
            "engine": "e", "sizeBytes": 1, "licence": "MIT", "url": "https://example.invalid/x"}]}"""
        assertTrue(problemsOf(noSha).single().startsWith("malformed catalogue"))
    }

    @Test
    fun `an unsupported schema version is rejected`() {
        val text = """{"schemaVersion": 2, "models": []}"""
        assertTrue(problemsOf(text).single().contains("schemaVersion 2"))
    }

    private fun idProblems(id: String): List<String> =
        problemsOf(catalogue(model(id = id))).filter { "model id" in it }

    @Test
    fun `an id that would escape the storage directory is rejected`() {
        assertTrue(idProblems("../../../x").isNotEmpty(), "traversal accepted")
        assertTrue(idProblems("..").isNotEmpty(), "bare dot-dot accepted")
        assertTrue(idProblems("a..b").isNotEmpty(), "embedded dot-dot accepted")
    }

    @Test
    fun `an id with a slash is rejected`() {
        assertTrue(idProblems("a/b").isNotEmpty(), "slash accepted")
        // The fixture embeds the id raw in JSON, so "\\\\" here is one escaped backslash there.
        assertTrue(idProblems("a\\\\b").isNotEmpty(), "backslash accepted")
    }

    @Test
    fun `an id with an upper-case letter is rejected`() {
        assertTrue(idProblems("Whisper-Base").isNotEmpty(), "upper-case accepted")
    }

    @Test
    fun `an empty id is rejected`() {
        assertTrue(idProblems("").isNotEmpty(), "empty accepted")
    }

    @Test
    fun `an id with a leading dot is rejected`() {
        assertTrue(idProblems(".hidden").isNotEmpty(), "leading dot accepted")
    }

    @Test
    fun `an id longer than 64 characters is rejected`() {
        assertTrue(idProblems("a".repeat(65)).isNotEmpty(), "65 characters accepted")
        ModelCatalogue.parse(catalogue(model(id = "a".repeat(64))))
    }

    @Test
    fun `a valid id is accepted`() {
        ModelCatalogue.parse(catalogue(model(id = "whisper-base.en-q5")))
    }

    @Test
    fun `a url with userinfo is rejected`() {
        val problems = problemsOf(catalogue(model(url = "https://user:pw@example.invalid/a.bin")))
        assertTrue(problems.any { "url" in it && "credentials" in it }, "got $problems")
    }

    @Test
    fun `localhost and loopback hosts are rejected`() {
        for (url in listOf(
            "https://localhost/a.bin",
            "https://LOCALHOST./a.bin",
            "https://sub.localhost/a.bin",
            "https://127.0.0.1/a.bin",
            "https://[::1]/a.bin",
        )) {
            val problems = problemsOf(catalogue(model(url = url)))
            assertTrue(problems.any { "url" in it }, "accepted '$url': $problems")
        }
    }

    @Test
    fun `a bare IP literal is rejected as a host`() {
        for (url in listOf("https://10.0.0.5/a.bin", "https://93.184.216.34/a.bin")) {
            val problems = problemsOf(catalogue(model(url = url)))
            assertTrue(problems.any { "url" in it }, "accepted '$url': $problems")
        }
    }

    @Test
    fun `every problem is reported at once`() {
        val problems = problemsOf(
            catalogue(model(size = "0", url = "http://example.invalid/a") + "," + model(sha = "xyz")),
        )
        assertTrue(problems.size >= 3, "expected several problems, got $problems")
    }

    @Test
    fun `an id ending in dot-part is rejected, because that suffix names temporary downloads`() {
        val problems = problemsOf(catalogue(model(id = "tiny.part")))
        assertTrue(problems.any { "reserved" in it && "tiny.part" in it }, "accepted: $problems")
    }

    @Test
    fun `a model cannot be installed over another model's temporary-file name`() {
        // "tiny" downloads to a temporary name ending in ".part"; "tiny.part" as a final name would collide.
        val problems = problemsOf(
            catalogue(
                model(id = "tiny", sha = "a".repeat(64)) + "," +
                    model(id = "tiny.part", sha = "b".repeat(64)),
            ),
        )
        assertTrue(problems.any { "tiny.part" in it && "reserved" in it }, "accepted: $problems")
    }

    @Test
    fun `an id that merely contains dot-part before another suffix is still accepted`() {
        ModelCatalogue.parse(catalogue(model(id = "tiny.partial")))
    }
}
