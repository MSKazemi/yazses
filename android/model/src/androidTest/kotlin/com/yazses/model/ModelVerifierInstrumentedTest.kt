package com.yazses.model

import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.yazses.core.model.ModelCatalogue
import com.yazses.core.model.ModelEntry
import com.yazses.core.model.ModelVerifier
import com.yazses.core.model.VerifyResult
import org.junit.Assert.assertEquals
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class ModelVerifierInstrumentedTest {

    @Test
    fun fixtureDigestAndCatalogueVerificationWorkOnDevice() {
        val input = InstrumentationRegistry.getInstrumentation()
            .context.assets.open("model-verifier-hello.txt")
        val actual = input.use { ModelVerifier.sha256Hex(it) }

        assertEquals(HELLO_SHA256, actual)

        val expected = ModelEntry(
            id = "synthetic-hello",
            displayName = "Synthetic hello",
            engine = "whisper.cpp",
            sizeBytes = 5,
            sha256 = HELLO_SHA256,
            licence = "MIT",
            url = "https://example.invalid/hello.bin",
        )
        val catalogue = ModelCatalogue.parse(
            """{"schemaVersion": 1, "models": [{"id": "synthetic-hello", "displayName": "Synthetic hello",
               "engine": "whisper.cpp", "sizeBytes": 5, "sha256": "$HELLO_SHA256", "licence": "MIT",
               "url": "https://example.invalid/hello.bin"}]}""",
        )

        assertEquals(
            VerifyResult.Verified(expected),
            ModelVerifier.verifyDigest(catalogue, actual, expected = expected),
        )
    }

    private companion object {
        const val HELLO_SHA256 = "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"
    }
}
