package com.yazses.platform.audio

import android.annotation.SuppressLint
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.os.Build
import com.yazses.core.audio.CaptureLoop
import com.yazses.core.audio.CaptureStopReason
import com.yazses.core.audio.PcmStream
import com.yazses.core.audio.refusedStartReason

/**
 * Thin `AudioRecord` shim: 16 kHz mono PCM16 on a dedicated thread.
 *
 * The threading, the stop rules and the guarantee that the recorder is always released
 * live in [CaptureLoop] (`:core:audio`), where they are unit-tested without a device.
 * This class only translates `AudioRecord` into a [PcmStream].
 *
 * Two properties matter more than anything else here.
 *
 * **The capture thread never blocks on decode.** It reads into the buffer and
 * hands chunks to [onChunk], which must return promptly; anything slow belongs on
 * another dispatcher. A capture thread stalled behind a decode drops audio, and
 * dropped audio is a missing word the user has no way to know about.
 *
 * **A failure ends the capture cleanly.** A failed read or a `SecurityException`
 * must end with a stop and a reason rather than a crash inside an IME — an
 * ANR in a keyboard takes the user's ability to type with it.
 *
 * **Losing the microphone to another app is not a read error.** From Android 10 the
 * recorder keeps reading and receives silence; [onSilenced] reports it, and the caller
 * has to warn that words are missing. Before Android 10 the second recorder fails to
 * start ([CaptureStopReason.PREEMPTED]).
 */
public class MicrophoneCapture(
    private val sampleRate: Int = 16_000,
    onChunk: (FloatArray) -> Unit,
    onStopped: (CaptureStopReason) -> Unit = {},
    onSilenced: () -> Unit = {},
) {
    private val loop = CaptureLoop(::openStream, onChunk, onStopped, onSilenced = onSilenced)

    public val isRunning: Boolean get() = loop.isRunning

    /** Start capturing. Caller must already hold `RECORD_AUDIO`. */
    public fun start() {
        loop.start()
    }

    /** Stop capturing and release the device. Safe to call twice. */
    public fun stop() {
        loop.stop()
    }

    /**
     * Minimum buffer the device demands, floored to something that does not wake
     * the thread absurdly often. `AudioRecord` fails to initialise below its own
     * minimum, and that minimum varies wildly between devices.
     */
    private fun bufferSize(): Int {
        val minimum = AudioRecord.getMinBufferSize(
            sampleRate,
            AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT,
        )
        require(minimum > 0) { "this device cannot capture 16 kHz mono PCM16" }
        return maxOf(minimum, sampleRate / 10 * 2) // ~100 ms of 16-bit samples
    }

    @SuppressLint("MissingPermission")
    private fun openStream(): PcmStream {
        val size = bufferSize()
        val record = AudioRecord(
            // VOICE_RECOGNITION asks the platform for the processing chain tuned
            // for speech rather than for a phone call or a video: no aggressive
            // AGC, no comfort noise. It is the difference between a clean
            // transcript and one full of clipped openings.
            MediaRecorder.AudioSource.VOICE_RECOGNITION,
            sampleRate,
            AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT,
            size,
        )
        if (record.state != AudioRecord.STATE_INITIALIZED) {
            record.release()
            throw IllegalStateException("AudioRecord did not initialise")
        }
        return AudioRecordStream(record, size / 2)
    }
}

private class AudioRecordStream(
    private val record: AudioRecord,
    override val bufferSamples: Int,
) : PcmStream {

    override val startRefusalReason: CaptureStopReason
        get() = refusedStartReason(Build.VERSION.SDK_INT)

    // Polled rather than registered as an AudioRecordingCallback: this is the recorder's own
    // configuration, and the sharing-audio-input guide says the callback runs only while the
    // app is receiving audio. A failed query must not end a working capture.
    override val isSilenced: Boolean
        get() = Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q &&
            runCatching { record.activeRecordingConfiguration?.isClientSilenced }.getOrNull() == true

    override fun start(): Boolean {
        record.startRecording()
        return record.recordingState == AudioRecord.RECORDSTATE_RECORDING
    }

    override fun read(into: ShortArray): Int {
        val read = record.read(into, 0, into.size)
        // Every negative code ends the capture. That includes ERROR_DEAD_OBJECT, which means
        // only that this AudioRecord is no longer valid; the next capture opens a new one.
        return if (read >= 0) read else PcmStream.READ_FAILED
    }

    override fun release() {
        // A failing stop() must not skip release(), or the microphone stays held.
        record.runCatching {
            if (recordingState == AudioRecord.RECORDSTATE_RECORDING) stop()
        }
        record.release()
    }
}
